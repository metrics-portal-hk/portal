# 香港賽馬賠率與值博率分析系統 — 實作計畫與量化技術規格（v2.0）

> **文件狀態**：已與現行程式碼庫 100% 對齊之正式基準規格  
> **倉庫與線上部署**：`metrics-portal-hk/portal`（GitHub Pages：`https://metrics-portal-hk.github.io/portal/`）  
> **適用規範**：嚴格遵循香港繁體中文賽馬術語、前後端完全分離（爬蟲輸出 JSON、前端純靜態唯讀運算）、零未來資料洩漏（Zero Data Leakage）及三級前端權限保護。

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
  - `scraper/`（爬蟲與特徵工程）：負責任務偵測、排位表、馬匹過往賽績、試閘快跳、傷患獸醫、分段時間、競賽事件及官方 `WIN`／`PLA`／`QIN`／`QPL` 彩池賠率與賽果派彩抓取，計算 8 大標準化特徵、騎練人馬微調、同場步速壓力及臨場落飛模組分數，最終統一寫出 `data/history/YYYY-MM-DD.json`、`data/index.json` 與 `data/latest_raceday.json`。
  - `web/`（前端分析介面）：不執行任何爬蟲網路抓取，僅載入上述 JSON，並於瀏覽器端依用戶所選「恆常權重模式（實戰優選／著重近況／著重場地）」、「場地模擬（快地／慢地）」及「臨場落飛模組（30% 動態權重）開關」即時進行 Softmax 勝率、合理賠率、值博率（EV）與覆盤結算。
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

## 4. 篩選策略與獨贏／位置覆盤注碼規格

依據 [web/js/ev_engine.js](../web/js/ev_engine.js)、[scraper/analytics/feature_scorer.py](../scraper/analytics/feature_scorer.py) 及 [web/js/review_panel.js](../web/js/review_panel.js)，所有值博率（EV）策略必須先通過**雙重雜訊過濾門檻**，以剔除 50–99 倍無實質勝望大冷門對組合的干擾：

- **基礎有效門檻**：
  - `model_win_prob >= 8.0%`（`EV_MIN_WIN_PROB = 0.08`）
  - `win_odds <= 35.0`（`EV_MAX_ODDS = 35.0`）
  - （未達門檻但 `EV > 0%` 者於排位表自動標註 `勝率<8%略過` 或 `賠率>35略過`，不計入推薦名單）
- **「實力值博」識別徽章**：在符合**正值博（前 2 名）**且 `model_win_prob >= 15.0%`（`STRONG_VALUE_MIN_PROB = 0.15`）時，標示金色「`實力值博`」徽章，快速定位高勝算半冷重心。

### 三大策略名單上限與覆盤注碼規則對照表

| 策略名稱 | 篩選與觸發條件 | 單場名單保留上限 | 覆盤投注對象 | 每匹注碼配置（以每注 `$10` 計） | 單場投入範圍 | 派彩與命中規則 |
|---|---|---|---|---|---|---|
| **模型估算首選** | 全場模型估算勝率 `winProb` 最高者 | 1 匹 | 勝率第 1 名 | **\$10 獨贏 ＋ \$30 位置**（1W / 3P） | **\$40** | 跑第 1 名得 `1×Win + 3×Pla`；入位置非第 1 名得 `3×Pla`；其餘 `$0` |
| **正值博率策略** | `EV > 0%` 且 `勝率 >= 8%` 且 `賠率 <= 35.0` | 按 EV 由高至低**只保留前 2 匹**（第 3 名起標示 `僅取前2高EV`） | **只投注其中 EV 最高之第 1 匹**（`isTopPositiveEv`；次選僅供觀察） | **\$10 獨贏 ＋ \$30 位置**（1W / 3P） | **\$40**（無合格馬時 `$0`） | 跑第 1 名得 `1×Win + 3×Pla`；入位置非第 1 名得 `3×Pla`；其餘 `$0` |
| **半冷高值博策略** | `EV >= 15%` 且 `6.0 <= 賠率 <= 35.0` 且 `勝率 >= 8%` | 按 EV 由高至低**保留前 3 匹** | **保留之馬匹全數投注（最多 3 匹）** | 每匹 **\$10 獨贏 ＋ \$50 位置**（1W / 5P） | **\$60 – \$180**（無合格馬時 `$0`） | 每匹獨立計：跑第 1 名得 `1×Win + 5×Pla`；入位置得 `5×Pla`；其餘 `$0` |

> **覆盤面板實作規格**：於每場已完賽覆盤卡片及全日累計摘要列中，均拆列顯示**投入本金（獨贏／位置拆分）**、**總派彩（獨贏／位置拆分）**、**淨盈虧**及 **ROI%**；當使用者於前端切換 3 組恆常權重或開關 30% 臨場落飛模組時，單場與全日（及 `preview` 角色之頭兩場）覆盤績效即時同步重算。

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
| **賽馬日範圍** | 開放近 16 天全部真實賽馬日與下拉切換 | **鎖定最新 1 個賽馬日**（停用下拉切換並隱藏「近 16 天」字眼） | **鎖定最新 1 個賽馬日**（同 `standard`） |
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
  - **底部工作表分頁列**：將原本頂部場次切換移至視窗底部，轉化為 `R1_Data`、`R2_Data`…（未完賽帶 `*` 號，訪客預覽第 3 場起標示 `🔒` 鎖定），右側顯示模擬 Excel 狀態列「`計數: N 筆 | 正偏差: K 筆 | 就緒`」。

---

## 7. GitHub Actions 自動化排程與臨場高頻機制

[.github/workflows/hkjc-auto-update.yml](../.github/workflows/hkjc-auto-update.yml) 與 [scraper/run.py](../scraper/run.py) 共同構成全自動無人值守雲端更新管線：

### 7.1 完整排程時間表（HKT = UTC+8）

| 排程目的 | Cron（UTC） | 香港時間（HKT） | 對應 Job 與上限時長 | 執行模式與行為說明 |
|---|---|---|---|---|
| 賽前初版排位抓取 | `0 13 * * 2,5` | 逢星期二、五 `21:00` | Job 2（25 分鐘） | `full`：排位公布後抓取全部場次排位、往績、試閘快跳、血統健康與開售初賠快照 |
| 賽日早上排位校對 | `0 2 * * 3,6,0` | 逢星期三、六、日 `10:00` | Job 2（25 分鐘） | `full`：賽日早上校對最新排位異動、配備變更與退出馬匹 |
| 星期三夜賽盤中監控 | `*/5 10-15 * * 3` | 逢星期三 `18:00–23:55` 每 5 分鐘 | Job 1（10 分鐘） | `--live-window --auto-push`：刷新 `WIN/PLA/QIN/QPL`，進入最後 5 分鐘自動高頻抓數 |
| 星期六、日日賽盤中監控 | `*/5 4-10 * * 6,0` | 逢星期六、日 `12:00–18:55` 每 5 分鐘 | Job 1（10 分鐘） | `--live-window --auto-push`：無本地賽時 15 秒內自動跳過，有本地賽則全程監控 |
| 夜賽／日賽賽後結算 | `30 15 * * 3` / `45 10 * * 6,0` | 星期三 `23:30`／星期六、日 `18:45` | Job 2（25 分鐘） | `results-only`：抓取全日最終賽果、獨贏／位置／連贏官方派彩與覆盤，維持 16 天存檔 |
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
