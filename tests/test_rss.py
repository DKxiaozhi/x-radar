from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml

from x_radar import cli, fetcher, notifier, rss_fetcher, state

URL = "https://example.org/news"


def feed(*ids):
    items = "".join(f"""<item><guid>post-{i}</guid><title>News {i}</title>
        <description><![CDATA[<p>Hello &amp;    <b>world</b></p>]]></description>
        <pubDate>Tue, 0{i} Jan 2024 12:00:00 +0200</pubDate>
        <link>{URL}/{i}</link></item>""" for i in ids)
    return f"<rss version='2.0'><channel><title>Example</title>{items}</channel></rss>"


def test_parse_rss():
    row, = rss_fetcher.parse(feed(2))
    assert row["text"] == "News 2\nHello & world"
    assert row["createdAt"] == "2024-01-02T10:00:00+00:00"
    assert row["author"]["name"] == "Example"
    assert len(rss_fetcher.parse(feed(1).replace("Hello", "x" * 2000))[0]["text"]) == 1500


def test_parse_atom():
    row, = rss_fetcher.parse("""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><id>tag:example,2024:1</id><title>Release</title>
      <link rel="self" href="feed"/><link href="/article"/>
      <author><name>Alice</name></author><updated>2024-01-02T10:00:00Z</updated>
      <summary type="html">&lt;b&gt;Details&lt;/b&gt;</summary></entry></feed>""", URL)
    assert row["author"]["name"] == "Alice"
    assert row["url"] == "https://example.org/article"
    assert row["text"] == "Release\nDetails"
    assert row["createdAt"] == "2024-01-02T10:00:00+00:00"


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("X_LIST_IDS", "TWITTERAPI_IO_KEY", "POLL_INTERVAL_MINUTES", "QUIET_HOURS"):
        monkeypatch.delenv(key, raising=False)
    for key, value in dict(RSS_FEED_URLS=URL, LLM_PROVIDER="none", MIN_IMPORTANCE="high",
                           TELEGRAM_BOT_TOKEN="fake", TELEGRAM_CHAT_ID="fake",
                           DISPLAY_TIMEZONE="UTC").items():
        monkeypatch.setenv(key, value)
    api = Mock()
    api.ids = [2, 1]

    def handle(req):
        assert req.headers["User-Agent"] == "X-Radar/0.1"
        api.get(str(req.url))
        return httpx.Response(200, text=feed(*api.ids))

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(notifier, "send", api.send)
    return api


def test_rss_run(source, capsys):
    assert cli.main(["run"]) == 0
    source.send.assert_not_called()
    baseline = state.load()
    assert len(baseline[rss_fetcher.source_key(URL)]["sent_ids"]) == 2
    source.ids = [1, 3, 2]
    assert cli.main(["run", "--dry-run"]) == 0
    assert "News 3" in capsys.readouterr().out
    assert state.load() == baseline
    source.send.assert_not_called()
    assert cli.main(["run"]) == cli.main(["run"]) == 0
    source.send.assert_called_once()
    card = source.send.call_args.args[-1]
    assert card.count("原帖直推") == 1 and "💡" not in card
    assert "Example" in card and "(@)" not in card
    assert "2024-01-03 10:00 UTC" in card
    assert f'<a href="{URL}/3">查看原文</a>' in card


def test_latest(source):
    assert cli.main(["run", "--send-latest"]) == 0
    assert cli.main(["run"]) == 0
    source.send.assert_called_once()
    assert "News 2" in source.send.call_args.args[-1]


def test_mixed(source, monkeypatch):
    monkeypatch.setenv("X_LIST_IDS", "42")
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "fake")
    tweet = dict(id="9", text="X post", author={"userName": "bob"},
                 createdAt="2024-01-02T10:00:00Z")
    monkeypatch.setattr(fetcher, "fetch", Mock(side_effect=[([], None), ([tweet], None)]))
    assert cli.main(["run"]) == 0
    source.ids.append(3)
    assert cli.main(["run"]) == 0
    assert source.send.call_count == 2
    assert set(state.load()) == {"42", rss_fetcher.source_key(URL)}


def test_preview(source, capsys, monkeypatch):
    source.ids = [4, 1, 2, 3]
    monkeypatch.setenv("RSS_FEED_URLS", URL + ", " + URL + "/other")
    assert cli.main(["test-rss", "--url", URL]) == 0
    source.get.assert_called_once_with(URL)
    out = capsys.readouterr().out
    assert "News 4 2024-01-04T10:00:00+00:00 " + URL + "/4" in out
    assert out.index("News 4") < out.index("News 3") < out.index("News 2")
    assert "News 1" not in out
    assert cli.main(["test-rss"]) == 0
    assert source.get.call_count == 3
    assert not state.PATH.exists()


def test_schedule(source, monkeypatch):
    monkeypatch.setenv("POLL_INTERVAL_MINUTES", "60")
    monkeypatch.setattr(cli.time, "time", lambda: 3600)
    assert cli.main(["run"]) == cli.main(["run"]) == 0
    monkeypatch.setenv("QUIET_HOURS", "00:00-03:00")
    monkeypatch.setattr(cli.time, "time", lambda: 7200)
    assert cli.main(["run"]) == 0
    source.get.assert_called_once()


def test_no_sources(source, monkeypatch):
    monkeypatch.delenv("RSS_FEED_URLS")
    with pytest.raises(SystemExit, match="X_LIST_IDS 或 RSS_FEED_URLS"):
        cli.main(["run"])


def test_workflows():
    workflows = Path(".github/workflows")
    ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))
    assert set(ci.get("on", ci.get(True))) == {"push", "pull_request"}
    assert ci["jobs"]["test"]["steps"][-1]["run"] == "uv run pytest -q"
    monitor = yaml.safe_load((workflows / "monitor.yml").read_text(encoding="utf-8"))
    poll = next(s for s in monitor["jobs"]["monitor"]["steps"] if s.get("id") == "poll")
    assert poll["env"]["RSS_FEED_URLS"] == "${{ vars.RSS_FEED_URLS || secrets.RSS_FEED_URLS }}"


def test_ranked_rss(source, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    result = dict(fallback=False, importance="low", tag="AI", summary="摘要", translation="译文")
    analyze = Mock(side_effect=[result, result | {"importance": "high"}])
    monkeypatch.setattr(cli.translator, "analyze", analyze)
    assert cli.main(["run"]) == 0
    source.ids.extend([3, 4])
    assert cli.main(["run"]) == cli.main(["run"]) == 0
    assert analyze.call_count == 2
    source.send.assert_called_once()
    assert "译文" in source.send.call_args.args[-1]


@pytest.mark.parametrize("delayed", [False, True])
def test_shared_article_with_different_guids(source, monkeypatch, delayed):
    monkeypatch.setenv("RSS_FEED_URLS", f"{URL},{URL}/other")
    article = rss_fetcher.parse(feed(3))
    copy = rss_fetcher.parse(feed(3).replace("post-3", "other-guid"))
    batches = [[], [], article, [] if delayed else copy, [], copy]
    monkeypatch.setattr(rss_fetcher, "fetch", Mock(side_effect=batches))
    for _ in range(3):
        assert cli.main(["run"]) == 0
    source.send.assert_called_once()
    assert copy[0]["id"] in state.load()[rss_fetcher.source_key(URL + "/other")]["sent_ids"]
