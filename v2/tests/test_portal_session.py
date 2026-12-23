"""The restart recovery endpoint stays behind the existing local-host boundary."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from portal import SetupServer


class PortalSessionTests(unittest.TestCase):
    def test_restart_renews_token_but_old_token_stays_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)/"config.json"
            with SetupServer(0, config) as previous:
                old_token = previous.token
            with SetupServer(0, config) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_address[1]}"
                def rejected(path, code, **kwargs):
                    with self.assertRaises(HTTPError) as cm:
                        urlopen(Request(base+path, **kwargs), timeout=3)
                    with cm.exception as error:
                        self.assertEqual(error.code, code)
                        return json.load(error)
                def poll(token):
                    return rejected("/api/board/state", 403 if token==old_token else 409,
                                    data=b"{}", headers={"Content-Type":"application/json",
                                                         "X-Setup-Token":token})
                try:
                    self.assertNotEqual(old_token, server.token)
                    self.assertEqual(poll(old_token)["code"], "session_expired")
                    with urlopen(base+"/api/session", timeout=3) as response:
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        token = json.load(response)["token"]
                    self.assertEqual(token, server.token)
                    self.assertIn("No virtual board", poll(token)["error"])
                    self.assertEqual(poll(old_token)["code"], "session_expired")
                    with urlopen(base+"/portal_session.js", timeout=3) as response:
                        self.assertIn(b"class PortalSession", response.read())
                    self.assertEqual(rejected("/api/session",403,
                                              headers={"Host":"untrusted.example"})["error"],"Local host only")
                    error = rejected("/api/board/state",403, data=b"{}",
                                     headers={"Host":"untrusted.example",
                                              "Content-Type":"application/json",
                                              "X-Setup-Token":token})
                    self.assertEqual(error["code"],"invalid_host")
                finally:
                    server.shutdown()
                    thread.join(3)
