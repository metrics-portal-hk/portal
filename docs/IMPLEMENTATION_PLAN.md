# 香港賽馬賠率與值博率分析系統 — 實作計畫與量化技術規格（v3.0）

> **文件狀態**：已與現行程式碼庫 100% 對齊之正式基準規格  
> **倉庫與線上部署**：`metrics-portal-hk/portal`（GitHub Pages：`https://metrics-portal-hk.github.io/portal/`）  
> **適用規範**：嚴格遵循香港繁體中文賽馬術語、前後端完全分離（爬蟲與量化引擎輸出 JSON、前端純靜態唯讀運算）、零未來資料洩漏（Zero Data Leakage）、四條資料清洗硬規則及三級前端權限保護。

---

## 1. 系統總覽與架構設計

### 1.1 靜態託管與專案目錄架構

本系統採用「**離線／雲端爬蟲演算 ＋ 零建置純靜態前端（Zero-Build Static WebApp）**」架構，無需 Node.js 或任何前端編譯工具，可直接部署於 GitHub Pages 子路徑（`/portal/`）或 Vercel：

```mermaid
flowchart TD
    HKJC["香港賽馬會官方端點 (racing.hkjc.com / bet.hkjc.com / GraphQL)"] --> Client["合規爬蟲與快取層 (scraper/http_client.py)"]
    Client --> Cache["HTTP 分級 TTL 快取 (cache/) ＋ 馬匹 7 日靜態快取 (data/horse_cache/)"]
    Client --> Analytics["量化分析引擎 (scraper/analytics/)"]
    Analytics --> History["16 天滾動歷史存檔 (data/history/YYYY-MM-DD.json)"]
    Analytics --> Index["賽馬日索引與最新快取 (data/index.json & data/latest_raceday.json)"]
    History --> Web["純靜態雙皮膚前端 (web/ - HTML5 / ES Modules / Chart.js)"]
    Index --> Web
    Actions["GitHub Actions 自動排程 (.github/workflows/hkjc-auto-update.yml)"] --> Client
    LocalSrv["本地開發伺服器 (server.py - POST /api/fetch)"] --> Client
```

- **靜態託管與相對路徑設計**：
  - 根目錄 [index.html](../index.html) 標題保持中性字樣 `Workspace Portal`，透過 `<meta http-equiv="refresh" content="0; url=./web/" />` 與 `window.location.replace("./web/")` 導向 `./web/`；並於根目錄放置 `.nojekyll` 停用 GitHub Pages Jekyll 處理，避免靜態檔案被過濾。
  - [vercel.json](../vercel.json) 設定 `/` 轉導至 `/web/`，並對 `/data/(.*)\.json` 設定 `Cache-Control: public, max-age=0, must-revalidate`。
  - 前端（[web/js/app.js](../web/js/app.js)）全面使用相對路徑讀取 `../data/index.json`、`../data/history/YYYY-MM-DD.json` 及 `../data/latest_raceday.json`，所有 JSON 請求一律附加 `?_t=${Date.now()}` 並設定 `cache: "no-store"`，確保在 GitHub Pages `/portal/` 子路徑部署下零 404 且即時反映最新賽日與盤中賠率。
  - 靜態資產（CSS/JS）於 [web/index.html](../web/index.html) 使用相對路徑與版號參數（`?v=20261210m`），搭配 Chart.js 4.4.3 CDN 繪製雷達圖與 2×2 矩陣長條圖。
- **前後端職責邊界**：
  - `analyzer/`（共用資料清洗與 16 維 `Linear_F` 事前引擎）：
    - [analyzer/data_sanitizer.py](../analyzer/data_sanitizer.py)：由 `scraper/` 與 `analyzer/` 共用之 Data Sanitizer，執行平頭馬名次補救、物理異常分段剔除、全天候泥地「封／濕／慢／軟」校正、`incident_text` 90 日紅燈／上仗受阻擷取及真實班次推斷（消除籠統「讓賽」誤標）。
    - [analyzer/linear_f_engine.py](../analyzer/linear_f_engine.py) ＋ 靜態設定檔 [analyzer/linear_f_model.json](../analyzer/linear_f_model.json)：經三季清洗快取離線擬合後固化係數與先驗表，線上推論零外部大型快取依賴，直接輸出嚴格分離的 `pre_race_win_prob` / `pre_race_ev`（純事前）、`live_win_prob` / `live_ev`（30% 臨場追蹤）、5 維正交共振 `ortho_score`、高勝算環境／地雷標記 `race_tags` 及 `P1b` 止血注碼建議。
  - `scraper/`（爬蟲與特徵工程）：負責任務偵測、排位表、馬匹過往賽績、試閘快跳、傷患獸醫、分段時間、競賽事件及官方 `WIN`／`PLA`／`QIN`／`QPL` 彩池賠率與賽果派彩抓取，呼叫 `analyzer/` 清洗並計算兩組機率、場次標籤與止血注碼，最終寫出 `data/history/YYYY-MM-DD.json`、`data/index.json` 與 `data/latest_raceday.json`。
  - `web/`（前端分析介面）：不執行任何爬蟲網路抓取，僅載入上述 JSON，提供純事前「**全場焦點**」（完全鎖定 `pre_race_*`，不受單場臨場落飛開關影響）以及單場（`R1–RN`）即時切換 3 組恆常權重模式、場地模擬與 30% 臨場落飛追蹤，並支援 60 秒背景靜默更新、時間旁 `↻` 重載及 `P1b` 賽後覆盤結算。
  - [server.py](../server.py)（本地伺服器）：繼承 `SimpleHTTPRequestHandler`（對 `/data/` 與 `/api/` 回傳 `Cache-Control: no-store`），並透過 `FetchJobManager` 提供背景單任務執行 `POST /api/fetch`（支援 `odds-only`、`results-only`、`full`）與 `GET /api/fetch/status`。

### 1.2 本地賽馬日資料管線、合規控制與滾動快取機制

依據 [scraper/config.py](../scraper/config.py)、[scraper/http_client.py](../scraper/http_client.py) 及 [scraper/run.py](../scraper/run.py)：

1. **強制請求節流與指數退避重試**：
   - `HKJCClient` 強制設定每次對 HKJC 網路請求之間必須隨機延遲 **1.5 至 3.0 秒**（`MIN_DELAY_SEC = 1.5`、`MAX_DELAY_SEC = 3.0`；若參數低於 `1.5` 秒直接拋出 `ValueError`）。
   - 網路逾時上限 `REQUEST_TIMEOUT_SEC = 25.0` 秒，失敗最多重試 `MAX_RETRIES = 3` 次，並以 `RETRY_BACKOFF_BASE_SEC = 2.0` 進行指數退避。
2. **嚴格限定香港本地賽馬日（排除海外轉播賽）**：
   - 排位表與賽果偵測嚴格限定 `venue_code` 為 `ST`（沙田）或 `HV`（跑馬地），凡不屬本地場地之海外轉播賽（Simulcast）一律跳過；且 `prune_and_rebuild_history_index` 強制驗證 `data_mode == "live"` 且 `len(races) > 0`，徹底杜絕任何虛構或未公佈排位之假資料進入存檔。
3. **零未來資料洩漏（Zero Data Leakage）**：
   - 為確保已完賽場次覆盤與歷史回測（[analyzer/backtest_weights.py](../analyzer/backtest_weights.py)）絕對客觀，爬蟲在建構每一賽馬日 `rd_date` 的馬匹模型特徵時，所有過往賽績、試閘、快跳、傷患紀錄及全日彙整的騎練合作統計（`build_jockey_trainer_stats`），均嚴格過濾僅採計 `date < rd_date` 的紀錄。
4. **16 天滾動歷史存檔（`data/history/`）**：
   - `HISTORY_RETENTION_DAYS = 16`。每次寫入 `data/history/YYYY-MM-DD.json` 後，自動以 `max(今天, 最新真實賽馬日)` 為基準清理超過 16 天的舊歷史檔，重建按日期降冪排序的 `data/index.json`，並同步最新一日至 `data/latest_raceday.json`（JSON `schema_version` 為 `"1.2.0"`）。
5. **雙層本地快取架構**：
   - **馬匹血統與健康 7 天靜態快取（`data/horse_cache/`）**：[scraper/parsers/vet_parser.py](../scraper/parsers/vet_parser.py) 將每匹馬的父系（Sire）、母系（Dam）、外祖父（Dam's Sire）、喘鳴症標記與傷患紀錄存為 `data/horse_cache/{safe_horse_id}.json`，有效期 **7 天**（`ttl_days = 7`），7 天內命中即免重複爬取。
   - **HTTP 分級 TTL 快取（`cache/`）**：依資料變動頻率分級快取：

| 快取類別 | TTL（秒） | 對應資料與用途 |
|---|---:|---|
| `standard_times` | `2,592,000`（30 天） | 官方標準時間基準表 |
| `sectional` | `2,592,000`（30 天） | 過往賽事分段時間（`displaysectionaltime`） |
| `incident_full` | `2,592,000`（30 天） | 過往賽事競賽事件報告（`racereportfull`） |
| `vet` | `604,800`（7 天） | 場次／馬匹公開傷患及獸醫紀錄 |
| `horse_profile` | `86,400`（24 小時） | 馬匹基本資料、評分、血統與過往賽績 |
| `trackwork` / `barrier_trial` | `43,200`（12 小時） | 近期試閘走勢與快跳紀錄 |
| `incident_ext` | `21,600`（6 小時） | 出賽馬匹上次競賽事件摘要（`racereportext`） |
| `racecard` | `7,200`（2 小時） | 排位表基本條件、配備與檔位 |
| `results` | `120`（2 分鐘） | 當日已完賽賽果與官方派彩 |
| `odds` | `60`（60 秒） | GraphQL 即時賠率與彩池回應（`--odds-only` 時設 `force_refresh=True` 繞過快取） |

### 1.3 唯讀官方賠率鎖定機制

為確保值博率（EV）計算完全忠於香港賽馬會官方盤口，前端排位表（[web/js/table_view.js](../web/js/table_view.js)）已將「獨贏賠率」與「位置賠率」鎖定為**純唯讀數值文字**（`.odds-readonly-win`），移除所有手動輸入框（`<input>`）及還原按鈕。賠率抓取（[scraper/parsers/odds_parser.py](../scraper/parsers/odds_parser.py)）採用雙層機制：
1. **主力通道**：直接呼叫 HKJC 官方 GraphQL `POST https://info.cld.hkjc.com/graphql/base/`（受限時自動切換 `GET https://info.cld.hkjc.com/graphql/base-get/`），以白名單查詢 `sp4e_racing_pmPool` 同步取得 `WIN`（獨贏）、`PLA`（位置）、`QIN`（連贏）及 `QPL`（位置Q）賠率與官方 `oddsDropValue`、`hotFavourite` 標記，並以 `racing` 查詢取得各彩池投注總額。
2. **備援通道**：若 GraphQL 回傳空值或受限，且 `allow_playwright_fallback=True`，自動啟動無頭 Chromium 開啟 `https://bet.hkjc.com/ch/racing/wp/{YYYY-MM-DD}/{VENUE}/{RACE_NO}` 攔截 GraphQL 回應。

---

## 2. 核心量化模型與各指標維度詳解

### 2.1 8 維恆常基本面評分矩陣（總和 100%）

現行生產模型（[scraper/analytics/feature_scorer.py](../scraper/analytics/feature_scorer.py) 與 [web/js/ev_engine.js](../web/js/ev_engine.js)）由 **8 大標準化特徵維度**組成，所有維度最終分數皆經由截斷函式 $\text{clamp}(x, 5.0, 98.0)$ 限制於 `5.0` 至 `98.0` 分並四捨五入至小數點後 1 位。系統提供 **3 組固定恆常權重模式**供單選切換（總和均為 `100%`）：

| 維度序 | 特徵鍵值（`model_features`） | 維度名稱 | 實戰優選（預設）`practical_opt` | 著重近況 `form_focus` | 著重場地 `going_focus` |
|---:|---|---|---:|---:|---:|
| 1 | `rating_score` | 評分與減分優勢 | **25%** | 10% | 10% |
| 2 | `form_score` | 近 6 仗賽績勢頭（含騎練人馬微調） | **30%** | 25% | 10% |
| 3 | `running_sectional_*_score` | 沿途走位與末段衝刺結構（快／慢雙軌） | **10%** | 15% | 15% |
| 4 | `vet_pedigree_*_score` | 健康紀錄、喘鳴症與血統適應性（快／慢雙軌） | **5%** | 5% | 10% |
| 5 | `going_*_score` | 擅長場地契合（快／慢雙軌） | **10%** | 10% | 20% |
| 6 | `pace_matrix_*_going_score` | 場地 × 步速矩陣（快／慢雙軌） | **10%** | 5% | 15% |
| 7 | `trackwork_score` | 近期試閘與快跳（含配備變動） | **5%** | 20% | 10% |
| 8 | `draw_distance_score` | 檔位與同程表現（含窄欄內檔） | **5%** | 10% | 10% |
| — | **合計** | **恆常基礎權重總和** | **100%** | **100%** | **100%** |

> 註：其中第 3、4、5、6 維度各自於後端預先算好「快地軌道（`fast`）」與「慢地／變化地軌道（`slow`）」兩個 0–100 分數；當場次正式掛牌或用戶於前端切換「臨場場地模擬（快地／慢地）」時，引擎立即選取對應軌道分數進行重算。

以下逐一詳述 8 個維度的計算細節：

#### 維度 1：評分與減分優勢（`_score_rating` ＋ `analyze_class_and_distance_changes`）
- **資料來源**：排位表現時評分（`current`）、負磅（`weight_lb`）、班次與評分區間（`rating_band`），以及 `selecthorse` 過往贏馬評分與上仗班次途程。
- **計分規則**：
  1. 起始基準分：`52.0`。
  2. 同場相對評分：計算同場未退出馬匹平均評分 $\bar{R}_{\text{field}}$（無評分資料預設 `60.0`），加減分 `(current - field_avg_rating) * 1.15`。
  3. 對比上次贏馬評分差（`diff_from_last_win = current - last_win_rating`）：
     - 若有贏馬紀錄：加減分 `max(-18.0, min(18.0, -diff_from_last_win * 2.2))`（現分低於上次贏馬評分時為正加分，即減分有利）。
     - 若尚未開勝門：扣 `-4.0`。
  4. 負磅調整（以 `125` 磅為基準）：`(125.0 - weight_lb) * 0.45`。
  5. 降班首戰加分（[scraper/analytics/race_changes_analyzer.py](../scraper/analytics/race_changes_analyzer.py)）：對比本場班次等級與上仗班次等級（支援第一至五班、分級賽或評分區間自動反推班次），若降一班（`cur_lvl > prev_lvl`）加 `+6.5` 分；若跨 1.5 級以上（如分級賽或跨兩班降班）加 `+8.5` 分。
- **邊界處理與輸出標籤**：所有缺失欄位安全跳過不加減；輸出 `降班首戰` 金色標籤，並同步比對本場途程與上仗途程差值 `distance_diff_m`，達 `>= +200m` 標示 `增程 (+XXm)`、`<= -200m` 標示 `縮程 (-XXm)`。

#### 維度 2：近 6 仗賽績勢頭（`_score_recent_form` ＋ `incident_closing_analyzer.py`）
- **資料來源**：嚴格過濾 `date < rd_date` 之最近 6 仗賽績（名次 `rank`、出馬數 `field_size`、負馬位 `beaten_lengths`），以及 `racereportext` 上仗競賽事件摘要。
- **計分規則**：
  1. 若近 6 仗無任何有效名次（如初出新馬），安全降級回傳基準 `45.0 + connections_bonus`。
  2. 時間衰減權重（由最近一仗至第六近仗）：`recency_weights = [1.0, 0.85, 0.70, 0.55, 0.42, 0.30]`。
  3. 單仗表現分：
     - 相對名次分：`rank_pct = 1.0 - (rank - 1) / max(field_size - 1, 1)`（`field_size` 下限防呆 `max(raw_field_size, rank, 6)`），基礎分 `22.0 + rank_pct * 70.0`。
     - 三甲獎勵：第 1 名額外 `+6.0`，第 2 至 3 名額外 `+3.0`。
     - 負馬位修正：`bl <= 1.0` 加 `+6.0`；`1.0 < bl <= 2.5` 加 `+2.0`；`bl >= 7.0` 扣 `-min(14.0, (bl - 6.0) * 1.5)`。
  4. 加權平均後疊加「騎練配搭與人馬合作微調層」的 `connections_bonus`（詳見 2.2 節），再截斷至 `[5.0, 98.0]`。
- **上仗競賽事件受阻／走外疊補償提示**：[scraper/analytics/incident_closing_analyzer.py](../scraper/analytics/incident_closing_analyzer.py) 解析 `racereportext` 中英文關鍵字：
  - 受阻／受困關鍵字（`受困`、`阻擋`、`勒避`、`無法望空`、`held up`、`checked`、`eased`、`hampered` 等）→ 標示 `上仗受阻`。
  - 走外疊／搶口關鍵字（`走外疊`、`沒有遮擋`、`raced wide` 等 → 標示 `上仗走外疊`；`沿途搶口`、`pulled`、`keen` 等 → 標示 `上仗搶口`）。
  - 若事件文字為空或端點無資料則安全略過不報錯；同時若上仗事件含賽後獸醫異常（流鼻血／氣管多血／心律不正常／不良於行），會自動連動納入維度 4 健康風險扣分。

#### 維度 3：沿途走位與末段衝刺結構（`running_sectional_analyzer.py` ＋ `sectional_parser.py`）
- **資料來源**：近 3 仗賽績的「沿途走位（`running_positions`）」及本地快取 `displaysectionaltime`（最後 400 米時間／全場排名、最後 200 米時間／全場排名），對照 [scraper/parsers/sectional_parser.py](../scraper/parsers/sectional_parser.py) 內建各馬場／跑道／途程／班次之標準末段 400 米基準表 `lookup_std_last_400m` 計算時間差 `diff_sec = last_400 - std_400`。
- **單仗陣上跑法結構分類**（近 3 仗逐仗歸類）：
  1. **後列末段強衝（`late_surge`）**：轉彎前最後一段位置 `pre_fin_pos >= 7` 或 `>= ceil(field_size * 0.55)`，且滿足「末 400m 全場前 3 快」、「`diff_sec <= -0.35` 秒」、「末 200m 全場前 3 快」或「直路追越 $\ge 4$ 駒且入前 5 名」任一條件。
  2. **早段搶放透支（`early_burnout`）**：早段守前 3 名，但終點退守 $\ge 4$ 名（`rank - early_pos >= 4`）或末段明顯乏力（`diff_sec >= +0.45` 秒）。
  3. **跟前守好位（`stalk_hold`）**：早段守前 4 名，且終點保持前 5 名或負頭馬 $\le 3.0$ 馬位。
  4. **中游均速推進（`steady_mid`）**：其餘常規推進表現（亦為無走位／無分段資料之安全降級預設值）。
- **綜合基準分與末段均差加權**：
  - `late_surge`（強衝次數 $\ge 1$ 且 $\ge$ 透支次數）：`62.0 + min(12.0, late_surge_cnt * 6.0)`，輸出 `末段強衝` 標籤（備援 `analyze_closing_kick` 可輸出 `後段追勢`）。
  - `stalk_hold`（守好位次數 $\ge 1$ 且 $\ge$ 透支次數）：`60.0 + min(10.0, stalk_hold_cnt * 5.0)`。
  - `early_burnout`：`40.0 - min(8.0, (early_burnout_cnt - 1) * 4.0)`，輸出 `搶放透支` 警示標籤。
  - `steady_mid`：`52.0`。
  - 若具近 3 仗末段時間差紀錄，額外依均差加減：`max(-12.0, min(14.0, -avg_diff_sec * 18.0))`。
- **跑道移欄（`A`–`C+3`）× 場地掛牌交叉評分**：

| 賽道情境條件 | `stalk_hold`（跟前守好位） | `late_surge`（後列末段強衝） | `early_burnout`（早段搶放透支） | 內檔（1–4 檔） |
|---|---:|---:|---:|---:|
| 草地窄欄（`C` / `C+3`）＋ 快地（`fast_score`） | **+8.0** | **-5.0** | 0.0 | **+5.0** |
| 草地寬欄（`A` / `A+3`）或 慢地／變化地（`slow_score`） | 0.0 | **+8.0** | **-6.0** | 0.0 |
| 中欄（`B` / `B+2`）或全天候 | **+3.0** | **+3.0** | 0.0 | 0.0 |

#### 維度 4：健康紀錄、喘鳴症與血統適應性（`vet_pedigree_analyzer.py` ＋ `vet_parser.py`）
- **資料來源**：馬會公開場次傷患紀錄（`veterinaryrecord`）、馬匹傷患頁（`ovehorse`）、馬匹檔案血統欄（父系 `sire`、母系 `dam`、外祖父 `damsire`）、上仗競賽事件獸醫檢驗文字，以及 7 天靜態快取 `data/horse_cache/`。
- **健康與喘鳴風險評分**（基準 `76.0`，無資料時安全維持 `76.0`）：
  1. 僅審視 `< race_date_iso` 且 **近 180 天內**（`0 <= days_ago <= 180`）的傷患／喘鳴紀錄，同時統計最近傷患日期之後、本賽馬日之前的合格試閘次數 `trials_after_issue`。
  2. **喘鳴症／喉部紀錄**（關鍵字：`喘鳴`、`喉部`、`聲帶`、`呼吸雜音`、`roarer`、`laryngeal`、`epiglottic`）：輸出 `喘鳴紀錄` 標籤；若 `trials_after_issue < 2` 扣 `-16.0`，已滿 2 次試閘則緩減為扣 `-6.0`。
  3. **重大獸醫傷患**（關鍵字：`流鼻血`、`氣管內有血`、`心律不正`、`不良於行`、`氣管多痰`、`肌腱`、`韌帶`、`骨折`、`手術` 等）：
     - 未通過至少 2 次合格試閘佐證（`trials_after_issue < 2`）：扣 **-18.0** 並輸出 `健康留意` 警告標籤。
     - 已通過 $\ge 2$ 次試閘：輕微扣 `-5.0`。
  4. **久休復出狀態風險**（由 `analyze_rail_and_layoff` 計算）：距上仗休戰 `days_off > 60` 天且期間試閘 `< 2` 次，再扣 **-8.0** 並輸出 `久休復出 (XX日)` 提示（若 `14 <= days_off <= 28` 則為黃金出賽間隔不扣分）。
- **血統適應性補位邏輯**（內建 60+ 匹香港常見父系／外祖父氣量 `stamina`、泥地 `dirt` 及濕地 `wet` 參考庫 `SIRE_TRAITS`）：
  - **新馬（賽前 `<= 1` 仗）、初次增程（`>= +200m`）或 0 次同程往績，且本場途程 `>= 1600m`**：父系／外祖父含長途氣量（`stay`）加 `+9.0` 並標示 `血統利增程`；含一哩（`mile` 且途程 `<= 1650m`）加 `+4.5`；全屬短途血統（`sprint` 且途程 `>= 1650m`）扣 `-7.0`。
  - **初跑全天候泥地（`dirt_runs == 0`）**：含宜泥地血統則雙軌加 `+9.0` 並標示 `血統宜泥地`；否則 `fast_score` 扣 `-4.0`。
  - **缺乏本地慢地／變化地往績（`slow_runs == 0`）**：含宜濕地血統於 `slow_score` 加 `+9.0`（當場官方掛牌為慢地時標示 `血統宜變化地`）；否則 `slow_score` 扣 `-5.0`。

#### 維度 5：擅長場地契合（`going_analyzer.py` ＋ `_score_going_bucket`）
- **分類口徑**：依據 `FAST_GOING_LABELS`（快地、好至快地、好地）與 `SLOW_GOING_LABELS`（好至黏地、黏地、黏至軟地、軟地、軟至重地、重地、濕慢地）分桶統計過往有效賽績之上名率（`top3_rate`）、平均名次與平均負馬位。
- **計分與貝氏平滑**：
  - 若該場地類別出賽次數 `starts == 0`，安全降級回傳 `48.0`。
  - 若 `starts > 0`：`raw = 30.0 + top3_rate * 0.55 + clamp((3.5 - avg_bl) * 3.5, -15.0, +15.0)`（若無負馬位數據，改以 `clamp((6.5 - avg_rank) * 2.5, -12.0, +12.0)`）。
  - 採貝氏樣本置信度平滑：`confidence = starts / (starts + 2.5)`，輸出 `50.0 * (1 - confidence) + raw * confidence`（跑 3 場信心約 54.5%，跑 6 場達 70.6%）。
- **輸出標籤**：依快／慢地上名率差值與場數輸出 `快地專家`、`變化地專家`、`全能均衡`、`偏好快地`、`偏好變化地`、`主跑快地`、`主跑變化地`、`場地均衡` 或 `樣本不足`。

#### 維度 6：場地 × 步速矩陣（`matrix_analyzer.py` ＋ `pace_style_analyzer.py` ＋ `_score_pace_matrix_for_going`）
- **標準時間對比與 2×2 矩陣建構**：每場過往賽績以 `est_winner_sec = finish_time_sec - beaten_lengths * 0.16`（1 馬位 $\approx 0.16$ 秒）推算頭馬完成時間，對比官方標準時間 `standard_time_sec`：小於標準時間歸為 `fast_pace`（快步速），否則為 `slow_pace`（慢步速），交叉快地／慢地形成 4 個象限統計。
- **馬匹跑法自動歸類**：統計近 10 仗早段沿途走位之相對位置百分比（由近至遠線性衰減權重 `max(0.45, 1.0 - idx * 0.07)`）：
  - `weighted_pos <= 2.2` 或 `weighted_pct <= 0.20` → **前領**（`leader`）
  - `weighted_pct <= 0.45` → **跟前**（`stalker`）
  - `weighted_pct <= 0.70` → **居中**（`midfield`）
  - `weighted_pct > 0.70` → **後追**（`closer`）
- **同場步速壓力預測（`forecast_race_pace`）與動態聯動加分**：
  - **前段火併（利後追，`hot_pace`）**：全場前領馬 $\ge 3$ 匹。對齊快步速矩陣格子並將矩陣偏離度乘以 `1.25` 倍，跑法加成：後追 `+12.0`、居中 `+5.0`、跟前 `-1.0`、前領 `-9.0`。
  - **單頭領放（利前領，`solo_lead`）**：前領馬 $\le 1$ 匹且跟前馬 $\le 3$ 匹。對齊慢步速矩陣格子並將矩陣偏離度乘以 `1.25` 倍，跑法加成：前領 `+12.0`、跟前 `+5.5`、居中 `-1.5`、後追 `-8.0`。
  - **正常步速（均勢，`even_pace`）**：其餘陣容。平均採計快／慢步速格子（`matrix_boost_mult = 1.0`），跑法加成：跟前 `+4.0`、前領 `+2.0`、居中 `+2.0`、後追 `0.0`。
  - 單格評分 `cell_score = 32.0 + top3 * 0.48 + clamp((3.5 - avg_bl) * 3.2, -14, +14) + clamp((6.0 - avg_rk) * 2.0, -10, +10)`，依樣本數 `confidence = total_runs / (total_runs + 2.0)` 向 `50.0` 平滑；若完全無該象限紀錄，安全降級回傳 `clamp(50.0 + style_bonus)`。

#### 維度 7：近期試閘與快跳（`workout_parser.py` ＋ `_score_trackwork` ＋ `race_changes_analyzer.py`）
- **計分規則**（基準分 `48.0`）：
  1. **試閘走勢**：最近一次試閘第 1 名加 `+16.0`、前 3 名加 `+10.0`、評語含「貫注／吸引／率先」加 `+9.0`，其餘試閘加 `+4.0`。
  2. **快跳頻率與末段締速**：近 5 課快跳次數加 `min(10.0, gallop_count * 2.5)`；取近 3 課快跳最快末段 400 米時間 `best_final`：`<= 22.8s` 加 `+14.0`、`<= 23.8s` 加 `+9.0`、`<= 25.0s` 加 `+4.0`、`>= 27.0s` 扣 `-4.0`。並記錄操練手（騎師／助手）與拍跳評語於深度對比面板展示。
  3. **配備變動加分（`gear_bonus`，上限 `6.0`）**：對比排位配備與上仗／生涯配備，正向新配備依 `GEAR_BONUS_MAP` 加分（`B1` 初戴眼罩 `+5.0`、`CP1` 初戴羊毛面箍 `+4.0`、`B/B2` 重戴眼罩 `+3.5`、`CP2`／`V1`／`BO1` `+3.0`、`TT1` 初綁舌帶 `+2.5`、`P1`／`XB1` `+2.0`），同時輸出對應標籤；移除配備（如 `B-`）標示警示標籤不加分。

#### 維度 8：檔位與同程表現（`_score_draw_and_distance` ＋ `analyze_rail_and_layoff`）
- **計分規則**（基準分 `52.0`）：
  1. **馬場檔位偏差調整**：
     - 沙田草地 1000m 直路賽：`draw >= 10` 加 `+8.0`、`draw <= 4` 扣 `-5.0`。
     - 跑馬地賽事：`draw <= 4` 加 `+9.0`、`draw >= 10` 扣 `-8.0`。
     - 沙田其餘途程／全天候：`draw <= 5` 加 `+5.0`、`draw >= 12` 扣 `-6.0`。
  2. **同途程（誤差 `±50m`）戰績**：若有同途程往績，加減 `(top3_rate - 0.25) * 28.0 + min(10.0, wins * 4.0)`。
  3. **跑道移欄窄道加成**：當草地移欄代碼為 `C` 或 `C+3` 且排 `1–3` 檔時，額外加 `+4.0` 並標示 `窄欄利內檔` 徽章。

---

### 2.2 騎練配搭與人馬合作微調層（`connections_analyzer.py`）

[scraper/analytics/connections_analyzer.py](../scraper/analytics/connections_analyzer.py) 於賽前彙整所有馬匹過往賽績與本地 16 天歷史（嚴格限制 `date < rd_date`），在不破壞 8 維核心權重架構下給予適度正向狀態加權（疊加至 `form_score`，對應綜合分約 `+2%` 至 `+4%` 級距調節）：

| 訊號類型 | 顯示徽章 | 觸發條件 | 單項加分（疊加於 `form_score`） |
|---|---|---|---:|
| 人馬合作曾勝 | `人馬曾勝 (XW YP)` | 本場騎師過往策騎該駒曾勝出（`jh_wins >= 1`） | 1 勝 `+3.0`／2 勝以上 `+4.0` |
| 人馬合作合拍 | `人馬合拍 (XP)` | 尚未贏馬但多次上名（`jh_wins == 0` 且 `jh_top3 >= 2`） | `+2.0` |
| 騎師強配升級 | `強配升級` | 上仗為見習／減磅騎師或非前列騎師，本場改配 24 位前列騎師（`TOP_JOCKEYS`）且非減磅身份 | `+3.0` |
| 騎練黃金組合 | `👑 騎練王牌 XX%` | 騎師 × 練馬師合作 $\ge 5$ 仗且勝率 $\ge 18.0\%$（實測 $\ge 5$ 仗全用實測值；$< 5$ 仗結合 23 組 `HKJC_JT_BASELINE` 先驗動態更新） | `+3.0` |
| **總加成上限** | — | `min(7.0, bonus)` | **上限 `+7.0`** |

---

### 2.3 30% 獨立「臨場落飛與多彩池資金」模組

[scraper/analytics/live_sectional_analyzer.py](../scraper/analytics/live_sectional_analyzer.py) 實作完全獨立於 8 維恆常權重的動態市場資金模組，前端頂部設有獨立開關按鈕「**啟用臨場落飛模組（30% 動態權重）**」供即時開啟／關閉對比：

- **開關融合原則**：
  - **關閉時**：`100%` 採用 8 維恆常基礎分（`composite = baseComposite`）。
  - **開啟時**：採用 **70% 恆常基礎模型分 ＋ 30% 臨場落飛模組分**（若無任何市場數據則安全降級為基準分 `50.0`）。

- **子維度 A：獨贏／位置多時段賠率軌跡（佔模組內 60%，整體佔比 18%）**
  - 每次抓取賠率時以 `update_horse_odds_history` 追加至 `odds_history`（上限保留 `36` 筆，並強制保留**開售初賠** `[0]`、**賽前中段代表快照** `[mid]` 與**最新臨場最後 5 分鐘每分鐘快照**），同步計算賠率跌幅速率 `drop_rate_per_min`（`%/分鐘`）。
  - **總跌幅**：`drop_pct = ((ref_high - latest_win) / ref_high) * 100`，其中 `ref_high` 取軌跡歷史最高賠率（亦支援與官方 `hkjc_odds_drop_value` 取高者為 `effective_drop_pct`）。
  - **尾盤回飛反彈**：`rebound_pct = ((latest_win - ref_low) / ref_low) * 100`。
  - **臨門加速落飛**：最近 3 筆快照連續下跌（`vals[-3] > vals[-2] > vals[-1]`）且尾段累積跌幅 $\ge 10\%$。
  - **評分與訊號規則**（基準 `50.0`，限幅 `[10.0, 98.0]`）：
    * `effective_drop_pct >= 20.0%`：加 `min(34.0, 20.0 + (drop - 20.0) * 0.65)`，標示 `急跌落飛 (-XX%)`。
    * 否則若具臨門加速落飛：加 `min(28.0, 16.0 + drop * 0.5)`，標示 `臨門加速落飛 (-XX%)`。
    * 否則若 `effective_drop_pct >= 10.0%`：加 `10.0 + (drop - 10.0) * 0.85`，標示 `有飛到 (-XX%)`。
    * 否則若 `rebound_pct >= 15.0%` 且 `effective_drop_pct < 10.0%`：扣 `min(14.0, 6.0 + (rebound - 15.0) * 0.4)`，標示 `尾盤回飛 (+XX%)`；若長期大回飛 `drop_pct <= -20.0%` 扣 `min(12.0, abs(drop + 15.0) * 0.3)`。
    * **位置異常比（`place_money`）**：當 `latest_win >= 4.0` 且 `place_odds / latest_win < 0.22` 時，額外加 `+11.0` 並標示 `位置有飛`。

- **子維度 B：連贏（`QIN`）／位置Q（`QPL`）多彩池資金集中度（佔模組內 40%，整體佔比 12%）**
  - 由 `odds_parser.py` 解析同場所有 `QIN` 與 `QPL` 組合賠率矩陣，計算單駒隱含彩池份額（以單對倒數加總除以整體倒數和之兩倍，使多匹馬份額總和與獨贏隱含勝率同尺度可比）：
    $$q_i = \frac{\sum_{j \neq i} \frac{1}{O^{\text{pair}}_{i,j}}}{2 \sum_{a < b} \frac{1}{O^{\text{pair}}_{a,b}}}$$
  - 並統計每駒進入最熱（賠率最低）前 10 組配搭的次數 `qin_top10_count` 與 `qpl_top10_count`，計算交叉熱度比 `qin_heat_ratio = avg(q_QIN, q_QPL) / win_implied_prob`（若無歸一化獨贏勝率則以 `0.82 / win_odds` 換算）。
  - **交叉驗證邏輯**（`multipool_score` 基準 `50.0`，基礎加減 `min(24.0, (qin_top10 + qpl_top10) * 3.0) + clamp((qin_heat_ratio - 1.0) * 45.0, -18.0, +22.0)`，限幅 `[10.0, 98.0]`）：
    * **大戶全面落飛（`smart_money_sync`）**：獨贏跌幅 $\ge 10\%$ 且（`qin_top10 >= 3` 或 `qin_heat_ratio >= 1.15`）→ 標示 `大戶全面落飛` 並加 `+14.0`。
    * **連贏暗飛（`qin_stealth`）**：`qin_heat_ratio >= 1.22` 或（`qin_top10 >= 4` 且獨贏未跌滿 10%）→ 標示 `連贏暗飛` 並加 `+12.0`。
    * **防假落飛過濾（`fake_drop_guard`）**：若僅獨贏微跌（`5% <= drop < 20%`）但連贏／位置Q極冷（`qin_top10 == 0`、`qpl_top10 == 0` 且 `qin_heat_ratio <= 0.82`）→ 將子維度 A 偏離度壓縮至 `0.4` 倍（`50.0 + (win_pla_score - 50.0) * 0.4`）且 `multipool_score -= 10.0`，過濾尾盤假熱雜訊。
- **安全降級機制**：若歷史賽馬日（或賽前尚未開售連贏）缺少即時 `QIN`／`QPL` 數據（`has_multipool = false`），模組自動降級為 `module_score = win_pla_score`（100% 採獨贏／位置軌跡計算），保證絕不報錯。

---

## 3. 端到端數學計算流程（附完整公式與數值範例）

### 3.1 六步驟數學計算流程

設同場未退出參賽馬集合為 $\mathcal{A}$，每匹馬 $i \in \mathcal{A}$ 在對應場地軌道 $g \in \{\text{fast}, \text{slow}\}$ 下完成計算：

- **Step 1：8 維標準化（0–100 分）與原始分數抽取**  
  依公式將 8 個維度標準化並截斷至 $[5.0, 98.0]$（各維度內部依 `going_category` 自動取出 `fast` 或 `slow` 軌道分數）：
  $$\mathbf{f}_i^{(g)} = \left(f_{i,1}, f_{i,2}^{\text{raw}}, f_{i,3}^{(g)}, f_{i,4}^{(g)}, f_{i,5}^{(g)}, f_{i,6}^{(g)}, f_{i,7}, f_{i,8}\right), \quad f_{i,k} \in [5.0, 98.0]$$

- **Step 2：騎練人馬微調與上限截斷**  
  先計算騎練／人馬狀態加成（上限 `7.0`）並融入近況勢頭維度：
  $$\Delta_{\text{conn}, i} = \min\!\left(7.0,\ \Delta_{\text{人馬}} + \Delta_{\text{強配}} + \Delta_{\text{騎練王牌}}\right)$$
  $$f_{i,2} = \text{clamp}\!\left(f_{i,2}^{\text{raw}} + \Delta_{\text{conn}, i},\ 5.0,\ 98.0\right)$$
  再依當前所選權重模式（預設「實戰優選」$\mathbf{w} = (0.25, 0.30, 0.10, 0.05, 0.10, 0.10, 0.05, 0.05)$）加權得到**恆常基礎模型分**：
  $$C_{\text{base}, i} = \sum_{k=1}^{8} w_k f_{i,k}, \quad \sum_{k=1}^{8} w_k = 1$$

- **Step 3：30% 臨場落飛模組動態融合**  
  先於模組內部融合多時段獨贏／位置分 $S_{\text{WP}, i}$ 與多彩池集中度分 $S_{\text{MP}, i}$（無多彩池時安全降級為 $S_{\text{live}, i} = S_{\text{WP}, i}$）：
  $$S_{\text{live}, i} = \begin{cases} \text{clamp}\!\left(0.60\, S_{\text{WP}, i} + 0.40\, S_{\text{MP}, i},\ 10.0,\ 98.0\right), & \text{具 } \text{QIN/QPL} \\ S_{\text{WP}, i}, & \text{無 } \text{QIN/QPL} \end{cases}$$
  再依據前端「臨場落飛模組」開關決定綜合評分 $C_i$：
  $$C_i = \begin{cases} C_{\text{base}, i}, & \text{模組關閉（預設）} \\ 0.70\, C_{\text{base}, i} + 0.30\, S_{\text{live}, i}, & \text{模組開啟} \end{cases}$$

- **Step 4：Softmax 溫度校準（$\tau = 6.5$）轉化為估算勝率**  
  令 $C_{\max} = \max_{j \in \mathcal{A}} C_j$ 防止指數溢位，同時對 $C_{\text{base}, i}$ 與 $C_i$ 進行 Softmax 轉換，確保全場估算勝率嚴格歸一化至 100%：
  $$P_i = \frac{\exp\!\left((C_i - C_{\max}) / \tau\right)}{\sum_{j \in \mathcal{A}} \exp\!\left((C_j - C_{\max}) / \tau\right)}, \quad \tau = 6.5, \quad \sum_{i \in \mathcal{A}} P_i = 100\%$$
  > **為何採用 $\tau = 6.5$？** 經 `analyzer/backtest_weights.py` 於三個本地賽馬日（共 29 場）橫向實測，早期較高溫度（$\tau = 12.0$）會令機率分布過度扁平，導致 50–99 倍大冷門產生虛高勝率與大量偽正 EV 訊號（高達 183–186 注）；將 $\tau$ 收緊至 `6.5` 後，機率分布能更精確拉開實力馬與冷門的層次，大幅降低雜訊並穩定實戰 ROI。

- **Step 5：合理賠率、期望值（EV）及落飛差值計算**  
  使用香港賽馬會官方唯讀獨贏賠率 $O_{\text{HKJC}, i}$（須 $> 1.0$）：
  $$O_{\text{fair}, i} = \frac{1}{P_i}, \qquad EV_i = \left(P_i \times O_{\text{HKJC}, i} - 1\right) \times 100\%, \qquad \text{Overlay}_i = \frac{O_{\text{HKJC}, i}}{O_{\text{fair}, i}}$$
  開啟 30% 臨場落飛模組時，同步計算估值變動差值（供排位表直接對照）：
  $$\Delta EV_i = EV_{\text{dyn}, i} - EV_{\text{base}, i}$$

- **Step 6：獨贏／位置官方派彩換算與策略 ROI 結算**  
  以香港賽馬會每注基本單位 `$10`（`UNIT_STAKE = 10`）、官方獨贏每 \$10 派彩 $D_{\text{win}, i}$ 與位置每 \$10 派彩 $D_{\text{pla}, i}$ 結算各策略之「$u_W$ 註獨贏 ＋ $u_P$ 註位置」籃子：
  $$\text{Stake}_i = 10 \times (u_W + u_P)$$
  $$\text{Payout}_i = u_W \cdot D_{\text{win}, i} \cdot \mathbb{I}(\text{rank}_i = 1) + u_P \cdot D_{\text{pla}, i} \cdot \mathbb{I}(D_{\text{pla}, i} > 0)$$
  $$\text{Net Profit} = \sum \text{Payout} - \sum \text{Stake}, \qquad \text{ROI (\%)} = \frac{\sum \text{Payout} - \sum \text{Stake}}{\sum \text{Stake}} \times 100\%$$

### 3.2 單場簡化數值推演範例（4 駒縮影示範）

假設一場好地賽事採預設「**實戰優選**」權重 $\mathbf{w} = (0.25, 0.30, 0.10, 0.05, 0.10, 0.10, 0.05, 0.05)$、$\tau = 6.5$：

#### (A) 原始 8 維分數與騎練人馬微調（Step 1–2）

| 馬號／馬名 | 評分 (25%) | 原始近況 | 騎練加權 (`bonus`) | 調整近況 (30%) | 走位末段 (10%) | 健康血統 (5%) | 場地 (10%) | 步速矩陣 (10%) | 試閘快跳 (5%) | 檔位同程 (5%) | 基礎分 $C_{\text{base}}$ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1號 銳利飛駿** | 66.0 | 62.0 | `+7.0` | 69.0 | 74.0 | 76.0 | 64.0 | 66.0 | 64.0 | 60.0 | **67.60** |
| **2號 大熱之星** | 74.0 | 75.0 | `+3.0` | 78.0 | 66.0 | 76.0 | 72.0 | 70.0 | 70.0 | 68.0 | **73.40** |
| **3號 穩健領放** | 68.0 | 68.0 | `0.0` | 68.0 | 66.0 | 76.0 | 68.0 | 68.0 | 64.0 | 64.0 | **67.80** |
| **4號 遠征長途** | 56.0 | 56.0 | `0.0` | 56.0 | 54.0 | 58.0 | 56.0 | 54.0 | 54.0 | 52.0 | **55.40** |

> 驗算 1號 基礎分：$0.25(66) + 0.30(69) + 0.10(74) + 0.05(76) + 0.10(64) + 0.10(66) + 0.05(64) + 0.05(60) = 16.50 + 20.70 + 7.40 + 3.80 + 6.40 + 6.60 + 3.20 + 3.00 = 67.60$。

#### (B) Softmax 勝率轉換、臨場落飛融合與 EV 計算（Step 3–5）

設官方唯讀獨贏賠率為：1號 `6.2`、2號 `1.8`、3號 `3.0`、4號 `16.0`；其中 1號 出現「急跌落飛 ＋ 連贏資金捧場」，得臨場模組分 $S_{\text{live}, 1} = 62.0$，其餘三駒資金平穩（$S_{\text{live}} = 50.0$）。

1. **關閉落飛模組（100% 恆常基礎，$C_{\max} = 73.40$，$\sum e^{(C_j - 73.40)/6.5} = 1.8949$）**：
   - 1號 銳利飛駿：$\exp((67.60-73.40)/6.5) = 0.4097 \Rightarrow P_1 = \mathbf{21.62\%}$，合理賠率 `4.63`，官網 `6.2` → $EV_1 = 0.2162 \times 6.2 - 1 = \mathbf{+34.1\%}$（符合正值博與半冷高值博，且勝率 $\ge 15\%$ 獲標示「實力值博」）。
   - 2號 大熱之星：$\exp(0) = 1.0000 \Rightarrow P_2 = \mathbf{52.77\%}$，合理賠率 `1.89`，官網 `1.8` → $EV_2 = \mathbf{-5.0\%}$（略偏熱）。
   - 3號 穩健領放：$\exp((67.80-73.40)/6.5) = 0.4225 \Rightarrow P_3 = \mathbf{22.30\%}$，合理賠率 `4.48`，官網 `3.0` → $EV_3 = \mathbf{-33.1\%}$。
   - 4號 遠征長途：$\exp((55.40-73.40)/6.5) = 0.0627 \Rightarrow P_4 = \mathbf{3.31\%}$，合理賠率 `30.22`，官網 `16.0` → $EV_4 = \mathbf{-47.1\%}$（勝率 $< 5\%$ 可一鍵收合）。

2. **開啟 30% 落飛模組（$C_i = 0.70\,C_{\text{base}, i} + 0.30\,S_{\text{live}, i}$，$C_{\max} = 66.38$，$\sum e = 2.6227$）**：
   - 1號 綜合分 $C_1 = 0.70(67.60) + 0.30(62.0) = 65.92 \Rightarrow P_1$ 升至 **35.52%**（合理賠率 `2.82`），$EV_1$ 由 `+34.1%` 急升至 **`+120.2%`**（排位表顯示 `原 +34.1% ▲+86.2%`）。
   - 2號 綜合分 $C_2 = 0.70(73.40) + 0.30(50.0) = 66.38 \Rightarrow P_2$ 降至 **38.13%**，$EV_2$ 降至 **`-31.4%`**（顯示 `原 -5.0% ▼-26.4%`）。

#### (C) 賽後官方派彩覆盤結算（Step 6，關閉落飛基礎版為例）

假設官方賽果：**2號 冠軍**（獨贏派彩 `$18.0`／位置派彩 `$11.5`）、**1號 亞軍**（位置派彩 `$21.5`）、**3號 季軍**：
- **模型預測首選**（選 `2號`，投 `$10` 獨贏 ＋ `$30` 位置 = 本金 `$40`）：命中冠軍與位置，派彩 $= 1 \times 18.0 + 3 \times 11.5 = \mathbf{\$52.5}$，淨盈虧 **`+$12.5`**（**`ROI +31.2%`**）。
- **正值博率策略**（投 EV 最高 1 匹 `1號`，投 `$10` 獨贏 ＋ `$30` 位置 = 本金 `$40`）：命中亞軍位置，派彩 $= 0 + 3 \times 21.5 = \mathbf{\$64.5}$，淨盈虧 **`+$24.5`**（**`ROI +61.3%`**）。
- **半冷高值博策略**（選 `1號`，每匹投 `$10` 獨贏 ＋ `$50` 位置 = 本金 `$60`）：命中亞軍位置，派彩 $= 0 + 5 \times 21.5 = \mathbf{\$107.5}$，淨盈虧 **`+$47.5`**（**`ROI +79.2%`**）。

---

## 4. 共用資料清洗層、16 維 Linear_F 與 P1b 止血策略規格

### 4.1 共用資料清洗層（Data Sanitizer，[analyzer/data_sanitizer.py](../analyzer/data_sanitizer.py)）

`scraper/` 與 `analyzer/` 共用 4 條三季實證驗證之硬清洗規則與班次推斷機制：

1. **平頭馬（Dead-Heat）名次補救（`rescue_dead_heat_rank`）**：針對未退出馬匹若 `rank` 為空，以正規表達式 `^\s*(\d+)` 解析 `rank_text`（例如 `"2 平頭馬"` $\rightarrow$ `rank = 2`），並標記 `is_dead_heat = True`。
2. **物理異常分段過濾（`is_valid_sectional`）**：凡 `last_400m_sec` 不在 `[20.8, 30.0]`、`last_200m_sec` 不在 `[10.2, 16.5]`、中段 200m 耗時（`last_400m_sec - last_200m_sec`）不在 `[9.5, 16.0]`，或負於頭馬超過 `15.0` 馬位卻排末段前 3 者，一律判定分段資料無效（置為 `None`）不納入運算。
3. **全天候泥地「封地」場地校正（`sanitize_going_category`）**：凡 `surface` 屬「全天候」且 `going` 含「封／濕／慢／軟」者，強制歸類為 `going_category = "slow"`。
4. **競賽事件替代舊獸醫快取（`extract_incident_signals`）**：完全停用覆蓋偏差的舊季節快取，改由歷史出賽 `incident_text` 擷取「上仗受阻／走外疊（且負 `<= 4.5` 馬位）」反彈訊號，以及 90 日內健康／退出紅燈（`氣管內有很多血|流鼻血|喘鳴症|心律不正常|著令退出|不良於行|必須試閘及格` 或 `WV`）。
5. **官方真實班次還原（`infer_race_class`）**：將籠統的「讓賽」依據官方 `rating_band`（`40-0` $\rightarrow$ `第五班`、`60-40` $\rightarrow$ `第四班`、`80-60` $\rightarrow$ `第三班`、`100-80` $\rightarrow$ `第二班`、`100+` $\rightarrow$ `第一班`）或賽事名稱自動還原。

### 4.2 16 維 Z-Score `Linear_F` 事前模型與 5 維正交共振

依據 [analyzer/linear_f_engine.py](../analyzer/linear_f_engine.py) 與靜態係數設定 [analyzer/linear_f_model.json](../analyzer/linear_f_model.json)（經 1,965 場清洗後三季本地賽事 Conditional Logit 擬合，$\lambda = 0.05$）：

- **16 維同場標準化特徵（$Z \in [-3.0, +3.0]$，嚴格僅使用早於賽日之歷史數據）**：
  `f_recent6_form`、`f_last_beaten`、`f_sec400_z`、`f_sec200_kick`、`f_unlucky_last`、`f_vet_red_90d`、`f_career_bleed_roar`、`f_rail_draw_bias`、`f_pace_style_fit`、`f_cd_going_apt`、`f_jockey_90d`、`f_trainer_90d`、`f_jt_combo_365d`、`f_class_drop`、`f_weight_relief`、`f_layoff_fresh`。
- **兩組機率與值博欄位嚴格分離**：
  - `pre_race_win_prob` / `pre_race_fair_odds` / `pre_race_ev`：純事前 16 維 `Linear_F` 輸出（嚴格 0% 臨場落飛），為頂部「**全場焦點**」唯一資料來源，不受單場「臨場落飛模組（30%）」開關影響。
  - `live_win_prob` / `live_fair_odds` / `live_ev`：8 維實戰優選融合 30% 臨場落飛模組（$\tau = 6.5$），供單場 `R1–RN` 切換臨場追蹤使用。
- **5 維市場低估正交共振分（`ortho_score`）**：依實證固定比例合成 `f_pace_style_fit` (`35%`)、`f_rail_draw_bias` (`25%`)、`f_weight_relief` (`15%`)、`f_unlucky_last` (`15%`)、`f_class_drop` (`10%`) 並作同場標準化（排除含 `has_vet_red_90d` 紅燈馬匹）。

### 4.3 高勝算環境／地雷標記與 `P1b` 止血注碼規格

- **高勝算環境（`race_tags.soft_spots`，事前可知）**：`一二班高班局`（一／二班／級際賽）、`少馬清晰局`（`7–10` 匹）、`泥地結構局`（全天候）、`單頭領放局`（領放馬 $\le 2$ 匹）、`五班連贏觀察`（第五班僅觀察連贏結構）。
- **場次與單駒地雷（`race_tags.minefields` & `risk_flags`）**：`谷草內檔過熱警號`（跑馬地 `1000–1200m` 排 `1–5` 檔前置前 3 熱門）、`冷門獨贏禁區`（`>= 15.0x` 禁用獨贏）、`三四班大混戰`（第三／四班且 `>= 13` 匹或初出馬 `>= 2` 匹）、`少馬只派2位`（`<= 6` 匹時位置轉純獨贏）、`90日健康紅燈`。
- **場次分頁訊號燈（單一綠點）**：僅於該場當前「模型首選」符合 `P1b` 實際投注門檻（`odds < 6.0` 且總建議注碼 `> 0`）時於分頁右上角亮單一綠點，並隨權重預設、30% 臨場落飛開關與場地模擬即時同步；`preview` 訪客第 3 場起維持 🔒 且零標記。

依據 [web/js/ev_engine.js](../web/js/ev_engine.js)、[analyzer/linear_f_engine.py](../analyzer/linear_f_engine.py) 及 [web/js/review_panel.js](../web/js/review_panel.js)，所有值博率（EV）策略皆須通過基礎雜訊過濾門檻：
- **基礎有效門檻**：`win_prob >= 8.0%`（`EV_MIN_WIN_PROB = 0.08`）且 `win_odds <= 35.0`（`EV_MAX_ODDS = 35.0`）。

| 策略名稱 | 篩選與觸發條件 | 單場上限 | 止血注碼規則（每單位 `$10`；`<= 6` 匹位置轉純獨贏） | 派彩與命中規則 |
|---|---|---|---|---|
| **模型估算首選** | 全場模型估算勝率第 1 名 | 1 匹 | 僅於 **`odds < 6.0` 時出手 `$10W + $30P`**（`$40`）；若 `>= 6.0x` 標示「高賠首選・建議觀望」投入 **`$0`** | 第 1 名得 `1×Win + 3×Pla`；位置得 `3×Pla` |
| **正值博率策略** | `EV > 0%`、勝率 `>= 8%`、賠率 `<= 35.0` | 名單取前 2 匹，覆盤僅投 EV 最高第 1 匹 | `< 15.0x` 投 **`$10W + $30P`**；`15.0–35.0x` **嚴格純位置 `$0W + $30P`**（禁買獨贏） | 依實際投入 `W/P` 單位與官方派彩結算 |
| **半冷高值博策略** | `EV >= 15%`、`6.0 <= 賠率 <= 35.0`、勝率 `>= 8%` | 按 EV 取前 3 匹 | `< 15.0x` 投 **`$10W + $30P`**；`15.0–35.0x` **嚴格純位置 `$0W + $30P`**；**單場總預算封頂 `$120`** | 每匹獨立計算派彩，上限 `$120` 止血 |
| **連贏投注參考** | 前 2 名配搭 $s_i = 1.075 \ln(q_i) + 0.03 \cdot \text{ortho\_score}_i$ | 僅取前 2 單注（`#A × #B`） | 大熱 `<= 4.5x` 投 **`$10` 單注**；大熱 `> 4.5x` 標示「**混戰觀望（投入 `$0`）**」，不計入累計 ROI | 對照 `dividends.quinella` 結算命中與派彩 |
| **位置Q投注參考** | 共用前 2 名單注配搭（`#A × #B`），含混戰止血場 | 僅取前 2 單注（`#A × #B`） | 出賽 `>= 7` 匹投 **`$10` 單注**（依沙田泥地／三班／五班／混戰護盤顯示實證標籤）；少馬場 `<= 6` 匹不設位置Q（投入 **`$0`**） | 對照嚴格邊界解析之官方 `dividends.quinella_place` 結算 |

> **純事前「全場焦點」頁籤與 5 卡策略面板連動**：頂部分頁列最左側設為單行粗體 **`全場焦點`**，僅讀取純事前 `Linear_F` 與 5 維正交共振數據並配合 4 項快捷篩選膠囊；切換單場權重或臨場 30% 開關不會更改「全場焦點」數字，但會即時反映於單場排位表及策略覆盤面板。單場頁面的 **4 張 KPI 摘要卡片預設收摺**（顯示精簡單行「`▸ 展開本場摘要指標`」與右側摘要），點擊可展開／收合；「連贏投注參考」與「位置Q投注參考」置於三大核心策略卡下方，並同步納入「本日已完賽累計覆盤」5 列合計（嚴格共用單一計算核心）。

---

## 5. 三級前端登入鎖與角色權限矩陣

### 5.1 SHA-256 雜湊驗證與無洩漏啟動流程

[web/js/auth.js](../web/js/auth.js) 與 [web/css/auth.css](../web/css/auth.css) 實作純靜態三級權限控制：

1. **未驗證前完全隱蔽**：
   - `web/index.html` 預設為 `<body class="auth-locked">` 及 `<title>Workspace Portal - Sign In</title>`；在 `auth-locked` 狀態下，CSS 強制隱藏所有 `.topbar`、`.container`、`.excel-chrome-top`、`.excel-sheet-bar`、`.footer` 等業務內容，確保頁面原始視窗不顯示任何賽馬或個人資訊。
   - 快捷鍵保護：於 `auth-locked` 狀態下停用 `Alt + E` 與雙擊 `Esc` 切換 Excel 扮工模式，且 `html.excel-stealth-preload` 僅於檢測到有效認證階段時才啟用預載樣式。
2. **隨機鹽值 ＋ Web Crypto API 驗證（零明文原則）**：
   - 前端僅儲存受保護帳號對應的隨機 32 字元 Hex `salt`、SHA-256 雜湊值 `hash` 與 `role`（**任何原始碼或註解中嚴禁儲存或出現明文帳密**）。
   - 登入時透過瀏覽器原生 `window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(`${salt}:${username}:${password}`))` 計算 64 字元 Hex 摘要進行比對；表單支援密碼「顯示／隱藏」切換。
3. **階段持久與安全登出**：
   - Token 鍵值為 `hkjc_portal_auth_v1`。勾選「保持登入 7 天」（限 `admin` 與 `standard`）寫入 `localStorage`（有效期 `REMEMBER_TTL_MS = 7 天`）；未勾選或 `preview` 訪客寫入 `sessionStorage`（有效期 `SESSION_TTL_MS = 24 小時`）。
   - 點擊正常模式右上角或 Excel 工具列右側之「登出」（訪客為「切換／登入帳號」）時，立即清除雙儲存階段、重置 `body.auth-locked` 與中性標題，並由 `onLoggedOut()` 清空所有已渲染的表格、KPI、覆盤與對比 DOM。

### 5.2 三級角色權限對照表（正常模式 & Excel 扮工模式同步執行）

| 功能／數據範圍 | 用戶 1：`admin`（完整管理） | 用戶 2：`standard`（一般會員） | 用戶 3：`preview`（訪客預覽） |
|---|---|---|---|
| **登入方式** | 帳密（隨機 Salt ＋ SHA-256） | 帳密（隨機 Salt ＋ SHA-256） | 點擊登入頁「**訪客預覽（免登入）**」一鍵進入 |
| **賽馬日範圍** | 開放近 16 天全部真實賽馬日與下拉切換 | **開放最新 2 個賽馬日切換**（隱藏「近 16 天」字眼並防護更早賽日參數） | **鎖定最新 1 個賽馬日**（停用下拉切換） |
| **開放場次** | 全部場次（第 1 場至最後一場） | 全部場次（第 1 場至最後一場） | **僅開放第 1 場與第 2 場**；第 3 場起（含 Excel 底部 `R3_Data` 起分頁）標示 🔒 上鎖、禁止點擊且不渲染任何馬匹與覆盤數據 |
| **權重模式切換** | 開放「實戰優選／著重近況／著重場地」切換 ＋ **顯示全部 8 維實際比例百分比與 30% 落飛標籤** | 開放模式切換，但**徹底隱藏所有權重百分比數字**（含按鈕明細列、Excel 公式欄及並排對比文字） | 開放模式切換，**徹底隱藏所有權重百分比數字** |
| **數據管理控制** | 開放「手動提取數據」（本地 `/api/fetch`／線上 `gh_pat`）、模式選單與「重設／設定 Token」 | **完全隱藏**手動提取控制列與 Excel 刷新按鈕（`body.role-no-manage`） | **完全隱藏**手動提取控制列與 Excel 刷新按鈕 |
| **賽後覆盤範圍** | 全日已完賽場次累計覆盤 | 全日已完賽場次累計覆盤 | **僅計算與顯示頭兩場**（`maxAllowedRaceNo = 2`） |
| **Excel 扮工模式** | 開放（`Alt + E`／雙擊 `Esc`／右上角按鈕） | 開放（同步套用無百分比＋鎖定單日規則） | 開放（同步鎖定 `R3_Data` 起底部分頁並顯示「切換／登入帳號」） |

---

## 6. 前端雙皮膚介面與決策工具

### 6.1 馬會皇室藍專業數據儀表板（正常模式）

依據 [web/css/dashboard.css](../web/css/dashboard.css)、[web/js/table_view.js](../web/js/table_view.js)、[web/js/compare_panel.js](../web/js/compare_panel.js) 與 [web/js/bet_tracker.js](../web/js/bet_tracker.js)：

- **官方視覺規範與色彩系統**：
  - 主色調（`--navy`）：HKJC 皇室深藍 `#003366`（頂部導覽列、主要按鈕、選中場次與表頭）；互動高亮藍（`--accent`）：`#0055A5`；金黃輔色（`--gold` / `--gold-dark`）：`#D4AF37` / `#B8860B`（用於「降班首戰」、「實力值博」、「👑 騎練王牌」與「冠軍」徽章）。
  - 語意功能色：正值博率採用高對比翠綠 `#15803D` 配淺綠底 `#F0FDF4`／`#F6FEF9`；偏熱負值博／警示採暗紅 `#B91C1C` 配 `#FEF2F2`；整體採極淺冷灰白底 `#F4F6F9` 配純白卡片 `#FFFFFF` 與細灰分隔線 `#E2E8F0`，杜絕厚重陰影與非必要裝飾動畫。
- **核心臨場決策輔助組件**：
  1. **每場頂部「本場速覽」摘要列（`renderQuickBrief`）**：自動彙整三項關鍵結論——① 預期步速形勢與移欄重點（如 `C / C+3` 窄跑道利 1–3 檔內檔）；② 焦點正值博馬匹（最多 2 匹，列明賠率、勝率與 EV）；③ 自動偵測風險提示（如大熱偏熱、前段火併、單頭領放、上仗受阻、健康／喘鳴留意、多彩池異動、久休復出或大量初出馬）。
  2. **一鍵「隱藏低勝算 (`<5%`)」與訊號篩選**：除「全部馬匹／正值博（最高前 2 匹）／半冷高值博（最高前 3 匹）／有異動訊號馬匹」篩選外，可隨時一鍵收合模型估算勝率 `< 5%` 馬匹，聚焦具競爭力馬群；另提供「馬號／值博率／模型勝率／獨贏賠率／現時評分」五種排序。
  3. **落飛前後 $\Delta EV$ 即時對比**：當開啟「啟用臨場落飛模組（30% 動態權重）」時，排位表每個 EV 數值下方自動附加 `原 +XX.X% ▲+YY.Y%`（或 `▼-YY.Y%`）差異標記，直觀呈現資金流入／回飛退熱對估值的影響。
  4. **2 至 4 匹馬並排深度對比面板（`renderComparePanel`）**：包含摘要對比卡、**8 大模型維度能力雷達圖**、**場地 × 步速 2×2 表現對比長條圖（平均名次／平均負馬位切換）**與交叉數據表、**騎練配搭與人馬戰績及休戰間隔**、**臨場落飛賠率軌跡（初賠 → 中段 → 現賠）與 `QIN`／`QPL` 連贏熱度**、**配備變動歷史與同場步速形勢適應度評估**、**近期試閘與快跳紀錄**以及**近 6 仗詳細賽績**。
  5. **本地個人注單與盈虧記錄器（`bet_tracker.js`）**：儲存於瀏覽器 `localStorage`（鍵名 `hkjc_personal_bets_v1`），支援從表格「`+記注`」按鈕或下方表單新增獨贏（`WIN`）／位置（`PLA`）與「模擬／實戰」注單，並支援「本場／本日／全部」範圍切換，**完全獨立於模型理論 ROI**，自動對照馬會官方派彩結算個人實際淨盈虧與 ROI%。

### 6.2 Excel 扮工模式（Office Stealth Mode）

[web/js/excel_stealth.js](../web/js/excel_stealth.js) 與 [web/css/excel_stealth.css](../web/css/excel_stealth.css) 提供一鍵偽裝成 Microsoft Excel 桌面版工作表之隱蔽皮膚，資料與運算核心與正常模式 100% 同步：

- **無縫切換與狀態記憶**：透過右上角「`📊 扮工模式`」按鈕或快捷鍵 **`Alt + E`**／**`420ms` 內連按兩次 `Esc`** 切換，狀態存入 `localStorage`（`hkjc_excel_stealth_v1`），分頁標題隨即更新為中性檔案名稱 **`Q4_Performance_Matrix_2026.xlsx - Excel`**。
- **高擬真介面與暗號設計**：
  - **深草綠標題列（`#217346`）與功能區（Ribbon）**：還原「自動儲存／儲存／復原／檔案／常用／插入／公式／資料」視覺列與字型設定裝飾；將「賽馬日選單」、「場地基準」、「權重公式集」、「動態修正係數（落飛開關）」、「篩選（全部／正偏差／高值博／附註記列）」、「排序」與「隱藏 `<5%`」自然內嵌至功能區控制項中。
  - **名稱方塊與 `fx` 公式列**：表格上方顯示 `A` 至 `L` 欄標、左側顯示 `1` 至 `N` 列號與 `1px` 細灰格線；點擊任一儲存格即亮起 `#217346` 綠框並同步更新名稱方塊（如 `L2`）與 `fx` 列數值／模擬公式（例如 `=ROUND(EV_CALC(I2,J2),2)`、`=ROUND(MODEL_PROB(E2:H2),4)`，絕不洩露受限角色的權重比例）。
  - **低調暗號與儲存格批註**：隱藏所有彩色大徽章、皇冠圖示與進度條；正值博馬匹轉為極淡綠「設定格式化的條件」底色；所有異動與高階量化訊號（實際賽果、實力值博、半冷高值博、走位結構、健康血統、競賽事件、末段追勢、臨場落飛、騎練人馬、降班增縮程、配備變動、窄欄／休戰提示）統一收斂為 C 欄馬名儲存格右上角的**經典紅色／橘色小三角批註標記**，僅當滑鼠懸停時才浮現經典黃色批註框（`#excelCommentBox`）顯示完整摘要。
  - **底部工作表分頁列**：將原本頂部場次切換移至視窗底部，最左側轉化為粗體 **`全場焦點`**，右側依序為 `R1_Data`、`R2_Data`…（未完賽帶 `*` 號，訪客預覽第 3 場起標示 `🔒` 鎖定），右側顯示模擬 Excel 狀態列「`計數: N 筆 | 正偏差: K 筆 | 就緒`」。

---

## 7. GitHub Actions 自動化排程與臨場高頻機制

[.github/workflows/hkjc-auto-update.yml](../.github/workflows/hkjc-auto-update.yml) 與 [scraper/run.py](../scraper/run.py) 共同構成全自動無人值守雲端更新管線：

### 7.1 完整排程時間表（HKT = UTC+8）

| 排程目的 | Cron（UTC） | 香港時間（HKT） | 對應 Job 與上限時長 | 執行模式與行為說明 |
|---|---|---|---|---|
| 賽前初版排位抓取 | `0 13 * * 2,5` | 逢星期二、五 `21:00` | Job 2（25 分鐘） | `full`：排位公布後抓取全部場次排位、往績、試閘快跳、血統健康與開售初賠快照 |
| 每日賽日早上校對 | `0 2 * * *` | 每日 `10:00` | Job 2（25 分鐘） | `full`：經 `--check-raceday` 把關，覆蓋所有週三／六／日及特別假期賽馬日早上排位異動 |
| 星期三夜賽盤中監控 | `*/5 10-15 * * 3` | 逢星期三 `18:00–23:55` 每 5 分鐘 | Job 1（10 分鐘） | `--live-window --auto-push`：刷新 `WIN/PLA/QIN/QPL`，進入最後 5 分鐘自動高頻抓數 |
| 星期六、日日賽／黃昏賽 | `*/5 4-14 * * 6,0` | 逢星期六、日 `12:00–22:55` 每 5 分鐘 | Job 1（10 分鐘） | `--live-window --auto-push`：兼顧冬季日賽與夏季黃昏賽（無本地賽約 10 秒安全跳過） |
| 2026/27 特別假期賽日 | `*/15 4-15 <日> <月> *` | 特別日 `12:00–23:45` 每 15 分鐘 | Job 1（10 分鐘） | `--live-window --auto-push`：同步覆蓋全部 7 個非週三／六／日假期與調動賽馬日（見 8.4 節清單） |
| 夜賽／日賽／假期結算 | `30 15 * * *` / `45 10 * * 6,0` | 每日 `23:30`／週末 `18:45` | Job 2（25 分鐘） | `results-only`：自動抓取全日最終賽果、派彩與覆盤，維持 16 天存檔（非賽日自動跳過） |
| 手動／網頁按鈕觸發 | `workflow_dispatch` | 隨時手動觸發 | Job 1 或 Job 2 | 支援網頁「手動提取數據」選擇 `full` / `odds-only` / `live-window` / `results-only`（強制放行） |

### 7.2 前置 `--check-raceday` 輕量檢測關卡

為避免非賽馬日或僅有海外轉播賽的日子浪費雲端時數或產生紅叉錯誤，兩個 Job 皆於 `playwright install chromium` **之前**先安裝輕量套件（`httpx`、`beautifulsoup4`、`lxml`）並執行 `python -m scraper.run --check-raceday --mode <mode>`：
- 僅以 `httpx` 讀取 HKJC 排位表首頁，嚴格驗證是否有本地賽事（`venue_code` 為 `ST` 或 `HV`）：
  - `mode == "full"`：檢查最近本地賽馬日是否落於香港時間今日或未來 48 小時內（`0 <= delta_days <= 2`）。
  - `mode` 為 `odds-only`、`results-only` 或 `live-window`：必須最近本地賽馬日**正好等於香港時間今日**（`delta_days == 0`）。
- 檢測結果寫入 `$GITHUB_OUTPUT`（`should_run`、`raceday_date`、`venue_code`）；若 `should_run != "true"`，Workflow 印出「今日無香港本地賽馬賽事」或「非更新窗口」並於 **15 秒內安全結束**，不啟動 Playwright 亦不產生任何 Git 提交；若由手動 `workflow_dispatch` 觸發則強制 `should_run=true`。
- 若當日進入盤中（Job 1）或賽後（Job 2）時發現 `data/history/${RD_DATE}.json` 尚未建立，工作流程會自動補跑一次 `python -m scraper.run` 建立完整排位檔再繼續更新。

### 7.3 開跑前 5 分鐘 `--live-window` 高頻機制與防衝突設計

- **臨場高頻迴圈邏輯（`run_live_window`）**：
  1. `evaluate_live_window_state` 檢查資料日期是否等於香港時間今日，並比對所有未完賽場次之預定開跑時間 `post_time`（`HH:MM HKT`）。
  2. **非最後 5 分鐘時段**（距離最近一場開跑 `> 5.0` 分鐘或已無未開跑場次）：執行單次 `--odds-only` 更新多池賠率快照，若啟用 `--auto-push` 則提交並退出，絕不空轉浪費雲端時數。
  3. **進入最後 5 分鐘高頻窗口**（任一未完賽場次落入 `T - 5 分鐘` 至 `T + 1 分鐘`，即 `-1.0 <= mins <= 5.0`）：啟動迴圈（每 `60 秒` 為一週期，動態扣除本輪執行耗時 `sleep_sec = max(5.0, 60.0 - elapsed)`，單次 Job 上限 `max_loops = 8` 輪且受 `timeout-minutes: 10` 保護）：
     - 每輪只針對所有尚未完賽場次（`pending_races`）快速刷新 `WIN`、`PLA`、`QIN`、`QPL` 賠率並同步檢查是否剛完賽寫入派彩。
     - 隨即透過 `git_sync_live_odds` 即時提交並推送 `data/`（訊息如 `chore: live odds R3 T-4min`），直到該場正式開跑或離開窗口後自動結束迴圈。
- **併發保護與安全推送**：
  - 工作流程設定 `permissions: contents: write` 與全域佇列保護 `concurrency: { group: hkjc-auto-update, cancel-in-progress: false }`，確保相鄰觸發的工作流程依序排隊不互搶鎖定。
  - 每次提交前先以 `git diff --staged --quiet` 檢查 `data/` 是否確實有內容變動，並於每次推送前強制執行 `git pull --rebase origin main` 再 `git push origin HEAD:main`，防止雲端遠端分叉衝突。

---

## 8. 獨立持續數據歸檔與實盤軌跡系統（Pre-Race ＋ T-5 全盤口 ＋ T+24h 對賬）

為長期累積馬會開跑後即清除之揮發性臨場盤口結構數據（供未來達 150–300 場後進行實盤 Alpha 研究與回測），專案另建置完全獨立於前端網頁與既有 `odds-only` 流程的持續歸檔管線：

### 8.1 儲存隔離與 Gzip 壓縮設計
- **檔案路徑**：`data/live_archive/{season}/{date}_{venue}.json.gz`（例如 `data/live_archive/2026-27/2026-12-09_HV.json.gz`）搭配輕量索引 [archive_index.json](../data/live_archive/archive_index.json)。
- **體積控管**：採緊湊 JSON ＋ `gzip`（`compresslevel=6`）壓縮，單個已對賬賽馬日僅約 **30–250 KB**，不影響網站載入亦不膨脹倉庫體積。

### 8.2 核心腳本與 4 種執行模式（[scripts/live_data_archiver.py](../scripts/live_data_archiver.py)）
1. `--mode pre_race`：鎖定賽前排位完整狀態（包含精準評分、負磅、減磅、排位體重與變化、配備歷史、透過 `btresult` 補齊之近 90 日試閘真實名次與總匹數、近期獸醫與喘鳴紀錄、預期跑法、以及封存無未來函數之事前 `Linear_F` 勝率、`ortho_score` 與高勝算環境／地雷標籤），並寫入首筆開盤全盤口快照。
2. `--mode live_window --max-minutes 13`（防 Cron 延遲滑動輪詢器）：
   - 嚴格僅於香港本地賽馬日執行；透過 `decide_live_window_cadence` 依各場距離預計開跑分鐘數動態調整頻率：
     * `-2.0 <= mins_to_post <= +6.0`（T-5 黃金急跌區）：每 **30 秒** 錄製一筆全盤口快照（`WIN`／`PLA` 全場每駒位置賠率／`QIN`／`QPL` 兩兩矩陣 ＋ 四池投注總額 ＋ 場地掛牌與退出馬號）。
     * `+6.0 < mins_to_post <= +16.0`：每 **2 分鐘** 錄製一筆。
     * `+16.0 < mins_to_post <= +65.0`：僅錄製 **1 筆**後立即結束以節省雲端時數。
     * 超過尾場開跑 +15 分鐘或非本地賽馬日：安全退出。
3. `--mode post_race`（T+24h 完整對賬）：檢查過去 3 天內待對賬或多駒欠缺 `incident_text` 的歸檔賽日，補齊 `localresults` 完整名次（含平頭馬補救）、四池官方派彩（含 `位置Q`）、`沿途走位`、經 `analyzer/data_sanitizer.py` 清洗之 `sectional` 與 `racereportfull` 全文競賽事件報告。
4. `--mode local_daemon`：供本機於賽馬日長駐背景執行（T-5 區間每 20 秒錄製一筆），每輪自動寫入壓縮歸檔。

### 8.3 衍生臨場資金指標（`derived_live_signals`）
於盤口快照更新與賽後對賬時同步封存每駒結構訊號：
- **多時段軌跡與急跌幅度**：`open_win_odds`、`t60`、`t15`、`t5`、`t1`、`final_win_odds`，以及 `win_drop_t15_t1_pct`、`win_drop_t5_t1_pct`。
- **Stern ($\gamma=0.81$) 位置－獨贏結構偏離（`pla_win_divergence`）**：以真實 `PLA` 隱含入位率減去由同快照 `WIN` 賠率依 Stern-Harville 順序抽樣推算的理論入位率。
- **連贏矩陣隱含勝率偏離（`qin_win_divergence`）**：由全場 `QIN` 兩兩配對倒數和邊際反推隱含勝率，對比同快照 `WIN` 隱含勝率。
- **尾段彩池湧入佔比（`late_pool_surge_pct`）**：T-5 至最終快照新增投注額佔最終總池比例。

### 8.4 獨立雲端排程與 2026/27 特別假期賽日全覆蓋（[.github/workflows/archive_live_odds.yml](../.github/workflows/archive_live_odds.yml)）
設定獨立佇列 `concurrency: hkjc-live-archive` 與最多 3 次重試之 `git pull --rebase --autostash && git push`，僅提交 `data/live_archive/` 變更，確保與網站既有 `hkjc-auto-update.yml` 完全零衝突：
- **每日賽前（`0 2 * * *` / HKT 10:00）**：僅於當日（HKT）確實為香港本地賽馬日時寫入 `pre_race`；非賽馬日於 **5 秒內**安全退出（0 寫檔、0 commit）。
- **常規與特別假期盤中滑動錄製（`--mode live_window --max-minutes 13`）**：常規週三夜賽 `*/15 10-15 * * 3`（HKT 18:00–23:45）、常規週六／日 `*/15 4-14 * * 6,0`（HKT 12:00–22:45），並依據官方賽期清單 [fixtures_2026_27.json](../data/live_archive/fixtures_2026_27.json)（共 63 個本地賽馬日，已與 2027 法定假期核心保底聯集合併）為全季 7 個非週三／六／日賽日於兩個 Workflow 同步寫入精準 cron（末欄星期固定為 `*`）：

| 日期 | 星期 | 馬場／賽制 | Cron（UTC） | 香港時間覆蓋視窗 | 來源與備註 |
|---|---|---|---|---|---|
| `2026-12-29` | 週二 | HV 夜賽 | `*/15 4-15 29 12 *` | `12:00–23:45 HKT` | 官方賽期表（除夕前夕特別調動夜賽） |
| `2027-01-01` | 週五 | ST 日賽 | `*/15 4-15 1 1 *` | `12:00–23:45 HKT` | 官方賽期表＋法定假期（元旦賽馬日） |
| `2027-02-08` | 週一 | ST 日賽 | `*/15 4-15 8 2 *` | `12:00–23:45 HKT` | 官方賽期表＋法定假期（農曆年初三賀歲賽馬日） |
| `2027-02-11` | 週四 | HV 夜賽 | `*/15 4-15 11 2 *` | `12:00–23:45 HKT` | 官方賽期表（農曆新年後週四調動夜賽） |
| `2027-03-29` | 週一 | ST 日賽 | `*/15 4-15 29 3 *` | `12:00–23:45 HKT` | 2027 法定假期核心保底（復活節星期一） |
| `2027-04-05` | 週一 | ST 日賽 | `*/15 4-15 5 4 *` | `12:00–23:45 HKT` | 2027 法定假期核心保底（清明節） |
| `2027-07-01` | 週四 | ST 黃昏賽 | `*/15 4-15 1 7 *` | `12:00–23:45 HKT` | 官方賽期表＋法定假期（七一回歸紀念日黃昏賽） |

- **每日賽後 T+24h 對賬（`30 2 * * *` / HKT 10:30）**：自動檢查過去 3 天內待對賬之週一／二／三／四／五／六／日賽日並補齊 `incident_text` 與清洗賽果；同時保留 `workflow_dispatch` 手動觸發選項。
