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

from config import DISPLAYS, LEGEND_ITEMS, defaults, import_airports, legend_positions, load, save, validate

MAX_BODY = 256 * 1024


class SetupServer(HTTPServer):
    def __init__(self, port, config_path):
        self.config_path = Path(config_path)
        self.token = secrets.token_hex(32)
        super().__init__(("127.0.0.1", port), Handler)

    def get_config(self):
        return load(self.config_path) if self.config_path.exists() else defaults()


class Handler(BaseHTTPRequestHandler):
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
        elif self.path == "/api/config":
            try:
                self.response(200, {"config": self.server.get_config(), "token": self.server.token,
                                    "displays": DISPLAYS, "legendItems": LEGEND_ITEMS})
            except (ValueError, OSError) as exc:
                self.response(400, {"error": str(exc)})
        else:
            self.response(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed_host() or not hmac.compare_digest(self.headers.get("X-Setup-Token", ""), self.server.token):
            self.response(403, {"error": "Invalid local setup session"})
            return
        if self.path not in ("/api/validate", "/api/import", "/api/save", "/api/display-preview"):
            self.response(404, {"error": "Not found"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a JSON request within size limit")
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/import":
                c = data["config"]
                # Explicit import replaces existing assignments; validate against new geometry.
                c["airports"] = {}
                c["display"]["airports"] = []
                c["airports"] = import_airports(c, data["lines"])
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
                if self.path == "/api/save":
                    save(self.server.config_path, c)
                self.response(200, {"legend": legend_positions(c), "airports": len(c["airports"]),
                                    "saved": self.path == "/api/save"})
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
