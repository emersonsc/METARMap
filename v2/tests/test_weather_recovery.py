"""Regression tests for timeout recovery and malformed METAR diagnostics."""
from io import BytesIO
import json
import time
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from unittest.mock import patch, Mock
from urllib.error import HTTPError

from weather import (FetchCycle, WeatherStore, fetch_cycle, parse, category,
                     retry_after_seconds, REQUEST_TIMEOUT)
from config import defaults


class Reply:
    def __init__(self, rows=None, status=200):
        self.status = status
        self.body = BytesIO(json.dumps(rows).encode())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self):
        return self.body.read()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.ids = {f"K{i:03}" for i in range(173)}
        self.row = {"icaoId":"K001", "obsTime":self.now-30, "fltCat":"VFR",
                    "wspd":8, "rawOb":"K001 231800Z 27008KT 10SM CLR"}
        self.other = {"icaoId":"K101", "obsTime":self.now-40, "fltCat":"IFR"}

    def test_partial_success_preserves_fresh_and_old_reports(self):
        store = WeatherStore()
        store.update(parse([self.other | {"obsTime":self.now-120}], self.ids), self.now-100)
        # First batch succeeds. A timeout on the second may not erase it.
        with patch("weather.urlopen",side_effect=[Reply([self.row]),TimeoutError("The read operation timed out")]) as request, \
             patch("weather.time.sleep"), self.assertLogs("weather",level="WARNING") as logs:
            cycle = fetch_cycle(self.ids)
        self.assertEqual(request.call_count,2)
        self.assertEqual(request.call_args.kwargs["timeout"],REQUEST_TIMEOUT)
        self.assertEqual(cycle.successful_batches,1)
        self.assertEqual(cycle.failed_station_count,73)
        self.assertIn("batch 2/2",cycle.error)
        self.assertIn("timed out",logs.output[0])
        store.apply_cycle(cycle,self.now)
        self.assertEqual(set(store.snapshot()),{"K001","K101"})
        self.assertEqual(store.snapshot()["K001"].category,"VFR")
        self.assertEqual(store.snapshot()["K101"].category,"IFR")
        self.assertTrue(store.status()["partial"])
        self.assertEqual(store.status()["last_success"],self.now)
        self.assertEqual(store.status()["last_complete"],self.now-100)
        self.assertEqual(store.status()["failed_station_count"],73)
        # Failed requests do not reset observation age.
        self.assertEqual(category(store.snapshot()["K101"],self.now+180*60,defaults()["weather"]),"UNKNOWN")

    def test_first_batch_timeout_still_requests_second(self):
        with patch("weather.urlopen",side_effect=[TimeoutError("timed out"),Reply([self.other])]), \
             patch("weather.time.sleep"), self.assertLogs("weather",level="WARNING"):
            cycle = fetch_cycle(self.ids)
        self.assertEqual(cycle.successful_batches,1)
        self.assertEqual(cycle.failed_station_count,100)
        self.assertIn("K101",cycle.observations)

    def test_204_is_success_and_recovery_clears_error(self):
        store=WeatherStore()
        obs=parse([self.row],self.ids)
        store.update(obs,self.now-200)
        store.apply_cycle(FetchCycle(total_batches=1,failed_station_count=1,failures=["timeout"]),self.now-100)
        self.assertEqual(store.status()["last_success"],self.now-200)
        self.assertFalse(store.status()["partial"])
        with patch("weather.urlopen",side_effect=[Reply(status=204),Reply([self.other])]),patch("weather.time.sleep"):
            cycle=fetch_cycle(self.ids)
        self.assertEqual(cycle.successful_batches,2)
        self.assertIsNone(cycle.error)
        store.apply_cycle(cycle,self.now)
        self.assertIsNone(store.status()["error"])
        self.assertEqual(store.status()["last_complete"],self.now)
        self.assertIn("K001",store.snapshot())

    def test_rate_limit_defers_remaining_and_honors_retry_after(self):
        err=HTTPError("https://example.invalid/",429,"Too Many Requests",{"Retry-After":"900"},BytesIO())
        with patch("weather.urlopen",side_effect=err) as request,patch("weather.time.sleep"),self.assertLogs("weather",level="WARNING"):
            cycle=fetch_cycle(self.ids)
        self.assertEqual(request.call_count,1)
        self.assertEqual(cycle.failed_station_count,173)
        self.assertEqual(cycle.retry_after,900)
        self.assertEqual(cycle.successful_batches,0)
        self.assertIn("deferred",cycle.error)

    def test_retry_after_http_date(self):
        self.assertEqual(retry_after_seconds({"Retry-After":"900"}),900)
        future=format_datetime(datetime.fromtimestamp(self.now+600,timezone.utc),usegmt=True)
        with patch("weather.time.time",return_value=self.now):
            self.assertEqual(retry_after_seconds({"Retry-After":future}),600)
        self.assertEqual(retry_after_seconds({"Retry-After":"garbage"}),0)

    def test_malformed_rows_identify_station_and_reason(self):
        missing={"icaoId":"K101","fltCat":"VFR"}
        future=self.row | {"icaoId":"K102","obsTime":self.now+3600}
        with self.assertLogs("weather",level="WARNING") as logs:
            reports=parse([missing,missing,future,self.row],self.ids)
        self.assertEqual(set(reports),{"K001"})
        self.assertEqual(len(logs.output),2)
        self.assertIn("K101: missing or invalid obsTime",logs.output[0])
        self.assertIn("K102: obsTime is",logs.output[1])
        self.assertIn("ahead of local UTC clock",logs.output[1])

    def test_bad_optional_cloud_field_does_not_discard_valid_report(self):
        result=parse([self.row | {"clouds":123}],self.ids)
        self.assertEqual(result["K001"].category,"VFR")
        self.assertEqual(result["K001"].clouds,())

    def test_iso_obs_time_and_timezone_validation(self):
        stamp=datetime.fromtimestamp(self.now-10,timezone.utc).isoformat()
        result=parse([self.row | {"obsTime":stamp}],self.ids)
        self.assertEqual(result["K001"].epoch,self.now-10)
        with self.assertLogs("weather",level="WARNING") as logs:
            result=parse([self.row | {"obsTime":"2026-12-23T12:00:00"}],self.ids)
        self.assertEqual(result,{})
        self.assertIn("obsTime must include timezone",logs.output[0])

    def test_first_retry_60_seconds_then_normal_schedule(self):
        bad=FetchCycle(total_batches=2,successful_batches=1,failed_station_count=73,failures=["timeout"])
        good=FetchCycle(total_batches=2,successful_batches=2)
        stop=Mock()
        stop.is_set.return_value=False
        stop.wait.side_effect=[False,True]
        # Stop before next cycle after the second wait.
        def stopped_after_recovery(delay):
            if delay==300:
                stop.is_set.return_value=True
                return True
            return False
        stop.wait.side_effect=stopped_after_recovery
        with patch("weather.fetch_cycle",side_effect=[bad,good]),self.assertLogs("weather",level="WARNING") as logs:
            WeatherStore().run(self.ids,300,stop)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list],[60,300])
        self.assertIn("next attempt in 60s",logs.output[0])


if __name__ == "__main__":
    unittest.main()
