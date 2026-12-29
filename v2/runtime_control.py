"""Private Unix-socket bridge to the hardware-owning process.

Only fixed, validated requests are accepted; no shell commands, paths, or GPIO
numbers are supplied by the portal. The runtime owns all hardware writes.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import socketserver
import stat
import subprocess
import threading
import time

from config import validate
from led import OFF, limit_frame

LOG = logging.getLogger(__name__)
MAX_REQUEST = 4096
MAX_RESPONSE = 12 * 1024 * 1024
CONFIG_LIMIT = 1024 * 1024
TEST_SECONDS = 10
TEST_COLORS = {"white": (255,255,255), "red": (255,0,0),
               "green": (0,255,0), "blue": (0,0,255)}


def read_config(path):
    """Read bounded data only; reject symlinks, FIFOs and device nodes."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > CONFIG_LIMIT:
            raise ValueError("Configuration is not a bounded regular file")
        raw = f.read(CONFIG_LIMIT+1)
    if len(raw) > CONFIG_LIMIT:
        raise ValueError("Configuration is too large")
    try:
        return validate(json.loads(raw))
    except RecursionError as exc:
        raise ValueError("Configuration is too deeply nested") from exc


def system_health():
    """Best-effort Linux metrics. Missing sensors are reported as unavailable."""
    result = dict(cpu_temp_c=None, load_1m=None, cpu_count=os.cpu_count(),
                  memory_total_mb=None, memory_available_mb=None,
                  disk_free_mb=None, uptime_seconds=None, process_rss_mb=None)
    try:
        result["cpu_temp_c"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())/1000, 1)
    except (OSError, ValueError):
        pass
    try:
        result["load_1m"] = round(os.getloadavg()[0], 2)
    except OSError:
        pass
    try:
        mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        result["memory_total_mb"] = round(int(mem["MemTotal"].split()[0])/1024)
        result["memory_available_mb"] = round(int(mem["MemAvailable"].split()[0])/1024)
    except (OSError, KeyError, ValueError):
        pass
    try:
        result["disk_free_mb"] = round(shutil.disk_usage("/").free/1048576)
    except OSError:
        pass
    try:
        result["uptime_seconds"] = int(float(Path("/proc/uptime").read_text().split()[0]))
        status = dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        result["process_rss_mb"] = round(int(status["VmRSS"].split()[0])/1024, 1)
    except (OSError, KeyError, ValueError):
        pass
    return result


def cpu_sample():
    try:
        fields = Path("/proc/stat").read_text().splitlines()[0].split()
        ticks = [int(x) for x in fields[1:9]]
        return sum(ticks), ticks[3]+ticks[4]
    except (OSError, ValueError, IndexError):
        return None


def throttle_flags():
    """Firmware status bitmask; read only, fixed command, no supplied arguments."""
    for path in ("/usr/bin/vcgencmd", "/opt/vc/bin/vcgencmd"):
        if not Path(path).is_file():
            continue
        try:
            output = subprocess.run([path,"get_throttled"],capture_output=True,text=True,
                                    check=True,timeout=1).stdout.strip()
            return int(output.split("=",1)[1],16)
        except (OSError,subprocess.SubprocessError,ValueError,IndexError):
            return None
    return None


class ControlError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Controller:
    def __init__(self, stop):
        self.stop = stop
        self.lock = threading.Lock()
        self.view = None
        self.status = "starting"
        self.started = time.monotonic()
        self.test = None
        self.last_screen = None
        self.screen_level = None
        self.display_status = "not started"
        self.guest_status = "disabled"
        self.cpu_ticks = None
        self.firmware_flags = None
        self.flags_at = -float("inf")

    def attach(self, view):
        with self.lock:
            self.view = view
            self.status = "running"

    def display_update(self, image=None, level=None, status=None):
        # Keep a reference to the immutable rendered frame; encode on request.
        with self.lock:
            if image is not None:
                self.last_screen = image
                self.display_status = "ready"
            if level is not None:
                self.screen_level = level
            if status is not None:
                self.display_status = status

    def diagnostics(self):
        with self.lock:
            if self.test and self.test["until"] <= time.monotonic():
                self.test = None
            if self.test is None:
                return None
            return {"position":self.test["position"], "color":self.test["color"],
                    "remaining_seconds":round(max(0,self.test["until"]-time.monotonic()),1)}

    def override(self, config):
        """Called ONLY by the LED loop. Full frame, one illuminated pixel."""
        test = self.diagnostics()
        if test is None:
            return None
        pixels = [OFF] * config["hardware"]["led_count"]
        pixels[test["position"]-1] = TEST_COLORS[test["color"]]
        # Never exceed configured daytime maximum or 20%, and always use the
        # normal current limiter. No raw GPIO operations or all-white tests.
        level = min(.2, config["brightness"]["day"])
        return limit_frame(pixels, config, level)

    def health(self):
        with self.lock:
            result = {"state":self.status, "runtime_seconds":int(time.monotonic()-self.started),
                      "display_status":self.display_status, "screen_level":self.screen_level,
                      "guest_status":self.guest_status,
                      "guest_port":self.view.config["guest"]["port"] if self.view and
                          self.view.config["guest"]["enabled"] else None}
        sample = cpu_sample()
        percent = None
        if sample and self.cpu_ticks:
            total = sample[0]-self.cpu_ticks[0]
            idle = sample[1]-self.cpu_ticks[1]
            if total > 0:
                percent = round(max(0,min(100,100*(total-idle)/total)),1)
        self.cpu_ticks = sample
        now = time.monotonic()
        if now-self.flags_at >= 10:
            self.firmware_flags = throttle_flags()
            self.flags_at = now
        flags = self.firmware_flags
        return {**result, **system_health(), "cpu_percent":percent,
                "firmware_flags":None if flags is None else f"0x{flags:x}",
                "undervoltage":None if flags is None else bool(flags & 1),
                "undervoltage_occurred":None if flags is None else bool(flags & (1<<16)),
                "throttled":None if flags is None else bool(flags & (1<<2)),
                "throttled_occurred":None if flags is None else bool(flags & (1<<18)),
                "diagnostic":self.diagnostics()}

    def request(self, data):
        if not isinstance(data, dict):
            raise ControlError("Invalid request")
        action = data.get("action")
        if action == "health":
            return self.health()
        if action == "restart":
            # systemd restarts the process after the normal hardware cleanup.
            self.stop.set()
            return {"restarting":True}
        if self.stop.is_set():
            raise ControlError("Runtime restarting", 409)
        view = self.view
        if view is None:
            raise ControlError("Map is waiting for valid settings. Open setup and save & apply.", 409)
        if action == "state":
            result = view.snapshot()
            result.update(managed=True, health=self.health())
            return result
        if action == "screen":
            with self.lock:
                image, level = self.last_screen, self.screen_level
            if image is None:
                raise ControlError("No physical display frame available", 409)
            output = BytesIO()
            image.save(output, format="PNG")
            return {"image":"data:image/png;base64,"+base64.b64encode(output.getvalue()).decode("ascii"),
                    "screen_level":level}
        if action == "radar":
            png = view.radar.image(data.get("generation"), data.get("stamp"))
            if png is None:
                raise ControlError("Radar frame unavailable", 404)
            return {"image":"data:image/png;base64,"+base64.b64encode(png).decode("ascii")}
        if action == "test":
            pos, color = data.get("position"), data.get("color")
            if type(pos) is not int or not 1 <= pos <= view.config["hardware"]["led_count"]:
                raise ControlError("Choose a valid LED position")
            if not isinstance(color, str) or color not in TEST_COLORS:
                raise ControlError("Choose red, green, blue or white")
            with self.lock:
                self.test = {"position":pos, "color":color, "until":time.monotonic()+TEST_SECONDS}
            return {"testing":pos, "duration_seconds":TEST_SECONDS}
        if action == "cancel_test":
            with self.lock:
                self.test = None
            return {"cancelled":True}
        raise ControlError("Unknown runtime action",404)


class BridgeHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            raw = self.rfile.readline(MAX_REQUEST+1)
            if not raw.endswith(b"\n") or len(raw)>MAX_REQUEST:
                raise ControlError("Invalid request length")
            response = {"status":200, "data":self.server.controller.request(json.loads(raw))}
        except ControlError as exc:
            response = {"status":exc.status,"data":{"error":str(exc)}}
        except (ValueError, TypeError, OSError):
            response = {"status":400,"data":{"error":"Invalid runtime request"}}
        except Exception:
            LOG.exception("Runtime control request failed")
            response = {"status":500,"data":{"error":"Runtime request failed"}}
        try:
            encoded = json.dumps(response,allow_nan=False,separators=(",",":")).encode()+b"\n"
            if len(encoded)>MAX_RESPONSE:
                encoded = b'{"status":500,"data":{"error":"Runtime response too large"}}\n'
            self.wfile.write(encoded)
        except OSError:
            pass


class Bridge(socketserver.UnixStreamServer if hasattr(socketserver,"UnixStreamServer") else object):
    def __init__(self, path, controller):
        self.path = Path(path)
        self.controller = controller
        if self.path.exists():
            # Only a prior socket in this root-owned directory may be removed.
            if not stat.S_ISSOCK(self.path.lstat().st_mode):
                raise ValueError("Control path is not a socket")
            self.path.unlink()
        super().__init__(str(self.path), BridgeHandler)
        self.path.chmod(0o660)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True, name="runtime-control")
        self.thread.start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=4)
        self.path.unlink(missing_ok=True)


def call(path, action, **params):
    request = json.dumps({"action":action,**params},separators=(",",":")).encode()+b"\n"
    if len(request)>MAX_REQUEST:
        raise ControlError("Runtime request too large")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect(str(path))
            conn.sendall(request)
            with conn.makefile("rb") as f:
                raw = f.readline(MAX_RESPONSE+1)
        if not raw.endswith(b"\n") or len(raw)>MAX_RESPONSE:
            raise ValueError("Invalid runtime response")
        result = json.loads(raw)
        if result["status"] != 200:
            raise ControlError(result["data"]["error"],result["status"])
        return result["data"]
    except (OSError, ValueError, KeyError) as exc:
        raise ControlError("Physical runtime unavailable or restarting. Try again shortly.", 503) from exc
