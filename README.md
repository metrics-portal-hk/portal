# 香港賽馬賠率與值博率分析 WebApp（HKJC Analytics）

簡潔專業的香港賽馬量化排位表、場地 × 步速交叉表現分析及即時值博率（Expected Value）儀表板。

## 架構概覽

- **爬蟲與分析模組（`scraper/`）**：完全獨立於前端，負責抓取香港賽馬會排位表、馬匹過往賽績、試閘與快跳紀錄，計算場地分類、跑法風格、場地 × 步速 2×2 矩陣與 6 大模型基準特徵，統一輸出至 `data/latest_raceday.json`（並封存於 `data/archive/` 與 `data/index.json`）。
- **合規與穩定性**：每次對 HKJC 發起網路請求之間強制加入 **1.5 至 3.0 秒隨機延遲**，內建指數退避重試機制與分級 TTL 本地快取（`cache/`）。
- **前端儀表板（`web/`）**：零建置純靜態 WebApp（HTML5 / CSS3 / 原生 ES Modules / Chart.js），僅讀取 `data/latest_raceday.json` 與 `data/index.json`，支援即時調整權重、臨場場地模擬、手動即時修改獨贏賠率及 2–4 匹馬並排深度對比。

## 安裝步驟

需求：**Python 3.10+**（無需 Node.js）

```powershell
py -m pip install -r requirements.txt
```

## 抓取數據（輸出 `data/latest_raceday.json`）

```powershell
# 1. 自動偵測並抓取當日或未來最近一個香港賽馬日（所有場次）
py -m scraper.run

# 2. 僅抓取指定場次（例如第 1、2 場，方便快速測試）
py -m scraper.run --races 1,2

# 3. 僅刷新現有賽馬日的即時獨贏賠率
py -m scraper.run --odds-only

# 4. 產生離線香港賽馬日示範數據（含沙田日賽與跑馬地夜賽兩組可切換數據）
py -m scraper.run --demo
```

## 啟動前端儀表板

在專案根目錄啟動本地靜態伺服器：

```powershell
py -m http.server 8000
```

於瀏覽器開啟：[http://localhost:8000/web/](http://localhost:8000/web/)

## 執行單元測試

```powershell
py -m unittest discover -s tests -v
```

## 部署至 GitHub Pages 或 Vercel（手機隨時查閱）

本專案所有前端資源與 JSON 讀取皆採相對路徑，已內建根目錄自動導向頁（`index.html` → `./web/`）、`.nojekyll` 及 `vercel.json`，可直接靜態託管：

1. **GitHub Pages**：推送至 GitHub 後，於倉庫 `Settings → Pages → Source` 選擇 `Deploy from a branch`，Branch 選 `main`、資料夾選 `/ (root)` 並儲存。
2. **Vercel**：於 Vercel 匯入該 GitHub 倉庫，Framework Preset 選 `Other`（無需 Build Command），直接部署即可。
3. **賽馬日前更新數據**：於本機執行 `py -m scraper.run`，再將更新後的 `data/` 推送至 GitHub（`git add data; git commit -m "更新賽馬日數據"; git push`），靜態網站約 30–60 秒後即同步最新賽馬日。

