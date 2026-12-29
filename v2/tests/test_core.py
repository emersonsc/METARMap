import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from config import defaults, validate, legend_positions, import_airports, save, load
from weather import Observation, parse, category, fetch, WeatherStore
from led import frame, limit_frame, OFF, airport_color, legend_color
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

    def test_reverse_preserves_gaps_and_legend(self):
        self.c["hardware"]["led_count"] = 6
        self.c["legend"] = {"location": "custom", "items": ["VFR", "IFR"],
                            "positions": {"VFR": 2, "IFR": 4}}
        lines = "KCAD\nNULL\nKHTL\nKGDW\n"
        self.assertEqual(import_airports(self.c, lines, reverse=True),
                         {"1": "KGDW", "3": "KHTL", "6": "KCAD"})
        self.assertEqual(import_airports(self.c, lines),
                         {"1": "KCAD", "5": "KHTL", "6": "KGDW"})
        self.assertEqual(legend_positions(self.c), {"VFR": 2, "IFR": 4})
        with self.assertRaises(ValueError):
            import_airports(self.c, lines, reverse="false")
        with self.assertRaises(ValueError):
            import_airports(self.c, lines+"CYZE\n", reverse=True)

    def test_great_lakes_reverse_legend_first(self):
        self.c["hardware"]["led_count"] = 184
        self.c["legend"]["location"] = "beginning"
        self.c["legend"]["items"] = ["VFR", "MVFR", "IFR", "LIFR", "THUNDER",
                                     "WIND", "HIGH_WIND", "STALE", "UNKNOWN", "PARTIAL"]
        lines = (Path(__file__).resolve().parent.parent / "examples/great-lakes-airports.txt").read_text()
        mapping = import_airports(self.c, lines, reverse=True)
        self.assertEqual(len(mapping), 174)
        self.assertEqual(mapping["11"], "CYZE")
        self.assertEqual(mapping["12"], "KDRM")
        self.assertEqual(mapping["31"], "KGDW")
        self.assertEqual(mapping["32"], "KHTL")
        self.assertEqual(mapping["184"], "KMLI")
        self.c["airports"] = mapping
        self.assertEqual(len(validate(self.c)["airports"]), 174)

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

    def test_legacy_palette_migration_preserves_mapping(self):
        old = copy.deepcopy(self.c)
        old["colors"].pop("PARTIAL")
        old["colors"]["VFR"] = [1, 2, 3]
        old["weather"]["wind_effect"] = "fade"
        old["airports"] = {"173": "KBTL"}
        updated = validate(old)
        self.assertEqual(updated["colors"]["PARTIAL"], [0, 255, 255])
        self.assertEqual(updated["colors"]["VFR"], [1, 2, 3])
        self.assertEqual(updated["weather"]["wind_effect"], "fade")
        self.assertEqual(updated["airports"], old["airports"])
        self.assertEqual(legend_positions(updated), legend_positions(old))
        self.assertNotIn("PARTIAL", old["colors"])

    def test_optional_partial_legend_and_custom_color(self):
        self.c["hardware"]["led_count"] = 181
        self.c["legend"]["items"].append("PARTIAL")
        self.c["colors"]["PARTIAL"] = [20, 210, 220]
        self.c["airports"] = {"173": "KBTL"}
        c = validate(self.c)
        self.assertEqual(legend_positions(c)["PARTIAL"], 181)
        self.assertEqual(frame(c, {}, time.time(), 0)[180], (20, 210, 220))
        self.c["colors"]["PARTIAL"] = [256, 0, 0]
        with self.assertRaises(ValueError):
            validate(self.c)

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
        self.assertEqual(self.obs(fltCat=None,wspd="NaN").category,"PARTIAL")
        self.assertIsNone(self.obs(wspd="NaN").wind)

    def partial(self, **kwargs):
        # Representative actual CXHA-style report without ceiling or visibility.
        row = {"icaoId":"CXHA", "obsTime":self.now-10,
               "wspd":8, "wdir":260, "temp":5.8, "dewp":-3.6, "slp":1016.1,
               "rawOb":"METAR CXHA 211800Z AUTO 26008KT 06/M04 RMK AO1 SLP161"}
        return parse([row | kwargs], {"CXHA"})["CXHA"]

    def test_partial_actual_weather_and_pressure(self):
        obs = self.partial()
        self.assertEqual(obs.category, "PARTIAL")
        self.assertEqual(obs.sea_level_hpa, 1016.1)
        self.assertEqual(obs.visibility, "—")
        self.assertEqual(category(obs, self.now, self.c["weather"]), "PARTIAL")
        self.assertEqual(airport_color(self.c, obs, self.now, 0), (0, 255, 255))
        self.assertEqual(airport_color(self.c, obs, self.now, 2), (0, 255, 255))

    def test_partial_wind_and_lightning(self):
        obs = self.partial(wspd=20, wgst=20, rawOb="METAR CXHA 211800Z AUTO 26020KT RMK LTG DSNT")
        self.assertTrue(obs.thunder)
        self.assertEqual(airport_color(self.c, obs, self.now, 0), (0, 255, 255))
        for t in (0.05, 0.55):
            self.assertEqual(airport_color(self.c, obs, self.now, 1, t), (255, 255, 255))
            self.assertEqual(legend_color(self.c, "THUNDER", 1, t), (255, 255, 255))
        for t in (0.25, 0.8):
            self.assertEqual(airport_color(self.c, obs, self.now, 1, t), (0, 255, 255))
            self.assertEqual(legend_color(self.c, "THUNDER", 1, t), OFF)
        self.assertEqual(airport_color(self.c, obs, self.now, 2), OFF)
        self.c["weather"]["wind_effect"] = "fade"
        self.assertEqual(airport_color(self.c, obs, self.now, 2), (0, 85, 85))
        high = self.partial(wgst=30)
        self.assertEqual(airport_color(self.c, high, self.now, 2), (255, 255, 0))

    def test_partial_disabled_and_stale_alerts(self):
        obs = self.partial(wgst=35, wxString="VCTS")
        self.assertEqual(airport_color(self.c, obs, self.now+90*60, 1),
                         tuple(self.c["colors"]["STALE"]))
        self.assertEqual(airport_color(self.c, obs, self.now+180*60, 2),
                         tuple(self.c["colors"]["UNKNOWN"]))
        self.c["weather"]["thunder_animation"] = False
        self.c["weather"]["wind_animation"] = False
        self.c["colors"]["PARTIAL"] = [3, 80, 93]
        self.assertEqual(airport_color(self.c, obs, self.now, 1), (3,80,93))
        self.assertEqual(airport_color(self.c, obs, self.now, 2), (3,80,93))

    def test_empty_and_nil_are_unknown(self):
        rows = [{"icaoId":"CXHA","obsTime":self.now-5},
                {"icaoId":"CXHA","obsTime":self.now-5,"rawOb":"METAR CXHA 211800Z NIL"}]
        for row in rows:
            obs = parse([row], {"CXHA"})["CXHA"]
            self.assertEqual(obs.category, "UNKNOWN")
            self.assertEqual(category(obs, self.now+100*60, self.c["weather"]), "UNKNOWN")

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

    def test_presence_dimming_after_current_limit_and_nonzero_floor(self):
        c=defaults()
        raw=[(255,255,255)]*180
        normal,normal_amps,normal_scale=limit_frame(raw,c,1)
        dimmed,dim_amps,dim_scale=limit_frame(raw,c,1,.2)
        self.assertAlmostEqual(dim_scale,normal_scale*.2)
        self.assertLess(dim_amps,normal_amps)
        self.assertLessEqual(dim_amps,c["hardware"]["led_budget_amps"])
        low=[(80,80,80),(0,0,255),OFF]
        normal,_,_=limit_frame(low,c,.02)
        dimmed,_,_=limit_frame(low,c,.02,.2)
        self.assertEqual(dimmed,[(1,1,1),(0,0,1),OFF])
        self.assertTrue(all(type(v) is int for rgb in dimmed for v in rgb))
        self.assertTrue(all(a <= b for dim,norm in zip(dimmed,normal) for a,b in zip(dim,norm)))
        self.assertEqual(limit_frame(low,c,0,.2)[0],[OFF]*3)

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
                    self.assertIn("PARTIAL", result["legendItems"])
                    c["colors"]["PARTIAL"] = [12, 120, 200]
                    c["legend"]["location"]="end"
                    c["airports"]={"1":"KCAD"}
                    def post(route, data, token):
                        req=urllib.request.Request(base+"/api/"+route,data=json.dumps(data).encode(),
                            headers={"Content-Type":"application/json","X-Setup-Token":token})
                        with urllib.request.urlopen(req,timeout=5) as response:
                            return json.load(response)
                    imported = post("import", {"config": c, "lines": "KCAD\nNULL\nKHTL",
                                               "reverse": True}, result["token"])
                    self.assertEqual(imported["airports"], {"1": "KHTL", "3": "KCAD"})
                    self.assertFalse(path.exists())  # Import is a draft, not a save.
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post("import", {"config": c, "lines": "KCAD", "reverse": "false"}, result["token"])
                    self.assertEqual(err.exception.code, 400)
                    err.exception.close()
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post("save",{"config":c},"wrong")
                    self.assertEqual(err.exception.code,403)
                    self.assertFalse(path.exists())
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post("save",{"config":c},result["token"])
                    self.assertEqual(err.exception.code,400)
                    err.exception.close()
                    from preflight import inspect
                    from tests_fixture import FakeAWC
                    with patch("portal.inspect",side_effect=lambda config,progress:inspect(config,progress,FakeAWC())):
                        job=post("check/start",{"config":c},result["token"])
                        for _ in range(100):
                            job=post("check/status",{"id":job["id"]},result["token"])
                            if job["state"]!="running":break
                            time.sleep(.01)
                    self.assertEqual(job["state"],"complete")
                    self.assertTrue(post("save",{"config":c,"check_id":job["id"],"acknowledge":True},result["token"])["saved"])
                    self.assertEqual(load(path)["airports"],{"1":"KCAD"})
                    self.assertEqual(load(path)["colors"]["PARTIAL"], [12,120,200])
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
