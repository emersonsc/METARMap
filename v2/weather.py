"""Fetch recent official observations; no nearby-station substitutions."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import math
import re
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://aviationweather.gov/api/site/metar"
CATEGORIES = ("VFR", "MVFR", "IFR", "LIFR")
LOG = logging.getLogger(__name__)


def numeric(v):
    try:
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
    sid = row["icaoId"].upper()
    stamp = row["obsTime"]
    epoch = numeric(stamp)
    if epoch is None:
        date = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("Observation timestamp must include timezone")
        epoch = date.timestamp()
    if epoch <= 0 or epoch > time.time() + 300:
        raise ValueError("Invalid observation timestamp")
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
    clouds = tuple((str(x.get("cover") or "—"), numeric(x.get("base")))
                   for x in (row.get("clouds") or []) if isinstance(x, dict))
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
    for row in rows:
        try:
            obs = decode(row)
            if obs.station in ids and (obs.station not in result or obs.epoch >= result[obs.station].epoch):
                result[obs.station] = obs
        except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
            LOG.warning("Skipped malformed weather observation")
    return result


def fetch(ids, stop=None):
    """Batch 100 station identifiers per call, safely below the response limit."""
    ids = sorted(set(ids))
    result = {}
    for offset in range(0, len(ids), 100):
        if stop is not None and stop.is_set():
            break
        if offset:
            if stop is not None:
                if stop.wait(1.1):
                    break
            else:
                time.sleep(1.1)
        batch = ids[offset:offset+100]
        url = API + "?" + urlencode({"ids": ",".join(batch), "format": "json"})
        req = Request(url, headers={"User-Agent": "METARMap-v2/0.1 (wall weather map)", "Accept": "application/json"})
        with urlopen(req, timeout=15) as response:
            if response.status != 204:
                result.update(parse(json.load(response), set(batch)))
    return result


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
        self._last_error = None

    def snapshot(self):
        with self._lock:
            return self._reports.copy()

    def status(self):
        with self._lock:
            return {"last_success": self._last_success, "error": self._last_error}

    def update(self, latest, retrieved_at=None):
        with self._lock:
            if retrieved_at is not None:
                self._last_success = retrieved_at
                self._last_error = None
            for sid, obs in latest.items():
                old = self._reports.get(sid)
                if old is None or obs.epoch >= old.epoch:
                    self._reports[sid] = obs

    def run(self, ids, period, stop):
        if not ids:
            return
        delay = period
        while not stop.is_set():
            try:
                latest = fetch(ids, stop)
                if stop.is_set():
                    break
                self.update(latest, time.time())
                LOG.info("Received %d/%d observations", len(latest), len(ids))
                delay = period
            except (OSError, ValueError, TypeError) as exc:
                with self._lock:
                    self._last_error = str(exc)
                delay = min(max(period, delay * 2), max(period, 1800))
                LOG.warning("Weather update failed: %s; next attempt in %ss", exc, delay)
            stop.wait(delay)
