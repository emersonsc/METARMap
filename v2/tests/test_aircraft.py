import gzip
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from aircraft import AircraftService, PaidGate, decode, fetch_json, network_request, plan_regions, normalize_config
from config import defaults, validate
from guest import GuestView
from weather import WeatherStore
from virtual_board import BoardView
from radar_service import RadarService

NOW=1798560000
ROW={"hex":"abcdef","lat":44.2,"lon":-84.2,"flight":" N123AB ","alt_baro":5200,"gs":120,"track":270,"seen_pos":4}
def c():
    cfg=defaults()
    cfg["airports"]={"1":"KAAA","2":"KBBB"}
    cfg["station_metadata"]={"KAAA":{"location":[41.4,-92]},"KBBB":{"location":[47.4,-82]}}
    cfg["aircraft"].update(enabled=True,local_urls=["http://piaware.local/skyaware/data/aircraft.json",""],lol_enabled=True,lol_tier="feeder",lol_key="private-test-key")
    return validate(cfg)

class AircraftTests(unittest.TestCase):
    def test_validation_migration(self):
        cfg=defaults();del cfg["aircraft"]
        self.assertFalse(validate(cfg)["aircraft"]["enabled"])
        for url in ["file:///tmp/aircraft.json","http://user:pass@local/aircraft.json","https://example.com/aircraft.json?key=1","http://localhost:99999/aircraft.json","http://localhost/path"]:
            with self.assertRaises(ValueError):
                normalize_config({"enabled":True,"local_urls":[url,""]})
        with self.assertRaises(ValueError):
            normalize_config({"enabled":True,"local_enabled":False,"lol_enabled":True,"lol_tier":"feeder"})
        with self.assertRaises(ValueError):
            normalize_config({"enabled":True,"local_enabled":False,"exchange_enabled":True})

    def test_decode_both_formats_stale_and_malformed(self):
        payload={"now":NOW,"aircraft":[ROW,dict(ROW,hex="bad"),dict(ROW,hex="aaaaaa",lat=float("nan")),dict(ROW,hex="bbbbbb",seen_pos=121),dict(ROW,hex="cccccc",alt_baro="ground")]}
        rows=decode(payload,"local",NOW)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["callsign"],"N123AB")
        self.assertEqual(rows[0]["observed_at"],NOW-4)
        self.assertEqual(rows[1]["altitude"],"ground")
        self.assertEqual(decode({"now":NOW*1000,"ac":[ROW]},"lol",NOW)[0]["observed_at"],NOW-4)
        self.assertEqual(decode({"now":NOW-300,"ac":[ROW]},"lol",NOW),[])
        with self.assertRaises(ValueError):decode({"error":"bad key"},"lol",NOW)

    def test_region_and_request_headers(self):
        regions=plan_regions(c())
        self.assertGreater(len(regions),1)
        self.assertLessEqual(len(regions),8)
        self.assertTrue(all(0<r[2]<=250 for r in regions))
        cfg=c()["aircraft"]
        url,h=network_request("lol",regions[0],cfg)
        self.assertTrue(url.startswith("https://api.adsb.lol/v2/lat/"))
        self.assertEqual(h["x-api-key"],cfg["lol_key"])
        cfg.update(exchange_key="private-exchange-key")
        url,h=network_request("exchange",regions[0],cfg)
        self.assertTrue(url.startswith("https://adsbexchange-com1.p.rapidapi.com/v2/"))
        self.assertEqual(h["X-RapidAPI-Key"],cfg["exchange_key"])
        cfg["exchange_kind"]="direct"
        self.assertIn("gateway.adsbexchange.com/api/aircraft/v2/",network_request("exchange",regions[0],cfg)[0])
        self.assertEqual(plan_regions(defaults()),[])

    def test_dedup_expiry_and_guest_filter(self):
        cfg=c()
        cfg["aircraft"]["guest_local"]=True
        stop=threading.Event()
        service=AircraftService(cfg,stop,start=False)
        service.cache[("local0",0)]=decode({"now":NOW,"aircraft":[ROW]},"local",NOW)
        service.cache[("lol",0)]=decode({"now":NOW,"ac":[dict(ROW,seen_pos=1),dict(ROW,hex="bbbbbb")]},"lol",NOW)
        admin=service.snapshot(now=NOW)
        guest=service.snapshot(guest=True,now=NOW)
        self.assertEqual(len(admin["aircraft"]),2)
        self.assertEqual(admin["aircraft"][0]["source"],"lol")
        self.assertEqual(len(guest["aircraft"]),1)
        self.assertEqual(guest["aircraft"][0]["source"],"local")
        self.assertNotIn("private-test-key",json.dumps(admin))
        self.assertNotIn("piaware.local",json.dumps(guest))
        self.assertEqual(service.snapshot(now=NOW+121)["aircraft"],[])
        with patch("aircraft.time.time",return_value=NOW):
            self.assertEqual(len(GuestView(cfg,WeatherStore(),aircraft=service).snapshot()["aircraft"]["aircraft"]),1)
            self.assertEqual(len(BoardView(cfg,WeatherStore(),RadarService(cfg,stop),aircraft=service).snapshot()["aircraft"]["aircraft"]),2)

    def test_paid_gate_persists_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"quota"
            with patch("aircraft.time.time",return_value=NOW):
                gate=PaidGate(path)
                self.assertEqual(gate.remaining(),0)
                gate.reserve(330)
                self.assertEqual(PaidGate(path).remaining(),330)
                path.write_text("malformed")
                with self.assertRaises(ValueError):gate.remaining()
        with self.assertRaises(OSError):PaidGate(None).remaining()

    def test_gzip_no_redirect_and_worker(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                if self.path=="/redirect/aircraft.json":
                    self.send_response(302);self.send_header("Location","/aircraft.json");self.end_headers();return
                body=gzip.compress(json.dumps({"now":time.time(),"aircraft":[ROW]}).encode())
                self.send_response(200);self.send_header("Content-Encoding","gzip");self.end_headers();self.wfile.write(body)
        server=HTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        stop=threading.Event()
        try:
            base=f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(len(fetch_json(base+"/aircraft.json")["aircraft"]),1)
            with self.assertRaises(HTTPError):fetch_json(base+"/redirect/aircraft.json")
            cfg=c();cfg["aircraft"].update(local_urls=[base+"/aircraft.json",""],lol_enabled=False)
            svc=AircraftService(cfg,stop)
            deadline=time.monotonic()+3
            while time.monotonic()<deadline and not svc.snapshot()["aircraft"]:time.sleep(.025)
            self.assertEqual(len(svc.snapshot()["aircraft"]),1)
            self.assertEqual(svc.snapshot()["sources"][0]["state"],"ready")
        finally:
            stop.set()
            server.shutdown();server.server_close();thread.join()
