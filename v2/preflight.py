"""Setup-time AWC connectivity and station validation, independent of GPIO."""
from dataclasses import dataclass
import json
import hashlib
from http.client import HTTPException
import logging
import ssl
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from weather import API, REQUEST_TIMEOUT, BATCH_PAUSE, retry_after_seconds, parse, numeric, category

METADATA = "https://aviationweather.gov/api/data/"
HISTORY_HOURS = 24
CHECK_TTL = 15 * 60
RETRY_DELAYS = (2, 5)
MAX_RETRY_AFTER = 30
RETRYABLE_HTTP = frozenset((408, 500, 502, 503, 504))
LOG = logging.getLogger(__name__)

def fingerprint(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()

def coordinates(lat, lon):
    lat, lon = numeric(lat), numeric(lon)
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        return [lat, lon]
    return None

class AWC:
    """Pace requests and retry a single transiently failed validation batch.

    A permanent/unsuccessful request still fails the check; it never proves an
    airport identifier is invalid. The portal runs this in its check thread.
    """
    def __init__(self, progress=lambda _: None):
        self.last_request = None
        self.progress = progress

    def rows(self, endpoint, ids, **params):
        if not ids:
            return []
        url = API if endpoint == "metar" else METADATA + endpoint
        request = Request(url + "?" + urlencode({"ids": ",".join(ids), "format": "json", **params}),
                          headers={"User-Agent": "METARMap-v2/0.3 setup validation", "Accept": "application/json"})
        attempts = len(RETRY_DELAYS) + 1
        delay = 0
        for attempt in range(attempts):
            # Apply pacing to every request, retries included.
            pace_delay = 0 if self.last_request is None else BATCH_PAUSE - (time.monotonic() - self.last_request)
            wait = max(delay, pace_delay)
            if wait > 0:
                time.sleep(wait)
            self.last_request = time.monotonic()
            try:
                with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                    result = [] if response.status == 204 else json.load(response)
            except HTTPError as exc:
                cause = exc
                status = exc.code
                retry_after = retry_after_seconds(exc.headers)
                exc.close()
                reason = f"HTTP {status}"
                if status == 429:
                    raise OSError(f"AWC {endpoint}: {reason} (rate limited). Wait at least {max(60, retry_after)}s before retrying.") from cause
                if status not in RETRYABLE_HTTP:
                    raise OSError(f"AWC {endpoint}: {reason}") from cause
                if retry_after > MAX_RETRY_AFTER:
                    raise OSError(f"AWC {endpoint}: {reason}. Server requested a {retry_after}s wait; retry after that interval.") from cause
            except (OSError, HTTPException) as exc:
                cause = exc
                retry_after = 0
                # A certificate verification failure requires correcting the
                # trust/network problem, not retrying the same request.
                why = exc.reason if isinstance(exc, URLError) else exc
                if isinstance(why, ssl.SSLCertVerificationError):
                    raise OSError(f"AWC {endpoint}: TLS certificate verification failed") from cause
                reason = f"{type(exc).__name__}: {str(exc)[:160]}"
            else:
                if not isinstance(result, list) or any(not isinstance(r, dict) or
                    not isinstance(r.get("icaoId"), str) for r in result):
                    # A schema error is not a connection outage or empty result.
                    raise ValueError(f"AWC {endpoint}: unexpected response; retry later")
                if attempt:
                    message = f"AWC {endpoint}: request recovered on attempt {attempt+1}/{attempts}; continuing weather validation."
                    self.progress(message)
                    LOG.info(message)
                return result
            if attempt == attempts - 1:
                raise OSError(f"AWC {endpoint}: {reason}; failed after {attempts} attempts") from cause
            delay = max(RETRY_DELAYS[attempt], retry_after)
            message = (f"AWC {endpoint}: {reason} for {len(ids)} station ID(s). "
                       f"Retrying attempt {attempt+2}/{attempts} in {delay}s…")
            self.progress(message)
            LOG.warning(message)

    def batches(self, endpoint, ids, size=100, **params):
        ids = sorted(set(ids))
        groups = [ids[i:i+size] for i in range(0, len(ids), size)]
        for i, group in enumerate(groups):
            stage = "METAR history" if endpoint == "metar" and params.get("hours") else endpoint
            self.progress(f"Checking AWC {stage}, batch {i+1}/{len(groups)} ({len(group)} station IDs)…")
            yield self.rows(endpoint, group, **params)


def metadata_records(rows, ids):
    return {r["icaoId"].upper(): r for r in rows if r["icaoId"].upper() in ids}

@dataclass
class CheckResult:
    report: dict
    observations: dict
    locations: dict

def inspect(config, progress=lambda _: None, client=None):
    """Check exact identifiers; absence from AWC isn't proof an ICAO code is invalid."""
    client = client or AWC(progress)
    assignments = config["airports"]
    ids = set(assignments.values())
    reports, recognized, locations, names = {}, {}, {}, {}
    progress("Connecting to AWC and checking current METARs…")
    # A no-airport configuration still checks the weather service.
    for rows in client.batches("metar", ids or {"KMCI"}):
        records = metadata_records(rows, ids)
        reports.update(parse(rows, ids))
        recognized.update({code:"METAR" for code in records})
        for code, row in records.items():
            names[code] = str(row.get("name") or code)
            location = coordinates(row.get("lat"), row.get("lon"))
            if location:
                locations[code] = location
    # The current API normally returns latest observations. Search the recent
    # archive only for absent reports; small batches respect the 400 row limit.
    missing = ids - set(reports)
    if missing:
        progress(f"Searching up to {HISTORY_HOURS} hours of history for {len(missing)} station(s)…")
        for rows in client.batches("metar", missing, size=5, hours=HISTORY_HOURS):
            records = metadata_records(rows, missing)
            reports.update(parse(rows, missing))
            recognized.update({code:"METAR history" for code in records})
            for code, row in records.items():
                names[code] = str(row.get("name") or code)
                location = coordinates(row.get("lat"), row.get("lon"))
                if location:
                    locations[code] = location
    # If no METAR has arrived, an exact station or airport metadata match is
    # independent evidence that the code is recognized. Do not substitute IDs.
    for endpoint, label in (("stationinfo", "Weather station"), ("airport", "Airport")):
        need = ids - set(recognized) | (ids - set(locations))
        if not need:
            continue
        progress(f"Verifying {len(need)} identifier(s) using AWC {label.lower()} records…")
        for rows in client.batches(endpoint, need):
            for code, row in metadata_records(rows, need).items():
                recognized.setdefault(code, label)
                names.setdefault(code, str(row.get("name") or row.get("site") or code))
                location = coordinates(row.get("lat"), row.get("lon"))
                if location:
                    locations.setdefault(code, location)
        # Recognized weather stations need not be airports, e.g. marine sites.
    now = time.time()
    entries = []
    positions = {}
    for pos, code in assignments.items():
        positions.setdefault(code, []).append(int(pos))
    for code in sorted(ids, key=lambda c:min(positions[c])):
        obs = reports.get(code)
        state = category(obs, now, config["weather"])
        age = max(0, int((now-obs.epoch)/60)) if obs else None
        if code not in recognized:
            status = "unrecognized"
            detail = "No exact match in AWC METAR, station or airport records. Check this identifier."
        elif obs is None or obs.category == "UNKNOWN":
            status = "no_data"
            detail = "Recognized identifier, but no usable observation found in the checked window."
        elif state == "UNKNOWN":
            status = "expired"
            detail = "Last usable report exceeds the configured expiration threshold."
        elif state == "STALE":
            status = "stale"
            detail = "Observation is older than the configured stale threshold."
        elif state == "PARTIAL":
            status = "partial"
            detail = "Recent observation with usable data but no official flight category."
        else:
            status = "current"
            detail = "Recent usable observation."
        entries.append({"code":code, "positions":sorted(positions[code]), "status":status,
                        "category":state, "name":names.get(code,code), "evidence":recognized.get(code),
                        "observed_at":obs.epoch if obs else None, "age_minutes":age,
                        "mapped":code in locations, "detail":detail})
    counts = {state:sum(e["status"]==state for e in entries)
              for state in ("current","partial","stale","expired","no_data","unrecognized")}
    report = {"connected":True,"checked_at":now,"entries":entries,"counts":counts,
              "history_hours":HISTORY_HOURS,"can_save":counts["unrecognized"]==0,
              "requires_ack":not ids or any(counts[x] for x in ("partial","stale","expired","no_data")),
              "unmapped":sum(not e["mapped"] for e in entries)}
    return CheckResult(report, reports, locations)
