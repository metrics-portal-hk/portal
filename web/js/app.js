/**
 * 香港賽馬賠率與值博率分析 WebApp 主控制器
 * 嚴格遵守前後端分離規範：僅透過 fetch 讀取 data/latest_raceday.json 與 data/index.json
 */

import {
  DEFAULT_PRESET_KEY,
  DEFAULT_TEMPERATURE,
  WEIGHT_DEFINITIONS,
  WEIGHT_PRESETS,
  evaluateRace,
  getPresetByKey,
} from "./ev_engine.js?v=20261210m";
import { renderKpis, renderQuickBrief, renderRaceTable } from "./table_view.js?v=20261210m";
import { renderComparePanel } from "./compare_panel.js?v=20261210m";
import { computeRacedayReviewSummary, renderReviewPanel } from "./review_panel.js?v=20261210m";
import { initManualFetchController } from "./manual_fetch.js?v=20261210m";
import { initExcelStealthController } from "./excel_stealth.js?v=20261210m";
import { initBetTrackerController } from "./bet_tracker.js?v=20261210m";
import { getRoleCapabilities, initAuthController } from "./auth.js?v=20261210m";

const STORAGE_KEYS = {
  preset: "hkjc_weight_preset_v3",
  dynamicModule: "hkjc_dynamic_module_v1",
};

function loadInitialPresetKey() {
  const saved = loadJsonStorage(STORAGE_KEYS.preset, DEFAULT_PRESET_KEY);
  return WEIGHT_PRESETS.some((p) => p.key === saved) ? saved : DEFAULT_PRESET_KEY;
}

const state = {
  caps: getRoleCapabilities("preview"),
  indexData: null,
  dataset: null,
  currentFile: "../data/latest_raceday.json",
  currentRaceNo: 1,
  goingOverride: null, // null = 依該場官方場地，或 'fast' / 'slow'
  presetKey: loadInitialPresetKey(),
  useDynamicModule: Boolean(loadJsonStorage(STORAGE_KEYS.dynamicModule, false)),
  temperature: DEFAULT_TEMPERATURE,
  filterMode: "all",
  hideLowProb: false,
  sortMode: "saddle_no",
  selectedSaddles: new Set(),
  matrixMetric: "avg_rank",
};

function getActiveWeights() {
  return getPresetByKey(state.presetKey).weights;
}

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

function showBanner(msg, type = "info") {
  const el = document.getElementById("statusBanner");
  if (!msg) {
    el.classList.add("hidden");
    return;
  }
  const normalizedType = type === true ? "error" : type === false ? "info" : type;
  el.textContent = msg;
  el.classList.remove("error", "success");
  if (normalizedType === "error") el.classList.add("error");
  else if (normalizedType === "success") el.classList.add("success");
  el.classList.remove("hidden");
}

function getCurrentRace() {
  const races = state.dataset?.races || [];
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
  const allowedRaces = races.filter((r) => Number(r.race_no) <= maxAllowed);
  const pool = allowedRaces.length > 0 ? allowedRaces : races;
  return pool.find((r) => r.race_no === state.currentRaceNo) || pool[0] || null;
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
    let liveRacedays = (state.indexData?.racedays || []).filter(
      (item) => item.data_mode === "live" && item.total_races > 0
    );

    // 非管理員僅能存取最近 1 個賽馬日
    if (!state.caps.canViewAllRacedays && liveRacedays.length > 1) {
      liveRacedays = liveRacedays.slice(0, 1);
    }

    let fileToLoad = targetFile;
    const latestFile = liveRacedays.length > 0 ? `../data/${liveRacedays[0].file}` : "../data/latest_raceday.json";
    if (!state.caps.canViewAllRacedays || !fileToLoad) {
      fileToLoad = latestFile;
    }

    state.currentFile = fileToLoad;
    state.dataset = await fetchJsonNoCache(fileToLoad);
    state.selectedSaddles.clear();
    state.goingOverride = null;

    const races = state.dataset.races || [];
    const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
    const firstAllowed = races.find((r) => Number(r.race_no) <= maxAllowed) || races[0];
    state.currentRaceNo = firstAllowed?.race_no || 1;

    renderRacedaySelect(liveRacedays);
    renderHeaderMeta();
    renderWeightsPanel();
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
  let list = liveRacedays || (state.indexData?.racedays || []).filter(
    (item) => item.data_mode === "live" && item.total_races > 0
  );
  if (!state.caps.canViewAllRacedays && list.length > 1) {
    list = list.slice(0, 1);
  }
  select.disabled = !state.caps.canViewAllRacedays;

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
  const retentionDays = state.indexData?.retention_days || 16;
  badge.className = "meta-pill mode-live";
  badge.textContent = state.caps.canViewAllRacedays
    ? `HKJC 真實數據・近 ${retentionDays} 天共 ${Math.max(count, 1)} 個賽馬日`
    : "HKJC 最新賽馬日數據";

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
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;

  tabsEl.innerHTML = races
    .map((r) => {
      const isLocked = Number(r.race_no) > maxAllowed;
      const active = !isLocked && r.race_no === state.currentRaceNo ? "active" : "";
      const finPill = isLocked
        ? `<span class="tab-status-wait">🔒</span>`
        : r.is_finished
          ? `<span class="tab-status-fin">已完賽</span>`
          : `<span class="tab-status-wait">待開跑</span>`;
      return `
        <button
          type="button"
          class="race-tab ${active} ${isLocked ? "locked" : ""}"
          data-race="${r.race_no}"
          ${isLocked ? 'aria-disabled="true" title="權限僅開放頭兩場查看"' : ""}
        >
          <span class="race-tab-top">第 ${r.race_no} 場 ${finPill}</span>
          <span class="race-tab-sub">${isLocked ? "須登入解鎖" : `${r.distance_m}米 ${r.race_class}`}</span>
        </button>
      `;
    })
    .join("");

  tabsEl.querySelectorAll(".race-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rno = Number(btn.dataset.race);
      if (rno > maxAllowed) {
        showBanner("權限僅開放頭兩場查看，請點擊右上角「切換／登入帳號」登入解鎖全部場次。", "info");
        return;
      }
      if (rno === state.currentRaceNo) return;
      state.currentRaceNo = rno;
      state.goingOverride = null;
      state.selectedSaddles.clear();
      showBanner("");
      renderRaceTabs();
      renderAllForCurrentRace();
    });
  });
}

function renderWeightsPanel() {
  const btnContainer = document.getElementById("weightPresetButtons");
  const tagsBar = document.getElementById("presetWeightsBar");
  const activePreset = getPresetByKey(state.presetKey);
  const canViewWeights = Boolean(state.caps?.canViewWeights);

  btnContainer.innerHTML = WEIGHT_PRESETS.map((preset) => {
    const isActive = preset.key === activePreset.key;
    return `
      <button
        type="button"
        role="radio"
        aria-checked="${isActive ? "true" : "false"}"
        class="seg-btn preset-btn ${isActive ? "active" : ""}"
        data-preset-key="${preset.key}"
      >${preset.label}</button>
    `;
  }).join("");

  btnContainer.querySelectorAll("button[data-preset-key]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextKey = btn.dataset.presetKey;
      if (nextKey === state.presetKey) return;
      state.presetKey = nextKey;
      saveJsonStorage(STORAGE_KEYS.preset, state.presetKey);
      renderWeightsPanel();
      renderAllForCurrentRace();
    });
  });

  const dynBtn = document.getElementById("dynamicModuleToggle");
  if (dynBtn) {
    dynBtn.classList.toggle("active", state.useDynamicModule);
    dynBtn.setAttribute("aria-pressed", String(state.useDynamicModule));
    if (!canViewWeights) {
      dynBtn.title = "開啟或關閉臨場落飛與多彩池動態加權模組";
      const spanTxt = dynBtn.querySelector("span:last-child");
      if (spanTxt) spanTxt.textContent = "啟用臨場落飛模組（動態修正）";
    } else {
      dynBtn.title = "開啟後採用：70% 恆常基礎模型分 ＋ 30% 臨場落飛與多彩池分";
      const spanTxt = dynBtn.querySelector("span:last-child");
      if (spanTxt) spanTxt.textContent = "啟用臨場落飛模組（30% 動態權重）";
    }
  }

  if (!canViewWeights) {
    const dynTag = state.useDynamicModule
      ? `<span class="weight-pill weight-pill-dyn"><strong>臨場落飛與多彩池模組（已啟用）</strong></span>`
      : "";
    tagsBar.innerHTML =
      dynTag +
      `<span class="weight-pill"><span>目前模式：<strong>${activePreset.label}</strong>（權重比例明細僅限管理員查看）</span></span>`;
    return;
  }

  const basePills = WEIGHT_DEFINITIONS.map((def) => {
    const pct = activePreset.weights[def.key] ?? 0;
    const isHigh = pct >= 25;
    return `
      <span class="weight-pill ${isHigh ? "weight-pill-high" : ""}" title="${def.desc}">
        <span>${def.label}</span>
        <strong class="num">${pct}%</strong>
      </span>
    `;
  }).join("");

  const dynTag = state.useDynamicModule
    ? `<span class="weight-pill weight-pill-dyn"><strong>70% 8維恆常基礎 ＋ 30% 臨場落飛與多彩池（已啟用）</strong></span>`
    : "";

  tagsBar.innerHTML = dynTag + basePills;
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

  // 跑道移欄標題徽章（明確標示 A / A+3 / B / B+2 / C / C+3，草地 C / C+3 高亮為窄跑道）
  const railBadge = document.getElementById("raceRailBadge");
  if (railBadge) {
    const railCode = (race.rail_code || "").toUpperCase();
    const railConfig = race.rail_config || rd.rail_config || "";
    const isNarrow = race.surface === "草地" && (railCode === "C" || railCode === "C+3");
    if (race.surface === "全天候跑道" || railConfig.includes("全天候")) {
      railBadge.textContent = "全天候泥地";
      railBadge.className = "tag tag-rail";
      railBadge.title = "沙田全天候跑道（泥地）";
    } else if (railCode) {
      railBadge.textContent = isNarrow ? `移欄 ${railCode} 窄跑道` : `移欄 ${railCode} 跑道`;
      railBadge.className = isNarrow ? "tag tag-rail tag-rail-narrow" : "tag tag-rail";
      railBadge.title = isNarrow
        ? `草地 ${railCode} 窄跑道：彎位收窄，1–3 檔內檔貼欄優勢較顯著`
        : `草地 ${railCode} 跑道移欄設定`;
    } else if (railConfig) {
      railBadge.textContent = railConfig;
      railBadge.className = "tag tag-rail";
      railBadge.title = `跑道設定：${railConfig}`;
    } else {
      railBadge.textContent = race.surface || "草地";
      railBadge.className = "tag tag-rail";
      railBadge.title = "";
    }
  }

  const stdStr = race.standard_time_sec ? `${race.standard_time_sec.toFixed(2)} 秒` : "--";
  const winPoolStr = formatHKDCompact(race.win_pool_investment);
  const plaPoolStr = formatHKDCompact(race.place_pool_investment);
  const poolHtml =
    winPoolStr || plaPoolStr
      ? `<span>彩池：<strong class="num">獨贏 ${winPoolStr || "--"} / 位置 ${plaPoolStr || "--"}</strong></span>`
      : "";

  const postTime = race.post_time || race.start_time || "";
  document.getElementById("raceMetaRow").innerHTML = `
    <span>馬場：<strong>${rd.venue_name}</strong>（${race.surface}${race.rail_config || rd.rail_config ? `・${race.rail_config || rd.rail_config}` : ""}）</span>
    <span>途程：<strong>${race.distance_m} 米</strong></span>
    <span>官方場地：<strong>${race.going}</strong></span>
    <span>標準時間：<strong class="num">${stdStr}</strong></span>
    ${postTime ? `<span>開跑時間：<strong class="num">${postTime} HKT</strong></span>` : ""}
    ${poolHtml}
  `;
  renderOddsTimestamp(race);

  // 場地模擬按鈕狀態
  document.querySelectorAll("#goingSwitch .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.going === activeGoingCat);
  });

  // 同場步速壓力預測徽章與前領馬名單
  const pf = race.pace_forecast || {
    projected_pace: "正常步速（均勢）",
    pace_shape_code: "even_pace",
    leader_count: 0,
    stalker_count: 0,
    leaders: [],
  };
  const shapeCode = pf.pace_shape_code || "even_pace";
  const shapeCls =
    shapeCode === "solo_lead"
      ? "pace-shape-solo"
      : shapeCode === "hot_pace"
        ? "pace-shape-hot"
        : "pace-shape-even";
  const leadersList = (pf.leaders || [])
    .map((l) => `${l.saddle_no}號${l.horse_name}${l.draw ? `(${l.draw}檔)` : ""}`)
    .join("、");
  const paceBox = document.getElementById("paceSummaryBox");
  paceBox.className = `pace-summary-box ${shapeCls}`;
  paceBox.innerHTML = `
    <div class="pace-shape-title">${pf.projected_pace}</div>
    <div class="pace-leaders-line">
      前領 (${pf.leader_count ?? 0})：${leadersList || "無典型前領馬"}・跟前 ${pf.stalker_count ?? 0} 匹
    </div>
  `;

  // 更新「有異動訊號馬匹」篩選計數
  const signalCount = (race.horses || []).filter((h) => !h.scratched && h.has_change_signal).length;
  const sigPill = document.getElementById("signalsFilterPill");
  if (sigPill) {
    sigPill.textContent = `有異動訊號馬匹 (${signalCount})`;
  }

  // 執行值博率評估（純馬會官方唯讀賠率，支援 30% 臨場落飛與分段時間動態模組開關）
  const activeWeights = getActiveWeights();
  const activePreset = getPresetByKey(state.presetKey);
  const modeDisplayName = state.useDynamicModule
    ? state.caps.canViewWeights
      ? `${activePreset.label}＋臨場30%`
      : `${activePreset.label}＋臨場落飛`
    : activePreset.label;

  const evaluated = evaluateRace(
    race,
    activeWeights,
    state.temperature,
    activeGoingCat,
    state.useDynamicModule
  );

  renderKpis(document.getElementById("kpiGrid"), evaluated);
  renderQuickBrief(document.getElementById("raceQuickBrief"), {
    race,
    raceday: rd,
    evaluatedList: evaluated,
  });

  // 更新「隱藏低勝算 (<5%)」按鈕狀態與隱藏匹數提示
  const lowProbCount = evaluated.filter((x) => !x.horse.scratched && (x.winProb ?? 0) < 0.05).length;
  const hideLowBtn = document.getElementById("hideLowProbBtn");
  if (hideLowBtn) {
    hideLowBtn.classList.toggle("active", state.hideLowProb);
    hideLowBtn.setAttribute("aria-pressed", String(state.hideLowProb));
    hideLowBtn.textContent = state.hideLowProb
      ? `已隱藏 ${lowProbCount} 匹低勝算 (<5%)`
      : `隱藏低勝算 (<5% · ${lowProbCount}匹)`;
  }

  const daySummary = computeRacedayReviewSummary(
    state.dataset.races || [],
    activeWeights,
    state.temperature,
    state.useDynamicModule,
    state.caps?.maxAllowedRaceNo ?? Infinity
  );
  renderReviewPanel(
    document.getElementById("reviewSection"),
    race,
    evaluated,
    daySummary,
    modeDisplayName
  );

  renderRaceTable({
    tbody: document.getElementById("raceTableBody"),
    evaluatedList: evaluated,
    selectedSaddles: state.selectedSaddles,
    filterMode: state.filterMode,
    sortMode: state.sortMode,
    hideLowProb: state.hideLowProb,
    useDynamicModule: state.useDynamicModule,
    onToggleCompare: (saddle, checked) => {
      if (checked) {
        if (state.selectedSaddles.size < 4) state.selectedSaddles.add(saddle);
      } else {
        state.selectedSaddles.delete(saddle);
      }
      renderAllForCurrentRace();
    },
    onQuickBet: (horse) => {
      if (betTracker) {
        betTracker.addBet({ horse, betType: "WIN" });
        const sec = document.getElementById("betTrackerSection");
        if (sec) sec.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    },
  });

  renderCompareDock(evaluated);

  const selectedItems = evaluated.filter((x) => state.selectedSaddles.has(x.horse.saddle_no));
  renderComparePanel({
    sectionEl: document.getElementById("compareSection"),
    selectedItems,
    matrixMetric: state.matrixMetric,
    paceForecast: pf,
    presetLabel: modeDisplayName,
  });

  if (betTracker) {
    betTracker.render();
  }

  if (excelStealth) {
    excelStealth.syncFromApp({
      caps: state.caps,
      racedaysHtml: document.getElementById("racedaySelect")?.innerHTML || "",
      currentFile: state.currentFile,
      races: state.dataset?.races || [],
      currentRace: race,
      activeGoingCat,
      presetKey: state.presetKey,
      useDynamicModule: state.useDynamicModule,
      filterMode: state.filterMode,
      hideLowProb: state.hideLowProb,
      sortMode: state.sortMode,
      evaluatedList: evaluated,
    });
  }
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

  document.querySelectorAll("#filterPills .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.filterMode = pill.dataset.filter;
      document.querySelectorAll("#filterPills .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      renderAllForCurrentRace();
    });
  });

  const hideLowBtn = document.getElementById("hideLowProbBtn");
  if (hideLowBtn) {
    hideLowBtn.addEventListener("click", () => {
      state.hideLowProb = !state.hideLowProb;
      renderAllForCurrentRace();
    });
  }

  document.getElementById("sortSelect").addEventListener("change", (e) => {
    state.sortMode = e.target.value;
    renderAllForCurrentRace();
  });

  const dynToggleBtn = document.getElementById("dynamicModuleToggle");
  if (dynToggleBtn) {
    dynToggleBtn.addEventListener("click", () => {
      state.useDynamicModule = !state.useDynamicModule;
      saveJsonStorage(STORAGE_KEYS.dynamicModule, state.useDynamicModule);
      renderWeightsPanel();
      renderAllForCurrentRace();
    });
  }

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

  // 騎練／人馬徽章點擊提示（兼顧桌面點擊與手機觸控檢視完整冠亞季與勝率明細）
  const popover = document.createElement("div");
  popover.id = "badgeTooltipPopover";
  popover.className = "conn-tooltip-popover hidden";
  popover.setAttribute("role", "tooltip");
  document.body.appendChild(popover);

  let activeTooltipAnchor = null;
  let popoverOpenedAt = 0;
  const hidePopover = () => {
    popover.classList.add("hidden");
    activeTooltipAnchor = null;
  };
  const showPopoverFor = (target) => {
    const text = target.getAttribute("data-tooltip");
    if (!text) return;
    if (activeTooltipAnchor === target && !popover.classList.contains("hidden")) {
      hidePopover();
      return;
    }
    popover.textContent = text;
    popover.classList.remove("hidden");
    const rect = target.getBoundingClientRect();
    const popW = Math.min(320, window.innerWidth - 24);
    popover.style.maxWidth = `${popW}px`;
    const left = Math.max(12, Math.min(rect.left + window.scrollX, window.innerWidth + window.scrollX - popW - 12));
    const top = rect.bottom + window.scrollY + 6;
    popover.style.left = `${left}px`;
    popover.style.top = `${top}px`;
    activeTooltipAnchor = target;
    popoverOpenedAt = Date.now();
  };

  document.addEventListener("click", (e) => {
    const badge = e.target.closest(".sig-badge[data-tooltip]");
    if (badge) {
      e.stopPropagation();
      showPopoverFor(badge);
    } else if (!e.target.closest("#badgeTooltipPopover")) {
      hidePopover();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hidePopover();
  });
  window.addEventListener(
    "scroll",
    () => {
      if (Date.now() - popoverOpenedAt > 250) hidePopover();
    },
    { passive: true }
  );
}

// 初始化應用程式
let excelStealth = null;
const betTracker = initBetTrackerController({
  sectionEl: document.getElementById("betTrackerSection"),
  getContext: () => ({
    dataset: state.dataset,
    race: getCurrentRace(),
  }),
});
excelStealth = initExcelStealthController({
  onSelectRaceday: (file) => {
    if (!state.caps.canViewAllRacedays) return;
    const sel = document.getElementById("racedaySelect");
    if (sel) sel.value = file;
    loadIndexAndDataset(file);
  },
  onSelectRaceNo: (rno) => {
    const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
    if (rno > maxAllowed) {
      showBanner("權限僅開放頭兩場查看，請點擊右上角「切換／登入帳號」登入解鎖全部場次。", "info");
      return;
    }
    if (rno === state.currentRaceNo) return;
    state.currentRaceNo = rno;
    state.goingOverride = null;
    state.selectedSaddles.clear();
    showBanner("");
    renderRaceTabs();
    renderAllForCurrentRace();
  },
  onSelectGoing: (goingCat) => {
    state.goingOverride = goingCat;
    renderAllForCurrentRace();
  },
  onSelectPreset: (presetKey) => {
    if (presetKey === state.presetKey) return;
    state.presetKey = presetKey;
    saveJsonStorage(STORAGE_KEYS.preset, state.presetKey);
    renderWeightsPanel();
    renderAllForCurrentRace();
  },
  onToggleDynamic: (enabled) => {
    state.useDynamicModule = Boolean(enabled);
    saveJsonStorage(STORAGE_KEYS.dynamicModule, state.useDynamicModule);
    renderWeightsPanel();
    renderAllForCurrentRace();
  },
  onSelectFilter: (filterMode) => {
    state.filterMode = filterMode;
    document.querySelectorAll("#filterPills .pill").forEach((p) => {
      p.classList.toggle("active", p.dataset.filter === filterMode);
    });
    renderAllForCurrentRace();
  },
  onToggleHideLowProb: (hidden) => {
    state.hideLowProb = Boolean(hidden);
    renderAllForCurrentRace();
  },
  onSelectSort: (sortMode) => {
    state.sortMode = sortMode;
    const sel = document.getElementById("sortSelect");
    if (sel) sel.value = sortMode;
    renderAllForCurrentRace();
  },
  onRefreshData: () => {
    loadIndexAndDataset(state.currentFile);
  },
});
renderWeightsPanel();
bindGlobalEvents();
initManualFetchController({
  modeSelectEl: document.getElementById("fetchModeSelect"),
  fetchBtnEl: document.getElementById("manualFetchBtn"),
  tokenBtnEl: document.getElementById("ghTokenBtn"),
  modalEl: document.getElementById("tokenModal"),
  tokenInputEl: document.getElementById("ghTokenInput"),
  tokenSaveBtnEl: document.getElementById("tokenSaveBtn"),
  tokenClearBtnEl: document.getElementById("tokenClearBtn"),
  tokenCancelBtnEl: document.getElementById("tokenCancelBtn"),
  tokenErrorEl: document.getElementById("tokenModalError"),
  onStatus: (msg, type) => showBanner(msg, type),
  onDataUpdated: async () => {
    const keepRace = state.currentRaceNo;
    await loadIndexAndDataset(null);
    const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
    if (keepRace <= maxAllowed && (state.dataset?.races || []).some((r) => r.race_no === keepRace)) {
      state.currentRaceNo = keepRace;
      renderRaceTabs();
      renderAllForCurrentRace();
    }
  },
});

initAuthController({
  onAuthenticated: (caps) => {
    state.caps = caps;
    if (excelStealth) {
      excelStealth.syncTitleForAuth();
    }
    loadIndexAndDataset(null);
  },
  onLoggedOut: () => {
    state.caps = getRoleCapabilities("preview");
    state.dataset = null;
    state.indexData = null;
    state.selectedSaddles.clear();
    for (const id of [
      "raceTableBody",
      "raceTabs",
      "racedaySelect",
      "kpiGrid",
      "raceQuickBrief",
      "reviewSection",
      "compareSection",
      "betTrackerSection",
      "excelSheetTabs",
      "presetWeightsBar",
    ]) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = "";
    }
    if (excelStealth && excelStealth.isStealth()) {
      excelStealth.setStealth(false, { preserveTitle: true });
    }
  },
});
