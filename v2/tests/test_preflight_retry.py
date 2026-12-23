"""Setup weather checks retry only transient failures, without losing good batches."""
from io import BytesIO
import json
import ssl
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from preflight import AWC


class Reply:
    def __init__(self, rows=None, status=200):
        self.status = status
        self.body = BytesIO(json.dumps(rows).encode())

    def read(self):
        return self.body.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.body.close()


def http_error(code, headers=None):
    return HTTPError("https://example.invalid", code, "test", headers or {}, BytesIO())


class PreflightRetryTests(unittest.TestCase):
    def test_retry_keeps_completed_batch(self):
        ids = [f"K{i:03d}" for i in range(101)]
        first = [{"icaoId": code} for code in ids[:100]]
        second = [{"icaoId": ids[-1]}]
        progress = []
        with patch("preflight.urlopen", side_effect=[Reply(first), http_error(502), Reply(second)]) as fetch, \
             patch("preflight.time.sleep"), self.assertLogs("preflight", level="INFO"):
            self.assertEqual(list(AWC(progress.append).batches("metar", ids)), [first, second])
        urls = [call.args[0].full_url for call in fetch.call_args_list]
        self.assertEqual(len(urls), 3)
        self.assertNotEqual(urls[0], urls[1])
        self.assertEqual(urls[1], urls[2])
        self.assertTrue(any("HTTP 502" in msg and "2/3" in msg for msg in progress))
        self.assertTrue(any("recovered" in msg for msg in progress))

    def test_timeout_and_bad_gateway_recover(self):
        progress = []
        with patch("preflight.urlopen", side_effect=[TimeoutError("read timed out"), http_error(502), Reply([], 204)]) as fetch, \
             patch("preflight.time.sleep") as sleep, self.assertLogs("preflight", level="INFO"):
            self.assertEqual(AWC(progress.append).rows("metar", ["KHTL"]), [])
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 5])
        self.assertTrue(any("3/3" in msg and "recovered" in msg for msg in progress))

    def test_exhausted_retry_is_failure_not_empty_data(self):
        with patch("preflight.urlopen", side_effect=[http_error(502) for _ in range(3)]) as fetch, \
             patch("preflight.time.sleep"), self.assertLogs("preflight", level="WARNING"):
            with self.assertRaisesRegex(OSError, "502.*failed after 3 attempts"):
                AWC().rows("metar", ["KHTL"])
        self.assertEqual(fetch.call_count, 3)

    def test_rate_limit_and_permanent_errors_not_retried(self):
        for code, message in [(429, "Wait at least 90s"), (400, "HTTP 400"), (403, "HTTP 403"), (404, "HTTP 404")]:
            with self.subTest(code=code), \
                 patch("preflight.urlopen", side_effect=http_error(code, {"Retry-After": "90"})) as fetch, \
                 patch("preflight.time.sleep") as sleep:
                with self.assertRaisesRegex(OSError, message):
                    AWC().rows("metar", ["KHTL"])
                fetch.assert_called_once()
                sleep.assert_not_called()

    def test_retry_after(self):
        with patch("preflight.urlopen", side_effect=[http_error(503, {"Retry-After": "10"}), Reply([])]) as fetch, \
             patch("preflight.time.sleep") as sleep, self.assertLogs("preflight", level="INFO"):
            self.assertEqual(AWC().rows("metar", ["KHTL"]), [])
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(10)

    def test_long_retry_after_stops(self):
        with patch("preflight.urlopen", side_effect=http_error(503, {"Retry-After": "120"})) as fetch, \
             patch("preflight.time.sleep") as sleep:
            with self.assertRaisesRegex(OSError, "120s wait"):
                AWC().rows("metar", ["KHTL"])
        fetch.assert_called_once()
        sleep.assert_not_called()

    def test_schema_and_certificate_errors_not_retried(self):
        with patch("preflight.urlopen", return_value=Reply({"error": "bad schema"})) as fetch:
            with self.assertRaises(ValueError):
                AWC().rows("metar", ["KHTL"])
        fetch.assert_called_once()
        with patch("preflight.urlopen", side_effect=URLError(ssl.SSLCertVerificationError("bad cert"))) as fetch:
            with self.assertRaisesRegex(OSError, "TLS certificate"):
                AWC().rows("metar", ["KHTL"])
        fetch.assert_called_once()
