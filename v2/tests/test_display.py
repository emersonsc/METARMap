"""Test screen rendering, configuration, presence policy and mocked hardware."""
import base64
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from config import DISPLAY_DEFAULTS, TFT_MODES, defaults, validate
from display import tft_selection
from display_power import DigitalPresence, level_at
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
        self.assertEqual(validate(c)["display"]["sensor"], "none")

    def test_invalid_settings(self):
        for change in (dict(sensor="pir"), dict(backlight_control=True, backlight_gpio=18),
                       dict(backlight_control=True, sensor="pir",sensor_gpio=17),
                       dict(dc=9), dict(reset=7), dict(dim_after=600, blank_after=600),
                       dict(spi_hz=33000000), dict(type="ssd1306", mode="summary"),
                       dict(type="ssd1351",backlight_control=True)):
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

    def test_selection(self):
        codes=["KGDW","KHTL"]
        self.assertEqual([tft_selection("rotate",codes,i)[0] for i in range(5)],
                         ["decoded","summary","alerts","raw","status"])
        self.assertEqual(tft_selection("rotate",codes,5),("decoded","KHTL",0))
        self.assertEqual(tft_selection("alerts",codes,3),("alerts","KHTL",3))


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
    def PWM(self,pin,freq): self.pwm=FakePWM(); return self.pwm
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
