#!/usr/bin/env python3
"""Local-only first-run setup/editing portal. Run as an ordinary user, not root."""
import argparse
import base64
from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer
import hmac
import json
from pathlib import Path
import secrets
import threading
import time
from preflight import CHECK_TTL, fingerprint, inspect
from virtual_board import VirtualBoard
from guest import start_guest

from config import DISPLAYS, LEGEND_ITEMS, defaults, import_airports, legend_positions, load, save, validate

MAX_BODY = 256 * 1024

class CheckJob:
    def __init__(self, config):
        self.signature = fingerprint(config)
        self.id = secrets.token_hex(16)
        self.lock = threading.Lock()
        self.state = "running"
        self.message = "Starting weather validation…"
        self.result = None
        self.thread = threading.Thread(target=self.run,args=(config,),daemon=True)
        self.thread.start()

    def progress(self, message):
        with self.lock:
            self.message = message

    def run(self, config):
        try:
            result = inspect(config, self.progress)
            with self.lock:
                self.result = result
                self.state = "complete"
                self.message = "Weather validation complete."
        except Exception as exc:
            # This includes DNS/HTTP/JSON errors: no station is marked invalid.
            with self.lock:
                self.state = "failed"
                self.message = f"Weather validation could not finish: {exc}"

    def snapshot(self):
        with self.lock:
            return {"id":self.id,"state":self.state,"message":self.message,
                    "report":self.result.report if self.result else None}

    def verified(self, config, check_id, acknowledge):
        with self.lock:
            if self.state != "complete" or check_id != self.id or self.signature != fingerprint(config):
                raise ValueError("Run the weather check again for these settings.")
            report = self.result.report
            if time.time()-report["checked_at"] > CHECK_TTL:
                raise ValueError("Weather check has expired. Run it again.")
            if not report["can_save"]:
                raise ValueError("Correct the unrecognized station identifiers before saving.")
            if report["requires_ack"] and acknowledge is not True:
                raise ValueError("Acknowledge the weather warnings before saving.")
            return self.result



class SetupServer(HTTPServer):
    def __init__(self, port, config_path):
        self.config_path = Path(config_path)
        self.token = secrets.token_hex(32)
        self.check_job = None
        self.board = None
        self.guest = None
        super().__init__(("127.0.0.1", port), Handler)

    def start_check(self, config):
        if self.check_job is not None and self.check_job.snapshot()["state"] == "running":
            if self.check_job.signature != fingerprint(config):
                raise ValueError("Another weather check is running. Wait for it to finish.")
            return self.check_job
        self.check_job = CheckJob(config)
        return self.check_job

    def apply_board(self, config, checked):
        self.stop_board()
        new_board = VirtualBoard(config, checked)
        self.board = new_board
        try:
            self.guest = start_guest(config, new_board.store, new_board.radar)
        except OSError as exc:
            # A guest port conflict must not prevent the LED simulator running.
            return None, f"Guest map could not start: {exc}"
        return self.guest.url if self.guest else None, None

    def stop_board(self):
        if self.guest is not None:
            self.guest.close()
            self.guest = None
        if self.board is not None:
            self.board.stop()
            self.board = None

    def server_close(self):
        self.stop_board()
        super().server_close()

    def get_config(self):
        return load(self.config_path) if self.config_path.exists() else defaults()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Avoid a stream of routine board polling messages in the terminal.
        if len(args)>1:
            status = str(args[1])
            if self.path in ("/api/board/state", "/api/check/status", "/api/board/screen", "/api/board/radar/frame") and status == "200":
                return
            # No board after a portal restart is an expected idle state.
            if self.path in ("/api/board/state", "/api/board/screen", "/api/board/radar/frame") and status == "409":
                return
        super().log_message(format,*args)

    def response(self, status, payload, content_type="application/json"):
        body = json.dumps(payload, allow_nan=False).encode() if content_type == "application/json" else payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def allowed_host(self):
        host = self.headers.get("Host")
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.allowed_host():
            self.response(403, {"error": "Local host only"})
            return
        if self.path == "/":
            self.response(200, Path(__file__).with_name("setup.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/board":
            self.response(200, Path(__file__).with_name("board.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/basemap.json":
            self.response(200, Path(__file__).with_name("basemap.json").read_bytes(), "application/geo+json")
        elif self.path in ("/portal_session.js", "/radar_overlay.js"):
            self.response(200, Path(__file__).with_name(self.path[1:]).read_bytes(), "text/javascript; charset=utf-8")
        elif self.path == "/api/session":
            self.response(200, {"token": self.server.token})
        elif self.path == "/api/config":
            try:
                self.response(200, {"config": self.server.get_config(), "token": self.server.token,
                                    "displays": DISPLAYS, "legendItems": LEGEND_ITEMS})
            except (ValueError, OSError) as exc:
                self.response(400, {"error": str(exc)})
        else:
            self.response(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed_host():
            self.response(403, {"error": "Local host only", "code": "invalid_host"})
            return
        if not hmac.compare_digest(self.headers.get("X-Setup-Token", ""), self.server.token):
            self.response(403, {"error": "The local setup session has expired. Reconnect to the portal.",
                                "code": "session_expired"})
            return
        if self.path not in ("/api/validate", "/api/import", "/api/save", "/api/display-preview", "/api/check/start", "/api/check/status", "/api/board/state", "/api/board/screen", "/api/board/radar/frame", "/api/board/stop"):
            self.response(404, {"error": "Not found"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a JSON request within size limit")
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/check/start":
                c = validate(data["config"])
                self.response(200, self.server.start_check(c).snapshot())
            elif self.path == "/api/check/status":
                job = self.server.check_job
                if job is None or data.get("id") != job.id:
                    raise ValueError("Weather check not found.")
                self.response(200, job.snapshot())
            elif self.path.startswith("/api/board/"):
                board = self.server.board
                if self.path == "/api/board/stop":
                    self.server.stop_board()
                    self.response(200, {"stopped":True})
                elif board is None:
                    self.response(409, {"error":"No virtual board is running. Save and apply settings to start it."})
                elif self.path == "/api/board/state":
                    self.response(200, board.snapshot())
                elif self.path == "/api/board/radar/frame":
                    png = board.radar.image(data.get("generation"), data.get("stamp"))
                    if png is None:
                        self.response(404, {"error":"Radar frame unavailable"})
                    else:
                        self.response(200, {"image":"data:image/png;base64,"+base64.b64encode(png).decode("ascii")})
                else:
                    try:
                        output = BytesIO()
                        board.screen().save(output, format="PNG")
                    except ImportError as exc:
                        raise ValueError("Install Pillow to preview the screen.") from exc
                    self.response(200, {"image":"data:image/png;base64,"+base64.b64encode(output.getvalue()).decode("ascii")})
            elif self.path == "/api/import":
                c = data["config"]
                # Explicit import replaces existing assignments; validate against new geometry.
                c["airports"] = {}
                c["display"]["airports"] = []
                c["airports"] = import_airports(c, data["lines"], reverse=data.get("reverse", False))
                self.response(200, {"airports": c["airports"]})
            elif self.path == "/api/display-preview":
                from display_preview import SAMPLE_CODES, sample_page
                from config import TFT_MODES
                c = data["config"]
                # Preview is synthetic and independent of unfinished airport/legend assignments.
                c["airports"] = {}
                c["legend"]["location"] = "none"
                c["display"]["airports"] = []
                c = validate(c)
                if c["display"]["type"] != "st7796" or data["page"] not in TFT_MODES or data["airport"] not in SAMPLE_CODES:
                    raise ValueError("Select an ST7796 preview layout and sample airport")
                output = BytesIO()
                try:
                    sample_page(c, data["page"], data["airport"]).save(output, format="PNG")
                except ImportError as exc:
                    raise ValueError("Install Pillow from requirements-display.txt to render previews") from exc
                self.response(200, {"image": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")})
            else:
                c = validate(data["config"])
                applied = False
                guest_url = guest_error = None
                if self.path == "/api/save":
                    job = self.server.check_job
                    if job is None:
                        raise ValueError("Run the weather check before saving.")
                    checked = job.verified(c, data.get("check_id"), data.get("acknowledge"))
                    if type(data.get("apply_board", False)) is not bool:
                        raise ValueError("Invalid board option.")
                    # Persist verified location metadata, including recognized
                    # stations without current reports, for guest map restarts.
                    c["station_metadata"] = {
                        e["code"]: {"name": e["name"], "location": checked.locations.get(e["code"])}
                        for e in checked.report["entries"]
                    }
                    c = save(self.server.config_path, c)
                    if data.get("apply_board") is True:
                        guest_url, guest_error = self.server.apply_board(c, checked)
                        applied = True
                self.response(200, {"legend": legend_positions(c), "airports": len(c["airports"]),
                                    "saved": self.path == "/api/save", "board_applied":applied,
                                    "guest_url": guest_url, "guest_error": guest_error})
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.response(400, {"error": str(exc)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    with SetupServer(args.port, args.config) as server:
        print(f"Open http://127.0.0.1:{server.server_address[1]} (use an SSH tunnel for remote setup)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
