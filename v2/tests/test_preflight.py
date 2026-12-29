import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from config import defaults,validate
from led import frame,limit_frame
from preflight import AWC, inspect
from portal import SetupServer
from virtual_board import VirtualBoard
from tests_fixture import FakeAWC

def test_config(codes):
    c=defaults()
    c["airports"]={str(i):code for i,code in enumerate(codes,1)}
    c["legend"]["location"]="end"
    c["display"].update(type="st7796",rotation=90,mode="decoded")
    return validate(c)

class PreflightTests(unittest.TestCase):
    def test_all_statuses_and_identity(self):
        c=test_config(["KGDW","CXHA","KHTL","KOLD","KOUT","KARP","KNIL","KLOC","ZZZZ","KGDW"])
        client=FakeAWC()
        result=inspect(c,client=client)
        entries={e["code"]:e for e in result.report["entries"]}
        self.assertEqual({code:e["status"] for code,e in entries.items()},
                         {"KGDW":"current","CXHA":"partial","KHTL":"stale","KOLD":"expired",
                          "KOUT":"no_data","KARP":"no_data","KNIL":"no_data","KLOC":"no_data","ZZZZ":"unrecognized"})
        self.assertEqual(entries["KGDW"]["positions"],[1,10])
        self.assertFalse(result.report["can_save"])
        self.assertTrue(result.report["requires_ack"])
        self.assertEqual(result.report["unmapped"],2)
        self.assertEqual(entries["KOUT"]["evidence"],"Weather station")
        self.assertEqual(entries["KARP"]["evidence"],"Airport")
        self.assertTrue(any(call[2]=={"hours":24} for call in client.calls))
        self.assertNotIn("KOUT",result.observations)
        self.assertNotIn("ZZZZ",result.locations)
        self.assertEqual(result.locations["CXHA"],[42.03,-82.9])

    def test_recognized_missing_allowed(self):
        result=inspect(test_config(["KOUT","KARP","CXHA"]),client=FakeAWC())
        self.assertTrue(result.report["can_save"])
        self.assertTrue(result.report["requires_ack"])

    def test_transport_error_not_invalid(self):
        with self.assertRaises(OSError):
            inspect(test_config(["ZZZZ"]),client=FakeAWC(fail=True))

    def test_no_airports_probes_connection(self):
        client=FakeAWC()
        result=inspect(test_config([]),client=client)
        self.assertEqual(client.calls[0][1],{"KMCI"})
        self.assertEqual(result.report["entries"],[])
        self.assertTrue(result.report["requires_ack"])

    def test_204_and_invalid_api_response(self):
        class Response:
            def __init__(self,status,body=b""):self.status=status;self.body=BytesIO(body)
            def read(self):return self.body.read()
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch("preflight.urlopen",return_value=Response(204)):
            self.assertEqual(AWC().rows("stationinfo",["KOUT"]),[])
        with patch("preflight.urlopen",return_value=Response(200,b'{"error":"failure"}')):
            with self.assertRaises(ValueError):AWC().rows("stationinfo",["KOUT"])
        with patch("preflight.urlopen",side_effect=HTTPError("https://example.invalid",429,"rate limit",{},None)):
            with self.assertRaisesRegex(OSError,"429"):AWC().rows("metar",["KOUT"])

    def test_private_board_reflects_presence_dim_without_changing_raw_frames(self):
        from display_power import PresenceState
        from virtual_board import BoardView
        from weather import WeatherStore
        from radar_service import RadarService
        import time
        c=test_config(["KGDW","CXHA","KOUT","KHTL"])
        c["display"].update(backlight_control=True,sensor="pir",led_dim_on_inactivity=True)
        presence=PresenceState()
        store=WeatherStore()
        radar=RadarService(c,threading.Event())
        board=BoardView(c,store,radar,presence=presence)
        normal=board.snapshot()
        now=time.monotonic()
        presence.publish(now-c["display"]["dim_after"]-1,now)
        dim=board.snapshot()
        self.assertTrue(dim["presence_dimmed"])
        self.assertEqual(dim["raw_frames"],normal["raw_frames"])
        for raw, limited, amps, scale in zip(dim["raw_frames"],dim["frames"],dim["amps"],dim["scales"]):
            self.assertEqual((limited,amps,scale),limit_frame(raw,c,dim["level"],.2))
        presence.publish(now,now)
        self.assertFalse(board.snapshot()["presence_dimmed"])

    def test_board_frames_match_hardware_renderer(self):
        c=test_config(["KGDW","CXHA","KOUT","KHTL"])
        result=inspect(c,client=FakeAWC())
        board=VirtualBoard(c,result)
        try:
            data=board.snapshot()
            for i,(phase,phase_elapsed) in enumerate(((0,0),(1,0),(1,.25),(2,0))):
                raw=frame(c,result.observations,data["now"],phase,phase_elapsed)
                limited,amps,scale=limit_frame(raw,c,data["level"])
                self.assertEqual(data["raw_frames"][i],raw)
                self.assertEqual(data["frames"][i],limited)
                self.assertEqual(data["amps"][i],amps)
            self.assertEqual(data["stations"]["CXHA"]["category"],"PARTIAL")
            self.assertEqual(data["stations"]["KOUT"]["category"],"UNKNOWN")
            self.assertEqual(len(data["frames"][0]),c["hardware"]["led_count"])
        finally:board.stop();board.thread.join(2)


class WizardBoardTests(unittest.TestCase):
    def test_gated_save_apply_and_stop(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"config.json"
            with SetupServer(0,path) as server, patch("portal.inspect", side_effect=lambda c,p:inspect(c,p,FakeAWC())):
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                url=f"http://127.0.0.1:{server.server_address[1]}/api/"
                def post(route,data,token=server.token):
                    req=Request(url+route,data=json.dumps(data).encode(),headers={"Content-Type":"application/json","X-Setup-Token":token})
                    with urlopen(req,timeout=5) as response:return json.load(response)
                def failure(route,data,status,token=server.token):
                    with self.assertRaises(HTTPError) as err:post(route,data,token)
                    self.assertEqual(err.exception.code,status);err.exception.close()
                def check(c):
                    job=post("check/start",{"config":c})
                    for _ in range(100):
                        job=post("check/status",{"id":job["id"]})
                        if job["state"]!="running":return job
                        time.sleep(.01)
                    self.fail("Preflight did not finish")
                try:
                    c=test_config(["KGDW","ZZZZ"])
                    failure("save",{"config":c},400)
                    job=check(c)
                    self.assertFalse(job["report"]["can_save"])
                    failure("save",{"config":c,"check_id":job["id"],"acknowledge":True},400)
                    self.assertFalse(path.exists())
                    c["airports"]["2"]="KOUT"
                    job=check(c)
                    self.assertTrue(job["report"]["can_save"])
                    failure("save",{"config":c,"check_id":job["id"]},400)
                    c["airports"]["3"]="CXHA"
                    failure("save",{"config":c,"check_id":job["id"],"acknowledge":True},400)
                    job=check(c)
                    data={"config":c,"check_id":job["id"],"acknowledge":True,"apply_board":True}
                    failure("save",data,403,"wrong")
                    self.assertTrue(post("save",data)["board_applied"])
                    self.assertTrue(path.exists())
                    out=post("board/state",{})
                    self.assertEqual(out["stations"]["CXHA"]["category"],"PARTIAL")
                    self.assertEqual(out["stations"]["KOUT"]["location"],[45,-84])
                    self.assertEqual(len(out["frames"][0]),180)
                    try:
                        from PIL import Image
                    except ImportError:pass
                    else:
                        uri=post("board/screen",{})["image"]
                        self.assertEqual(Image.open(BytesIO(base64.b64decode(uri.split(",")[1]))).size,(480,320))
                    prior=server.board
                    self.assertTrue(post("save",data)["board_applied"])
                    self.assertTrue(prior.stop_event.is_set())
                    self.assertTrue(post("board/stop",{})["stopped"])
                    failure("board/state",{},409)
                finally:server.shutdown();thread.join(5)

    def test_failed_check_blocks_save(self):
        with tempfile.TemporaryDirectory() as temp, SetupServer(0,Path(temp)/"config.json") as server:
            c=test_config(["KGDW"])
            with patch("portal.inspect",side_effect=OSError("AWC outage")):
                job=server.start_check(c)
                job.thread.join(2)
            self.assertEqual(job.snapshot()["state"],"failed")
            self.assertIsNone(job.snapshot()["report"])
            with self.assertRaises(ValueError):job.verified(c,job.id,True)
