import base64
import hashlib
import hmac
import json
from dataclasses import replace
from threading import Barrier
from urllib.parse import quote_plus

import httpx
import pytest

from x_radar import cli, notifier, rss_fetcher, state

URL = "https://hook.example/private-token"
MSG = notifier.Notification(
    author="作者", handle="alice", importance="high", tag="发布", summary="摘要",
    translation="正文 & 内容", created_at_formatted="2026-12-12 12:00 CST",
    url="https://example.org/news?a=1&b=2", source_type="x_list",
)
TITLE = "🔴 [发布] 作者"
DESCRIPTION = "@alice\n\n💡 摘要\n\n正文 & 内容"
BODY = DESCRIPTION + "\n\n🕒 2026-12-12 12:00 CST"


def post(sender, *args, status=200, reply=None):
    response = httpx.Response(status, json=reply)
    with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
        sender(client, URL, *args)
    req = response.request
    assert req.method == "POST" and req.headers["content-type"] == "application/json"
    return json.loads(req.content.decode("utf-8"))


def test_feishu_card():
    assert post(notifier.feishu, "", MSG, reply={"StatusCode": 0}) == {
        "msg_type": "interactive",
        "card": {
            "header": {"template": "red", "title": {"tag": "plain_text", "content": TITLE}},
            "elements": [
                {"tag": "markdown", "content": BODY},
                {"tag": "action", "actions": [{
                    "tag": "button", "text": {"tag": "plain_text", "content": "查看原文"},
                    "type": "default", "url": MSG.url,
                }]},
            ],
        },
    }


def test_feishu_signed_without_link(monkeypatch):
    monkeypatch.setattr(notifier.time, "time", lambda: 1700000000.125)
    data = post(notifier.feishu, "密钥", replace(MSG, url=""), reply={"code": 0})
    assert data["timestamp"] == "1700000000"
    digest = hmac.new("1700000000\n密钥".encode(), b"", hashlib.sha256).digest()
    assert data["sign"] == base64.b64encode(digest).decode()
    assert data["card"]["elements"] == [{"tag": "markdown", "content": BODY}]


@pytest.mark.parametrize("secret", ["", "签名密钥"])
def test_dingtalk(monkeypatch, secret):
    monkeypatch.setattr(notifier.time, "time", lambda: 1700000000.125)
    url = URL + "?access_token=a%2Bb%3D&key=1&key=2"
    response = httpx.Response(200, json={"errcode": 0})
    with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
        notifier.dingtalk(client, url, secret, MSG)
    if secret:
        raw = f"1700000000125\n{secret}".encode()
        digest = hmac.new(secret.encode(), raw, hashlib.sha256).digest()
        url += "&timestamp=1700000000125&sign=" + quote_plus(base64.b64encode(digest))
    assert response.request.method == "POST"
    assert str(response.request.url) == url
    assert json.loads(response.request.content) == {
        "msgtype": "markdown",
        "markdown": {"title": TITLE, "text": f"### {TITLE}\n\n{BODY}\n\n[查看原文]({MSG.url})"},
    }


@pytest.mark.parametrize("importance,template,color,level", [
    ("high", "red", 0xE53935, "timeSensitive"),
    ("medium", "orange", 0xFB8C00, "active"),
    ("low", "grey", 0x90A4AE, "passive"),
])
def test_importance(importance, template, color, level):
    msg = replace(MSG, importance=importance, url="")
    assert post(notifier.feishu, "", msg, reply={"code": 0})["card"]["header"]["template"] == template
    embed, = post(notifier.discord, msg, status=204)["embeds"]
    assert embed["color"] == color and "url" not in embed
    bark = post(notifier.bark, msg, reply={"code": 200})
    assert bark["level"] == level and "url" not in bark


@pytest.mark.parametrize("status", [200, 204])
def test_discord(status):
    assert post(notifier.discord, MSG, status=status) == {"embeds": [{
        "title": TITLE, "description": DESCRIPTION, "color": 0xE53935,
        "footer": {"text": MSG.created_at_formatted}, "url": MSG.url,
    }]}
    long = replace(MSG, author="作" * 300, translation="文" * 5000)
    embed, = post(notifier.discord, long, status=status)["embeds"]
    assert len(embed["title"]) == 256 and len(embed["description"]) == 4000


def test_bark():
    response = httpx.Response(200, json={"code": 200})
    with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
        notifier.bark(client, URL + "///", MSG)
    assert str(response.request.url) == URL
    assert response.request.method == "POST"
    assert json.loads(response.request.content) == {
        "title": TITLE, "body": BODY, "group": "X Radar", "url": MSG.url, "level": "timeSensitive",
    }


@pytest.mark.parametrize("status", [200, 201, 202, 204])
@pytest.mark.parametrize("source", ["rss", "x_list"])
def test_custom(status, source):
    assert post(notifier.custom, replace(MSG, source_type=source), status=status) == {
        "source": source, "importance": "high", "tag": "发布", "author": "作者",
        "handle": "alice", "summary": "摘要", "translation": "正文 & 内容",
        "url": MSG.url, "published_at": "2026-12-12 12:00 CST",
    }


@pytest.mark.parametrize("sender,args,status,reply", [
    (notifier.feishu, ("", MSG), 200, {"code": 1}),
    (notifier.feishu, ("", MSG), 200, {"code": False}),
    (notifier.feishu, ("", MSG), 500, {"code": 0}),
    (notifier.dingtalk, ("", MSG), 200, {"errcode": 310000}),
    (notifier.dingtalk, ("", MSG), 403, {"errcode": 0}),
    (notifier.bark, (MSG,), 200, {"code": 400}),
    (notifier.bark, (MSG,), 401, {"code": 200}),
    (notifier.discord, (MSG,), 201, None),
    (notifier.custom, (MSG,), 302, None),
    (notifier.send, ("chat", "text"), 200, {"ok": 1}),
    (notifier.send, ("chat", "text"), 429, {"ok": True}),
])
def test_rejected(sender, args, status, reply):
    with pytest.raises(notifier.DeliveryError):
        post(sender, *args, status=status, reply=reply)


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "FEISHU_WEBHOOK_URL", "FEISHU_SECRET",
                "DINGTALK_WEBHOOK_URL", "DINGTALK_SECRET", "DISCORD_WEBHOOK_URL", "BARK_URL",
                "CUSTOM_WEBHOOK_URL", "X_LIST_IDS", "QUIET_HOURS", "POLL_INTERVAL_MINUTES"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("RSS_FEED_URLS", "https://example.org/feed")
    monkeypatch.setattr(rss_fetcher, "fetch", lambda *_: [{
        "id": "entry", "source": "rss", "author": {"name": "作者"}, "url": MSG.url,
        "text": "新闻", "createdAt": "2026-12-12T04:00:00Z",
    }])


def test_no_channels(isolated):
    for command in (["test-notify"], ["run"]):
        with pytest.raises(SystemExit, match="至少配置一个推送渠道"):
            cli.main(command)
    assert cli.main(["run", "--dry-run", "--send-latest"]) == 0
    assert not state.PATH.exists()


@pytest.fixture
def three_channels(isolated, monkeypatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", URL + "/feishu")
    monkeypatch.setenv("FEISHU_SECRET", "secret-value")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", URL + "/discord")
    monkeypatch.setenv("CUSTOM_WEBHOOK_URL", URL + "/custom")
    barrier = Barrier(3, timeout=3)
    requests = {}
    failed = set()

    def handle(req):
        name = req.url.path.split("/")[-1]
        requests[name] = json.loads(req.content)
        barrier.wait()
        if name in failed:
            if name == "discord":
                raise httpx.ReadTimeout(f"{req.url} secret-value")
            if name == "feishu":
                return httpx.Response(200, json={"code": 42, "msg": "secret-value"})
            return httpx.Response(503, text=str(req.url))
        return httpx.Response(200, json={"code": 0}) if name == "feishu" else httpx.Response(204)

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle)))
    return requests, failed


@pytest.mark.parametrize("fail", [False, True])
def test_notify(three_channels, capsys, fail):
    requests, failed = three_channels
    if fail:
        failed.add("discord")
    assert cli.main(["test-notify"]) == 0
    assert set(requests) == {"discord", "custom", "feishu"}
    assert all("中文推送正常" in json.dumps(data, ensure_ascii=False) for data in requests.values())
    out, err = capsys.readouterr()
    assert "Feishu 已确认发送" in out and "Webhook 已确认发送" in out
    if fail:
        assert err == "Discord 失败 (ReadTimeout)\n"
    else:
        assert "Discord 已确认发送" in out and not err
    assert not state.PATH.exists()


def test_retry_and_redaction(three_channels, capsys):
    requests, failed = three_channels
    key = rss_fetcher.source_key("https://example.org/feed")
    state.save({key: state.rss_baseline([], 1)})
    before = state.PATH.read_bytes()
    failed.update(["discord", "custom", "feishu"])
    assert cli.main(["run"]) == 1
    assert state.PATH.read_bytes() == before
    out, err = capsys.readouterr()
    assert "Feishu 失败 (code=42)" in err and "Webhook 失败 (HTTP 503)" in err
    assert "Discord 失败 (ReadTimeout)" in err
    for private in ("hook.example", "private-token", "secret-value", requests["feishu"]["sign"]):
        assert private not in out + err
    failed.remove("custom")
    requests.clear()
    assert cli.main(["run"]) == 0
    assert set(requests) == {"discord", "custom", "feishu"}
    assert requests["custom"]["source"] == "rss"
    assert state.load()[key]["sent_ids"] == ["entry"]
    requests.clear()
    assert cli.main(["run"]) == 0 and not requests


@pytest.mark.parametrize("rss", [True, False])
def test_failed_first_latest_retries_on_normal_run(three_channels, monkeypatch, rss):
    requests, failed = three_channels
    if not rss:
        monkeypatch.delenv("RSS_FEED_URLS")
        monkeypatch.setenv("X_LIST_IDS", "10")
        monkeypatch.setenv("TWITTERAPI_IO_KEY", "fake")
        row = dict(id="100", author={"userName": "alice"}, text="新闻",
                   createdAt="2024-01-01T00:00:00Z")

        def fetch(*args, since, **kwargs):
            if since is not None and since > cli.fetcher.timestamp(row):
                return [], None
            return [dict(row, id="99"), row], None

        monkeypatch.setattr(cli.fetcher, "fetch", fetch)
    failed.update(["discord", "custom", "feishu"])
    assert cli.main(["run", "--send-latest"]) == 1
    failed.clear()
    requests.clear()
    assert cli.main(["run"]) == 0
    assert requests["custom"]["source"] == ("rss" if rss else "x_list")
    record, = state.load().values()
    assert record["sent_ids"] == (["entry"] if rss else ["100"])
    requests.clear()
    assert cli.main(["run"]) == 0 and not requests


@pytest.mark.parametrize("style", ["default", "brief", "bilingual"])
def test_styles(style):
    msg = replace(MSG, original="News & <update>", style=style)
    telegram = notifier.render(msg)
    desc = DESCRIPTION
    if style == "brief":
        desc = "摘要"
        assert telegram.startswith("🔴 <b>[发布] 作者</b>：摘要\n🕒 ")
        assert "正文" not in telegram
    else:
        assert telegram.startswith("🔴 <b>[发布] 作者 (@alice)</b>\n\n💡 <b>摘要</b>")
        assert "正文 &amp; 内容" in telegram
        if style == "bilingual":
            desc += "\n\n---\n\n" + msg.original
            assert "<blockquote>News &amp; &lt;update&gt;</blockquote>" in telegram
        else:
            assert "News" not in telegram
    assert telegram.endswith('查看原帖</a>')
    body = desc + "\n\n🕒 " + msg.created_at_formatted
    elements = post(notifier.feishu, "", msg, reply={"code": 0})["card"]["elements"]
    assert elements[0]["content"] == body and elements[1]["actions"][0]["url"] == msg.url
    ding = post(notifier.dingtalk, "", msg, reply={"errcode": 0})["markdown"]
    assert ding["text"] == f"### {TITLE}\n\n{body}\n\n[查看原文]({msg.url})"
    assert post(notifier.discord, msg)["embeds"][0]["description"] == desc
    bark = post(notifier.bark, msg, reply={"code": 200})
    assert bark["body"] == (desc if style == "brief" else body)
    webhook = post(notifier.custom, msg)
    assert webhook["translation"] == MSG.translation
    if style != "default":
        assert webhook["style"] == style and webhook["original"] == msg.original


@pytest.mark.parametrize("summary", ["", MSG.tag])
def test_brief_fallback(summary):
    msg = replace(MSG, style="brief", summary=summary, translation="首行\n下文")
    assert msg.description == "首行"
    assert replace(msg, translation="文" * 100).description == "文" * 80


def test_bilingual_duplicate_and_limits():
    from xml.etree import ElementTree

    msg = replace(MSG, style="bilingual", original=MSG.translation)
    assert notifier.render(msg) == notifier.render(MSG)
    assert msg.body == BODY
    assert post(notifier.bark, msg, reply={"code": 200})["body"] == BODY
    long = replace(msg, original="<&🔴" * 5000, translation="文" * 5000)
    html = notifier.render(long)
    assert notifier.size(html) <= 4000
    root = ElementTree.fromstring(f"<root>{html}</root>")
    assert root.find("blockquote").text.endswith("…")
    assert root.find("a").get("href") == MSG.url
    body = post(notifier.bark, long, reply={"code": 200})["body"]
    assert len(body) <= 1000 and "---\n\n<&🔴" in body


def test_message_style(monkeypatch, caplog):
    monkeypatch.setenv("MESSAGE_STYLE", " BiLingual ")
    assert notifier.message_style() == "bilingual"
    monkeypatch.setenv("MESSAGE_STYLE", "oops")
    assert notifier.message_style() == "default"
    assert "MESSAGE_STYLE" in caplog.text


@pytest.mark.parametrize("command", [["test-notify"], ["run", "--send-latest"]])
@pytest.mark.parametrize("options,expected", [([], "brief"), (["--style", "bilingual"], "bilingual")])
def test_cli_style(three_channels, monkeypatch, command, options, expected):
    requests, _ = three_channels
    monkeypatch.setenv("MESSAGE_STYLE", "BRIEF")
    assert cli.main(command + options) == 0
    assert requests["custom"]["style"] == expected
    assert requests["custom"]["original"]
