from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

URL = "https://api.twitterapi.io/twitter/list/tweets"
SEARCH_URL = "https://api.twitterapi.io/twitter/tweet/advanced_search"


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


def search_query(batch, since=None, replies=False, retweets=False):
    terms = " OR ".join(f"from:{name}" for name in batch)
    query = f"({terms})" if len(batch) > 1 else terms
    if since is not None:
        date = datetime.fromtimestamp(since, timezone.utc)
        query += f" since:{date:%Y-%m-%d_%H:%M:%S_UTC}"
    if not replies:
        query += " -filter:replies"
    if not retweets:
        query += " -filter:retweets"
    return query


def search_batches(usernames, replies=False, retweets=False, max_length=512):
    # Reserve the exact incremental suffix even on the first, undated poll.
    limit = min(max_length, 512)
    batches = []
    batch = []
    for name in usernames:
        if len(search_query(batch + [name], 0, replies, retweets)) > limit:
            if not batch or len(search_query([name], 0, replies, retweets)) > limit:
                raise ValueError("搜索条件过长")
            batches.append(batch)
            batch = []
        batch.append(name)
    if batch:
        batches.append(batch)
    return batches


def fetch_search(client: httpx.Client, key, batch, since=None, replies=False,
                 retweets=False, cursor=None, pages=3):
    query = search_query(batch, since, replies, retweets)
    if len(query) > 512:
        raise ValueError("搜索条件过长")
    params = {"query": query, "queryType": "Latest"}
    return _pages(client, key, SEARCH_URL, params, cursor, pages)


def fetch(client: httpx.Client, key, list_id, since=None, replies=False,
          cursor=None, pages=3):
    params = {"listId": list_id, "includeReplies": str(replies).lower()}
    if since is not None:
        params["sinceTime"] = since
    return _pages(client, key, URL, params, cursor, pages)


def _pages(client, key, url, params, cursor, pages):
    items = {}
    visited = set()
    for _ in range(pages):
        if cursor:
            params["cursor"] = cursor
            visited.add(cursor)
        result = client.get(url, headers={"X-API-Key": key}, params=params)
        result.raise_for_status()
        data = result.json()
        if not isinstance(data, dict) or data.get("status") == "error":
            raise ValueError("TwitterAPI.io 返回错误")
        tweets = data.get("tweets")
        if url == SEARCH_URL:
            if not isinstance(tweets, list) and isinstance(data.get("data"), dict):
                tweets = data["data"].get("tweets")
        elif data.get("status") != "success":
            raise ValueError("TwitterAPI.io 返回错误")
        if not isinstance(tweets, list):
            raise ValueError("TwitterAPI.io 返回错误")
        for tweet in tweets:
            key_id = str(tweet["id"])
            if not key_id.isascii() or not key_id.isdigit():
                raise ValueError("推文 ID 异常")
            tweet["id"] = key_id
            items[key_id] = tweet
        if not data.get("has_next_page"):
            cursor = None
            break
        cursor = data.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in visited:
            raise ValueError("分页游标异常")
    return sorted(items.values(), key=lambda t: int(t["id"])), cursor
