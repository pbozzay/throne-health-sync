"""Fixed-host HTTPS GET client. No proxy support, redirects, writes or raw errors."""
import http.client
import json
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit

from .errors import SafeError, invalid
from .security import validate_token
from .validation import identifier, parse_time, profile, session_detail, session_summary

HOST = "api.thronescience.com"
BASE_URL = "https://api.thronescience.com/personal/v1"
MAX_BODY = 2 * 1024 * 1024
TIMEOUT = 30


@dataclass(frozen=True)
class Request:
    url: str
    headers: dict = field(repr=False)
    method: str = "GET"


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict
    body: bytes = field(repr=False)


def https_transport(request):
    target = urlsplit(request.url)
    if (target.scheme != "https" or target.netloc != HOST or target.fragment or request.method != "GET"
            or not (target.path == "/personal/v1/me" or target.path == "/personal/v1/me/sessions"
                    or target.path.startswith("/personal/v1/me/sessions/") and
                    identifier(target.path.removeprefix("/personal/v1/me/sessions/")))):
        raise SafeError("unsafe_request", "Only the documented fixed-host GET endpoints are permitted.")
    connection = http.client.HTTPSConnection(HOST, timeout=TIMEOUT, context=ssl.create_default_context())
    try:
        connection.request("GET", target.path + ("?" + target.query if target.query else ""), headers=request.headers)
        response = connection.getresponse()
        headers = dict(response.getheaders())
        if response.status != 200:
            # Never read, parse, log or expose provider error content.
            return Response(response.status, headers, b"")
        length = response.getheader("Content-Length")
        if length is not None:
            try:
                if int(length) < 0 or int(length) > MAX_BODY:
                    raise ValueError
            except ValueError:
                raise SafeError("response_size", "Provider response exceeds the supported size or has invalid length.") from None
        deadline = time.monotonic() + TIMEOUT
        chunks, size = [], 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SafeError("network_timeout", "Provider response exceeded the read deadline.")
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(65536, MAX_BODY + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BODY:
                raise SafeError("response_size", "Provider response exceeds the supported size.")
        if length is not None and size != int(length):
            raise SafeError("response_length", "Provider response length does not match Content-Length.")
        return Response(response.status, headers, b"".join(chunks))
    finally:
        connection.close()


def _json(body):
    if len(body) > MAX_BODY:
        raise SafeError("response_size", "Provider response exceeds the supported size.")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError

    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise invalid() from None
    if not isinstance(value, dict):
        raise invalid()
    return value


class Client:
    def __init__(self, token, *, transport=https_transport, sleep=time.sleep, monotonic=time.monotonic,
                 retries=3, max_pages=1000, interval=6.1):
        self._token = validate_token(token)
        if not 0 <= retries <= 5 or not 1 <= max_pages <= 1000 or interval < 6.1:
            raise SafeError("invalid_argument", "Unsafe client resource limits.")
        self.transport, self.sleep, self.monotonic = transport, sleep, monotonic
        self.retries, self.max_pages, self.interval = retries, max_pages, interval
        self._last_request = None

    def _get(self, path, parameters=None):
        if path not in ("/me", "/me/sessions"):
            if not path.startswith("/me/sessions/"):
                raise SafeError("unsafe_request", "Unsupported endpoint.")
            identifier(path.removeprefix("/me/sessions/"))
        url = BASE_URL + path + ("?" + urlencode(parameters) if parameters else "")
        request = Request(url, {"Authorization": "Bearer " + self._token, "Accept": "application/json",
                                "Accept-Encoding": "identity", "User-Agent": "throne-health-sync/0.1.0"})
        delay = 0.0
        for attempt in range(self.retries + 1):
            if self._last_request is not None:
                delay = max(delay, self.interval - (self.monotonic() - self._last_request))
            if delay > 0:
                self.sleep(delay)
            self._last_request = self.monotonic()
            try:
                response = self.transport(request)
            except SafeError:
                raise
            except (TimeoutError, OSError, http.client.HTTPException):
                if attempt == self.retries:
                    raise SafeError("network_error", "HTTPS request failed; no provider error content is displayed.") from None
                delay = 2 ** attempt
                continue
            if response.status == 200:
                return _json(response.body)
            if response.status not in (429, 500, 502, 503, 504) or attempt == self.retries:
                raise SafeError("http_" + str(response.status), "Provider request failed (HTTP " + str(response.status) + "); response body withheld.")
            delay = float(2 ** attempt)
            retry = next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None)
            if retry is not None:
                try:
                    if str(retry).isascii() and str(retry).isdigit():
                        delay = max(delay, int(retry))
                    else:
                        when = parsedate_to_datetime(retry)
                        if when.tzinfo is None:
                            raise ValueError
                        delay = max(delay, (when - datetime.now(UTC)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    raise SafeError("retry_after_invalid", "Invalid Retry-After; retry later manually.") from None
                if delay > 120:
                    raise SafeError("retry_after_limit", "Retry-After exceeds the bounded wait; retry later manually.")
        raise SafeError("retry_limit", "Retry limit reached.")

    def me(self):
        return profile(self._get("/me"))

    def detail(self, session_id, account):
        session_id = identifier(session_id)
        result = session_detail(self._get("/me/sessions/" + session_id), account)
        if result["id"] != session_id:
            raise invalid()
        return result

    def sessions(self, window, account):
        params = {"pageSize": 200}
        bounds = window.as_dict()
        if bounds["start_after"]:
            params["startAfter"] = bounds["start_after"]
        if bounds["start_before"]:
            params["startBefore"] = bounds["start_before"]
        seen_cursors, collected = set(), {}
        total, body_size = None, 0
        for _ in range(self.max_pages):
            data = self._get("/me/sessions", params)
            body_size += len(json.dumps(data))
            if body_size > 32 * 1024 * 1024:
                raise SafeError("collection_size", "Pagination exceeds the 32 MiB collection limit; use a smaller window.")
            if (not isinstance(data.get("sessions"), list) or not isinstance(data.get("nextPageToken"), str)
                    or len(data["sessions"]) > params["pageSize"]):
                raise invalid()
            if "count" in data and (type(data["count"]) is not int or data["count"] != len(data["sessions"])):
                raise invalid()
            if "total" in data:
                if type(data["total"]) is not int or data["total"] < 0 or (total is not None and total != data["total"]):
                    raise invalid()
                total = data["total"]
            for raw in data["sessions"]:
                row = session_summary(raw, account)
                if not window.contains(parse_time(row["startTime"])):
                    raise SafeError("out_of_window", "Provider returned a session outside the strictly exclusive requested window.")
                key = row["id"]
                if key in collected and collected[key] != row:
                    raise SafeError("conflicting_duplicate", "Pagination returned conflicting versions of a session.")
                collected[key] = row
            cursor = data["nextPageToken"]
            if not cursor:
                if total is not None and total != len(collected):
                    raise invalid()
                return list(collected.values())
            if not data["sessions"] or cursor in seen_cursors or len(cursor) > 8192:
                raise SafeError("pagination_invalid", "Pagination cursor repeated, oversized, or paired with an empty page.")
            seen_cursors.add(cursor)
            params["pageToken"] = cursor
        raise SafeError("page_limit", "Pagination did not complete within the page limit; cache unchanged.")
