/**
 * 香港賽馬賠率與值博率分析 WebApp 主控制器
 * 嚴格遵守前後端分離規範：僅透過 fetch 讀取 data/latest_raceday.json 與 data/index.json
 * P1–P3＋Linear_F：無框頂部狀態列與時間旁 ↻ 重載、60 秒靜默輪詢、純事前「全場焦點」、單駒明細抽屜、開跑倒數與 T-5 呼吸燈
 */

import {
  DEFAULT_PRESET_KEY,
  DEFAULT_TEMPERATURE,
  WEIGHT_DEFINITIONS,
  WEIGHT_PRESETS,
  evaluateRace,
  getPresetByKey,
} from "./ev_engine.js?v=20261211j";
import { renderKpis, renderQuickBrief, renderRaceTable } from "./table_view.js?v=20261211j";
import { renderComparePanel } from "./compare_panel.js?v=20261211j";
import {
  computeRacedayReviewSummary,
  evaluateModelTopPickBet,
  renderReviewPanel,
} from "./review_panel.js?v=20261211j";
import { initManualFetchController } from "./manual_fetch.js?v=20261211j";
import { initBossExcelController } from "./boss_excel.js?v=20261217e";
import { initBetTrackerController } from "./bet_tracker.js?v=20261211j";
import { getRoleCapabilities, initAuthController } from "./auth.js?v=20261211j";
import { renderPreRaceFocusOverview } from "./overview_panel.js?v=20261211j";
import { isValidRaceResult } from "./quinella_ref.js?v=20261211j";

const STORAGE_KEYS = {
  preset: "hkjc_weight_preset_v3",
  dynamicModule: "hkjc_dynamic_module_v1",
  aiMode: "hkjc_ai_mode_v1",
};

const RTDB_BASE_URL = "https://hkjc-horse-default-rtdb.asia-southeast1.firebasedatabase.app";
const RTDB_LIVE_LATEST_URL = `${RTDB_BASE_URL}/live/latest.json`;
const GITHUB_RAW_DATA_BASE = "https://raw.githubusercontent.com/metrics-portal-hk/portal/main/data/";
const IS_FIREBASE_HOSTING = /(?:^|\.)(?:web\.app|firebaseapp\.com)$/i.test(window.location.hostname || "");
const DATA_BASE_URL = IS_FIREBASE_HOSTING ? GITHUB_RAW_DATA_BASE : "../data/";
const AUTO_REFRESH_INTERVAL_MS = 60_000;

function buildDataUrl(relPath) {
  const raw = String(relPath || "").trim();
  if (!raw) return "";
  if (/^https?:\/\//i.test(raw)) return raw;
  const clean = raw.replace(/^(?:\.\.\/)?data\//, "").replace(/^\/+/, "");
  return `${DATA_BASE_URL}${clean}`;
}

function extractDateFromPath(path) {
  const match = String(path || "").match(/\b(\d{4}-\d{2}-\d{2})\b/);
  return match ? match[1] : "";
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

function loadInitialPresetKey() {
  const saved = loadJsonStorage(STORAGE_KEYS.preset, DEFAULT_PRESET_KEY);
  return WEIGHT_PRESETS.some((p) => p.key === saved) ? saved : DEFAULT_PRESET_KEY;
}

const state = {
  caps: getRoleCapabilities("preview"),
  indexData: null,
  dataset: null,
  currentFile: buildDataUrl("latest_raceday.json"),
  latestLiveDate: "",
  activeViewDate: "",
  latestLiveSnapshot: null,
  loadSeq: 0,
  currentRaceNo: 1, // 0 = 全場焦點（純事前）；1..N = 單場次
  focusFilter: "all",
  goingOverride: null,
  presetKey: loadInitialPresetKey(),
  aiMode: loadJsonStorage(STORAGE_KEYS.aiMode, "A") === "B" ? "B" : "A",
  useDynamicModule: Boolean(loadJsonStorage(STORAGE_KEYS.dynamicModule, false)),
  temperature: DEFAULT_TEMPERATURE,
  filterMode: "all",
  hideLowProb: false,
  sortMode: "saddle_no",
  selectedSaddles: new Set(),
  expandedSaddles: new Set(),
  sectionsExpanded: {
    summary: false,
    review: true,
    racecard: false,
    betTracker: false,
  },
  matrixMetric: "avg_rank",
  autoRefreshTimer: null,
  rtdbStream: null,
  countdownTimer: null,
  lastDataStamp: "",
  isReloading: false,
};

function getActiveWeights() {
  return getPresetByKey(state.presetKey).weights;
}

function getDatasetStamp(ds) {
  if (!ds) return "";
  const rdTs = ds.raceday?.odds_updated_at || "";
  const genTs = ds.generated_at || "";
  const raceStamps = (ds.races || [])
    .map((r) => `${r.race_no}:${isValidRaceResult(r) ? 1 : 0}:${r.odds_updated_at || ""}`)
    .join(",");
  return `${rdTs}|${genTs}|${raceStamps}`;
}

function hasUnfinishedRaces(ds = state.dataset) {
  return Boolean((ds?.races || []).some((r) => !isValidRaceResult(r)));
}

function isViewingLatestLiveDay() {
  if (!state.activeViewDate || !state.latestLiveDate) return false;
  return state.activeViewDate === state.latestLiveDate;
}

function isLatestLiveDayUnfinished() {
  const liveRacedays = getSortedLiveRacedays(state.indexData);
  if (liveRacedays.length > 0) {
    const latest = liveRacedays[0];
    if (Number(latest.total_races || 0) > 0 && Number(latest.finished_races || 0) < Number(latest.total_races || 0)) {
      return true;
    }
  }
  return isViewingLatestLiveDay() && hasUnfinishedRaces();
}

function showBanner(msg, type = "info") {
  const el = document.getElementById("statusBanner");
  if (!el) return;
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

/**
 * 計算距離最近一場未開跑賽事的倒數資訊（純函式，便於精準驗證 T-5 邏輯）
 */
export function computeNextRaceCountdown(dataset, nowMs = Date.now()) {
  const races = dataset?.races || [];
  const rdDate = dataset?.raceday?.date;
  if (!rdDate || !races.some((r) => !isValidRaceResult(r))) return null;

  const unfinished = races.filter((r) => !isValidRaceResult(r));
  const parsed = [];
  for (const r of unfinished) {
    const postRaw = String(r.post_time || r.start_time || "").trim();
    const match = postRaw.match(/^(\d{1,2}):(\d{2})/);
    if (!match) continue;
    const hh = match[1].padStart(2, "0");
    const mm = match[2];
    const targetMs = Date.parse(`${rdDate}T${hh}:${mm}:00+08:00`);
    if (Number.isNaN(targetMs)) continue;
    parsed.push({
      raceNo: r.race_no,
      postTime: `${hh}:${mm}`,
      diffMs: targetMs - nowMs,
    });
  }
  if (parsed.length === 0) return null;

  // 優先挑選尚未開跑（diffMs >= 0）或已延遲但未超過安全上限（+12 分鐘）之最近一場
  const upcoming = parsed.find((x) => x.diffMs >= -720_000);
  const target = upcoming || (parsed[0].diffMs >= -1800_000 ? parsed[0] : null);
  if (!target) return null;

  const isDelayed = target.diffMs < 0;
  const delayedSec = isDelayed ? Math.floor(Math.abs(target.diffMs) / 1000) : 0;
  const diffSec = isDelayed ? 0 : Math.floor(target.diffMs / 1000);
  return {
    raceNo: target.raceNo,
    postTime: target.postTime,
    diffSec,
    isDelayed,
    delayedSec,
    isT5: isDelayed || (diffSec >= 0 && diffSec <= 300),
  };
}

function formatCountdownClock(diffSec) {
  const s = Math.max(0, Number(diffSec || 0));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function renderCountdownTick() {
  const sepEl = document.getElementById("nextRaceCountdownSep");
  const cdEl = document.getElementById("nextRaceCountdown");
  if (!sepEl || !cdEl) return;

  if (document.body.classList.contains("auth-locked") || !state.dataset) {
    sepEl.classList.add("hidden");
    cdEl.classList.add("hidden");
    cdEl.classList.remove("is-t5-live");
    cdEl.innerHTML = "";
    return;
  }

  if (!isViewingLatestLiveDay() || !hasUnfinishedRaces()) {
    const races = state.dataset?.races || [];
    const totalCnt = races.length;
    const finCnt = races.filter((r) => isValidRaceResult(r)).length;
    cdEl.classList.remove("is-t5-live");
    if (totalCnt > 0 && finCnt > 0) {
      sepEl.classList.remove("hidden");
      cdEl.classList.remove("hidden");
      cdEl.textContent = `已完賽 ${finCnt}/${totalCnt} 場`;
    } else {
      sepEl.classList.add("hidden");
      cdEl.classList.add("hidden");
      cdEl.innerHTML = "";
    }
    return;
  }

  const info = computeNextRaceCountdown(state.dataset, Date.now());
  if (!info) {
    sepEl.classList.add("hidden");
    cdEl.classList.add("hidden");
    cdEl.classList.remove("is-t5-live");
    cdEl.innerHTML = "";
    return;
  }

  sepEl.classList.remove("hidden");
  cdEl.classList.remove("hidden");
  const clockStr = formatCountdownClock(info.diffSec);

  const liveUpdatedAt = state.dataset?.live_status?.last_poll_at
    ? ` · 雲端更新 ${new Date(state.dataset.live_status.last_poll_at).toLocaleTimeString("zh-HK", { hour12: false })}`
    : "";

  if (info.isDelayed) {
    cdEl.classList.add("is-t5-live");
    cdEl.innerHTML = `<span class="t5-breathing-dot" aria-hidden="true"></span><span>高頻追蹤中・R${info.raceNo} 已延遲 ${info.delayedSec} 秒${liveUpdatedAt}</span>`;
  } else if (info.isT5) {
    cdEl.classList.add("is-t5-live");
    cdEl.innerHTML = `<span class="t5-breathing-dot" aria-hidden="true"></span><span>T-5 高頻追蹤中・距 R${info.raceNo} 開跑 ${clockStr}${liveUpdatedAt}</span>`;
  } else {
    cdEl.classList.remove("is-t5-live");
    cdEl.textContent = `距 R${info.raceNo} 開跑 ${clockStr}${liveUpdatedAt}`;
  }
}

function stopCountdownTimer() {
  if (state.countdownTimer) {
    clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
}

function syncCountdownTimer() {
  stopCountdownTimer();
  renderCountdownTick();
  if (!document.body.classList.contains("auth-locked") && isViewingLatestLiveDay() && hasUnfinishedRaces()) {
    state.countdownTimer = setInterval(renderCountdownTick, 1000);
  }
}

function stopRtdbLiveStream() {
  if (state.rtdbStream) {
    try {
      state.rtdbStream.close();
    } catch {
      // 忽略關閉例外
    }
    state.rtdbStream = null;
  }
}

function applyRtdbLivePayload(livePayload) {
  if (!livePayload || typeof livePayload !== "object") return false;
  if (livePayload.date) {
    state.latestLiveSnapshot = livePayload;
  }
  if (!state.dataset || !isViewingLatestLiveDay()) return false;
  const activeDate = String(state.activeViewDate || state.dataset?.raceday?.date || "");
  if (!activeDate || String(livePayload.date || "") !== activeDate) return false;

  const liveRaces = livePayload.races || {};
  let changed = false;
  for (const race of state.dataset.races || []) {
    if (race.is_finished) continue;
    const lr = liveRaces[String(race.race_no)];
    if (!lr || typeof lr !== "object") continue;

    if (lr.live_recommendations) {
      race.live_recommendations = lr.live_recommendations;
    }
    if (lr.mode_b && typeof lr.mode_b === "object") {
      race.mode_b = lr.mode_b;
      changed = true;
    }
    if (typeof lr.race_missing_form_pct === "number") {
      race.race_missing_form_pct = lr.race_missing_form_pct;
    }
    if (typeof lr.missing_form_warning === "boolean") {
      race.missing_form_warning = lr.missing_form_warning;
    }
    if (lr.odds_updated_at) {
      race.odds_updated_at = lr.odds_updated_at;
    }
    const winMap = lr.win_odds || {};
    const plaMap = lr.place_odds || {};
    const qMap = lr.market_q_i || {};
    const evMap = lr.pre_race_ev || {};
    const hotSet = new Set(lr.hot_favourites || []);

    for (const h of race.horses || []) {
      const sk = String(h.saddle_no ?? "");
      if (!sk) continue;
      if (winMap[sk] !== undefined && winMap[sk] !== h.win_odds) {
        h.win_odds = Number(winMap[sk]);
        changed = true;
      }
      if (plaMap[sk] !== undefined && plaMap[sk] !== h.place_odds) {
        h.place_odds = Number(plaMap[sk]);
        changed = true;
      }
      if (qMap[sk] !== undefined) {
        h.market_q_i = Number(qMap[sk]);
      }
      if (evMap[sk] !== undefined) {
        h.pre_race_ev = Number(evMap[sk]);
      }
      h.hot_favourite = hotSet.has(Number(h.saddle_no));
    }
  }

  if (livePayload.live_status) {
    state.dataset.live_status = livePayload.live_status;
    changed = true;
  }
  if (livePayload.odds_updated_at) {
    state.dataset.odds_updated_at = livePayload.odds_updated_at;
  }
  return changed;
}

function startRtdbLiveStream() {
  if (state.rtdbStream) return;
  if (typeof EventSource !== "function") return;
  try {
    const es = new EventSource(RTDB_LIVE_LATEST_URL);
    es.addEventListener("put", (evt) => {
      if (document.body.classList.contains("auth-locked")) return;
      try {
        const msg = JSON.parse(evt.data || "{}");
        if (msg?.path === "/" && msg.data && typeof msg.data === "object") {
          if (msg.data.date) {
            state.latestLiveSnapshot = msg.data;
          }
          // 瀏覽歷史賽馬日時僅更新背景快取，絕不覆寫目前畫面與下拉選單
          if (!state.dataset || !isViewingLatestLiveDay()) return;
          if (applyRtdbLivePayload(msg.data)) {
            renderHeaderMeta();
            renderRaceTabs();
            renderAllForCurrentRace();
            syncCountdownTimer();
          }
        }
      } catch {
        // 忽略單次串流解析異常
      }
    });
    es.onerror = () => {
      // 串流短暫斷線交由瀏覽器自動重連與 60s 輪詢兜底
    };
    state.rtdbStream = es;
  } catch {
    state.rtdbStream = null;
  }
}

function stopAutoRefreshTimer({ closeStream = false } = {}) {
  if (state.autoRefreshTimer) {
    clearInterval(state.autoRefreshTimer);
    state.autoRefreshTimer = null;
  }
  if (closeStream) {
    stopRtdbLiveStream();
  }
  window.__HKJC_AUTO_REFRESH_ACTIVE__ = false;
}

async function silentAutoRefreshTick() {
  if (document.body.classList.contains("auth-locked") || state.isReloading) return;
  if (!isViewingLatestLiveDay() || !hasUnfinishedRaces()) {
    stopAutoRefreshTimer({ closeStream: !isLatestLiveDayUnfinished() });
    return;
  }
  const mySeq = state.loadSeq;
  const targetUrl = state.currentFile;
  try {
    const fresh = await fetchJsonNoCache(targetUrl);
    if (mySeq !== state.loadSeq || !isViewingLatestLiveDay() || targetUrl !== state.currentFile) return;
    const nextStamp = getDatasetStamp(fresh);
    if (!nextStamp || nextStamp === state.lastDataStamp) return;

    state.dataset = fresh;
    state.lastDataStamp = nextStamp;
    if (state.latestLiveSnapshot) {
      applyRtdbLivePayload(state.latestLiveSnapshot);
    }
    renderHeaderMeta();
    renderRaceTabs();
    renderAllForCurrentRace();
    syncCountdownTimer();
    if (!hasUnfinishedRaces()) {
      stopAutoRefreshTimer({ closeStream: true });
    }
  } catch {
    // 靜默背景更新遇到單次網路抖動時保持現狀
  }
}

function syncAutoRefreshTimer() {
  stopAutoRefreshTimer({ closeStream: false });
  if (document.body.classList.contains("auth-locked")) {
    stopRtdbLiveStream();
    window.__HKJC_AUTO_REFRESH_ACTIVE__ = false;
    return;
  }
  if (isLatestLiveDayUnfinished()) {
    startRtdbLiveStream();
  } else {
    stopRtdbLiveStream();
  }
  if (!isViewingLatestLiveDay() || !hasUnfinishedRaces()) {
    window.__HKJC_AUTO_REFRESH_ACTIVE__ = false;
    return;
  }
  window.__HKJC_AUTO_REFRESH_ACTIVE__ = true;
  state.autoRefreshTimer = setInterval(silentAutoRefreshTick, AUTO_REFRESH_INTERVAL_MS);
}

function getMaxAllowedRacedays() {
  if (typeof state.caps?.maxAllowedRacedays === "number") {
    return state.caps.maxAllowedRacedays;
  }
  return state.caps?.canViewAllRacedays ? Infinity : 1;
}

function getSortedLiveRacedays(indexData = state.indexData) {
  return (indexData?.racedays || [])
    .filter((item) => item.data_mode === "live" && item.total_races > 0)
    .sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));
}

function _asRtdbMap(raw) {
  if (!raw) return {};
  if (Array.isArray(raw)) {
    const out = {};
    raw.forEach((val, idx) => {
      if (val !== null && val !== undefined) out[String(idx)] = val;
    });
    return out;
  }
  return typeof raw === "object" ? raw : {};
}

function buildDatasetFromRtdbLive(livePayload) {
  if (!livePayload || typeof livePayload !== "object") return null;
  const dateStr = String(livePayload.date || "").trim();
  const venueCode = String(livePayload.venue_code || "ST").trim().toUpperCase();
  const venueName = venueCode === "HV" ? "跑馬地" : venueCode === "ST" ? "沙田" : venueCode;
  const liveRacesMap = _asRtdbMap(livePayload.races);
  const raceNos = Object.keys(liveRacesMap)
    .map((k) => Number(k))
    .filter((n) => Number.isFinite(n) && n > 0)
    .sort((a, b) => a - b);

  if (!dateStr || raceNos.length === 0) return null;

  const races = raceNos.map((rno) => {
    const lr = liveRacesMap[String(rno)] || {};
    const winMap = _asRtdbMap(lr.win_odds);
    const plaMap = _asRtdbMap(lr.place_odds);
    const qMap = _asRtdbMap(lr.market_q_i);
    const evMap = _asRtdbMap(lr.pre_race_ev);
    const hotSet = new Set(Array.isArray(lr.hot_favourites) ? lr.hot_favourites.map(Number) : []);

    const saddleNos = Array.from(
      new Set([...Object.keys(winMap), ...Object.keys(plaMap), ...Object.keys(qMap)])
    )
      .map((k) => Number(k))
      .filter((n) => Number.isFinite(n) && n > 0)
      .sort((a, b) => a - b);

    const horses = saddleNos.map((sno) => {
      const sk = String(sno);
      return {
        saddle_no: sno,
        horse_name: `#${sno}`,
        win_odds: winMap[sk] !== undefined ? Number(winMap[sk]) : null,
        place_odds: plaMap[sk] !== undefined ? Number(plaMap[sk]) : null,
        market_q_i: qMap[sk] !== undefined ? Number(qMap[sk]) : null,
        pre_race_ev: evMap[sk] !== undefined ? Number(evMap[sk]) : null,
        hot_favourite: hotSet.has(sno),
        scores: {},
      };
    });

    return {
      race_no: rno,
      race_name: `第 ${rno} 場`,
      post_time: lr.post_time || "",
      is_finished: Boolean(lr.is_finished),
      odds_updated_at: lr.odds_updated_at || livePayload.odds_updated_at || "",
      race_missing_form_pct: typeof lr.race_missing_form_pct === "number" ? lr.race_missing_form_pct : 0,
      missing_form_warning: Boolean(lr.missing_form_warning),
      mode_b: lr.mode_b || null,
      live_recommendations: lr.live_recommendations || null,
      horses,
    };
  });

  const raceday = {
    date: dateStr,
    venue_code: venueCode,
    venue_name: venueName,
    meeting_type: "",
    total_races: races.length,
    finished_races: races.filter((r) => r.is_finished).length,
    data_mode: "live",
  };
  const indexData = {
    updated_at: livePayload.odds_updated_at || "",
    racedays: [
      {
        ...raceday,
        file: RTDB_LIVE_LATEST_URL,
      },
    ],
  };
  const dataset = {
    raceday,
    odds_updated_at: livePayload.odds_updated_at || "",
    live_status: livePayload.live_status || null,
    races,
  };
  return { indexData, dataset };
}

function resolveRequestedFileFromUrl() {
  try {
    const params = new URLSearchParams(window.location.search || "");
    const qFile = (params.get("file") || "").trim();
    if (qFile) {
      return buildDataUrl(qFile);
    }
    const qDate = (params.get("date") || "").trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(qDate)) {
      return buildDataUrl(`history/${qDate}.json`);
    }
  } catch {
    // 略過 URL 解析錯誤
  }
  return null;
}

async function loadIndexAndDataset(targetFile = null, { preserveState = false } = {}) {
  const mySeq = ++state.loadSeq;
  const explicitTarget = targetFile && targetFile !== RTDB_LIVE_LATEST_URL ? buildDataUrl(targetFile) : null;
  const explicitTargetDate = explicitTarget ? extractDateFromPath(explicitTarget) : "";

  if (!preserveState) {
    showBanner("正在載入香港賽馬會真實賽事數據...", false);
  }
  let liveRacedays = [];
  let loadedFromStatic = false;
  let resolvedFileToLoad = explicitTarget || "";
  let resolvedTargetDate = explicitTargetDate;
  let isHistoricalTarget = Boolean(explicitTargetDate && state.latestLiveDate && explicitTargetDate !== state.latestLiveDate);

  try {
    const idxData = await fetchJsonNoCache(buildDataUrl("index.json"));
    if (mySeq !== state.loadSeq) return;
    state.indexData = idxData;
    liveRacedays = getSortedLiveRacedays(state.indexData);

    const maxDays = getMaxAllowedRacedays();
    if (Number.isFinite(maxDays) && liveRacedays.length > maxDays) {
      liveRacedays = liveRacedays.slice(0, maxDays);
    }

    state.latestLiveDate = String(liveRacedays[0]?.date || state.latestLiveDate || "");

    const allowedFiles = new Set();
    const fileToDateMap = new Map();
    for (const item of liveRacedays) {
      const normalized = buildDataUrl(item.file);
      allowedFiles.add(normalized);
      fileToDateMap.set(normalized, String(item.date || ""));
    }

    const latestFile = liveRacedays.length > 0 ? buildDataUrl(liveRacedays[0].file) : buildDataUrl("latest_raceday.json");
    let fileToLoad = explicitTarget || resolveRequestedFileFromUrl() || latestFile;

    // 權限防護：任何未列入該角色允許清單之歷史檔案（包含網址參數指定第 3 個更早賽日）強制回退至最新賽馬日
    if (allowedFiles.size > 0 && !allowedFiles.has(fileToLoad)) {
      fileToLoad = latestFile;
    }

    resolvedFileToLoad = fileToLoad;
    resolvedTargetDate = fileToDateMap.get(fileToLoad) || extractDateFromPath(fileToLoad) || state.latestLiveDate;
    isHistoricalTarget = Boolean(resolvedTargetDate && state.latestLiveDate && resolvedTargetDate !== state.latestLiveDate);

    const fetchedDataset = await fetchJsonNoCache(fileToLoad);
    if (mySeq !== state.loadSeq) return;

    state.currentFile = fileToLoad;
    state.dataset = fetchedDataset;
    state.activeViewDate = String(fetchedDataset?.raceday?.date || resolvedTargetDate || "");
    state.lastDataStamp = getDatasetStamp(state.dataset);
    loadedFromStatic = true;

    // 若賽馬日內有場次缺少 mode_b，嘗試從 RTDB /history/{date}/mode_b 補齊
    const dsDate = String(state.dataset?.raceday?.date || "").trim();
    const needsModeB = (state.dataset?.races || []).some((r) => !r.mode_b);
    if (dsDate && needsModeB) {
      try {
        const histMb = await fetchJsonNoCache(`${RTDB_BASE_URL}/history/${dsDate}/mode_b.json`);
        if (mySeq !== state.loadSeq) return;
        const mbMap = _asRtdbMap(histMb);
        for (const r of state.dataset.races || []) {
          const rnoKey = String(r.race_no);
          if (!r.mode_b && mbMap[rnoKey] && typeof mbMap[rnoKey] === "object") {
            r.mode_b = mbMap[rnoKey];
          }
        }
      } catch {
        // 歷史快照無資料則安全略過
      }
    }

    // 切回最新賽馬日時，立即套用最新快取的 RTDB 即時快照
    if (isViewingLatestLiveDay() && state.latestLiveSnapshot) {
      applyRtdbLivePayload(state.latestLiveSnapshot);
    }
  } catch (err) {
    if (mySeq !== state.loadSeq) return;

    // 切換歷史賽馬日若載入失敗：保留使用者所選日期與錯誤提示，絕不偷偷跳回最新賽馬日
    if (explicitTarget && isHistoricalTarget) {
      if (resolvedFileToLoad) state.currentFile = resolvedFileToLoad;
      if (resolvedTargetDate) state.activeViewDate = resolvedTargetDate;
      if (liveRacedays.length > 0 || state.indexData) {
        renderRacedaySelect(liveRacedays.length > 0 ? liveRacedays : null);
      }
      syncCountdownTimer();
      syncAutoRefreshTimer();
      showBanner(
        `無法載入 ${resolvedTargetDate || "所選"} 歷史賽事資料（${err?.message || "讀取失敗"}），請稍後重試。`,
        "error"
      );
      return;
    }

    // 僅於初始啟動或最新賽馬日讀取失敗時，改由 RTDB /live/latest.json 獨立啟動
    try {
      const livePayload = await fetchJsonNoCache(RTDB_LIVE_LATEST_URL);
      if (mySeq !== state.loadSeq) return;
      const fallback = buildDatasetFromRtdbLive(livePayload);
      if (fallback) {
        state.latestLiveSnapshot = livePayload;
        state.indexData = fallback.indexData;
        state.dataset = fallback.dataset;
        state.currentFile = RTDB_LIVE_LATEST_URL;
        state.latestLiveDate = String(fallback.dataset?.raceday?.date || "");
        state.activeViewDate = state.latestLiveDate;
        state.lastDataStamp = getDatasetStamp(state.dataset);
        liveRacedays = getSortedLiveRacedays(state.indexData);
      }
    } catch {
      // 保留現有畫面狀態，由 RTDB EventSource 背景重試
    }
  }

  if (mySeq !== state.loadSeq) return;

  if (!loadedFromStatic && !state.dataset) {
    renderRacedaySelect([]);
    syncAutoRefreshTimer();
    showBanner("正在連線即時賠率串流（RTDB）...", false);
    return;
  }

  const prevRaceNo = state.currentRaceNo;
  const races = state.dataset.races || [];
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;

  if (preserveState) {
    if (prevRaceNo === 0) {
      state.currentRaceNo = 0;
    } else if (
      prevRaceNo <= maxAllowed &&
      races.some((r) => r.race_no === prevRaceNo)
    ) {
      state.currentRaceNo = prevRaceNo;
    } else {
      const firstAllowed = races.find((r) => Number(r.race_no) <= maxAllowed) || races[0];
      state.currentRaceNo = firstAllowed?.race_no || 1;
    }
  } else {
    state.selectedSaddles.clear();
    state.expandedSaddles.clear();
    resetSectionDefaults();
    state.goingOverride = null;
    const firstAllowed = races.find((r) => Number(r.race_no) <= maxAllowed) || races[0];
    state.currentRaceNo = firstAllowed?.race_no || 1;
  }

  renderRacedaySelect(liveRacedays);
  renderHeaderMeta();
  renderWeightsPanel();
  renderRaceTabs();
  renderAllForCurrentRace();
  syncCountdownTimer();
  syncAutoRefreshTimer();
  if (!preserveState) {
    showBanner("");
  }
}

async function handleInlineReload() {
  if (state.isReloading || document.body.classList.contains("auth-locked")) return;
  state.isReloading = true;
  const btns = [
    document.getElementById("inlineReloadBtn"),
  ].filter(Boolean);
  btns.forEach((b) => {
    b.classList.add("is-spinning");
    b.disabled = true;
  });

  const startedAt = Date.now();
  try {
    await loadIndexAndDataset(state.currentFile, { preserveState: true });
  } finally {
    const elapsed = Date.now() - startedAt;
    const waitMore = Math.max(0, 420 - elapsed);
    setTimeout(() => {
      btns.forEach((b) => {
        b.classList.remove("is-spinning");
        b.disabled = false;
      });
      state.isReloading = false;
    }, waitMore);
  }
}

function renderRacedaySelect(liveRacedays = null) {
  const select = document.getElementById("racedaySelect");
  if (!select) return;
  let list = liveRacedays || getSortedLiveRacedays(state.indexData);
  const maxDays = getMaxAllowedRacedays();
  if (Number.isFinite(maxDays) && list.length > maxDays) {
    list = list.slice(0, maxDays);
  }
  select.disabled = maxDays <= 1 || list.length <= 1;

  if (list.length === 0) {
    const rd = state.dataset?.raceday;
    select.innerHTML = rd
      ? `<option value="${RTDB_LIVE_LATEST_URL}" data-date="${rd.date || ""}" selected>${rd.date} ${rd.venue_name}${rd.meeting_type || ""}（${rd.total_races}場）</option>`
      : `<option value="">暫無已公佈排位之賽馬日</option>`;
    return;
  }

  let matchedValue = "";
  select.innerHTML = list
    .map((item) => {
      const path = buildDataUrl(item.file);
      const itemDate = String(item.date || "");
      const isSelected =
        (state.activeViewDate && itemDate === state.activeViewDate) ||
        (!state.activeViewDate && path === state.currentFile);
      if (isSelected && !matchedValue) matchedValue = path;
      const finInfo = item.finished_races > 0 ? `・已完賽 ${item.finished_races} 場` : "・待開跑";
      const label = `${itemDate} ${item.venue_name}${item.meeting_type || ""}（${item.total_races}場${finInfo}）`;
      return `<option value="${path}" data-date="${itemDate}" ${isSelected ? "selected" : ""}>${label}</option>`;
    })
    .join("");

  if (matchedValue) {
    select.value = matchedValue;
  } else if (select.options.length > 0) {
    select.value = select.options[0].value;
  }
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

function getLatestOddsTimestampText(race) {
  const ts = race?.odds_updated_at || state.dataset?.raceday?.odds_updated_at || state.dataset?.generated_at;
  return formatTimeHK(ts);
}

function renderOddsTimestamp(race) {
  const el = document.getElementById("oddsUpdatedBadge");
  if (!el) return;
  el.textContent = `賠率更新：${getLatestOddsTimestampText(race)}`;
}

function renderHeaderMeta() {
  const badge = document.getElementById("dataModeBadge");
  const liveCount = getSortedLiveRacedays(state.indexData).length;
  const count = liveCount || (state.indexData?.racedays || []).length;
  const retentionDays = state.indexData?.retention_days || 16;
  const maxDays = getMaxAllowedRacedays();
  if (badge) {
    badge.className = "meta-text mode-live";
    if (state.caps.canViewAllRacedays) {
      badge.textContent = `HKJC 真實數據 · 近 ${retentionDays} 天共 ${Math.max(count, 1)} 個賽馬日`;
    } else if (maxDays >= 2) {
      const visibleDays = Math.min(maxDays, Math.max(count, 1));
      badge.textContent = visibleDays >= 2 ? `HKJC 近 ${visibleDays} 個賽馬日數據` : "HKJC 最新賽馬日數據";
    } else {
      badge.textContent = "HKJC 最新賽馬日數據";
    }
  }

  renderOddsTimestamp(getCurrentRace());

  const footerSource = document.getElementById("footerSource");
  if (footerSource) {
    const displayPath = state.currentFile.replace(/^\.\.\//, "");
    footerSource.textContent = `HKJC 賽馬賠率與值博率分析系統・數據來源：${displayPath}・僅供量化數據研究與參考`;
  }

  const footerUpdated = document.getElementById("footerUpdated");
  if (footerUpdated && state.dataset?.generated_at) {
    const dt = new Date(state.dataset.generated_at);
    footerUpdated.textContent = `最後更新：${dt.toLocaleString("zh-HK")}`;
  }
}

function shortenRaceClass(raceClass, ratingBand = "", raceName = "") {
  const s = String(raceClass || "").trim();
  if (s && s !== "讓賽") {
    return s
      .replace(/^第([一二三四五])班$/, "$1班")
      .replace(/新馬賽/g, "新馬")
      .replace(/國際一級賽/g, "G1")
      .replace(/國際二級賽/g, "G2")
      .replace(/國際三級賽/g, "G3")
      .replace(/一級賽/g, "G1")
      .replace(/二級賽/g, "G2")
      .replace(/三級賽/g, "G3")
      .replace(/四歲馬經典賽事/g, "經典")
      .replace(/級際賽/g, "級際");
  }
  const b = String(ratingBand || "").trim();
  if (b === "40-0") return "五班";
  if (b === "60-40") return "四班";
  if (b === "80-60") return "三班";
  if (b === "100-80") return "二班";
  if (b.includes("+")) return "一班";
  if (/級賽|盃|錦標/.test(raceName) && !/讓賽/.test(raceName)) return "級際";
  return b || "班際";
}

function evaluateRaceTopPickBet(race) {
  if (!race || !Array.isArray(race.horses) || race.horses.length === 0) {
    return { isBettable: false, item: null, stake: 0 };
  }
  const goingCat =
    (race.race_no === state.currentRaceNo && state.goingOverride) ||
    race.going_category ||
    "fast";
  const evaluated = evaluateRace(
    race,
    getActiveWeights(),
    state.temperature,
    goingCat,
    state.useDynamicModule
  );
  return evaluateModelTopPickBet(evaluated);
}

function getUnlockedBettableRaceNos() {
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
  const set = new Set();
  for (const r of state.dataset?.races || []) {
    if (Number(r.race_no) > maxAllowed) continue;
    if (evaluateRaceTopPickBet(r).isBettable) {
      set.add(r.race_no);
    }
  }
  return set;
}

function updateRaceTabsArrows() {
  const tabsEl = document.getElementById("raceTabs");
  const prevBtn = document.getElementById("raceTabsPrev");
  const nextBtn = document.getElementById("raceTabsNext");
  if (!tabsEl || !prevBtn || !nextBtn) return;

  const hasOverflow = tabsEl.scrollWidth > tabsEl.clientWidth + 4;
  if (!hasOverflow) {
    prevBtn.classList.add("hidden");
    nextBtn.classList.add("hidden");
    return;
  }
  prevBtn.classList.toggle("hidden", tabsEl.scrollLeft <= 4);
  nextBtn.classList.toggle("hidden", tabsEl.scrollLeft + tabsEl.clientWidth >= tabsEl.scrollWidth - 4);
}

function renderRaceTabs() {
  const tabsEl = document.getElementById("raceTabs");
  const races = state.dataset?.races || [];
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;

  const focusActive = state.currentRaceNo === 0 ? "active" : "";
  const focusTabHtml = `
    <button
      type="button"
      class="race-tab race-tab-focus ${focusActive}"
      data-race="0"
      title="事前基本面參考｜採用清洗後 16 維 Linear_F 與 5 維正交共振（不計入臨場落飛）"
    >
      <span class="race-tab-focus-label">全場焦點</span>
    </button>
  `;

  const raceTabsHtml = races
    .map((r) => {
      const isLocked = Number(r.race_no) > maxAllowed;
      const active = !isLocked && r.race_no === state.currentRaceNo ? "active" : "";
      if (isLocked) {
        return `
          <button
            type="button"
            class="race-tab locked"
            data-race="${r.race_no}"
            aria-disabled="true"
            title="權限僅開放頭兩場查看"
          >
            <span class="race-tab-top">R${r.race_no} <span class="tab-lock">🔒</span></span>
            <span class="race-tab-sub">已鎖定</span>
          </button>
        `;
      }

      const topPickBet = evaluateRaceTopPickBet(r);
      const signalDotHtml = topPickBet.isBettable
        ? `<span class="tab-signal-dot sig-green" title="模型首選會投注"></span>`
        : "";

      const statusDotHtml = isValidRaceResult(r)
        ? `<span class="tab-status-dot fin" title="已完賽"></span>`
        : `<span class="tab-status-dot wait" title="待開跑"></span>`;

      const shortCls = shortenRaceClass(r.race_class, r.rating_band, r.race_name);
      const bettableSuffix = topPickBet.isBettable ? "｜模型首選會投注" : "";
      return `
        <button
          type="button"
          class="race-tab ${active}"
          data-race="${r.race_no}"
          title="第 ${r.race_no} 場 ${r.race_name}（${r.distance_m}米 ${r.race_class}${bettableSuffix}）"
        >
          ${signalDotHtml}
          <span class="race-tab-top">R${r.race_no}${statusDotHtml}</span>
          <span class="race-tab-sub num">${r.distance_m}m ${shortCls}</span>
        </button>
      `;
    })
    .join("");

  tabsEl.innerHTML = focusTabHtml + raceTabsHtml;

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
      state.expandedSaddles.clear();
      resetSectionDefaults();
      showBanner("");
      renderRaceTabs();
      renderAllForCurrentRace();
    });
  });

  requestAnimationFrame(updateRaceTabsArrows);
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
      renderRaceTabs();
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

function resetSectionDefaults({ racecard = false } = {}) {
  state.sectionsExpanded = {
    summary: false,
    review: true,
    racecard: Boolean(racecard),
    betTracker: false,
  };
}

function syncStaticCollapsibleUi(activeCount = null) {
  const sumExp = Boolean(state.sectionsExpanded.summary);
  const wrapEl = document.getElementById("kpiCollapseWrap");
  const bodyEl = document.getElementById("kpiCollapseBody");
  const btnEl = document.getElementById("kpiToggleBtn");
  const caretEl = document.getElementById("kpiToggleCaret");
  const labelEl = document.getElementById("kpiToggleLabel");

  if (wrapEl) wrapEl.classList.toggle("is-expanded", sumExp);
  if (bodyEl) bodyEl.classList.toggle("hidden", !sumExp);
  if (btnEl) btnEl.setAttribute("aria-expanded", String(sumExp));
  if (caretEl) caretEl.textContent = sumExp ? "▾" : "▸";
  if (labelEl) labelEl.textContent = sumExp ? "收摺本場摘要指標" : "展開本場摘要指標";

  const rcExp = Boolean(state.sectionsExpanded.racecard);
  const rcWrap = document.getElementById("raceTableCard");
  const rcBody = document.getElementById("racecardBody");
  const rcBtn = document.getElementById("racecardToggleBtn");
  const rcCaret = document.getElementById("racecardToggleCaret");
  const rcLabel = document.getElementById("racecardToggleLabel");
  const rcSummary = document.getElementById("racecardInlineSummary");

  if (rcWrap) rcWrap.classList.toggle("is-expanded", rcExp);
  if (rcBody) rcBody.classList.toggle("hidden", !rcExp);
  if (rcBtn) rcBtn.setAttribute("aria-expanded", String(rcExp));
  if (rcCaret) rcCaret.textContent = rcExp ? "▾" : "▸";
  if (rcLabel) rcLabel.textContent = rcExp ? "收摺排位表與值博率總覽" : "展開排位表與值博率總覽";
  if (rcSummary && typeof activeCount === "number") {
    rcSummary.textContent = `共 ${activeCount} 匹參賽馬・點擊檢視完整排位與評分`;
  }
}

function toggleR0LayoutVisibility(isR0) {
  const r0El = document.getElementById("r0OverviewSection");
  if (r0El) r0El.classList.toggle("hidden", !isR0);

  const singleRaceIds = [
    "raceHeaderCard",
    "kpiCollapseWrap",
    "modeBPanel",
    "reviewSection",
    "raceTableCard",
    "compareSection",
    "betTrackerSection",
    "compareDock",
  ];
  for (const id of singleRaceIds) {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("r0-mode-hidden", isR0);
  }
}

function computeMissingFormPct(race) {
  if (typeof race?.race_missing_form_pct === "number" && Number.isFinite(race.race_missing_form_pct)) {
    return race.race_missing_form_pct;
  }
  const active = (race?.horses || []).filter((h) => !h.scratched);
  if (active.length === 0) return 0;
  const miss = active.filter((h) => Array.isArray(h.recent_runs) && h.recent_runs.length === 0).length;
  return miss / active.length;
}

function getHorseNameMap(race) {
  const map = new Map();
  for (const h of race?.horses || []) {
    const sno = Number(h?.saddle_no);
    if (Number.isFinite(sno) && sno > 0) {
      map.set(sno, String(h?.horse_name || "").trim());
    }
  }
  return map;
}

function formatPairWithNames(race, pairArr, fallbackPairStr = "") {
  const nameMap = getHorseNameMap(race);
  if (Array.isArray(pairArr) && pairArr.length >= 2) {
    return pairArr
      .slice(0, 2)
      .map((n) => {
        const sno = Number(n);
        const hname = nameMap.get(sno);
        return hname && hname !== `#${sno}` ? `#${sno} ${hname}` : `#${sno}`;
      })
      .join(" × ");
  }
  return fallbackPairStr || "--";
}

function formatModeBPostTime(race) {
  const raw = String(race?.post_time || race?.start_time || "").trim();
  if (!raw) return "--";
  const hm = raw.match(/(\d{1,2}:\d{2})/);
  return hm ? hm[1] : raw;
}

function _cleanOverviewStakeText(str) {
  let out = String(str || "");
  if (out.includes("精選低頻紀律")) {
    return "單馬僅作焦點馬訊號參考，實戰注碼以連贏／位置Q 為準";
  }
  out = out.replace(/[・·]?\s*\$10W\s*\+\s*\$30P/g, " · 首選焦點");
  out = out.replace(/[・·]?\s*純位置?\s*\$40P?/g, " · 正值博焦點");
  out = out.replace(/[・·]?\s*純位置?\s*\$30P?/g, " · 半冷焦點");
  out = out.replace(/[・·]?\s*\$40W(?:\s*轉?純獨贏)?/g, " · 首選焦點");
  out = out.replace(/[（(]\s*(?:獨贏|位置)[^)）]*\$\d+[^)）]*[)）]/g, "");
  out = out.replace(/(?:獨贏|位置)\s*\$\d+\s*[WP]?/g, "");
  out = out.replace(/\$\d+\s*[WP]?/g, "");
  out = out.replace(/(?:精選|建議)出手/g, "焦點馬訊號");
  out = out.replace(/觀望/g, "無訊號");
  out = out.replace(/\(\s*·\s*/g, "(").replace(/^\s*·\s*/g, "").replace(/\s*·\s*$/g, "");
  out = out.replace(/[（(]\s*[)）]/g, "").replace(/[ \t]{2,}/g, " ").trim();
  return out;
}

function _isSingleHorseCard(el) {
  const txt = el?.textContent || "";
  return (
    (txt.includes("模型首選") || txt.includes("正值博率") || txt.includes("半冷高值博")) &&
    !txt.includes("連贏參考") &&
    !txt.includes("位置Q參考")
  );
}

function _isExoticRefCard(el) {
  const txt = el?.textContent || "";
  return (txt.includes("連贏") || txt.includes("位置Q")) && !_isSingleHorseCard(el);
}

function _stripSingleHorseCardStakes(card) {
  // 1) 標題：模型首選（<6x 投） -> 模型首選（<6x），並移除 Top-1 純位$40 / $30 等標題字樣
  card.querySelectorAll("h3, h4, .card-title, .strategy-title, .review-card-title, .strategy-head, strong, span, div").forEach((el) => {
    if (el.children.length > 0) return;
    let t = el.textContent || "";
    const orig = t;
    t = t.replace(/模型首選\s*[（(]\s*<6x\s*投\s*[)）]/g, "模型首選（<6x）");
    t = t.replace(/[（(]\s*Top-1\s*[・·]?\s*純位置?\$?\d+P?\s*[)）]/g, "");
    t = t.replace(/Top-1\s*[・·]?\s*純位置?\$?\d+P?/g, "");
    t = t.replace(/本場觀望\s*[（(]\s*\$0\s*[)）]/g, "焦點馬訊號：無");
    t = t.replace(/觀望\s*\$0/g, "焦點馬訊號：無");
    if (t !== orig) el.textContent = t.trim();
  });

  // 2) 判斷本單馬卡是否達標
  const rawCardText = card.textContent || "";
  const isHit =
    /(?:建議注碼[：:]\s*\$(?:[1-9]\d*))|(?:投入\s*\$(?:[1-9]\d*))|(?:(?:獨贏|位置)\s*\$(?:[1-9]\d*))|(?:(?:精選|建議)出手)/.test(rawCardText) &&
    !/無符合|暫無|未達標|無達標|本場觀望|焦點馬訊號：無/.test(rawCardText);

  // 3) 清除賽後底部「投入 $X ... · 總派彩 $X · 淨盈虧 $X（ROI ...）」整列金額統計
  card.querySelectorAll(".strategy-metrics, .review-metrics, div, p").forEach((el) => {
    if (el.children.length > 0 && !el.classList.contains("strategy-metrics")) return;
    const t = el.textContent || "";
    if (/投入\s*\$\d+/.test(t) && (/派彩/.test(t) || /淨盈虧/.test(t) || /ROI/.test(t))) {
      el.textContent = isHit ? "焦點馬訊號：達標（僅作配腳／馬膽參考）" : "焦點馬訊號：無";
    }
  });

  // 4) 清除其餘文字節點中的金額與投注字樣（含括號內 (獨贏 $10 / 位置 $30) 等）
  const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
  const nodes = [];
  let n = walker.nextNode();
  while (n) {
    nodes.push(n);
    n = walker.nextNode();
  }
  for (const tn of nodes) {
    let t = tn.nodeValue || "";
    if (!t.trim()) continue;
    t = t.replace(/[（(]\s*(?:獨贏|位置|W|P)[^)）]*\$\d+[^)）]*[)）]/g, "");
    t = t.replace(/[（(]\s*Top-1\s*[・·]?\s*純位置?\$?\d+P?\s*[)）]/g, "");
    t = t.replace(/[・·]?\s*\$10W\s*\+\s*\$30P/g, "");
    t = t.replace(/[・·]?\s*純位置?\s*\$?\d+P?/g, "");
    t = t.replace(/[・·]?\s*\$40W(?:\s*轉?純獨贏)?/g, "");
    if (/建議注碼[：:]\s*\$\d+/.test(t)) {
      const m = t.match(/建議注碼[：:]\s*\$(\d+)/);
      const amt = m ? Number(m[1]) : 0;
      t = t.replace(/建議注碼[：:]\s*\$\d+\s*[WP]?/g, amt > 0 ? "焦點馬訊號：達標（僅作配腳／馬膽參考）" : "焦點馬訊號：無");
    }
    t = t.replace(/本場觀望\s*[（(]\s*\$0\s*[)）]/g, "焦點馬訊號：無");
    t = t.replace(/(?:精選|建議)出手(?:\s*\$\d+\s*[WP]?)?/g, "焦點馬訊號：達標（僅作配腳／馬膽參考）");
    t = t.replace(/觀望\s*\$0/g, "焦點馬訊號：無");
    t = t.replace(/[（(]\s*[)）]/g, "").replace(/[ \t]{2,}/g, " ");
    if (t !== tn.nodeValue) tn.nodeValue = t;
  }
  return isHit;
}

function stripSingleHorseStakeLabels(rootEl, { isOverview = false } = {}) {
  if (!rootEl) return;

  if (isOverview) {
    const skipSelector = ".focus-qin-chip, .qin-sub-chip, .qin-sub-tags, .qin-ref-bar, .mode-b-card, .r0-fold-modeb";
    const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const p = node.parentElement;
        if (!p || p.closest(skipSelector)) return NodeFilter.FILTER_REJECT;
        const txt = node.nodeValue || "";
        if (txt.includes("連贏") || txt.includes("位置Q")) {
          return txt.includes("精選低頻紀律") ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
        }
        if (/10W|30P|40P|40W|純位|獨贏|位置|\$\d+|建議注碼|建議出手|精選出手|觀望|精選低頻紀律/.test(txt)) {
          return NodeFilter.FILTER_ACCEPT;
        }
        return NodeFilter.FILTER_REJECT;
      },
    });
    const nodes = [];
    let n = walker.nextNode();
    while (n) {
      nodes.push(n);
      n = walker.nextNode();
    }
    for (const tn of nodes) {
      const nextVal = _cleanOverviewStakeText(tn.nodeValue);
      if (nextVal !== tn.nodeValue) tn.nodeValue = nextVal;
    }
    return;
  }

  // 單場 #reviewSection：依卡片職責精準處理（不動連贏 / 位置Q 建議注碼）
  // 1) 右上角紀律提示文字
  const headerWalker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
  let hn = headerWalker.nextNode();
  while (hn) {
    if ((hn.nodeValue || "").includes("精選低頻紀律")) {
      hn.nodeValue = "單馬僅作焦點馬訊號參考，實戰注碼以連贏／位置Q 為準";
    }
    hn = headerWalker.nextNode();
  }

  // 2) 找出 3 張單馬卡與 2 張複式卡（取最內層符合單一標題之卡片節點）
  const allCandidates = Array.from(rootEl.querySelectorAll("article, section, div")).filter((el) => {
    const childSingle = Array.from(el.children).some((c) => _isSingleHorseCard(c));
    return _isSingleHorseCard(el) && !childSingle;
  });

  // 僅針對包含「模型首選」「正值博率」「半冷高值博」之一且不混含另一張的葉卡片
  const singleCards = allCandidates.filter((el) => {
    const t = el.textContent || "";
    const hits =
      (t.includes("模型首選") ? 1 : 0) +
      (t.includes("正值博率") ? 1 : 0) +
      (t.includes("半冷高值博") ? 1 : 0);
    return hits === 1;
  });

  let focusHitCnt = 0;
  for (const card of singleCards) {
    if (_stripSingleHorseCardStakes(card)) focusHitCnt += 1;
  }

  // 統計 2 張複式卡（連贏 / 位置Q）擬投場數（保留其原本「建議注碼：$XX / $0（觀察）」不動）
  const exoticCards = Array.from(rootEl.querySelectorAll("article, section, div")).filter((el) => {
    const childExotic = Array.from(el.children).some((c) => _isExoticRefCard(c));
    if (!_isExoticRefCard(el) || childExotic) return false;
    const t = el.textContent || "";
    const hits = (t.includes("連贏") ? 1 : 0) + (t.includes("位置Q") ? 1 : 0);
    return hits === 1 && t.includes("建議注碼");
  });
  let exoticBetCnt = 0;
  for (const ec of exoticCards) {
    const m = (ec.textContent || "").match(/建議注碼[：:]\s*\$(\d+)/);
    if (m && Number(m[1]) > 0) exoticBetCnt += 1;
  }

  // 3) 清理「本日已完賽累計覆盤」上方 3 列單馬統計（不動連贏 / 位置Q 列）
  rootEl.querySelectorAll(".day-summary-bar > div, .day-summary-bar > p").forEach((row) => {
    const t = row.textContent || "";
    if (t.includes("連贏") || t.includes("位置Q")) return;
    if (t.includes("模型首選") || t.includes("正值博") || t.includes("半冷")) {
      let cleaned = t
        .replace(/[（(]\s*Top-1\s*[・·]?\s*純位置?\$?\d+P?\s*[)）]/g, "")
        .replace(/\s*純位置?\s*\$?\d+P?/g, "")
        .replace(/\s*[・·|｜]\s*(?:總?投入|總?派彩|淨盈虧|ROI)[^|｜\n]*/g, "")
        .replace(/\s*投入\s*\$[\d,.]+[^（(\n]*(?:[（(][^）)]*[）)])?/g, "")
        .replace(/出手\s*(\d+\s*\/\s*\d+\s*場)/g, "焦點訊號 $1")
        .replace(/[（(]\s*[)）]/g, "")
        .replace(/[ \t]{2,}/g, " ")
        .trim();
      row.textContent = cleaned;
    }
  });

  // 4) 修正摺疊列右側統計文案：「本場擬投 X / 5 項策略」 -> 「焦點馬訊號 X / 3 · 複式擬投 Y / 2」
  const summaryWalker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
  let sn = summaryWalker.nextNode();
  while (sn) {
    const t = sn.nodeValue || "";
    if (/本場擬投\s*\d+\s*\/\s*5\s*項策略/.test(t)) {
      sn.nodeValue = t.replace(
        /本場擬投\s*\d+\s*\/\s*5\s*項策略/g,
        `焦點馬訊號 ${focusHitCnt} / 3 · 複式擬投 ${exoticBetCnt} / 2`
      );
    }
    sn = summaryWalker.nextNode();
  }
}

function getHorseInfoMap(race) {
  const map = new Map();
  for (const h of race?.horses || []) {
    const sno = Number(h?.saddle_no);
    if (Number.isFinite(sno) && sno > 0) {
      const name = String(h?.horse_name || "").trim();
      const winOdd = typeof h?.win_odds === "number" && Number.isFinite(h.win_odds)
        ? h.win_odds
        : null;
      map.set(sno, { name, winOdd });
    }
  }
  return map;
}

function formatPairWithNamesAndOdds(race, pairArr, fallbackPairStr = "") {
  const infoMap = getHorseInfoMap(race);
  if (Array.isArray(pairArr) && pairArr.length >= 2) {
    return pairArr
      .slice(0, 2)
      .map((n) => {
        const sno = Number(n);
        const info = infoMap.get(sno);
        const label = info?.name && info.name !== `#${sno}` ? `#${sno} ${info.name}` : `#${sno}`;
        return info?.winOdd ? `${label} (${info.winOdd.toFixed(1)}倍)` : label;
      })
      .join(" × ");
  }
  return fallbackPairStr || "--";
}

function formatQinOddsText(val) {
  return typeof val === "number" && Number.isFinite(val) && val > 0 ? `${val.toFixed(1)} 倍` : "--";
}

function buildModeBCombosTableHtml(race, mb) {
  const combos = Array.isArray(mb?.combos) ? mb.combos : [];
  if (combos.length === 0) return "";
  const isMissingBlocked = mb?.status === "SKIP_MISSING_FORM";
  const top3 = race?.actual_result?.top3 || [];
  const top2Set =
    Boolean(race?.is_finished || isValidRaceResult(race)) && top3.length >= 2
      ? new Set(top3.slice(0, 2).map((x) => Number(x.saddle_no)))
      : null;

  const rows = combos
    .map((c) => {
      const pairTxt = formatPairWithNamesAndOdds(race, c.pair, "");
      const qinTxt = formatQinOddsText(c.qin_odds);
      const pmVal = typeof c.p_model === "number" ? c.p_model : null;
      const pqVal = typeof c.p_mkt === "number" ? c.p_mkt : null;
      const evVal = typeof c.ev_ratio === "number" ? c.ev_ratio : null;
      const pmTxt = pmVal !== null ? `${(pmVal * 100).toFixed(1)}%` : "--";
      const pqTxt = pqVal !== null ? `${(pqVal * 100).toFixed(1)}%` : "--";
      const evTxt = evVal !== null ? `${evVal.toFixed(2)}x` : "--";

      const isWinnerCombo =
        Boolean(top2Set) &&
        Array.isArray(c.pair) &&
        c.pair.length >= 2 &&
        top2Set.has(Number(c.pair[0])) &&
        top2Set.has(Number(c.pair[1]));

      let statusBadge = `<span class="mb-status-pill is-muted">值博不足</span>`;
      let rowClass = "";
      if (isMissingBlocked) {
        statusBadge = `<span class="mb-status-pill is-muted">缺往績跳過</span>`;
      } else if (c.is_pick) {
        statusBadge = `<span class="mb-status-pill is-pick">推薦投注</span>`;
        rowClass = "is-pick-row";
      } else if (c.qualified) {
        statusBadge = `<span class="mb-status-pill is-qual">達標次選</span>`;
      } else if (pmVal !== null && pmVal < 0.06) {
        statusBadge = `<span class="mb-status-pill is-muted">勝率不足</span>`;
      }
      if (isWinnerCombo) {
        statusBadge += `<span class="mb-status-pill is-winner-combo">🏆 跑出</span>`;
        if (!rowClass) rowClass = "is-winner-row";
      }

      return `
        <tr class="${rowClass}">
          <td class="num" style="font-weight:600;color:#0f172a;">${pairTxt}</td>
          <td class="num" style="font-weight:700;color:#003366;">${qinTxt}</td>
          <td class="num">${pmTxt}</td>
          <td class="num" style="color:#475569;">${pqTxt}</td>
          <td class="num" style="font-weight:700;">${evTxt}</td>
          <td>${statusBadge}</td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="mb-combos-wrap">
      <div class="mb-combos-title">前 4 名候選馬 6 組連贏明細（依值博倍數排序）</div>
      <div class="r0-modeb-table-wrap">
        <table class="r0-modeb-table mb-combos-table">
          <thead>
            <tr>
              <th>連贏組合</th>
              <th>連贏倍率</th>
              <th>模型勝率</th>
              <th>市場代理</th>
              <th>值博倍數</th>
              <th>狀態</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function buildModeBDailySummaryHtml(dataset) {
  const races = dataset?.races || [];
  let settledBets = 0;
  let hits = 0;
  let totalStake = 0;
  let totalPayout = 0;

  for (const r of races) {
    const mb = r?.mode_b;
    if (mb && mb.settled && mb.status === "BET") {
      settledBets += 1;
      totalStake += Number(mb.stake || 10);
      totalPayout += Number(mb.payout || 0);
      if (mb.hit) hits += 1;
    }
  }

  const s = dataset?.mode_b_daily_summary;
  if (settledBets === 0 && s && Number(s.settled_bets) > 0) {
    settledBets = Number(s.settled_bets);
    hits = Number(s.hits || 0);
    totalStake = Number(s.total_stake || 0);
    totalPayout = Number(s.total_payout || 0);
  }
  if (settledBets === 0) return "";

  const winRate = ((hits / settledBets) * 100).toFixed(1);
  const netPl = totalPayout - totalStake;
  const roiPct = totalStake > 0 ? ((netPl / totalStake) * 100).toFixed(1) : "0.0";
  const netSign = netPl >= 0 ? "+" : "-";
  const roiSign = Number(roiPct) >= 0 ? "+" : "";
  const plColor = netPl >= 0 ? "#15803d" : "#b91c1c";

  return `
    <div class="mb-daily-summary-bar num">
      <span><strong>模式 B 每日總結：</strong>出手 ${settledBets} 場 · 命中 ${hits} 場（勝率 ${winRate}%）· 總投入 $${totalStake.toFixed(0)} · 總派彩 $${totalPayout.toFixed(1)}</span>
      <span style="font-weight:800;color:${plColor};">淨盈虧 ${netSign}$${Math.abs(netPl).toFixed(1)}（當日 ROI ${roiSign}${roiPct}%）</span>
    </div>
  `;
}

function buildModeBSettlePillHtml(mb) {
  if (!mb || !mb.settled || mb.status !== "BET") return "";
  if (mb.hit) {
    const pay = Number(mb.payout || 0).toFixed(1);
    const net = Number(mb.net_pl || 0).toFixed(1);
    return `<span class="mb-settle-pill is-hit num">✅ 命中（派 $${pay} · 淨 +$${net}）</span>`;
  }
  const stk = Number(mb.stake || 10).toFixed(0);
  return `<span class="mb-settle-pill is-miss num">❌ 未中（-$${stk}）</span>`;
}

function wrapR0WithDualCollapsibles(r0El) {
  if (!r0El || !state.dataset) return;
  const races = [...(state.dataset.races || [])].sort((a, b) => Number(a.race_no) - Number(b.race_no));
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;

  // 在原 Mode A 內容中，針對缺往績 >= 25% 場次補上警示標籤，並統計精選數與標記位置Q精選
  const qinBetRaces = new Set();
  const modeARaceByNo = new Map(races.map((r) => [Number(r.race_no), r]));
  r0El.querySelectorAll(".focus-qin-chip, .qin-sub-chip").forEach((chip) => {
    const txt = chip.textContent || "";
    if (txt.includes("位置Q精選") && !txt.includes("觀察") && !txt.includes("$0")) {
      chip.classList.add("is-qpl-pick");
    }
  });
  r0El.querySelectorAll(".focus-qin-chip.qin-priority").forEach((chip) => {
    const row = chip.closest("tr");
    const m = (row?.textContent || "").match(/R(\d+)/i);
    if (m) qinBetRaces.add(Number(m[1]));
  });
  const modeABetCount = getUnlockedBettableRaceNos().size;
  const modeAQinCount = qinBetRaces.size;

  r0El.querySelectorAll("tr").forEach((tr) => {
    const m = (tr.querySelector("td")?.textContent || "").match(/\bR?(\d{1,2})\b/);
    if (!m) return;
    const r = modeARaceByNo.get(Number(m[1]));
    if (!r) return;
    const pct = computeMissingFormPct(r);
    if ((r.missing_form_warning || pct >= 0.25) && !tr.querySelector(".tag-missing-form")) {
      const td = tr.querySelector("td");
      if (td) {
        const tag = document.createElement("span");
        tag.className = "tag tag-missing-form";
        tag.style.marginLeft = "6px";
        tag.style.fontSize = "10.5px";
        tag.textContent = `⚠️ 缺往績 ${Math.round(pct * 100)}%`;
        td.appendChild(tag);
      }
    }
  });

  // 摺疊區 1：將原 Mode A 節點搬移入 <details open>（保留所有既有事件監聽）
  const detailsA = document.createElement("details");
  detailsA.open = true;
  detailsA.className = "r0-fold-card r0-fold-modea";
  const summaryA = document.createElement("summary");
  summaryA.className = "r0-fold-summary";
  summaryA.innerHTML = `
    <span class="r0-fold-title">模式 A：主力穩健（S0_Baseline）全場焦點</span>
    <span class="r0-fold-stats num">建議出手 ${modeABetCount} 場 · 連贏/位置Q精選 ${modeAQinCount} 場</span>
  `;
  const bodyA = document.createElement("div");
  bodyA.className = "r0-fold-body";
  while (r0El.firstChild) {
    bodyA.appendChild(r0El.firstChild);
  }
  detailsA.appendChild(summaryA);
  detailsA.appendChild(bodyA);
  stripSingleHorseStakeLabels(bodyA, { isOverview: true });

  // 摺疊區 2：模式 B 全場 R1–R9 逐場清單
  let betCnt = 0;
  let skipCnt = 0;
  const rowsHtml = races
    .map((r) => {
      const rno = Number(r.race_no);
      const locked = rno > maxAllowed;
      const mb = r.mode_b || null;
      const distTxt = r.distance_m ? `${r.distance_m}m` : "";
      const metaParts = [r.race_class, r.surface, distTxt].filter(Boolean).join(" · ");
      const pct = computeMissingFormPct(r);
      const warnTag =
        r.missing_form_warning || pct >= 0.25
          ? ` <span class="tag tag-missing-form" style="font-size:10.5px;">⚠️ 缺往績 ${Math.round(pct * 100)}%</span>`
          : "";

      let resultHtml = r.is_finished
        ? `<span class="r0-modeb-skip">已完賽（無快照）</span>`
        : `<span class="r0-modeb-pending">待雲端輪詢（距開跑前自動更新）</span>`;
      if (mb && mb.status === "BET") {
        betCnt += 1;
        const pairTxt = formatPairWithNames(r, mb.pick, mb.pair);
        const qinTxt = formatQinOddsText(mb.qin_odds);
        const pmPct = typeof mb.p_model === "number" ? `${(mb.p_model * 100).toFixed(1)}%` : "--";
        const pqPct = typeof mb.p_mkt === "number" ? `${(mb.p_mkt * 100).toFixed(1)}%` : "--";
        const evTxt = typeof mb.ev_ratio === "number" ? `${mb.ev_ratio.toFixed(2)}x` : "--";
        const settleHtml = buildModeBSettlePillHtml(mb);
        resultHtml = `
          <span class="r0-modeb-bet-pill num">推薦連贏：${pairTxt}</span>
          ${settleHtml}
          <span class="r0-modeb-metrics num">
            <span>連贏倍率 <strong>${qinTxt}</strong> · 模型勝率 <strong>${pmPct}</strong> · 市場代理 ${pqPct} · 值博倍數 <strong>${evTxt}</strong></span>
          </span>
        `;
      } else if (mb && mb.status === "SKIP_MISSING_FORM") {
        skipCnt += 1;
        resultHtml = `<span class="r0-modeb-skip">跳過：缺往績 ≥25%</span>`;
      } else if (mb && mb.status === "SKIP_NO_VALUE") {
        skipCnt += 1;
        resultHtml = `<span class="r0-modeb-skip">觀望：無達標中冷</span>`;
      }

      return `
        <tr class="r0-modeb-row ${locked ? "is-locked" : ""}" data-jump-race="${rno}">
          <td class="r0-modeb-race-no num">R${rno}${locked ? " 🔒" : ""}</td>
          <td>
            <div style="font-weight:600;color:#0f172a;">${r.race_name || `第 ${rno} 場`}${warnTag}</div>
            <div class="r0-modeb-race-meta">${metaParts || "--"}</div>
          </td>
          <td class="num" style="white-space:nowrap;color:#334155;">${formatModeBPostTime(r)}</td>
          <td>${resultHtml}</td>
        </tr>
      `;
    })
    .join("");

  const detailsB = document.createElement("details");
  detailsB.open = true;
  detailsB.className = "r0-fold-card r0-fold-modeb";
  detailsB.innerHTML = `
    <summary class="r0-fold-summary">
      <span class="r0-fold-title">模式 B：中冷連贏（Slim3）全場總覽</span>
      <span class="r0-fold-stats num">推薦投注 ${betCnt} 場 · 跳過 ${skipCnt} 場 · 位置Q關閉</span>
    </summary>
    <div class="r0-fold-body">
      ${buildModeBDailySummaryHtml(state.dataset)}
      <div class="r0-modeb-table-wrap">
        <table class="r0-modeb-table">
          <thead>
            <tr>
              <th>場次</th>
              <th>賽事名稱・班次途程</th>
              <th>開跑時間</th>
              <th>模式 B 連贏推薦結果</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>
  `;

  detailsB.querySelectorAll("tr.r0-modeb-row[data-jump-race]").forEach((row) => {
    row.addEventListener("click", () => {
      const targetNo = Number(row.getAttribute("data-jump-race"));
      if (!Number.isFinite(targetNo) || targetNo <= 0) return;
      if (targetNo > maxAllowed) {
        showBanner("權限僅開放頭兩場查看，請點擊右上角「切換／登入帳號」登入解鎖全部場次。", "info");
        return;
      }
      state.currentRaceNo = targetNo;
      state.goingOverride = null;
      state.selectedSaddles.clear();
      state.expandedSaddles.clear();
      resetSectionDefaults();
      showBanner("");
      renderRaceTabs();
      renderAllForCurrentRace();
    });
  });

  r0El.appendChild(detailsA);
  r0El.appendChild(detailsB);
}

function _evaluateModeAQinRace(race) {
  const horses = (race?.horses || []).filter((h) => !h.scratched);
  const valid = horses.filter((h) => typeof h.win_odds === "number" && h.win_odds > 1.0);
  if (valid.length < 2) return { bettable: false, hit: false, stake: 0, payout: 0 };

  const minOdd = Math.min(...valid.map((h) => Number(h.win_odds)));
  const invSum = valid.reduce((acc, h) => acc + 1.0 / Number(h.win_odds), 0);
  const scored = valid
    .map((h) => {
      const qi = (1.0 / Number(h.win_odds)) / invSum;
      const sc = 1.075 * Math.log(qi) + 0.03 * Number(h.ortho_score || 0);
      return { sno: Number(h.saddle_no), odd: Number(h.win_odds), sc };
    })
    .sort((a, b) => (b.sc - a.sc) || (a.odd - b.odd) || (a.sno - b.sno));

  const pair = [scored[0].sno, scored[1].sno].sort((a, b) => a - b);
  const cls = String(race?.race_class || "");
  const n = horses.length;
  const chaosSkip = minOdd > 4.5;
  const class12 = new Set(["第一班", "第二班", "一級賽", "二級賽", "三級賽", "表列賽", "新馬賽"]);
  const qinCore = class12.has(cls) || cls === "第五班" || (n >= 7 && n <= 10);
  if (chaosSkip || !qinCore) return { bettable: false, pair, hit: false, stake: 0, payout: 0 };

  const top3 = race?.actual_result?.top3 || [];
  if (top3.length < 2) return { bettable: true, pair, hit: false, stake: 10, payout: 0 };
  const top2Set = new Set(top3.slice(0, 2).map((x) => Number(x.saddle_no)));
  const hit = top2Set.size === 2 && top2Set.has(pair[0]) && top2Set.has(pair[1]);

  let payout = 0;
  if (hit) {
    const qinDiv = race?.actual_result?.dividends?.quinella;
    if (qinDiv && typeof qinDiv.payout_per_10 === "number") {
      payout = Number(qinDiv.payout_per_10);
    } else if (Array.isArray(qinDiv)) {
      const m = qinDiv.find((x) => {
        const ps = String(x.combination || "").replace(",", "-").split("-").map((s) => Number(s.trim())).filter(Boolean);
        return ps.length === 2 && ps.includes(pair[0]) && ps.includes(pair[1]);
      });
      if (m && typeof m.payout_per_10 === "number") payout = Number(m.payout_per_10);
    }
  }
  return { bettable: true, pair, hit, stake: 10, payout };
}

function buildModeBCumulativeReviewHtml(dataset) {
  const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
  const finishedRaces = (dataset?.races || []).filter(
    (r) => Number(r.race_no) <= maxAllowed && (r.is_finished || isValidRaceResult(r))
  );
  if (finishedRaces.length === 0) return "";

  const totalFin = finishedRaces.length;
  let bBets = 0;
  let bHits = 0;
  let bSkips = 0;
  let bStake = 0;
  let bPay = 0;

  let abBets = 0;
  let abHits = 0;
  let abStake = 0;
  let abPay = 0;

  for (const r of finishedRaces) {
    const mb = r.mode_b || null;
    if (mb && mb.status === "BET") {
      bBets += 1;
      const stk = Number(mb.stake || 10);
      const pay = Number(mb.payout || 0);
      bStake += stk;
      bPay += pay;
      if (mb.hit) bHits += 1;
    } else if (mb) {
      bSkips += 1;
    }

    // 雙 AI 連贏聯動（A 優先・無 A 補 B）
    const aRes = _evaluateModeAQinRace(r);
    if (aRes.bettable) {
      abBets += 1;
      abStake += aRes.stake;
      abPay += aRes.payout;
      if (aRes.hit) abHits += 1;
    } else if (mb && mb.status === "BET") {
      abBets += 1;
      abStake += Number(mb.stake || 10);
      abPay += Number(mb.payout || 0);
      if (mb.hit) abHits += 1;
    }
  }

  // 若單場缺結算欄位，回退讀取頂層 mode_b_daily_summary
  const ds = dataset?.mode_b_daily_summary;
  if (bBets === 0 && ds && Number(ds.settled_bets) > 0) {
    bBets = Number(ds.settled_bets);
    bHits = Number(ds.hits || 0);
    bSkips = Number(ds.skip_missing_form || 0) + Number(ds.skip_no_value || 0);
    bStake = Number(ds.total_stake || 0);
    bPay = Number(ds.total_payout || 0);
  }

  const fmtRow = (label, bets, hits, skipTxt, stake, pay) => {
    const wr = bets > 0 ? ((hits / bets) * 100).toFixed(1) : "0.0";
    const net = pay - stake;
    const roi = stake > 0 ? ((net / stake) * 100).toFixed(1) : "0.0";
    const netSign = net >= 0 ? "+" : "-";
    const roiSign = Number(roi) >= 0 ? "+" : "";
    const cls = net >= 0 ? "mb-pl-pos" : "mb-pl-neg";
    return `
      <div class="mb-cum-row num">
        <span class="mb-cum-row-label">${label}</span>
        <span>出手 ${bets}/${totalFin} 場（命中 ${hits} 場，命中率 ${wr}%${skipTxt}）</span>
        <span>總投入 $${stake.toFixed(0)}</span>
        <span>總派彩 $${pay.toFixed(1)}</span>
        <span class="${cls}">淨盈虧 ${netSign}$${Math.abs(net).toFixed(1)}（ROI ${roiSign}${roi}%）</span>
      </div>
    `;
  };

  return `
    <div class="mb-cum-review-card">
      <div class="mb-cum-review-head">
        <span class="mb-cum-review-title">本日已完賽累計覆盤（第 1–${totalFin} 場）</span>
      </div>
      <div class="day-summary-bar" style="margin-top:0;">
        ${fmtRow("中冷連贏（Slim3）", bBets, bHits, ` · 跳過 ${bSkips} 場`, bStake, bPay)}
        ${fmtRow("雙 AI 連贏聯動（A 優先・無 A 補 B）", abBets, abHits, "", abStake, abPay)}
      </div>
    </div>
  `;
}

function buildModeBOfficialPodiumHtml(race, reviewEl) {
  const existingPodium = reviewEl ? reviewEl.querySelector(".podium-grid") : null;
  let podiumHtml = "";
  if (existingPodium) {
    podiumHtml = existingPodium.outerHTML;
  } else {
    const top3 = race?.actual_result?.top3 || [];
    const rankLabels = ["冠軍", "亞軍", "季軍"];
    const cards = top3.slice(0, 3).map((item, idx) => {
      const sno = Number(item.saddle_no);
      const cls = `podium-item podium-r${idx + 1}`;
      return `
        <div class="${cls}">
          <span class="podium-rank">${rankLabels[idx] || `第${idx + 1}名`}</span>
          <div>
            <div class="podium-horse"><strong>#${sno} ${item.horse_name || ""}</strong></div>
            <div class="podium-sub">${item.jockey || ""} · ${item.finish_time || ""}</div>
          </div>
        </div>
      `;
    });
    podiumHtml = `<div class="podium-grid">${cards.join("")}</div>`;
  }

  const top3 = race?.actual_result?.top3 || [];
  let qinLine = "";
  if (top3.length >= 2) {
    const s1 = Number(top3[0].saddle_no);
    const s2 = Number(top3[1].saddle_no);
    const qinDiv = race?.actual_result?.dividends?.quinella;
    let qinPayTxt = "";
    if (qinDiv && typeof qinDiv.payout_per_10 === "number") {
      qinPayTxt = ` · 派彩 $${Number(qinDiv.payout_per_10).toFixed(1)}`;
    } else if (Array.isArray(qinDiv) && qinDiv[0] && typeof qinDiv[0].payout_per_10 === "number") {
      qinPayTxt = ` · 派彩 $${Number(qinDiv[0].payout_per_10).toFixed(1)}`;
    }
    const pairSaddles = [s1, s2].sort((a, b) => a - b);
    qinLine = `<div class="mb-official-qin-line num">官方連贏賽果：#${pairSaddles[0]} × #${pairSaddles[1]}${qinPayTxt}</div>`;
  }
  return podiumHtml + qinLine;
}

function syncAiModeWeightVisibility() {
  const isModeB = state.aiMode === "B";
  const modeACtrl = document.getElementById("modeAControlsGroup");
  const weightsBar = document.getElementById("presetWeightsBar");
  const modeBPill = document.getElementById("modeBFixedPill");
  if (modeACtrl) modeACtrl.classList.toggle("hidden", isModeB);
  if (weightsBar) weightsBar.classList.toggle("hidden", isModeB);
  if (modeBPill) modeBPill.classList.toggle("hidden", !isModeB);

  const weightsPanel = document.getElementById("weightsPanel");
  if (weightsPanel) {
    weightsPanel.querySelectorAll(".preset-panel-top > *:not(.ai-mode-wrap):not(#modeBFixedPill):not(#modeAControlsGroup)").forEach((el) => {
      el.classList.toggle("hidden", isModeB);
    });
  }
}

function renderAiModeAndMissingForm(race) {
  syncAiModeWeightVisibility();
  const switchEl = document.getElementById("aiModeSwitch");
  if (switchEl) {
    switchEl.querySelectorAll("button[data-ai-mode]").forEach((btn) => {
      const active = btn.getAttribute("data-ai-mode") === state.aiMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
  }

  const missingPct = computeMissingFormPct(race);
  const pctText = `${Math.round(missingPct * 100)}%`;
  const showWarn = Boolean(race?.missing_form_warning || missingPct >= 0.25);

  const badgeEl = document.getElementById("raceMissingFormBadge");
  if (badgeEl) {
    if (showWarn) {
      badgeEl.textContent = `⚠️ 外隊/新馬缺往績（${pctText}）`;
      badgeEl.classList.remove("hidden");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.add("hidden");
    }
  }

  const reviewEl = document.getElementById("reviewSection");
  const modeBEl = document.getElementById("modeBPanel");

  if (state.aiMode === "B") {
    if (reviewEl) reviewEl.classList.add("hidden");
    if (modeBEl) {
      modeBEl.classList.remove("hidden");
      const mb = race?.mode_b || null;
      const warnTag = showWarn
        ? `<span class="tag tag-missing-form">⚠️ 外隊/新馬缺往績（${pctText}）</span>`
        : "";
      const raceLabel = `第 ${race.race_no} 場${race.race_name ? ` - ${race.race_name}` : ""}`;
      const raceFin = Boolean(race?.is_finished || isValidRaceResult(race));
      let bodyHtml = raceFin
        ? `<div class="mode-b-skip-box">本場已完賽（無模式 B 記錄）</div>`
        : `<div class="mode-b-skip-box">尚未收到本場模式 B 即時計算結果，等待雲端串流更新…</div>`;
      if (mb && mb.status === "BET") {
        const pairTxt = formatPairWithNamesAndOdds(race, mb.pick, mb.pair);
        const qinTxt = formatQinOddsText(mb.qin_odds);
        const pmPct = typeof mb.p_model === "number" ? `${(mb.p_model * 100).toFixed(1)}%` : "--";
        const pqPct = typeof mb.p_mkt === "number" ? `${(mb.p_mkt * 100).toFixed(1)}%` : "--";
        const evTxt = typeof mb.ev_ratio === "number" ? `${mb.ev_ratio.toFixed(2)}x` : "--";
        const settleHtml = buildModeBSettlePillHtml(mb);
        const stakeVal = Number(mb.stake || 10);
        const payVal = Number(mb.payout || 0);
        const netVal = Number(mb.net_pl ?? (payVal - stakeVal));
        const roiTxt = stakeVal > 0 ? `${netVal >= 0 ? "+" : ""}${((netVal / stakeVal) * 100).toFixed(1)}%` : "0.0%";
        const netCls = netVal >= 0 ? "mb-pl-pos" : "mb-pl-neg";
        const postRaceLedgerHtml = raceFin && mb.settled
          ? `<div class="mode-b-sub num">結算明細：投入 $${stakeVal.toFixed(0)} · 派彩 $${payVal.toFixed(1)} · <span class="${netCls}">淨盈虧 ${netVal >= 0 ? "+" : "-"}$${Math.abs(netVal).toFixed(1)}（ROI ${roiTxt}）</span></div>`
          : "";
        const infoMap = getHorseInfoMap(race);
        const top4Txt = Array.isArray(mb.top4) && mb.top4.length > 0
          ? mb.top4.map((n) => {
              const info = infoMap.get(Number(n));
              const nm = info?.name && info.name !== `#${n}` ? `#${n} ${info.name}` : `#${n}`;
              return info?.winOdd ? `${nm} (${info.winOdd.toFixed(1)}倍)` : nm;
            }).join(" / ")
          : "--";
        bodyHtml = `
          <div class="mode-b-bet-box">
            <div class="mode-b-pair num">連贏推薦：${pairTxt} ${settleHtml}</div>
            <div class="mode-b-metrics num">
              <span><strong>連贏倍率：</strong>${qinTxt}</span>
              <span><strong>模型勝率：</strong>${pmPct}</span>
              <span><strong>市場代理：</strong>${pqPct}</span>
              <span><strong>值博倍數：</strong>${evTxt}</span>
            </div>
          </div>
          ${postRaceLedgerHtml}
          <div class="mode-b-sub num">模型前 4 名候選馬：${top4Txt}・條件：缺往績 &lt; 25% · 模型勝率 ≥ 6% · 值博倍數 ≥ 1.10</div>
          ${buildModeBCombosTableHtml(race, mb)}
        `;
      } else if (mb && mb.status === "SKIP_MISSING_FORM") {
        const postRaceLedgerHtml = raceFin ? `<div class="mode-b-sub num">結算明細：投入 $0 · 派彩 $0.0 · 淨盈虧 $0.0</div>` : "";
        bodyHtml = `
          <div class="mode-b-skip-box is-missing">⏭️ 本場跳過：${mb.reason || "缺往績馬匹 ≥ 25%，自動跳過"}</div>
          ${postRaceLedgerHtml}
          ${buildModeBCombosTableHtml(race, mb)}
        `;
      } else if (mb && mb.status === "SKIP_NO_VALUE") {
        const top4Txt = Array.isArray(mb.top4) && mb.top4.length > 0 ? `（模型前 4：${mb.top4.map((n) => `#${n}`).join(" / ")}）` : "";
        const postRaceLedgerHtml = raceFin ? `<div class="mode-b-sub num">結算明細：投入 $0 · 派彩 $0.0 · 淨盈虧 $0.0</div>` : "";
        bodyHtml = `
          <div class="mode-b-skip-box">⏭️ 本場觀望：${mb.reason || "無達標中冷連贏（需 P≥6% 且 EV≥1.10）"}${top4Txt}</div>
          ${postRaceLedgerHtml}
          ${buildModeBCombosTableHtml(race, mb)}
        `;
      }

      if (raceFin) {
        const expanded = Boolean(state.sectionsExpanded.review);
        const statusSummaryTxt =
          mb?.status === "BET"
            ? (mb.hit ? "命中" : "未中")
            : (mb ? "跳過" : "無記錄");
        modeBEl.classList.add("collapsible-card", "review-section");
        modeBEl.classList.toggle("is-expanded", expanded);
        modeBEl.style.padding = "0";
        modeBEl.innerHTML = `
          <button
            type="button"
            class="section-toggle-bar section-toggle-bar-flush"
            id="modeBReviewToggleBtn"
            aria-expanded="${expanded ? "true" : "false"}"
          >
            <span class="section-toggle-left">
              <span class="section-toggle-caret" aria-hidden="true">${expanded ? "▾" : "▸"}</span>
              <span class="section-toggle-label">${expanded ? "收摺賽後覆盤與策略回顧" : "展開賽後覆盤與策略回顧"}</span>
            </span>
            <span class="section-inline-summary num">已完賽 | 第 ${race.race_no} 場 · 模式 B（${statusSummaryTxt}）</span>
          </button>
          <div class="collapsible-section-body collapsible-card-body ${expanded ? "" : "hidden"}">
            <div class="review-header" style="margin-bottom:10px;">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span class="tag badge-finished">已完賽</span>
                <h3 class="mode-b-title" style="margin:0;">賽後覆盤與策略回顧（第 ${race.race_no} 場 · 模式 B 中冷連贏）</h3>
                ${warnTag}
              </div>
              <span class="mode-b-note">模式 B 專攻連贏，位置Q關閉</span>
            </div>
            ${buildModeBOfficialPodiumHtml(race, reviewEl)}
            <div style="margin-top:12px;">${bodyHtml}</div>
            ${buildModeBCumulativeReviewHtml(state.dataset)}
          </div>
        `;
        const tBtn = document.getElementById("modeBReviewToggleBtn");
        if (tBtn) {
          tBtn.addEventListener("click", () => {
            state.sectionsExpanded.review = !state.sectionsExpanded.review;
            renderAllForCurrentRace();
          });
        }
      } else {
        modeBEl.classList.remove("collapsible-card", "review-section", "is-expanded");
        modeBEl.style.padding = "";
        modeBEl.innerHTML = `
          <div class="mode-b-header">
            <h3 class="mode-b-title">${raceLabel}｜模式 B 中冷連贏（Slim3）</h3>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
              ${warnTag}
              <span class="mode-b-note">模式 B 專攻連贏，位置Q關閉</span>
            </div>
          </div>
          ${bodyHtml}
          ${buildModeBCumulativeReviewHtml(state.dataset)}
        `;
      }
    }
  } else {
    if (modeBEl) {
      modeBEl.classList.add("hidden");
      modeBEl.innerHTML = "";
    }
    if (reviewEl) {
      reviewEl.classList.remove("hidden");
      reviewEl.querySelectorAll(".focus-qin-chip, .qin-sub-chip").forEach((chip) => {
        const txt = chip.textContent || "";
        if (txt.includes("位置Q精選") && !txt.includes("觀察") && !txt.includes("$0")) {
          chip.classList.add("is-qpl-pick");
        }
      });
      const oldWarn = reviewEl.querySelector(".mode-a-missing-warn");
      if (oldWarn) oldWarn.remove();
      if (showWarn) {
        const warnDiv = document.createElement("div");
        warnDiv.className = "mode-a-missing-warn";
        warnDiv.textContent = `⚠️ 外隊/新馬缺往績（${pctText}）：本場較多馬匹欠缺近仗往績，僅作警示提示，不阻斷模式 A 推薦。`;
        reviewEl.prepend(warnDiv);
      }
    }
  }
}

function renderAllForCurrentRace() {
  if (!state.dataset) return;
  const rd = state.dataset.raceday;

  // 全場焦點（純事前）總覽分支
  if (state.currentRaceNo === 0) {
    toggleR0LayoutVisibility(true);
    const r0El = document.getElementById("r0OverviewSection");
    renderPreRaceFocusOverview(r0El, {
      dataset: state.dataset,
      focusFilter: state.focusFilter,
      caps: state.caps,
      onChangeFocusFilter: (nextFilter) => {
        state.focusFilter = nextFilter || "all";
        renderAllForCurrentRace();
      },
      onSelectHorse: (raceNo, saddleNo) => {
        const maxAllowed = state.caps?.maxAllowedRaceNo ?? Infinity;
        if (raceNo > maxAllowed) {
          showBanner("權限僅開放頭兩場查看，請點擊右上角「切換／登入帳號」登入解鎖全部場次。", "info");
          return;
        }
        state.currentRaceNo = raceNo;
        state.goingOverride = null;
        state.selectedSaddles.clear();
        state.expandedSaddles = new Set([saddleNo]);
        resetSectionDefaults({ racecard: true });
        showBanner("");
        renderRaceTabs();
        renderAllForCurrentRace();

        requestAnimationFrame(() => {
          const targetRow = document.querySelector(`tr.horse-main-row[data-saddle="${saddleNo}"]`);
          if (targetRow) {
            targetRow.classList.add("row-jump-flash");
            targetRow.scrollIntoView({ behavior: "smooth", block: "center" });
            setTimeout(() => targetRow.classList.remove("row-jump-flash"), 1600);
          }
        });
      },
    });
    wrapR0WithDualCollapsibles(r0El);

    renderOddsTimestamp(getCurrentRace());
    return;
  }

  // 單場排位與值博視圖分支
  toggleR0LayoutVisibility(false);
  const race = getCurrentRace();
  if (!race) return;

  const activeGoingCat = state.goingOverride || race.going_category || "fast";

  document.getElementById("raceTitle").textContent = `第 ${race.race_no} 場 - ${race.race_name}`;
  const statusBadge = document.getElementById("raceStatusBadge");
  const raceFinished = isValidRaceResult(race);
  if (statusBadge) {
    statusBadge.textContent = raceFinished ? "已完賽" : "待開跑";
    statusBadge.className = raceFinished ? "tag badge-finished" : "tag badge-upcoming";
  }
  document.getElementById("raceClassBadge").textContent = race.race_class || "--";
  document.getElementById("raceRatingBand").textContent = race.rating_band
    ? `評分 ${race.rating_band}`
    : "條件賽";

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

  document.querySelectorAll("#goingSwitch .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.going === activeGoingCat);
  });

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

  const signalCount = (race.horses || []).filter((h) => !h.scratched && h.has_change_signal).length;
  const sigPill = document.getElementById("signalsFilterPill");
  if (sigPill) {
    sigPill.textContent = `有異動訊號馬匹 (${signalCount})`;
  }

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

  const activeCount = evaluated.filter((x) => !x.horse.scratched).length;

  renderKpis(
    document.getElementById("kpiGrid"),
    evaluated,
    document.getElementById("kpiInlineSummary")
  );
  syncStaticCollapsibleUi(activeCount);
function applyKpiAndBriefForAiMode(race, activeCount) {
  const kpiGridEl = document.getElementById("kpiGrid");
  const kpiSummaryEl = document.getElementById("kpiInlineSummary");
  const briefEl = document.getElementById("raceQuickBrief");

  if (state.aiMode !== "B") {
    // 模式 A：順手移除卡 1 副標殘留的 ( Top-1 純位$40 ) 字樣
    if (kpiGridEl) {
      kpiGridEl.querySelectorAll(".kpi-sub").forEach((el) => {
        const t = el.textContent || "";
        if (/純位|Top-1/.test(t) && /\$\d+/.test(t)) {
          el.textContent = t
            .replace(/[（(]\s*(?:Top-1\s*[・·]?\s*)?純位置?\$\d+P?\s*[)）]/g, "")
            .replace(/[・·]?\s*純位置?\$\d+P?/g, "")
            .trim();
        }
      });
    }
    return;
  }

  const mb = race?.mode_b || null;
  const combos = Array.isArray(mb?.combos) ? mb.combos : [];
  const qualCnt = combos.filter((c) => c.qualified).length;
  const missingPct = computeMissingFormPct(race);
  const pctInt = Math.round(missingPct * 100);
  const missingPass = missingPct < 0.25;

  if (kpiSummaryEl) {
    if (mb?.status === "BET") {
      const evTxt = typeof mb.ev_ratio === "number" ? `${mb.ev_ratio.toFixed(2)}x` : "--";
      kpiSummaryEl.textContent = `${activeCount} 匹 | 達標 ${qualCnt}/${combos.length || 6} 組 | 推薦：${mb.pair || "--"}（值博 ${evTxt}）`;
    } else if (mb?.status === "SKIP_MISSING_FORM") {
      kpiSummaryEl.textContent = `${activeCount} 匹 | 本場跳過：缺往績 ≥25%`;
    } else if (mb?.status === "SKIP_NO_VALUE") {
      kpiSummaryEl.textContent = `${activeCount} 匹 | 達標 ${qualCnt}/${combos.length || 6} 組 | 本場觀望：無達標中冷`;
    } else {
      kpiSummaryEl.textContent = `${activeCount} 匹 | 待雲端更新`;
    }
  }

  if (kpiGridEl) {
    const isBet = mb?.status === "BET";
    const card3Val = isBet ? formatPairWithNamesAndOdds(race, mb.pick, mb.pair) : "本場觀望（無達標組合）";
    const card3Sub = isBet
      ? `連贏倍率 ${formatQinOddsText(mb.qin_odds)} · 專攻連贏，位置Q關閉`
      : "專攻連贏，位置Q關閉";

    let card4Title = "推薦組值博倍數";
    let card4Val = "--";
    let card4Sub = "模型勝率 -- · 市場代理 --（待雲端更新）";
    if (isBet) {
      card4Val = typeof mb.ev_ratio === "number" ? `${mb.ev_ratio.toFixed(2)}x` : "--";
      const pm = typeof mb.p_model === "number" ? `${(mb.p_model * 100).toFixed(1)}%` : "--";
      const pq = typeof mb.p_mkt === "number" ? `${(mb.p_mkt * 100).toFixed(1)}%` : "--";
      card4Sub = `模型勝率 ${pm} · 市場代理 ${pq}`;
    } else if (combos.length > 0) {
      const topC = combos[0];
      card4Title = "6 組最高值博倍數";
      card4Val = typeof topC.ev_ratio === "number" ? `${topC.ev_ratio.toFixed(2)}x` : "--";
      const pm = typeof topC.p_model === "number" ? `${(topC.p_model * 100).toFixed(1)}%` : "--";
      const pq = typeof topC.p_mkt === "number" ? `${(topC.p_mkt * 100).toFixed(1)}%` : "--";
      card4Sub = `模型勝率 ${pm} · 市場代理 ${pq}（未達門檻）`;
    }

    kpiGridEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">參賽馬匹 / 缺往績比例</div>
        <div class="kpi-value num">${activeCount} 匹 / ${pctInt}%</div>
        <div class="kpi-sub">門檻：缺往績 &lt; 25%（${missingPass ? "通過" : "超標跳過"}）</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">達標連贏 / 候選組合</div>
        <div class="kpi-value num">${qualCnt} 組 / ${combos.length} 組</div>
        <div class="kpi-sub">門檻：模型勝率 ≥ 6% · 值博倍數 ≥ 1.10x</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">模式 B 推薦連贏</div>
        <div class="kpi-value num" style="${isBet ? "color:#15803d;" : ""}">${card3Val}</div>
        <div class="kpi-sub">${card3Sub}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">${card4Title}</div>
        <div class="kpi-value num">${card4Val}</div>
        <div class="kpi-sub">${card4Sub}</div>
      </div>
    `;
  }

  if (briefEl) {
    const leftCol = briefEl.children[0] ? briefEl.children[0].outerHTML : `<div class="quick-brief-item"><div class="quick-brief-label">形勢與移欄</div><div class="quick-brief-value">--</div></div>`;
    const infoMap = getHorseInfoMap(race);
    const top4Html = Array.isArray(mb?.top4) && mb.top4.length > 0
      ? mb.top4
          .map((n) => {
            const sno = Number(n);
            const info = infoMap.get(sno);
            const nm = info?.name && info.name !== `#${sno}` ? `#${sno} ${info.name}` : `#${sno}`;
            return info?.winOdd ? `${nm} (${info.winOdd.toFixed(1)}倍)` : nm;
          })
          .join(" · ")
      : "待雲端更新";

    const aRes = _evaluateModeAQinRace(race);
    const aPairTxt = Array.isArray(aRes.pair) && aRes.pair.length === 2 ? `#${aRes.pair[0]} × #${aRes.pair[1]}` : "";
    let linkageTxt = "模式 A 觀望，由模式 B 補位";
    if (aRes.bettable) {
      const bPick = Array.isArray(mb?.pick) ? [...mb.pick].sort((a, b) => a - b) : null;
      const samePair =
        mb?.status === "BET" &&
        bPick &&
        bPick.length === 2 &&
        bPick[0] === aRes.pair[0] &&
        bPick[1] === aRes.pair[1];
      linkageTxt = samePair
        ? "與模式 A 同組，實戰只買 1 注不加碼"
        : `同場模式 A 優先（A 推 ${aPairTxt}）`;
    }
    const paceTxt = race?.pace_forecast?.projected_pace || "步速正常";
    const missNote = missingPass ? "通過缺往績 <25% 門檻" : "缺往績 ≥25% 自動跳過";

    briefEl.innerHTML = `
      ${leftCol}
      <div class="quick-brief-item">
        <div class="quick-brief-label">前 4 名候選馬（Slim3）</div>
        <div class="quick-brief-value num">${top4Html}</div>
      </div>
      <div class="quick-brief-item">
        <div class="quick-brief-label">模式 B 決策與風控提示</div>
        <div class="quick-brief-value">${missNote} · ${linkageTxt} · ${paceTxt}</div>
      </div>
    `;
  }
}

  renderQuickBrief(document.getElementById("raceQuickBrief"), {
    race,
    raceday: rd,
    evaluatedList: evaluated,
  });
  applyKpiAndBriefForAiMode(race, activeCount);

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
  const reviewSectionEl = document.getElementById("reviewSection");
  if (reviewSectionEl) {
    reviewSectionEl.classList.toggle("is-expanded", Boolean(state.sectionsExpanded.review));
  }
  renderReviewPanel(
    reviewSectionEl,
    race,
    evaluated,
    daySummary,
    modeDisplayName,
    {
      expanded: Boolean(state.sectionsExpanded.review),
      onToggle: () => {
        state.sectionsExpanded.review = !state.sectionsExpanded.review;
        renderAllForCurrentRace();
      },
    }
  );
  renderAiModeAndMissingForm(race);
  stripSingleHorseStakeLabels(reviewSectionEl, { isOverview: false });

  renderRaceTable({
    tbody: document.getElementById("raceTableBody"),
    evaluatedList: evaluated,
    selectedSaddles: state.selectedSaddles,
    expandedSaddles: state.expandedSaddles,
    filterMode: state.filterMode,
    sortMode: state.sortMode,
    hideLowProb: state.hideLowProb,
    useDynamicModule: state.useDynamicModule,
    goingCategory: activeGoingCat,
    weights: activeWeights,
    canViewWeights: Boolean(state.caps?.canViewWeights),
    isValidResult: raceFinished,
    onToggleCompare: (saddle, checked) => {
      if (checked) {
        if (state.selectedSaddles.size < 4) state.selectedSaddles.add(saddle);
      } else {
        state.selectedSaddles.delete(saddle);
      }
      renderAllForCurrentRace();
    },
    onToggleExpand: (saddle) => {
      if (state.expandedSaddles.has(saddle)) {
        state.expandedSaddles.delete(saddle);
      } else {
        state.expandedSaddles.add(saddle);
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
}

function bindGlobalEvents() {
  document.getElementById("racedaySelect").addEventListener("change", (e) => {
    loadIndexAndDataset(e.target.value);
  });

  const inlineReloadBtn = document.getElementById("inlineReloadBtn");
  if (inlineReloadBtn) {
    inlineReloadBtn.addEventListener("click", handleInlineReload);
  }

  const kpiToggleBtn = document.getElementById("kpiToggleBtn");
  if (kpiToggleBtn) {
    kpiToggleBtn.addEventListener("click", () => {
      state.sectionsExpanded.summary = !state.sectionsExpanded.summary;
      syncStaticCollapsibleUi();
    });
  }

  const racecardToggleBtn = document.getElementById("racecardToggleBtn");
  if (racecardToggleBtn) {
    racecardToggleBtn.addEventListener("click", () => {
      state.sectionsExpanded.racecard = !state.sectionsExpanded.racecard;
      syncStaticCollapsibleUi();
    });
  }

  const tabsEl = document.getElementById("raceTabs");
  const prevArrow = document.getElementById("raceTabsPrev");
  const nextArrow = document.getElementById("raceTabsNext");
  if (tabsEl) {
    tabsEl.addEventListener("scroll", updateRaceTabsArrows, { passive: true });
    window.addEventListener("resize", updateRaceTabsArrows, { passive: true });
  }
  if (prevArrow && tabsEl) {
    prevArrow.addEventListener("click", () => {
      tabsEl.scrollBy({ left: -240, behavior: "smooth" });
    });
  }
  if (nextArrow && tabsEl) {
    nextArrow.addEventListener("click", () => {
      tabsEl.scrollBy({ left: 240, behavior: "smooth" });
    });
  }

  document.querySelectorAll("#goingSwitch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.goingOverride = btn.dataset.going;
      renderRaceTabs();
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
      renderRaceTabs();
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
}

// 唯讀檢視輔助接口（便於倒數與自動輪詢行為驗證）
window.__HKJC_PORTAL_UTILS__ = {
  computeNextRaceCountdown,
  formatCountdownClock,
  isAutoRefreshActive: () => Boolean(state.autoRefreshTimer),
  getActiveViewDate: () => state.activeViewDate,
  getLatestLiveDate: () => state.latestLiveDate,
  getSectionsExpanded: () => ({ ...state.sectionsExpanded }),
  simulateAutoRefresh: () => {
    renderHeaderMeta();
    renderRaceTabs();
    renderAllForCurrentRace();
  },
};

// 初始化應用程式
const bossExcel = initBossExcelController({
  toggleBtnEl: document.getElementById("stealthToggleBtn"),
});
const betTracker = initBetTrackerController({
  sectionEl: document.getElementById("betTrackerSection"),
  getContext: () => ({
    dataset: state.dataset,
    race: getCurrentRace(),
  }),
  isExpanded: () => Boolean(state.sectionsExpanded.betTracker),
  onToggleExpand: (next) => {
    state.sectionsExpanded.betTracker = Boolean(next);
  },
});

renderWeightsPanel();
bindGlobalEvents();
const aiModeSwitchEl = document.getElementById("aiModeSwitch");
if (aiModeSwitchEl) {
  aiModeSwitchEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-ai-mode]");
    if (!btn) return;
    const next = btn.getAttribute("data-ai-mode") === "B" ? "B" : "A";
    if (next === state.aiMode) return;
    state.aiMode = next;
    saveJsonStorage(STORAGE_KEYS.aiMode, next);
    renderAllForCurrentRace();
  });
}

initManualFetchController({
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
    await loadIndexAndDataset(null, { preserveState: true });
  },
});

initAuthController({
  onAuthenticated: (caps) => {
    state.caps = caps;
    document.title = "香港賽馬賠率與值博率分析";
    loadIndexAndDataset(null, { preserveState: false });
  },
  onLoggedOut: () => {
    state.loadSeq += 1;
    stopAutoRefreshTimer({ closeStream: true });
    stopCountdownTimer();
    renderCountdownTick();
    state.caps = getRoleCapabilities("preview");
    state.dataset = null;
    state.indexData = null;
    state.latestLiveDate = "";
    state.activeViewDate = "";
    state.latestLiveSnapshot = null;
    state.lastDataStamp = "";
    state.selectedSaddles.clear();
    state.expandedSaddles.clear();
    resetSectionDefaults();
    syncStaticCollapsibleUi();
    toggleR0LayoutVisibility(false);
    for (const id of [
      "raceTableBody",
      "raceTabs",
      "racedaySelect",
      "kpiGrid",
      "kpiInlineSummary",
      "raceQuickBrief",
      "reviewSection",
      "modeBPanel",
      "compareSection",
      "betTrackerSection",
      "presetWeightsBar",
      "r0OverviewSection",
    ]) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = "";
    }
    if (bossExcel && bossExcel.isOpen()) {
      bossExcel.close({ preserveTitle: true });
    }
    document.title = "Workspace Portal - Sign In";
  },
});
