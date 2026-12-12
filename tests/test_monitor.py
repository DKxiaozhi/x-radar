import json
from datetime import datetime, timezone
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


def test_fetch(monkeypatch):
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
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
    monkeypatch.setenv("TWITTERAPI_MIN_INTERVAL_SECONDS", "0")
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
    triggers = data.get("on", data.get(True))
    assert "schedule" not in triggers
    assert "workflow_dispatch" in triggers
    assert triggers["workflow_dispatch"]["inputs"]["send_latest"]["type"] == "boolean"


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
    assert set(state.load()) == {"10", "users"}
    assert "alice" not in state.PATH.read_text()
    system.rows.append(tweet(3, text="@alice"))
    for args in (["test-x"], ["run", "--dry-run"], ["run"]):
        assert cli.main(args) == 0
    assert len(system.sent) == 1
    logs = capsys.readouterr()
    assert "User batch #1 本页共 3 条" in logs.out
    assert "alice" not in (logs.out + logs.err).lower()
    state.PATH.unlink()
    assert cli.main(["run"]) == 0 and len(system.sent) == 1


def test_user_pages(system, monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: 10000)
    monkeypatch.delenv("X_LIST_IDS")
    monkeypatch.setenv("X_USERNAMES", "@Alice")
    pages = [
        ([tweet(1)], "old"), ([tweet(6)], "tl:a"), ([tweet(5, isReply=True)], "b"),
        ([tweet(4, retweeted_tweet={})], "c"), ([tweet(3), tweet(1)], None),
    ]
    cursors = []

    def handle(req):
        assert req.url.path == "/twitter/tweet/advanced_search"
        params = req.url.params
        assert req.method == "GET" and req.headers["X-API-Key"] == "fake"
        assert params["queryType"] == "Latest"
        assert params["query"].startswith("from:alice ")
        assert (" since:" in params["query"]) == bool(cursors)
        assert params["query"].endswith(" -filter:replies -filter:retweets")
        cursors.append(params.get("cursor"))
        rows, cursor = pages.pop(0)
        return httpx.Response(200, json={"data": {"tweets": rows},
                                         "has_next_page": bool(cursor), "next_cursor": cursor})

    system.user_handler = handle
    for count in (0, 1, 2):
        assert cli.main(["run"]) == 0 and len(system.sent) == count
    assert cursors == [None, None, "tl:a", "b", "c"]
    assert not {"cursors", "cursor_windows", "scan_since"} & state.load()["users"].keys()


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


@pytest.mark.parametrize("replies,retweets", [(False, False), (True, False), (False, True), (True, True)])
def test_search_batches(replies, retweets):
    names = [f"user{i:011}" for i in range(155)]
    batches = fetcher.search_batches(names, replies, retweets)
    assert len(batches) > 1 and [n for batch in batches for n in batch] == names
    for i, batch in enumerate(batches):
        query = fetcher.search_query(batch, 1796805041, replies, retweets)
        assert len(query) <= 512
        assert ("-filter:replies" in query) == (not replies)
        assert ("-filter:retweets" in query) == (not retweets)
        if i + 1 < len(batches):
            assert len(fetcher.search_query(batch + batches[i + 1][:1], 0, replies, retweets)) > 512


def test_search_query():
    assert fetcher.search_query(["OpenAI", "sama"], 1796805041) == (
        "(from:OpenAI OR from:sama) since:2026-12-09_08:30:41_UTC -filter:replies -filter:retweets"
    )
    assert fetcher.search_query(["alice"], None, True, True) == "from:alice"
    with pytest.raises(ValueError):
        fetcher.search_batches(["alice"], max_length=12)


@pytest.mark.parametrize("body", [
    None, {}, {"status": "error", "tweets": []}, {"tweets": {}}, {"data": None},
    {"tweets": [tweet("非数字")]}, {"tweets": [tweet("１２")]},
    {"tweets": [], "has_next_page": True, "next_cursor": "loop"},
])
def test_invalid_search(body):
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(
        200, content=json.dumps(body)
    ))) as client:
        with pytest.raises(ValueError, match="返回错误|ID 异常|游标异常"):
            fetcher.fetch_search(client, "key", ["alice"], cursor="loop")


@pytest.fixture
def users(system, monkeypatch):
    monkeypatch.delenv("X_LIST_IDS")
    monkeypatch.setenv("X_USERNAMES", "alice,bob")
    system.clock = Mock(return_value=10000)
    monkeypatch.setattr(cli.time, "time", system.clock)
    return system


@pytest.fixture
def batches(users, monkeypatch):
    names = ["alice"] + [f"private{i:08}" for i in range(22)]
    monkeypatch.setenv("X_USERNAMES", ",".join(names))
    users.real_search = fetcher.fetch_search
    users.search = Mock()
    monkeypatch.setattr(fetcher, "fetch_search", users.search)
    users.search.side_effect = [([tweet(1)], "skip"), ([tweet(2)], None)]
    assert cli.main(["run"]) == 0 and not users.sent
    record = state.load()["users"]
    assert record["last_checked_ts"] == 10000 and record["baseline_id"] == "2"
    assert record["sent_ids"] == ["1", "2"]
    for call in users.search.call_args_list:
        assert call.kwargs["since"] is None and call.kwargs["pages"] == 1
    users.clock.return_value += 900
    return users


@pytest.mark.parametrize("cause", ["delivery", "limit", "cursor", "timeout"])
def test_search_incomplete(batches, cause):
    batches.fail = cause == "delivery"
    rows = [tweet(3), tweet(4)]
    second = httpx.ReadTimeout("from:alice") if cause == "timeout" else ([], None)
    batches.search.side_effect = [(rows, "more" if cause == "cursor" else None), second]
    limit = "1" if cause == "limit" else "60"
    assert cli.main(["run", "--max-per-list", limit]) == int(cause in ("delivery", "timeout"))
    record = state.load()["users"]
    assert record["last_checked_ts"] == record["scan_since"] == 10000
    assert len(batches.sent) == {"delivery": 0, "limit": 1}.get(cause, 2)
    batches.clock.return_value += 300
    batches.fail = False
    batches.search.side_effect = [(rows, None), ([tweet(4), tweet(5)], None)]
    assert cli.main(["run"]) == 0
    assert batches.search.call_args_list[-2].kwargs["cursor"] == ("more" if cause == "cursor" else None)
    assert len(batches.sent) == 3 and state.load()["users"]["sent_ids"] == list("12345")
    assert state.load()["users"]["last_checked_ts"] == batches.clock.return_value
    assert "scan_since" not in state.load()["users"]


def test_search_remove_and_rejoin(users, monkeypatch):
    bob = state.rss_url_hash("bob")
    assert cli.main(["run"]) == 0
    records = state.load()
    records["users"]["cursors"] = {"1": ["old", 9700, 10000]}
    state.save(records)
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "15")
    monkeypatch.setenv("X_USERNAMES", "alice")
    users.clock.return_value = 10899
    assert cli.main(["run"]) == 0
    assert bob not in state.load()["users"]["first_seen"]
    assert "cursors" not in state.load()["users"]
    monkeypatch.setenv("X_USERNAMES", "alice,bob")
    users.clock.return_value = 10900
    users.rows = [dated(3, 10899, "bob"), dated(4, 10300), dated(5, 10900, "BOB")]
    assert cli.main(["run"]) == 0
    assert users.params["query"] == fetcher.search_query(["alice", "bob"], 9700)
    assert state.load()["users"]["first_seen"][bob] == 10900
    assert state.load()["users"]["sent_ids"] == list("1245")
    assert len(users.sent) == 2


def test_cache_without_key(tmp_path, monkeypatch):
    import runpy
    import sys

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TWITTERAPI_IO_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["cache", "restore"])
    state.save({"rss": {}})
    monkeypatch.delitem(sys.modules, "x_radar.cache", raising=False)
    runpy.run_module("x_radar.cache", run_name="__main__")
    assert state.load() == {"rss": {}}


def test_search_late_cursor_catches_new_arrivals(users, monkeypatch):
    search = Mock(side_effect=[([], None), ([tweet(3)], "older"), ([tweet(2)], None),
                               ([tweet(3), tweet(4)], None)])
    monkeypatch.setattr(fetcher, "fetch_search", search)
    for now in (10000, 11000, 12000):
        users.clock.return_value = now
        assert cli.main(["run"]) == 0
    assert [c.kwargs["since"] for c in search.call_args_list] == [None, 9700, 9700, 10700]
    record = state.load()["users"]
    assert record["last_checked_ts"] == 12000 and record["sent_ids"] == ["3", "2", "4"]
    assert len(users.sent) == 3


def test_search_latest_leaves_other_posts(batches):
    rows = [([tweet(4)], None), ([tweet(5)], None)]
    batches.search.side_effect = rows * 2
    assert cli.main(["run", "--send-latest"]) == 0
    assert state.load()["users"]["last_checked_ts"] == 10000
    assert cli.main(["run"]) == 0
    assert len(batches.sent) == 2 and "/5" in batches.sent[0] and "/4" in batches.sent[1]


def test_search_upgrade_after_success(batches):
    key = "user:" + state.rss_url_hash("alice")
    state.save({key: dict(last_checked_ts=9000, sent_ids=["8"])})
    batches.search.side_effect = [([tweet(3)], None), ValueError(), ([], None), ([tweet(4)], None)]
    assert cli.main(["run"]) == 1 and key in state.load()
    assert "last_checked_ts" not in state.load()["users"]
    batches.clock.return_value += 300
    assert cli.main(["run"]) == 0 and not batches.sent
    assert set(state.load()) == {"users"} and state.load()["users"]["sent_ids"] == ["4"]


def test_search_exact_limit():
    names = [f"user{i:011}" for i in range(18)]
    remaining = 512 - len(fetcher.search_query(names, 0)) - len(" OR from:")
    names.append("x" * remaining)
    assert 1 <= remaining <= 15
    assert len(fetcher.search_query(names, 0)) == 512
    assert fetcher.search_batches(names + ["z"]) == [names, ["z"]]


def dated(i, ts, name="alice"):
    return tweet(i, author={"userName": name},
                 createdAt=datetime.fromtimestamp(ts, timezone.utc).isoformat())


@pytest.mark.parametrize("status", [429, 400])
def test_search_backoff_and_lookback(batches, monkeypatch, capsys, status):
    monkeypatch.setattr(fetcher.time, "sleep", lambda seconds: None)
    calls = []

    def handle(req):
        query = req.url.params["query"]
        calls.append(query)
        if "private00000000" in query:
            return httpx.Response(200, json=page([], "next" + str(len(calls))))
        return httpx.Response(status, text=query)

    batches.user_handler = handle
    monkeypatch.setattr(fetcher, "fetch_search", batches.real_search)
    for count, delay in enumerate([300, 600, 1200, 2400, 3600, 3600], 1):
        now = batches.clock.return_value
        assert cli.main(["run"]) == 1
        record = state.load()["users"]
        assert record["failures"] == {"2": dict(count=count, retry_after=now + delay)}
        assert record["scan_since"] == 10000
        batches.clock.return_value += delay - 1
        before = len(calls)
        assert cli.main(["run"]) == 0
        assert len(calls) == before + 3
        assert all("private00000000" in q for q in calls[before:])
        batches.clock.return_value += 1
    assert state.load()["users"]["cursors"]
    batches.clock.return_value = 10000 + 6 * 3600
    assert cli.main(["run"]) == 1 and state.load()["users"]["cursors"]
    batches.clock.return_value += 1
    batches.user_handler = None
    batches.rows = [tweet(99)]
    assert cli.main(["run", "--send-latest"]) == 0
    record = state.load()["users"]
    assert len(batches.sent) == 1 and record["sent_ids"] == ["99"]
    assert record["last_checked_ts"] == 31601 and record["baseline_id"] == "99"
    assert not record["failures"] and not {"scan_since", "cursors", "cursor_windows"} & record.keys()
    assert record["first_seen"][state.rss_url_hash("alice")] == 10000
    logs = capsys.readouterr()
    assert logs.out.count("User batch #2 退避中，跳过") == 6
    assert "已跳过约 6 小时" in logs.out
    for secret in ("alice", "private", "from:", "since:", "filter:", "query"):
        assert secret not in logs.out + logs.err


def test_search_id_limit(users):
    assert cli.main(["run"]) == 0
    records = state.load()
    record = records["users"]
    state.remember_users(record, map(str, range(1, 5002)))
    assert record["sent_ids"] == list(map(str, range(1, 5002)))
    record.update(cursors={"1": ["old", 9700, 10001]}, scan_since=10000,
                  failures={"1": dict(count=1, retry_after=10500)})
    state.save(records)
    users.clock.return_value = 10100
    users.rows = [tweet(6000)]
    assert cli.main(["run"]) == 0 and not users.sent
    assert "cursor" not in users.params and "since:" not in users.params["query"]
    record = state.load()["users"]
    assert record["sent_ids"] == ["6000"] and record["baseline_id"] == "6000"
    assert record["last_checked_ts"] == 10100 and not record["failures"]
    assert not {"scan_since", "cursors"} & record.keys()


def test_search_baseline_blocks_second_page(users):
    pages = [page([dated(100, 10000)], "ignored"), page([dated(101, 10001)], "older"),
             page([dated(99, 10000)])]
    users.user_handler = lambda req: httpx.Response(200, json=pages.pop(0))
    assert cli.main(["run"]) == 0 and len(pages) == 2
    assert state.load()["users"]["baseline_id"] == "100"
    users.clock.return_value += 60
    assert cli.main(["run"]) == 0 and not pages
    assert len(users.sent) == 1 and "/101" in users.sent[0]


def test_search_latest_failed_then_automatic_retry(users):
    users.rows = [dated(9, 9000)]
    users.fail = True
    assert cli.main(["run", "--send-latest"]) == 1
    users.fail = False
    users.rows.append(dated(8, 8900))
    users.clock.return_value += 300
    assert cli.main(["run"]) == 0
    assert len(users.sent) == 1 and "/9" in users.sent[0]
    assert state.load()["users"]["sent_ids"] == ["9"]


def test_search_dry_run_bypasses_backoff_without_saving(batches):
    batches.search.side_effect = [([], None), ValueError(), ([], None), ([tweet(3)], None)]
    assert cli.main(["run"]) == 1
    saved = state.PATH.read_bytes()
    batches.search.reset_mock()
    assert cli.main(["run", "--dry-run"]) == 0
    assert batches.search.call_count == 2 and not batches.sent
    assert state.PATH.read_bytes() == saved


@pytest.mark.parametrize("first,args", [(False, []), (False, ["--send-latest"]), (True, ["--send-latest"])])
def test_search_invalid_metadata(users, first, args):
    if not first:
        assert cli.main(["run"]) == 0
    users.rows = [tweet(3), tweet(4, author=None), tweet(5, author={}),
                  tweet(6, createdAt="bad"), tweet(7), tweet(8, createdAt=None)]
    del users.rows[4]["createdAt"]
    assert cli.main(["run", *args]) == 0
    assert len(users.sent) == 1 and "/3" in users.sent[0]


def test_search_long_poll_interval_pushes_across_cycles(users, monkeypatch, capsys):
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "420")
    users.rows = [dated(1, 9000)]
    assert cli.main(["run"]) == 0 and not users.sent

    # Before 420 minutes, throttled without triggering baseline reset.
    users.clock.return_value = 10000 + 419 * 60
    users.rows = [dated(2, 10000 + 400 * 60)]
    assert cli.main(["run"]) == 0 and not users.sent
    assert "已跳过" not in capsys.readouterr().out

    # At 420 minutes (7h > 6h, <= 2 * 420m), delivers new post normally.
    users.clock.return_value = 10000 + 420 * 60
    assert cli.main(["run"]) == 0
    assert len(users.sent) == 1 and "/2" in users.sent[0]

    # Second 420-minute cycle also delivers normally.
    users.clock.return_value = 10000 + 840 * 60
    users.rows = [dated(3, 10000 + 800 * 60)]
    assert cli.main(["run"]) == 0
    assert len(users.sent) == 2 and "/3" in users.sent[1]

    # Beyond 2 * 420 minutes (841 minutes), rebuilds baseline cleanly.
    users.clock.return_value = 10000 + 1681 * 60
    users.rows = [dated(4, 10000 + 1600 * 60)]
    assert cli.main(["run"]) == 0 and len(users.sent) == 2
    assert "已跳过约 14 小时" in capsys.readouterr().out
    assert state.load()["users"]["baseline_id"] == "4"
