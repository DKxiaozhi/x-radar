from datetime import datetime
from email.utils import parsedate_to_datetime

import httpx

URL = "https://api.twitterapi.io/twitter/list/tweets"
USER_URL = "https://api.twitterapi.io/twitter/user/last_tweets"


def timestamp(tweet):
    value = tweet["createdAt"]
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        date = parsedate_to_datetime(value)
    return int(date.timestamp())


def eligible(tweet, replies, retweets):
    if not replies and tweet.get("isReply"):
        return False
    return retweets or not (
        tweet["text"].lstrip().startswith("RT @")
        or isinstance(tweet.get("retweeted_tweet"), dict)
    )


def fetch(client: httpx.Client, key, list_id, since=None, replies=False,
          cursor=None, pages=3, username=None, floor=None):
    params = {"listId": list_id, "includeReplies": str(replies).lower()}
    if username:
        params = {"userName": username, "includeReplies": str(replies).lower()}
    elif since is not None:
        params["sinceTime"] = since
    items = {}
    visited = set()
    for _ in range(pages):
        if cursor:
            params["cursor"] = cursor
            visited.add(cursor)
        result = client.get(USER_URL if username else URL, headers={"X-API-Key": key}, params=params)
        result.raise_for_status()
        data = result.json()
        payload = data.get("data", data) if username else data
        tweets = payload.get("tweets") if isinstance(payload, dict) else None
        if data.get("status") != "success" or not isinstance(tweets, list):
            raise ValueError("TwitterAPI.io 返回错误")
        for tweet in tweets:
            key_id = str(tweet["id"])
            if not key_id.isascii() or not key_id.isdigit():
                raise ValueError("推文 ID 异常")
            tweet["id"] = key_id
            items[key_id] = tweet
        # User timelines are newest first and have no sinceTime parameter.
        reached = floor is not None and any(int(t["id"]) <= floor for t in tweets)
        if reached or not data.get("has_next_page"):
            cursor = None
            break
        cursor = data.get("next_cursor")
        if not cursor or cursor in visited:
            raise ValueError("分页游标异常")
    return sorted(items.values(), key=lambda t: int(t["id"])), cursor
