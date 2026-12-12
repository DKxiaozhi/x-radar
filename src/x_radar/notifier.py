import base64
import hashlib
import hmac
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from html import escape
from urllib.parse import quote, urlencode, urlsplit

from .fetcher import timestamp

STYLES = ("default", "brief", "bilingual")
ICONS = {"high": "🔴", "medium": "🟡", "low": "⚪"}
TEMPLATES = {"high": "red", "medium": "orange", "low": "grey"}
COLORS = {"high": 0xE53935, "medium": 0xFB8C00, "low": 0x90A4AE}
LEVELS = {"high": "timeSensitive", "medium": "active", "low": "passive"}
DEFAULT_TZ = timezone(timedelta(hours=8), "UTC+8")


@dataclass(frozen=True)
class Notification:
    author: str
    handle: str
    importance: str
    tag: str
    summary: str
    translation: str
    created_at_formatted: str
    url: str
    source_type: str
    original: str = ""
    style: str = "default"

    @property
    def brief(self):
        summary = self.summary.strip()
        if summary and summary != self.tag:
            return summary
        return self.translation.strip().partition("\n")[0][:80].strip()

    @property
    def parallel_text(self):
        if self.style == "bilingual" and self.original != self.translation:
            return self.original
        return ""

    @property
    def title(self):
        return f"{ICONS[self.importance]} [{self.tag}] {self.author}"

    @property
    def translated_text(self):
        parts = []
        if self.handle:
            parts.append(f"@{self.handle}")
        if self.summary and self.summary != self.tag:
            parts.append(f"💡 {self.summary}")
        parts.append(self.translation)
        return "\n\n".join(parts)

    @property
    def description(self):
        if self.style == "brief":
            return self.brief
        if self.parallel_text:
            return self.translated_text + "\n\n---\n\n" + self.parallel_text
        return self.translated_text

    @property
    def body(self):
        return f"{self.description}\n\n🕒 {self.created_at_formatted}"


def size(text):
    return len(text.encode("utf-16-le")) // 2


def fit(text, budget):
    if size(escape(text)) <= budget:
        return escape(text)
    parts = []
    for char in text:
        escaped = escape(char)
        budget -= size(escaped)
        if budget < 1:
            break
        parts.append(escaped)
    return "".join(parts) + "…"


def content(tweet):
    text = tweet["text"]
    quoted = tweet.get("quoted_tweet")
    if quoted and quoted.get("text"):
        text += "\n\n引用：" + quoted["text"]
    return text


def message_style():
    style = os.getenv("MESSAGE_STYLE", "").strip().lower() or "default"
    if style not in STYLES:
        logging.warning("MESSAGE_STYLE %r 无效，回退到 default", style)
        return "default"
    return style


def notification(tweet, result, tz=DEFAULT_TZ, *, original=None, style=None):
    author = tweet["author"]
    handle = author.get("userName") or ""
    rss = tweet.get("source") == "rss"
    url = tweet.get("url") or ""
    if rss:
        if not url.startswith(("https://", "http://")) or size(escape(url)) > 1000:
            url = ""
    elif not url.startswith(("https://x.com/", "https://twitter.com/")) or size(escape(url)) > 600:
        url = f'https://x.com/{quote(handle[:32], safe="")}/status/{tweet["id"]}'
    date = (datetime.fromtimestamp(timestamp(tweet), tz).strftime("%Y-%m-%d %H:%M %Z")
            if tweet.get("createdAt") else "时间未知")
    return Notification(
        original=content(tweet) if original is None else original, style=style or message_style(),
        author=author.get("name") or handle, handle=handle, importance=result["importance"],
        tag=result["tag"], summary=result["summary"], translation=result["translation"],
        created_at_formatted=date, url=url, source_type="rss" if rss else "x_list",
    )


def card(tweet, result, tz=DEFAULT_TZ):
    return render(notification(tweet, result, tz))


def render(msg):
    title = f"{ICONS[msg.importance]} <b>[{fit(msg.tag, 80)}] {fit(msg.author, 180)}"
    suffix = f" (@{fit(msg.handle, 80)})" if msg.handle else ""
    header = f"{title}{suffix}</b>\n\n"
    if msg.summary != msg.tag:
        header += f'💡 <b>{fit(msg.summary, 250)}</b>\n\n'
    footer = f"\n\n🕒 {msg.created_at_formatted}"
    if msg.url:
        label = "查看原文" if msg.source_type == "rss" else "查看原帖"
        footer += f' · <a href="{escape(msg.url)}">{label}</a>'
    if msg.style == "brief":
        return f"{title}</b>：{fit(msg.brief, 250)}{footer[1:]}"
    budget = 4000 - size(header + footer)
    if not msg.parallel_text:
        return header + fit(msg.translation, budget) + footer

    opening, closing = "\n\n<blockquote>", "</blockquote>"
    budget -= size(opening + closing)
    # Reserve space for both languages when both texts are long.
    reserve = min(size(escape(msg.parallel_text)), budget // 2)
    translation = fit(msg.translation, budget - reserve)
    original = fit(msg.parallel_text, budget - size(translation))
    return header + translation + opening + original + closing + footer


class DeliveryError(RuntimeError):
    """Only locally generated diagnostics, never server text or request URLs."""


def check_http(response):
    if not response.is_success:
        raise DeliveryError(f"HTTP {response.status_code}")


def check_code(response, expected, *fields):
    check_http(response)
    data = response.json()
    codes = [data.get(field) for field in fields]
    # JSON false must not pass as numeric zero.
    numeric = [code for code in codes if type(code) is int]
    if expected not in numeric:
        raise DeliveryError(f"code={numeric[0]}" if numeric else "InvalidResponse")


def send(client, token, chat_id, text):
    response = client.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json=dict(chat_id=chat_id, text=text, parse_mode="HTML",
                  disable_web_page_preview=False),
    )
    check_http(response)
    if response.json().get("ok") is not True:
        raise DeliveryError("Telegram 未确认发送")


def feishu(client, url, secret, msg):
    elements = [{"tag": "markdown", "content": msg.body}]
    if msg.url:
        elements.append({"tag": "action", "actions": [{
            "tag": "button", "text": {"tag": "plain_text", "content": "查看原文"},
            "type": "default", "url": msg.url,
        }]})
    payload = {"msg_type": "interactive", "card": {
        "header": {"template": TEMPLATES[msg.importance],
                   "title": {"tag": "plain_text", "content": msg.title}},
        "elements": elements,
    }}
    if secret:
        stamp = str(int(time.time()))
        key = f"{stamp}\n{secret}".encode()
        signature = hmac.digest(key, b"", hashlib.sha256)
        payload.update(timestamp=stamp, sign=base64.b64encode(signature).decode())
    check_code(client.post(url, json=payload), 0, "code", "StatusCode")


def dingtalk(client, url, secret, msg):
    if secret:
        stamp = int(time.time() * 1000)
        message = f"{stamp}\n{secret}".encode()
        signature = hmac.digest(secret.encode(), message, hashlib.sha256)
        params = urlencode({"timestamp": stamp, "sign": base64.b64encode(signature)})
        parts = urlsplit(url)
        query = f"{parts.query}&{params}" if parts.query else params
        url = parts._replace(query=query).geturl()
    text = f"### {msg.title}\n\n{msg.body}"
    if msg.url:
        text += f"\n\n[查看原文]({msg.url})"
    payload = {"msgtype": "markdown", "markdown": {"title": msg.title, "text": text}}
    check_code(client.post(url, json=payload), 0, "errcode")


def discord(client, url, msg):
    embed = {"title": msg.title[:256], "description": msg.description[:4000],
             "color": COLORS[msg.importance], "footer": {"text": msg.created_at_formatted}}
    if msg.url:
        embed["url"] = msg.url
    response = client.post(url, json={"embeds": [embed]})
    if response.status_code not in (200, 204):
        raise DeliveryError(f"HTTP {response.status_code}")


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def bark(client, url, msg):
    body = msg.brief if msg.style == "brief" else msg.body
    if msg.parallel_text:
        footer = f"\n\n🕒 {msg.created_at_formatted}"
        separator = "\n\n---\n\n"
        translated = msg.translated_text
        budget = 1000 - len(footer + separator)
        translated = shorten(translated, budget - min(len(msg.original), budget // 2))
        body = translated + separator + shorten(msg.original, budget - len(translated)) + footer
    payload = {"title": msg.title, "body": body, "group": "X Radar",
               "level": LEVELS[msg.importance]}
    if msg.url:
        payload["url"] = msg.url
    check_code(client.post(url.rstrip("/"), json=payload), 200, "code")


def custom(client, url, msg):
    payload = {
        "source": msg.source_type, "importance": msg.importance, "tag": msg.tag,
        "author": msg.author, "handle": msg.handle, "summary": msg.summary,
        "translation": msg.translation, "url": msg.url, "published_at": msg.created_at_formatted,
    }
    if msg.style != "default":
        payload.update(style=msg.style, original=msg.original)
    check_http(client.post(url, json=payload))


def channels(client, setting):
    configured = {}
    token, chat_id = setting("TELEGRAM_BOT_TOKEN"), setting("TELEGRAM_CHAT_ID")
    if token and chat_id:
        configured["Telegram"] = lambda msg: send(client, token, chat_id, render(msg))
    if url := setting("FEISHU_WEBHOOK_URL"):
        configured["Feishu"] = partial(feishu, client, url, setting("FEISHU_SECRET"))
    if url := setting("DINGTALK_WEBHOOK_URL"):
        configured["DingTalk"] = partial(dingtalk, client, url, setting("DINGTALK_SECRET"))
    if url := setting("DISCORD_WEBHOOK_URL"):
        configured["Discord"] = partial(discord, client, url)
    if url := setting("BARK_URL"):
        configured["Bark"] = partial(bark, client, url)
    if url := setting("CUSTOM_WEBHOOK_URL"):
        configured["Webhook"] = partial(custom, client, url)
    return configured


def broadcast(configured, msg, *, verbose=False):
    def attempt(sender):
        try:
            sender(msg)
        except DeliveryError as exc:
            return str(exc)
        except Exception as exc:
            return type(exc).__name__
        return None

    if not configured:
        return False
    if len(configured) == 1:
        errors = [attempt(next(iter(configured.values())))]
    else:
        with ThreadPoolExecutor(max_workers=len(configured)) as pool:
            errors = list(pool.map(attempt, configured.values()))
    for name, error in zip(configured, errors):
        if error:
            print(f"{name} 失败 ({error})", file=sys.stderr)
        elif verbose:
            print(f"{name} 已确认发送")
    return None in errors
