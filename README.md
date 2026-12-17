# OmniAPI 制作所

> 跑在自己電腦上的本地 AI 調度中心與多模態創作室：單次**生成**圖片、語音、音樂、逐字稿與短片，跟各家文字模型多輪**聊天**，或**派工**給外部 Agent 進資料夾施工；
> 你平常用的 Antigravity、Claude Code、Cursor、Windsurf、Codex 都能透過 MCP 一鍵接上同一套能力，終端機裡也有 `omni` 指令。三個入口共用同一個常駐服務、同一面作品牆、同一本帳。

![version](https://img.shields.io/badge/version-1.6.0-1F2330)
![platform](https://img.shields.io/badge/platform-Windows%2011-blue)
![python](https://img.shields.io/badge/python-3.10%2B-yellow)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

**OmniAPI** is a local AI workshop and dispatch center running on `127.0.0.1`. One background daemon serves three doors onto a single SQLite store: a desktop/web GUI (three independent design languages × light/dark/system appearance, a clean centered Home desk for starting chats or agent runs, symmetric Dispatch and Chat workspaces with `Ctrl+B` collapsible history sidebars and paper-backed job stubs, unified dual-layer model cards with channel bypass switches and synced `★` favorites, a focused generation counter for images / speech / music / transcripts / short videos, a unified works wall, multi-view cost ledgers with a full call inspector drawer, a live-updating model catalog with Artificial Analysis benchmarks, a unified three-column local tools & MCP wiring hub, and an optional OmniAPI Pass universal cloud gateway with automatic BYOK fallback), an MCP server for Antigravity, Claude Code, Cursor, Windsurf, Codex CLI, Gemini CLI, VS Code and Claude Desktop (20 tools across six modalities plus agent runs and chat), and the `omni` CLI. Supports 13 direct providers (OpenAI, Anthropic, Google Gemini, DeepSeek, xAI, MiniMax, Moonshot, Z.ai, Qwen, Mistral, OpenRouter, ElevenLabs, kie.ai) plus a self-hostable Cloudflare Worker relay template (`worker/`) for metered invite codes across all six modalities and agent dispatch. Agent runs delegate to seven official vendor harnesses — Claude Code, Codex CLI, Gemini CLI, Qwen Code, Kimi Code, Mistral Vibe and Grok Build — with smart Claude Code fallback for Anthropic-compatible vendors. Install as a self-contained Windows desktop app (tray icon + bundled Python) or run from source with `uv`. MIT licensed.

---

## 這是什麼

OmniAPI 是一個跑在自己電腦上的常駐服務，把所有 AI 互動清楚分成三個互不混淆的動作：

| 動作入口 | 一句話白話 | 檔案權限邊界 | 從哪裡用 |
|---|---|---|---|
| **生成（Make）** | **去櫃台領成品**：給一段描述或素材，換回圖片、語音、歌曲、逐字稿與短片 | **不碰專案資料夾**（成品統一存入作品資料夾並登記上牆） | 網頁「生成」、MCP 生成類工具 |
| **聊天（Chat）** | **坐下來純討論**：跟任何文字模型多輪對話、拖入圖片與文件（PDF、Office、試算表、程式碼）、中途隨時換模型或編輯分岔；模型也能提議生圖或配音，按確認才扣款 | **不碰專案資料夾**（只讀你主動附上的檔案） | 首頁、網頁「聊天」、MCP `chat`、`omni chat` |
| **派工（Dispatch）** | **交鑰匙進資料夾施工**：把任務與工作目錄交給各廠官方 Headless Agent（Claude Code、Codex CLI、Gemini CLI、Qwen Code、Kimi Code、Mistral Vibe、Grok Build 依模型自動路由並支援相容端點智慧兜底），即時監看步驟、追問續接或中途中止 | **會進入指定資料夾讀檔、改檔、跑指令** | 首頁、網頁「派工」、MCP `run_agent`、`omni run` |

**短片與多模態**：支援文生影片與首尾幀圖生影片，可走 OpenRouter（Wan、Kling、Veo、Grok Imagine、Seedance 等）或以 Google key 直連 Gemini Omni（需開 Gemini API 付費層，自帶聲音）。由於短片一送出即計費且上游無法取消，網頁端每支送出前必經金額確認單，MCP 端則預設單支 $1 硬上限把關。**圖片**除 OpenAI 與 Google Nano Banana 外，同一把 OpenRouter key 也能直接呼叫 FLUX、Seedream、Grok Imagine、Qwen、Recraft 等模型；**Suno** 每次生成的雙曲預設兩首都收進作品牆。

**雙層模型名片、最愛釘選與動態目錄**：全站統一以清晰的人類可讀名稱呈現模型、副標標示「通道 · 實際代號」（預設自動濾除 `:batch` 非即時變體），可按 `★` 釘選常用模型跨視窗置頂，具備多通道時也能直接在右側小籤切換原廠直連或 OpenRouter。所有挑選器預設依 [Artificial Analysis](https://artificialanalysis.ai) 排行榜名次排序（標示 `AA #n` 與帕雷托最佳），支援關鍵字搜尋、原廠多選、能力篩選與推理模型的思考強度（Effort）調整；目錄會在啟動時即時查詢各家線上名單，自動對照公開社群表補齊新文字模型單價與能力，並在背景熱更新遠端目錄與排行榜快取，不用重裝軟體就能跟上新模型。

**獨立置中首頁、雙生工作台與兩本透明帳**：打開首頁是沒有側欄干擾的置中對話框，可當場切換要先聊天還是交辦派工；進到「派工」與「聊天」兩頁則擁有完全一致的可拖曳、可按 `Ctrl+B` 一鍵收合側邊欄與置中閱讀軸，派工頂端以紙底橫式工單聯即時呈現回合、耗時、費用與步驟流。不論從網頁生成頁還是外部 Agent 呼叫，產出的圖、音、歌、歌詞、逐字稿與短片全部自動收進「作品牆」。「費用」頁的派工帳與聊天・生成帳支援依模態、模型、Agent 與日期分段檢視，期間可切換今日、本月、7／30／90 天、全部或自訂起迄日，並內建**呼叫紀錄檢視器**——連外部 Agent 透過 MCP 呼叫的單次文字問答（`complete_text`）都能點開閱讀完整提示詞、思考過程與回覆，一鍵帶入聊天頁接著追問。

**設定頁、試玩邀請碼通用閘道與護眼雙軸外觀**：支援 **13 家供應商原廠直連**，貼上 API key、按「測試」（僅列模型清單，不扣款）、存檔即刻生效免重啟；也內建 **OmniAPI Pass 試玩邀請碼通用閘道**，依邀請碼方案動態解鎖文字、圖片、語音、轉錄、音樂、短片與 Agent 派工（免填個人 API key 即可手選方案涵蓋的各廠模型，額度用盡時溫柔提示並自動無縫接軌個人 BYOK key）。三級別名（`cheap`／`standard`／`strong`）、七項預設模型、外觀風格（`孔版印務`／`京・霜月`／`現代素箋` × 淺色／深色／跟隨系統）、聊天內文欄寬、以及統一三欄式的**本機工具一鍵代裝與多客戶端 MCP 連接中心**都在這裡一頁搞定。第一次打開且尚未設定任何 key 時，會有首次啟動引導帶你輸入邀請碼或一次填妥多把個人 API key 完成開箱。

畫面會隨視窗寬度重排：寬螢幕、半個螢幕、平板到手機寬度都排得開；窄的時候導覽改成底部分頁列。

![首頁：沒有側邊欄打擾的置中對話框，同一張卡片可直接切換先聊天還是交辦派工](gui/screenshots/home.png)

![派工工作台：左側可拖曳或按 Ctrl+B 收合的工單清單、頂端紙底橫式工單聯，以及完整活動流與底部追問框](gui/screenshots/board.png)

| 聊天 | 費用 |
|---|---|
| ![聊天頁：可拖曳側欄、附了圖與檔案的訊息、對話裡生成的作品，回覆可以切換版本](gui/screenshots/chat.png) | ![費用頁：派工帳與聊天・生成帳分段子視圖，以及下方呼叫紀錄檢視器](gui/screenshots/costs.png) |

![生成頁的圖片分頁：未送出前右側出件口預設收起，把空間留給提示詞與雙層模型名片（支援 ★ 最愛釘選與通道切換）；選了經 OpenRouter 的 FLUX 3 Image、比例 16:9](gui/screenshots/make.png)

![生成頁的影片分頁：從作品牆「拿去做影片」放進首幀，雙層名片標示 Wan 3.0 與 Google 直連的 Gemini Omni 1.1 Flash，5 秒 480p 預估約 $0.25](gui/screenshots/video.png)

| 作品牆 | 作品詳情 |
|---|---|
| ![作品牆：圖、聲音與影片依日期排在一起，影片卡標著長度與有沒有聲音](gui/screenshots/works.png) | ![作品詳情：大圖、提示詞、設定與費用，以及「拿去改圖」「拿去做影片」](gui/screenshots/works-detail.png) |

| 設定 | 模型 |
|---|---|
| ![設定頁〈01 供應商與 API key〉：頂部 OmniAPI Pass 體驗通道能力面板與 13 家供應商直連](gui/screenshots/settings.png) | ![模型頁〈文字〉：雙層模型名片、AA 名次與帕雷托標章，以及右側單題成本／耗時／速度詳情](gui/screenshots/models.png) |

<img src="gui/screenshots/mobile.png" alt="手機寬度的聊天：上方是返回列與「⋯」，訊息與附件照寬度重排" width="300" align="right">

<sub>截圖裡的專案、對話、作品、金額與 key 都是示範資料：作品是用程式畫出來、合成出來的圖與聲音，key 是假的字串。右邊是手機寬度的聊天頁。</sub>

支援的供應商（13 家原廠直連 ＋ OmniAPI Pass 試玩邀請碼）：OpenAI、Anthropic、Google Gemini（含 Gemini Omni 影片與 Lyria 音樂）、DeepSeek、xAI、MiniMax、Moonshot（Kimi）、Z.ai（GLM）、Qwen、Mistral、OpenRouter（長尾文字模型、FLUX 等圖片模型、短片）、ElevenLabs、kie.ai（Suno）。派工支援 7 家官方 Agent CLI（Claude Code、Codex CLI、Gemini CLI、Qwen Code、Kimi Code、Mistral Vibe、Grok Build），且 Moonshot、Qwen、DeepSeek、MiniMax、Z.ai 與 OpenRouter 皆支援透過本機 Claude Code 相容端點直接派工；模型名單在啟動時向各家即時查詢，`cheap`／`standard`／`strong` 三個等級別名會對到當下設定的模型。

<br clear="right">

## 需求

- Windows 11（開發與測試都在這上面；其他平台沒有驗證過）
- 至少一家供應商的 API key，或一組 OmniAPI Pass 試玩邀請碼
- 要派工的話，安裝你會用到的官方 harness CLI（設定頁與派工頁也支援一鍵代裝）：
  [Claude Code](https://docs.claude.com/claude-code)（`claude`）、[Codex CLI](https://github.com/openai/codex)（`codex`）、[Gemini CLI](https://github.com/google-gemini/gemini-cli)（`gemini`）、[Qwen Code](https://github.com/QwenLM/qwen-code)（`qwen`）、[Kimi Code](https://github.com/MoonshotAI/kimi-code)（`kimi`）、[Mistral Vibe](https://github.com/mistralai/mistral-vibe)（`vibe`）、[Grok Build](https://github.com/xai-org/grok-build)（`grok`）。只裝你會用到的就好（裝好 Claude Code 就能同時兜底跑 DeepSeek、Qwen、Moonshot、MiniMax、Z.ai 與 OpenRouter）。**桌面版也不附這些 CLI**——要用 Claude 訂閱派工，要自己裝好並登入 Claude Code
- 用 zip 安裝的話另外要 [uv](https://docs.astral.sh/uv/)（會自己準備 Python 3.10）；從原始碼打包 GUI 才需要 Node.js 20.19 以上或 22.12 以上。桌面版安裝包已經帶著 Python 與網頁介面，這兩個都不用裝

## 安裝

有兩條路，裝出來的是同一個服務、同一套網頁：

- **桌面版安裝包**：下載、執行就好。有系統匣圖示和自己的視窗，開機可以自動啟動。適合想直接用的人
- **zip＋終端機**：用 `uv` 裝、在終端機啟動。適合只用 MCP、或想看原始碼與改程式的人

### 方法一：桌面版安裝包

1. 到 [Releases](https://github.com/TipsyDrifter/omniapi/releases) 下載 `OmniAPI_1.6.0_x64-setup.exe`
2. 執行它。Windows 可能會跳出藍色的「Windows 已保護您的電腦」（SmartScreen）：按「**其他資訊**」，再按「**仍要執行**」。
   會這樣是因為這個安裝包**沒有程式碼簽章**——簽章憑證是付費的，個人開發者不容易申請到，Windows 認不得發行者就會先擋一下。想確認下載的檔案沒被動過，可以對 Release 裡 `SHA256SUMS.txt` 的雜湊：
   ```powershell
   Get-FileHash .\OmniAPI_1.6.0_x64-setup.exe -Algorithm SHA256
   ```
3. 安裝不需要系統管理員權限，預設裝在 `%LOCALAPPDATA%\OmniAPI`
4. 打開 OmniAPI（安裝程式最後一頁可以直接勾選執行，或從開始功能表打開）。右下角系統匣會出現 OmniAPI 的圖示，視窗裡先是「正在啟動」頁：**第一次開要等半分鐘左右**（剛裝好的檔案第一次被讀比較慢），之後幾秒就好
5. 服務起來後，第一次打開會進「首次啟動引導」：輸入試玩邀請碼立刻開始，或一次展開你手邊有帳號的供應商貼上 key、一鍵全部測試（不花錢）並存檔，就能開始聊天或生成

關掉視窗不會停掉服務，它在系統匣裡繼續跑（外部 Agent 的 MCP 照常能用）；要整個停掉，在系統匣圖示上按右鍵選「結束」。更新、解除安裝、資料放在哪，見 [USER_GUIDE.md](USER_GUIDE.md) 的〈桌面版〉。

### 方法二：zip＋終端機

到 Releases 下載 `omniapi-v1.6.0.zip`，解壓縮後：

```bash
cd omniapi-v1.6.0/mcp
uv sync
uv run omni serve
```

### 方法三：從原始碼

```bash
git clone https://github.com/TipsyDrifter/omniapi.git
cd omniapi/mcp
uv sync
cd ../gui
npm ci
npm run build
```

桌面版的殼與安裝包怎麼打，見 [desktop/README.md](desktop/README.md)。

## 設定金鑰

最簡單的是在網頁的**設定頁**（導覽的「設定」）貼上：按「測試」確認通不通（只請供應商列出模型清單，不花錢；不通也可以照樣存），存起來就生效，不用重啟。key 存在這台電腦的 `%USERPROFILE%\.omniapi\settings.json`，畫面上只會顯示末四碼。

也可以照舊用 `.env`（zip 與原始碼安裝）：在 `mcp/` 底下把 `.env.example` 複製成 `.env`，填入你有的 key，並把對應的 `ENABLED` 設成 `true`：

```
PROVIDERS__OPENAI__API_KEY=sk-...
PROVIDERS__OPENAI__ENABLED=true

PROVIDERS__DEEPSEEK__API_KEY=...
PROVIDERS__DEEPSEEK__ENABLED=true
```

沒有的那幾家維持 `ENABLED=false`。範例檔裡 OpenAI 預設是開的，沒有 OpenAI key 的話記得關掉。改了 `.env` 要重啟服務才會讀到。兩邊都有時，設定頁的值優先（`.env` 本身不會被改）。

`.env` 與 `settings.json` 都是明文，只留在你的電腦上，不要提交到任何 repo。

## 啟動

**桌面版**：從開始功能表打開 OmniAPI，或在系統匣的選單勾「開機時啟動」，登入 Windows 時就會在背景起來。

**zip 與原始碼安裝**：

```bash
cd mcp
uv run omni serve
```

服務會在背景啟動，綁在 `http://127.0.0.1:7788`。**安裝後第一次啟動大約要一分鐘**，之後幾秒就好；看到 `started: pid …` 就是起來了。常用指令：

| 指令 | 作用 |
|---|---|
| `uv run omni serve` | 啟動（已經在跑就不會重複啟動） |
| `uv run omni status` | 看有沒有在跑、載入了哪些供應商 |
| `uv run omni stop` | 停止 |
| `uv run omni autostart install` | 登入 Windows 時自動啟動 |

兩種裝法用同一個資料夾放資料：資料庫、設定與紀錄檔都在 `%USERPROFILE%\.omniapi`（紀錄檔在 `logs\`）。

沒有填任何 key 也啟動得起來，但聊天、生成，以及派工給 Codex、Gemini CLI 都還不能用（派工給已登入的 Claude Code 可以）。頁面上出現「缺 key」的提示條與章、或 `omni status` 的 `providers` 顯示 `(none …)`，就是這個情況：到設定頁貼一把 key。

## 三個入口

### 網頁（桌面版的視窗也是同一份）

桌面版按系統匣圖示就會打開視窗；zip 安裝的話用瀏覽器打開 <http://127.0.0.1:7788/>。兩邊看到的是同一個服務、同一份資料，可以同時開著。

- **首頁（點左上角 `OmniAPI 制作所`）**：沒有側邊欄打擾的置中對話框，同一張卡片可直接切換「聊天」或「派工」（自動記憶上次選擇），送出後順勢進入對應工作台；背景若有執行中派工會於下方露出單行進度提示
- **派工**：與聊天頁同骨架的雙欄工作台——左欄工單清單支援拖曳寬度、即時搜尋與 `Ctrl+B` 一鍵收合專注模式，也可按 `＋ 新派工` 原地開單；右欄頂端為紙底高密度橫式工單聯（即時回合、耗時、費用與中止），下方為完整活動流與貼底追問框
- **聊天**：可自由拖曳寬度並支援 `Ctrl+B` 一鍵收合的對話清單與多輪對話，輸入列上方隨時換下一則要用的模型、調整思考強度（Effort）、改 system prompt，表頭 `⋯` 支援改名、匯出 Markdown 與封存刪除。訊息可附圖片與各類檔案；回覆可重新生成、舊訊息可編輯另開分岔（`‹ 1/2 ›` 切換）；模型提議生圖或配音時按確認才會執行，成品直接顯示於對話並收進作品牆
- **生成**：生圖（放一張來源圖即變改圖）、語音、音樂、轉錄、短片。未送出前右側出件口預設收起不佔寬度；送出前顯示預估費用（短片另有確認單），送出後滑出專注出件口僅呈現本次同模態作品方便比稿，離開頁面仍繼續執行
- **作品**：集中展示所有入口產出的成品，可依模態、來源、模型、日期篩選；點開看大圖、播放音影、查閱提示詞、費用與改圖衍生關係，並可一鍵「拿去改圖／做影片」
- **費用**：兩本帳支援依模態、模型、Agent 與日期分段切換，以及今日／本月／7／30／90 天／全部／自訂區間檢視，並內建**呼叫紀錄檢視器**（點開即可閱讀單次 `complete_text` 文字呼叫或工具呼叫的完整提示詞、思考內容與回覆，並可一鍵帶入聊天續問）
- **模型**：跨模態雙層模型名片目錄、價格、能力、下架日提醒，以及 AA 名次、帕雷托最佳標章與單題成本／耗時／輸出速度（`tok/s`）指標；支援 `★` 釘選最愛與手動「重新整理目錄」拉取最新遠端目錄與社群定價
- **設定**：OmniAPI Pass 試玩邀請碼通用閘道面板、13 家供應商 API key、等級別名、預設模型（含影片單支上限與等待時間）、雙軸外觀系統（`孔版印務`／`京・霜月`／`現代素箋` × 淺色／深色／跟隨系統）、聊天內文欄寬與送出鍵、服務資訊、以及統一三欄式的**本機工具一鍵代裝與多客戶端 MCP 連接中心**

視窗窄到手機寬度時，導覽自動切換為底部分頁列（模型與設定收在「更多」裡）。操作細節見 [USER_GUIDE.md](USER_GUIDE.md)。

### 外部 Agent 接線（MCP）

最簡單的方式是在設定頁最下方的〈服務資訊 › 連接外部 Agent 工具〉：系統會自動偵測這台電腦上已安裝的 **Antigravity、Claude Code、Cursor、Windsurf、Codex CLI、Gemini CLI、VS Code（Copilot）**，按一下「**一鍵接上已安裝工具**」（或單獨點「接上」）就會安全寫入指向 `http://127.0.0.1:7788/mcp` 的設定，其餘設定與註解原封不動，舊設定若指向別處也會先自動備份。頁面下方同時提供通用 HTTP 與 `stdio` 設定 JSON 一鍵複製。

在終端機也能查看狀態或批次寫入：

```bash
cd mcp
uv run omni mcp-config --status               # 列出偵測到的 Agent 工具與接線狀態
uv run omni mcp-config --apply --client all   # 一鍵接上所有已偵測到的工具
uv run omni mcp-config --apply                # 僅寫入 Claude Code（相容舊指令）
```

桌面版的安裝資料夾裡也有 `omni.cmd`，同樣的指令可用 `"%LOCALAPPDATA%\OmniAPI\omni.cmd" mcp-config --apply --client all`。

工具清單與參數見 [mcp/README.md](mcp/README.md)；`skill/omniapi/` 是給外部 Agent 讀的使用說明（skill），可放進 `~/.claude/skills/` 或 `~/.gemini/config/skills/`。

Claude Desktop 可以安裝 Release 裡的 `omniapi-mcp.dxt`。它是獨立的 stdio 版 MCP server，不需要常駐服務，但也就沒有看板。安裝時要填 OpenAI 的 key；ElevenLabs、kie.ai、OpenRouter 的 key 選填（填了 OpenRouter 才能用影片與 OpenRouter 的圖片模型）。

### 終端機

```bash
uv run omni run "把 README 的安裝步驟檢查一遍" --model cheap --cwd C:\path\to\project
uv run omni runs
uv run omni chat "這段程式在做什麼？" --model standard
uv run omni chat
```

`omni run` 會即時印出 agent 的動作；`omni chat` 不帶訊息會進入互動模式。每個指令都有 `--help`。桌面版把 `uv run omni` 換成安裝資料夾裡的 `omni.cmd`。

## 花費與安全

- **這會花錢**。派工和聊天都是用你自己的 API key 呼叫供應商。看板的兩本帳會記下每一筆：派工帳是 agent 回報的費用，聊天・生成帳是每呼叫一次模型記一筆
- **影片一送出就開始計費，而且取消不了**（供應商沒有取消的功能）。一支從幾美分到幾美元。網頁生成頁每一支都先出確認單；外部 Agent 透過 MCP 呼叫時，預估超過每支上限（預設 $1，設定頁可改）或事前算不出金額的，預設不會送出
- **Claude 模型預設走 Claude Code 的訂閱登入**，不扣 API 餘額；要用 API 計費得在派工時明確選擇
- **服務沒有登入機制**，所以只綁 `127.0.0.1`。不要把 7788 埠開放到網路上。會改東西的請求（例如存 key）只收來自這台電腦本身的頁面
- **派工的 agent 會真的改你的檔案、跑指令**。預設是「自動接受改檔」；`yolo` 會略過所有權限確認，除非你清楚後果否則不要開。工作目錄請指定到你願意讓它動的資料夾
- **key 是明文存在你的使用者資料夾裡**（`settings.json` 或 `.env`），跟大多數開發工具一樣；網頁與 API 只顯示末四碼
- 如果供應商的 key 曾經出現在紀錄檔或畫面分享裡，到該供應商後台換一把

## 不花錢先試試：離線沙盒

想先看看介面、或在開發時測試，可以用離線沙盒模式（zip 或原始碼安裝）。它不會呼叫任何供應商：

```bash
cd mcp
OMNIAPI_HOME=/path/to/scratch-home OMNIAPI_DEV=1 OMNIAPI_OFFLINE=1 uv run omni serve --port 7799
```

- `OMNIAPI_HOME`：資料放到另一個資料夾，不碰正式的資料庫
- `OMNIAPI_DEV=1`：開啟兩個替身——`echo` 模型（把固定的稿子逐字吐回來）和「重播」harness（把舊的 run 重新播一次）
- `OMNIAPI_OFFLINE=1`：拒絕所有會打到真供應商的呼叫，連啟動時的模型清單都不查

兩個都開時，生成頁與作品牆照樣能試：做出來的是示範用的假圖、嗶聲與幾秒的示範短片，都不花錢（影片的預估照樣顯示真的送出時要花多少）。

PowerShell 要先用 `$env:OMNIAPI_DEV = "1"` 這種寫法設定環境變數。

沙盒和正式服務可以同時開著。停沙盒時帶上同一個埠：`uv run omni stop --port 7799`。其他指令（`status`、`chat`、`run`）也都用 `--port` 指定要連哪一台。

## 專案結構

```
mcp/      後端：常駐服務（FastAPI）、MCP server、omni CLI、各家供應商與 harness 的轉接
gui/      前端：React + Vite + TypeScript
desktop/  桌面版：Tauri 的殼（系統匣、視窗、管服務的生死）與打包安裝包的腳本
worker/   OmniAPI Pass 試玩邀請碼代轉 Cloudflare Worker 範本與發碼腳本
skill/    給外部 Agent（Claude Code、Antigravity 等）讀的 skill
scripts/  發布用的腳本
```

開發：

```bash
cd mcp && uv run python -m pytest tests/unit -q
cd gui && npm run dev            # 連正式服務（7788）
cd gui && npm run dev:sandbox    # 連離線沙盒（7799）
```

## 目前的限制

- 只在 Windows 11 上測試過；桌面版只有 Windows（64 位元）的安裝包
- 安裝包沒有程式碼簽章，第一次執行會被 SmartScreen 擋一下（略過方式見〈安裝〉）
- 桌面版不會自己更新：有新版時系統匣選單與設定頁會提示，要自己下載新的安裝包、執行覆蓋安裝
- 畫面能排到手機寬度，但**還不支援從別台裝置（例如手機）連進來**：服務只綁這台電腦
- 影片沒有真正的取消：「不等了」只是 OmniAPI 不再等，供應商多半照樣做完、照樣收費
- 按 token 計價的影片模型（例如 Seedance）送出前算不出金額，只能送出後記實際費用
- 預估照 OpenRouter 名單上的價格算；OpenRouter 實際收的有時比名單低，帳上記的是實際收的
- 影片目前只做文生影片與首幀／尾幀的圖生影片；延長、編輯、對嘴、放大、多張參考圖都還不支援
- Gemini Omni 直連是一直連著等到做好：等待中重啟服務，那一支接不回來（會標成遺失，多半已收費）；720p 以外的解析度送出前算不出金額
- 只出 SVG 向量圖的模型（Recraft 的向量款）還不支援

## 授權

MIT，見 [LICENSE](LICENSE)。

MCP server 的生圖部分最初衍生自 [image-gen-mcp](https://github.com/lansespirit/image-gen-mcp)。
