"""Optional read-only geographic guest service, sharing the active weather store.

No control, configuration, setup token, file upload or proxy endpoints.
The built-in HTTP listener is intended for local/trusted LAN testing or a
protected reverse proxy, not direct Internet exposure.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import logging
import re
from pathlib import Path
import threading
import time

from led import airport_color
from preflight import coordinates
from weather import category

LOG = logging.getLogger(__name__)
ASSETS = Path(__file__).parent
PHASES = ((0, 0), (1, 0), (1, .25), (2, 0))
CATEGORIES = ("VFR", "MVFR", "IFR", "LIFR", "PARTIAL", "STALE", "UNKNOWN")


class GuestView:
    """Small allowlisted snapshot. Never return the complete configuration."""
    def __init__(self, config, store, radar=None, aircraft=None):
        self.config = config
        self.store = store
        self.radar = radar
        self.aircraft = aircraft
        self.codes = sorted(set(config["airports"].values()))
        self.metadata = dict(config.get("station_metadata", {}))
        self.last_encoded = None
        self.encoded_at = -float("inf")

    def snapshot(self):
        c = self.config
        now, mono = time.time(), time.monotonic()
        reports, health = self.store.snapshot_status()
        stations = {}
        for code in self.codes:
            obs = reports.get(code)
            prior = self.metadata.get(code, {})
            loc = coordinates(obs.latitude, obs.longitude) if obs else None
            if loc:
                prior = {**prior, "location": loc, "name": obs.name}
                self.metadata[code] = prior
            state = category(obs, now, c["weather"])
            colors = [airport_color(c, obs, now, phase, elapsed) for phase, elapsed in PHASES]
            active = state not in ("STALE", "UNKNOWN")
            peak = max((x for x in (obs.wind, obs.gust) if x is not None), default=0) if obs else 0
            w = c["weather"]
            wind_alert = None
            if active and w["wind_animation"]:
                if peak >= w["high_wind_knots"]:
                    wind_alert = "high"
                elif peak >= w["wind_knots"] or (w["gust_always"] and obs.gust is not None and obs.gust > 0):
                    wind_alert = "wind"
            stations[code] = {
                "name": obs.name if obs else prior.get("name", code),
                "location": prior.get("location"), "category": state,
                "frames": colors, "observed_at": obs.epoch if obs else None,
                "raw": obs.raw if obs else "", "direction": obs.direction if obs else None,
                "wind": obs.wind if obs else None, "gust": obs.gust if obs else None,
                "visibility": obs.visibility if obs else None,
                "temperature": obs.temperature if obs else None,
                "dewpoint": obs.dewpoint if obs else None,
                "altimeter_inhg": obs.altimeter_inhg if obs else None,
                "clouds": obs.clouds if obs else (),
                "weather": obs.weather if obs else "",
                "thunder": bool(obs and obs.thunder),
                "thunder_alert": bool(active and obs.thunder and w["thunder_animation"]),
                "wind_alert": wind_alert,
            }
        period = c["weather"]["phase_seconds"]
        return {
            "title": c["guest"]["title"], "now": now, "stations": stations,
            "radar": self.radar.metadata() if self.radar else {"enabled":False},
            "aircraft": self.aircraft.snapshot(guest=True) if self.aircraft else {"enabled":False},
            "colors": {key:c["colors"][key] for key in (*CATEGORIES, "THUNDER", "HIGH_WIND")},
            "phase_seconds": period, "cycle_offset": mono % (3*period),
            "alert_effects": {"wind": c["weather"]["wind_animation"],
                              "wind_effect": c["weather"]["wind_effect"],
                              "thunder": c["weather"]["thunder_animation"]},
            "weather": {
                "last_success": health["last_success"], "last_complete": health["last_complete"],
                "state": ("partial" if health["partial"] else "error") if health["error"]
                         else "ready" if health["last_complete"] is not None else "waiting",
            },
        }

    def encoded(self):
        # One rendered snapshot per second, regardless of how many guests visit.
        now = time.monotonic()
        if now - self.encoded_at >= 1:
            self.last_encoded = json.dumps(self.snapshot(), allow_nan=False, separators=(",", ":")).encode()
            self.encoded_at = now
        return self.last_encoded


class GuestHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_):
        pass  # Polling should not flood the owner's logs.

    def respond(self, status, body, content_type="application/json", cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data: https://tiles.arcgis.com; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; object-src 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        # Exact allowlist; never use URL paths to resolve filesystem names.
        if self.path == "/api/state":
            self.respond(200, self.server.view.encoded())
        elif (match := re.fullmatch(r"/api/radar/frame/([0-9a-f]{16})/([0-9]{1,12})", self.path)):
            radar = self.server.view.radar
            png = radar.image(match[1], int(match[2])) if radar else None
            if png:
                self.respond(200, png, "image/png", "private, no-cache")
            else:
                self.respond(404, b'{"error":"Radar frame unavailable"}')
        elif self.path in self.server.assets:
            data, mime, cache = self.server.assets[self.path]
            self.respond(200, data, mime, cache)
        else:
            self.respond(404, b'{"error":"Not found"}')

    do_HEAD = do_GET

    def reject_write(self):
        self.respond(405, b'{"error":"Read-only guest map"}')

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = reject_write


class GuestServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, config, store, port=None, radar=None, aircraft=None):
        self.view = GuestView(config, store, radar, aircraft)
        self.assets = {
            "/": ((ASSETS / "guest.html").read_bytes(), "text/html; charset=utf-8", "no-cache"),
            "/aircraft_overlay.js": ((ASSETS / "aircraft_overlay.js").read_bytes(), "text/javascript; charset=utf-8", "no-cache"),
            "/map_layers.js": ((ASSETS / "map_layers.js").read_bytes(), "text/javascript; charset=utf-8", "no-cache"),
            "/radar_overlay.js": ((ASSETS / "radar_overlay.js").read_bytes(), "text/javascript; charset=utf-8", "no-cache"),
            "/guest.js": ((ASSETS / "guest.js").read_bytes(), "text/javascript; charset=utf-8", "no-cache"),
            "/guest.css": ((ASSETS / "guest.css").read_bytes(), "text/css; charset=utf-8", "no-cache"),
            "/basemap.json": ((ASSETS / "basemap.json").read_bytes(), "application/geo+json", "public, max-age=3600"),
        }
        bind = "127.0.0.1" if config["guest"]["access"] == "local" else "0.0.0.0"
        super().__init__((bind, config["guest"]["port"] if port is None else port), GuestHandler)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True, name="guest-http")
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/"

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=6)


def start_guest(config, store, radar=None, aircraft=None):
    if not config["guest"]["enabled"]:
        return None
    return GuestServer(config, store, radar=radar, aircraft=aircraft)
