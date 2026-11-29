"""Synthetic regressions for scope-specific failures and acquisition horizons."""
import contextlib
import io
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from helpers import ME, TOKEN, Clock, Transport, detail, page, session

from throne_health_sync.cache import Cache
from throne_health_sync.cli import main
from throne_health_sync.client import Client, Response
from throne_health_sync.errors import SafeError
from throne_health_sync.report import summarize
from throne_health_sync.service import refresh_detail, sync
from throne_health_sync.validation import Window, parse_time, stamp

NOW = parse_time("2026-11-28T18:00:00Z")
ALL = Window(None, NOW)


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve() / "data"

    def tearDown(self):
        self.temp.cleanup()

    def client(self, *responses):
        clock = Clock()
        return Client(TOKEN, transport=Transport(*responses), sleep=clock.sleep, monotonic=clock.monotonic)

    def fail_sync(self, cache, window=ALL):
        with self.assertRaises(SafeError):
            sync(cache, self.client(ME, Response(401, {}, b"synthetic")), window, now=lambda: NOW)

    def fail_detail(self, cache, session_id):
        with self.assertRaises(SafeError):
            refresh_detail(cache, self.client(ME, Response(404, {}, b"synthetic")), session_id, now=lambda: NOW)

    def test_detail_failure_and_recovery_cannot_erase_sync_failure(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW)
            self.fail_sync(cache)
            self.fail_detail(cache, "SE-synthetic")
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            self.assertEqual(cache.status()["last_failure"]["operation"], "sync")
            self.assertFalse(summarize(cache, now=NOW)["comparison"]["coverage_sufficient"])
        with Cache(self.directory, write=True) as cache:
            self.assertEqual(cache.status()["last_failure"]["code"], "http_401")
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW)
            self.assertIsNone(cache.status()["last_failure"])
            self.assertTrue(summarize(cache, now=NOW)["comparison"]["coverage_sufficient"])

    def test_unrelated_sync_cannot_repair_current_failure(self):
        old = Window(parse_time("2020-01-01T00:00:00Z"), parse_time("2020-01-02T00:00:00Z"))
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW)
            self.fail_sync(cache)
            sync(cache, self.client(ME, page()), old, now=lambda: NOW)
            self.assertIsNotNone(cache.status()["last_failure"])
            self.assertFalse(summarize(cache, now=NOW)["comparison"]["coverage_sufficient"])

    def test_detail_success_only_repairs_same_session_failure(self):
        with Cache(self.directory, write=True) as cache:
            self.fail_detail(cache, "SE-other")
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            self.assertEqual(cache.status()["last_failure"]["session_id"], "SE-other")
            refresh_detail(cache, self.client(ME, detail(id="SE-other")), "SE-other", now=lambda: NOW)
            self.assertIsNone(cache.status()["last_failure"])

    def test_disjoint_failures_repaired_by_scope_and_report_filters(self):
        old = Window(parse_time("2020-01-01T00:00:00Z"), parse_time("2020-01-02T00:00:00Z"))
        recent = Window(NOW-timedelta(days=20), NOW)
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW)
            self.fail_sync(cache, old)
            self.fail_sync(cache, recent)
            sync(cache, self.client(ME, page([session()])), recent, now=lambda: NOW)
            self.assertEqual(cache.status()["last_failure"]["requested_range"], old.as_dict())
            self.assertTrue(summarize(cache, now=NOW)["comparison"]["coverage_sufficient"])
            sync(cache, self.client(ME, page()), old, now=lambda: NOW)
            self.assertIsNone(cache.status()["last_failure"])

    def test_future_cli_bounds_rejected_before_storage_and_network(self):
        def no_client():
            self.fail("Future bounds must fail before accessing credentials or network")
        with contextlib.redirect_stderr(io.StringIO()):
            code = main(["--data-dir", str(self.directory), "sync", "--start-before", "2027-01-01T00:00:00Z"],
                        client_factory=no_client, now=lambda: NOW)
        self.assertEqual(code, 2)
        self.assertFalse(self.directory.exists())

    def test_service_refuses_future_window_without_requests(self):
        transport = Transport()
        clock = Clock()
        client = Client(TOKEN, transport=transport, sleep=clock.sleep, monotonic=clock.monotonic)
        with Cache(self.directory, write=True) as cache:
            with self.assertRaises(SafeError) as error:
                sync(cache, client, Window(None, NOW+timedelta(days=1)), now=lambda: NOW)
            self.assertEqual(error.exception.code, "future_range")
            self.assertEqual(transport.calls, [])
            self.assertIsNone(cache.status()["last_success"])

    def test_legacy_future_coverage_is_clamped_to_fetch_time(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page()), ALL, now=lambda: NOW)
            with cache.db:
                cache.db.execute("UPDATE coverage SET start_before=?", (stamp(NOW+timedelta(days=30)),))
            tomorrow = parse_time("2026-11-29T06:00:00Z")
            report = summarize(cache, now=tomorrow)
            self.assertFalse(report["current"]["coverage"]["complete"])
            self.assertFalse(report["comparison"]["coverage_sufficient"])


if __name__ == "__main__":
    unittest.main()
