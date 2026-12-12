简体中文 | [English](README_EN.md)

# X Radar

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-16803C)](LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-5_min-2088FF?logo=githubactions&logoColor=white)](.github/workflows/monitor.yml)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20OpenAI%20%7C%20Claude%20%7C%20Compatible-7654D1)

监控公开 X 列表和 RSS / Atom，通过 Telegram / 飞书 / 钉钉 / Discord / Bark / Webhook 并行推送原文或 AI 译文与摘要。

```mermaid
flowchart LR
    X[X Lists] --> T[TwitterAPI.io] --> D[去重]
    R[RSS / Atom] --> D
    D --> A[可选 AI 分析] --> G[多渠道推送]
```

## 核心亮点

- 在 X 列表里管理关注账号，无需提供个人密码或 Cookie。
- 跨列表按推文 ID 去重，跨订阅源按文章 URL 去重。
- 按重要度筛选 AI 摘要，支持自定义译文语言。
- 多渠道并行发送，任一成功即记为已送达，全部失败时保留进度以便重试。
- 默认每 5 分钟检查一次，首次定时运行跳过历史内容。

## 快速开始（3 步）

1. 创建公开 X 列表并添加成员，复制 `x.com/i/lists/<ID>` 末尾的数字，或准备 RSS / Atom 地址。
2. Fork 仓库，启用 Actions，在 **Settings → Secrets and variables → Actions** 按下表配置。
3. 打开 **Actions → X Radar → Run workflow**，勾选 `send_latest`，在所选渠道查看最新未处理内容。

## 配置一览

X 列表与 RSS 可任选或混用。两者同时启用时，推文与博客文章分别推送。

| 类型 | 名称 | 用途 |
| --- | --- | --- |
| Secret | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`, `BARK_URL`, `CUSTOM_WEBHOOK_URL` | 两行推送渠道至少选一个，可多选 |
| Secret | `FEISHU_WEBHOOK_URL` (`FEISHU_SECRET`), `DINGTALK_WEBHOOK_URL` (`DINGTALK_SECRET`) | 括号内为可选签名密钥 |
| Secret | `TWITTERAPI_IO_KEY` | 仅 X 需要，[TwitterAPI.io](https://twitterapi.io/) 密钥 |
| Secret | `X_LIST_IDS` | 仅 X 需要，多个列表 ID 用英文逗号分隔 |
| Variable | `RSS_FEED_URLS` | 多个 RSS / Atom 地址用英文逗号分隔 |
| Secret | `GEMINI_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`LLM_API_KEY` | 模型密钥任选 1 个，全部留空直推原文 |
| Variable | `LLM_PROVIDER` | 默认 `auto`，设为 `none` 关闭 AI |
| Variable | `LLM_BASE_URL`、`LLM_MODEL` | 搭配 `LLM_API_KEY` 接入 DeepSeek、OpenRouter 等 |
| Variable | `TARGET_LANGUAGE` | 译文语言，默认 `简体中文` |
| Variable | `MIN_IMPORTANCE` | AI 推送阈值，默认 `low`，可选 `medium` 或 `high` |
| Variable | `POLL_INTERVAL_MINUTES` | 每个源的最短检查间隔，默认 `0` 不限 |
| Variable | `QUIET_HOURS`、`DISPLAY_TIMEZONE` | 如 `23:30-08:00`，默认时区 `Asia/Shanghai` |
| Variable | `MESSAGE_STYLE` | `default` 标准（默认） / `brief` 快讯 / `bilingual` 双语 |

> GitHub 公开仓库使用标准托管运行器运行 Actions 免费，请勿泄露 Secrets。

## 本地测试

按 [配置模板](.env.example) 填写 `.env`，按需测试 X 和模型。`test-notify` 向所有渠道发送测试消息，最后一条推送并保存进度。

```bash
uv sync
uv run x-radar test-x && uv run x-radar test-llm
uv run x-radar test-notify
uv run x-radar run --send-latest
```

[MIT License](LICENSE)
