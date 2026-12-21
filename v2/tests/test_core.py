import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from config import defaults, validate, legend_positions, import_airports, save, load
from weather import Observation, parse, category, fetch, WeatherStore
from led import frame, limit_frame, OFF, airport_color
from portal import SetupServer
import threading
import urllib.request
import urllib.error


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.c = defaults()
        self.c["legend"]["location"] = "end"

    def test_180_layout(self):
        self.assertEqual(list(legend_positions(self.c).values()), list(range(174, 181)))
        self.c["airports"] = {str(i): "KCAD" for i in range(1, 174)}
        self.assertEqual(len(validate(self.c)["airports"]), 173)

    def test_beginning(self):
        self.c["legend"]["location"] = "beginning"
        self.assertEqual(list(legend_positions(self.c).values()), list(range(1, 8)))
        self.assertEqual(import_airports(self.c, "KCAD\nNULL\nKHTL\n"), {"8": "KCAD", "10": "KHTL"})

    def test_custom(self):
        self.c["legend"] = {"location": "custom", "items": ["VFR", "IFR"], "positions": {"VFR": 5, "IFR": 8}}
        self.assertEqual(legend_positions(validate(self.c)), {"VFR": 5, "IFR": 8})

    def test_custom_duplicates(self):
        self.c["legend"] = {"location": "custom", "items": ["VFR", "IFR"], "positions": {"VFR": 5, "IFR": 5}}
        with self.assertRaises(ValueError):
            validate(self.c)

    def test_none(self):
        self.c["legend"]["location"] = "none"
        self.assertEqual(legend_positions(self.c), {})

    def test_overlap(self):
        self.c["airports"]["174"] = "KCAD"
        with self.assertRaisesRegex(ValueError, "overlaps"):
            validate(self.c)

    def test_out_of_range(self):
        self.c["airports"]["181"] = "KCAD"
        with self.assertRaises(ValueError):
            validate(self.c)

    def test_too_small(self):
        self.c["hardware"]["led_count"] = 5
        with self.assertRaises(ValueError):
            validate(self.c)

    def test_spi_conflict(self):
        self.c["display"]["type"] = "ssd1351"
        self.c["display"]["dc"] = 18
        with self.assertRaisesRegex(ValueError, "GPIO conflict"):
            validate(self.c)

    def test_all_displays(self):
        for p in ("none", "ssd1306", "ssd1309", "ssd1351", "st7796"):
            self.c["display"]["type"] = p
            validate(self.c)

    def test_save_load_and_failed_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"config.json"
            save(p, self.c)
            self.assertEqual(load(p), validate(self.c))
            prior = p.read_bytes()
            self.c["hardware"]["led_count"] = -1
            with self.assertRaises(ValueError):
                save(p, self.c)
            self.assertEqual(p.read_bytes(), prior)

    def test_nonfinite_budget(self):
        self.c["hardware"]["led_budget_amps"] = float("nan")
        with self.assertRaises(ValueError):
            validate(self.c)


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.row = {"icaoId":"KCAD","obsTime":self.now-10,"fltCat":"MVFR",
                    "wspd":20,"wgst":28,"rawOb":"METAR KCAD 211400Z 27020G28KT 10SM OVC025",
                    "altim":1013.25,"visib":"10+","clouds":[{"cover":"OVC","base":2500}]}
        self.c = defaults()

    def obs(self, **kwargs):
        return parse([self.row | kwargs], {"KCAD"})["KCAD"]

    def test_parse(self):
        o = self.obs()
        self.assertEqual(o.category, "MVFR")
        self.assertEqual(o.visibility, "10+")
        self.assertAlmostEqual(o.altimeter_inhg, 29.92, places=2)
        self.assertEqual(o.clouds, (("OVC", 2500.0),))

    def test_latest_and_invalid(self):
        reports = parse([self.row, {}, self.row | {"obsTime":self.now-30,"fltCat":"IFR"}], {"KCAD"})
        self.assertEqual(reports["KCAD"].category, "MVFR")

    def test_staleness(self):
        o = self.obs()
        w = self.c["weather"]
        self.assertEqual(category(o,self.now,w),"MVFR")
        self.assertEqual(category(o,self.now+90*60,w),"STALE")
        self.assertEqual(category(o,self.now+180*60,w),"UNKNOWN")
        self.assertEqual(category(None,self.now,w),"UNKNOWN")

    def test_no_substitution(self):
        self.c["airports"]={"1":"KCAD","2":"KHTL"}
        f=frame(self.c,{"KCAD":self.obs()},self.now,0)
        self.assertEqual(f[0],(0,0,255))
        self.assertEqual(f[1],tuple(self.c["colors"]["UNKNOWN"]))
        self.assertEqual(f[2],OFF)

    def test_store_does_not_regress(self):
        store=WeatherStore()
        store.update({"KCAD":self.obs()})
        store.update({"KCAD":self.obs(obsTime=self.now-30,fltCat="IFR")})
        self.assertEqual(store.snapshot()["KCAD"].category,"MVFR")
        store.update({})
        self.assertIn("KCAD",store.snapshot())

    def test_thunder_and_wind_separate(self):
        o=self.obs(wxString="-TSRA")
        self.assertTrue(o.thunder)
        self.assertEqual(airport_color(self.c,o,self.now,0),(0,0,255))
        self.assertEqual(airport_color(self.c,o,self.now,1),(255,255,255))
        self.assertEqual(airport_color(self.c,o,self.now,2),(255,255,0))

    def test_tsno(self):
        self.assertFalse(self.obs(rawOb="METAR KCAD RMK TSNO").thunder)

    def test_station_identifier_not_thunder(self):
        r=self.row | {"icaoId":"KTTS","rawOb":"METAR KTTS 211400Z 27010KT 10SM CLR"}
        self.assertFalse(parse([r],{"KTTS"})["KTTS"].thunder)

    def test_missing_category_and_nonfinite(self):
        self.assertEqual(self.obs(fltCat=None,wspd="NaN").category,"UNKNOWN")
        self.assertIsNone(self.obs(wspd="NaN").wind)

    def test_batched_requests_204(self):
        class Empty:
            status=204
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch("weather.urlopen",return_value=Empty()) as request, patch("weather.time.sleep"):
            self.assertEqual(fetch({f"K{i:03}" for i in range(173)}),{})
            self.assertEqual(request.call_count,2)
            self.assertIn("format=json",request.call_args.args[0].full_url)


class PowerTests(unittest.TestCase):
    def test_all_white_cap(self):
        c=defaults()
        output,amps,scale=limit_frame([(255,255,255)]*180,c,1)
        self.assertLessEqual(amps,5.5)
        self.assertLess(scale,1)
        self.assertEqual(len(output),180)

    def test_upgraded_psu(self):
        c=defaults()
        c["hardware"]["led_budget_amps"]=12
        output,amps,scale=limit_frame([(255,255,255)]*180,c,1)
        self.assertAlmostEqual(amps,10.98)
        self.assertEqual(scale,1)
        self.assertEqual(output[0],(255,255,255))

    def test_zero_brightness_idle(self):
        c=defaults()
        output,amps,_=limit_frame([(255,255,255)]*180,c,0)
        self.assertTrue(all(rgb==OFF for rgb in output))
        self.assertAlmostEqual(amps,.18)


class PortalTests(unittest.TestCase):
    def test_save_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config.json"
            with SetupServer(0,path) as server:
                worker=threading.Thread(target=server.serve_forever,daemon=True)
                worker.start()
                base=f"http://127.0.0.1:{server.server_address[1]}"
                try:
                    with urllib.request.urlopen(base+"/api/config",timeout=5) as r:
                        result=json.load(r)
                    c=result["config"]
                    c["legend"]["location"]="end"
                    c["airports"]={"1":"KCAD"}
                    def post(route, data, token):
                        req=urllib.request.Request(base+"/api/"+route,data=json.dumps(data).encode(),
                            headers={"Content-Type":"application/json","X-Setup-Token":token})
                        with urllib.request.urlopen(req,timeout=5) as response:
                            return json.load(response)
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post("save",{"config":c},"wrong")
                    self.assertEqual(err.exception.code,403)
                    self.assertFalse(path.exists())
                    self.assertTrue(post("save",{"config":c},result["token"])["saved"])
                    self.assertEqual(load(path)["airports"],{"1":"KCAD"})
                    c["airports"]["174"]="KHTL"
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post("save",{"config":c},result["token"])
                    self.assertEqual(err.exception.code,400)
                    self.assertEqual(load(path)["airports"],{"1":"KCAD"})
                finally:
                    server.shutdown()
                    worker.join(timeout=5)


if __name__=="__main__":
    unittest.main()
