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


def prepare_users(records, start):
    """Upgrade old records before List polling builds its shared dedup set."""
    legacy = {}
    if "users" not in records:
        legacy = {k: records.pop(k) for k in list(records) if k.startswith("user:")}
        record = records["users"] = dict(sent_ids=[], sent_ts={}, first_seen={})
        if legacy:
            times = [old.get(field) for old in legacy.values()
                     for field in ("scan_since", "last_checked_ts")]
            migrated = min((t for t in times if isinstance(t, int) and t > 0), default=start)
            record["last_checked_ts"] = migrated
            sent = record["sent_ts"]
            for key, old in legacy.items():
                checked = old.get("last_checked_ts")
                if not isinstance(checked, int) or checked <= 0:
                    checked = migrated
                record["first_seen"][key.removeprefix("user:")] = checked
                for tid in old.get("sent_ids", []):
                    sent[tid] = max(checked, sent.get(tid, 0))
            record["sent_ids"] = list(record["sent_ts"])

    record = records["users"]
    # Old aggregate records have no publication dates. Protect them for this scan.
    sent = record.setdefault("sent_ts", {})
    for tid in record.setdefault("sent_ids", []):
        sent.setdefault(tid, start)
    return bool(legacy)


def remember_users(record, timestamps):
    sent = record["sent_ts"]
    for tid, ts in timestamps.items():
        if tid not in sent:
            record["sent_ids"].append(tid)
        sent[tid] = ts


def prune_users(record, min_active_since):
    sent = record["sent_ts"]
    excess = len(sent) - 1000
    if excess <= 0:
        return
    cutoff = min_active_since - 300
    expired = (tid for tid in record["sent_ids"] if sent[tid] < cutoff)
    for tid in sorted(expired, key=sent.get)[:excess]:
        del sent[tid]
    record["sent_ids"] = [tid for tid in record["sent_ids"] if tid in sent]
