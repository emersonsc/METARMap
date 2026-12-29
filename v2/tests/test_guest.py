"""Guest opt-in and isolation checks; all weather is synthetic."""
from copy import deepcopy
import json
from pathlib import Path
import socket
import tempfile
import time
import threading
from unittest.mock import patch
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from config import defaults, validate, load
from guest import GuestServer, GuestView, PHASES, start_guest
from led import airport_color
from portal import SetupServer
from preflight import inspect
from tests_fixture import FakeAWC
from weather import WeatherStore


def settings():
    c = defaults()
    c["airports"] = {"1": "KGDW", "2": "CXHA", "3": "KOUT", "4": "KGDW", "5": "KHTL"}
    c["guest"].update(enabled=True, title="Great Lakes", access="local")
    c["station_metadata"] = {"KOUT": {"name": "Offline station", "location": [45, -84]}}
    return validate(c)


def unused_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.config = settings()
        self.checked = inspect(self.config, client=FakeAWC())
        self.store = WeatherStore()
        self.store.update(self.checked.observations, self.checked.report["checked_at"])

    def test_old_config_disabled_and_no_listener(self):
        c = defaults()
        del c["guest"]
        del c["station_metadata"]
        c = validate(c)
        self.assertFalse(c["guest"]["enabled"])
        self.assertIsNone(start_guest(c, self.store))

    def test_config_validation_and_metadata_pruning(self):
        for bad in ({"enabled": 1}, {"port": 80}, {"access": "public"}, {"title": ""}):
            c = settings()
            c["guest"].update(bad)
            with self.assertRaises(ValueError):
                validate(c)
        c = settings()
        c["station_metadata"]["ZZZZ"] = {"location": [44, -84]}
        c["station_metadata"]["KGDW"] = {"location": [124, 10]}
        validated = validate(c)
        self.assertNotIn("ZZZZ", validated["station_metadata"])
        self.assertNotIn("location", validated["station_metadata"]["KGDW"])

    def test_guest_uses_same_colors_and_one_station_per_code(self):
        view = GuestView(self.config, self.store)
        data = view.snapshot()
        self.assertEqual(data["title"], "Great Lakes")
        self.assertEqual(len(data["stations"]), 4)
        for code, station in data["stations"].items():
            expected = [airport_color(self.config, self.store.snapshot().get(code), data["now"], p, t)
                        for p, t in PHASES]
            self.assertEqual(station["frames"], expected)
        self.assertEqual(data["stations"]["CXHA"]["category"], "PARTIAL")
        self.assertEqual(data["stations"]["CXHA"]["wind_alert"], "wind")
        self.assertEqual(data["stations"]["KGDW"]["wind_alert"], "high")
        self.assertEqual(data["stations"]["KHTL"]["category"], "STALE")
        self.assertIsNone(data["stations"]["KHTL"]["wind_alert"])
        self.assertEqual(data["stations"]["KOUT"]["location"], [45, -84])
        self.assertEqual(data["stations"]["KOUT"]["category"], "UNKNOWN")
        for key in ("config", "hardware", "brightness", "token", "airports", "legend"):
            self.assertNotIn(key, data)

    def test_runtime_waiting_and_health_redaction(self):
        store = WeatherStore()
        view = GuestView(self.config, store)
        self.assertEqual(view.snapshot()["weather"]["state"], "waiting")
        self.assertEqual(view.snapshot()["stations"]["KOUT"]["location"], [45, -84])
        from weather import FetchCycle
        store.apply_cycle(FetchCycle(total_batches=1, failures=["private internal diagnostic"]), time.time())
        data = view.snapshot()
        self.assertEqual(data["weather"]["state"], "error")
        self.assertNotIn("private internal diagnostic", json.dumps(data))

    def test_allowlist_and_http_methods(self):
        server = GuestServer(self.config, self.store, port=0)
        try:
            for path in ("", "guest.js", "guest.css", "map_layers.js", "basemap.json", "api/state"):
                with urlopen(server.url+path, timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(r.read())
                    self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
            for path in ("api/config", "api/session", "portal_session.js", "board", "config.json", "api/board/state",
                         "api/check/status", "../portal.py", "api/state?secret=1"):
                with self.assertRaises(HTTPError) as cm:
                    urlopen(server.url+path, timeout=3)
                self.assertEqual(cm.exception.code, 404)
                cm.exception.close()
            for method in ("POST", "PUT", "DELETE", "PATCH"):
                with self.assertRaises(HTTPError) as cm:
                    urlopen(Request(server.url+"api/save", method=method, data=b"{}"), timeout=3)
                self.assertEqual(cm.exception.code, 405)
                cm.exception.close()
            self.assertEqual(server.server_address[0], "127.0.0.1")
        finally:
            server.close()
        with self.assertRaises(URLError):
            urlopen(server.url, timeout=1)

    def test_wizard_save_returns_guest_url_and_preserves_locations(self):
        c = settings()
        c["guest"]["port"] = unused_port()
        with tempfile.TemporaryDirectory() as tmp, SetupServer(0, Path(tmp)/"config.json") as server, \
                patch("portal.inspect", side_effect=lambda c, p: inspect(c, p, FakeAWC())):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}/api/"
            def post(path, data):
                r = Request(base + path, data=json.dumps(data).encode(),
                            headers={"Content-Type": "application/json", "X-Setup-Token": server.token})
                with urlopen(r, timeout=5) as response:
                    return json.load(response)
            try:
                job = post("check/start", {"config": c})
                for _ in range(100):
                    job = post("check/status", {"id": job["id"]})
                    if job["state"] != "running":
                        break
                    time.sleep(.01)
                self.assertEqual(job["state"], "complete")
                saved = post("save", {"config": c, "check_id": job["id"],
                                      "acknowledge": True, "apply_board": True})
                self.assertTrue(saved["board_applied"])
                self.assertIsNone(saved["guest_error"])
                data = load(Path(tmp)/"config.json")
                self.assertEqual(data["station_metadata"]["KOUT"]["location"], [45, -84])
                self.assertTrue(data["guest"]["enabled"])
                with urlopen(saved["guest_url"]+"api/state", timeout=3) as r:
                    self.assertEqual(json.load(r)["stations"]["KOUT"]["location"], [45, -84])
                post("board/stop", {})
                with self.assertRaises(URLError):
                    urlopen(saved["guest_url"], timeout=1)
            finally:
                server.shutdown()
                thread.join(5)

    def test_portal_apply_disable_and_port_conflict(self):
        c = settings()
        c["guest"]["port"] = unused_port()
        with tempfile.TemporaryDirectory() as tmp, SetupServer(0, Path(tmp)/"config.json") as server:
            url, error = server.apply_board(c, self.checked)
            self.assertIsNone(error)
            self.assertIs(server.guest.view.store, server.board.store)
            with urlopen(url+"api/state", timeout=3) as r:
                self.assertEqual(json.load(r)["title"], "Great Lakes")
            disabled = deepcopy(c)
            disabled["guest"]["enabled"] = False
            old = server.board
            self.assertEqual(server.apply_board(disabled, self.checked), (None, None))
            self.assertTrue(old.stop_event.is_set())
            self.assertFalse(server.board.stop_event.is_set())
            with self.assertRaises(URLError):
                urlopen(url, timeout=1)
            # In-use port is reported, but board is still running.
            with HTTPPort() as sock:
                c["guest"]["port"] = sock.getsockname()[1]
                url, error = server.apply_board(c, self.checked)
                self.assertIsNone(url)
                self.assertIn("could not start", error)
                self.assertFalse(server.board.stop_event.is_set())


class HTTPPort:
    def __enter__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        return self.sock

    def __exit__(self, *_):
        self.sock.close()
