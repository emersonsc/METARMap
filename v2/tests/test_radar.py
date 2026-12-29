import io
import threading
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

from config import defaults, validate
from display import tft_selection

try:
    from PIL import Image
    from radar import (RadarCache, RADAR, COVERAGE, MAP_SIZE, available_times,
                       configured_region, get_png, map_bounds, map_layers, radar_times)
    HAS_RADAR = True
except ImportError:
    HAS_RADAR = False


def enabled():
    c = defaults()
    c["display"].update(type="st7796", rotation=90, mode="rotate")
    c["radar"]["enabled"] = True
    return c


class RadarConfigTest(unittest.TestCase):
    def test_defaults_backward_compatible(self):
        c=defaults()
        del c["radar"]
        self.assertFalse(validate(c)["radar"]["enabled"])

    def test_validation_and_selection(self):
        c=enabled()
        self.assertTrue(validate(c)["radar"]["enabled"])
        self.assertEqual(tft_selection("rotate", ["KCAD"],5)[0],"decoded")
        self.assertEqual(tft_selection("rotate", ["KCAD"],5,True)[0],"radar")
        for updates in ({"history_minutes":30.0},{"bounds":[-80,42,-90,43]},
                        {"bounds":[-170,-60,170,60]},{"animate":"false"}):
            bad=enabled()
            bad["radar"].update(updates)
            with self.assertRaises(ValueError): validate(bad)
        c["display"]["rotation"]=0
        with self.assertRaises(ValueError): validate(c)
        c=enabled()
        c["radar"]["enabled"]=False
        c["display"]["mode"]="radar"
        with self.assertRaises(ValueError): validate(c)


@unittest.skipUnless(HAS_RADAR,"Pillow is not installed")
class RadarDataTest(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,29,16,30,tzinfo=timezone.utc)
        self.xml=b'<WMS_Capabilities xmlns="http://www.opengis.net/wms"><Capability><Layer><Layer><Name>RADAR_1KM_RRAI</Name><Dimension name="time">2026-12-29T13:24:00Z/2026-12-29T16:24:00Z/PT6M</Dimension></Layer></Layer></Capability></WMS_Capabilities>'
        self.times=radar_times(self.xml,6,self.now)

    def test_advertised_times(self):
        self.assertEqual(len(self.times),6)
        self.assertEqual(self.times[-1],self.now-timedelta(minutes=6))
        self.assertTrue(all(b-a==timedelta(minutes=6)
                            for a,b in zip(self.times,self.times[1:])))

    def test_region(self):
        c=enabled()
        with self.assertRaises(ValueError): configured_region(c)
        c["airports"]={"1":"KGDW","2":"KMLI"}
        c["station_metadata"]={"KGDW":{"location":[44,-84]},"KMLI":{"location":[41,-90]},
                               "UNMAPPED":{"location":[0,0]}}
        west,south,east,north=configured_region(c)
        self.assertLess(west,-90);self.assertGreater(east,-84)
        self.assertLess(south,41);self.assertGreater(north,44)
        self.assertGreater(west,-100)
        c["radar"]["region"]="custom"
        self.assertEqual(configured_region(c),tuple(c["radar"]["bounds"]))
        b=map_bounds((west,south,east,north))
        self.assertAlmostEqual((b[2]-b[0])/(b[3]-b[1]),MAP_SIZE[0]/MAP_SIZE[1])

    def test_two_wms_calls_and_xml_error(self):
        radar=Image.new("RGBA",MAP_SIZE,(0,255,0,255))
        cover=Image.new("RGBA",MAP_SIZE)
        cover.putpixel((0,0),(60,60,60,255))
        def png(im):
            b=io.BytesIO();im.save(b,format="PNG");return b.getvalue()
        bounds=map_bounds()
        with patch("radar.fetch",side_effect=[png(radar),png(cover)]) as f:
            result=get_png(self.times[-1],bounds)
            self.assertEqual(result.getpixel((0,0)),(60,60,60,255))
            self.assertEqual(result.getpixel((1,0)),(0,255,0,255))
            parms=[call.args[0] for call in f.call_args_list]
            self.assertEqual([p["LAYERS"] for p in parms],[RADAR,COVERAGE])
            self.assertEqual(parms[0]["TIME"],parms[1]["TIME"])
            self.assertEqual(parms[0]["BBOX"],parms[1]["BBOX"])
        xml=b'<ServiceExceptionReport><ServiceException code="InvalidLayersParameter">Only one layer</ServiceException></ServiceExceptionReport>'
        with patch("radar.fetch",return_value=xml):
            with self.assertRaisesRegex(ValueError,"InvalidLayersParameter: Only one layer"):
                get_png(self.times[-1],bounds)

    def test_cached_images_survive_outage(self):
        bounds=map_bounds()
        base,overlay=map_layers(bounds)
        cache=RadarCache(bounds,base,overlay,2)
        fake=Image.new("RGBA",MAP_SIZE)
        with patch("radar.available_times",return_value=self.times[-2:]), \
                patch("radar.get_png",return_value=fake) as get:
            cache.refresh(threading.Event())
            self.assertEqual(get.call_count,2)
            cache.refresh(threading.Event())
            self.assertEqual(get.call_count,2)
        frames,issue=cache.snapshot()
        self.assertEqual(len(frames),2)
        self.assertFalse(issue)
        with patch("radar.available_times",side_effect=TimeoutError("timeout")):
            cache.refresh(threading.Event())
        self.assertEqual(cache.snapshot()[0],frames)
        self.assertTrue(cache.snapshot()[1])

    def test_configured_loop_restarts_twice_and_holds_latest_when_partial(self):
        from radar import render, RadarFrame
        cache=Mock()
        for count, period in ((6,7),(11,12),(3,12)):
            frames=tuple(RadarFrame(self.now+timedelta(minutes=6*i),None) for i in range(count))
            cache.snapshot.return_value=(frames,"")
            with patch("radar.page",side_effect=lambda frame,*args,**kwargs:frame):
                shown=[render(cache,step,loop_seconds=period) for step in range(2*period)]
                loop=list(frames)+[frames[-1]]*(period-count)
                self.assertEqual(shown,loop*2)
                self.assertEqual(render(cache,0,animate=False,loop_seconds=period),frames[-1])

    def test_scheduler_radar_and_weather_pages(self):
        from display import run_tft
        c=enabled()
        c["display"]["interval"]=5
        c=validate(c)
        times=list(range(40))
        class Clock:
            index=0
            def monotonic(self): return times[self.index]
            def is_set(self): return self.index>=len(times)
            def wait(self,seconds): self.index+=1
        clock=Clock()
        dev=Mock()
        dev.size=(480,320)
        store=Mock()
        store.snapshot.return_value={}
        fake_cache=Mock()
        fake_cache.run.side_effect=lambda stop: stop.wait(1)
        with patch("radar.make_cache",return_value=fake_cache), \
             patch("radar.render",return_value="radar") as draw_radar, \
             patch("tft_pages.tft_page",return_value="weather") as draw_weather, \
             patch("display.time.monotonic",side_effect=clock.monotonic), \
             patch("display.time.time",return_value=1798550000):
            run_tft(c,store,clock,dev)
        self.assertEqual(draw_weather.call_count,6)
        self.assertEqual([call.args[1] for call in draw_radar.call_args_list],list(range(14)))
        fake_cache.run.assert_called_once()
        self.assertTrue(fake_cache.run.call_args.args[0].is_set())
