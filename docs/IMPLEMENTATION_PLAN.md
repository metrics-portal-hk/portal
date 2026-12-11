# 香港賽馬賠率與值博率分析系統 — 系統設計總綱與技術藍圖

- **專案倉庫**：`metrics-portal-hk/portal`
- **線上存取網址**：https://metrics-portal-hk.github.io/portal/
- **規範依循**：[.agents/rules/hkjc-rules.md](../.agents/rules/hkjc-rules.md)（全站採用香港繁體中文賽馬術語、前後端完全分離、`data/latest_raceday.json` 統一介面、合規請求節流 1.5–3.0 秒隨機延遲、錯誤重試與本地快取）
- **文件定位**：本文件完全依據專案現時正式上線程式碼與參數編寫，涵蓋系統架構、資料清洗與自癒、量化雙引擎、四大彩池算式與紀律、前端介面、三級角色權限與日誌、揮發性臨場數據歸檔、三季實證回測摘要及測試與演進路線圖。

---

## 1. 系統總覽與架構圖（Architecture Overview）

### 1.1 系統架構定位與三階段自動化管線

本系統採用「**Python 3.12 獨立數據爬蟲與量化演算層** ＋ **靜態 JSON／Gzip 資料層** ＋ **零建置純靜態前端儀表板（HTML5／CSS3／ES Modules／Chart.js 4.4.3）**」設計，支援 GitHub Pages 靜態託管（根目錄 [index.html](../index.html) 自動導向 `./web/`，全前端以相對路徑 `../data/` 讀取數據），亦可使用 [server.py](../server.py) 於本機運行並透過 `POST /api/fetch` 在背景觸發爬蟲。

系統於每個香港本地賽馬日（嚴格限定沙田 `ST` 與跑馬地 `HV`，排除所有海外轉播賽）依序運行三階段管線：

```mermaid
flowchart LR
    subgraph Stage1["階段一：賽前排位與事前基準"]
        S1A["HKJC Racecard / 馬匹往績\n試閘・快跳・標準時間・傷患血統"] --> S1B["scraper/run.py (full)\nData Sanitizer 4 條清洗\n+ 16 維 Linear_F 事前推論"]
        S1B --> S1C["data/latest_raceday.json\ndata/history/YYYY-MM-DD.json"]
        S1A --> S1D["live_data_archiver.py\n--mode pre_race"]
        S1D --> S1E["data/live_archive/{season}/\n{date}_{venue}.json.gz"]
    end

    subgraph Stage2["階段二：盤中即時賠率與 T-5 追蹤"]
        S2A["HKJC GraphQL API\n(sp4e_racing_pmPool + racing)\nPlaywright 備援"] --> S2B["scraper/run.py --live-window\n開跑前 5 分鐘每 60s 更新"]
        S2B --> S1C
        S2A --> S2C["live_data_archiver.py --mode live_window\nT-5 黃金區每 30s 全盤口 QIN/QPL 錄製"]
        S2C --> S1E
    end

    subgraph Stage3["階段三：賽後對賬、自癒與覆盤"]
        S3A["HKJC LocalResults\n+ SectionalTime + RaceReportFull"] --> S3B["scraper/run.py --results-only\n5 層防錯配 + 位置Q嚴格邊界解析"]
        S3B --> S1C
        S3A --> S3C["live_data_archiver.py --mode post_race\nT+24h 完整對賬 & 四池派彩"]
        S3C --> S1E
    end

    subgraph Frontend["純靜態前端儀表板 (web/)"]
        F1["三級 SHA-256 登入鎖\n+ Google Sheets 靜默日誌"] --> F2["全場焦點（純事前）\n& R1-RN 單場分析（含 30% 落飛開關）"]
        S1C -.->|"60s 靜默輪詢 / ↻ 重載"| F2
        F2 --> F3["Excel 扮工模式 (Alt+E)\n& 手機 375px 精簡視圖"]
    end
```

### 1.2 目錄樹與模組職責

```text
HKJC/
├── index.html                           # GitHub Pages 根入口（中性 Sign In 標題，自動跳轉 ./web/）
├── server.py                            # 本機靜態伺服器 + /api/fetch（odds-only / results-only / full）
├── scraper/
│   ├── config.py                        # 端點 URL、1.5-3.0s 延遲、TTL、16 天歷史保存常數
│   ├── http_client.py                   # 合規 httpx 用戶端 + 指數退避重試 + cache/ + Playwright 備援
│   ├── run.py                           # 爬蟲主控（--check-raceday / full / --odds-only / --results-only / --live-window）
│   ├── fetch_hkjc.py                    # 快捷 CLI 入口（支援 --odds-only 等參數轉發）
│   ├── import_backtest_history.py       # 歷史回測快取匯入與 16 天存檔重整工具
│   ├── parsers/                         # 9 支專職 HTML / API 解析器
│   │   ├── racecard_parser.py           # 排位表、開跑時間、跑道移欄、輕量本地賽日偵測
│   │   ├── horse_parser.py              # 馬匹近 6 仗與生涯賽績、評分、走位、負馬位解析
│   │   ├── workout_parser.py            # 近期試閘（btresult）與快跳／晨操（trackworkresult）
│   │   ├── odds_parser.py               # GraphQL（WIN/PLA/QIN/QPL＋彩池總額＋oddsDropValue）與 Playwright 備援
│   │   ├── results_parser.py            # 已完賽頭三名與四池派彩（含位置Q嚴格 rowspan 邊界解析）
│   │   ├── sectional_parser.py          # 末段 400m / 200m 分段時間解析（displaysectionaltime）
│   │   ├── incident_parser.py           # 上仗競賽事件摘要（racereportext）與賽後全文報告（racereportfull）
│   │   ├── standard_time_parser.py      # 跑道標準時間表解析與快取查詢
│   │   └── vet_parser.py                # 傷患紀錄、喘鳴症名單與父系／外祖父 7 天靜態快取
│   └── analytics/                       # 10 支特化量化指標計算器（建構 8 維基本面 + 臨場落飛）
│       ├── going_analyzer.py            # 快地 vs 慢地／變化地上名率統計
│       ├── pace_style_analyzer.py       # 沿途走位自動歸類跑法（前領/跟前/居中/後追）與同場步速壓力
│       ├── matrix_analyzer.py           # 場地 × 步速 2×2 交叉矩陣與標準時間差計算
│       ├── race_changes_analyzer.py     # 配備變動（B1/CP1/TT1/B-）、降班首戰與增縮程異動
│       ├── connections_analyzer.py      # 人馬曾勝、騎師強配升級、騎練王牌組合及窄欄／休戰分析
│       ├── incident_closing_analyzer.py # 上仗受阻／走外疊關鍵字與末段追勢標記
│       ├── running_sectional_analyzer.py# 走位與末段衝刺結構對比移欄／場地交叉評分
│       ├── vet_pedigree_analyzer.py     # 180 日傷患、喘鳴風險與父系快慢／泥地血統適應性
│       ├── live_sectional_analyzer.py   # 獨立 30% 臨場落飛模組（60% WIN/PLA 軌跡＋40% QIN/QPL 熱度＋防假飛）
│       └── feature_scorer.py            # 8 維基礎特徵評分、Softmax (τ=6.5) 及雙重過濾 EV 計算
├── analyzer/
│   ├── data_sanitizer.py                # 共用 4 條硬清洗規則與班次推論（infer_race_class）
│   ├── data_validator.py                # 寫檔前 5 層自癒校驗（防未來日期靜默回退 & 位置Q異常）
│   ├── linear_f_engine.py               # 16 維 Z-Score Linear_F 推論、5 維正交共振、環境標籤與止血注碼分配
│   ├── linear_f_model.json              # 已固化之三季 1,965 場 Conditional Logit 係數與先驗分佈檔
│   └── backtest_weights.py              # 本機權重比例回推檢驗工具
├── scripts/
│   └── live_data_archiver.py            # 獨立高頻揮發盤口錄製、T+24h 對賬與賽期擷取工具
├── data/
│   ├── index.json                       # 近 16 天本地賽馬日索引（按日期降序）
│   ├── latest_raceday.json              # 最新本地賽馬日完整 JSON
│   ├── history/YYYY-MM-DD.json          # 滾動保留近 16 天賽馬日檔案
│   ├── horse_cache/                     # 馬匹傷患／血統 7 天靜態快取
│   └── live_archive/                    # gzip 壓縮長線臨場軌跡（{season}/{date}_{venue}.json.gz）及 fixtures_2026_27.json
├── web/
│   ├── index.html                       # 儀表板 SPA 結構（預設 auth-locked 隱藏全部業務元素）
│   ├── css/
│   │   ├── auth.css                     # 全螢幕中性登入鎖樣式
│   │   ├── dashboard.css                # HKJC 官方皇室藍 (#003366) 與金黃 (#D4AF37) 主題及 375px RWD
│   │   └── excel_stealth.css            # Excel 扮工模式桌面試算表皮膚（#217346）
│   └── js/
│       ├── app.js                       # 主狀態控制、4 大區塊統一收摺管理、60s 自動輪詢（保留收摺狀態）、↻ 重載、T-5 倒數
│       ├── ev_engine.js                 # 8 維 3 組權重預設、Softmax、70/30 落飛融合與精選 Top-1 雙重門檻 EV
│       ├── quinella_ref.js              # 共用連贏（方案6）與位置Q（方案4）參考計算、單場/日內結算與前端賽果驗證
│       ├── overview_panel.js            # 純事前「全場焦點」頁籤渲染（0% 臨場落飛，訪客嚴格鎖 R1-R2）
│       ├── review_panel.js              # 單場 5 卡（預設展開可收摺）事前參考／賽後結算與 5 列累計覆盤（含出手場數）
│       ├── table_view.js                # 唯讀排位表、單駒 3 欄明細抽屜、SVG 賠率走勢線、合併摘要指標與本場速覽
│       ├── compare_panel.js             # 2–4 匹並排雷達圖、2×2 場地步速圖表與歷程對照
│       ├── excel_stealth.js             # Excel 扮工模式（Alt+E / 連按兩次 Esc、動態 Favicon、方向鍵導覽）
│       ├── bet_tracker.js               # 個人模擬／實戰注單 localStorage 記錄與獨立盈虧統計
│       ├── manual_fetch.js              # admin 專屬「更新即時賠率」（本機 /api/fetch 或雲端 workflow_dispatch）
│       ├── auth.js                      # 三級 SHA-256 隨機鹽值登入鎖與角色權限控管（admin / standard / preview）
│       └── access_logger.js             # Google Sheets Apps Script 非阻塞靜默訪問與登入日誌（零密碼）
├── .github/workflows/
│   ├── hkjc-auto-update.yml             # 線上儀表板排程更新（賽前 / 臨場 60s / 賽後覆盤）
│   └── archive_live_odds.yml            # 獨立揮發性臨場盤口與 T+24h 對賬歸檔排程
└── tests/
    └── test_analytics.py                # 核心解析、清洗、防錯配自癒、模型與權限單元測試（23 項測試）
```

---

## 2. 資料擷取、4 條清洗規則與 5 層自癒防呆（Data Pipeline & Self-Healing）

### 2.1 合規擷取與快取架構

- **請求節流與重試**：[http_client.py](../scraper/http_client.py) 強制每次對 HKJC 伺服器請求間隔 `1.5–3.0` 秒隨機延遲（`MIN_DELAY_SEC = 1.5`, `MAX_DELAY_SEC = 3.0`），遇逾時或短暫 HTTP 錯誤採指數退避最多重試 `3` 次（`RETRY_BACKOFF_BASE_SEC = 2.0`）。
- **本地與滾動快取**：
  - HTTP 回應依資源穩定度分級快取於 `cache/`（標準時間與歷史分段 `30 天`、傷患檔案 `7 天`、馬匹資料 `24 小時`、試閘快跳 `12 小時`、排位表 `2 小時`、即時賠率 `60 秒`）。
  - 馬匹血統與獸醫紀錄額外快取於 `data/horse_cache/`（`7 天`有效期），避免重複請求。
  - 歷史賽事以 `data/history/YYYY-MM-DD.json` 滾動保留 **16 天**（`HISTORY_RETENTION_DAYS = 16`），並自動產生降序索引 `data/index.json`。
- **嚴格限定本地賽日**：`detect_local_raceday_lightweight` 僅於賽馬場為 `ST`（沙田）或 `HV`（跑馬地）時放行；遇到無本地賽事或僅有海外轉播賽（`S1`、`S2` 等）時，工作流程在 15 秒內安全結束（exit code `0`）。

### 2.2 Data Sanitizer 4 條硬清洗規則（`analyzer/data_sanitizer.py`）

所有爬蟲與回測推論均共用 [data_sanitizer.py](../analyzer/data_sanitizer.py) 執行以下 4 條硬規則（外加籠統「讓賽」班次推論 `infer_race_class`，依評分區間如 `40-0` → 第五班、`60-40` → 第四班、`80-60` → 第三班、`100-80` → 第二班等精準還原）：

1. **平頭馬（Dead-Heat）名次補救（`rescue_dead_heat_rank`）**：
   - 當非退出馬匹 `rank` 為 `None` 時，使用正規表達式 `^\s*(\d+)` 自 `rank_text` 提取真實名次（例如 `"2 平頭馬"` $\rightarrow$ `rank = 2`），並標記 `is_dead_heat = True`。
2. **物理異常分段時間過濾（`is_valid_sectional`）**：
   - 嚴格檢查末段時間物理合理區間，凡違反以下任一條件即視為異常雜訊、不納入特徵計算：
     - `last_400m_sec` $\notin [20.8, 30.0]$
     - `last_200m_sec` $\notin [10.2, 16.5]$
     - 中段 200 米（`last_400m_sec - last_200m_sec`）$\notin [9.5, 16.0]$
     - 負於頭馬 `> 15.0` 馬位但末段 400m 名次卻排前 3（`last_400m_rank <= 3`）之矛盾紀錄。
3. **全天候泥地偏慢場地校正（`sanitize_going_category`）**：
   - 凡 `surface` 含「全天候」且官方 `going` 含「封」、「濕」、「慢」、「軟」任一字眼，一律強制歸類為 `going_category = "slow"`。
4. **真實競賽事件與 90 日健康紅燈（`extract_incident_signals`）**：
   - 停用早年具 68.8% 偏差的舊種子快取；直接從馬匹賽前 `incident_text` 與公開傷患紀錄（嚴格僅取 `< rd_date` 紀錄）提煉：
     - **上仗受阻（`is_unlucky_last`）**：上仗負馬位 `<= 4.5` 且文字命中 `難以望空|受困|受擠迫|勒避|失蹄|沒有遮擋下走外疊|走大外疊|跌掉馬鞭|失去平衡|被碰撞|受妨礙`；若上仗末段 400m 排前 4 名得 `unlucky_score = 1.5`，否則 `1.0`。
     - **90 日內健康／退出紅燈（`has_vet_red_90d`）**：90 日內命中 `氣管內有很多血|流鼻血|喘鳴症|心律不正常|著令退出|不良於行|必須試閘及格` 或名次出現 `WV`。

### 2.3 防止未來日期靜默回退的 5 層自癒防呆機制

針對香港賽馬會 `LocalResults` 頁面在查詢未來賽日或未開跑場次時「不回傳 404，而是靜默回退顯示最近已完賽場次」的特性，系統建立從後端到前端共 **5 層縱深防護**：

1. **層級 1 — 時間閘門（`is_race_eligible_for_results`）**：比對香港時間（`UTC+8`），凡賽馬日日期晚於今日，或當日尚早於 `scheduled_post_time_hkt + 3 分鐘`，直接跳過賽果與分段抓取，強制 `is_finished = False`。
2. **層級 2 — 頁面日期與馬場強校驗（`extract_result_page_date_venue`）**：解析 `LocalResults` HTML 前先移除 `<select>`、`<option>`、`<nav>`、`<footer>` 等頁首頁尾導覽雜訊，再從頁面主內容標題（如 `賽事日期: DD/MM/YYYY 沙田/跑馬地`）核對日期與馬場代碼（`ST`/`HV`），不符即丟棄並輸出 `[GUARD]` 警告。
3. **層級 3 — 馬名／馬號交叉核對（`verify_result_horses_match`）**：比對賽果頭三名之 `saddle_no` 是否對應排位表同號馬匹的繁簡歸一馬名（`normalize_horse_name`）與品牌烙號（`brand_no`），任一不符即拒絕寫入。
4. **層級 4 — 寫檔前自我檢測與自動更正（[data_validator.py](../analyzer/data_validator.py) `validate_and_heal_raceday`）**：所有寫入 `data/latest_raceday.json` 或 `data/history/*.json` 的資料必須經此函式掃描並修復 4 類異常（異常 A 未來場次誤標完賽、異常 B 馬名錯配、異常 C 派彩與頭馬／位置Q 矛盾、異常 D 誤植賽果頁終賠），並同步校正 `finished_races` 計數。
5. **層級 5 — 前端渲染最後防線（[quinella_ref.js](../web/js/quinella_ref.js) `isValidRaceResult`）**：前端判斷場次是否已完賽前，再次逐一比對 `actual_result.top3` 與本場 `horses` 的馬號和歸一馬名；任何錯配場次一律視為未完賽，禁止顯示頒獎台、賽後派彩或納入日內累計覆盤。

### 2.4 官方「位置Q（`quinella_place`）」派彩嚴格邊界解析與校驗

- **爬蟲解析（[results_parser.py](../scraper/parsers/results_parser.py)）**：解析派彩表時嚴格以第 0 欄彩池名稱與 HTML `rowspan` 計數控制讀取範圍；當進入 `位置Q`（或 `QuinellaPlace`）且遭遇下一個彩池標題（如 `二重彩`、`單T`、`三重彩`、`四連環`、`四重彩`、`孖寶` 等）或 `rowspan` 結束時立刻終止，並以升序 `"a-b"` 鍵值寫入 `dividends.quinella_place`（絕不覆寫已存在鍵值），徹底杜絕「二重彩派彩覆寫位置Q」的跨池污染。
- **驗證器校驗（[data_validator.py](../analyzer/data_validator.py)）**：異常 C 區塊檢查 `dividends.quinella_place` 中每個組合皆須屬於該場頭三名（含平頭／有派彩馬號），且於非平頭頭馬場次驗證 `qpl[a-b] < qin[a-b]`；異常鍵值即時自動清除。

---

## 3. 量化評分雙引擎與精準參數表（Modeling & Weights）

系統嚴格區分**純事前推論引擎**與**單場互動調權／臨場引擎**，兩者各司其職、互不污染：

### 3.1 引擎 A：純事前 `Linear_F` 16 維同場 Z-Score Conditional Logit 模型

依據 [linear_f_model.json](../analyzer/linear_f_model.json) 與 [linear_f_engine.py](../analyzer/linear_f_engine.py)，此模型於 3 季 `1,965` 場（`203` 個本地賽馬日）以帶 L2 正則化（`lambda_opt = 0.05`）的 Conditional Logit 擬合固化（樣本外評估 Log-Loss `2.26763`，全樣本 `2.26126`）。

每項原始特徵皆先在同場出賽馬匹間進行 Z-Score 標準化並截斷於 $[-3.0, +3.0]$（缺值或樣本不足 2 匹填 `0.0`），計算線性效用 $u_i = \sum_{k=1}^{16} \theta_k z_{i,k}$ 後以 Softmax 轉換為純事前勝率 `pre_race_win_prob`、合理賠率 `pre_race_fair_odds` 與值博率 `pre_race_ev`。**嚴格包含 0% 臨場落飛，專供「全場焦點」頁籤與單場事前基準比對鎖定使用。**

| # | 特徵鍵名（`feature_names`） | 特徵定義與計算口徑（嚴格 `< rd_date`） | 固化係數 $\theta_k$ |
|---:|---|---|---:|
| 1 | `f_recent6_form` | 近 6 仗名次得分（55%）與負於頭馬距離分（45%，上限 12 馬位），按 $0.8^k$ 指數衰減加權 | `+0.322128` |
| 2 | `f_last_beaten` | 最近一仗負於頭馬馬位之負數（$-\min(12.0, \text{beaten\_lengths})$） | `+0.191618` |
| 3 | `f_sec400_z` | 近 3 仗經清洗末段 400m 時間相對跑道標準時間差（$- \Delta t$），按 $0.8^k$ 衰減加權 | `+0.051135` |
| 4 | `f_sec200_kick` | 近 3 仗末段 200m 絕對速度與相對中段 200m 加速差：$0.65(12.0 - t_{200}) + 0.35(t_{\text{mid200}} - t_{200})$ | `+0.048934` |
| 5 | `f_unlucky_last` | 上仗負馬位 `<= 4.5` 且競賽事件受阻／走外疊（末段 400m 前 4 名為 `1.5`，其餘受阻為 `1.0`） | `+0.048165` |
| 6 | `f_vet_red_90d` | 近 90 日內有流鼻血、氣管多血、喘鳴、心律不正、著令退出 `WV` 等紅燈紀錄（二元指標；同時作正交候選硬剔除） | `+0.015387` |
| 7 | `f_career_bleed_roar` | 生涯曾出現喘鳴症或流鼻血紀錄之二元風險指標 | `+0.009946` |
| 8 | `f_rail_draw_bias` | Point-in-Time `馬場\|場地\|途程區間\|移欄\|檔位區間(內1-4/中5-8/外9+)` 歷史上名率先驗（`rail_draw_rates`） | `+0.169670` |
| 9 | `f_pace_style_fit` | 早段走位平均比例與同場領放步速壓力交互：$(0.5 - r_{\text{early}}) \times (\text{pace\_pressure} + 4.0 \times \text{front\_edge})$ | `+0.125968` |
| 10 | `f_cd_going_apt` | 貝葉斯平滑（`m = 6`）混合前 3 名率：`0.50` 同場地同程快慢 ＋ `0.25` 同快慢場地 ＋ `0.25` 同場地同程 | `+0.057731` |
| 11 | `f_jockey_90d` | 騎師近 90 日滾動勝率／上名率混合先驗（`jockey_90d_rates`） | `+0.177637` |
| 12 | `f_trainer_90d` | 練馬師近 90 日滾動狀態先驗（`trainer_90d_rates`） | `+0.045979` |
| 13 | `f_jt_combo_365d` | 騎練近 365 日黃金組合：65% 三季先驗（`jt_365d_rates`）＋ 35% 即時資料庫貝葉斯平滑（`m = 15`） | `+0.094585` |
| 14 | `f_class_drop` | 本場班次數字減上仗班次數字（降班如三班落四班為 `+1.0`） | `+0.018094` |
| 15 | `f_weight_relief` | 較上仗減磅幅度（50%）＋ 相對同場平均負磅減幅（50%），以 10 磅作標準比例單位 | `+0.016785` |
| 16 | `f_layoff_fresh` | 距離上仗休戰日數分段鮮度：14–45 日 `+1.0`、`< 14` 日 `+0.2`、46–75 日 `0.0`、`> 75` 日 `-1.0` | `-0.031079` |

### 3.2 引擎 B：單場互動 8 維恆常基礎 ＋ 30% 臨場落飛動態權重

依據 [ev_engine.js](../web/js/ev_engine.js) 與 [feature_scorer.py](../scraper/analytics/feature_scorer.py)，單場分析頁面（`R1–RN`）預設採「**實戰優選**」，並開放單選切換「**著重近況**」或「**著重場地**」（已永久移除早年舊版「著重評分」模式），配合固定 Softmax 溫度參數 **$\tau = 6.5$**（`DEFAULT_TEMPERATURE = 6.5`）將分數轉換為勝率、合理賠率與值博率 `EV = P_model × WinOdds - 1`。所有賠率嚴格鎖定為馬會官方唯讀數據。

| 恆常基礎維度（0–100 分制） | 實戰優選（預設） | 著重近況 | 著重場地 | 來源指標與核心邏輯 |
|---|---:|---:|---:|---|
| 1. **評分優勢**（`rating`） | **25%** | 10% | 10% | 現時評分對比上次贏馬評分、降班首戰加權 |
| 2. **近 6 仗勢頭**（`form`） | **30%** | **25%** | 10% | 近期名次、負馬位衰減與人馬騎練狀態加權 |
| 3. **走位與末段衝刺**（`running_sectional`） | 10% | 15% | 15% | 近 3 仗走位與末段 400m 時間對比移欄及快慢場地 |
| 4. **健康與血統**（`vet_pedigree`） | 5% | 5% | 10% | 180 日傷患／喘鳴風險懲罰與父系／外祖父場地血統適應 |
| 5. **擅長場地**（`going`） | 10% | 10% | **20%** | 對應快地（好至快／好）或慢地／變化地上名率表現 |
| 6. **步速矩陣**（`pace_matrix`） | 10% | 5% | 15% | 2×2 標準時間步速交叉表現與本場同場步速契合度 |
| 7. **試閘與快跳**（`trackwork`） | 5% | **20%** | 10% | 近期試閘走勢、快跳締速與配備變動（B1 / CP1 / TT1 等） |
| 8. **檔位與同程**（`draw_distance`） | 5% | 10% | 10% | 馬場排檔統計、窄欄內檔優勢、同程戰績與增縮程 |
| **總和** | **100%** | **100%** | **100%** | 溫度參數固定 $\tau = 6.5$ |

- **獨立「啟用臨場落飛模組（30% 動態權重）」**（[live_sectional_analyzer.py](../scraper/analytics/live_sectional_analyzer.py)）：
  - **關閉時**：綜合分 $= 100\%$ 當前選定 8 維恆常基礎分。
  - **開啟時**：綜合分 $= 0.70 \times \text{恆常基礎分} + 0.30 \times \text{臨場落飛模組分}$（`live_odds_module.module_score`）。
  - **模組內部結構**：**60%** 獨贏／位置賠率軌跡與跌幅（`opening -> mid -> latest`；急跌 $\ge 20\%$ 標示「急跌落飛」、跌幅 $10\%\text{–}19\%$ 標示「有飛到」、位置低於獨贏 22% 標示「位置有飛」）＋ **40%** 連贏（`QIN`）／位置Q（`QPL`）多彩池資金熱度與「防假落飛過濾」；當歷史賽日或尚未開售連贏池時，自動安全降級為 100% 獨贏／位置軌跡計算。

### 3.3 5 維市場低估正交共振分（`ortho_score`）

[linear_f_engine.py](../analyzer/linear_f_engine.py) 另依實證中市場吸收較慢的 5 項正交訊號以固定比例線性合成，再作同場標準化 Z-Score 輸出 `ortho_score`（與 `ortho_rank`）：
- `f_pace_style_fit`（步速跑法契合）：**35%**
- `f_rail_draw_bias`（移欄檔位偏差）：**25%**
- `f_weight_relief`（減磅與輕磅優勢）：**15%**
- `f_unlucky_last`（上仗受阻反彈）：**15%**
- `f_class_drop`（降班首戰優勢）：**10%**
- **事前正交候選門檻**：`ortho_score >= 0.85`、非 `has_vet_red_90d`、`pre_race_win_prob >= 8%` 且 `win_odds <= 35.0`。

---

## 4. 四大彩池算式、止血紀律與場次環境標記（Betting Formulas & Discipline）

### 4.1 獨贏／位置精選低頻止血紀律

依據 [ev_engine.js](../web/js/ev_engine.js)、[review_panel.js](../web/js/review_panel.js)、[feature_scorer.py](../scraper/analytics/feature_scorer.py) 與 [linear_f_engine.py](../analyzer/linear_f_engine.py)，為壓低無效高頻出手並聚焦高把握機會，正值博與半冷高值博採取**嚴格過濾 ＋ 單場 Top-1 純位置**紀律：
- **正值博率精選門檻**：模型估算勝率 **$\ge 15.0\%$**（`EV_MIN_WIN_PROB = 0.15`）、官方獨贏賠率 **$\le 10.0$**（`EV_MAX_ODDS = 10.0`）且值博率落於 **$+5.0\% \le \text{EV} \le +60.0\%$**，單場**僅取 EV 最高第 1 匹（Top-1）**。
- **半冷高值博精選門檻**：官方獨贏賠率 **$6.0 \le \text{Odds} \le 15.0$**、模型估算勝率 **$\ge 12.0\%$** 且值博率落於 **$+15.0\% \le \text{EV} \le +80.0\%$**，單場**僅取 EV 最高第 1 匹（Top-1）**。
- **徽章與候選篩選**：
  - `實力值博`：通過正值博精選門檻且屬 Top-1 者（純位置 `$40P`）。
  - `半冷高值博`：通過半冷精選門檻且屬 Top-1 者（純位置 `$30P`）。

| 策略名稱 | 選馬與觸發門檻 | 單場數量上限 | 注碼紀律（基本單位 `$10`；`<= 6` 匹少馬場位置轉純獨贏） | 覆盤結算規則 |
|---|---|---|---|---|
| **模型首選** | 全場當前模型勝率第 1 名（維持不變） | 1 匹 | 僅於 **`odds < 6.0x` 投 `$10W + $30P`**（`$40`）；若 `>= 6.0x` 列「高賠觀望」投入 **`$0`** | 頭馬得 `1×Win + 3×Pla`；位置得 `3×Pla` |
| **正值博率** | `勝率 >= 15%`、`賠率 <= 10.0x`、`EV ∈ [+5%, +60%]` | **Top-1 單匹** | **純位置 `$40P`**（`$0W + $40P`）；未達標顯示「無高把握精選・本場觀望（$0）」 | 跑入三甲即按官方位置派彩 × 4 結算 |
| **半冷高值博** | `6.0–15.0x`、`勝率 >= 12%`、`EV ∈ [+15%, +80%]` | **Top-1 單匹** | **純位置 `$30P`**（`$0W + $30P`）；未達標顯示「無精選半冷・本場觀望（$0）」 | 跑入三甲即按官方位置派彩 × 3 結算 |
| **少馬特別規則** | 有效出賽馬匹 `<= 6` 匹 | — | 馬會位置彩池僅派前 2 名時，原本位置注碼自動轉為純獨贏（`$40W` 或 `$30W`） | 依官方獨贏派彩乘以單位數結算 |

### 4.2 「連贏投注參考（方案 6）」與「位置Q投注參考（方案 4）」共用算式與結算口徑

[quinella_ref.js](../web/js/quinella_ref.js) 為單場參考卡、全場焦點標籤、Excel 頂欄摘要與每日累計覆盤共用之**唯一計算真源（Single Source of Truth）**：

1. **前 2 名單注配搭選馬算式**（嚴格只取最高分前 2 名 `#A × #B` 單注 `$10`，實證拒絕 3 馬複式）：
   $$q_i = \frac{1 / \text{WinOdds}_i}{\sum_{j \in \text{active}} (1 / \text{WinOdds}_j)}, \qquad s_i = 1.075 \ln(q_i) + 0.03 \cdot \text{ortho\_score}_i$$
2. **連贏投注參考（方案 6 — 彩池分流嚴選）規則**：
   - **精選出手條件（投入 `$10` 並計入日內累計覆盤）**：有效馬匹 `>= 2` 匹、(`第一班` / `第二班` OR `第五班` OR `7–10 匹少馬` OR `新馬/分級賽`) **且** `min_win_odds <= 4.5`。
   - **觀察場次（投入 `$0`、不計入日內累計盈虧）**：其餘常規三／四班場次或 `min_win_odds > 4.5` 混戰場，仍保留顯示 `#A × #B` 與賽後官方派彩供觀察，明確標示「非核心班次・僅供觀察（投入 $0）」或「混戰觀望（大熱 >4.5x・投入 $0）」。
   - 完賽結算：升序組合鍵比對 `actual_result.dividends.quinella`。
3. **位置Q投注參考（方案 4 — 不採用過擬合區間條件）規則**：
   - **精選出手條件（投入 `$10` 並計入日內累計覆盤）**：有效馬匹 **`>= 7` 匹**、`非第四班`、排除「`第三班 13–14 匹草地`」，**且** `min_win_odds <= 4.5`。
   - **觀察場次（投入 `$0`、不計入日內累計盈虧）**：`<= 6` 匹標示「少馬不設位置Q（<=6匹・投入 $0）」；第四班、三班滿閘草地或 `>4.5x` 混戰標示「觀察觀望（投入 $0）」或對應環境觀察標籤，仍顯示 `#A × #B` 與賽後官方位置Q派彩供對照。
   - 完賽結算：升序 `"a-b"` 鍵比對 `actual_result.dividends.quinella_place`（僅於精選可投場次且具官方位置Q派彩時納入日內累計出手數與 ROI）。

### 4.3 場次高勝算環境瘦身定義與擁擠地雷標記（`analyzer/linear_f_engine.py`）

- **核心高勝算環境標籤**（JSON 鍵名 `race_tags.soft_spots`，已將 `單頭領放` 降格至同場步速預測欄，不納入高勝算主環境）：
  - `一二班高班局`（一班、二班）、`少馬清晰局`（`7–10` 匹出賽）、`沙田泥地局`（沙田全天候跑道）、`第五班觀察`（第五班雙強結構）、`新馬/分級賽`。
- **擁擠地雷與風險旗標（`race_tags.minefields` 與單駒 `risk_flags`）**：
  - `谷草內檔過熱警號`：跑馬地草地 `1000–1200m`、排 `1–5` 檔、早段走位前置且位列市場前 3 熱門（三季實證虧損極嚴重）。
  - `三四班大混戰`：第三／四班且滿閘（`>= 13` 匹）或含 `>= 2` 匹初出／無往績馬。
  - `少馬只派2位`：出賽 `<= 6` 匹。
  - `冷門獨贏禁區`（`>= 15.0x`）、`90日健康紅燈`（90 日內嚴重傷患或退出紀錄）。

---

## 5. 前端介面規格與 UX 設計原則（UI/UX & Stealth Mode）

### 5.1 核心頁面佈局與互動規範

1. **純事前「全場焦點」分頁（[overview_panel.js](../web/js/overview_panel.js)）**：
   - 置於頂部分頁列最左側，採用單行粗體 **`全場焦點`**（已移除舊版 `R0` 編號）。
   - 嚴格鎖定純事前 16 維 `Linear_F` 與 5 維正交共振數據（完全 0% 臨場落飛），切換單場權重預設或 30% 臨場落飛開關均不影響本頁數值；內含 4 組快捷篩選膠囊（「全部焦點／僅看高勝算環境／僅看首選 <6x／隱藏地雷馬」）及「連贏／位置Q 參考」標籤。
2. **單場分頁（`R1–RN`）與單一訊號綠點規則（[app.js](../web/js/app.js)）**：
   - 分頁副標呈現真實香港班次（例如 `1200m 四班`、`1600m G1`）與完賽灰色微圓點。
   - **右上角亮綠點（`.tab-signal-dot.sig-green`）單一觸發條件**：直接呼叫 `evaluateModelTopPickBet`，**僅當該場「模型首選」實際會落注（`odds < 6.0` 且總建議注碼 `> 0`）時才亮燈**，並隨權重預設、場地模擬與 30% 臨場開關即時更新；訪客權限第 3 場起保持 🔒 上鎖且零標記。
3. **單場 4 大區塊統一收摺架構與聚焦預設（[index.html](../web/index.html) + [app.js](../web/js/app.js)）**：
   - 進入單場時依預設狀態展開／收摺，切換場次、登入或更換賽馬日時重設為預設；**60 秒背景自動輪詢與 `↻` 內嵌重載必須完整保留使用者當前手動展開／收摺狀態**：
     1. **本場摘要指標**（`summary`，預設 **收摺 `false`**）：將 4 張 KPI 卡片（`#kpiGrid`）與 **本場速覽**（`#raceQuickBrief`）合併納入 `#kpiCollapseBody`，單行切換列 `#kpiToggleBtn` 維持不折行不溢出（含 `375px` 窄螢幕）。
     2. **賽後覆盤與策略回顧／本場策略與投注參考**（`review`，預設 **展開 `true`**）：置於 `#reviewToggleBtn`＋`#reviewBody` 內，一進場即可檢視策略結論與參考組合。
     3. **排位表與值博率總覽**（`racecard`，預設 **收摺 `false`**）：以 `#racecardToggleBtn` 包覆工具列、提示與排位主表（從全場焦點點選馬匹跳轉時例外自動展開）。
     4. **個人注單與實際盈虧記錄器**（`betTracker`，預設 **收摺 `false`**）：以 `#betTrackerToggleBtn` 包覆整個個人注單面板，新增注單時自動展開。
4. **5 張策略與投注參考面板及 5 列累計覆盤（[review_panel.js](../web/js/review_panel.js)）**：
   - `#reviewSection`（`#reviewBody` 內）採「上 3 卡＋下 2 卡」排版：上排為 `模型首選`、`正值博率`、`半冷高值博`；下排為 `連贏投注參考`、`位置Q投注參考`。
   - **已完賽場次**：底部 `.day-summary-bar` 呈現 **5 列「本日已完賽累計覆盤」**，全部策略一律明確顯示 **`出手 X / Y 場`**、命中次數／命中率 %、總投入、總派彩、淨盈虧與 ROI%。
5. **全站文案潔淨紀律**：
   - 前端顯示文本、標題、Tooltip 與並排說明維持純淨香港繁體賽馬術語，不顯示後端內部實驗代號或未經轉化的技術參數標籤。
6. **高頻即時體驗與單駒深度檢視**：
   - 頂部採無框無膠囊細字狀態列，於 `賠率更新：時間` 右側直接內嵌旋轉重載按鈕 `↻`（強制 `?t=Date.now()` 略過快取）；凡當日尚有未完賽場次，自動啟用 **60 秒背景靜默輪詢** 與 `T-5 高頻追蹤中` 動態呼吸燈倒數。
   - 排位表採唯讀官方 WIN/PLA 賠率＋內嵌 SVG 賠率走勢折線圖；每列異動訊號優先排序最多顯示 2 個＋`(+N)` 收合，點擊任意馬匹列展開 3 欄單駒抽屜；勾選 2–4 匹展開 Chart.js 雷達圖與 2×2 步速矩陣並排對比。
   - 支援瀏覽器 `localStorage` 獨立個人注單與盈虧記錄器（[bet_tracker.js](../web/js/bet_tracker.js)）。

### 5.2 Excel 扮工模式（Office Stealth Mode）與手機 `375px` RWD

- **Excel 扮工模式（[excel_stealth.js](../web/js/excel_stealth.js) + [excel_stealth.css](../web/css/excel_stealth.css)）**：
  - 透過右上角按鈕、`Alt + E` 或 `420ms` 內連按兩次 `Esc` 無縫切換並記憶於 `localStorage`（`hkjc_excel_stealth_v1`）。
  - 自動切換分頁標題為 `Q4_Performance_Matrix_2026.xlsx - Excel` 及 Excel 綠雙色 Favicon；提供 Excel 功能區（Ribbon）、`A1` 名稱方塊與 `fx` 公式列、鍵盤方向鍵移動綠色儲存格選取框、C 欄紅／橘三角懸停批註框。
  - 底部工作表分頁列左側為粗體 `全場焦點`，右側依序為 `R1_Data..RN_Data`；頂部資訊列同步呈現 `連贏投注參考` 與 `位置Q投注參考` 即時結算摘要，並比照正常模式預設收摺 4 張 KPI 卡片與支援點擊展開切換。
- **手機 `375px` 響應式排版（[dashboard.css](../web/css/dashboard.css)）**：
  - 窄螢幕自動精簡主排位表為 5 個核心欄（馬號/馬名、賠率＋走勢、模型勝率、值博率 EV、核心標籤），4 組統一收摺切換條保持單行截斷對齊不折行不溢出，`.review-pair-grid` 與 `.review-strategies-grid` 轉單欄堆疊，確保全域零橫向捲動溢出。

---

## 6. 三級角色權限與靜默訪問日誌（Access Control & Logging）

### 6.1 SHA-256 隨機鹽值前端登入鎖（`web/js/auth.js`）

- 未通過認證前 `<body class="auth-locked">` 強制隱藏所有業務 DOM，分頁標題僅顯示中性 `Workspace Portal - Sign In` 與中性 `WP` 圖示。
- 帳號驗證完全採用隨機 32 字元 Hex 鹽值（`salt`）＋ `window.crypto.subtle.digest("SHA-256", `${salt}:${username}:${password}`)` 比對，**原始碼與技術文件嚴禁出現任何明文密碼或個人帳號**。勾選「保持登入 7 天」存於 `localStorage`（有效期 7 天），其餘存於 `sessionStorage`（24 小時）。

| 功能／數據權限 | `admin`（完整管理） | `standard` / `user`（一般會員） | `preview`（訪客預覽・免登入按鈕） |
|---|---|---|---|
| **登入方式** | 帳號密碼（SHA-256 驗證） | 帳號密碼（SHA-256 驗證） | 點擊「訪客預覽（免登入）」一鍵進入 |
| **可看賽馬日範圍** | 開放近 16 天全部已載入真實賽馬日 | **開放最新 2 個賽馬日切換**（含 URL 參數越權自動回退防護） | **鎖定最新 1 個賽馬日**（停用下拉切換） |
| **開放場次** | 第 1 場至最後一場 + 全場焦點 | 第 1 場至最後一場 + 全場焦點 | **僅開放第 1 場與第 2 場**；R3 起及 `R3_Data` 起分頁全部上鎖 🔒 且不渲染數據 |
| **模型權重係數** | 顯示 8 維百分比明細＋30% 動態比例 | **徹底隱藏**權重百分比（含公式列及抽屜明細） | **徹底隱藏**權重百分比 |
| **日內覆盤範圍** | 全日已完賽場次累計（5 列） | 全日已完賽場次累計（5 列） | **嚴格僅計第 1–2 場**（`maxAllowedRaceNo = 2`）；全場焦點亦僅顯示頭 2 場 |
| **手動更新／Token** | 開放單一一鍵「更新即時賠率」（`odds-only`）與 Token 管理 | **完全隱藏**管理按鈕與 Excel 刷新鈕 | **完全隱藏**管理按鈕；右上角顯示「切換／登入帳號」 |

### 6.2 Google Sheets 靜默訪問日誌（`web/js/access_logger.js`）

- 透過非阻塞 Fire-and-forget `POST`（`mode: "no-cors"`、`keepalive: true`、`Content-Type: text/plain;charset=utf-8"`）寫入 Apps Script 端點，完全不影響登入或頁面轉場。
- **7 個傳送欄位**：
  - `event`：`login_success`、`login_failed`、`guest_preview`、`session_resume`（透過 `sessionStorage` 旗標限制同一分頁僅記一次）、`logout`
  - `role`：`admin` / `standard` / `preview` / `unknown`
  - `username`：輸入帳號（訪客填 `"guest"`；**嚴禁記錄或傳送任何密碼明文**）
  - `device`（OS / Browser）、`screen`（解析度）、`ip`（`api.ipify.org` 1500ms `AbortController` 逾時保護並快取於 `sessionStorage`，失敗回退 `"unavailable"`）、`page`（當前路徑與是否 `[stealth]`）

---

## 7. 長線揮發性臨場數據歸檔與自動化排程（Live Archiver & GitHub Actions）

### 7.1 `scripts/live_data_archiver.py` 四種執行模式與 Gzip Schema

鑑於馬會在賽事開跑後便會清除盤中位置賠率（`PLA`）、連贏（`QIN`）及位置Q（`QPL`）完整雙向矩陣，獨立歸檔腳本 [live_data_archiver.py](../scripts/live_data_archiver.py) 專責保存賽前及臨場高頻快照供日後實戰 Benter 建模使用（與前端介面完全隔離）：

1. `--mode pre_race`：抓取當日本地排位、16 維事前基礎分數、標準時間及開售初賠快照。
2. `--mode live_window`（搭配 `--max-minutes 13` 應對 GitHub Actions cron 排隊延遲）：由純函式 `decide_live_window_cadence` 依尚待開跑場次剩餘分鐘數動態調整節奏：
   - **T-5 黃金急跌區（`-2 <= min <= +6` 分鐘）**：每 **30 秒**高頻錄製全盤口快照（同時帶出下一場即將開跑場次）。
   - **賽前暖身區（`+6 < min <= +16` 分鐘）**：每 **2 分鐘**錄製一筆。
   - **遠距場次（`min > +16` 分鐘）**：GitHub Actions 單次錄製 1 筆全盤口快照後即安全退出節省額度。
3. `--mode post_race`：賽後 T+24h 對賬過去數日尚未結算之歸檔日，補齊 `localresults` 完整名次（含平頭馬補救）、四池派彩（`win`、`place`、`quinella`、`quinella_place`）、沿途走位、經 `Data Sanitizer` 清洗的分段時間與 `racereportfull` 全文競賽事件。
4. `--mode local_daemon`：本機長駐連續錄製模式（T-5 區間每 20 秒、其餘待機每 5 分鐘錄製背景軌跡）。

- **Gzip 壓縮歸檔結構**（`data/live_archive/{season}/{date}_{venue}.json.gz`，單日壓縮後僅約 150–300 KB）：
  - `meta`：`date`, `venue_code`, `season`, `rail_code`, `going_initial`, `going_history`, `archived_modes` (`pre_race`, `live_snapshots_count`, `post_race_reconciled`)。
  - `races.{race_no}`：`race_info`、`pre_race_card`（鎖定馬號、檔位、負磅、16 維基礎分與事前勝率）、`odds_snapshots`（時間戳 `ts_hkt`、場地掛牌、各池總額 `pool_investments`、各馬 `WIN`／`PLA`／Stern 機率、`QIN` 與 `QPL` 全矩陣與熱度）、`derived_live_metrics`、`post_race_result`。
  - 賽期表：[fixtures_2026_27.json](../data/live_archive/fixtures_2026_27.json) 已登錄 `2026-12-12` 至 `2027-07-31` 共 **63 個**香港本地賽馬日（含 **7 個**非星期三／六／日特別假期及調動賽日）。

### 7.2 GitHub Actions 雙工作流程完整 Cron 排程表

兩條工作流程皆設獨立 `concurrency` 群組且推送前執行 `git pull --rebase --autostash`，避免同時推送衝突：

| 工作流程 | Cron（UTC） | 香港時間（HKT = UTC+8） | 執行條件與模式 |
|---|---|---|---|
| **主儀表板自動更新**<br>[hkjc-auto-update.yml](../.github/workflows/hkjc-auto-update.yml)<br>(`concurrency: hkjc-auto-update`) | `0 13 * * 2,5` | 逢週二、五 `21:00` | Job 2 `--check-raceday --mode full` 放行後抓完整排位與往績 |
| | `0 2 * * *` | 每日 `10:00` | Job 2 `--check-raceday --mode full`（含特別假期早盤排位／退出校對） |
| | `*/5 10-15 * * 3` | 週三夜賽 `18:00–23:55` | Job 1 `--live-window --auto-push`（每 5 分鐘巡檢，進 T-5 則每 60s 抓取即推） |
| | `*/5 4-14 * * 6,0` | 週末日／黃昏賽 `12:00–22:55` | Job 1 `--live-window --auto-push` |
| | `*/15 4-15` 於 `12/29, 1/1, 2/8, 2/11, 3/29, 4/5, 7/1` | 2026/27 7 個特別假期與調動賽日 `12:00–23:45` | Job 1 `--live-window --auto-push`（除夕前夕、元旦、年初三、初六夜賽、復活、清明、七一） |
| | `30 15 * * *` & `45 10 * * 6,0` | 每日 `23:30`／週末 `18:45` | Job 2 `--check-raceday --mode results-only` 補齊賽果、位置Q與覆盤 |
| **高頻盤口與對賬歸檔**<br>[archive_live_odds.yml](../.github/workflows/archive_live_odds.yml)<br>(`concurrency: hkjc-live-archive`) | `0 2 * * *` | 每日 `10:00` | `live_data_archiver.py --mode pre_race`（非賽日 5 秒退出、0 寫檔） |
| | `*/15 10-15 * * 3` & `*/15 4-14 * * 6,0` | 週三夜賽 `18:00–23:45`／週末 `12:00–22:45` | `live_data_archiver.py --mode live_window --max-minutes 13` |
| | `*/15 4-15` 於 `12/29, 1/1, 2/8, 2/11, 3/29, 4/5, 7/1` | 2026/27 7 個特別假期與調動賽日 `12:00–23:45` | `live_data_archiver.py --mode live_window --max-minutes 13` |
| | `30 2 * * *` | 每日 `10:30` | `live_data_archiver.py --mode post_race`（T+24h 完整對賬） |

---

## 8. 三季實證回測結論摘要（Empirical Benchmarks）

所有線上參數與策略設計均經過最近三季（`2024/25` 845 場 / 88 日、`2025/26` 857 場 / 88 日、`2026/27` 截至最新已完賽日 263 場 / 27 日，合計 **1,965 場**有效本地賽事；扣除 7 場 $\le 6$ 匹不設位置Q後有效位置Q場次 **1,958 場**）嚴格 Point-in-Time（`< T` 無未來函數）獨立檢驗：

### 8.1 資料清洗審計與機率建模對比

- **Data Sanitizer 清洗審計**：共補救 `96` 筆平頭馬名次（含 `3` 場平頭頭馬）、剔除 `42` 筆物理異常分段時間（400m 越界 24 / 200m 越界 9 / 中段異常 9 / 馬位矛盾 1）、修正 `7` 場全天候偏慢泥地，並全面停用帶倖存者偏差的舊快取。
- **公開事前特徵 Log-Loss 檢驗（Walk-Forward 合併盲測池 1,120 場）**：
  - 市場終賠校準 `Mkt_Cal`：`2.06257`（市場原始 `Mkt_Raw = 2.06243`，首選勝率 `27.77%`、上名率 `60.00%`）。
  - 16 維線性 `Linear_F`：`2.29259`（首選勝率 `21.61%`、上名率 `51.70%`），顯著穩健優於非線性 `LGBM_F2`（`2.32074`）與 `LGBM_F1`（`2.33976`）。
  - **實證推論**：在純公開賽前特徵（無臨場真盤口軌跡）條件下，線性 Z-Score 不易過擬合；但純賽前基本面仍不足以於樣本外融合權重單獨擊敗馬會終賠，因此成為第 7 章建置獨立 `T-5` 全盤口高頻歸檔系統的直接原因。

### 8.2 環境分化、地雷止血與「連贏 vs 位置Q」實測結論

- **擁擠地雷驗證（1,965 場基準）**：跑馬地 `1000–1200m` 排 `1–5` 檔前置前 3 熱門（186 場）三季 `$10W+$30P` ROI 達 **`-23.17%`**，證實必須以地雷標籤警示過熱擁擠。
- **高勝算結構場次**：沙田全天候泥地結構專項 `-4.32%`、一二班大熱獨贏 `-1.84%`；`>= 15x` 冷門獨贏長期嚴重負期望，故強制改為純位置 `$30P` 與半冷 `$120` 封頂止血。
- **位置Q（1,958 場法證修復後）vs 同場連贏直球對比**（修復後 `QPL >= QIN`、異常組數、熱門異常高派彩全歸 `0 場`；前 2 熱門冠亞平均位置Q `$21.85` ÷ 連贏 `$44.26` = `49.36%` 符合正常彩池結構）：

| 環境或策略組別 | 場次 | 前 2 單注位置Q ROI%（命中率） | 前 2 單注連贏 ROI%（命中率） | 設計決策依據 |
|---|---:|---:|---:|---|
| **全場前 2 單注（`Q1a`）** | 1,958 | **-6.15%**（28.6%） | — | 整體優於 3 馬複式 |
| **高勝算前 2 單注（`Q1b`）** | 1,665 | **-4.70%**（29.8%） | — | 高勝算濾鏡穩定提升命中與回報 |
| **3 馬複式位置Q（`Q2a` / `Q2b`）** | 1,958 / 1,665 | **-11.60%** / **-10.49%** | — | **複式全面劣於單注**，前端嚴格鎖死僅取前 2 單注 |
| **第五班賽事（`Q6a` / 環境表）** | 276 | **+11.01%** ~ **+13.77%**（2/3 季正） | **+37.64%**（14.9%） | 雙雙為正值核心區間，標示「五班雙強觀察」 |
| **沙田全天候泥地** | 199 | **+0.35%**（27.1%） | -2.06%（11.1%） | 全天候場地位置Q具抗跌正回報，標示「泥地位置Q較抗跌」 |
| **第三班賽事** | 559 | **-6.61%**（28.6%） | -15.06%（12.3%） | 三班位置Q大幅抗跌於連贏 `8.45%`，標示「三班位置Q較抗跌」 |
| **大熱 `> 4.5x` 混戰場** | 124 | **-9.96%**（16.1%） | **-24.48%**（4.8%） | 連贏於混戰局暴虧，故連贏標示「混戰觀望 ($0)」；位置Q保留止血參考 |

---

## 9. 品質保證、自動化測試與下一階段路線圖（QA & Roadmap）

### 9.1 自動化單元測試與前端多角色驗收標準

- **後端單元測試（[tests/test_analytics.py](../tests/test_analytics.py)，共 23 項測試）**：
  - 覆蓋合規節流（>=1.5s 延遲）、Data Sanitizer 4 條規則與班次推論、5 層未來日期自癒（`validate_and_heal_raceday`）、位置Q嚴格 `rowspan` 邊界防錯配解析與校驗、16 維 `Linear_F` 推論、3 組 8 維權重（確認已無舊「著重評分」）、16 天滾動歷史保留、30% 臨場落飛模組與 `--live-window`、本地賽日閘門、SHA-256 零明文驗證及 gzip 歸檔滑動視窗計算。
- **前端 Playwright 無頭瀏覽器驗收矩陣**：
  - 逐一驗證 `admin`、`standard`（近 2 日切換）與 `preview`（僅 1 日＋R3+ 上鎖）三大角色；
  - 驗證正常馬會藍模式、Excel 扮工模式（`Alt+E`、`#excelRaceInfoStrip`、預設收摺 KPI 切換）及手機 `375×812` 視口（零橫向溢出）；
  - 驗證單場 5 張策略卡（3 核心 + 連贏/位置Q）與 5 列累計覆盤數值與 JS 單一核心重算 100% 吻合、嚴禁出現 `P1b`／`τ=6.5`／`軟肋` 文案，且全域 **0 Console Error / 0 Page Error**。

### 9.2 下一階段演進路線圖（150–300 場真實 T-5 快照達成後）

1. **真實臨場盤口斜率與資金流入 Alpha 建模**：當 [live_data_archiver.py](../scripts/live_data_archiver.py) 累積滿 `150–300` 場含完整 `T-5` 每 30 秒高頻軌跡與事前真實 `PLA`／`QIN`／`QPL` 矩陣的本地賽事後，展開盤中隱含機率時間差（`T-30m` $\rightarrow$ `T-5m` $\rightarrow$ `T-0m`）、連贏／位置Q資金偏離獨贏度（`qin_win_divergence`）與大額資金瞬時速率的樣本外顯著性檢定。
2. **下一代 Benter 實戰融合引擎**：將經 Bootstrap 驗證具有統計顯著正貢獻（$\Delta \text{Log-Loss} < 0, p < 0.05$）的臨場微結構特徵納入條件對數融合框架，取代目前啟發式 70/30 加權。
3. **獨立位置Q（QPL）上名機率與定價模型**：結合真實事前位置賠率與雙向位置Q矩陣，配合 Harville／Stern 校正（$\gamma \approx 0.81$）建立專職位置Q預期值計算器，精準識別被市場低估的雙強配搭回合。
