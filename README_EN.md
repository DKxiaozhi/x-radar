[简体中文](README.md) | English

# X Radar

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-16803C)](LICENSE)
[![Cloudflare Worker](https://img.shields.io/badge/Cloudflare_Worker-5_min-F38020?logo=cloudflare&logoColor=white)](cloudflare-worker/README.md)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20OpenAI%20%7C%20Claude%20%7C%20Compatible-7654D1)

Monitor X accounts, public lists and RSS / Atom feeds via Telegram / Feishu (Lark) / DingTalk / Discord / Bark / Webhook with optional AI translation and summaries.

```mermaid
flowchart LR
    X[X Accounts / Lists] --> T[TwitterAPI.io] --> D[Deduplication]
    R[RSS / Atom] --> D
    D --> A[Optional AI analysis] --> G[Notifications]
```

## Highlights

- Monitor accounts without following them on X or sharing passwords or cookies.
- Deduplicate posts by ID across accounts and lists and articles by URL across feeds.
- Filter AI summaries by importance and choose a translation language.
- Send in parallel. One successful delivery marks the item as sent. If all fail, it stays pending.
- Check every 5 minutes by default and skip existing items on the first run.

## Quick start in 4 steps

1. Set the `X_USERNAMES` Secret (recommended), e.g. `@NASA, OpenAI`. Anyone can see public list members, and X may notify people you add. Use usernames for privacy.
2. Fork the repo, enable Actions and configure **Settings → Secrets and variables → Actions** using the table below.
3. Deploy the trigger using the [Cloudflare Worker setup guide](cloudflare-worker/README.md) and configure a GitHub fine-grained PAT.
4. Open **Actions → X Radar → Run workflow**, check `send_latest` and look for the latest unseen items in your chosen channels.

## Configuration

Mix accounts, lists and RSS as needed. `X_USERNAMES` searches in batches with one shared checkpoint and a five-minute overlap. For many low-volume accounts, estimated savings can reach 99.5% depending on batch count, post volume and pagination. Upgrading from earlier `X_USERNAMES` state rebuilds the baseline once.

Search indexing has slight latency and may rarely miss a post. Progress older than 6 hours or twice the check interval rebuilds the baseline.

| Type | Name | Purpose |
| --- | --- | --- |
| Secret | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`, `BARK_URL`, `CUSTOM_WEBHOOK_URL` | Choose at least one channel across both rows |
| Secret | `FEISHU_WEBHOOK_URL` (`FEISHU_SECRET`), `DINGTALK_WEBHOOK_URL` (`DINGTALK_SECRET`) | Signing secrets in parentheses are optional |
| Secret | `TWITTERAPI_IO_KEY` | X only. API key from [TwitterAPI.io](https://twitterapi.io/) |
| Secret | `X_USERNAMES` | Comma-separated handles, optional @. Spaces trimmed, duplicates ignored regardless of case |
| Secret | `X_LIST_IDS` | Optional public list IDs from `x.com/i/lists/<ID>`, separated by commas |
| Variable | `RSS_FEED_URLS` | Comma-separated RSS / Atom URLs |
| Secret | `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LLM_API_KEY` | Choose one model key or leave all blank to forward originals |
| Variable | `LLM_PROVIDER` | Defaults to `auto`. Set `none` to disable AI |
| Variable | `LLM_BASE_URL`, `LLM_MODEL` | Use with `LLM_API_KEY` for DeepSeek, OpenRouter and similar APIs |
| Variable | `TARGET_LANGUAGE` | Translation language, default `简体中文` (Simplified Chinese) |
| Variable | `MIN_IMPORTANCE` | AI threshold, default `low`. Also accepts `medium` or `high` |
| Variable | `POLL_INTERVAL_MINUTES` | Minimum minutes between checks per source, default `0` (off) |
| Variable | `TWITTERAPI_MIN_INTERVAL_SECONDS` | Minimum seconds between TwitterAPI.io requests, default `5` |
| Variable | `QUIET_HOURS`, `DISPLAY_TIMEZONE` | Example `23:30-08:00`, default zone `Asia/Shanghai` |
| Variable | `MESSAGE_STYLE` | `default` (standard) / `brief` / `bilingual` |

> Actions caches progress outside Git and encrypts it when an X API key is set. After cache loss or key rotation, scheduled runs rebuild the baseline without sending old posts. Public repo logs are visible to everyone. X sources appear by number only.
>
> The only scheduled trigger is the [Cloudflare Worker, running every 5 minutes](cloudflare-worker/README.md). When the GitHub fine-grained PAT expires, the Worker stops triggering; generate a new token and update `GITHUB_PAT` in Cloudflare.

## Local testing

Fill in `.env` using the [template](.env.example). Skip X or AI checks if unused. `test-notify` sends a test to every channel. The last command sends updates and saves progress.

```bash
uv sync
uv run x-radar test-x && uv run x-radar test-llm
uv run x-radar test-notify
uv run x-radar run --send-latest
```

[MIT License](LICENSE)
