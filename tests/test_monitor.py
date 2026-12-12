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
    names = [f"private{i:08}" for i in range(22)]
    monkeypatch.setenv("X_USERNAMES", ",".join(names))
    users.real_search = fetcher.fetch_search
    users.search = Mock()
    monkeypatch.setattr(fetcher, "fetch_search", users.search)
    users.search.side_effect = [([tweet(1)], "skip"), ([tweet(2)], None)]
    assert cli.main(["run"]) == 0 and not users.sent
    record = state.load()["users"]
    assert record["last_checked_ts"] == 10000 and record["baseline_id"] == "2"
    assert record["sent_ids"] == ["1", "2"] and set(record["sent_ts"]) == {"1", "2"}
    for call in users.search.call_args_list:
        assert call.kwargs["since"] is None and call.kwargs["pages"] == 1
    users.clock.return_value += 900
    return users


def test_search_partial_retry(batches, capsys):
    def search(http, key, batch, **kwargs):
        assert kwargs["since"] == 9700 and kwargs["pages"] == 3
        if "private00000000" in batch:
            return [tweet(3)], None
        assert state.load()["users"]["sent_ids"] == ["1", "2", "3"]
        raise httpx.ReadTimeout(fetcher.search_query(batch, 9700))

    batches.search.side_effect = search
    assert cli.main(["run"]) == 1
    record = state.load()["users"]
    assert record["last_checked_ts"] == record["scan_since"] == 10000
    assert record["sent_ids"] == ["1", "2", "3"]
    batches.clock.return_value += 300
    batches.search.side_effect = [([tweet(3)], None), ([tweet(3), tweet(4)], None)]
    assert cli.main(["run"]) == 0
    assert len(batches.sent) == 2 and "/4" in batches.sent[-1]
    record = state.load()["users"]
    assert record["last_checked_ts"] == 11200 and not record["failures"]
    assert record["sent_ids"] == ["1", "2", "3", "4"]
    logs = capsys.readouterr()
    assert "User batch #2 失败 (ReadTimeout" in logs.err
    for secret in ("private", "alice", "from:", "since:", "filter:"):
        assert secret not in logs.out + logs.err


@pytest.mark.parametrize("cause", ["delivery", "limit", "cursor"])
def test_search_incomplete(batches, cause):
    batches.fail = cause == "delivery"
    rows = [tweet(3), tweet(4)]
    batches.search.side_effect = [(rows, "more" if cause == "cursor" else None), ([], None)]
    assert cli.main(["run", "--max-per-list", "1" if cause == "limit" else "60"]) == int(batches.fail)
    record = state.load()["users"]
    assert record["last_checked_ts"] == record["scan_since"] == 10000
    assert len(batches.sent) == {"delivery": 0, "limit": 1, "cursor": 2}[cause]
    if cause == "delivery":
        batches.clock.return_value += 300
    batches.fail = False
    batches.search.side_effect = [([tweet(5)] if cause == "cursor" else rows, None), ([], None)]
    assert cli.main(["run"]) == 0
    assert batches.search.call_args_list[-2].kwargs["cursor"] == ("more" if cause == "cursor" else None)
    assert len(batches.sent) == (3 if cause == "cursor" else 2)
    assert state.load()["users"]["last_checked_ts"] == batches.clock.return_value
    assert "scan_since" not in state.load()["users"]


def test_search_membership_change(users, monkeypatch):
    queries = []

    def handle(req):
        query = req.url.params["query"]
        queries.append(query)
        rows = [tweet(1), tweet(2)] if len(queries) == 1 else [tweet(1), tweet(3)]
        if "charlie" in query and " since:" not in query:
            rows.append(tweet(10))
        return httpx.Response(200, json={"tweets": rows, "has_next_page": False})

    users.user_handler = handle
    assert cli.main(["run"]) == 0
    monkeypatch.setenv("X_USERNAMES", "alice,charlie")
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "15")
    users.clock.return_value += 899
    assert cli.main(["run"]) == 0 and len(queries) == 1
    users.clock.return_value += 1
    assert cli.main(["run"]) == 0
    assert queries == [fetcher.search_query(["alice", "bob"]),
                       fetcher.search_query(["alice", "charlie"], 9700)]
    assert len(users.sent) == 1 and "/3" in users.sent[0]
    assert state.load()["users"]["last_checked_ts"] == 10900


def test_search_latest_retry(batches):
    state.PATH.unlink()
    batches.search.side_effect = [([tweet(9)], None), ([tweet(8), tweet(10, isReply=True)], None)] * 2
    batches.fail = True
    assert cli.main(["run", "--send-latest"]) == 1
    record = state.load()["users"]
    assert record["baseline_id"] == "8"
    assert "9" not in record["sent_ids"] and "9" not in record["sent_ts"]
    batches.fail = False
    assert cli.main(["run", "--send-latest"]) == 0
    assert len(batches.sent) == 1 and "/9" in batches.sent[0]
    assert set(state.load()["users"]["sent_ids"]) == {"8", "9", "10"}


def test_search_cursor_invalidated_on_edit(batches, monkeypatch):
    batches.search.side_effect = [([], "more"), ([], None), ([tweet(3)], None)]
    assert cli.main(["run"]) == 0
    monkeypatch.setenv("X_USERNAMES", "alice")
    assert cli.main(["run"]) == 0
    assert batches.search.call_args.kwargs["cursor"] is None
    assert batches.search.call_args.kwargs["since"] == 9700
    assert len(batches.sent) == 1


def test_user_history_limit():
    record = {"sent_ids": [], "sent_ts": {}}
    state.remember_users(record, {str(i): i for i in range(1002)})
    state.prune_users(record, 302)
    assert record["sent_ids"] == list(map(str, range(2, 1002)))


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


def test_search_failed_baseline(batches):
    state.PATH.unlink()
    batches.search.side_effect = [([tweet(3)], None), ValueError()]
    assert cli.main(["run", "--send-latest"]) == 1
    record = state.load()["users"]
    assert "last_checked_ts" not in record and not batches.sent
    assert record["failures"]["2"]["count"] == 1


def test_search_latest_leaves_other_posts(batches):
    rows = [([tweet(4)], None), ([tweet(5)], None)]
    batches.search.side_effect = rows * 2
    assert cli.main(["run", "--send-latest"]) == 0
    assert state.load()["users"]["last_checked_ts"] == 10000
    assert cli.main(["run"]) == 0
    assert len(batches.sent) == 2 and "/5" in batches.sent[0] and "/4" in batches.sent[1]


def test_search_migration_and_private_preview(users, capsys):
    legacy = {"user:" + state.rss_url_hash("alice"): state.baseline([tweet(1)], 9000)}
    next(iter(legacy.values()))["sent_ids"] = ["1"]
    state.save(legacy)
    assert cli.main(["test-x"]) == 0
    assert capsys.readouterr().out == "User batch #1 本页共 2 条\n"
    assert state.load() == legacy
    assert cli.main(["run"]) == 0 and len(users.sent) == 1 and "/2" in users.sent[0]
    assert set(state.load()) == {"users"}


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
    batches.clock.return_value = 10000 + 8 * 3600
    batches.user_handler = lambda req: httpx.Response(400, text=str(req.url))
    assert cli.main(["run"]) == 1
    record = state.load()["users"]
    assert record["scan_since"] == 17200
    assert "cursors" not in record and "cursor_windows" not in record
    logs = capsys.readouterr()
    assert logs.out.count("User batch #2 退避中，跳过") == 6
    assert "User search 跳过了 2 小时" in logs.out
    for secret in ("private", "from:", "since:", "filter:", "query"):
        assert secret not in logs.out + logs.err


def test_search_frozen_window_over_1000(users, monkeypatch):
    users.rows = []
    assert cli.main(["run"]) == 0
    users.rows = [dated(i, 10000 + i) for i in range(1, 1052)]
    users.clock.return_value = 12000
    sent = []
    monkeypatch.setattr(cli, "process_post", lambda args, t, *a, **kw: sent.append(t["id"]) or True)
    assert cli.main(["run", "--max-per-list", "1050"]) == 0
    record = state.load()["users"]
    assert record["scan_since"] == 10000
    assert record["sent_ts"] == {str(i): 10000 + i for i in range(1, 1051)}
    assert record["sent_ids"] == sent
    users.clock.return_value += 1
    assert cli.main(["run"]) == 0
    assert sent == list(map(str, range(1, 1052)))
    record = state.load()["users"]
    assert record["last_checked_ts"] == 12001 and "scan_since" not in record
    assert record["sent_ids"] == sent[51:]
    assert set(record["sent_ts"]) == set(sent[51:])


def test_search_migrate_multiple_users(users, monkeypatch):
    alice, bob, charlie = map(state.rss_url_hash, ("alice", "bob", "charlie"))
    monkeypatch.setenv("X_USERNAMES", "Alice,bob,charlie")
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "60")
    state.save({"user:" + alice: dict(last_checked_ts=9200, scan_since=8900, sent_ids=["1"]),
                "user:" + bob: dict(last_checked_ts=9000, sent_ids=["2"])})
    users.rows = [dated(1, 9300), dated(2, 9301, "bob"), dated(3, 9400),
                  dated(4, 9500, "charlie")]
    assert cli.main(["run"]) == 0
    assert users.params["query"] == fetcher.search_query(["alice", "bob", "charlie"], 8600)
    assert len(users.sent) == 1 and "/3" in users.sent[0]
    assert set(state.load()) == {"users"}
    record = state.load()["users"]
    assert record["first_seen"] == {alice: 9200, bob: 9000, charlie: 10000}
    assert record["sent_ts"] == {"1": 9200, "2": 9000, "3": 9400}
    assert "baseline_id" not in record


def test_search_old_migration_clamped(users, capsys):
    users.clock.return_value = 37000
    state.save({"user:" + state.rss_url_hash("alice"): dict(last_checked_ts=1000, sent_ids=[])})
    users.rows = [dated(1, 36000)]
    assert cli.main(["run"]) == 0 and len(users.sent) == 1
    assert users.params["query"] == fetcher.search_query(["alice", "bob"], 15100)
    assert "User search 跳过了 4 小时" in capsys.readouterr().out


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
    assert state.load()["users"]["sent_ts"] == {"9": 9000}


def test_search_new_member_during_stall(users, monkeypatch):
    users.rows = []
    assert cli.main(["run"]) == 0
    users.user_handler = lambda req: httpx.Response(429)
    users.clock.return_value += 14400
    assert cli.main(["run"]) == 1
    monkeypatch.setenv("X_USERNAMES", "alice,bob,Charlie")
    assert cli.main(["run"]) == 1  # Layout change resets the previous backoff.
    record = state.load()["users"]
    assert record["failures"]["1"]["count"] == 1
    assert record["first_seen"][state.rss_url_hash("charlie")] == 24400
    assert "charlie" not in state.PATH.read_text().lower()
    users.clock.return_value += 300
    users.user_handler = None
    users.rows = [dated(1, 13900, "Charlie"), dated(2, 13900), dated(3, 24640, "CHARLIE")]
    assert cli.main(["run"]) == 0
    assert [m.split("/status/")[1].split('"')[0] for m in users.sent] == ["2", "3"]
    assert not state.load()["users"]["failures"]


def test_search_cutoff_inclusive():
    record = {"sent_ids": [], "sent_ts": {}}
    state.remember_users(record, {str(i): 9700 for i in range(1001)})
    state.remember_users(record, {"newer": 9699, "older": 9600})
    state.prune_users(record, 10000)
    assert len(record["sent_ids"]) == len(record["sent_ts"]) == 1001
    assert set(record["sent_ts"].values()) == {9700}


def test_search_dry_run_bypasses_backoff_without_saving(batches):
    batches.search.side_effect = [([], None), ValueError(), ([], None), ([tweet(3)], None)]
    assert cli.main(["run"]) == 1
    saved = state.PATH.read_bytes()
    batches.search.reset_mock()
    assert cli.main(["run", "--dry-run"]) == 0
    assert batches.search.call_count == 2 and not batches.sent
    assert state.PATH.read_bytes() == saved


def test_search_existing_aggregate_missing_dates(users):
    state.save({"users": dict(last_checked_ts=9800, sent_ids=["1"])})
    users.rows = [tweet(1, createdAt=None), tweet(2, createdAt=None)]
    assert cli.main(["run"]) == 0
    assert state.load()["users"]["sent_ts"] == {"1": 10000, "2": 10000}
    assert cli.main(["run"]) == 0
    assert len(users.sent) == 1 and "/2" in users.sent[0]
