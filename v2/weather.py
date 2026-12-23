"""Fetch recent official observations; no nearby-station substitutions."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import logging
import math
import re
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

API = "https://aviationweather.gov/api/site/metar"
CATEGORIES = ("VFR", "MVFR", "IFR", "LIFR")
LOG = logging.getLogger(__name__)
REQUEST_TIMEOUT = 30
BATCH_SIZE = 100
BATCH_PAUSE = 1.1


def numeric(v):
    try:
        if isinstance(v, bool):
            return None
        result = float(v)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


@dataclass(frozen=True)
class Observation:
    station: str
    epoch: float
    category: str
    raw: str
    wind: float | None
    gust: float | None
    thunder: bool
    direction: str
    visibility: str
    temperature: float | None
    dewpoint: float | None
    altimeter_inhg: float | None
    clouds: tuple
    name: str
    weather: str
    sea_level_hpa: float | None = None
    latitude: float | None = None
    longitude: float | None = None


def decode(row):
    if not isinstance(row, dict):
        raise ValueError("report is not an object")
    sid = row.get("icaoId")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Z0-9]{3,4}", sid.upper()):
        raise ValueError("missing or invalid icaoId")
    sid = sid.upper()
    stamp = row.get("obsTime")
    epoch = numeric(stamp)
    if epoch is None:
        if not isinstance(stamp, str) or not stamp.strip():
            raise ValueError("missing or invalid obsTime")
        try:
            date = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid obsTime format") from exc
        if date.tzinfo is None:
            raise ValueError("obsTime must include timezone")
        epoch = date.timestamp()
    now = time.time()
    if epoch <= 0:
        raise ValueError("obsTime is not a positive UTC timestamp")
    if epoch > now + 300:
        raise ValueError(f"obsTime is {epoch-now:.0f}s ahead of local UTC clock")
    raw = str(row.get("rawOb") or "")
    tokens = raw.upper().split()
    if sid in tokens:
        tokens = tokens[tokens.index(sid) + 1:]
    wx = str(row.get("wxString") or "")
    thunder = any(re.fullmatch(r"[+-]?(?:VC)?TS(?:RA|SN|GR|GS|PL|DZ|UP|SG)*", s)
                  for s in tokens + wx.upper().split()) or any(
                  re.fullmatch(r"LTG(?:IC|CC|CG|CA)*", s) for s in tokens)
    altim = numeric(row.get("altim"))
    slp = numeric(row.get("slp"))
    wind, gust = numeric(row.get("wspd")), numeric(row.get("wgst"))
    temperature, dewpoint = numeric(row.get("temp")), numeric(row.get("dewp"))
    visibility = row.get("visib")
    cloud_rows = row.get("clouds")
    # Optional fields may be absent or malformed; preserve the rest of a
    # usable report without inventing a ceiling or its flight category.
    clouds = tuple((str(x.get("cover") or "—"), numeric(x.get("base")))
                   for x in cloud_rows if isinstance(x, dict)) if isinstance(cloud_rows, list) else ()
    # A fresh report with useful observations but no official category is not
    # "no data". Never infer VFR (or any category) from missing visibility/ceiling.
    has_data = (any(v is not None for v in (wind, gust, temperature, dewpoint, altim, slp))
                or visibility not in (None, "", "M", "—", "////")
                or any(cover not in ("—", "", "M", "///") for cover, _ in clouds)
                or bool(wx.strip() or thunder))
    if "NIL" in tokens:
        state = "UNKNOWN"
    elif row.get("fltCat") in CATEGORIES:
        state = row["fltCat"]
    else:
        state = "PARTIAL" if has_data else "UNKNOWN"
    return Observation(
        sid, epoch, state,
        raw, wind, gust, thunder,
        str(row.get("wdir") if row.get("wdir") is not None else "—"),
        str(visibility if visibility is not None else "—"),
        temperature, dewpoint,
        round(altim / 33.8638866667, 2) if altim is not None else None,
        clouds, str(row.get("name") or sid), wx, slp, numeric(row.get("lat")), numeric(row.get("lon")),
    )


def parse(rows, ids):
    if not isinstance(rows, list):
        raise ValueError("Expected an array of METAR observations")
    result = {}
    rejected = set()
    for row in rows:
        try:
            obs = decode(row)
            if obs.station in ids and (obs.station not in result or obs.epoch >= result[obs.station].epoch):
                result[obs.station] = obs
        except (ValueError, KeyError, AttributeError, TypeError, OverflowError, OSError) as exc:
            sid = row.get("icaoId") if isinstance(row, dict) else None
            sid = sid.upper() if isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9]{3,4}", sid) else "unknown station"
            reason = str(exc).replace("\n", " ").replace("\r", " ")[:160] or type(exc).__name__
            # Log each station/reason combination once per response. Do not
            # print full reports or substitute data from nearby stations.
            key = (sid, reason)
            if key not in rejected:
                LOG.warning("Skipped malformed weather observation for %s: %s", sid, reason)
                rejected.add(key)
    return result


@dataclass
class FetchCycle:
    """Results of one refresh, including failed (not merely empty) batches."""
    observations: dict = field(default_factory=dict)
    total_batches: int = 0
    successful_batches: int = 0
    failed_station_count: int = 0
    failures: list = field(default_factory=list)
    retry_after: int = 0

    @property
    def error(self):
        if not self.failures:
            return None
        return (f"{self.successful_batches}/{self.total_batches} batches completed; "
                f"{self.failed_station_count} station IDs not refreshed — "
                + "; ".join(self.failures))


def retry_after_seconds(headers):
    """Parse either Retry-After delta seconds or an HTTP date."""
    value = headers.get("Retry-After") if headers else None
    if not value:
        return 0
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = date.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            return 0
    return max(0, math.ceil(seconds)) if math.isfinite(seconds) else 0


def fetch_cycle(ids, stop=None):
    """Keep successful batches even when another request times out.

    An empty successful response (HTTP 204) is distinct from a failed
    request. Stop issuing further requests on rate limits or access blocks.
    """
    ids = sorted(set(ids))
    batches = [ids[i:i+BATCH_SIZE] for i in range(0, len(ids), BATCH_SIZE)]
    cycle = FetchCycle(total_batches=len(batches))
    for index, batch in enumerate(batches):
        if stop is not None and stop.is_set():
            break
        if index:
            if stop is not None:
                if stop.wait(BATCH_PAUSE):
                    break
            else:
                time.sleep(BATCH_PAUSE)
        label = f"batch {index+1}/{len(batches)} ({len(batch)} IDs, {batch[0]}–{batch[-1]})"
        url = API + "?" + urlencode({"ids": ",".join(batch), "format": "json"})
        req = Request(url, headers={"User-Agent": "METARMap-v2/0.3 (wall weather map)", "Accept": "application/json"})
        try:
            with urlopen(req, timeout=REQUEST_TIMEOUT) as response:
                if response.status != 204:
                    cycle.observations.update(parse(json.load(response), set(batch)))
            cycle.successful_batches += 1
        except HTTPError as exc:
            code = exc.code
            retry = retry_after_seconds(exc.headers)
            exc.close()
            reason = f"{label}: HTTP {code}"
            cycle.failures.append(reason)
            cycle.failed_station_count += len(batch)
            cycle.retry_after = max(cycle.retry_after, retry)
            LOG.warning("Weather request failed for %s", reason)
            if code in (403, 429) or retry:
                cycle.retry_after = max(cycle.retry_after, 300 if code in (403, 429) else 0)
                remaining = sum(len(group) for group in batches[index+1:])
                cycle.failed_station_count += remaining
                if remaining:
                    cycle.failures.append(f"{remaining} IDs deferred to respect server response")
                break
        except (OSError, ValueError, TypeError, HTTPException) as exc:
            reason = f"{label}: {type(exc).__name__}: {str(exc)[:160]}"
            cycle.failures.append(reason)
            cycle.failed_station_count += len(batch)
            LOG.warning("Weather request failed for %s", reason)
    return cycle


def fetch(ids, stop=None):
    """Compatibility helper: return a complete observation dictionary."""
    cycle = fetch_cycle(ids, stop)
    if cycle.error:
        raise OSError(cycle.error)
    return cycle.observations


def category(obs, now, weather):
    if obs is None or obs.category == "UNKNOWN" or obs.epoch > now + 300:
        return "UNKNOWN"
    age = (now - obs.epoch) / 60
    if age >= weather["expire_minutes"]:
        return "UNKNOWN"
    if age >= weather["stale_minutes"]:
        return "STALE"
    return obs.category


class WeatherStore:
    def __init__(self):
        self._reports = {}
        self._lock = threading.Lock()
        self._last_success = None
        self._last_complete = None
        self._last_error = None
        self._failed_station_count = 0
        self._partial = False

    def snapshot(self):
        with self._lock:
            return self._reports.copy()

    def _status(self):
        return {"last_success": self._last_success, "last_complete": self._last_complete,
                "error": self._last_error, "failed_station_count": self._failed_station_count,
                "partial": self._partial}

    def status(self):
        with self._lock:
            return self._status()

    def snapshot_status(self):
        with self._lock:
            return self._reports.copy(), self._status()

    def _merge(self, latest):
        for sid, obs in latest.items():
            old = self._reports.get(sid)
            if old is None or obs.epoch >= old.epoch:
                self._reports[sid] = obs

    def update(self, latest, retrieved_at=None):
        with self._lock:
            self._merge(latest)
            if retrieved_at is not None:
                self._last_success = retrieved_at
                self._last_complete = retrieved_at
                self._last_error = None
                self._failed_station_count = 0
                self._partial = False

    def apply_cycle(self, cycle, retrieved_at):
        """Publish good observations even when another batch failed."""
        with self._lock:
            self._merge(cycle.observations)
            if cycle.successful_batches:
                self._last_success = retrieved_at
            if not cycle.error and cycle.successful_batches == cycle.total_batches:
                self._last_complete = retrieved_at
            self._last_error = cycle.error
            self._failed_station_count = cycle.failed_station_count
            self._partial = bool(cycle.error and cycle.successful_batches)

    def run(self, ids, period, stop):
        if not ids:
            return
        backoff = 0
        while not stop.is_set():
            cycle = fetch_cycle(ids, stop)
            if stop.is_set():
                break
            self.apply_cycle(cycle, time.time())
            if cycle.error:
                # A normal 5 minute schedule should not make a single timeout
                # wait ten minutes. Retry after 60 seconds, then back off.
                # Always honor server Retry-After and conservative 403/429 wait.
                backoff = min(max(60, backoff * 2), max(period, 1800))
                delay = max(backoff, cycle.retry_after)
                LOG.warning("Weather refresh %s: %s; retained %d retrieved observations; next attempt in %ss",
                            "partially completed" if cycle.successful_batches else "failed",
                            cycle.error, len(cycle.observations), delay)
            else:
                LOG.info("Received %d/%d observations (%d/%d batches completed)",
                         len(cycle.observations), len(ids), cycle.successful_batches, cycle.total_batches)
                backoff = 0
                delay = period
            # Event.wait is interruptible; avoid overflow even if a server
            # supplies an unusually large Retry-After duration.
            while delay > 0 and not stop.is_set():
                chunk = min(delay, 3600)
                if stop.wait(chunk):
                    break
                delay -= chunk
