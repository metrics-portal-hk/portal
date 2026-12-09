# 香港賽馬賠率與值博率分析 WebApp（HKJC Analytics）

簡潔專業的香港賽馬量化排位表、場地 × 步速交叉表現分析、即時值博率（Expected Value）儀表板與已完賽覆盤系統。

## 架構概覽

- **獨立爬蟲與分析模組（`scraper/`）**：僅抓取香港賽馬會真實數據（已公佈排位的賽馬日），包含排位表、馬匹過往賽績、試閘走勢、快跳紀錄、獨贏賠率與已完賽官方賽果／派彩。所有賽前模型特徵均嚴格排除當日賽果，確保覆盤零未來資料洩漏。
- **合規與穩定性**：每次對 HKJC 發起網路請求之間強制加入 **1.5 至 3.0 秒隨機延遲**，內建指數退避重試與分級 TTL 本地快取（`cache/`）。
- **7 天滾動歷史存檔（`data/`）**：
  - 統一輸出最新賽馬日至 `data/latest_raceday.json`
  - 依日期滾動保存至 `data/history/YYYY-MM-DD.json` 及索引檔 `data/index.json`
  - 自動保留最近 7 天內的真實賽事紀錄與覆盤結果，超過 7 天的舊檔自動清理
- **前端儀表板（`web/`）**：零建置純靜態 WebApp（HTML5 / CSS3 / 原生 ES Modules / Chart.js），僅讀取 `data/index.json` 與 `data/history/*.json`，支援近 7 天賽馬日切換、場次切換、已完賽覆盤回顧、臨場場地模擬、權重即時滑桿、手動修改獨贏賠率及 2–4 匹馬並排深度對比。

## 安裝步驟

需求：**Python 3.10+**（無需 Node.js）

```powershell
py -m pip install -r requirements.txt
```

## 抓取數據與快速更新即時賠率

```powershell
# 1. 自動偵測並抓取最新真實賽馬日（全部場次排位表、賽績、試閘快跳、WIN/PLA 賠率與已完賽賽果）
py -m scraper.run

# 2. 開跑前快速更新模式（只重新抓取 WIN/PLA 即時賠率與彩池並重算 EV，不重抓往績）
python scraper/fetch_hkjc.py --odds-only

# 3. 僅快速刷新單一場次（例如第 9 場）
python scraper/fetch_hkjc.py --odds-only --races 9

# 4. 指定日期與馬場完整抓取（例如 2026-12-09 跑馬地）
py -m scraper.run --date 2026-12-09 --venue HV
```

## 本地啟動與單元測試

```powershell
# 啟動本地儀表板伺服器（支援網頁頂部「手動提取數據」POST /api/fetch）
py server.py
# 瀏覽器開啟：http://localhost:8000/web/

py -m unittest discover -s tests -v
```

> **線上版（GitHub Pages）手動提取數據**：在 `github.io` 網頁頂部點擊「手動提取數據」時，可貼上具備 `Actions (Read & Write)` 權限的 GitHub Personal Access Token（僅儲存於本機瀏覽器 `localStorage` 的 `gh_pat`，支援隨時重設／清除），即可直接觸發雲端 `hkjc-auto-update.yml` 並於完成後自動重載最新賽馬數據。

## 部署與更新 GitHub Pages

1. 首次於 GitHub 倉庫 `Settings → Pages` 啟用 `Deploy from a branch`（`main` / `root`）。
2. 日後每次賽馬日前後更新數據並推送：
   ```powershell
   py -m scraper.run
   git add data
   git commit -m "更新賽馬日與覆盤數據"
   git push
   ```
