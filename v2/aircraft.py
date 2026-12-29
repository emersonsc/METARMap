"""Optional aircraft providers. No GPIO, browser-triggered requests or guest credentials."""
from __future__ import annotations

from copy import deepcopy
import gzip
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

DEFAULTS = dict(enabled=False, local_enabled=True, local_urls=["", ""],
                lol_enabled=False, lol_key="", lol_tier="anonymous",
                exchange_enabled=False, exchange_key="", exchange_kind="community",
                guest_local=False, guest_lol=False, guest_exchange=False)
LABELS = {"local": "Personal receiver", "lol": "ADSB.lol", "exchange": "ADS-B Exchange"}
MAX_AGE = 120
MAX_AIRCRAFT = 2000
MAX_BODY = 4 * 1024 * 1024
LOL_INTERVAL = {"anonymous": 200, "adhoc": 100, "feeder": 15}
EXCHANGE_INTERVAL = 330  # < 8,200 requests per 31 days, per installation


def normalize_config(value):
    if not isinstance(value, dict):
        raise ValueError("Aircraft settings must be an object")
    c = {k: deepcopy(value.get(k, v)) for k, v in DEFAULTS.items()}
    for k, default in DEFAULTS.items():
        if isinstance(default, bool) and type(c[k]) is not bool:
            raise ValueError("Invalid aircraft toggle")
    if not isinstance(c["local_urls"], list) or len(c["local_urls"]) != 2:
        raise ValueError("Enter up to two receiver JSON URLs")
    for i, url in enumerate(c["local_urls"]):
        if not isinstance(url, str) or len(url) > 500 or any(ord(ch) < 32 for ch in url):
            raise ValueError("Invalid receiver URL")
        url = c["local_urls"][i] = url.strip()
        if not url:
            continue
        try:
            p = urlsplit(url)
            port = p.port
            if (p.scheme not in ("http", "https") or not p.hostname or p.username or p.password
                    or p.query or p.fragment or not p.path.endswith("/aircraft.json")
                    or any(ch.isspace() for ch in url)):
                raise ValueError
        except ValueError:
            raise ValueError("Receiver URL must be HTTP(S), end in /aircraft.json, and contain no credentials or query") from None
    for key in ("lol_key", "exchange_key"):
        if not isinstance(c[key], str) or len(c[key]) > 512 or not re.fullmatch(r"[!-~]*", c[key]):
            raise ValueError("Invalid aircraft API key")
    if c["lol_tier"] not in LOL_INTERVAL or c["exchange_kind"] not in ("community", "direct"):
        raise ValueError("Invalid aircraft API plan")
    if c["enabled"]:
        if not any(c[k + "_enabled"] for k in LABELS):
            raise ValueError("Select at least one aircraft data source")
        if c["local_enabled"] and not any(c["local_urls"]):
            raise ValueError("Enter a personal receiver JSON URL")
        if c["lol_enabled"] and c["lol_tier"] != "anonymous" and not c["lol_key"]:
            raise ValueError("Enter the ADSB.lol key for the selected plan")
        if c["exchange_enabled"] and not c["exchange_key"]:
            raise ValueError("Enter the ADS-B Exchange API key")
    return c


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_json(url, headers=None):
    # Configured by the local owner only. LAN HTTP is intentionally supported.
    # Never follow redirects or send provider credentials to a different host.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    req = Request(url, headers={"User-Agent": "METARMap/2 aircraft", "Accept": "application/json",
                                "Accept-Encoding": "gzip", **(headers or {})})
    with opener.open(req, timeout=8) as reply:
        if reply.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=reply) as stream:
                raw = stream.read(MAX_BODY + 1)
        else:
            raw = reply.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise ValueError("Aircraft response too large")
    return json.loads(raw)


def finite(value, low, high):
    return value if type(value) in (int, float) and math.isfinite(value) and low <= value <= high else None


def clean_text(value, limit):
    return "".join(c for c in value.strip() if c.isascii() and c.isprintable())[:limit] if isinstance(value, str) else ""


def decode(payload, source, received):
    if not isinstance(payload, dict):
        raise ValueError("Invalid aircraft response")
    rows = payload.get("aircraft", payload.get("ac"))
    if rows is None and payload.get("total") == 0:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("Missing aircraft list")
    stamp = payload.get("now")
    if type(stamp) in (int, float) and math.isfinite(stamp):
        if stamp > 1e11:
            stamp /= 1000
        # Clamp future clocks, but do not resurrect cached old positions.
        base = min(received, stamp) if stamp > 1e9 else received
    else:
        base = received
    out = {}
    for a in rows[:10000]:
        if not isinstance(a, dict):
            continue
        ident = a.get("hex")
        if not isinstance(ident, str) or not re.fullmatch(r"~?[0-9a-fA-F]{6}", ident):
            continue
        lat, lon = finite(a.get("lat"), -90, 90), finite(a.get("lon"), -180, 180)
        age = finite(a.get("seen_pos", a.get("seen")), 0, MAX_AGE)
        if lat is None or lon is None or age is None or received - (base-age) > MAX_AGE:
            continue
        ident = ident.lower()
        alt = a.get("alt_baro", a.get("altitude"))
        alt = "ground" if alt == "ground" else finite(alt, -1500, 100000)
        if alt is None:
            alt = finite(a.get("alt_geom"), -1500, 100000)
        track = finite(a.get("track"), 0, 360)
        row = dict(id=ident, lat=round(lat, 5), lon=round(lon, 5),
                   callsign=clean_text(a.get("flight"), 12), registration=clean_text(a.get("r"), 12),
                   aircraft_type=clean_text(a.get("t"), 12), altitude=alt, track=track,
                   speed=finite(a.get("gs"), 0, 2000), observed_at=base-age, source=source)
        if ident not in out or out[ident]["observed_at"] < row["observed_at"]:
            out[ident] = row
    return list(out.values())[:MAX_AIRCRAFT]


def wrap(lon):
    return (lon + 180) % 360 - 180


def plan_regions(config):
    """Cover station extent with conservative <=250 NM circles, at most eight."""
    locs = [v.get("location") for v in config.get("station_metadata", {}).values()]
    locs = [p for p in locs if isinstance(p, (list, tuple)) and len(p) == 2
            and finite(p[0], -90, 90) is not None and finite(p[1], -180, 180) is not None]
    if not locs:
        return []
    lons = sorted((p[1]+360) % 360 for p in locs)
    gap, start = max(((lons[(i+1)%len(lons)] + (360 if i==len(lons)-1 else 0)-v,
                       lons[(i+1)%len(lons)]) for i,v in enumerate(lons)))
    west, east = start-.3, start+360-gap+.3
    south, north = max(-90,min(p[0] for p in locs)-.3), min(90,max(p[0] for p in locs)+.3)
    regions = []
    def split(w,s,e,n,depth=0):
        lat, lon = (s+n)/2, (w+e)/2
        # Upper bound along a meridian then a parallel, or conservative
        # Euclidean bound of local metric using maximum cosine over the box.
        cosine = math.cos(math.radians(0 if s<=0<=n else min(abs(s),abs(n))))
        dx, dy = (e-w)*30.05*cosine, (n-s)*30.05
        radius = math.ceil(math.hypot(dx,dy))+2
        if radius <= 250:
            regions.append((round(lat,5),round(wrap(lon),5),max(25,radius)))
        elif depth >= 3:
            raise ValueError("Aircraft region too large")
        elif dx >= dy:
            split(w,s,lon,n,depth+1); split(lon,s,e,n,depth+1)
        else:
            split(w,s,e,lat,depth+1); split(w,lat,e,n,depth+1)
    try:
        split(west,south,east,north)
    except ValueError:
        return []
    return regions


def network_request(source, region, c):
    lat,lon,nm = region
    route = f"/v2/lat/{lat}/lon/{lon}/dist/{nm}"
    if source == "lol":
        headers = {"x-api-key":c["lol_key"]} if c["lol_tier"]!="anonymous" else {}
        return "https://api.adsb.lol"+route, headers
    if c["exchange_kind"] == "direct":
        return "https://gateway.adsbexchange.com/api/aircraft"+route, {"X-Api-Key":c["exchange_key"]}
    host = "adsbexchange-com1.p.rapidapi.com"
    return "https://"+host+route+"/", {"X-RapidAPI-Key":c["exchange_key"], "X-RapidAPI-Host":host}


class PaidGate:
    """Persist the earliest next billable call across runtime restarts.
    One installation/key only; provider/account usage elsewhere is not known.
    Fail closed on unreadable or unwritable state.
    """
    def __init__(self, path):
        self.path = Path(path) if path else None

    def remaining(self):
        if self.path is None:
            raise OSError("No aircraft quota state directory")
        try:
            stamp = float(self.path.read_text())
        except FileNotFoundError:
            return 0
        if not math.isfinite(stamp) or stamp < 0 or stamp > time.time()+86400:
            raise ValueError("Invalid quota state")
        return max(0, stamp-time.time())

    def reserve(self, seconds):
        if self.path is None:
            raise OSError("No aircraft quota state directory")
        fd,tmp = tempfile.mkstemp(prefix=".aircraft-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w") as f:
                f.write(str(time.time()+seconds))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


class AircraftService:
    def __init__(self, config, stop, *, state_dir=None, fetch=fetch_json, start=True):
        self.c = normalize_config(config.get("aircraft", {}))
        self.stop, self.fetch = stop, fetch
        self.lock = threading.Lock()
        self.cache, self.status = {}, {}
        self.threads = []
        self.regions = plan_regions(config)
        self.gate = PaidGate(Path(state_dir)/"aircraft-exchange-next" if state_dir else None)
        if not self.c["enabled"]:
            return
        jobs = []
        if self.c["local_enabled"]:
            jobs += [("local",f"local{i}", [(url,{})],5) for i,url in enumerate(self.c["local_urls"]) if url]
        for source, interval in (("lol", LOL_INTERVAL[self.c["lol_tier"]]), ("exchange", EXCHANGE_INTERVAL)):
            if self.c[source+"_enabled"]:
                jobs.append((source,source,[network_request(source,r,self.c) for r in self.regions],interval))
        for source,key,requests,interval in jobs:
            self.status[key] = dict(source=source,state="waiting" if requests else "region unavailable",
                                    last_success=None, interval=interval*max(1,len(requests)))
            if start and requests:
                thread = threading.Thread(target=self._run, args=(source,key,requests,interval), daemon=True,
                                          name="aircraft-"+key)
                self.threads.append(thread)
                thread.start()

    def _run(self, source, key, requests, interval):
        index = 0
        failures = 0
        while not self.stop.is_set():
            delay = interval
            if source == "exchange":
                try:
                    remaining = self.gate.remaining()
                    if remaining:
                        with self.lock:
                            if self.status[key]["last_success"] is None:
                                self.status[key]["state"] = "waiting for quota window"
                        if self.stop.wait(remaining):
                            return
                    if self.stop.is_set():
                        return
                    self.gate.reserve(interval)
                except (OSError,ValueError):
                    with self.lock:
                        self.status[key]["state"] = "quota storage unavailable"
                    if self.stop.wait(60):
                        return
                    continue
            try:
                url,headers = requests[index]
                rows = decode(self.fetch(url,headers),source,time.time())
                with self.lock:
                    self.cache[(key,index)] = rows
                    self.status[key].update(state="ready",last_success=time.time())
                failures = 0
                index = (index+1)%len(requests)
            except Exception as exc:
                # Never store raw upstream errors (may contain API keys or URLs).
                failures += 1
                delay = max(interval, min(600, 5*2**min(failures,7)))
                state = "update failed"
                if isinstance(exc,HTTPError):
                    if exc.code == 429:
                        state = "rate limited"
                        try:
                            delay = max(delay, min(86400,int(exc.headers.get("Retry-After","60"))))
                        except (ValueError,TypeError):
                            delay = max(delay,300)
                    elif exc.code in (401,402,403):
                        state,delay = "authorization required",max(delay,1800)
                if source=="exchange" and delay>interval:
                    try:
                        self.gate.reserve(delay)
                    except (OSError,ValueError):
                        state="quota storage unavailable"
                        # Stop the worker rather than risk an early billable retry.
                        with self.lock:
                            self.status[key]["state"] = state
                        return
                with self.lock:
                    self.status[key]["state"] = state
            if self.stop.wait(delay):
                return

    def snapshot(self, guest=False, now=None):
        now = time.time() if now is None else now
        with self.lock:
            allowed = {k for k in LABELS if self.c["enabled"] and self.c[k+"_enabled"]
                       and (not guest or self.c["guest_"+k])}
            if not allowed:
                return {"enabled":False}
            statuses = [dict(v) for v in self.status.values() if v["source"] in allowed]
            merged = {}
            for rows in self.cache.values():
                for a in rows:
                    if a["source"] not in allowed or not 0<=now-a["observed_at"]<=MAX_AGE:
                        continue
                    old = merged.get(a["id"])
                    if old is None or a["observed_at"] > old["observed_at"]:
                        merged[a["id"]] = a
            aircraft = sorted(merged.values(),key=lambda a:a["observed_at"],reverse=True)[:MAX_AIRCRAFT]
            return {"enabled":True,"now":now,"max_age":MAX_AGE,"aircraft":aircraft,
                    "sources":statuses,"region_count":len(self.regions)}

