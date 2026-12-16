# HKJC 專案架構與開發備忘（GEMINI.md）

## 1. 雲端即時更新架構（Firebase 2nd Gen + RTDB）
- **主力網站（Firebase Hosting）**：`https://hkjc-horse.web.app`（`public: "web"`，HTML/JS `no-cache`；GitHub 僅作程式碼版本控制）
- **專案 ID**：`hkjc-horse`
- **Functions 區域**：香港 `asia-east2`（Python 3.12，2nd Gen）；已設定 Artifact Registry **1 天自動清理**。
- **RTDB 區域與網址**：新加坡 `asia-southeast1`（`https://hkjc-horse-default-rtdb.asia-southeast1.firebasedatabase.app`）
- **雙層函式（[functions/main.py](file:///c:/Users/heidi/Desktop/HKJC/functions/main.py)）**：
  1. `sync_raceday_static`（每日 `11:00` HKT） / `sync_raceday_static_pm`（每日 `17:30` HKT） / `sync_raceday_static_http`（手動 HTTP 測試）：偵測本地賽事（`ST` / `HV`），併入 GitHub Pages 靜態基線與開跑時間，寫入 `/static/today`。
  2. `poll_live_odds`（每 `1` 分鐘觸發，三段式節流）：距開跑 `>60` 分 `far`（`3600s`）、`60–8` 分 `medium`（`180s`）、`≤8` 分至封盤/延遲 `+12` 分 `high`（`8s` 迴圈；節流含 `15s` 容差，低升高級立即抓），全場完賽 `all_finished: true` 秒退；已補齊 RTDB 空值與 `list`/`dict`（`_as_str_dict`）相容保護。
- **前端串流**：`web/js/app.js` 已改接 RTDB `/live/latest.json` `EventSource` 串流（保留 60 秒靜默輪詢兜底）；已移除本機 `scripts/live_raceday_server.py` 與 `scripts/auto_launch_raceday.ps1`。

## 2. 本機免安裝工具鏈（已加入 `.gitignore`）
- 免安裝版 Node.js v22 LTS：`.tools/node/`
- 局部 `firebase-tools`：`.tools/fb/node_modules/.bin/firebase.cmd`
- 服務帳戶金鑰：`.secrets/firebase-sa.json`（嚴禁提交 Git 或印出內容）

## 3. 待辦下一步與省配額鐵律
- **雙 AI 模式（已上線）**：模式 A（`S0_Baseline` QIN+QPL 零改動，缺往績 `>=25%` 顯示警示不阻斷）＋ 模式 B（`ModeB_P06_EV110_F25` 僅限連贏 QIN，權重檔 [slim3_modeb_params.json](file:///c:/Users/heidi/Desktop/HKJC/functions/slim3_modeb_params.json)，缺往績 `>=25%` 自動跳過）；前端支援一鍵切換並由 GitHub Raw 讀取底表（RTDB `/live/latest.json` 兜底）。
- **RTDB 權限與賽後段速（已補齊）**：[database.rules.json](file:///c:/Users/heidi/Desktop/HKJC/database.rules.json) 已開放 `/live/latest`、`/live/status` 與 `/history` 公開唯讀；[sectional_parser.py](file:///c:/Users/heidi/Desktop/HKJC/scraper/parsers/sectional_parser.py) 與 [run.py](file:///c:/Users/heidi/Desktop/HKJC/scraper/run.py) 賽後自動補齊 `DisplaySectionalTime` 沿途走位與尾 400 米段速。
- **待辦下一步**：觀察今晚 `2026-12-16` 跑馬地 T-5 分鐘 8 秒高頻輪詢與雙 AI 模式實戰表現。
- **省配額與開發鐵律**：禁止全域掃描 `data/`、`reports/`；終端機輸出維持精簡摘要；介面統一使用香港繁體中文賽馬術語（見 `.agents/rules/hkjc-rules.md`）；嚴禁提交 `.tools/`、`.secrets/`、`functions/venv/`、`reports/`、`data/backtest*`。
