简体中文 | [English](README_EN.md)

# X Radar

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-16803C)](LICENSE)
[![Cloudflare Worker](https://img.shields.io/badge/Cloudflare_Worker-5_min-F38020?logo=cloudflare&logoColor=white)](cloudflare-worker/README.md)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20OpenAI%20%7C%20Claude%20%7C%20Compatible-7654D1)

监控 X 账号、公开列表和 RSS / Atom，通过 Telegram / 飞书 / 钉钉 / Discord / Bark / Webhook 并行推送原文或 AI 译文与摘要。

```mermaid
flowchart LR
    X[X Accounts / Lists] --> T[TwitterAPI.io] --> D[去重]
    R[RSS / Atom] --> D
    D --> A[可选 AI 分析] --> G[多渠道推送]
```

## 核心亮点

- 按用户名监控，无需在 X 上关注、建列表或提供密码和 Cookie。
- 跨账号和列表按推文 ID 去重，跨订阅源按文章 URL 去重。
- 按重要度筛选 AI 摘要，支持自定义译文语言。
- 多渠道并行发送，任一成功即记为已送达，全部失败时保留进度以便重试。
- 默认每 5 分钟检查一次，首次运行跳过历史内容。

## 快速开始（4 步）

1. 推荐用 Secret `X_USERNAMES`，例如 `@NASA, OpenAI`。公开列表成员任何人可见，被加入者可能收到通知，介意请用用户名。
2. Fork 仓库，启用 Actions，在 **Settings → Secrets and variables → Actions** 按下表配置。
3. 按 [Cloudflare Worker 配置说明](cloudflare-worker/README.md) 部署触发器，并设置 GitHub fine-grained PAT。
4. 打开 **Actions → X Radar → Run workflow**，勾选 `send_latest`，在所选渠道查看最新未处理内容。

## 配置一览

账号、列表和 RSS 可混用。`X_USERNAMES` 按批增量搜索，共用检查时间，回查最近 5 分钟。多账号低发帖量时费用预计可降低约 99.5%，实际节省取决于批次数、推文量和翻页次数。从旧版 `X_USERNAMES` 升级后，首次运行会重建一次基线。

搜索接口存在轻微索引延迟，极少数推文可能漏收；进度落后超过 6 小时或两倍检查间隔时会自动重建基线。

| 类型 | 名称 | 用途 |
| --- | --- | --- |
| Secret | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`, `BARK_URL`, `CUSTOM_WEBHOOK_URL` | 两行推送渠道至少选一个，可多选 |
| Secret | `FEISHU_WEBHOOK_URL` (`FEISHU_SECRET`), `DINGTALK_WEBHOOK_URL` (`DINGTALK_SECRET`) | 括号内为可选签名密钥 |
| Secret | `TWITTERAPI_IO_KEY` | 仅 X 需要，[TwitterAPI.io](https://twitterapi.io/) 密钥 |
| Secret | `X_USERNAMES` | 英文逗号分隔，@ 可省略，忽略首尾空格，去重不区分大小写 |
| Secret | `X_LIST_IDS` | 可选，取公开列表 `x.com/i/lists/<ID>` 末尾数字，多个用英文逗号分隔 |
| Variable | `RSS_FEED_URLS` | 多个 RSS / Atom 地址用英文逗号分隔 |
| Secret | `GEMINI_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`LLM_API_KEY` | 模型密钥任选 1 个，全部留空直推原文 |
| Variable | `LLM_PROVIDER` | 默认 `auto`，设为 `none` 关闭 AI |
| Variable | `LLM_BASE_URL`、`LLM_MODEL` | 搭配 `LLM_API_KEY` 接入 DeepSeek、OpenRouter 等 |
| Variable | `TARGET_LANGUAGE` | 译文语言，默认 `简体中文` |
| Variable | `MIN_IMPORTANCE` | AI 推送阈值，默认 `low`，可选 `medium` 或 `high` |
| Variable | `POLL_INTERVAL_MINUTES` | 每个源的最短检查间隔，默认 `0` 不限 |
| Variable | `TWITTERAPI_MIN_INTERVAL_SECONDS` | TwitterAPI.io 请求间隔，默认 `5` 秒 |
| Variable | `QUIET_HOURS`、`DISPLAY_TIMEZONE` | 如 `23:30-08:00`，默认时区 `Asia/Shanghai` |
| Variable | `MESSAGE_STYLE` | `default` 标准（默认） / `brief` 快讯 / `bilingual` 双语 |

> 进度存入 Actions 缓存，不提交仓库。配置 X 接口密钥时加密保存。缓存丢失或换密钥后，定时任务只重建基线，不推历史。公开仓库的运行日志人人可见，X 源只显示编号。
>
> 定时触发唯一由 [Cloudflare Worker 每 5 分钟执行](cloudflare-worker/README.md)。GitHub fine-grained PAT 到期后 Worker 会停止触发，需要重新生成并更新 Cloudflare 中的 `GITHUB_PAT`。

## 本地测试

按 [配置模板](.env.example) 填写 `.env`，按需测试 X 和模型。`test-notify` 向所有渠道发送测试消息，最后一条推送并保存进度。

```bash
uv sync
uv run x-radar test-x && uv run x-radar test-llm
uv run x-radar test-notify
uv run x-radar run --send-latest
```

[MIT License](LICENSE)
