"""Managed deployment/API integration without SPI, GPIO, or live weather."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from config import defaults, validate, save
from led import OFF
from metarmap import run
from portal import SetupServer
from runtime_control import Bridge, Controller, ControlError, call, read_config
from virtual_board import BoardView
from weather import WeatherStore
from radar_service import RadarService


def unix_sockets_available():
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
            return True
    except (AttributeError, OSError):
        return False


HAS_UNIX_SOCKET = unix_sockets_available()


def config():
    c=defaults()
    c["hardware"].update(led_count=10,led_budget_amps=.25)
    c["legend"].update(location="beginning",items=["VFR"])
    c["airports"]={"2":"KCAD"}
    c["brightness"].update(day=.25,night=.25)
    return validate(c)


def wait_until(predicate, timeout=4):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if predicate():return
        time.sleep(.025)
    raise AssertionError("timed out waiting for runtime")


@unittest.skipUnless(hasattr(socket,"AF_UNIX") and hasattr(os,"O_NOFOLLOW") and sys.platform!="win32",
                     "managed services require Unix sockets")
class ManagedTests(unittest.TestCase):
    def test_config_safe_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            regular=Path(tmp)/"real.json"
            save(regular,config())
            self.assertEqual(read_config(regular),config())
            link=Path(tmp)/"symlink.json"
            link.symlink_to(regular)
            with self.assertRaises(OSError):read_config(link)
            fifo=Path(tmp)/"fifo"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):read_config(fifo)
            regular.write_bytes(b"x"*(1024*1024+1))
            with self.assertRaises(ValueError):read_config(regular)

    @unittest.skipUnless(HAS_UNIX_SOCKET,"Unix sockets blocked in execution sandbox")
    def test_waits_for_first_config_without_hardware(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"control.sock"
            process=subprocess.Popen([sys.executable,"-u","managed.py","--config",str(Path(tmp)/"not-saved.json"),
                                      "--socket",str(path)],cwd=Path(__file__).resolve().parents[1],
                                     stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                wait_until(lambda:path.exists())
                wait_until(lambda:call(path,"health")["state"]=="waiting for setup")
                with self.assertRaises(ControlError) as error:call(path,"state")
                self.assertEqual(error.exception.status,409)
                self.assertTrue(call(path,"restart")["restarting"])
                self.assertEqual(process.wait(timeout=5),0)
                self.assertFalse(path.exists())
            finally:
                if process.poll() is None: process.terminate()
                process.communicate(timeout=5)

    def test_first_boot_no_hardware_in_process(self):
        import managed
        class FakeBridge:
            def __init__(self,path,ctl):self.ctl=ctl;ctl.stop.set()
            def close(self):pass
        with tempfile.TemporaryDirectory() as tmp,patch("managed.Bridge",FakeBridge),patch("managed.run") as hardware, \
             patch("managed.signal.signal"),patch("sys.argv",["managed.py","--config",str(Path(tmp)/"missing"),"--socket","not-used"]):
            managed.main()
            hardware.assert_not_called()

    def test_diagnostic_validation_time_limit_and_cap(self):
        stop=threading.Event()
        ctl=Controller(stop)
        c=config()
        ctl.attach(BoardView(c,WeatherStore(),RadarService(c,stop)))
        for pos,color in [(True,"white"),(0,"white"),(11,"red"),(2,"orange"),(2,[])]:
            with self.assertRaises(ControlError):ctl.request({"action":"test","position":pos,"color":color})
        with patch("runtime_control.time.monotonic",return_value=100):
            result=ctl.request({"action":"test","position":3,"color":"white"})
            self.assertEqual(result["duration_seconds"],10)
            pixels,amps,scale=ctl.override(c)
            self.assertEqual(pixels[2],(51,51,51))
            self.assertEqual(sum(p!=OFF for p in pixels),1)
            self.assertLessEqual(amps,c["hardware"]["led_budget_amps"])
        with patch("runtime_control.time.monotonic",return_value=110):
            self.assertIsNone(ctl.override(c))

    def test_end_to_end_shared_runtime_and_guest(self):
        c=config()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0))
            c["guest"].update(enabled=True,port=listener.getsockname()[1])
        c=validate(c)
        stop=threading.Event()
        ctl=Controller(stop)
        outputs=[]
        class Output:
            def show(self,pixels):outputs.append(list(pixels))
            def close(self):outputs.append([OFF]*10)
        def weather_worker(self,ids,period,stop):stop.wait()
        with tempfile.TemporaryDirectory() as tmp, patch("metarmap.WS281x",return_value=Output()), \
             patch("metarmap.signal.signal"),patch("weather.WeatherStore.run",autospec=True,side_effect=weather_worker) as weather_run:
            bridge=Bridge(Path(tmp)/"control.sock",ctl) if HAS_UNIX_SOCKET else None
            socket_path=bridge.path if bridge else Path(tmp)/"control.sock"
            # Restricted execution environments can still test the complete
            # portal/runtime protocol and output-loop ownership in-process.
            call_patch=nullcontext() if bridge else patch("portal.runtime_call",
                side_effect=lambda path,action,**params:ctl.request({"action":action,**params}))
            call_patch.__enter__()
            thread=threading.Thread(target=run,args=(c,False),kwargs={"control":ctl,"stop":stop})
            thread.start()
            server=SetupServer(0,Path(tmp)/"config.json",socket_path)
            server_thread=threading.Thread(target=server.serve_forever,daemon=True);server_thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            def post(route,data=None,token=server.token):
                req=Request(base+"/api/"+route,data=json.dumps(data or {}).encode(),
                            headers={"Content-Type":"application/json","X-Setup-Token":token})
                with urlopen(req,timeout=3) as r:return json.load(r)
            try:
                wait_until(lambda:ctl.view is not None)
                board=post("board/state")
                self.assertTrue(board["managed"])
                self.assertEqual(board["airports"],{"2":"KCAD"})
                self.assertEqual(board["health"]["state"],"running")
                self.assertIsNone(server.board,"managed portal must not launch simulator")
                with urlopen(f'http://127.0.0.1:{c["guest"]["port"]}/api/state',timeout=3) as r:
                    guest=json.load(r)
                self.assertEqual(set(guest["stations"]),{"KCAD"})
                self.assertNotIn("health",guest)
                self.assertEqual(weather_run.call_count,1)
                with self.assertRaises(HTTPError) as error:post("runtime/test",{"position":3,"color":"red"},token="invalid")
                self.assertEqual(error.exception.code,403);error.exception.close()
                post("runtime/test",{"position":3,"color":"red"})
                wait_until(lambda:any(frame[2]==(51,0,0) and sum(p!=OFF for p in frame)==1 for frame in outputs))
                post("runtime/cancel-test")
                wait_until(lambda:outputs[-1][0]!=(0,0,0) and outputs[-1][2]==OFF)
                self.assertTrue(post("runtime/restart")["restarting"])
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(outputs[-1],[OFF]*10)
            finally:
                stop.set();thread.join(6)
                server.shutdown();server_thread.join();server.server_close()
                if bridge:bridge.close()
                call_patch.__exit__(None,None,None)

    def test_managed_save_applies_without_simulator(self):
        from preflight import inspect
        from tests_fixture import FakeAWC
        from test_guest import settings
        c=settings()
        with tempfile.TemporaryDirectory() as tmp, \
             patch("portal.inspect",side_effect=lambda c,p:inspect(c,p,FakeAWC())), \
             patch("portal.runtime_call",return_value={"restarting":True}) as request, \
             patch("portal.VirtualBoard",side_effect=AssertionError("simulator must not start")):
            path=Path(tmp)/"config.json"
            server=SetupServer(0,path,Path(tmp)/"control.sock")
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f"http://127.0.0.1:{server.server_port}/api/"
            def post(route,data):
                req=Request(base+route,data=json.dumps(data).encode(),
                            headers={"Content-Type":"application/json","X-Setup-Token":server.token})
                with urlopen(req,timeout=3) as r:return json.load(r)
            try:
                c["guest"]["port"]=server.server_port
                with self.assertRaises(HTTPError) as error:post("validate",{"config":c})
                self.assertEqual(error.exception.code,400);error.exception.close()
                c["guest"]["port"]=8081 if server.server_port!=8081 else 8082
                job=post("check/start",{"config":c});job_id=job["id"]
                for _ in range(100):
                    job=post("check/status",{"id":job_id})
                    if job["state"]!="running":break
                    time.sleep(.01)
                self.assertEqual(job["state"],"complete")
                self.assertTrue(job["report"]["can_save"])
                data={"config":c,"check_id":job_id,"acknowledge":True,"apply_board":True}
                result=post("save",data)
                self.assertTrue(result["managed"])
                self.assertTrue(result["board_applied"])
                self.assertTrue(result["saved"])
                self.assertTrue(path.exists())
                request.assert_called_once_with(server.runtime_socket,"restart")
                self.assertIsNone(server.board)
                self.assertIsNone(server.guest)
                request.side_effect=ControlError("unavailable",503)
                result=post("save",data)
                self.assertTrue(result["saved"])
                self.assertFalse(result["board_applied"])
                self.assertEqual(result["guest_error"],"unavailable")
            finally:
                server.shutdown();thread.join();server.server_close()

    def test_screen_reads_last_physical_frame(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow unavailable")
        stop=threading.Event()
        ctl=Controller(stop)
        c=config()
        ctl.attach(BoardView(c,WeatherStore(),RadarService(c,stop)))
        ctl.display_update(image=Image.new("RGB",(12,8),"green"),level=.2)
        response=ctl.request({"action":"screen"})
        self.assertTrue(response["image"].startswith("data:image/png;base64,"))
        self.assertEqual(response["screen_level"],.2)
