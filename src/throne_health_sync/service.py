"""Acquisition orchestrators: no row writes until complete successful validation."""
import sqlite3

from .errors import SafeError
from .validation import Window, identifier, session_summary, utc_now


def _failed(cache, operation, when, window, error, session_id=None):
    code = error.code if isinstance(error, SafeError) else "local_failure"
    cache.attempt("failed", operation, when, window=window, code=code, session_id=session_id)


def sync(cache, client, window, *, now=utc_now):
    started = now()
    if window.before is not None and window.before > started:
        raise SafeError("future_range", "Requested coverage extends beyond acquisition start time.")
    window = Window(window.after, window.before or started)
    cache.attempt("in_progress", "sync", started, window=window)
    try:
        account = client.me()["id"]
        cache.check_account(account)
        rows = client.sessions(window, account)
        return cache.replace_window(account, rows, window, now())
    except (SafeError, OSError, sqlite3.Error, KeyboardInterrupt) as error:
        _failed(cache, "sync", now(), window, error)
        raise


def refresh_detail(cache, client, session_id, *, now=utc_now):
    session_id = identifier(session_id)
    cache.attempt("in_progress", "detail", now(), session_id=session_id)
    try:
        account = client.me()["id"]
        cache.check_account(account)
        detail = client.detail(session_id, account)
        cache.save_detail(account, session_summary(detail, account), detail, now())
        return cache.session(session_id)
    except (SafeError, OSError, sqlite3.Error, KeyboardInterrupt) as error:
        _failed(cache, "detail", now(), None, error, session_id=session_id)
        raise
