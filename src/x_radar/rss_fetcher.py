import hashlib
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

ATOM = "{http://www.w3.org/2005/Atom}"


def source_key(url):
    return "rss:" + hashlib.sha256(url.encode()).hexdigest()[:12]


def clean(value):
    plain = re.sub(r"</?[a-zA-Z][^>]*>", " ", value)
    return " ".join(html.unescape(plain).split())


def date_utc(value):
    try:
        try:
            date = datetime.fromisoformat(value)
        except ValueError:
            date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def parse(data, base_url=""):
    root = ET.fromstring(data)
    atom = root.tag in ("feed", ATOM + "feed")
    ns = ATOM if root.tag == ATOM + "feed" else ""
    feed = root if atom else root.find("channel")
    if feed is None:
        raise ValueError("无法识别 RSS / Atom")

    def field(node, *names):
        for name in names:
            child = node.find(name)
            if child is not None:
                value = " ".join(child.itertext()).strip()
                if value:
                    return value
        return ""

    name = clean(field(feed, ns + "title")) or urlsplit(base_url).hostname or "RSS"
    rows = {}
    for item in feed.findall(ns + "entry" if atom else "item"):
        title = clean(field(item, ns + "title"))
        if atom:
            link = next((e.get("href") for e in item.findall(ns + "link")
                         if e.get("rel", "alternate") == "alternate" and e.get("href")), "")
            author = field(item, ns + "author/" + ns + "name")
            body = field(item, ns + "summary", ns + "content")
            date = field(item, ns + "published", ns + "updated")
            guid = field(item, ns + "id")
        else:
            guid = field(item, "guid")
            link = field(item, "link") or (guid if guid.startswith(("http://", "https://")) else "")
            author = field(item, "author", "{http://purl.org/dc/elements/1.1/}creator")
            body = field(item, "description", "{http://purl.org/rss/1.0/modules/content/}encoded")
            date = field(item, "pubDate", "{http://purl.org/dc/elements/1.1/}date")
        body = clean(body)
        text = "\n".join(dict.fromkeys(filter(None, (title, body))))[:1500]
        if not text:
            continue
        url = urljoin(base_url, link) if link else ""
        identity = guid or url or text
        tid = "rss:" + hashlib.sha256(identity.encode()).hexdigest()[:24]
        rows[tid] = dict(id=tid, source="rss", title=title or text[:120], text=text,
                         author=dict(name=clean(author) or name, userName=""),
                         url=url, createdAt=date_utc(date))
    # Feeds usually put newest first. Preserve that order for tied or missing dates.
    return sorted(reversed(rows.values()), key=lambda row: row["createdAt"] or "")


def fetch(http, url):
    response = http.get(url, headers={"User-Agent": "X-Radar/0.1"},
                        follow_redirects=True, timeout=20)
    response.raise_for_status()
    return parse(response.content, str(response.url))
