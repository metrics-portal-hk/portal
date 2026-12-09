/**
 * 香港賽馬賠率與值博率分析 WebApp 主控制器
 * 嚴格遵守前後端分離規範：僅透過 fetch 讀取 data/latest_raceday.json 與 data/index.json
 */

import {
  DEFAULT_TEMPERATURE,
  DEFAULT_WEIGHTS,
  WEIGHT_DEFINITIONS,
  evaluateRace,
  normalizeWeights,
} from "./ev_engine.js";
import { renderKpis, renderRaceTable } from "./table_view.js";
import { renderComparePanel } from "./compare_panel.js";
import { computeRacedayReviewSummary, renderReviewPanel } from "./review_panel.js";

const STORAGE_KEYS = {
  weights: "hkjc_ev_weights_v1",
  temp: "hkjc_ev_temp_v1",
  manualOdds: "hkjc_manual_odds_v1",
};

const state = {
  indexData: null,
  dataset: null,
  currentFile: "../data/latest_raceday.json",
  currentRaceNo: 1,
  goingOverride: null, // null = 依該場官方場地，或 'fast' / 'slow'
  weights: loadJsonStorage(STORAGE_KEYS.weights, { ...DEFAULT_WEIGHTS }),
  temperature: loadJsonStorage(STORAGE_KEYS.temp, DEFAULT_TEMPERATURE),
  manualOddsAll: loadJsonStorage(STORAGE_KEYS.manualOdds, {}), // { [racedayId]: { [raceNo_saddle]: odds } }
  filterMode: "all",
  sortMode: "saddle_no",
  selectedSaddles: new Set(),
  matrixMetric: "avg_rank",
};

function loadJsonStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function saveJsonStorage(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // 略過儲存空間不足錯誤
  }
}

function showBanner(msg, isError = false) {
  const el = document.getElementById("statusBanner");
  if (!msg) {
    el.classList.add("hidden");
    return;
  }
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
}

function getRacedayKey() {
  const rd = state.dataset?.raceday;
  return rd ? `${rd.date}_${rd.venue_code}` : "default";
}

function getCurrentRace() {
  const races = state.dataset?.races || [];
  return races.find((r) => r.race_no === state.currentRaceNo) || races[0] || null;
}

function getManualOddsForCurrentRaceday() {
  return state.manualOddsAll[getRacedayKey()] || {};
}

async function fetchJsonNoCache(url) {
  const sep = url.includes("?") ? "&" : "?";
  const resp = await fetch(`${url}${sep}_t=${Date.now()}`, { cache: "no-store" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status} (${url})`);
  return resp.json();
}

async function loadIndexAndDataset(targetFile = null) {
  showBanner("正在載入香港賽馬會真實賽事數據...", false);
  try {
    state.indexData = await fetchJsonNoCache("../data/index.json");
    const liveRacedays = (state.indexData?.racedays || []).filter(
      (item) => item.data_mode === "live" && item.total_races > 0
    );

    let fileToLoad = targetFile;
    if (!fileToLoad) {
      fileToLoad = liveRacedays.length > 0
        ? `../data/${liveRacedays[0].file}`
        : "../data/latest_raceday.json";
    }

    state.currentFile = fileToLoad;
    state.dataset = await fetchJsonNoCache(fileToLoad);
    state.selectedSaddles.clear();
    state.goingOverride = null;

    const races = state.dataset.races || [];
    state.currentRaceNo = races[0]?.race_no || 1;

    renderRacedaySelect(liveRacedays);
    renderHeaderMeta();
    renderRaceTabs();
    renderAllForCurrentRace();
    showBanner("");
  } catch (err) {
    showBanner(
      `無法載入香港賽馬會賽事數據（${err.message}）。請先執行「py -m scraper.run」抓取最新真實賽馬日並透過本地伺服器開啟本頁。`,
      true
    );
  }
}

function renderRacedaySelect(liveRacedays = null) {
  const select = document.getElementById("racedaySelect");
  const list = liveRacedays || (state.indexData?.racedays || []).filter(
    (item) => item.data_mode === "live" && item.total_races > 0
  );

  if (list.length === 0) {
    const rd = state.dataset?.raceday;
    select.innerHTML = rd
      ? `<option value="../data/latest_raceday.json" selected>${rd.date} ${rd.venue_name}${rd.meeting_type || ""}（${rd.total_races}場）</option>`
      : `<option value="">暫無已公佈排位之賽馬日</option>`;
    return;
  }

  select.innerHTML = list
    .map((item) => {
      const path = `../data/${item.file}`;
      const finInfo = item.finished_races > 0 ? `・已完賽 ${item.finished_races} 場` : "・待開跑";
      const label = `${item.date} ${item.venue_name}${item.meeting_type || ""}（${item.total_races}場${finInfo}）`;
      return `<option value="${path}" ${path === state.currentFile ? "selected" : ""}>${label}</option>`;
    })
    .join("");
}

function formatTimeHK(isoStr) {
  if (!isoStr) return "--";
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return isoStr;
  return dt.toLocaleString("zh-HK", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function formatHKDCompact(amount) {
  if (amount == null || Number.isNaN(Number(amount))) return null;
  const n = Number(amount);
  if (n >= 1e8) return `$${(n / 1e8).toFixed(2)}億`;
  if (n >= 1e4) return `$${(n / 1e4).toFixed(1)}萬`;
  return `$${n.toLocaleString("zh-HK")}`;
}

function renderOddsTimestamp(race) {
  const el = document.getElementById("oddsUpdatedBadge");
  if (!el) return;
  const ts = race?.odds_updated_at || state.dataset?.raceday?.odds_updated_at || state.dataset?.generated_at;
  el.textContent = `賠率更新：${formatTimeHK(ts)}`;
}

function renderHeaderMeta() {
  const badge = document.getElementById("dataModeBadge");
  const count = (state.indexData?.racedays || []).length;
  badge.className = "meta-pill mode-live";
  badge.textContent = `HKJC 真實數據・近 7 天共 ${Math.max(count, 1)} 個賽馬日`;

  renderOddsTimestamp(getCurrentRace());

  const footerSource = document.getElementById("footerSource");
  if (footerSource) {
    const displayPath = state.currentFile.replace(/^\.\.\//, "");
    footerSource.textContent = `HKJC 賽馬賠率與值博率分析系統・數據來源：${displayPath}・僅供量化數據研究與參考`;
  }

  const footerUpdated = document.getElementById("footerUpdated");
  if (state.dataset?.generated_at) {
    const dt = new Date(state.dataset.generated_at);
    footerUpdated.textContent = `最後更新：${dt.toLocaleString("zh-HK")}`;
  }
}

function renderRaceTabs() {
  const tabsEl = document.getElementById("raceTabs");
  const races = state.dataset?.races || [];
  tabsEl.innerHTML = races
    .map((r) => {
      const active = r.race_no === state.currentRaceNo ? "active" : "";
      const finPill = r.is_finished
        ? `<span class="tab-status-fin">已完賽</span>`
        : `<span class="tab-status-wait">待開跑</span>`;
      return `
        <button type="button" class="race-tab ${active}" data-race="${r.race_no}">
          <span class="race-tab-top">第 ${r.race_no} 場 ${finPill}</span>
          <span class="race-tab-sub">${r.distance_m}米 ${r.race_class}</span>
        </button>
      `;
    })
    .join("");

  tabsEl.querySelectorAll(".race-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rno = Number(btn.dataset.race);
      if (rno === state.currentRaceNo) return;
      state.currentRaceNo = rno;
      state.goingOverride = null;
      state.selectedSaddles.clear();
      renderRaceTabs();
      renderAllForCurrentRace();
    });
  });
}

function renderWeightsPanel() {
  const grid = document.getElementById("weightsGrid");
  const norm = normalizeWeights(state.weights);
  document.getElementById("tempValue").textContent = Number(state.temperature).toFixed(1);
  document.getElementById("tempSlider").value = String(state.temperature);

  grid.innerHTML = WEIGHT_DEFINITIONS.map((def) => {
    const rawVal = state.weights[def.key] ?? DEFAULT_WEIGHTS[def.key];
    const pct = (norm[def.key] * 100).toFixed(0);
    return `
      <div class="weight-item">
        <div class="weight-item-top">
          <span title="${def.desc}">${def.label}</span>
          <strong>${pct}%</strong>
        </div>
        <input type="range" min="0" max="50" step="1" value="${rawVal}" data-weight-key="${def.key}" />
      </div>
    `;
  }).join("");

  grid.querySelectorAll("input[data-weight-key]").forEach((slider) => {
    slider.addEventListener("input", (e) => {
      const key = e.target.dataset.weightKey;
      state.weights[key] = Number(e.target.value);
      saveJsonStorage(STORAGE_KEYS.weights, state.weights);
      renderWeightsPanel();
      renderAllForCurrentRace();
    });
  });
}

function renderCompareDock(evaluatedList) {
  const dock = document.getElementById("compareDock");
  const chipsEl = document.getElementById("dockChips");
  const hintEl = document.getElementById("dockHint");
  const scrollBtn = document.getElementById("scrollCompareBtn");

  const selected = evaluatedList.filter((x) => state.selectedSaddles.has(x.horse.saddle_no));
  if (selected.length === 0) {
    dock.classList.add("hidden");
    return;
  }

  dock.classList.remove("hidden");
  chipsEl.innerHTML = selected
    .map(
      (x) => `
      <span class="dock-chip">
        <strong>${x.horse.saddle_no}號</strong> ${x.horse.horse_name}
        <button type="button" data-remove-saddle="${x.horse.saddle_no}" title="移除">&times;</button>
      </span>
    `
    )
    .join("");

  chipsEl.querySelectorAll("button[data-remove-saddle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedSaddles.delete(Number(btn.dataset.removeSaddle));
      renderAllForCurrentRace();
    });
  });

  if (selected.length < 2) {
    hintEl.textContent = `已選 ${selected.length} / 4 匹，請再選至少 1 匹展開並排深度對比`;
    scrollBtn.disabled = true;
  } else {
    hintEl.textContent = `已選 ${selected.length} / 4 匹，下方並排深度對比面板已展開`;
    scrollBtn.disabled = false;
  }
}

function renderAllForCurrentRace() {
  const race = getCurrentRace();
  if (!race) return;

  const rd = state.dataset.raceday;
  const activeGoingCat = state.goingOverride || race.going_category || "fast";

  // 賽事標題與條件列
  document.getElementById("raceTitle").textContent = `第 ${race.race_no} 場 - ${race.race_name}`;
  const statusBadge = document.getElementById("raceStatusBadge");
  if (statusBadge) {
    statusBadge.textContent = race.is_finished ? "已完賽" : "待開跑";
    statusBadge.className = race.is_finished ? "tag badge-finished" : "tag badge-upcoming";
  }
  document.getElementById("raceClassBadge").textContent = race.race_class || "--";
  document.getElementById("raceRatingBand").textContent = race.rating_band
    ? `評分 ${race.rating_band}`
    : "條件賽";

  const stdStr = race.standard_time_sec ? `${race.standard_time_sec.toFixed(2)} 秒` : "--";
  const winPoolStr = formatHKDCompact(race.win_pool_investment);
  const plaPoolStr = formatHKDCompact(race.place_pool_investment);
  const poolHtml =
    winPoolStr || plaPoolStr
      ? `<span>彩池：<strong class="num">獨贏 ${winPoolStr || "--"} / 位置 ${plaPoolStr || "--"}</strong></span>`
      : "";

  document.getElementById("raceMetaRow").innerHTML = `
    <span>馬場：<strong>${rd.venue_name}</strong>（${race.surface}${rd.rail_config ? `・${rd.rail_config}` : ""}）</span>
    <span>途程：<strong>${race.distance_m} 米</strong></span>
    <span>官方場地：<strong>${race.going}</strong></span>
    <span>標準時間：<strong class="num">${stdStr}</strong></span>
    ${race.start_time ? `<span>開跑時間：<strong class="num">${race.start_time}</strong></span>` : ""}
    ${poolHtml}
  `;
  renderOddsTimestamp(race);

  // 場地模擬按鈕狀態
  document.querySelectorAll("#goingSwitch .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.going === activeGoingCat);
  });

  // 預估步速摘要
  const pf = race.pace_forecast || { projected_pace: "正常步速", leader_count: 0, stalker_count: 0 };
  document.getElementById("paceSummaryBox").textContent =
    `${pf.projected_pace}（前領 ${pf.leader_count ?? 0}・跟前 ${pf.stalker_count ?? 0}）`;

  // 執行值博率評估
  const manualOddsMap = getManualOddsForCurrentRaceday();
  const evaluated = evaluateRace(
    race,
    state.weights,
    state.temperature,
    activeGoingCat,
    manualOddsMap
  );

  renderKpis(document.getElementById("kpiGrid"), evaluated);

  const daySummary = computeRacedayReviewSummary(
    state.dataset.races || [],
    state.weights,
    state.temperature,
    manualOddsMap
  );
  renderReviewPanel(document.getElementById("reviewSection"), race, evaluated, daySummary);

  renderRaceTable({
    tbody: document.getElementById("raceTableBody"),
    raceNo: race.race_no,
    evaluatedList: evaluated,
    selectedSaddles: state.selectedSaddles,
    filterMode: state.filterMode,
    sortMode: state.sortMode,
    onToggleCompare: (saddle, checked) => {
      if (checked) {
        if (state.selectedSaddles.size < 4) state.selectedSaddles.add(saddle);
      } else {
        state.selectedSaddles.delete(saddle);
      }
      renderAllForCurrentRace();
    },
    onOddsChange: (saddle, newOdds) => {
      const rdKey = getRacedayKey();
      if (!state.manualOddsAll[rdKey]) state.manualOddsAll[rdKey] = {};
      const key = `${race.race_no}_${saddle}`;
      if (newOdds === null || Number.isNaN(newOdds) || newOdds <= 1.0) {
        delete state.manualOddsAll[rdKey][key];
      } else {
        state.manualOddsAll[rdKey][key] = Number(newOdds.toFixed(1));
      }
      saveJsonStorage(STORAGE_KEYS.manualOdds, state.manualOddsAll);
      renderAllForCurrentRace();
    },
  });

  renderCompareDock(evaluated);

  const selectedItems = evaluated.filter((x) => state.selectedSaddles.has(x.horse.saddle_no));
  renderComparePanel({
    sectionEl: document.getElementById("compareSection"),
    selectedItems,
    matrixMetric: state.matrixMetric,
  });
}

function bindGlobalEvents() {
  document.getElementById("racedaySelect").addEventListener("change", (e) => {
    loadIndexAndDataset(e.target.value);
  });

  document.getElementById("reloadBtn").addEventListener("click", () => {
    loadIndexAndDataset(state.currentFile);
  });

  document.querySelectorAll("#goingSwitch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.goingOverride = btn.dataset.going;
      renderAllForCurrentRace();
    });
  });

  const toggleWeightsBtn = document.getElementById("toggleWeightsBtn");
  const weightsPanel = document.getElementById("weightsPanel");
  toggleWeightsBtn.addEventListener("click", () => {
    const isHidden = weightsPanel.classList.toggle("hidden");
    toggleWeightsBtn.setAttribute("aria-expanded", String(!isHidden));
    toggleWeightsBtn.textContent = isHidden ? "調整模型權重 ▾" : "收合模型權重 ▴";
  });

  document.getElementById("tempSlider").addEventListener("input", (e) => {
    state.temperature = Number(e.target.value);
    document.getElementById("tempValue").textContent = state.temperature.toFixed(1);
    saveJsonStorage(STORAGE_KEYS.temp, state.temperature);
    renderAllForCurrentRace();
  });

  document.getElementById("resetWeightsBtn").addEventListener("click", () => {
    state.weights = { ...DEFAULT_WEIGHTS };
    state.temperature = DEFAULT_TEMPERATURE;
    saveJsonStorage(STORAGE_KEYS.weights, state.weights);
    saveJsonStorage(STORAGE_KEYS.temp, state.temperature);
    renderWeightsPanel();
    renderAllForCurrentRace();
  });

  document.querySelectorAll("#filterPills .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.filterMode = pill.dataset.filter;
      document.querySelectorAll("#filterPills .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      renderAllForCurrentRace();
    });
  });

  document.getElementById("sortSelect").addEventListener("change", (e) => {
    state.sortMode = e.target.value;
    renderAllForCurrentRace();
  });

  document.getElementById("resetOddsBtn").addEventListener("click", () => {
    const rdKey = getRacedayKey();
    delete state.manualOddsAll[rdKey];
    saveJsonStorage(STORAGE_KEYS.manualOdds, state.manualOddsAll);
    renderAllForCurrentRace();
  });

  document.querySelectorAll("#matrixMetricSwitch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.matrixMetric = btn.dataset.metric;
      document
        .querySelectorAll("#matrixMetricSwitch .seg-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
      renderAllForCurrentRace();
    });
  });

  const clearCompare = () => {
    state.selectedSaddles.clear();
    renderAllForCurrentRace();
  };
  document.getElementById("clearCompareBtn").addEventListener("click", clearCompare);
  document.getElementById("dockClearBtn").addEventListener("click", clearCompare);

  document.getElementById("scrollCompareBtn").addEventListener("click", () => {
    document.getElementById("compareSection").scrollIntoView({ behavior: "smooth", block: "start" });
  });
}

// 初始化應用程式
renderWeightsPanel();
bindGlobalEvents();
loadIndexAndDataset();
