"""Additional synthetic bounds, integrity, privacy and failure regressions."""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from helpers import ME, TOKEN, Clock, Transport, detail, page, session

from throne_health_sync.cache import Cache
from throne_health_sync.cli import main
from throne_health_sync.client import BASE_URL, MAX_BODY, Client, Request, Response, https_transport
from throne_health_sync.errors import SafeError
from throne_health_sync.report import summarize
from throne_health_sync.security import load_token, store_token
from throne_health_sync.service import refresh_detail, sync
from throne_health_sync.validation import Window, parse_time, session_detail, session_summary

NOW = parse_time("2026-11-28T18:00:00Z")


class BoundsTests(unittest.TestCase):
    def client(self, *responses, **kwargs):
        clock = Clock()
        return Client(TOKEN, transport=Transport(*responses), sleep=clock.sleep, monotonic=clock.monotonic, **kwargs)

    def test_max_pages_preserves_bounded_request_count(self):
        transport = Transport(page([session()], "next"))
        clock = Clock()
        client = Client(TOKEN, transport=transport, sleep=clock.sleep, monotonic=clock.monotonic, max_pages=1)
        with self.assertRaises(SafeError) as ctx:
            client.sessions(Window(None, NOW), ME["id"])
        self.assertEqual(ctx.exception.code, "page_limit")
        self.assertEqual(len(transport.calls), 1)

    def test_network_retry_does_not_echo_exception(self):
        self.assertEqual(self.client(OSError(TOKEN), ME).me(), ME)
        with self.assertRaises(SafeError) as ctx:
            self.client(*[OSError(TOKEN)] * 4).me()
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(ctx.exception.code, "network_error")

    def test_malformed_retry_after_and_http_date(self):
        with self.assertRaises(SafeError) as ctx:
            self.client(Response(429, {"Retry-After": TOKEN}, b"")).me()
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(self.client(Response(429, {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, b""), ME).me(), ME)

    def test_number_schema_null_zero_and_boolean(self):
        self.assertEqual(session_summary(session())["scores"]["gutHealthScore"], 0)
        for score in ({"bristolStoolScale": 0}, {"bristolStoolScale": 8}, {"gutHealthScore": True}, {"hydrationScore": float("nan")}, {"gutHealthScore": "1"}):
            with self.subTest(score=score), self.assertRaises(SafeError):
                session_summary(session(scores=score))
        for value in (2, "2.0", "-1", " 2", "9223372036854775808"):
            with self.subTest(value=value), self.assertRaises(SafeError):
                session_detail(detail(bathroomHabits={"numberOfEvacuations": value}))
        self.assertEqual(session_detail(detail(bathroomHabits={"numberOfEvacuations": "0"}))["bathroomHabits"]["numberOfEvacuations"], "0")

    def test_private_route_cannot_be_used_for_other_endpoint(self):
        client = self.client()
        for path in ("/other", "/me/sessions/../../me", "/me/sessions/a?token=x", "http://example.com/me"):
            with self.assertRaises(SafeError):
                client._get(path)
        for url in ("http://api.thronescience.com/personal/v1/me", "https://evil.invalid/personal/v1/me", BASE_URL + "/me/extra"):
            with self.assertRaises(SafeError):
                https_transport(Request(url, {}))
        with self.assertRaises(SafeError):
            https_transport(Request(BASE_URL + "/me", {}, method="POST"))

    def test_transport_size_and_length_integrity(self):
        request = Request(BASE_URL + "/me", {})
        with patch("throne_health_sync.client.http.client.HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.getheaders.return_value = []
            response.getheader.return_value = str(MAX_BODY + 1)
            with self.assertRaises(SafeError):
                https_transport(request)
            response.getheader.return_value = "50"
            response.read1.side_effect = [b"{}", b""]
            with self.assertRaises(SafeError):
                https_transport(request)

    def test_transport_read_deadline(self):
        with patch("throne_health_sync.client.http.client.HTTPSConnection") as connection, patch("throne_health_sync.client.time.monotonic", side_effect=[0, 31]):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.getheaders.return_value = []
            response.getheader.return_value = None
            with self.assertRaises(SafeError) as ctx:
                https_transport(Request(BASE_URL + "/me", {}))
            self.assertEqual(ctx.exception.code, "network_timeout")


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.directory = self.base / "data"

    def tearDown(self):
        self.temp.cleanup()

    def client(self, *responses):
        clock = Clock()
        return Client(TOKEN, transport=Transport(*responses), sleep=clock.sleep, monotonic=clock.monotonic)

    def test_new_failed_sync_unknown_and_names_never_persisted(self):
        with Cache(self.directory, write=True) as cache:
            with self.assertRaises(SafeError):
                sync(cache, self.client(ME, Response(401, {}, b"PRIVATE NAME")), Window(None, NOW), now=lambda: NOW)
            self.assertEqual(cache.status()["coverage_status"], "unknown")
            self.assertIsNone(cache.status()["last_success"])
            self.assertIsNone(cache.status()["account_id"])
            report = summarize(cache, days=7, now=NOW)
            self.assertEqual(report["current"]["coverage"]["status"], "unknown")
        raw = (self.directory / "cache.sqlite3").read_bytes()
        for secret in (TOKEN.encode(), b"PRIVATE NAME", b"Synthetic", b"Fixture"):
            self.assertNotIn(secret, raw)

    def test_detail_refresh_404_keeps_previous_detail_and_sync_failure(self):
        with Cache(self.directory, write=True) as cache:
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            previous = cache.rows()
            with self.assertRaises(SafeError):
                refresh_detail(cache, self.client(ME, Response(404, {}, b"bad")), "SE-synthetic", now=lambda: NOW)
            self.assertEqual(cache.rows(), previous)
            self.assertEqual(cache.status()["last_failure"]["code"], "http_404")
            with self.assertRaises(SafeError):
                sync(cache, self.client(ME, Response(401, {}, b"")), Window(None, NOW), now=lambda: NOW)
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            self.assertEqual(cache.status()["last_failure"]["code"], "http_401")

    def test_same_updated_different_summary_invalidates_detail(self):
        with Cache(self.directory, write=True) as cache:
            refresh_detail(cache, self.client(ME, detail()), "SE-synthetic", now=lambda: NOW)
            sync(cache, self.client(ME, page([session(scores={"bristolStoolScale": 7})])), Window(None, NOW), now=lambda: NOW)
            self.assertIsNone(cache.session("SE-synthetic")["detail"])

    def test_moved_id_outside_requested_window_is_not_mutated(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session()])), Window(None, NOW), now=lambda: NOW)
            old = cache.rows()
            selected = Window(parse_time("2026-11-21T00:00:00Z"), NOW)
            with self.assertRaises(SafeError):
                sync(cache, self.client(ME, page([session(start="2026-11-22T00:00:00Z")])), selected, now=lambda: NOW)
            self.assertEqual(cache.rows(), old)

    def test_mid_transaction_write_failure_rolls_back_delete(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session()])), Window(None, NOW), now=lambda: NOW)
            before = cache.rows()
            with patch.object(cache, "_upsert", side_effect=sqlite3.OperationalError("synthetic failure")), self.assertRaises(sqlite3.OperationalError):
                sync(cache, self.client(ME, page([session("SE-new")])), Window(None, NOW), now=lambda: NOW)
            self.assertEqual(cache.rows(), before)
            self.assertEqual(cache.status()["last_failure"]["code"], "local_failure")

    def test_symlink_and_insecure_cache_paths_refused(self):
        self.directory.mkdir(mode=0o755)
        with self.assertRaises(SafeError):
            with Cache(self.directory, write=True):
                pass
        self.directory.chmod(0o700)
        other = self.base / "other"
        other.write_text("not database")
        other.chmod(0o600)
        (self.directory / "cache.sqlite3").symlink_to(other)
        with self.assertRaises(SafeError):
            with Cache(self.directory):
                pass
        self.assertEqual(other.read_text(), "not database")

    def test_empty_or_corrupt_db_cli_error_safe(self):
        self.directory.mkdir(mode=0o700)
        path = self.directory / "cache.sqlite3"
        path.write_bytes(b"not a database " + TOKEN.encode())
        path.chmod(0o600)
        with patch.dict(os.environ, {"THRONE_TOKEN_FILE": str(self.base / "missing")}, clear=True), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(main(["--data-dir", str(self.directory), "status"]), 2)
        self.assertNotIn(TOKEN, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["error"]["code"], "local_io")

    def test_overlapping_coverage_unions_but_touching_exclusions_do_not(self):
        start = parse_time("2026-11-01T00:00:00Z")
        middle = start + timedelta(days=1)
        end = middle + timedelta(days=1)
        with Cache(self.directory, write=True) as cache:
            for window in (Window(None, middle), Window(middle, end)):
                sync(cache, self.client(ME, page()), window, now=lambda: NOW)
            self.assertFalse(cache.coverage(start, end, now=NOW)["complete"])
            sync(cache, self.client(ME, page()), Window(middle-timedelta(microseconds=1), end), now=lambda: NOW)
            self.assertTrue(cache.coverage(start, end, now=NOW)["complete"])

    def test_auth_failure_records_attempt_without_claiming_success(self):
        with patch.dict(os.environ, {"THRONE_TOKEN": "invalid synthetic token"}, clear=True), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(main(["--data-dir", str(self.directory), "sync"]), 2)
        self.assertNotIn("invalid synthetic token", output.getvalue())
        with Cache(self.directory) as cache:
            self.assertEqual(cache.status()["last_failure"]["code"], "invalid_token")
            self.assertIsNone(cache.status()["last_success"])

    def test_readers_hold_a_consistent_report_snapshot(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page()), Window(None, NOW), now=lambda: NOW)
        with Cache(self.directory) as cache:
            self.assertTrue(cache.db.in_transaction)
            self.assertEqual(cache.db.execute("PRAGMA query_only").fetchone()[0], 1)

    def test_hard_link_secret_refused_and_token_file_newline_not_repaired(self):
        path = self.base / "token"
        store_token(TOKEN, path)
        link = self.base / "hardlink"
        os.link(path, link)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SafeError):
            load_token(path)
        link.unlink()
        path.write_text(TOKEN + "\n")
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SafeError):
            load_token(path)


if __name__ == "__main__":
    unittest.main()
