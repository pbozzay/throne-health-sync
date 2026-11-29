"""Private SQLite cache with an independent lifetime writer lock."""
import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .errors import SafeError
from .security import check_private_file, private_dir, reject_symlink_components
from .validation import UTC, parse_time, stamp, utc_now

DEFAULT_DATA_DIR = Path.home() / ".local/share/throne-health-sync"


def data_path(value=None):
    return Path(value if value is not None else os.environ.get("THRONE_DATA_DIR", DEFAULT_DATA_DIR)).expanduser().absolute()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def private_database(path):
    reject_symlink_components(path)
    if not path.exists():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(fd)
        except FileExistsError:
            pass
    check_private_file(path)
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            check_private_file(sidecar)


class Cache:
    def __init__(self, directory=None, *, write=False):
        self.directory, self.write = data_path(directory), write
        self.path = self.directory / "cache.sqlite3"
        self.db = self.lock = None

    def __enter__(self):
        try:
            private_dir(self.directory, create=self.write)
            if not self.write and not self.path.exists():
                reject_symlink_components(self.path)
                return self
            if self.write:
                lock_path = self.directory / ".writer.sqlite3"
                private_database(lock_path)
                self.lock = sqlite3.connect(lock_path, timeout=0)
                try:
                    self.lock.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError:
                    raise SafeError("cache_busy", "Another writer holds the cache; retry after it finishes.") from None
                private_database(self.path)
                self.db = sqlite3.connect(self.path, timeout=5)
            else:
                check_private_file(self.path)
                self.db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)
                self.db.execute("PRAGMA query_only=ON")
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA trusted_schema=OFF")
            if not self.write:
                # All rows and coverage metadata in an offline report share one snapshot.
                self.db.execute("BEGIN")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1) or (version == 0 and not self.write):
                raise SafeError("cache_schema", "Unsupported or uninitialized cache schema.")
            if self.write and version == 0:
                if self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                    raise SafeError("cache_schema", "Unknown existing database; refusing to overwrite it.")
                self.db.executescript("""
                    PRAGMA journal_mode=DELETE;
                    PRAGMA synchronous=FULL;
                    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY, start_time TEXT NOT NULL, updated TEXT NOT NULL,
                        summary_json TEXT NOT NULL, detail_json TEXT,
                        fetched_at TEXT NOT NULL, detail_fetched_at TEXT
                    );
                    CREATE INDEX sessions_start ON sessions(start_time);
                    CREATE TABLE coverage (
                        id INTEGER PRIMARY KEY, start_after TEXT, start_before TEXT,
                        fetched_at TEXT NOT NULL, session_count INTEGER NOT NULL
                    );
                    PRAGMA user_version=1;
                """)
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def __exit__(self, *_):
        self.close()

    def require(self):
        if self.db is None:
            raise SafeError("cache_missing", "No local cache; observations and coverage are unknown. Run sync first.")

    def meta(self, key):
        if self.db is None:
            return None
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _meta(self, key, value):
        self.db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, encode(value)))

    def check_account(self, account):
        existing = self.meta("account_id")
        if existing is not None and existing != account:
            raise SafeError("account_mismatch", "Token account differs from this cache; use a separate data directory.")

    def unresolved_failures(self):
        failures = self.meta("unresolved_failures")
        if failures is not None:
            return failures
        # Preserve older caches' one known failure without inventing its scope.
        previous = self.meta("last_failure")
        return [previous] if previous else []

    def _store_failures(self, failures):
        self._meta("unresolved_failures", failures)
        self._meta("last_failure", failures[-1] if failures else None)

    @staticmethod
    def _failure_scope(record):
        return (record["operation"], record.get("requested_range"), record.get("session_id"))

    def _resolve_failures(self, operation, when, *, window=None, session_id=None):
        def repaired(failure):
            if failure["operation"] != operation or parse_time(failure["at"]) > when:
                return False
            if operation == "detail":
                return session_id is not None and failure.get("session_id") == session_id
            bounds = failure.get("requested_range")
            if window is None or bounds is None:
                return False
            after = parse_time(bounds["start_after"]) if bounds["start_after"] else None
            before = parse_time(bounds["start_before"]) if bounds["start_before"] else None
            left = window.after is None or (after is not None and window.after <= after)
            right = window.before is None or (before is not None and window.before >= before)
            return left and right
        self._store_failures([f for f in self.unresolved_failures() if not repaired(f)])

    def attempt(self, state, operation, when, *, window=None, code=None, session_id=None):
        self.require()
        record = {"state": state, "operation": operation, "at": stamp(when),
                  "requested_range": window.as_dict() if window else None}
        if code:
            record["code"] = code
        if session_id is not None:
            record["session_id"] = session_id
        with self.db:
            self._meta("last_attempt", record)
            if state == "failed":
                failures = [f for f in self.unresolved_failures()
                            if self._failure_scope(f) != self._failure_scope(record)]
                self._store_failures([*failures, record])
        return record

    def _upsert(self, summary, fetched_at, detail=None):
        updated = stamp(parse_time(summary["updated"]))
        current = self.db.execute("SELECT * FROM sessions WHERE id=?", (summary["id"],)).fetchone()
        serialized = encode(summary)
        preserved = current is not None and current["updated"] == updated and current["summary_json"] == serialized
        detail_json = encode(detail) if detail is not None else current["detail_json"] if preserved else None
        detail_fetched = fetched_at if detail is not None else current["detail_fetched_at"] if preserved else None
        self.db.execute("""INSERT INTO sessions VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            start_time=excluded.start_time,updated=excluded.updated,summary_json=excluded.summary_json,
            detail_json=excluded.detail_json,fetched_at=excluded.fetched_at,detail_fetched_at=excluded.detail_fetched_at""",
                        (summary["id"], stamp(parse_time(summary["startTime"])), updated, serialized,
                         detail_json, fetched_at, detail_fetched))

    def replace_window(self, account, rows, window, when):
        self.require()
        self.check_account(account)
        fetched = stamp(when)
        if window.before is None or window.before > when:
            raise SafeError("future_range", "Coverage cannot extend beyond acquisition time.")
        wanted = {row["id"] for row in rows}
        deleted = 0
        with self.db:
            # Validate before mutating; a moved existing ID must not affect an unselected row.
            for row in rows:
                existing = self.db.execute("SELECT start_time FROM sessions WHERE id=?", (row["id"],)).fetchone()
                if existing and not window.contains(parse_time(existing[0])):
                    raise SafeError("out_of_window_change", "An existing session moved across the requested boundary; use a wider sync window.")
            for existing in self.db.execute("SELECT id,start_time FROM sessions").fetchall():
                if existing["id"] not in wanted and window.contains(parse_time(existing["start_time"])):
                    self.db.execute("DELETE FROM sessions WHERE id=?", (existing["id"],))
                    deleted += 1
            for row in rows:
                self._upsert(row, fetched)
            self._meta("account_id", account)
            bounds = window.as_dict()
            self.db.execute("INSERT INTO coverage(start_after,start_before,fetched_at,session_count) VALUES (?,?,?,?)",
                            (bounds["start_after"], bounds["start_before"], fetched, len(rows)))
            self._meta("last_success", {"at": fetched, "requested_range": bounds, "session_count": len(rows)})
            self._meta("last_attempt", {"state": "success", "operation": "sync", "at": fetched, "requested_range": bounds})
            self._resolve_failures("sync", when, window=window)
        return {"synced": len(rows), "deleted": deleted, "fetched_at": fetched, "requested_range": bounds,
                "detail_policy": "summary-only; unchanged cached details preserved, changed summaries invalidate details"}

    def save_detail(self, account, summary, detail, when):
        self.require()
        self.check_account(account)
        with self.db:
            self._upsert(summary, stamp(when), detail)
            self._meta("account_id", account)
            self._meta("last_detail_success", {"at": stamp(when), "session_id": summary["id"]})
            self._meta("last_attempt", {"state": "success", "operation": "detail", "at": stamp(when), "requested_range": None})
            # A detail only repairs failures for this same session, never a sync.
            self._resolve_failures("detail", when, session_id=summary["id"])

    @staticmethod
    def _row(row):
        return {"summary": json.loads(row["summary_json"]), "detail": json.loads(row["detail_json"]) if row["detail_json"] else None,
                "fetched_at": row["fetched_at"], "detail_fetched_at": row["detail_fetched_at"], "provider_updated": row["updated"]}

    def rows(self, start=None, end=None):
        self.require()
        clauses, args = [], []
        if start is not None:
            clauses.append("start_time >= ?")
            args.append(stamp(start))
        if end is not None:
            clauses.append("start_time < ?")
            args.append(stamp(end))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return [self._row(row) for row in self.db.execute("SELECT * FROM sessions" + where + " ORDER BY start_time DESC,id", args)]

    def session(self, session_id):
        self.require()
        row = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise SafeError("session_missing", "Session is not cached; use session ID --refresh for a live read.")
        return self._row(row)

    def status(self):
        return {"cache_exists": self.db is not None, "account_id": self.meta("account_id"),
                "session_count": self.db.execute("SELECT count(*) FROM sessions").fetchone()[0] if self.db else None,
                "last_success": self.meta("last_success"), "last_detail_success": self.meta("last_detail_success"),
                "last_attempt": self.meta("last_attempt"), "last_failure": self.meta("last_failure"),
                "unresolved_failures": self.unresolved_failures(),
                "coverage_status": "available_per_window" if self.meta("last_success") else "unknown"}

    def coverage(self, start, end, *, now=None):
        now = now or utc_now()
        self.require()
        rows = [dict(row) for row in self.db.execute("SELECT start_after,start_before,fetched_at,session_count FROM coverage ORDER BY id")]
        minimum, maximum = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)
        intervals = [(parse_time(r["start_after"]) if r["start_after"] else minimum,
                      min(parse_time(r["start_before"]) if r["start_before"] else maximum,
                          parse_time(r["fetched_at"])), parse_time(r["fetched_at"])) for r in rows]

        def covers(candidates):
            reach = None
            for a, b, _ in sorted(candidates):
                if reach is None:
                    if a < start < b:
                        reach = b
                elif a < reach:
                    reach = max(reach, b)
                if reach is not None and reach >= end:
                    return True
            return False

        relevant = [r for r, (a, b, _) in zip(rows, intervals) if a < end and b > start]
        complete = covers(intervals)
        fresh = covers([i for i in intervals if i[2] >= now - timedelta(hours=24)])

        def relevant_failure(failure):
            bounds = failure.get("requested_range")
            if failure["operation"] == "sync" and bounds:
                a = parse_time(bounds["start_after"]) if bounds["start_after"] else minimum
                b = parse_time(bounds["start_before"]) if bounds["start_before"] else maximum
                return a < end and b > start
            session_id = failure.get("session_id")
            if failure["operation"] == "detail" and session_id:
                row = self.db.execute("SELECT start_time FROM sessions WHERE id=?", (session_id,)).fetchone()
                if row is not None:
                    return start <= parse_time(row[0]) < end
            # Unknown scope stays visible rather than being assumed unrelated.
            return True
        failures = [f for f in self.unresolved_failures() if relevant_failure(f)]
        return {"requested_range": {"start_inclusive": stamp(start), "end_exclusive": stamp(end)},
                "complete": complete, "partial": bool(relevant) and not complete,
                "status": "complete" if complete else "partial" if relevant else "unknown",
                "stale": not fresh, "stale_after_hours": 24,
                "successful_fetches": relevant, "last_attempt": self.meta("last_attempt"),
                "last_failure": failures[-1] if failures else None, "unresolved_failures": failures,
                "meaning": "Coverage concerns recorded API sessions only, not unrecorded visits or health status."}
