import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from helpers import ME, TOKEN, Clock, Transport, detail, page, session

from throne_health_sync.cache import Cache
from throne_health_sync.client import Client, Response
from throne_health_sync.errors import SafeError
from throne_health_sync.service import refresh_detail, sync
from throne_health_sync.validation import Window, parse_time

NOW = parse_time("2026-11-28T18:00:00Z")
ALL = Window(None, NOW)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve() / "data"

    def tearDown(self):
        self.temp.cleanup()

    def client(self, *responses):
        clock = Clock()
        return Client(TOKEN, transport=Transport(*responses), sleep=clock.sleep, monotonic=clock.monotonic)

    def seed(self, *rows):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page(rows)), ALL, now=lambda: NOW)

    def test_missing_status_does_not_create_cache(self):
        with Cache(self.directory) as cache:
            self.assertFalse(cache.status()["cache_exists"])
            with self.assertRaises(SafeError):
                cache.rows()
        self.assertFalse(self.directory.exists())

    def test_idempotent_upsert_privacy_and_permissions(self):
        self.seed(session())
        self.seed(session())
        with Cache(self.directory) as cache:
            self.assertEqual(len(cache.rows()), 1)
            self.assertEqual(cache.status()["account_id"], ME["id"])
            self.assertNotIn("Synthetic", str(cache.status()))
            self.assertIsNotNone(cache.status()["last_success"])
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        for path in self.directory.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_account_mismatch_preserves_previous_data(self):
        self.seed(session())
        with Cache(self.directory, write=True) as cache:
            old = cache.status()["last_success"]
            with self.assertRaises(SafeError):
                sync(cache, self.client(dict(ME, id="different")), ALL, now=lambda: NOW + timedelta(hours=1))
            self.assertEqual(len(cache.rows()), 1)
            self.assertEqual(cache.status()["last_success"], old)
            self.assertEqual(cache.status()["last_failure"]["code"], "account_mismatch")

    def test_failed_partial_sync_atomicity_then_success_clears_failure(self):
        self.seed(session())
        with Cache(self.directory, write=True) as cache:
            before = cache.rows()
            with self.assertRaises(SafeError):
                sync(cache, self.client(ME, page([session("SE-new")], "next"), Response(401, {}, b"secret")), ALL,
                     now=lambda: NOW + timedelta(hours=1))
            self.assertEqual(cache.rows(), before)
            self.assertEqual(cache.status()["last_attempt"]["state"], "failed")
            self.assertEqual(cache.status()["last_failure"]["code"], "http_401")
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW + timedelta(hours=2))
            self.assertIsNone(cache.status()["last_failure"])
            self.assertEqual(cache.status()["last_attempt"]["state"], "success")

    def test_reconciliation_deletes_only_strict_window(self):
        self.seed(session("SE-left", "2026-11-01T00:00:00Z"), session(), session("SE-right", "2026-11-25T00:00:00Z"))
        selected = Window(parse_time("2026-11-01T00:00:00Z"), parse_time("2026-11-25T00:00:00Z"))
        with Cache(self.directory, write=True) as cache:
            result = sync(cache, self.client(ME, page()), selected, now=lambda: NOW)
            self.assertEqual(result["deleted"], 1)
            self.assertEqual({r["summary"]["id"] for r in cache.rows()}, {"SE-left", "SE-right"})

    def test_detail_refresh_preserve_invalidate(self):
        self.seed(session())
        with Cache(self.directory, write=True) as cache:
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            self.assertIsNotNone(cache.session("SE-synthetic")["detail"])
            sync(cache, self.client(ME, page([session()])), ALL, now=lambda: NOW)
            self.assertIsNotNone(cache.session("SE-synthetic")["detail"])
            sync(cache, self.client(ME, page([session(updated="2026-11-21T12:00:00Z")])), ALL, now=lambda: NOW)
            self.assertIsNone(cache.session("SE-synthetic")["detail"])
            self.assertIsNone(cache.session("SE-synthetic")["detail_fetched_at"])

    def test_detail_cannot_bind_to_other_account_or_wrong_id(self):
        self.seed(session())
        with Cache(self.directory, write=True) as cache:
            for responses in ((dict(ME, id="other"),), (ME, detail(id="wrong"))):
                with self.assertRaises(SafeError):
                    refresh_detail(cache, self.client(*responses), "SE-synthetic", now=lambda: NOW)
            self.assertIsNone(cache.session("SE-synthetic")["detail"])

    def test_writer_lock_and_readers(self):
        self.seed(session())
        with Cache(self.directory, write=True):
            with self.assertRaises(SafeError):
                with Cache(self.directory, write=True):
                    pass
            with Cache(self.directory) as cache:
                self.assertEqual(len(cache.rows()), 1)
        with Cache(self.directory, write=True):
            pass

    def test_detail_only_cache_does_not_claim_coverage(self):
        with Cache(self.directory, write=True) as cache:
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            report = cache.coverage(parse_time("2026-11-01T00:00:00Z"), NOW, now=NOW)
            self.assertFalse(report["complete"])
            self.assertEqual(report["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
