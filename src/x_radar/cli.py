import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from dotenv import load_dotenv

from . import fetcher, notifier, rss_fetcher, state, translator
from .notifier import content


def setting(name, default=""):
    return os.getenv(name, "").strip() or default


def required(name):
    value = setting(name)
    if not value:
        raise SystemExit(f"缺少配置 {name}")
    return value


def flag(name):
    value = setting(name, "false").lower()
    if value not in ("true", "false"):
        raise SystemExit(f"{name} 只能为 true 或 false")
    return value == "true"


def display_timezone():
    name = setting("DISPLAY_TIMEZONE", "Asia/Shanghai")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        logging.warning("DISPLAY_TIMEZONE %r 不可用，回退到 UTC+8", name)
        return timezone(timedelta(hours=8), "UTC+8")


def quiet_now(hours, now):
    if not hours:
        return False
    clock = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    if not re.fullmatch(f"{clock}-{clock}", hours):
        raise SystemExit("QUIET_HOURS 应为 HH:MM-HH:MM")
    start, end = hours.split("-")
    current = now.strftime("%H:%M")
    if start > end:
        return current >= start or current < end
    return start <= current < end


def process_post(args, tweet, translate, deliver, minimum, tz, private):
    original = content(tweet)
    result = translate(original)
    if not result["fallback"] and translator.LEVELS.index(result["importance"]) < minimum:
        return True
    message = notifier.notification(tweet, result, tz, original=original, style=args.style)
    if args.dry_run:
        if not private:
            print(notifier.render(message))
        return True
    return deliver(message)


def report_failure(label, exc):
    # HTTP errors may contain credentials or the full search query.
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
    print(f"{label} 失败 ({type(exc).__name__} {status})", file=sys.stderr)


MAX_SEARCH_LOOKBACK = 6 * 3600


def search_timestamp(tweet, start):
    return fetcher.timestamp(tweet) if tweet.get("createdAt") else start


def monitor_users(args, http, records, users, translate, deliver, minimum, seen, interval, tz):
    start = int(time.time())
    record = records["users"]
    first = "last_checked_ts" not in record
    first_seen = record.setdefault("first_seen", {})
    for name in users:
        first_seen.setdefault(state.rss_url_hash(name.lower()), start)

    check = args.command == "test-x"
    replies, retweets = flag("INCLUDE_REPLIES"), flag("INCLUDE_RETWEETS")
    batches = fetcher.search_batches(users, replies, retweets)
    layout = state.search_layout(batches, replies, retweets)
    if record.get("layout") != layout:
        record.update(layout=layout, failures={})
        record.pop("cursors", None)
        record.pop("cursor_windows", None)
    failures = record.setdefault("failures", {})
    previous_failures = failures.copy()
    anchor = record.get("scan_since") or record.get("last_checked_ts", start)
    if start - anchor > MAX_SEARCH_LOOKBACK:
        skipped_hours = max(1, round((start - anchor - MAX_SEARCH_LOOKBACK) / 3600))
        print(f"User search 跳过了 {skipped_hours} 小时")
        anchor = record["scan_since"] = start - MAX_SEARCH_LOOKBACK
        record.pop("cursors", None)
        record.pop("cursor_windows", None)
    since = None if first or check else max(0, anchor - 300)
    cursors = dict(record.get("cursors", {}))
    windows = dict(record.get("cursor_windows", {}))
    incomplete = failed = False
    baseline = {}
    floor = int(record.get("baseline_id", -1))
    latest = None

    def fail(idx, exc):
        report_failure(f"User batch #{idx}", exc)
        count = previous_failures.get(idx, {}).get("count", 0) + 1
        backoff = min(3600, 300 * 2 ** min(count - 1, 4))
        failures[idx] = dict(count=count, retry_after=start + backoff)

    def persist():
        if not args.dry_run and not check:
            state.save(records)

    if interval and not first and start - record["last_checked_ts"] < interval:
        persist()
        return False

    def send(tweet):
        ts = search_timestamp(tweet, start)
        if not process_post(args, tweet, translate, deliver, minimum, tz, private=True):
            raise notifier.DeliveryError("所有推送渠道均失败")
        seen.add(tweet["id"])
        if not first:
            state.remember_users(record, {tweet["id"]: ts})
            if record.get("retry_id") == tweet["id"]:
                record.pop("retry_id")
            persist()

    for index, batch in enumerate(batches, 1):
        label = f"User batch #{index}"
        idx = str(index)
        retry_after = failures.get(idx, {}).get("retry_after", 0)
        if start < retry_after and not (check or args.send_latest or args.dry_run):
            print(f"{label} 退避中，跳过")
            incomplete = True
            continue
        try:
            resume = None if first or check or args.send_latest else cursors.get(idx)
            query_since, started = windows[idx] if resume else (since, start)
            rows, cursor = fetcher.fetch_search(
                http, setting("TWITTERAPI_IO_KEY"), batch, since=query_since,
                replies=replies, retweets=retweets, pages=1 if first or check else 3,
                cursor=resume,
            )
            # A long pagination gap can put new arrivals outside the next overlap.
            # Catch up before closing the scan, keeping each cursor with its query.
            if resume and not cursor and start - started > 300:
                query_since, started = max(0, started - 300), start
                recent, cursor = fetcher.fetch_search(
                    http, setting("TWITTERAPI_IO_KEY"), batch, since=query_since,
                    replies=replies, retweets=retweets, pages=3,
                )
                rows = rows + recent
            if check:
                print(f"{label} 本页共 {len(rows)} 条")
                continue
            if first:
                baseline.update((t["id"], search_timestamp(t, start)) for t in rows)
            if args.send_latest:
                for tweet in rows:
                    if (tweet["id"] not in seen and int(tweet["id"]) > floor
                            and fetcher.eligible(tweet, replies, retweets)):
                        if latest is None or int(tweet["id"]) > int(latest["id"]):
                            latest = tweet
                            latest_idx = idx
            elif not first:
                count = 0
                for tweet in rows:
                    if tweet["id"] in seen or not fetcher.eligible(tweet, replies, retweets):
                        continue
                    if int(tweet["id"]) <= floor:
                        continue
                    handle = (tweet.get("author") or {}).get("userName", "").lower()
                    joined = first_seen.get(state.rss_url_hash(handle))
                    if (joined is not None and tweet.get("createdAt")
                            and tweet["id"] != record.get("retry_id")
                            and fetcher.timestamp(tweet) < joined):
                        continue
                    if count >= args.max_per_list:
                        incomplete = True
                        break  # Replay this page, skipping IDs already persisted.
                    send(tweet)
                    count += 1
                else:
                    if cursor:
                        cursors[idx] = cursor
                        windows[idx] = (query_since, started)
                    else:
                        cursors.pop(idx, None)
                        windows.pop(idx, None)
            failures.pop(idx, None)
            print(f"{label} 检查完成")
        except Exception as exc:
            fail(idx, exc)
            failed = True

    if check:
        return failed
    if first and (failed or incomplete):
        persist()  # Retain backoff without committing a partial baseline.
        return failed
    if latest and not failed:
        try:
            send(latest)
        except Exception as exc:
            fail(latest_idx, exc)
            failed = True
    if first:
        if baseline:
            record["baseline_id"] = str(max(map(int, baseline)))
        if failed:
            tid = record["retry_id"] = latest["id"]
            record["baseline_id"] = str(int(tid) - 1)
            anchor = max(start - MAX_SEARCH_LOOKBACK, min(start, baseline.pop(tid)))
        state.remember_users(record, {tid: baseline[tid] for tid in sorted(baseline, key=int)})
        record["last_checked_ts"] = start
    elif args.send_latest:
        if failed:
            record["scan_since"] = anchor
        persist()
        return failed  # Leave all other posts for the next regular poll.

    if cursors:
        record.update(cursors=cursors, cursor_windows=windows)
    else:
        record.pop("cursors", None)
        record.pop("cursor_windows", None)
    if failed or incomplete or cursors:
        record["scan_since"] = anchor
    else:
        record["last_checked_ts"] = start
        record.pop("scan_since", None)
    state.prune_users(record, record.get("scan_since", start))
    persist()
    return failed


def monitor(args, http, records, key, translate, deliver, minimum, seen, interval, tz, url=None,
            private=False):
    start = int(time.time())
    record = records.get(key)
    if interval and record and start - record["last_checked_ts"] < interval:
        return
    first = record is None
    check = args.command == "test-x"
    if url:
        rows = rss_fetcher.fetch(http, url)
        cursor = None
        current_ids = {row["id"] for row in rows}
    else:
        replies, retweets = flag("INCLUDE_REPLIES"), flag("INCLUDE_RETWEETS")
        rows, cursor = fetcher.fetch(
            http, setting("TWITTERAPI_IO_KEY"), key,
            since=None if first or check else state.since(record),
            replies=replies, cursor=None if first or check else record.get("cursor"),
            pages=1 if first or check else 3,
        )
    if check:
        for row in ([] if private else rows[-3:][::-1]):
            print(f'@{row["author"]["userName"]} {content(row)}')
        print(f"本页共 {len(rows)} 条")
        return

    def allowed(t):
        return bool(url) or fetcher.eligible(t, replies, retweets)

    if first:
        record = state.rss_baseline(rows, start) if url else state.baseline(rows, start)
        pending = [t for t in rows if allowed(t)][-1:] if args.send_latest else []
        cursor = None
    else:
        if url:
            known_ids = set(record["sent_ids"])
            pending = [row for row in rows if row["id"] not in known_ids]
        else:
            pending = state.unseen(record, rows)
        if args.send_latest:
            pending = [t for t in pending if allowed(t)][-1:]
        elif not interval and not pending and not cursor and "cursor" not in record:
            return

    def persist():
        if not args.dry_run:
            records[key] = record
            state.save(records)

    # Keep the original fetch window while throttling unfinished batches.
    if interval and not first and not url:
        record = record.copy()
        record.setdefault("scan_since", record["last_checked_ts"])
        record.setdefault("scan_started", start)
        record["last_checked_ts"] = start

    count = 0
    for tweet in pending:
        tid = tweet["id"]
        identity = state.rss_url_hash(tweet["url"]) if url else tid
        if allowed(tweet) and identity not in seen:
            if count >= args.max_per_list:
                return  # Keep the old time window until this page is drained.
            if not process_post(args, tweet, translate, deliver, minimum, tz, private):
                # A fresh baseline would otherwise hide this failed --send-latest item.
                if first:
                    if url:
                        record["sent_ids"].remove(tid)
                    else:
                        record["baseline_id"] = str(int(tid) - 1)
                        record["last_seen_id"] = record["baseline_id"]
                        if tweet.get("createdAt"):
                            record["scan_since"] = min(start, fetcher.timestamp(tweet))
                    persist()
                raise notifier.DeliveryError("所有推送渠道均失败")
            count += 1
            if identity:
                seen.add(identity)
        if url:
            state.remember_rss(record, tid, current_ids)
            if identity:
                record["url_hashes"] = (record.get("url_hashes", []) + [identity])[-500:]
            record["last_checked_ts"] = start
        else:
            state.remember(record, tid)
        persist()

    if not first and args.send_latest:
        return  # Leave other new posts for regular polling.
    if cursor:
        record["cursor"] = cursor
        record.setdefault("scan_started", start)
    else:
        # Advance only after all pages and deliveries have completed.
        record.pop("cursor", None)
        scan_start = record.pop("scan_started", start)
        record.pop("scan_since", None)
        record["last_checked_ts"] = start if interval else scan_start
        if interval and scan_start < start:
            record["scan_since"] = scan_start
    persist()


def configured_sources(args):
    ids = list(dict.fromkeys(setting("X_LIST_IDS").replace(",", " ").split()))
    users = []
    for value in setting("X_USERNAMES").split(","):
        name = value.strip().removeprefix("@").lower()
        if name:
            if not re.fullmatch(r"[a-z0-9_]{1,15}", name):
                raise SystemExit("X_USERNAMES 格式错误")
            users.append(name)
    feeds = {} if args.command == "test-x" else {
        rss_fetcher.source_key(url): url for url in feed_urls()
    }
    if not ids and not users and not feeds:
        raise SystemExit("请至少配置 X_USERNAMES、X_LIST_IDS 或 RSS_FEED_URLS" if args.command == "run"
                         else "缺少配置 X_USERNAMES 或 X_LIST_IDS")
    if not all(i.isascii() and i.isdigit() for i in ids):
        raise SystemExit("X_LIST_IDS 应为逗号分隔的数字 ID")
    if ids or users:
        required("TWITTERAPI_IO_KEY")
    return ids, list(dict.fromkeys(users)), feeds


def execute(args, http, config, sources=None):

    def translate(text):
        return translator.analyze(config, http, text)

    def deliver(message):
        return notifier.broadcast(channels, message)

    if args.command == "test-telegram":
        notifier.send(http, required("TELEGRAM_BOT_TOKEN"), required("TELEGRAM_CHAT_ID"),
                      "✅ <b>X 监控测试</b> 中文推送正常。")
        print("Telegram 已确认发送")
        return 0
    if args.command in ("test-llm", "test-gemini"):
        print(f"provider={config.provider} model={config.model} base_url={urlsplit(config.base_url).hostname or ''}")
        result = translate("We've released a faster reasoning model with half the API cost.")
        print(json.dumps(result, ensure_ascii=False))
        return int(result["fallback"])

    if args.command == "test-notify" or (args.command == "run" and not args.dry_run):
        channels = notifier.channels(http, setting)
        if not channels:
            raise SystemExit("请至少配置一个推送渠道（Telegram 需同时配置 "
                             "TELEGRAM_BOT_TOKEN 和 TELEGRAM_CHAT_ID）")
        if args.command == "test-notify":
            message = notifier.Notification(
                author="X Radar", handle="", importance="medium", tag="推送测试",
                summary="中文推送正常。", translation="✅ 这是一条来自 X Radar 的测试消息。",
                created_at_formatted=datetime.now(display_timezone()).strftime("%Y-%m-%d %H:%M %Z"),
                url="", source_type="x_list", style=args.style,
                original="✅ This is a test message from X Radar.",
            )
            return int(not notifier.broadcast(channels, message, verbose=True))

    ids, users, feeds = sources
    interval = 0
    tz = display_timezone() if args.command == "run" else None
    if args.command == "run" and not (args.send_latest or args.dry_run):
        if quiet_now(setting("QUIET_HOURS"), datetime.fromtimestamp(time.time(), tz)):
            return 0
        minutes = setting("POLL_INTERVAL_MINUTES", "0")
        if not minutes.isdecimal():
            raise SystemExit("POLL_INTERVAL_MINUTES 应为非负整数")
        interval = int(minutes) * 60

    threshold = setting("MIN_IMPORTANCE", "low").lower()
    if threshold not in translator.LEVELS:
        raise SystemExit("MIN_IMPORTANCE 应为 low、medium 或 high")
    if config.provider == "none":
        threshold = "low"
    records = {}
    if args.command == "run":
        records = state.load()
    migrated = users and state.prepare_users(records, int(time.time()))
    x_keys = ids + (["users"] if users else [])
    seen = {tid for key in x_keys for tid in records.get(key, {}).get("sent_ids", [])}
    rss_seen = {h for key in feeds for h in records.get(key, {}).get("url_hashes", [])}
    failed = False
    minimum = translator.LEVELS.index(threshold)
    for kind, keys in (("List", ids), ("RSS", feeds)):
        for index, key in enumerate(keys, 1):
            label = f"{kind} #{index}"
            url = feeds.get(key)
            try:
                monitor(args, http, records, key, translate, deliver, minimum,
                        rss_seen if url else seen, interval, tz, url, private=bool(users))
                print(f"{label} 检查完成")
            except Exception as exc:
                report_failure(label, exc)
                failed = True
    if users:
        failed |= monitor_users(args, http, records, users, translate, deliver,
                                minimum, seen, 0 if migrated else interval, tz)
    return int(failed)


def feed_urls():
    return list(dict.fromkeys(u.strip() for u in setting("RSS_FEED_URLS").split(",") if u.strip()))


def preview_rss(url):
    urls = [url] if url else feed_urls()
    if not urls:
        raise SystemExit("请配置 RSS_FEED_URLS 或提供 --url")
    failed = False
    with httpx.Client(timeout=20) as http:
        for index, feed in enumerate(urls, 1):
            try:
                rows = rss_fetcher.fetch(http, feed)
                print(f"RSS #{index} 共 {len(rows)} 条")
                for row in reversed(rows[-3:]):
                    print(row["title"], row["createdAt"] or "时间未知", row["url"])
            except Exception as exc:
                print(f"RSS #{index} 失败 ({type(exc).__name__})", file=sys.stderr)
                failed = True
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="x-radar", description="X 用户、X List 和 RSS / Atom 推送")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="增量检查各数据源")
    run.add_argument("--dry-run", action="store_true", help="只预览，不推送、不写状态")
    run.add_argument("--send-latest", action="store_true", help="仅检查最新一条未处理的可推送帖")
    run.add_argument("--max-per-list", type=int, default=60, help="每个源本轮最多分析条数")
    notify = commands.add_parser("test-notify", help="测试 notify")
    for command in (run, notify):
        command.add_argument("--style", type=str.lower, choices=notifier.STYLES,
                             help="覆盖 MESSAGE_STYLE")
    for service in ("telegram", "llm", "gemini", "x"):
        commands.add_parser("test-" + service, help="测试 " + service)
    rss = commands.add_parser("test-rss", help="预览 RSS / Atom 最新三条")
    rss.add_argument("--url", help="临时测试单个订阅地址")
    args = parser.parse_args(argv)
    if getattr(args, "max_per_list", 1) < 1:
        parser.error("--max-per-list 必须大于零")
    load_dotenv(".env")
    if args.command in ("run", "test-notify") and not args.style:
        args.style = notifier.message_style()
    try:
        if args.command == "test-rss":
            return preview_rss(args.url)
        sources = configured_sources(args) if args.command in ("run", "test-x") else None
        config = None if args.command in ("test-notify", "test-telegram") else translator.resolve()
        if args.command in ("test-llm", "test-gemini") and config.provider in ("gemini", "none"):
            return execute(args, None, config)
        with httpx.Client(timeout=25) as http:
            return execute(args, http, config, sources)
    except Exception as exc:
        print(f"执行失败 ({type(exc).__name__})", file=sys.stderr)
        return 1
