import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from helpers import ME, TOKEN, Clock, Transport, page, session

from throne_health_sync.client import Client, Response, https_transport
from throne_health_sync.errors import SafeError
from throne_health_sync.validation import Window, parse_time


class ClientTests(unittest.TestCase):
    def make(self, *responses, **kwargs):
        clock, transport = Clock(), Transport(*responses)
        client = Client(TOKEN, transport=transport, sleep=clock.sleep, monotonic=clock.monotonic, **kwargs)
        return client, transport, clock

    def test_fixed_host_get_auth_pacing(self):
        client, transport, clock = self.make(ME, page([session()]))
        self.assertEqual(client.me()["id"], ME["id"])
        rows = client.sessions(Window(parse_time("2026-11-01T00:00:00Z"), parse_time("2026-12-01T00:00:00Z")), ME["id"])
        self.assertEqual(len(rows), 1)
        for request in transport.calls:
            self.assertEqual(request.method, "GET")
            self.assertTrue(request.url.startswith("https://api.thronescience.com/personal/v1/me"))
            self.assertNotIn(TOKEN, request.url)
            self.assertNotIn(TOKEN, repr(request))
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(clock.sleeps, [6.1])
        query = parse_qs(urlsplit(transport.calls[-1].url).query)
        self.assertEqual(query["pageSize"], ["200"])
        self.assertEqual(query["startAfter"], ["2026-11-01T00:00:00.000000Z"])

    def test_retry_after_and_permanent_401_redaction(self):
        client, transport, clock = self.make(Response(429, {"Retry-After": "12"}, b"SECRET"), ME)
        self.assertEqual(client.me()["id"], ME["id"])
        self.assertGreaterEqual(sum(clock.sleeps), 12)
        client, transport, clock = self.make(Response(401, {}, b"UNTRUSTED " + TOKEN.encode()))
        with self.assertRaises(SafeError) as ctx:
            client.me()
        self.assertEqual(ctx.exception.code, "http_401")
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertNotIn("UNTRUSTED", str(ctx.exception))
        self.assertEqual(len(transport.calls), 1)

    def test_retry_bounded_and_redirect_never_followed(self):
        for status in (301, 302, 307, 308):
            client, transport, _ = self.make(Response(status, {"Location": "https://evil.invalid/"}, b""))
            with self.assertRaises(SafeError):
                client.me()
            self.assertEqual(len(transport.calls), 1)
        client, transport, _ = self.make(*[Response(429, {}, b"")] * 4)
        with self.assertRaises(SafeError):
            client.me()
        self.assertEqual(len(transport.calls), 4)
        client, transport, _ = self.make(Response(429, {"Retry-After": "9999"}, b""))
        with self.assertRaises(SafeError):
            client.me()
        self.assertEqual(len(transport.calls), 1)

    def test_pagination_duplicates_cursor_and_schema(self):
        one, two = session(), session("SE-two")
        client, _, _ = self.make(page([one], "opaque+/="), page([one, two]))
        self.assertEqual(len(client.sessions(Window(None, None), ME["id"])), 2)
        bad_sequences = [
            [page([one], "repeat"), page([two], "repeat")],
            [page([one], "next"), page([session(scores={})])],
            [{"nextPageToken": ""}], [page([], "next")],
            [page([one], count=2)], [page([one], total=2)],
            [page([session(start="invalid")])], [page([session(userId="other")])],
        ]
        for responses in bad_sequences:
            with self.subTest(responses=responses):
                client, _, _ = self.make(*responses)
                with self.assertRaises(SafeError):
                    client.sessions(Window(None, None), ME["id"])

    def test_window_boundary_and_bad_ranges(self):
        for value in ("2026-01-01", "2026-02-30T00:00:00Z", "2026-01-01T00:00:00", "2026-01-01T24:00:00Z", "2026-01-01T00:00:00-00:00"):
            with self.assertRaises(SafeError):
                parse_time(value)
        start = parse_time("2026-11-20T12:00:00Z")
        with self.assertRaises(SafeError):
            Window(start, start)
        client, _, _ = self.make(page([session()]))
        with self.assertRaises(SafeError):
            client.sessions(Window(start, None), ME["id"])

    def test_json_oversize_nan_duplicate_keys(self):
        for body in (b'{"id":"a", "id":"b"}', b'{"id":NaN}', b'[]', b'x' * (2 * 1024 * 1024 + 1)):
            client, _, _ = self.make(Response(200, {}, body))
            with self.assertRaises(SafeError):
                client.me()

    def test_transport_ignores_proxy_environment(self):
        # Exercise production routing without opening a socket.
        client, transport, _ = self.make(ME)
        client.me()
        request = transport.calls[0]
        with patch("throne_health_sync.client.http.client.HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            response.getheaders.return_value = [("Location", "https://evil.invalid")]
            with patch.dict("os.environ", {"HTTPS_PROXY": "https://evil.invalid"}):
                actual = https_transport(request)
            self.assertEqual(actual.status, 302)
            self.assertEqual(connection.call_args.args[0], "api.thronescience.com")
            self.assertEqual(connection.return_value.request.call_args.args[:2], ("GET", "/personal/v1/me"))
            connection.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
