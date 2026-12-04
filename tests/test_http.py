"""Retry policy of the polite HTTP helper, with urlopen and sleep faked out."""

import io
import urllib.error

import pytest

from congress_trades import http


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def server(monkeypatch):
    """Queue of outcomes for successive urlopen calls: bytes to return, or an exception."""
    outcomes, sleeps = [], []

    def urlopen(req, timeout):
        assert "congress-trades" in req.get_header("User-agent")
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(outcome)

    monkeypatch.setattr(http.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(http.time, "sleep", sleeps.append)
    return outcomes


def http_error(code):
    return urllib.error.HTTPError("https://x.test/", code, "msg", {}, None)


def test_retries_server_errors_then_returns_body(server):
    server += [http_error(503), b"ok"]
    assert http.get("https://x.test/a") == b"ok"
    assert server == []


def test_client_errors_are_not_retried(server):
    server += [http_error(404), b"never reached"]
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://x.test/b")
    assert server == [b"never reached"]


def test_gives_up_after_retries(server):
    server += [urllib.error.URLError("down")] * 3
    with pytest.raises(urllib.error.URLError):
        http.get("https://x.test/c", retries=2)
    assert server == []
