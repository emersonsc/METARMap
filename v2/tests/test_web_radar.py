"""Tests for optional web overlays, cached images and endpoint isolation."""
from datetime import datetime, timezone, timedelta
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from config import defaults, validate
from guest import GuestServer
from portal import SetupServer
from radar_service import RadarService
from weather import WeatherStore
try:
    from PIL import Image
    from radar import RadarCache, RadarFrame, map_bounds, geographic_bounds, geographic_png, mercator, make_cache, MAP_SIZE
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


class WebRadarConfigTest(unittest.TestCase):
    def test_web_independent_of_tft(self):
        c=defaults()
        del c["radar"]["web_enabled"]
        self.assertFalse(validate(c)["radar"]["web_enabled"])
        c["radar"]["web_enabled"]=True
        self.assertTrue(validate(c)["radar"]["web_enabled"])
        c["radar"]["web_enabled"]="true"
        with self.assertRaises(ValueError): validate(c)

    def test_disabled_does_not_start_cache(self):
        service=RadarService(defaults(),threading.Event())
        self.assertIsNone(service.cache)
        self.assertEqual(service.metadata(),{"enabled":False})
        self.assertIsNone(service.image(service.generation,123))


@unittest.skipUnless(HAS_PIL,"Pillow is not installed")
class WebRadarCacheTest(unittest.TestCase):
    def setUp(self):
        self.c=defaults()
        self.c["radar"].update(web_enabled=True,region="custom",animate=False)
        self.c=validate(self.c)
        self.stop=threading.Event()
        self.cache=make_cache(self.c)
        self.timestamp=datetime(2026,12,29,16,30,tzinfo=timezone.utc)
        self.stamp=int(self.timestamp.timestamp())
        radar=Image.new("RGBA",MAP_SIZE,(10,200,20,128))
        self.png=geographic_png(radar,self.cache.bounds)
        self.cache.frames=(RadarFrame(self.timestamp,radar.convert("RGB"),self.png),)
        with patch("radar.make_cache",return_value=self.cache), patch.object(self.cache,"run"):
            self.service=RadarService(self.c,self.stop)

    def test_custom_tft_radar_worker_independent_of_web(self):
        c=defaults()
        c["display"].update(type="st7796",rotation=90,mode="custom",pages=["decoded","radar"])
        c["radar"].update(enabled=True,region="custom")
        with patch("radar.make_cache",return_value=self.cache), patch.object(self.cache,"run"):
            service=RadarService(validate(c),self.stop)
            self.assertIs(service.cache,self.cache)
            self.assertEqual(service.metadata(),{"enabled":False})
        c["display"]["pages"]=["decoded"];c["radar"]["enabled"]=False
        self.assertIsNone(RadarService(validate(c),self.stop).cache)

    def test_shared_history_and_metadata(self):
        self.assertEqual(self.cache.limit,6)
        self.assertIs(self.service.cache,self.cache)
        meta=self.service.metadata()
        self.assertEqual(meta["frames"],[self.stamp])
        self.assertEqual(meta["state"],"ready")
        self.assertEqual(meta["bounds"],geographic_bounds(self.cache.bounds))
        self.assertEqual(self.service.image(meta["generation"],self.stamp),self.png)
        self.assertIsNone(self.service.image("wrong",self.stamp))
        self.assertIsNone(self.service.image(meta["generation"],str(self.stamp)))
        self.cache.issue="private network details"
        self.assertEqual(self.service.metadata()["state"],"update issue")
        self.assertNotIn("private",json.dumps(self.service.metadata()))

    def test_projection_and_transparency(self):
        bounds=map_bounds()
        _,south,_,north=geographic_bounds(bounds)
        radar=Image.new("RGBA",MAP_SIZE)
        width,height=radar.size
        for row in range(height):
            radar.paste((row,10,20,128),(0,row,width,row+1))
        with Image.open(BytesIO(geographic_png(radar,bounds))) as result:
            for row in (0,47,120,180,height-1):
                lat=north-(north-south)*(row+.5)/height
                source=int((bounds[3]-mercator(0,lat)[1])/(bounds[3]-bounds[1])*height)
                self.assertEqual(result.getpixel((12,row)),(source,10,20,128))
        transparent=Image.new("RGBA",MAP_SIZE)
        with Image.open(BytesIO(geographic_png(transparent,bounds))) as result:
            self.assertEqual(result.getpixel((100,100))[3],0)

    def test_guest_cached_only_and_read_only(self):
        self.c["guest"]["enabled"]=True
        server=GuestServer(self.c,WeatherStore(),port=0,radar=self.service)
        path=f"api/radar/frame/{self.service.generation}/{self.stamp}"
        try:
            with urlopen(server.url+"api/state",timeout=2) as r:
                self.assertEqual(json.load(r)["radar"]["frames"],[self.stamp])
            with urlopen(server.url+path,timeout=2) as r:
                self.assertEqual(r.headers["Content-Type"],"image/png")
                self.assertEqual(r.read(),self.png)
            for bad in (path+"1",path+"?x=1","api/radar/frame/../../config.json"):
                with self.assertRaises(HTTPError) as e: urlopen(server.url+bad,timeout=2)
                self.assertEqual(e.exception.code,404);e.exception.close()
            with self.assertRaises(HTTPError) as e: urlopen(Request(server.url+path,data=b"{}"),timeout=2)
            self.assertEqual(e.exception.code,405);e.exception.close()
        finally: server.close()

    def test_portal_frame_requires_token(self):
        with tempfile.TemporaryDirectory() as tmp, SetupServer(0,Path(tmp)/"config.json") as server:
            server.board=Mock(radar=self.service)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            url=f"http://127.0.0.1:{server.server_address[1]}/api/board/radar/frame"
            def request(token):
                return urlopen(Request(url,data=json.dumps({"generation":self.service.generation,"stamp":self.stamp}).encode(),
                      headers={"Content-Type":"application/json","X-Setup-Token":token}),timeout=2)
            try:
                with self.assertRaises(HTTPError) as e: request("wrong")
                self.assertEqual(e.exception.code,403);e.exception.close()
                with request(server.token) as r:
                    import base64
                    self.assertEqual(base64.b64decode(json.load(r)["image"].split(",")[1]),self.png)
            finally: server.shutdown();thread.join()
