# OmniAPI Pass · 試玩邀請碼通用閘道 Worker

這個超薄 Cloudflare Worker 讓你用雲端保管的上游金鑰（預設一把 OpenRouter 總金鑰即可開通文字、生圖與短片；亦可選配掛上 OpenAI、Anthropic、Google、ElevenLabs、kie.ai 等原廠金鑰解鎖全六大模態與 Agent 派工），安全地發放限額邀請碼給朋友體驗 OmniAPI。朋友的電腦裡只會存放邀請碼，從頭到尾不會接觸到你的真實 API Key。

## 支援協定（Manifest v2）

- `GET /v1/status`：驗證邀請碼，回傳剩餘額度、開放能力清單（`modalities`：六大模態＋`dispatch` 派工）、可用上游供應商路由（`providers` 與 `routes`）與預設推薦模型
- `POST /v1/chat/completions`：轉發文字對話與串流（自動附上 `usage.include` 並即時回寫已用額度）
- `POST /v1/images`：轉發圖片生成與改圖並計費
- `POST /v1/audio/speech`、`POST /v1/audio/transcriptions`、`POST /v1/music`：依邀請碼權限轉發語音合成、語音轉錄與音樂生成
- `POST /v1/videos`、`GET /v1/videos/:id`、`GET /v1/videos/:id/content`：預設關閉，僅當該組邀請碼明確帶入 `--allow-video`（或 `--modalities` 含 `video`）才放行
- `/v1/anthropic/*`、`/v1/gemini/*`、`/v1/*`：當邀請碼開通 `dispatch` 時，供本機支援自訂端點的官方 Agent CLI 注入雲端閘道憑證代轉並扣抵額度

每次回應都會附帶 `X-OmniAPI-Pass-Remaining` 與 `X-OmniAPI-Pass-Spent` 標頭，客戶端免額外查詢即可即時同步餘額；額度歸零時回傳 HTTP `402`（`pass_exhausted`），客戶端會溫柔提示或自動接軌個人 BYOK 金鑰。

## 五分鐘部署步驟

1. 登入 Cloudflare：
   ```bash
   npx wrangler login
   ```
2. 建立 KV 帳本並複製設定檔：
   ```bash
   cd worker
   cp wrangler.toml.example wrangler.toml
   npx wrangler kv namespace create PASS_KV
   ```
   把終端機印出的 KV `id` 貼進 `wrangler.toml`。
3. 設定你的 OpenRouter 總金鑰（會加密保存在 Cloudflare，不會寫進程式碼）：
   ```bash
   npx wrangler secret put OPENROUTER_API_KEY
   ```
4. 部署上線：
   ```bash
   npx wrangler deploy
   ```
   取得你的 Worker 網址（例如 `https://omniapi-pass.<你的帳號>.workers.dev`），客戶端設定端點填入 `<網址>/v1` 即可。

## 發放與管理邀請碼

```bash
# 發一組 $2 美金、效期 30 天、開放文字與生圖的朋友試玩碼
node scripts/pass-admin.mjs create --budget 2 --label "小明試玩" --days 30

# 若要特別替某位朋友解鎖短影片，或一次開通全六大模態與 Agent 派工
node scripts/pass-admin.mjs create --budget 5 --label "影片測試" --days 14 --allow-video
node scripts/pass-admin.mjs create --budget 10 --label "全功能體驗" --days 30 --allow-all --providers "*"

# 列出、查詢餘額、加額、停用或刪除
node scripts/pass-admin.mjs list
node scripts/pass-admin.mjs inspect OMNI-XXXX-XXXX
node scripts/pass-admin.mjs topup OMNI-XXXX-XXXX --add 2
node scripts/pass-admin.mjs revoke OMNI-XXXX-XXXX
node scripts/pass-admin.mjs delete OMNI-XXXX-XXXX
```

## 本機單元測試

```bash
node --test tests/worker.test.mjs
```
