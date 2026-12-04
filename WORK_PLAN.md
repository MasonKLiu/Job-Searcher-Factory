# Job-Searcher-Factory 工作計畫書（AI 驅動跨國在職轉職自動化工廠）

> **專案定位**：一套專為「**在職中跨國轉職（台灣 / 英國與英語圈 / 日本）**」打造的 **Human-in-the-Loop（人類審批把關）個人求職營運工廠（Career-Ops Factory）**。  
> **核心原則**：情報蒐集與分析全自動、履歷與信件合規客製化、**投遞與回信前必經本人同意**、嚴格防曝光與防 AI 幻覺。

---

## 1. 深度需求拆解：我們真正要解決什麼問題？

如果只看字面，這像是一個「爬蟲 + 自動改履歷 + 自動投遞」腳本；但結合**在職轉職**與**台／英／日跨國求職**的真實情境，真正要解決的是以下 5 個高痛點問題：

1. **在職轉職的高隱私與高風險（Stealth Mode）**
   - **防曝光**：不可誤投現職公司、母子公司、關係企業或已知客戶／合作夥伴（必須內建 `Stealth Blocklist` 強制攔截）。
   - **防名聲受損與防封號**：跨國特定專業圈子很小，海投低品質履歷會直接消耗個人信用；LinkedIn / 104 / BizReach 等平台對全自動腳本風控極嚴，絕不能用暴力海投機器人。
   - **低時間成本**：白天要上班，系統必須把每日數百筆雜訊壓縮成 **5–10 分鐘可審閱決策的高勝率待辦清單**。

2. **「有機會」的精準定義（降低訊噪比）**
   - 不只是關鍵字符合，還必須過濾掉「看得到吃不到」的假機會：
     - **簽證可行性**：英國 Skilled Worker Visa Sponsorship、日本技術・人文知識・国際業務簽證、是否接受海外申請／遠端。
     - **語言門檻**：日本職缺區分「English-only（TokyoDev/Japan Dev）」與「商務日文 N1/N2（Green/BizReach/Wantedly）」。
     - **期望對齊**：薪資區間（跨幣別購買力換算）、職級、遠端／混合／Relocation 條件、公司類型。

3. **各國履歷與求職禮儀的嚴格合規差異（不可一份走天下）**

| 維度 | 台灣（TW） | 英國／英語圈（UK / Global） | 日本（JP 中途採用／転職） |
| :--- | :--- | :--- | :--- |
| **核心文件** | 繁中／雙語現代履歷（1–2 頁） | ATS-Friendly English CV（UK 通常 2 頁）+ Cover Letter | **雙文件缺一不可**：① **履歴書（Rirekisho）** ② **職務経歴書（Shokumu-keirekisho）** |
| **合規禁忌** | 避免冗長自傳，重視具體專案成果與量化 KPI | **嚴禁放照片、年齡、出生日期、性別、婚姻、國籍**（反歧視法規），嚴禁複雜多欄表格破壞 ATS 解析 | 履歴書須符合 JIS 規範（附正式證件照、學經歷年表精確到月、和曆/西曆統一、志望動機）；職務経歴書詳列專案與技術貢獻 |
| **溝通語境** | 直接、務實、強調即戰力 | 成果導向（STAR / XYZ 法則）、英式拼字（UK）與專業簡潔語氣 | 極重視商務敬語（敬語／謙讓語）、報連相禮儀、部分新創先走「Casual 面談（カジュアル面談）」 |
| **主力平台** | 104、Cake、Yourator、LinkedIn | LinkedIn、Indeed UK、Welcome to the Jungle (原 Otta)、Reed、Totaljobs、公司直投 ATS | TokyoDev、Japan Dev、Wantedly、Green、Forkwell、Findy、BizReach、Daijob、LinkedIn JP |

4. **投遞管道異質性（自動評估最佳投遞策略）**
   - 並非所有職缺都適合同一種投遞方式，系統需內建 **Channel Evaluator（管道評估器）**：
     - **Tier 1：Direct Email / 獵頭直寄** → 自動生成客製信件與附件，經你同意後透過 Gmail API 寄出（最穩定、風控最低）。
     - **Tier 2：標準化公司 ATS（Greenhouse / Lever / Ashby / Workday）** → 瀏覽器 Agent 自動填表與上傳客製 PDF，停在送出前截圖供確認（或授權送出）。
     - **Tier 3：高風控封閉平台（104 / LinkedIn Easy Apply / BizReach / Wantedly）** → 產出「一鍵投遞包（專屬 PDF + 客製應徵訊息 + 職缺直連）」，採半自動輔助或手動確認，避免主帳號被封鎖。

5. **投後收件與回覆的閉環管理（Career CRM）**
   - 投遞後會收到大量不同語言的信件（系統確認、面試邀約、技術測驗、補件要求、獵頭 Scout、婉拒信）。
   - 系統需自動監控收件匣、歸檔對應職缺狀態、標記需處理事項、**自動起草符合該國商業禮儀的回覆草稿**，並在超過 N 天無回應時提醒是否發送 Follow-up。

---

## 2. 核心架構決策：Bot Team vs. Agent Team？

### 結論：**採用「混合式工廠架構（Deterministic Bot Backbone + Bounded Agent Team）」**

不建議純 Bot Team，也**強烈反對**做成無結構的純 Agent Swarm（讓多個 Agent 自由對話去爬網站和填表）。原因如下：

| 架構模式 | 優點 | 缺點 | 適用性 |
| :--- | :--- | :--- | :--- |
| **純 Bot Team**（傳統腳本/RPA） | 穩定、低成本、速度快、完全可預測 | 無法理解非結構化 JD、無法依各國規範改寫履歷、表單一改版就壞、無法擬定回信 | 不足（只能做搬運工） |
| **純 Agent Team / Swarm**（全自主多代理） | 彈性極高、能處理非結構化任務 | Token 成本高、延遲長、容易產生履歷幻覺、在職投遞失控風險太高、排程與去重反而容易出錯 | 風險過高、性價比差 |
| **混合工廠架構（推薦）** | **確定性工作交給 Bot，認知判斷交給專精 Agent，關鍵出口交給 Human 審批** | 初期需設計清楚的資料契約（Schema）與狀態機 | **最佳解：穩定、可控、省 Token、可長期運作** |

### 工廠流水線架構（6 大工站分工）

```mermaid
flowchart TD
    SSOT["Master Career Profile (SSOT YAML) + Stealth Blocklist"]

    subgraph S1["工站 1：情報擷取 (Bot Team)"]
        B1["Multi-Region Scrapers\n(JobSpy / API / Playwright)"]
        B2["Normalizer & Deduplicator\n(跨平台去重 + 黑名單過濾)"]
        B1 --> B2
    end

    subgraph S2["工站 2：機會評估 (Agent Team)"]
        A1["Qualification & Scoring Agent\n(專業匹配 × 期望 × 簽證/語言可行性)"]
    end

    subgraph S3["工站 3：合規文件工廠 (Hybrid)"]
        A2["Tailor & Writer Agent\n(依 TW / UK / JP 規範改寫內容)"]
        B3["Deterministic Renderer Bot\n(Typst / RenderCV / HTML-PDF 排版)"]
        A3["Compliance & Fact-Check Agent\n(防幻覺核對 + 各國格式合規檢查)"]
        A2 --> B3 --> A3
    end

    HITL1{{"人類審批閘門 #1\n(同意清單 / 預覽履歷與信件)"}}

    subgraph S4["工站 4：管道評估與投遞執行 (Hybrid)"]
        A4["Channel Evaluator\n(Email / ATS / 平台輔助包)"]
        B4["Email Sender Bot (Gmail API)"]
        A5["Browser Form Agent\n(Playwright / Browser-Use)"]
        B5["Assisted Apply Pack"]
        A4 --> B4
        A4 --> A5
        A4 --> B5
    end

    subgraph S5["工站 5：收件監控與回信閉環 (Hybrid)"]
        B6["Inbox Watcher Bot\n(Gmail API / IMAP)"]
        A6["Comms & Triage Agent\n(分類狀態 + 起草多語回信)"]
        B6 --> A6
    end

    HITL2{{"人類審批閘門 #2\n(確認回信與面試時段)"}}

    CRM[("SQLite / Postgres\nJob & Comms CRM")]

    SSOT --> A1
    SSOT --> A2
    SSOT --> A3
    B2 --> A1 --> CRM
    CRM --> A2
    A3 --> HITL1
    HITL1 -- "同意投遞" --> A4
    B4 --> CRM
    A5 --> CRM
    B5 --> CRM
    CRM <--> B6
    A6 --> HITL2
    HITL2 -- "確認寄出" --> B4
```

### 角色職責速查表

- **Bot Team（確定性工站 — 零幻覺、低成本、排程執行）**：
  1. `Scraper Bots`：定時抓取各國平台職缺、寫入原始表。
  2. `Dedup & Stealth Filter Bot`：URL／公司＋職稱相似度去重、強制剔除在職黑名單與過期職缺。
  3. `PDF Renderer Bot`：將結構化 JSON/YAML 編譯為像素級精準的 PDF（絕不讓 LLM 直接生版面）。
  4. `Email Transport Bot`：透過 Gmail API 讀取收件匣、建立草稿、在審批後正式寄出。
- **Agent Team（專精認知工站 — 嚴格限定輸入輸出 Schema）**：
  1. `Scout / Evaluator Agent`：閱讀 JD，計算匹配分數（0–100）、拆解加分項與風險點（如簽證、語言、薪資落差）。
  2. `Tailor Agent`：只從 `Master Profile` 挑選與重組經歷，依目標國規範（TW / UK / JP）產出客製履歷資料與申請信／Cover Letter。
  3. `Auditor Agent（審查員）`：雙重把關——① **防幻覺檢查**（所有數據與經歷必須能回溯到 SSOT）；② **國別合規檢查**（如 UK 不可有照片／年齡、JP 敬語與年表無誤）。
  4. `Browser Applier Agent`：僅針對標準公司 ATS 表單，使用視覺＋DOM 理解自動填入資料。
  5. `Comms Agent`：分類收件匣信件（面試／測驗／補件／拒絕／獵頭）、更新 CRM 狀態、依對象國籍起草得體回覆。

---

## 3. 開源專案調研與技術選型（不重複造輪子）

| 模組 | 推薦開源參考專案 | 採用策略 | 說明 |
| :--- | :--- | :--- | :--- |
| **職缺擷取（英／全球／部分日）** | [`speedyapply/JobSpy`](https://github.com/speedyapply/JobSpy) (`python-jobspy`) | **直接引用** | Python 開源標竿，一次聚合 LinkedIn、Indeed（含 UK/JP/TW 網域）、Glassdoor、Google Jobs。 |
| **職缺擷取（台／日區域平台）** | 自研輕量 Adapter（參考 `104-job-scraper`、TokyoDev / Japan Dev 公開頁面、Wantedly / Cake API） | **模組化插件** | 統一實作 `BaseJobSourceAdapter` 介面，各平台獨立維護，單站改版不影響整座工廠。 |
| **英文／繁中 ATS 履歷生成** | [`rendercv/rendercv`](https://github.com/rendercv/rendercv)（YAML → Typst → PDF） | **直接引用** | 工程界極受好評的 YAML 驅動排版工具，ATS 友善、版面極乾淨、Git 可版控。 |
| **日本雙文件履歷生成** | [`nao1215/career`](https://github.com/nao1215/career) 或 `Jinja2 + WeasyPrint`（HTML/CSS → PDF） | **參考／整合** | `nao1215/career` 支援單一 YAML 輸出日文「履歴書＋職務経歴書＋英文 CV」；若需微調 JIS 格線與證件照排版，用 `WeasyPrint` HTML 模板彈性最高。 |
| **履歷匹配與關鍵字分析** | [`srbhr/Resume-Matcher`](https://github.com/srbhr/Resume-Matcher) | **參考設計** | 參考其本地優先、JD 關鍵字缺口分析與語意匹配架構。 |
| **表單自動填寫（ATS）** | [`browser-use/browser-use`](https://github.com/browser-use/browser-use) / [`Skyvern-AI/skyvern`](https://github.com/Skyvern-AI/skyvern) + Playwright | **按需引入** | 透過 LLM + 視覺操作解決 Greenhouse / Lever / Workday 等多頁表單；初期先以 Playwright + Browser-Use 為主。 |
| **收件監控與發信** | Gmail API (`google-api-python-client`) / IMAP+SMTP | **直接整合** | 支援標籤過濾（如 `JobFactory/Inbound`）、Thread 追蹤、先建 Draft 審批後寄出。 |
| **編排與 Agent 框架** | Python + `PydanticAI` 或 `LangGraph` + `SQLite` | **核心骨幹** | 強型別 Structured Output 確保 Agent 輸出完全符合資料契約，SQLite 零維運、本地隱私最佳。 |
| **審批與管理介面** | 本地 Web Dashboard（FastAPI + Next.js / Streamlit）＋ Telegram Bot 通知（選配） | **漸進導入** | Phase 1 先有簡潔 Web UI + Markdown 報表即可開工，後期加上手機 Telegram 一鍵審批。 |

> **註**：市面上雖有 `feder-cr/Jobs_Applier_AI_Agent (AIHawk)` 等全自動 LinkedIn 海投專案，但因**在職轉職風控要求極高**，我們只參考其 Profile YAML 結構與表單填寫思路，**不採用其無審批自動海投機制**。

---

## 4. 核心資料模型與專案目錄規劃

### 4.1 單一事實來源（Master Profile SSOT）
所有履歷與回答皆源自本地加密／私有的 `data/profile/master_profile.yaml`（**嚴禁推上公開 Git**）：
- `identity`：多語姓名（中／英／日文漢字＋片假名フリガナ）、聯絡方式、各地區對應電話／地址、證件照路徑（**僅供日本履歴書與需要時使用，UK/US 嚴格遮罩**）。
- `work_authorization`：台灣／英國／日本簽證狀態、是否需要 Visa Sponsorship、最快可到職日（Notice Period）。
- `stealth_blocklist`：現職公司（中英日文別名與網域）、母子公司、獵頭黑名單、禁止投遞關鍵字。
- `preferences`：目標職稱、期望薪資底線（TWD / GBP / JPY）、工作模式（Remote / Hybrid / Onsite）、偏好城市。
- `experiences` / `projects` / `education` / `certifications` / `skills`：每筆經歷附帶 `en` / `zh_tw` / `ja` 基準描述與可驗證量化指標（Metrics）。

### 4.2 職缺生命週期狀態機（Job State Machine）
`DISCOVERED` → `FILTERED_OUT`（黑名單/條件不符）  
`DISCOVERED` → `QUALIFIED`（評分達標，進入推薦清單）  
`QUALIFIED` → `DRAFTING`（生成客製履歷＋申請信）  
`DRAFTING` → `PENDING_APPROVAL`（等待本人審批）  
`PENDING_APPROVAL` → `APPROVED` / `SKIPPED`  
`APPROVED` → `APPLIED`（已透過 Email / ATS / 輔助包投遞）  
`APPLIED` → `REPLIED` → `INTERVIEWING` → `OFFER` / `REJECTED` / `GHOSTED`

### 4.3 建議專案目錄結構
```text
Job-Searcher-Factory/
├── WORK_PLAN.md                 # 本工作計畫書
├── config/
│   ├── sources.yaml             # 各國求職平台與搜尋條件設定
│   ├── scoring_rubric.yaml      # 機會評分權重（專業/薪資/簽證/語言）
│   └── regions/                 # TW / UK / JP 各國合規規則與提示詞
├── data/                        # (加入 .gitignore，純本地保存)
│   ├── profile/
│   │   ├── master_profile.yaml  # 單一事實來源 (SSOT)
│   │   └── stealth_blocklist.yaml
│   ├── factory.db               # SQLite 核心資料庫
│   └── outputs/                 # 依公司與職缺產出的客製 PDF 與信件草稿
├── src/
│   ├── core/                    # DB models, state machine, config, LLM client
│   ├── discovery/               # Bot Team: JobSpy + TW/UK/JP 各站 Adapters + 去重
│   ├── agents/                  # Agent Team: evaluator, tailor, auditor, comms
│   ├── documents/               # Bot Team: RenderCV / 日本履歴書+職務経歴書 PDF 引擎
│   ├── execution/               # Channel evaluator, Gmail sender, Browser-Use/Playwright
│   ├── inbox/                   # Gmail Watcher + Thread matcher + Follow-up scheduler
│   └── ui/                      # FastAPI + Web Dashboard (審批清單 / CRM / 回信區)
└── tests/                       # 單元測試與合規檢查測試 (如 UK 無個資洩漏測試)
```

---

## 5. 分階段實作工作計畫（6 週可落地路線圖）

### Phase 0：地基建設與個人資料建模（✅ 已完成）
- [x] 初始化 Python 專案環境（`uv` / `pyproject.toml`）、Git 與 `.gitignore`（確保個資與 API Key 絕不外洩）。
- [x] 設計並填寫 `master_profile.yaml`（以日本東京為主、台灣為備案，並提供去識別化範本於 `config/examples/`）與 `stealth_blocklist.yaml`（封鎖現職公司與關係企業）。
- [x] 建立 SQLite 資料庫 Schema（`jobs`, `applications`, `documents`, `emails`, `approval_logs`）與強制 HITL 審批狀態機。
- [x] 建立多供應商 LLM Client（支援 fast/strong 分流）與 `jobfactory` CLI 並通過單元測試與 Ruff 檢查。

### Phase 1：多國職缺雷達與智慧篩選工廠（✅ 已完成）
- [x] 實作 `BaseJobSourceAdapter` 與統一職缺 Schema（`RawJob` + 跨平台去重雜湊）。
- [x] 接入第一批高價值來源（日本為主、台灣為備案）：
  - **日本（Primary）**：TokyoDev、Japan Dev、`python-jobspy`（Indeed JP / LinkedIn JP）。
  - **台灣（Backup）**：104、Cake、`python-jobspy`（LinkedIn TW / Indeed TW）。
  - **英國／英語圈（保留擴充）**：`python-jobspy` 設定保留於 `sources.yaml`。
- [x] 實作跨平台去重與 `Stealth Blocklist` 強制過濾器（`DiscoveryPipeline`）。
- [x] 實作 `EvaluatorAgent`（零成本規則評分＋LLM 語意精評）與每日高機會職缺清單輸出（`jobfactory discover` / `score` / `shortlist`）。

### Phase 2：多語言合規履歷與申請信工廠（✅ 已完成）
- [x] 實作 `TailorAgent`（嚴格從 `master_profile.yaml` 依 JD 相關度挑選實績與開源專案，保留 `source_id` 可追溯性，並支援強模型潤飾動機）。
- [x] 建立 **英文 ATS CV**（零照片／零生日反歧視合規）與 **繁體中文現代履歷** Jinja2 A4 HTML→PDF 引擎（本機 Edge/Chrome Headless 渲染）。
- [x] 建立 **日本雙文件 PDF 引擎**：JIS 規格 **履歴書**（西暦一致、フリガナ、志望動機、簽證與入社時期希望欄）＋ **職務経歴書**（職務要約、5 據點與 5 人團隊實績、技術表、OSS）。
- [x] 實作 `AuditorAgent`（防幻覺核對＋禁止誤宣稱 JLPT N2 證照＋UK/TW 禁照禁生日檢查＋日文敬語檢核）與 `jobfactory draft` 指令。

### Phase 3：審批閘門與投遞執行器（✅ 已完成）
- [x] 建立本地審批介面（零外部依賴 Web Dashboard `jobfactory dashboard` ＋ CLI `approve` / `skip`）。
- [x] 實作 `ChannelEvaluator`：自動判定走 **Direct Email**、**ATS 表單（Greenhouse/Lever/Ashby/HERP）** 還是 **平台輔助包（ASSISTED_APPLY_PACK.md）**。
- [x] 整合 Gmail API（`GmailClient` + `ApplicationDispatcher`）：強制驗證 `APPROVED` 狀態與 `StealthGuard`，支援先建草稿、Dry-run 或審批後寄出並自動附加多語 PDF。

### Phase 4：收件匣監控與自動回信閉環（✅ 已完成）
- [x] 實作 `InboxWatcher`：從 Gmail 同步求職信件，依公司名稱自動關聯 CRM 並推進職缺狀態（`INTERVIEWING` / `REPLIED` / `REJECTED`）。
- [x] 實作 `CommsAgent`：自動分類面試邀約／技術測驗／補件／獵頭／系統確認／婉拒，並起草日文商務敬語、英文與繁體中文回覆草稿。
- [x] 實作 Follow-up 提醒（`jobfactory followups --days 7`）與多語追蹤信範本。

### Phase 5：排程自動化、遠端 Bot 控制與容器化（✅ 已完成）
- [x] 實作 `AutopilotRunner`（`jobfactory autopilot` 一鍵執行 `discover → score → shortlist → inbox-sync → 推播`）與 Windows Task Scheduler 註冊腳本（`scripts/register_windows_schedule.ps1`）。
- [x] 串接 **Telegram 雙向互動審批 Bot**（`jobfactory telegram-bot`，嚴格鎖定 `TELEGRAM_ALLOWED_CHAT_ID`，支援手機 Inline 按鈕一鍵 Draft / Approve / Skip）與 **Discord Webhook Embed 推播**。
- [x] 提供 **Docker 容器化部署**（`Dockerfile` 內含 Chromium + `fonts-noto-cjk` 中日字型，與 `docker-compose.yml` 支援 Dashboard + Telegram Bot + Autopilot 24/7 背景運作）。

---

## 6. 開工前需確認的關鍵決策（Kickoff Checklist）

在正式開始 Phase 0 寫程式前，建議先確認以下 5 件事，系統就能一次對準你的真實目標：

1. **你的核心專業領域與目標職位**：例如軟體工程師（前後端／AI／Infra）、PM、設計、數據、商業分析等？
2. **「英領」與跨國具體範圍**：是指英國（UK）為主，還是包含英聯邦英語圈（澳洲、加拿大、新加坡、紐西蘭、愛爾蘭）？以及目前是否需要 **Visa Sponsorship**？
3. **日文程度與日本求職策略**：走「English-only 外商／國際新創（TokyoDev / Japan Dev）」為主，還是具備商務日文（N2/N1）可同步進攻本土日企（Green / Wantedly / BizReach）？
4. **LLM 與執行環境偏好**：預計使用哪家 API（Gemini / OpenAI / Claude / 本地 Ollama）？是否已有專用求職 Gmail 帳號？
5. **審批介面偏好**：偏好本地 Web Dashboard、Markdown 檔案檢視，還是搭配 Telegram / Discord 手機通知一鍵核准？
