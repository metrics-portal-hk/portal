# HKJC 專案架構與開發備忘（GEMINI.md）

## 1. 雲端即時更新架構（Firebase 2nd Gen + RTDB）
- **專案 ID**：`hkjc-horse`
- **Functions 區域**：香港 `asia-east2`（Python 3.12，2nd Gen）
- **RTDB 網址**：`https://hkjc-horse-default-rtdb.asia-southeast1.firebasedatabase.app`
- **雙層函式（[functions/main.py](file:///c:/Users/heidi/Desktop/HKJC/functions/main.py)）**：
  1. `sync_raceday_static`（每日 `11:00` HKT） / `sync_raceday_static_pm`（每日 `17:30` HKT） / `sync_raceday_static_http`（手動 HTTP 測試）：
     - 偵測香港時間今日是否有本地賽事（`ST` / `HV`），非賽馬日直接寫入 `has_racing: false` 並結束。
     - 併入 GitHub Pages 靜態基線（`Linear_F` / `ortho_score`）及各場開跑時間，寫入 RTDB `/static/today`。
  2. `poll_live_odds`（每 `1` 分鐘排程）：
     - 先讀 `/static/today`；非賽馬日或 `all_finished: true` 秒退維持近零成本。
     - 距預定開跑 `> 5` 分鐘：低頻抓取一次賠率、重算四彩池（W/P/QIN/QPL）與投注建議，寫入 `/live/latest` 與 `/live/status`。
     - 距預定開跑 `≤ 5` 分鐘至實際封盤／開閘（延遲保護最長 `+12` 分鐘）：函式內執行約 `52` 秒迴圈，每 **`8` 秒**高頻更新 `/live/latest` 與 `/live/status`。
- **前端串流**：`web/js/app.js` 透過 `EventSource` 直接訂閱 RTDB `/live/latest.json`（並保留 60 秒靜默輪詢兜底）。已移除本機 `scripts/live_raceday_server.py` 與 `scripts/auto_launch_raceday.ps1`。

## 2. 本機免安裝工具鏈（已加入 `.gitignore`）
- Node.js v22 LTS：`.tools/node/`
- Firebase CLI：`.tools/fb/node_modules/.bin/firebase.cmd`
- Service Account 金鑰：`.secrets/firebase-sa.json`（嚴禁提交 Git 或印出內容）

## 3. 省配額與開發鐵律
- 禁止全域掃描 `data/`、`reports/`；只讀任務最少必要檔案。
- 終端機輸出保持精簡摘要（不傾倒長日誌）。
- 所有介面文字使用香港繁體中文賽馬術語（見 `.agents/rules/hkjc-rules.md`）。
- 嚴禁提交 `.tools/`、`.secrets/`、`reports/`、`data/backtest*`。
