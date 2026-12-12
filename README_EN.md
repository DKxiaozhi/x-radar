[简体中文](README.md) | English

# X Radar

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-16803C)](LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-5_min-2088FF?logo=githubactions&logoColor=white)](.github/workflows/monitor.yml)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20OpenAI%20%7C%20Claude%20%7C%20Compatible-7654D1)

Monitor public X Lists and RSS / Atom feeds via Telegram / Feishu (Lark) / DingTalk / Discord / Bark / Webhook with optional AI translation and summaries.

```mermaid
flowchart LR
    X[X Lists] --> T[TwitterAPI.io] --> D[Deduplication]
    R[RSS / Atom] --> D
    D --> A[Optional AI analysis] --> G[Notifications]
```

## Highlights

- Manage accounts in X Lists without sharing your password or cookies.
- Deduplicate posts by ID across lists and articles by URL across feeds.
- Filter AI summaries by importance and choose a translation language.
- Send in parallel. One successful delivery marks the item as sent. If all fail, it stays pending.
- Check every 5 minutes by default and skip existing items on the first scheduled run.

## Quick start in 3 steps

1. Create a public X List, add members and copy the numeric ID from `x.com/i/lists/<ID>`, or choose an RSS / Atom URL.
2. Fork the repo, enable Actions and configure **Settings → Secrets and variables → Actions** using the table below.
3. Open **Actions → X Radar → Run workflow**, check `send_latest` and look for the latest unseen items in your chosen channels.

## Configuration

Use X Lists, RSS or both. With both enabled, posts and blog articles arrive as separate messages.

| Type | Name | Purpose |
| --- | --- | --- |
| Secret | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`, `BARK_URL`, `CUSTOM_WEBHOOK_URL` | Choose at least one channel across both rows |
| Secret | `FEISHU_WEBHOOK_URL` (`FEISHU_SECRET`), `DINGTALK_WEBHOOK_URL` (`DINGTALK_SECRET`) | Signing secrets in parentheses are optional |
| Secret | `TWITTERAPI_IO_KEY` | X only. API key from [TwitterAPI.io](https://twitterapi.io/) |
| Secret | `X_LIST_IDS` | X only. Comma-separated list IDs |
| Variable | `RSS_FEED_URLS` | Comma-separated RSS / Atom URLs |
| Secret | `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LLM_API_KEY` | Choose one model key or leave all blank to forward originals |
| Variable | `LLM_PROVIDER` | Defaults to `auto`. Set `none` to disable AI |
| Variable | `LLM_BASE_URL`, `LLM_MODEL` | Use with `LLM_API_KEY` for DeepSeek, OpenRouter and similar APIs |
| Variable | `TARGET_LANGUAGE` | Translation language, default `简体中文` (Simplified Chinese) |
| Variable | `MIN_IMPORTANCE` | AI threshold, default `low`. Also accepts `medium` or `high` |
| Variable | `POLL_INTERVAL_MINUTES` | Minimum minutes between checks per source, default `0` (off) |
| Variable | `QUIET_HOURS`, `DISPLAY_TIMEZONE` | Example `23:30-08:00`, default zone `Asia/Shanghai` |
| Variable | `MESSAGE_STYLE` | `default` (standard) / `brief` / `bilingual` |

> GitHub Actions is free on standard hosted runners for public repos. Keep Secrets private.

## Local testing

Fill in `.env` using the [template](.env.example). Skip X or AI checks if unused. `test-notify` sends a test to every channel. The last command sends updates and saves progress.

```bash
uv sync
uv run x-radar test-x && uv run x-radar test-llm
uv run x-radar test-notify
uv run x-radar run --send-latest
```

[MIT License](LICENSE)
