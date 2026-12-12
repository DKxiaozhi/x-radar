import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml

from x_radar import cli, fetcher, notifier, state, translator


def tweet(i, **extra):
    return dict(id=str(i), text="Hello", author={"name": "<A&B>", "userName": "alice"},
                createdAt="Wed Oct 10 20:19:24 +0000 2018") | extra


def page(rows, cursor=None):
    return dict(status="success", tweets=rows, has_next_page=bool(cursor), next_cursor=cursor)


RESULT = dict(importance="medium", tag="观点", summary="摘要", translation="内容")


def test_fetch():
    requests = []

    def handle(req):
        requests.append(req)
        assert req.headers["X-API-Key"] == "key"
        assert str(req.url).split("?")[0] == fetcher.URL
        assert req.method == "GET"
        if len(requests) == 1:
            assert dict(req.url.params) == dict(listId="99", sinceTime="110", includeReplies="false")
            return httpx.Response(200, json=page([tweet(4), tweet(3)], "next"))
        assert req.url.params["cursor"] == "next"
        return httpx.Response(200, json=page([tweet(3), tweet(2)], "more"))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        rows, cursor = fetcher.fetch(client, "key", "99", 110, pages=2)
    assert [t["id"] for t in rows] == ["2", "3", "4"]
    assert cursor == "more"


@pytest.mark.parametrize("extra", [dict(text="RT @x: abc"), dict(retweeted_tweet={}), dict(isReply=True)])
def test_filters(extra):
    assert not fetcher.eligible(tweet(1, **extra), False, False)
    assert fetcher.eligible(tweet(1, **extra), True, True)
    assert fetcher.eligible(tweet(1, quoted_tweet=tweet(2)), False, False)


def test_state():
    record = state.baseline([tweet(9), tweet(10)], 1000)
    assert state.since(record) == 940
    assert not state.unseen(record, [tweet(9), tweet(10)])
    state.remember(record, "12")
    assert state.unseen(record, [tweet(11), tweet(12)]) == [tweet(11)]
    for i in range(13, 514):
        state.remember(record, str(i))
    assert len(record["sent_ids"]) == 500
    assert record["last_seen_id"] == "513"


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```"])
def test_translate(wrapper):
    client = Mock()
    create = client.interactions.create
    create.return_value.output_text = wrapper.format(json.dumps(RESULT))
    assert translator.translate(client, "hello") == RESULT | {"fallback": False}
    create.assert_called_once_with(model="gemini-3.5-flash-lite", input="hello",
                                   system_instruction=translator.SYSTEM_PROMPT, store=False)


@pytest.mark.parametrize("bad", ["{}", "oops", None, RuntimeError()])
def test_fallback(bad):
    client = Mock()
    if isinstance(bad, Exception):
        client.interactions.create.side_effect = bad
    else:
        client.interactions.create.return_value.output_text = bad
    result = translator.translate(client, "raw")
    assert result["fallback"] and result["translation"] == "raw"


def test_card():
    msg = notifier.card(tweet(123), RESULT | dict(translation="🟡<&>" * 5000))
    assert "💡 <b>摘要</b>" in msg
    assert notifier.size(msg) <= 4000
    assert "&lt;A&amp;B&gt;" in msg and "&lt;&amp;&gt;" in msg
    assert 'href="https://x.com/alice/status/123"' in msg
    assert "2018-10-11 04:19" in msg and "…\n\n" in msg
    assert msg.endswith("</a>")


@pytest.fixture
def system(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("TWITTERAPI_IO_KEY", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(name, "fake")
    monkeypatch.setenv("X_LIST_IDS", "10")
    monkeypatch.setenv("MIN_IMPORTANCE", "low")
    api = Mock()
    api.user_handler = None
    api.rows = [tweet(2), tweet(1)]
    api.fail = False
    api.sent = []
    api.client.interactions.create.return_value.output_text = json.dumps(RESULT)
    monkeypatch.setattr(translator, "make_client", lambda key: api.client)

    def handle(req):
        if req.method == "GET":
            if api.user_handler:
                return api.user_handler(req)
            api.params = req.url.params
            return httpx.Response(200, json=page(api.rows))
        assert str(req.url) == "https://api.telegram.org/botfake/sendMessage"
        data = json.loads(req.content)
        assert data["parse_mode"] == "HTML" and data["chat_id"] == "fake"
        if not api.fail:
            api.sent.append(data["text"])
        return httpx.Response(200, json={"ok": not api.fail})

    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handle)))
    return api


def test_run(system):
    assert cli.main(["run"]) == 0 and not system.sent
    before = state.PATH.read_bytes()
    assert cli.main(["run"]) == 0 and state.PATH.read_bytes() == before
    assert int(system.params["sinceTime"]) == state.load()["10"]["last_checked_ts"] - 60
    system.rows += [tweet(3), tweet(4)]
    assert cli.main(["run", "--dry-run"]) == 0 and not system.sent
    assert state.PATH.read_bytes() == before
    assert cli.main(["run", "--max-per-list", "1"]) == 0
    assert len(system.sent) == 1 and "/3" in system.sent[0]
    system.fail = True
    assert cli.main(["run"]) == 1 and state.load()["10"]["sent_ids"] == ["3"]
    system.fail = False
    assert cli.main(["run"]) == cli.main(["run"]) == 0
    assert len(system.sent) == 2 and "/4" in system.sent[1]


def test_latest(system, monkeypatch):
    monkeypatch.setenv("X_LIST_IDS", "10,11")
    assert cli.main(["run", "--send-latest"]) == 0
    assert len(system.sent) == 1 and "/2" in system.sent[0]
    assert state.load()["11"]["sent_ids"] == ["2"]
    monkeypatch.setenv("MIN_IMPORTANCE", "high")
    system.rows.append(tweet(3))
    assert cli.main(["run"]) == 0 and len(system.sent) == 1
    assert state.load()["10"]["sent_ids"] == ["2", "3"]
    system.client.interactions.create.side_effect = RuntimeError()
    system.rows.append(tweet(4))
    assert cli.main(["run"]) == 0 and "翻译暂不可用" in system.sent[-1]


def test_checks(system):
    for cmd in ("test-x", "test-gemini", "test-telegram"):
        assert cli.main([cmd]) == 0
    assert len(system.sent) == 1 and not state.PATH.exists()


def test_workflow():
    data = yaml.safe_load(Path(".github/workflows/monitor.yml").read_text(encoding="utf-8"))
    assert data["on"]["schedule"] == [{"cron": "*/5 * * * *"}]
    assert data["on"]["workflow_dispatch"]["inputs"]["send_latest"]["type"] == "boolean"


def test_resume_cursor(system, monkeypatch):
    assert cli.main(["run"]) == 0
    old = state.load()["10"]["last_checked_ts"]
    fetch = Mock(side_effect=[([tweet(5)], "next"), ([tweet(3), tweet(4)], None)])
    monkeypatch.setattr(fetcher, "fetch", fetch)
    assert cli.main(["run"]) == 0
    halfway = state.load()["10"]
    assert halfway["last_checked_ts"] == old and halfway["cursor"] == "next"
    assert cli.main(["run"]) == 0
    assert fetch.call_args.kwargs["cursor"] == "next"
    record = state.load()["10"]
    assert "cursor" not in record and record["last_seen_id"] == "5"
    assert record["sent_ids"] == ["5", "3", "4"]


def test_error_does_not_baseline(system, monkeypatch):
    monkeypatch.setattr(fetcher, "fetch", Mock(side_effect=ValueError("error")))
    assert cli.main(["run"]) == 1
    assert not state.PATH.exists()


def test_poll_interval(system, monkeypatch):
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "15")
    clock = Mock(return_value=10000)
    monkeypatch.setattr(cli.time, "time", clock)
    fetch = Mock(return_value=([], None))
    monkeypatch.setattr(fetcher, "fetch", fetch)
    assert cli.main(["run"]) == 0
    clock.return_value += 899
    monkeypatch.setenv("X_LIST_IDS", "10,11")
    assert cli.main(["run"]) == 0
    assert [call.args[2] for call in fetch.call_args_list] == ["10", "11"]
    clock.return_value += 1
    assert cli.main(["run"]) == 0
    assert fetch.call_count == 3 and fetch.call_args.args[2] == "10"
    assert cli.main(["run"]) == 0 and fetch.call_count == 3


@pytest.mark.parametrize("mode", ["--send-latest", "--dry-run"])
def test_time_bypass(system, monkeypatch, mode):
    monkeypatch.setattr(cli.time, "time", lambda: 86400)
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "60")
    assert cli.main(["run"]) == 0
    monkeypatch.setenv("QUIET_HOURS", "23:30-08:00")
    monkeypatch.setenv("DISPLAY_TIMEZONE", "UTC")
    fetch = Mock(return_value=([tweet(3)], None))
    monkeypatch.setattr(fetcher, "fetch", fetch)
    assert cli.main(["run", mode]) == 0
    fetch.assert_called_once()


@pytest.mark.parametrize("zone, expected", [
    ("America/New_York", "2018-10-10 16:19 EDT"),
    ("Invalid/Zone", "2018-10-11 04:19 UTC+8"),
])
def test_timezone(system, monkeypatch, caplog, zone, expected):
    monkeypatch.setenv("DISPLAY_TIMEZONE", zone)
    assert cli.main(["run", "--send-latest"]) == 0
    assert expected in system.sent[0]
    if zone == "Invalid/Zone":
        assert "DISPLAY_TIMEZONE" in caplog.text


@pytest.mark.parametrize("hours, clock, expected", [
    ("01:00-07:00", "00:59", False),
    ("01:00-07:00", "01:00", True),
    ("01:00-07:00", "06:59", True),
    ("01:00-07:00", "07:00", False),
    ("23:30-08:00", "23:29", False),
    ("23:30-08:00", "23:30", True),
    ("23:30-08:00", "00:00", True),
    ("23:30-08:00", "08:00", False),
])
def test_quiet_boundaries(hours, clock, expected):
    assert cli.quiet_now(hours, cli.datetime.strptime(clock, "%H:%M")) is expected


def test_quiet_resume(system, monkeypatch, capsys):
    clock = Mock(return_value=86400)
    monkeypatch.setattr(cli.time, "time", clock)
    monkeypatch.setenv("DISPLAY_TIMEZONE", "Asia/Shanghai")
    assert cli.main(["run"]) == 0
    capsys.readouterr()
    before = state.PATH.read_bytes()
    monkeypatch.setenv("QUIET_HOURS", "23:30-08:00")
    clock.return_value += 16 * 3600
    fetch = Mock(return_value=([tweet(3), tweet(4)], None))
    monkeypatch.setattr(fetcher, "fetch", fetch)
    save = Mock(wraps=state.save)
    monkeypatch.setattr(state, "save", save)
    assert cli.main(["run"]) == 0
    assert not capsys.readouterr().out
    fetch.assert_not_called()
    save.assert_not_called()
    assert state.PATH.read_bytes() == before
    clock.return_value += 8 * 3600
    assert cli.main(["run"]) == 0
    assert fetch.call_args.kwargs["since"] == 86400 - 60
    assert len(system.sent) == 2


def test_throttled_cursor_preserves_window(system, monkeypatch):
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "15")
    clock = Mock(return_value=10000)
    monkeypatch.setattr(cli.time, "time", clock)
    assert cli.main(["run"]) == 0
    fetch = Mock(side_effect=[([tweet(5)], "next"), ([tweet(3)], None), ([], None)])
    monkeypatch.setattr(fetcher, "fetch", fetch)
    for _ in range(3):
        clock.return_value += 900
        assert cli.main(["run"]) == 0
        assert cli.main(["run"]) == 0
    assert [c.kwargs["since"] for c in fetch.call_args_list] == [9940, 9940, 10840]
    assert fetch.call_args_list[1].kwargs["cursor"] == "next"


def test_private_sources(system, monkeypatch, capsys):
    monkeypatch.setenv("X_USERNAMES", " @Alice, alice , ,BOB,@Bob ")
    assert cli.main(["run"]) == 0 and not system.sent
    assert set(state.load()) == {"10", "user:" + state.rss_url_hash("alice"),
                                 "user:" + state.rss_url_hash("bob")}
    assert "alice" not in state.PATH.read_text()
    system.rows.append(tweet(3, text="@alice"))
    for args in (["test-x"], ["run", "--dry-run"], ["run"]):
        assert cli.main(args) == 0
    assert len(system.sent) == 1
    logs = capsys.readouterr()
    assert "User #2" in logs.out
    assert "alice" not in (logs.out + logs.err).lower()
    state.PATH.unlink()
    assert cli.main(["run"]) == 0 and len(system.sent) == 1


def test_user_pages(system, monkeypatch):
    monkeypatch.delenv("X_LIST_IDS")
    monkeypatch.setenv("X_USERNAMES", "@Alice")
    pages = [
        ([tweet(1)], "old"), ([tweet(6)], "tl:a"), ([tweet(5, isReply=True)], "b"),
        ([tweet(4, retweeted_tweet={})], "c"), ([tweet(3), tweet(1)], "old"),
    ]
    cursors = []

    def handle(req):
        assert req.url.path == "/twitter/user/last_tweets"
        params = req.url.params
        assert params["userName"] == "alice" and params["includeReplies"] == "false"
        assert "sinceTime" not in params and "listId" not in params
        cursors.append(params.get("cursor"))
        rows, cursor = pages.pop(0)
        return httpx.Response(200, json={"status": "success", "data": {"tweets": rows},
                                         "has_next_page": True, "next_cursor": cursor})

    system.user_handler = handle
    for count in (0, 1, 2):
        assert cli.main(["run"]) == 0 and len(system.sent) == count
    assert cursors == [None, None, "tl:a", "b", "c"]
    assert "cursor" not in next(iter(state.load().values()))


def test_cache_rotation(tmp_path, monkeypatch):
    from x_radar import cache

    monkeypatch.chdir(tmp_path)
    state.save({"10": {"sent_ids": ["1234567890"]}})
    cache.transform("save", "fake")
    assert "1234567890" not in state.PATH.read_text()
    cache.transform("restore", "fake")
    assert state.load()["10"]["sent_ids"] == ["1234567890"]
    cache.transform("save", "fake")
    cache.transform("restore", "rotated")
    assert state.load() == {}
