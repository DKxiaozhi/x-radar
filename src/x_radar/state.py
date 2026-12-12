import hashlib
import json
from pathlib import Path

PATH = Path("data/state.json")


def load():
    return json.loads(PATH.read_text(encoding="utf8")) if PATH.exists() else {}


def save(state):
    PATH.parent.mkdir(exist_ok=True, parents=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf8")
    tmp.replace(PATH)


def baseline(tweets, now):
    latest = max((int(t["id"]) for t in tweets), default=0)
    return dict(last_seen_id=str(latest), baseline_id=str(latest),
                last_checked_ts=now, sent_ids=[])


def since(record):
    return max(0, record.get("scan_since", record["last_checked_ts"]) - 60)


def unseen(record, tweets):
    # The high-water mark can jump over delayed tweets or unfinished batches.
    floor = int(record.get("baseline_id", 0))
    known = set(record["sent_ids"])
    return [t for t in tweets if int(t["id"]) > floor and t["id"] not in known]


def remember(record, tweet_id):
    record["sent_ids"] = (record["sent_ids"] + [tweet_id])[-500:]
    record["last_seen_id"] = str(max(int(tweet_id), int(record["last_seen_id"])))


def rss_baseline(rows, now):
    return dict(last_checked_ts=now, sent_ids=[row["id"] for row in rows])


def remember_rss(record, tid, current_ids):
    # Keep all entries still in the feed, plus a bounded history of removed ones.
    ids = record["sent_ids"]
    if tid not in ids:
        ids.append(tid)
    record["sent_ids"] = [i for i in ids[:-500] if i in current_ids] + ids[-500:]


def rss_url_hash(url):
    return hashlib.sha256(url.encode()).hexdigest()[:24] if url else None


def search_layout(batches, replies, retweets):
    encoded = json.dumps([batches, replies, retweets]).encode()
    return hashlib.sha256(encoded).hexdigest()


def remember_users(record, ids):
    known = record.setdefault("sent_ids", [])
    known.extend(dict.fromkeys(tid for tid in ids if tid not in known))
