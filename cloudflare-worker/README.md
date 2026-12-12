# 用 Cloudflare Workers 每 5 分钟触发 X Radar

GitHub Actions 免费公开仓库的 `schedule` 有时会延迟或漏跑。Worker 每 5 分钟调用一次 [workflow_dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)，每天 288 次，[Workers 免费额度](https://developers.cloudflare.com/workers/platform/limits/)为每天 10 万次。请求通常在几秒内提交，实际开跑时间受 GitHub 排队影响。公网 HTTP 请求一律返回 404。

## 1. 创建最小权限令牌

1. GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token。
2. Expiration 选合适的有效期（如 90 天），到期前记得更新 Worker Secret。
3. Repository access → **Only select repositories** → 仅选 `x-radar`。
4. Repository permissions → **Actions → Read and write**。其余可选权限保持 No access，保留 GitHub 强制的 Metadata 只读权限。
5. 生成并复制令牌，只存入下方的加密 Secret，切勿写入代码或配置文件。

## 2. 网页部署（约 3 分钟）

1. Cloudflare Dashboard → Workers & Pages → Create → Create Worker，命名为 `x-radar-trigger`。在代码编辑器中用 [worker.js](worker.js) 全文替换示例代码，点击 Deploy。若需先部署示例，部署后点 Edit code 再替换并部署。
2. Settings → Variables and Secrets，添加普通变量 `GITHUB_OWNER`（仓库所属用户名或组织名）、`GITHUB_REPO`（`x-radar`）。选择 **Secret** 添加 `GITHUB_PAT`，粘贴令牌并部署。工作流和分支默认是 `monitor.yml` 和 `main`，可用 `GITHUB_WORKFLOW` 和 `GITHUB_REF` 覆盖。
3. Settings → Trigger Events → Cron Triggers，添加 `*/5 * * * *` 并保存。
4. 等待 [Cron 配置生效](https://developers.cloudflare.com/workers/configuration/cron-triggers/)（可能需 15 分钟），在 GitHub → Actions → X Radar 查看手动触发的运行记录。

Cloudflare Worker 是唯一的定时触发方式。GitHub fine-grained PAT 到期后 Worker 会停止触发，需要重新生成并更新 Cloudflare 中的 `GITHUB_PAT`。若已充值 TwitterAPI.io，可在 GitHub 仓库 Settings → Secrets and variables → Actions → Variables 将 `TWITTERAPI_MIN_INTERVAL_SECONDS` 调低至 `1` 或 `0`。

## 备选方案：Wrangler CLI

在 `cloudflare-worker/` 下将 [wrangler.toml](wrangler.toml) 的 `GITHUB_OWNER` 改为仓库所有者，再运行以下两行。第二行按提示输入令牌。

```sh
npx wrangler deploy
npx wrangler secret put GITHUB_PAT
```
