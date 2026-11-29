import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from helpers import ME, TOKEN, Clock, Transport, detail, page, session

from throne_health_sync.cache import Cache
from throne_health_sync.client import Client
from throne_health_sync.errors import SafeError
from throne_health_sync.report import list_sessions, summarize
from throne_health_sync.service import refresh_detail, sync
from throne_health_sync.validation import Window, parse_time

NOW = parse_time("2026-11-28T18:00:00Z")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name).resolve() / "data"

    def tearDown(self):
        self.temp.cleanup()

    def client(self, *responses):
        clock = Clock()
        return Client(TOKEN, transport=Transport(*responses), sleep=clock.sleep, monotonic=clock.monotonic)

    def test_nullable_means_bristol_denominators_and_evacuations(self):
        rows = [session("SE-one", "2026-11-27T08:00:00Z"),
                session("SE-two", "2026-11-27T15:00:00Z", scores={"bristolStoolScale": 7, "gutHealthScore": 100}),
                session("SE-null", "2026-11-27T16:00:00Z", scores={}),
                session("SE-pee", "2026-11-27T17:00:00Z", hasStool=False, hasUrination=True, scores={}),
                session("SE-today", "2026-11-28T10:00:00Z")]
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page(rows)), Window(None, NOW), now=lambda: NOW)
            refresh_detail(cache, self.client(ME, detail(**rows[0])), "SE-one", now=lambda: NOW)
            report = summarize(cache, days=1, timezone="America/Denver", now=NOW)
            current = report["current"]
            self.assertEqual(current["recorded_sessions"], 4)
            self.assertEqual(current["stool_sessions"], 3)
            self.assertEqual(current["urine_sessions"], 1)
            self.assertEqual(current["bristol"]["known_stool_sessions"], 2)
            self.assertEqual(current["bristol"]["types_3_4"], {"numerator": 1, "denominator": 2, "proportion": 0.5})
            self.assertEqual(current["bristol"]["types_6_7"]["numerator"], 1)
            self.assertEqual(current["score_means"]["gutHealthScore"], {"mean": 50.0, "n": 2})
            self.assertIsNone(current["score_means"]["hydrationScore"]["mean"])
            self.assertEqual(current["evacuations"]["known_total"], 2)
            self.assertEqual(current["evacuations"]["stool_sessions_with_measurement"], 1)
            self.assertEqual(current["overnight_proxy"]["recorded_sessions"], 1)
            self.assertTrue(current["coverage"]["complete"])
            self.assertTrue(report["current_partial_day_excluded"])

    def test_dst_calendar_days_and_overnight_fold(self):
        now = parse_time("2026-11-02T19:00:00Z")
        rows = [session("SE-fold-a", "2026-11-01T07:30:00Z"), session("SE-fold-b", "2026-11-01T08:30:00Z")]
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page(rows)), Window(None, now), now=lambda: now)
            result = summarize(cache, days=1, timezone="America/Denver", now=now)
            self.assertEqual(result["current"]["window"]["elapsed_hours"], 25)
            self.assertEqual(result["previous"]["window"]["elapsed_hours"], 24)
            self.assertEqual(result["current"]["overnight_proxy"]["recorded_sessions"], 2)
            self.assertEqual(result["current"]["daily"][0]["date"], "2026-11-01")
            spring_now = parse_time("2026-03-09T18:00:00Z")
            spring = summarize(cache, days=1, timezone="America/Denver", now=spring_now)
            self.assertEqual(spring["current"]["window"]["elapsed_hours"], 23)

    def test_partial_stale_unknown_coverage_and_no_zero_imputation(self):
        with Cache(self.directory, write=True) as cache:
            collected = NOW - timedelta(days=2)
            sync(cache, self.client(ME, page()), Window(parse_time("2026-11-26T12:00:00Z"), collected), now=lambda: collected)
            report = summarize(cache, days=7, timezone="UTC", now=NOW)
            self.assertTrue(report["current"]["coverage"]["partial"])
            self.assertTrue(report["current"]["coverage"]["stale"])
            self.assertEqual(report["previous"]["coverage"]["status"], "unknown")
            self.assertIsNone(report["current"]["evacuations"]["known_total"])
            self.assertIsNone(report["current"]["bristol"]["types_3_4"]["proportion"])
            self.assertFalse(report["comparison"]["coverage_sufficient"])

    def test_exact_exclusive_boundary_not_claimed_as_covered(self):
        with Cache(self.directory, write=True) as cache:
            start = parse_time("2026-11-27T00:00:00Z")
            end = parse_time("2026-11-28T00:00:00Z")
            sync(cache, self.client(ME, page()), Window(start, end), now=lambda: NOW)
            self.assertFalse(cache.coverage(start, end, now=NOW)["complete"])
            sync(cache, self.client(ME, page()), Window(start-timedelta(microseconds=1), end), now=lambda: NOW)
            self.assertTrue(cache.coverage(start, end, now=NOW)["complete"])

    def test_sessions_filters_limits_counts_and_invalid_arguments(self):
        with Cache(self.directory, write=True) as cache:
            sync(cache, self.client(ME, page([session("SE-a"), session("SE-b", hasStool=False, hasUrination=True)])), Window(None, NOW), now=lambda: NOW)
            result = list_sessions(cache, days=30, limit=1, kind="all", now=NOW)
            self.assertEqual((result["count"], result["total"], result["has_more"]), (1, 2, True))
            result = list_sessions(cache, days=30, limit=10, kind="urine", now=NOW)
            self.assertEqual(result["count"], 1)
            self.assertTrue(result["coverage"]["filtered"])
            for kwargs in ({"days": 0}, {"days": -1}, {"days": 4000}, {"timezone": "Made/Up"}):
                with self.assertRaises(SafeError):
                    summarize(cache, now=NOW, **kwargs)


if __name__ == "__main__":
    unittest.main()
