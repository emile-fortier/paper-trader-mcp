"""AlpacaHTTP.get error handling: retries, limits, and how failures are reported."""

import io
import json
import unittest
from email.message import Message
from unittest import mock
from urllib.error import HTTPError, URLError

from paper_trader.http import AlpacaError, AlpacaHTTP

HOST, PATH = "paper-api.alpaca.markets", "/v2/calendar"
URL = f"https://{HOST}{PATH}?start=a&end=b"


class Response:
    def __init__(self, body: bytes, status=200, url=URL):
        self.body, self.status, self.url = body, status, url
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def read(self, n=-1): return self.body if n < 0 else self.body[:n]
    def geturl(self): return self.url


def http_error(code, body=b"{}", retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError(URL, code, "error", headers, io.BytesIO(body))


class Opener:
    """Returns or raises the queued outcomes in order, one per open()."""
    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), 0
    def open(self, req, timeout):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def client(*outcomes, max_bytes=8_000_000):
    c = AlpacaHTTP("key", "secret", max_bytes=max_bytes)
    c.opener = Opener(*outcomes)
    return c


def get(c):
    return c.get(HOST, PATH, {"start": "a", "end": "b"})


@mock.patch("paper_trader.http.time.sleep")
class GetTests(unittest.TestCase):
    def test_parses_json_with_decimal_floats(self, sleep):
        from decimal import Decimal
        self.assertEqual(get(client(Response(b'[{"p": 1.10}]'))), [{"p": Decimal("1.10")}])
        sleep.assert_not_called()

    def test_retries_rate_limit_and_honours_retry_after(self, sleep):
        c = client(http_error(429, retry_after="2"), Response(b"[]"))
        self.assertEqual(get(c), [])
        self.assertEqual(c.opener.calls, 2)
        sleep.assert_called_once_with(2.0)

    def test_caps_retry_after_at_five_seconds(self, sleep):
        get(client(http_error(503, retry_after="120"), Response(b"[]")))
        sleep.assert_called_once_with(5.0)

    def test_backs_off_exponentially_without_retry_after(self, sleep):
        get(client(http_error(502), http_error(504), Response(b"[]")))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.25, 0.5])

    def test_gives_up_after_three_attempts(self, sleep):
        c = client(http_error(503), http_error(503), http_error(503, b'{"message": "down"}'))
        with self.assertRaisesRegex(AlpacaError, "Alpaca HTTP 503: down") as ctx:
            get(c)
        self.assertEqual((c.opener.calls, ctx.exception.status), (3, 503))

    def test_does_not_retry_client_errors(self, sleep):
        c = client(http_error(403, b'{"message": "forbidden"}'))
        with self.assertRaisesRegex(AlpacaError, "Alpaca HTTP 403: forbidden"):
            get(c)
        self.assertEqual(c.opener.calls, 1)
        sleep.assert_not_called()

    def test_reports_non_json_error_body_as_text(self, sleep):
        with self.assertRaisesRegex(AlpacaError, "Alpaca HTTP 400: <html>bad</html>"):
            get(client(http_error(400, b"<html>bad</html>")))

    def test_reports_non_string_error_message_as_alpaca_error(self, sleep):
        # server.py only turns RuntimeError (AlpacaError) into a tool error, so a
        # TypeError here would surface as an unhandled crash.
        for body in (b'{"message": 42}', b'{"message": {"code": 1}}', b"[1, 2]", b"null"):
            with self.subTest(body=body), self.assertRaises(AlpacaError):
                get(client(http_error(422, body)))

    def test_retries_network_errors_then_reports_them(self, sleep):
        c = client(URLError("reset"), TimeoutError(), URLError("reset"))
        with self.assertRaisesRegex(AlpacaError, "failed after retries"):
            get(c)
        self.assertEqual(c.opener.calls, 3)

    def test_recovers_from_a_transient_network_error(self, sleep):
        self.assertEqual(get(client(TimeoutError(), Response(b"[]"))), [])

    def test_rejects_a_response_from_another_url(self, sleep):
        with self.assertRaisesRegex(AlpacaError, "redirect"):
            get(client(Response(b"[]", url="https://evil.example/")))

    def test_rejects_an_oversized_response(self, sleep):
        with self.assertRaisesRegex(AlpacaError, "too large"):
            get(client(Response(b"[" + b"1," * 50 + b"1]"), max_bytes=10))

    def test_rejects_invalid_json(self, sleep):
        for body in (b"not json", b"\xff\xfe"):
            with self.subTest(body=body), self.assertRaisesRegex(AlpacaError, "invalid JSON"):
                get(client(Response(body)))


class PaginationTests(unittest.TestCase):
    def pages(self, *bodies):
        c = AlpacaHTTP("key", "secret")
        queue = list(bodies)
        c.get = lambda host, path, params: queue.pop(0)
        return c

    def test_follows_page_tokens_until_the_last_page(self):
        c = self.pages(
            {"quotes": {"AAPL": [{"n": 1}]}, "next_page_token": "p2"},
            {"quotes": {"AAPL": [{"n": 2}]}, "next_page_token": None},
        )
        self.assertEqual(c.quotes("AAPL", "s", "e"), [{"n": 1}, {"n": 2}])

    def test_rejects_malformed_pages(self):
        for body, message in (
            ([], "invalid quotes response"),
            ({"quotes": []}, "invalid quotes response"),
            ({"quotes": {"AAPL": {}}}, "invalid quotes page"),
            ({"quotes": {"AAPL": []}, "next_page_token": ""}, "invalid page token"),
            ({"quotes": {"AAPL": []}, "next_page_token": 7}, "invalid page token"),
        ):
            with self.subTest(body=body), self.assertRaisesRegex(RuntimeError, message):
                self.pages(body).quotes("AAPL", "s", "e")

    def test_stops_after_one_hundred_pages(self):
        c = AlpacaHTTP("key", "secret")
        counter = iter(range(1000))
        c.get = lambda host, path, params: {"quotes": {"AAPL": []}, "next_page_token": f"p{next(counter)}"}
        with self.assertRaisesRegex(RuntimeError, "pagination bound exceeded"):
            c.quotes("AAPL", "s", "e")

    def test_rejects_an_oversized_calendar(self):
        c = AlpacaHTTP("key", "secret")
        c.get = lambda host, path, params: [{}] * 401
        with self.assertRaisesRegex(RuntimeError, "invalid calendar response"):
            c.calendar("s", "e")


if __name__ == "__main__":
    unittest.main()
