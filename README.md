# Job-Searcher-Factory

> **AI 驅動的跨國在職轉職自動化工廠（Personal Career-Ops Factory）**  
> 專為「**在職中跨國求職（日本為主、台灣為備案、英語圈可擴充）**」打造：結合 **確定性 Bot 流水線** 與 **專精 Agent Team**，並以 **Human-in-the-Loop（人類審批閘門）** 與 **Stealth Mode（在職防曝光黑名單）** 作為安全底線。

---

## 核心特色

1. **在職防曝光保護（Stealth Guard）**：強制攔截現職公司、中英日文別名、網域、指定獵頭 Email 與非目標職稱（如 `Intern` / `新卒`），投遞前再做第二次防呆檢查。
2. **多國職缺雷達與精準評分（Discovery + EvaluatorAgent）**：
   - 支援 **日本（TokyoDev、Japan Dev、Indeed/LinkedIn JP）**、**台灣（104 `curl_cffi`、Cake、Indeed/LinkedIn TW）**，並保留英國／英語圈擴充設定。
   - 內建跨平台去重、**日幣／台幣月薪與年薪自動換算與底線過濾**、簽證贊助與日文門檻評估，支援零成本規則評分或 LLM 語意精評。
3. **多語言各國合規履歷工廠（TailorAgent + PDF Bot + AuditorAgent）**：
   - 所有內容嚴格取材自單一事實來源（`master_profile.yaml`），禁止 AI 捏造數字或未考取之證照。
   - 一鍵生成像素級 A4 PDF：**英文 ATS CV**（零照片／零生日反歧視合規）、**繁體中文現代履歷**、**日本中途採用雙檔（JIS 履歴書 ＋ 職務経歴書）**，以及對應語系之申請信（含日文商務敬語）。
4. **人類審批閘門與管道評估（HITL Approval + Channel Evaluator）**：
   - 狀態機強制鎖定 `PENDING_APPROVAL → APPROVED → APPLIED`，未經本人同意絕不寄信。
   - 自動判斷最佳投遞管道：**Direct Email（Gmail API 建草稿／寄出＋自動附檔）**、**標準 ATS（Greenhouse / Lever / Ashby / HERP 預填清單）** 或 **高風控平台輔助包（ASSISTED_APPLY_PACK.md）**。
5. **收件匣監控與多語回信閉環（InboxWatcher + CommsAgent）**：
   - 自動同步 Gmail 求職回信、分類面試邀約／技術測驗／補件／獵頭／婉拒、更新 CRM 狀態、起草日／英／繁中敬語回覆草稿，並偵測投遞超過 N 天無回應之 Follow-up 提醒。

---

## 系統架構（Hybrid Bot Backbone + Bounded Agent Team）

```mermaid
flowchart LR
    SSOT["Master Profile YAML\n+ Stealth Blocklist"] --> S2
    S1["1. Discovery Bots\nTokyoDev / JapanDev / 104 / JobSpy"] --> S2["2. EvaluatorAgent\n技術×薪資×簽證評分"]
    S2 --> S3["3. Document Factory\nTailorAgent → Jinja2/PDF → AuditorAgent"]
    S3 --> HITL{{"Human Approval Gate\nCLI / Local Web Dashboard"}}
    HITL -- "同意" --> S4["4. Dispatcher\nGmail / ATS Manifest / Assisted Pack"]
    S4 --> CRM[("SQLite CRM")]
    CRM <--> S5["5. InboxWatcher + CommsAgent\n收信分類 / CRM 更新 / 多語回信草稿"]
    S2 -. "高分職缺" .-> COUNCIL["Agent 會議室\n調查員・審評員・反方招募官\n撰稿員・事實查核員・隊長"]
    COUNCIL -. "裁決 / 改稿" .-> S3
```

### Agent 會議室（多角色分工對話）
受 Grok 多 Agent 團隊啟發：每個角色是一位有固定人設、可綁不同 AI 供應商的隊員，在共享黑板（`council_sessions` / `agent_messages` 資料表）上逐輪發言。

| 會議 | 流程 | 結果 |
| --- | --- | --- |
| 評估會議 | 第 1 輪調查員、審評員、反方招募官**並行**發言 → 第 2 輪審評員與反方互相反駁 → 第 3 輪隊長裁決 | `pursue / maybe / skip`，分數與理由寫回 CRM；`skip` 會把職缺移出高分清單 |
| 寫作會議 | 撰稿員起稿 → 反方招募官（文風）＋事實查核員（對照個人檔案）＋規則型 AuditorAgent 同時審查 → 不合格就改稿，最多 2 輪 | `approve` 採用 AI 稿；`needs_human` 保留範本稿等你修 |
| 回信會議 | 撰稿員起草回信 → 反方招募官評分 → 低於 7 分就改寫 | 更自然的多語回信草稿（仍只是草稿，不會自動寄出） |

任何角色的供應商掛掉時會議會降級而不是中斷（例如隊長失效時取隊員平均分）。角色對應的供應商在 `config/providers.yaml` 的 `roles:` 設定；門檻在 `config/scoring_rubric.yaml` 的 `council_min_baseline`、`council_max_jobs_per_run`。

```powershell
.venv\Scripts\jobfactory council --limit 5          # 對高分職缺開評估會議
.venv\Scripts\jobfactory council --job 16           # 只評估指定職缺
.venv\Scripts\jobfactory council-log 16             # 看逐輪對話紀錄
.venv\Scripts\jobfactory draft 16 --lang ja         # 預設會開寫作會議；--no-council 只用單一 Agent
```
Dashboard 的「Agent 會議室」分頁可展開每場會議，看到每位角色的發言、用的是哪個 AI 供應商與最終裁決。

---

## 使用套件與開源工具

| 層級 | 套件 / 工具 | 用途 |
| :--- | :--- | :--- |
| **環境與套件管理** | `uv` + Python `3.11+`（建議 `3.12`） | 極速虛擬環境與可選相依組管理 |
| **核心與設定** | `pydantic`、`pydantic-settings`、`pyyaml` | 強型別資料契約與 `.env` / YAML 載入 |
| **資料庫與 CLI** | `sqlalchemy` (SQLite)、`typer`、`rich` | 本地零維運 CRM 資料庫與彩色終端介面 |
| **職缺擷取** | `python-jobspy`、`beautifulsoup4`、`httpx`、`curl-cffi` | 聚合 LinkedIn/Indeed 與台日區域平台（含 Chrome TLS 模擬） |
| **PDF 排版渲染** | `jinja2` + 本機 **Microsoft Edge / Chrome Headless** | 零系統 DLL 依賴，穩定輸出支援中日漢字與假名之 A4 PDF |
| **收發信與整合** | `google-api-python-client`、`google-auth-oauthlib` | Gmail API 建草稿、寄信附檔與收件匣同步 |
| **測試與品質** | `pytest`、`ruff` | 單元測試（含防幻覺、防曝光、審批閘門驗證）與靜態檢查 |

---

## 環境建置與搭建方法

### 1. 前置需求
- **Python 3.11+**（建議使用 `uv` 自動管理 Python 3.12）
- **[uv](https://docs.astral.sh/uv/)**：`pip install uv` 或參考官方安裝腳本
- **Microsoft Edge 或 Google Chrome**（Windows / macOS 內建或已安裝即可，用於 Headless A4 PDF 生成）

### 2. 下載專案並安裝相依套件
```bash
git clone https://github.com/MasonKLiu/Job-Searcher-Factory.git
cd Job-Searcher-Factory

# 安裝核心 + 開發測試 + 職缺抓取套件
uv sync --extra dev --extra discovery

# 若需啟用 Gmail API 收發信與 Playwright ATS 輔助，再加上 execution：
uv sync --extra dev --extra discovery --extra execution
```

### 3. 建立個人設定檔（純本地，已被 `.gitignore` 嚴格隔離）
```powershell
# 1) 複製環境變數設定檔並填入你要使用的 LLM API Key（支援 Gemini / OpenAI / Anthropic / Ollama）
Copy-Item .env.example .env

# 2) 建立個人資料與在職防曝光黑名單（從範本複製後編輯）
New-Item -ItemType Directory -Force data\profile
Copy-Item config\examples\master_profile.example.yaml data\profile\master_profile.yaml
Copy-Item config\examples\stealth_blocklist.example.yaml data\profile\stealth_blocklist.yaml
```
> **隱私安全提醒**：`data/` 與 `.env` 皆已列入 `.gitignore`。請務必將所有真實履歷個資、現職黑名單、SQLite 資料庫與產出 PDF 保留在本地 `data/` 目錄中，**切勿取消忽略或推上公開倉庫**。

### 4. 設定 AI 供應商（訂閱 CLI 或 API Key，可混用）
`config/providers.yaml` 為每個角色（評分、撰寫、回信、會議角色）設定供應商的備援順序：
- **Claude Code 訂閱**：安裝 Claude Code 後執行一次 `claude` 登入 Pro / Max，即可用 `claude -p` 驅動。
- **Antigravity 訂閱**：安裝 `agy` 並登入 Google AI 方案，即可用 `agy -p` 驅動。
- **API Key**：在 `.env` 填 `GEMINI_API_KEY` 等；Gemini Flash 免費額度適合大量評分。

訂閱 CLI 一律以官方執行檔的 headless 模式在空白暫存資料夾執行，不讀取登入 token；呼叫時會移除對應的 API Key 環境變數，確保計入訂閱額度。每個供應商可設 `daily_limit` 保護額度。
```powershell
.venv\Scripts\jobfactory providers                 # 查看哪些供應商可用、各角色的備援鏈
.venv\Scripts\jobfactory llm-test --role tailor    # 實際送一句話測試
```

### 5. 初始化資料庫與健康檢查
```powershell
.venv\Scripts\jobfactory init
.venv\Scripts\jobfactory doctor
.venv\Scripts\jobfactory check-stealth "Your Current Employer"
```

### 6. （選配）設定 Gmail API OAuth（供 Phase 3 寄信與 Phase 4 收信）
1. 前往 Google Cloud Console 建立專案並啟用 **Gmail API**。
2. 建立 **OAuth 2.0 Client ID（Desktop app）**，下載 JSON 儲存至 `data/secrets/gmail_credentials.json`。
3. 首次執行 `jobfactory inbox-sync` 或 `jobfactory apply --send` 時將自動開啟瀏覽器授權，Token 儲存於 `data/secrets/gmail_token.json`（已 gitignored）。

---

## 完整使用流程（CLI 與 Web Dashboard）

### Step 1：抓取多國職缺、評分並匯出每日推薦清單
```powershell
# 抓取日本（TokyoDev / Japan Dev / JobSpy JP）與台灣（104 / Cake / JobSpy TW）職缺
.venv\Scripts\jobfactory discover --market jp --source tokyodev --limit 20
.venv\Scripts\jobfactory discover --market tw --source jobspy_tw --limit 15

# 執行評分（未填 API Key 時加 --no-llm 使用零成本規則評分；調整薪資門檻後可加 --rescore 重評）
.venv\Scripts\jobfactory score --no-llm
# .venv\Scripts\jobfactory score --rescore --limit 100

# 檢視高分清單並匯出 Markdown（寫入 data/outputs/shortlists/）
.venv\Scripts\jobfactory shortlist --min-score 70
```

### Step 2：為選定職缺生成合規履歷 PDF 與申請信
```powershell
# 自動依市場與 JD 語系生成（英文 ATS CV / 繁中履歷 / 日本履歴書+職務経歴書）並執行 AuditorAgent 審查
.venv\Scripts\jobfactory draft 16 --lang en --no-llm
.venv\Scripts\jobfactory draft 15 --lang ja --no-llm
.venv\Scripts\jobfactory draft 37 --lang zh_tw --no-llm
```
產出檔案位於 `data/outputs/applications/job_<id>_<company>_<lang>/`，審查通過後職缺自動進入 `PENDING_APPROVAL`。

### Step 3：人類審批（CLI 或本地 Web Dashboard）與投遞
```powershell
# 方式 A：啟動本地 Web 審批與 CRM 面板（http://127.0.0.1:8765）
.venv\Scripts\jobfactory dashboard --port 8765

# 方式 B：直接以 CLI 審批或略過
.venv\Scripts\jobfactory approve 16
# .venv\Scripts\jobfactory skip 17

# 執行投遞（依 ChannelEvaluator 自動走 Gmail 草稿 / ATS 預填清單 / Assisted Apply Pack）
.venv\Scripts\jobfactory apply 16 --dry-run
# 確認無誤後可建立 Gmail 草稿（預設）或加上 --send 正式寄出：
# .venv\Scripts\jobfactory apply 16 --send

# 建草稿或產出投遞包後職缺會停在 READY_TO_SUBMIT；你親自寄出／送出後再標記為已投遞：
# .venv\Scripts\jobfactory submitted 16
```
> 只有 `--send` 真正寄出或你執行 `submitted` 後，職缺才會進入 `APPLIED` 並開始 Follow-up 計時；`--dry-run` 不會改動 CRM。

### Step 4：收件匣監控、回信草稿與 Follow-up 提醒
```powershell
# 同步 Gmail 求職回信、自動分類與更新 CRM 狀態、生成日／英／繁中回覆草稿
.venv\Scripts\jobfactory inbox-sync --no-llm

# 查看已同步信件分類
.venv\Scripts\jobfactory inbox-list

# 檢查投遞超過 7 天無回應之職缺並產出禮貌追蹤信草稿
.venv\Scripts\jobfactory followups --days 7
```

### Step 5：每日自動巡邏（Autopilot）、Telegram / Discord 遠端控制與 Docker 部署

```powershell
# 執行一次完整每日巡邏（抓職缺 → 評分 → 匯出清單 → 同步 Gmail → 推播至 Telegram / Discord）
.venv\Scripts\jobfactory autopilot --market all --limit 15
# 預設評分後會為高分職缺開 Agent 評估會議；加 --no-council 可略過

# 註冊 Windows 每日定時排程（預設每天 18:30 自動跑完，下班直接審批）
powershell -ExecutionPolicy Bypass -File scripts\register_windows_schedule.ps1 -RunTime "18:30"

# 啟動 Telegram 個人控制機器人（需在 .env 填入 TELEGRAM_BOT_TOKEN 與 TELEGRAM_ALLOWED_CHAT_ID）
.venv\Scripts\jobfactory telegram-bot
```

#### Docker 24/7 容器化部署（選配，適合 NAS / Linux VPS）
```bash
# 僅啟動 Apple Liquid Glass Web Dashboard（綁定 127.0.0.1:8765）
docker compose up -d --build

# 同時啟動 Dashboard + Telegram 審批 Bot + 12 小時自動巡邏 Autopilot
docker compose --profile bots --profile autopilot up -d --build
```

---

## 測試與開發驗證
```powershell
.venv\Scripts\ruff check src tests
.venv\Scripts\pytest -v
```

## 專案目錄結構
```text
Job-Searcher-Factory/
├── README.md                    # 專案說明、建置與操作手冊
├── WORK_PLAN.md                 # 深度需求分析與分階段開發計畫
├── pyproject.toml               # Python 專案與選用相依套件設定
├── .env.example                 # 環境變數範本
├── config/
│   ├── sources.yaml             # 日／台／英求職平台與搜尋關鍵字
│   ├── scoring_rubric.yaml      # 機會評分權重與硬扣分門檻
│   ├── regions/                 # jp.yaml / tw.yaml / uk.yaml 合規規則
│   └── examples/                # 去識別化之個人檔案與黑名單範本
├── src/job_factory/
│   ├── core/                    # 設定、SQLite ORM、HITL 狀態機、StealthGuard、LLM Client
│   ├── discovery/               # 多國平台 Adapters、去重管線、Markdown 報表
│   ├── agents/                  # EvaluatorAgent、TailorAgent、AuditorAgent
│   ├── documents/               # Jinja2 A4 模板（EN/TW/JP 雙檔）與 Headless PDF 引擎
│   ├── execution/               # ChannelEvaluator、GmailClient、ApplicationDispatcher
│   ├── inbox/                   # CommsAgent 多語回信與 InboxWatcher
│   ├── ui/                      # 本地 HITL Web 審批與 CRM 面板
│   └── cli.py                   # Typer CLI 入口
└── tests/                       # Phase 0–4 單元測試
```
