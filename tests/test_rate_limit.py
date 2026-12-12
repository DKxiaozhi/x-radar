import httpx
import pytest

from x_radar import fetcher


def response(status=200, *, cursor=None, headers=None):
    return httpx.Response(status, headers=headers, json={
        "status": "success",
        "tweets": [{"id": "1"}] if status == 200 else [],
        "has_next_page": cursor is not None,
        "next_cursor": cursor,
    })


def fake_clock(monkeypatch):
    now = [100.0]
    sleeps = []

    def monotonic():
        return now[0]

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(fetcher.time, "monotonic", monotonic)
    monkeypatch.setattr(fetcher.time, "sleep", sleep)
    return now, sleeps


def test_requests_are_spaced(monkeypatch):
    monkeypatch.delenv("TWITTERAPI_MIN_INTERVAL_SECONDS", raising=False)
    assert fetcher.min_interval_seconds() == 5.0
    now, sleeps = fake_clock(monkeypatch)
    request_times = []

    def handle(request):
        request_times.append(now[0])
        return response()

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        fetcher.fetch_search(client, "key", ["alice"], pages=1)
        fetcher.fetch_search(client, "key", ["bob"], pages=1)

    assert request_times == [100.0, 105.0]
    assert sleeps == [5.0]


def test_429_retry_after_is_used(monkeypatch, capsys):
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
    now, sleeps = fake_clock(monkeypatch)
    responses = iter([
        response(429, headers={"Retry-After": "7"}),
        response(),
    ])

    with httpx.Client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
        fetcher.fetch_search(client, "key", ["alice"])

    assert sleeps == [7.0]
    assert now[0] == 107.0
    assert "HTTP 429" in capsys.readouterr().out


def test_429_without_retry_after_uses_exponential_backoff(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
    _, sleeps = fake_clock(monkeypatch)
    responses = iter([response(429), response(429), response()])

    with httpx.Client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
        fetcher.fetch_search(client, "key", ["alice"])

    assert sleeps == [5.0, 10.0]


def test_429_retries_are_exhausted(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
    _, sleeps = fake_clock(monkeypatch)
    responses = iter([response(429) for _ in range(4)])

    with httpx.Client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
        with pytest.raises(httpx.HTTPStatusError):
            fetcher.fetch_search(client, "key", ["alice"])

    assert sleeps == [5.0, 10.0, 20.0]


def test_rate_limit_log_does_not_expose_query_or_url(monkeypatch, capsys):
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
    fake_clock(monkeypatch)
    responses = iter([response(429), response()])

    with httpx.Client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
        fetcher.fetch_search(client, "key", ["secret_user"])

    output = capsys.readouterr().out
    assert "secret_user" not in output
    assert fetcher.SEARCH_URL not in output
    assert "from:" not in output
    assert "HTTP 429" in output and "5 秒" in output
