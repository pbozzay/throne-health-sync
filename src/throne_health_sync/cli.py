"""JSON CLI. Live reads are explicit; sessions and summary never load a token."""
import argparse
import getpass
import json
import re
import sqlite3
import sys
import warnings
from datetime import timedelta

from . import __version__
from .cache import Cache
from .client import Client
from .errors import SafeError
from .report import detail_report, list_sessions, summarize
from .security import load_token, store_token, token_status
from .service import refresh_detail, sync
from .validation import Window, bounded_int, identifier, parse_time, utc_now


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's raw text can echo an accidentally pasted secret argument.
        raise SafeError("usage", "Invalid command arguments. Use --help; do not pass tokens on the command line.")


def days_value(value):
    if not re.fullmatch(r"[1-9][0-9]{0,3}d", value, flags=re.ASCII):
        raise SafeError("invalid_argument", "--since must be a positive day duration such as 30d (maximum 3660d).")
    return bounded_int(int(value[:-1]))


def _common(parser):
    parser.add_argument("--data-dir", default=argparse.SUPPRESS, help="Private cache directory; defaults to THRONE_DATA_DIR or ~/.local/share/throne-health-sync")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output (already the default)")


def parser():
    root = Parser(prog="throne-sync", description="Read-only Throne Personal API CLI. All output is JSON; cached reports are offline.")
    root.add_argument("--version", action="version", version=__version__)
    _common(root)
    sub = root.add_subparsers(dest="command", required=True)
    auth = sub.add_parser("auth", help="Local credential management only")
    _common(auth)
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_set = auth_commands.add_parser("set", help="Save a token via hidden interactive input")
    auth_set.add_argument("--replace", action="store_true", help="Explicitly permit replacing the configured token file")
    _common(auth_set)
    _common(auth_commands.add_parser("status", help="Safe local credential metadata, not token validation"))
    _common(sub.add_parser("status", help="Local cache and credential status; no network"))
    _common(sub.add_parser("me", help="Read your profile live; do not persist names"))
    command = sub.add_parser("sync", help="Atomically refresh a complete summary window (default: 30d)")
    _common(command)
    scope = command.add_mutually_exclusive_group()
    scope.add_argument("--since", type=days_value, help="Rolling duration, e.g. 30d")
    scope.add_argument("--all", action="store_true", help="All history before the command start time")
    command.add_argument("--start-after", type=parse_time, help="Strictly exclusive RFC3339 lower bound")
    command.add_argument("--start-before", type=parse_time, help="Strictly exclusive RFC3339 upper bound (default: now)")
    command = sub.add_parser("sessions", help="Query cached summaries, including pagination/coverage metadata")
    _common(command)
    command.add_argument("--since", type=days_value, default=30)
    command.add_argument("--kind", choices=("all", "stool", "urine"), default="all")
    command.add_argument("--limit", type=int, default=100)
    command = sub.add_parser("session", help="Read cached detail, or refresh one detail explicitly")
    _common(command)
    command.add_argument("id", type=identifier)
    command.add_argument("--refresh", action="store_true")
    command = sub.add_parser("summary", help="Offline calendar-day comparisons; today is excluded")
    _common(command)
    command.add_argument("--days", type=int, default=7, help="Positive calendar-day count, maximum 3660")
    command.add_argument("--timezone", default="UTC", help="IANA timezone; default UTC")
    return root


def _default_client():
    return Client(load_token())


def _client_for_attempt(cache, client_factory, operation, now, window=None, session_id=None):
    try:
        return client_factory()
    except (SafeError, OSError) as error:
        cache.attempt("failed", operation, now(), window=window,
                      code=error.code if isinstance(error, SafeError) else "local_failure", session_id=session_id)
        raise


def _run(args, client_factory, now):
    directory = getattr(args, "data_dir", None)
    if args.command == "auth":
        if args.auth_command == "status":
            return token_status()
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise SafeError("interactive_required", "auth set requires an interactive terminal; piping a token is not supported.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("Throne personal token (hidden): ")
        except (getpass.GetPassWarning, EOFError):
            raise SafeError("interactive_required", "A terminal with working hidden input is required.") from None
        store_token(token, replace=args.replace)
        return {"saved": True, "source": "file", "mode": "0o600", "environment_override_present": token_status()["source"] == "environment"}
    if args.command == "status":
        with Cache(directory) as cache:
            return {"auth": token_status(), "cache": cache.status(), "network_used": False}
    if args.command == "me":
        return client_factory().me()
    if args.command == "sync":
        if (args.start_after is not None or args.start_before is not None) and (args.since is not None or args.all):
            raise SafeError("invalid_range", "Explicit time bounds cannot be combined with --since or --all.")
        acquisition_start = now()
        end = args.start_before or acquisition_start
        if end > acquisition_start:
            raise SafeError("future_range", "start-before cannot be later than the acquisition start time.")
        if args.start_after is not None or args.start_before is not None:
            start = args.start_after
        else:
            start = None if args.all else end - timedelta(days=args.since or 30)
        window = Window(start, end)
        with Cache(directory, write=True) as cache:
            client = _client_for_attempt(cache, client_factory, "sync", now, window)
            return sync(cache, client, window, now=now)
    if args.command == "session":
        with Cache(directory, write=args.refresh) as cache:
            client = _client_for_attempt(cache, client_factory, "detail", now, session_id=args.id) if args.refresh else None
            row = refresh_detail(cache, client, args.id, now=now) if args.refresh else cache.session(args.id)
            result = detail_report(row, now=now())
            result["last_attempt"] = cache.meta("last_attempt")
            result["last_failure"] = cache.meta("last_failure")
            return result
    with Cache(directory) as cache:
        if args.command == "sessions":
            return list_sessions(cache, days=args.since, kind=args.kind, limit=args.limit, now=now())
        return summarize(cache, days=args.days, timezone=args.timezone, now=now())


def main(argv=None, *, client_factory=_default_client, now=utc_now):
    try:
        args = parser().parse_args(argv)
        result = _run(args, client_factory, now)
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except SafeError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}), file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, UnicodeError):
        print(json.dumps({"error": {"code": "local_io", "message": "Local storage or output failed; no private paths or contents are displayed."}}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"error": {"code": "interrupted", "message": "Operation interrupted; incomplete sync data was not committed."}}), file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
