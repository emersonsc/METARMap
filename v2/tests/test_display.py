"""Test screen rendering, configuration, presence policy and mocked hardware."""
import base64
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from config import DISPLAY_DEFAULTS, TFT_MODES, defaults, validate
from display import run_tft, tft_selection, display_selection, preview_selection
from config import physical_radar_enabled
from display_power import DigitalPresence, level_at, PresenceState
from portal import SetupServer

try:
    from PIL import Image
except ImportError:
    Image = None


def tft_config(managed=False, sensor="none"):
    c = defaults()
    c["display"].update(type="st7796", rotation=90, backlight_control=managed, sensor=sensor)
    return c


class ConfigPowerTests(unittest.TestCase):
    def test_migrate_old_config(self):
        c = defaults()
        c["display"]["type"] = "ssd1306"
        for key in DISPLAY_DEFAULTS:
            del c["display"][key]
        self.assertFalse(validate(c)["display"]["backlight_control"])
        self.assertFalse(validate(c)["display"]["led_dim_on_inactivity"])
        self.assertEqual(validate(c)["display"]["sensor"], "none")
        self.assertEqual(validate(c)["display"]["backlight_pwm_hz"], 500)

    def test_bench_profile_defaults_and_existing_settings(self):
        d = defaults()["display"]
        self.assertEqual((d["spi_hz"], d["tft_bgr"], d["tft_invert"]), (8000000, True, False))
        self.assertEqual((d["backlight_gpio"], d["sensor_gpio"], d["screen_dim"]), (17, 23, .2))
        self.assertEqual(d["backlight_pwm_hz"], 500)
        c = tft_config()
        c["display"].update(spi_hz=16000000, tft_invert=True, backlight_pwm_hz=200)
        d = validate(c)["display"]
        self.assertEqual((d["spi_hz"], d["tft_invert"], d["backlight_pwm_hz"]), (16000000, True, 200))

    def test_invalid_settings(self):
        for change in (dict(sensor="pir"), dict(backlight_control=True, backlight_gpio=18),
                       dict(backlight_control=True, sensor="pir",sensor_gpio=17),
                       dict(dc=9), dict(reset=7), dict(dim_after=600, blank_after=600),
                       dict(spi_hz=33000000), dict(backlight_pwm_hz=99), dict(backlight_pwm_hz=1001),
                       dict(backlight_pwm_hz=500.5), dict(type="ssd1306", mode="summary"),
                       dict(type="ssd1351",backlight_control=True),
                       dict(led_dim_on_inactivity=True), dict(led_dim_on_inactivity="yes")):
            with self.subTest(change=change):
                c=tft_config(); c["display"].update(change)
                with self.assertRaises(ValueError): validate(c)
        self.assertEqual(validate(tft_config(True,"mmwave"))["display"]["sensor"],"mmwave")

    def test_presence_timeouts_and_schedule(self):
        c=validate(tft_config(True,"pir"))
        c["brightness"]["timezone"]="UTC"
        day=datetime(2026,12,21,12,tzinfo=timezone.utc).timestamp()
        night=day+12*3600
        self.assertEqual(level_at(c,day,100,0),1)
        self.assertEqual(level_at(c,day,300,0),.2)
        self.assertEqual(level_at(c,day,600,0),0)
        self.assertEqual(level_at(c,day,601,601),1)
        self.assertEqual(level_at(c,night,100,0),.25)
        self.assertEqual(level_at(c,night,600,None),.25)
        c["display"]["screen_night"]=.1
        self.assertEqual(level_at(c,night,301,0),.1)
        c["display"]["backlight_control"]=False
        self.assertEqual(level_at(c,night,700,0),1)

    def test_presence_led_factor_blanking_wake_and_sampling_failure(self):
        c=tft_config(True,"pir")
        c["display"].update(led_dim_on_inactivity=True, dim_after=10, blank_after=20)
        c=validate(c)
        state=PresenceState()
        self.assertEqual(state.led_factor(c,0),1)
        state.publish(60,0)  # During PIR warm-up future last_seen prevents early dimming.
        self.assertEqual(state.led_factor(c,5),1)
        for now,expected in ((69,1),(70,.2),(80,.2),(100,.2)):
            state.publish(60,now)
            self.assertEqual(state.led_factor(c,now),expected)
        # No heartbeat: fail bright, never hold indefinitely at a stale level.
        self.assertEqual(state.led_factor(c,111),1)
        state.publish(112,112)
        self.assertEqual(state.led_factor(c,112),1)
        state.publish(112,125)
        self.assertEqual(state.led_factor(c,125),.2)
        c["display"]["led_dim_on_inactivity"]=False
        self.assertEqual(state.led_factor(c,125),1)
        c["display"]["led_dim_on_inactivity"]=True
        state.clear()
        self.assertEqual(state.led_factor(c,125),1)

    def test_selection(self):
        codes=["KGDW","KHTL"]
        self.assertEqual([tft_selection("rotate",codes,i)[0] for i in range(5)],
                         ["decoded","summary","alerts","raw","status"])
        self.assertEqual(tft_selection("rotate",codes,5),("decoded","KHTL",0))
        self.assertEqual(tft_selection("alerts",codes,3),("alerts","KHTL",3))


class CustomRotationTests(unittest.TestCase):
    def make_config(self, pages=("decoded", "radar")):
        c=tft_config()
        c["airports"]={"1":"KGDW","2":"KHTL","3":"KCAD"}
        c["display"].update(mode="custom", pages=list(pages),
                            airports=["KHTL","KGDW"], interval=5)
        c["radar"].update(enabled="radar" in pages,history_minutes=60)
        return c

    def test_decoded_selected_airports_then_radar(self):
        c=validate(self.make_config())
        self.assertTrue(physical_radar_enabled(c))
        codes=c["display"]["airports"]
        self.assertEqual([display_selection(c,codes,i) for i in range(4)],
                         [("decoded","KHTL",0),("decoded","KGDW",0),
                          ("radar","KHTL",0),("decoded","KHTL",1)])
        self.assertEqual(preview_selection(c,codes,10),("radar","KHTL",0,0))
        self.assertEqual(preview_selection(c,codes,33),("radar","KHTL",0,23))
        self.assertEqual(preview_selection(c,codes,34),("decoded","KHTL",1,0))

    def test_automatic_radar_duration_independent_of_weather_interval(self):
        from display import page_duration
        c=validate(self.make_config())
        for minutes, duration in ((30,14),(60,24)):
            for interval in (5,10,60):
                c["radar"]["history_minutes"]=minutes
                c["display"]["interval"]=interval
                self.assertEqual(page_duration(c,"radar"),duration)
                self.assertEqual(page_duration(c,"decoded"),interval)
                codes=c["display"]["airports"]
                self.assertEqual(preview_selection(c,codes,2*interval+duration-1),
                                 ("radar","KHTL",0,duration-1))
                self.assertEqual(preview_selection(c,codes,2*interval+duration),
                                 ("decoded","KHTL",1,0))
        c["display"]["mode"]="rotate"
        c["display"]["interval"]=10
        self.assertEqual(preview_selection(c,["KGDW","KHTL"],73),("radar","KGDW",0,23))
        self.assertEqual(preview_selection(c,["KGDW","KHTL"],74),("decoded","KHTL",0,0))

    def test_mixed_pages_each_regional_page_once(self):
        c=validate(self.make_config(("radar","raw","summary","decoded","status")))
        codes=c["display"]["airports"]
        self.assertEqual(c["display"]["pages"],["decoded","raw","summary","status","radar"])
        self.assertEqual([display_selection(c,codes,i)[:2] for i in range(7)],
                         [("decoded","KHTL"),("raw","KHTL"),("decoded","KGDW"),
                          ("raw","KGDW"),("summary","KHTL"),("status","KHTL"),("radar","KHTL")])

    def test_validation_and_oled(self):
        for pages in ([],["bad"],["decoded","decoded"],"decoded",None):
            c=self.make_config(("decoded",));c["display"]["pages"]=pages
            with self.assertRaises(ValueError): validate(c)
        c=self.make_config(("radar",));c["display"]["rotation"]=0
        with self.assertRaises(ValueError): validate(c)
        c=self.make_config(("radar",));c["radar"]["enabled"]=False
        with self.assertRaises(ValueError): validate(c)
        c=self.make_config(("decoded",));c["radar"]["enabled"]=True
        with self.assertRaises(ValueError): validate(c)
        c=self.make_config(("decoded","summary"));c["display"]["type"]="ssd1306"
        with self.assertRaises(ValueError): validate(c)
        c=self.make_config(("raw","decoded"));c["display"]["type"]="ssd1306"
        c=validate(c);self.assertFalse(physical_radar_enabled(c))
        self.assertEqual(display_selection(c,["KGDW","KHTL"],1),("raw","KGDW",0))
        self.assertEqual(display_selection(c,["KGDW","KHTL"],4),("decoded","KGDW",1))

    def test_radar_only_and_legacy(self):
        c=validate(self.make_config(("radar",)))
        self.assertEqual(display_selection(c,["KGDW","KHTL"],1),("radar","KGDW",1))
        c["radar"]["animate"]=False
        self.assertEqual(preview_selection(c,["KGDW","KHTL"],5),("radar","KGDW",1,0))
        c["display"]["mode"]="rotate"
        c=validate(c)
        self.assertNotIn("pages",c["display"])
        self.assertEqual(display_selection(c,["KGDW","KHTL"],5),("radar","KGDW",0))


class FakePWM:
    def start(self,duty): self.duty=duty
    def ChangeDutyCycle(self,duty): self.duty=duty
    def stop(self): self.stopped=True


class FakeGPIO:
    BCM=11; OUT=0; IN=1; LOW=0; HIGH=1; PUD_DOWN=21
    def __init__(self): self.values={}; self.claimed={}; self.released=None
    def setmode(self,mode): self.mode=mode
    def setup(self,pin,mode,initial=None,pull_up_down=None):
        self.claimed[pin]=mode; self.values[pin]=initial or 0
    def output(self,pin,state): self.values[pin]=state
    def input(self,pin): return self.values[pin]
    def PWM(self,pin,freq): self.pwm=FakePWM(); self.pwm_pin=pin; self.pwm_freq=freq; return self.pwm
    def cleanup(self,pins): self.released=pins


class FakeSPI:
    def __init__(self,gpio): self.gpio=gpio; self.writes=[]
    def open(self,bus,cs): self.address=(bus,cs)
    def writebytes2(self,data): self.writes.append((self.gpio.values[25],bytes(data)))
    def close(self): self.closed=True


class SensorTests(unittest.TestCase):
    def test_active_high_input(self):
        g=FakeGPIO()
        sensor=DigitalPresence(23,g)
        self.assertFalse(sensor.present())
        g.values[23]=1
        self.assertTrue(sensor.present())
        sensor.close()
        self.assertEqual(g.released,23)


@unittest.skipIf(Image is None,"Optional Pillow dependency not installed")
class TFTTests(unittest.TestCase):
    def test_rgb565(self):
        from tft import rgb565
        image=Image.new("RGB",(4,1))
        image.putdata([(255,0,0),(0,255,0),(0,0,255),(255,255,255)])
        self.assertEqual(rgb565(image),bytes.fromhex("f80007e0001fffff"))

    def test_mock_spi_and_cleanup(self):
        from tft import TFTDisplay
        gpio=FakeGPIO(); spi=FakeSPI(gpio)
        dev=TFTDisplay(tft_config()["display"],spi=spi,gpio=gpio,sleep=lambda _:None)
        self.assertEqual(dev.size,(480,320))
        self.assertEqual(spi.address,(0,0))
        self.assertEqual(set(gpio.claimed),{24,25})
        self.assertIn((0,b"\x3a"),spi.writes)
        self.assertIn((1,b"\x55"),spi.writes)
        dev.display(Image.new("RGB",dev.size,(255,0,0)))
        self.assertEqual(spi.writes[-6:],[(0,b"\x2a"),(1,bytes.fromhex("0000013f")),
                         (0,b"\x2b"),(1,bytes.fromhex("000001df")),(0,b"\x2c"),
                         (1,b"\xf8\x00"*(320*480))])
        dev.cleanup()
        self.assertEqual(set(gpio.released),{24,25})
        self.assertTrue(spi.closed)

    def test_active_high_backlight_and_frequency(self):
        from tft import TFTDisplay
        c=tft_config(True, "pir")
        c["display"]["backlight_pwm_hz"]=200
        gpio=FakeGPIO(); spi=FakeSPI(gpio)
        dev=TFTDisplay(validate(c)["display"],spi=spi,gpio=gpio,sleep=lambda _:None)
        self.assertEqual((gpio.pwm_pin, gpio.pwm_freq, gpio.pwm.duty), (17, 200, 0))
        for level in (1, .2, 0, 1):
            dev.set_brightness(level)
            self.assertEqual(gpio.pwm.duty,level*100)
        dev.cleanup()
        self.assertEqual(gpio.pwm.duty,0)

    def test_runtime_pir_warmup_dim_blank_wake(self):
        c=tft_config(True,"pir")
        c["display"].update(screen_schedule=False, dim_after=10, blank_after=25, led_dim_on_inactivity=True)
        c=validate(c)
        times=[0,10,25,59,60,69,70,84,85,86,96,111]
        presence=PresenceState()
        led_levels=[]
        class Clock:
            index=0
            def monotonic(self): return times[self.index]
            def is_set(self): return self.index >= len(times)
            def wait(self, seconds):
                led_levels.append((self.monotonic(),presence.led_factor(c,self.monotonic())))
                self.index += 1
        clock=Clock()
        sensor=Mock()
        sensor.present.side_effect=lambda: clock.monotonic()==86
        dev=Mock()
        dev.size=(480,320)
        levels=[]
        dev.set_brightness.side_effect=lambda level: levels.append((clock.monotonic(),level))
        renders=[]
        dev.display.side_effect=lambda image: renders.append(clock.monotonic())
        store=Mock()
        store.snapshot.return_value={}
        with patch("display.DigitalPresence",return_value=sensor), \
             patch("display.time.monotonic",side_effect=clock.monotonic), \
             patch("display.time.time",return_value=1797860000), \
             patch("tft_pages.tft_page",return_value=object()):
            run_tft(c,store,clock,dev,presence=presence)
        self.assertEqual(led_levels,[(0,1),(10,1),(25,1),(59,1),(60,1),(69,1),(70,.2),
                                     (84,.2),(85,.2),(86,1),(96,.2),(111,.2)])
        self.assertEqual(presence.led_factor(c,111),1)  # Cleared on display exit.
        self.assertEqual(levels,[(0,1),(70,.2),(85,0),(86,1),(96,.2),(111,0)])
        self.assertIn(59,renders)
        self.assertNotIn(85,renders)
        self.assertIn(86,renders)
        self.assertEqual(sensor.present.call_count,8)
        sensor.close.assert_called_once()

    def test_active_low_backlight(self):
        from tft import TFTDisplay
        c=tft_config(True); c["display"]["backlight_active_high"]=False
        gpio=FakeGPIO(); spi=FakeSPI(gpio)
        dev=TFTDisplay(c["display"],spi=spi,gpio=gpio,sleep=lambda _:None)
        self.assertEqual(gpio.pwm.duty,100)
        dev.set_brightness(.25)
        self.assertEqual(gpio.pwm.duty,75)
        dev.cleanup()
        self.assertEqual(gpio.pwm.duty,100)
        self.assertTrue(gpio.pwm.stopped)
        self.assertEqual(set(gpio.released),{17,24,25})

    def test_layouts_and_partial_reports(self):
        from display_preview import sample_page,sample_snapshot
        from tft_pages import alerts,weather_values
        now=1797860000
        c=tft_config()
        reports=sample_snapshot(now)
        self.assertEqual(dict((k,v) for k,v,_ in weather_values(reports["CXHA"]))["VISIBILITY"],"—")
        self.assertTrue(any(a[1]=="CXHA" and a[3]=="PARTIAL" for a in alerts(c,reports,now)))
        self.assertFalse(any(a[1]=="KCIU" for a in alerts(c,reports,now)))
        for rotation,size in ((0,(320,480)),(90,(480,320)),(180,(320,480)),(270,(480,320))):
            c["display"]["rotation"]=rotation
            for mode in TFT_MODES:
                with self.subTest(rotation=rotation,mode=mode):
                    im=sample_page(c,mode,"CXHA",now)
                    self.assertEqual(im.size,size)
                    self.assertEqual(im.mode,"RGB")

    def test_portal_preview_is_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"config.json"
            with SetupServer(0,path) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                url=f"http://127.0.0.1:{server.server_address[1]}/api/display-preview"
                c=tft_config();c["airports"]={"1000":"KHTL"}
                body=json.dumps({"config":c,"page":"decoded","airport":"KGDW"}).encode()
                def request(token):
                    return urlopen(Request(url,data=body,headers={"Content-Type":"application/json","X-Setup-Token":token}),timeout=5)
                try:
                    with self.assertRaises(HTTPError) as err:
                        request("invalid")
                    self.assertEqual(err.exception.code,403)
                    with request(server.token) as response:
                        self.assertIn("img-src 'self' data:",response.headers["Content-Security-Policy"])
                        data=json.load(response)["image"].split(",",1)[1]
                    with Image.open(BytesIO(base64.b64decode(data))) as im:
                        self.assertEqual(im.size,(480,320))
                    self.assertFalse(path.exists())
                finally:
                    server.shutdown();thread.join(5)
