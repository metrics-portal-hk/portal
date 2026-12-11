/**
 * Excel 扮工模式（Office Stealth Mode）控制器
 * - 一鍵切換與快捷鍵（Alt + E / 連按兩次 Esc）
 * - localStorage 狀態記憶 + 動態切換瀏覽器分頁標題與 Favicon（Excel 綠圖示 / HKJC 藍金 / 中性鎖定）
 * - 鍵盤方向鍵（↑/↓/←/→）移動綠色儲存格選取框，即時同步名稱方塊 (A1) 與公式列 (fx)（非 admin 嚴禁洩露權重百分比）
 * - 底部工作表分頁包含「全場焦點」（純事前）與 R1_Data..RN_Data（訪客鎖定 R3+）
 * - 頂部工具列內嵌「↻」重載圖示（所有角色皆可使用）
 */

import { AUTH_SIGNIN_TITLE } from "./auth.js?v=20261211h";
import { computeRaceQuinellaRef, formatExcelQuinellaStrip } from "./quinella_ref.js?v=20261211h";
import { isValidRaceResult } from "./review_panel.js?v=20261211h";

const STEALTH_STORAGE_KEY = "hkjc_excel_stealth_v1";
const NORMAL_PAGE_TITLE = "香港賽馬賠率與值博率分析儀表板 | HKJC Analytics";
const EXCEL_PAGE_TITLE = "Q4_Performance_Matrix_2026.xlsx - Excel";

const FAVICON_NEUTRAL =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230F172A'/%3E%3Ctext x='16' y='21' text-anchor='middle' font-size='13' font-weight='bold' fill='%23E2E8F0' font-family='sans-serif'%3EWP%3C/text%3E%3C/svg%3E";
const FAVICON_HKJC =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%23003366' stroke='%23D4AF37' stroke-width='2'/%3E%3Ctext x='16' y='21' text-anchor='middle' font-size='13.5' font-weight='bold' fill='%23D4AF37' font-family='sans-serif'%3EHK%3C/text%3E%3C/svg%3E";
const FAVICON_EXCEL =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='4' fill='%23217346'/%3E%3Crect x='17' y='5' width='11' height='22' rx='1' fill='%23339966' opacity='0.65'/%3E%3Cpath d='M8 10 L17 22 M17 10 L8 22' stroke='%23FFFFFF' stroke-width='3' stroke-linecap='round'/%3E%3C/svg%3E";

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function setFavicon(uri) {
  let link = document.getElementById("appFavicon") || document.querySelector("link[rel~='icon']");
  if (!link) {
    link = document.createElement("link");
    link.id = "appFavicon";
    link.rel = "icon";
    link.type = "image/svg+xml";
    document.head.appendChild(link);
  }
  if (link.getAttribute("href") !== uri) {
    link.setAttribute("href", uri);
  }
}

export function initExcelStealthController({
  onSelectRaceday,
  onSelectRaceNo,
  onSelectGoing,
  onSelectPreset,
  onToggleDynamic,
  onSelectFilter,
  onToggleHideLowProb,
  onSelectSort,
  onRefreshData,
}) {
  let isStealth = false;
  try {
    isStealth = localStorage.getItem(STEALTH_STORAGE_KEY) === "1";
  } catch {
    isStealth = false;
  }

  const toggleBtn = document.getElementById("stealthToggleBtn");
  const exitBtn = document.getElementById("excelExitStealthBtn");
  const inlineReloadBtn = document.getElementById("excelInlineReloadBtn");
  const racedaySelect = document.getElementById("excelRacedaySelect");
  const goingSelect = document.getElementById("excelGoingSelect");
  const presetSelect = document.getElementById("excelPresetSelect");
  const dynamicCheck = document.getElementById("excelDynamicCheck");
  const filterSelect = document.getElementById("excelFilterSelect");
  const hideLowProbCheck = document.getElementById("excelHideLowProbCheck");
  const sortSelect = document.getElementById("excelSortSelect");
  const nameBox = document.getElementById("excelNameBox");
  const formulaInput = document.getElementById("excelFormulaInput");
  const sheetTabsEl = document.getElementById("excelSheetTabs");
  const statusSummaryEl = document.getElementById("excelStatusSummary");
  const raceInfoStripEl = document.getElementById("excelRaceInfoStrip");
  const paceMiniEl = document.getElementById("excelPaceMini");
  const commentBox = document.getElementById("excelCommentBox");
  const raceTable = document.getElementById("raceTable");
  const r0Section = document.getElementById("r0OverviewSection");

  let latestCanViewWeights = false;

  function syncFaviconAndTitle({ preserveTitle = false } = {}) {
    const isAuthLocked = document.body.classList.contains("auth-locked");
    if (isAuthLocked) {
      document.title = AUTH_SIGNIN_TITLE;
      setFavicon(FAVICON_NEUTRAL);
      return;
    }
    if (!preserveTitle) {
      document.title = isStealth ? EXCEL_PAGE_TITLE : NORMAL_PAGE_TITLE;
    }
    setFavicon(isStealth ? FAVICON_EXCEL : FAVICON_HKJC);
  }

  function applyStealthClass(enabled, { preserveTitle = false } = {}) {
    isStealth = Boolean(enabled);
    const isAuthLocked = document.body.classList.contains("auth-locked");
    document.body.classList.toggle("excel-stealth", isStealth);
    document.documentElement.classList.remove("excel-stealth-preload");

    syncFaviconAndTitle({ preserveTitle: preserveTitle || isAuthLocked });

    if (!isStealth && commentBox) {
      commentBox.classList.add("hidden");
    }

    if (!preserveTitle && !isAuthLocked) {
      try {
        localStorage.setItem(STEALTH_STORAGE_KEY, isStealth ? "1" : "0");
      } catch {
        // ignore storage errors
      }
    }
  }

  function syncTitleForAuth() {
    if (document.body.classList.contains("auth-locked")) {
      syncFaviconAndTitle();
      return;
    }
    let stored = false;
    try {
      stored = localStorage.getItem(STEALTH_STORAGE_KEY) === "1";
    } catch {
      stored = false;
    }
    applyStealthClass(stored);
  }

  function toggleStealth() {
    if (document.body.classList.contains("auth-locked")) return;
    applyStealthClass(!isStealth);
  }

  function getActiveStealthTable() {
    if (r0Section && !r0Section.classList.contains("hidden")) {
      return document.getElementById("focusTable");
    }
    return raceTable;
  }

  function clearAllActiveCells() {
    document.querySelectorAll(".excel-cell-active").forEach((el) => el.classList.remove("excel-cell-active"));
  }

  function selectCell(cell) {
    if (!cell) return;
    clearAllActiveCells();
    cell.classList.add("excel-cell-active");

    const tr = cell.closest("tr");
    const colLetter =
      cell.dataset.excelCol ||
      (() => {
        const idx = Array.from(tr?.children || []).indexOf(cell);
        return idx >= 1 ? String.fromCharCode(64 + idx) : "A";
      })();
    const rowNum = tr?.dataset?.excelRow || "1";
    let fxVal = cell.dataset.excelFx || cell.textContent.trim().replace(/\s+/g, " ");
    // 防護：非 admin 角色確保公式列絕不顯示任何權重百分比設定
    if (!latestCanViewWeights && /WEIGHT|PRESET_PCT/i.test(fxVal)) {
      fxVal = cell.textContent.trim().replace(/\s+/g, " ");
    }

    if (nameBox) nameBox.value = `${colLetter}${rowNum}`;
    if (formulaInput) formulaInput.value = fxVal;
  }

  function getNavigableGrid(tbl) {
    if (!tbl) return [];
    const dataRows = Array.from(
      tbl.querySelectorAll("tbody tr.horse-main-row:not(.hidden), tbody tr.focus-row:not(.hidden)")
    );
    return dataRows
      .map((row) =>
        Array.from(row.children).filter(
          (td) =>
            td.tagName === "TD" &&
            !td.classList.contains("excel-row-num") &&
            Boolean(td.dataset.excelCol) &&
            td.offsetParent !== null
        )
      )
      .filter((cells) => cells.length > 0);
  }

  // 初始化套用上次記憶模式（未登入前嚴格保持中性 Sign In 標題與中性圖示）
  applyStealthClass(isStealth, { preserveTitle: document.body.classList.contains("auth-locked") });

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => applyStealthClass(true));
  }
  if (exitBtn) {
    exitBtn.addEventListener("click", () => applyStealthClass(false));
  }
  if (inlineReloadBtn) {
    inlineReloadBtn.addEventListener("click", () => {
      if (typeof onRefreshData === "function") {
        onRefreshData(inlineReloadBtn);
      }
    });
  }

  // 快捷鍵：Alt + E / 連按兩次 Esc 切換扮工模式；扮工模式下方向鍵移動儲存格
  let lastEscTime = 0;
  document.addEventListener("keydown", (e) => {
    if (document.body.classList.contains("auth-locked")) return;
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === "e" || e.key === "E")) {
      e.preventDefault();
      toggleStealth();
      return;
    }
    if (e.key === "Escape") {
      const tokenModal = document.getElementById("tokenModal");
      if (tokenModal && !tokenModal.classList.contains("hidden")) {
        return;
      }
      const now = Date.now();
      if (now - lastEscTime <= 420) {
        lastEscTime = 0;
        e.preventDefault();
        toggleStealth();
      } else {
        lastEscTime = now;
      }
      return;
    }

    // Excel 扮工模式鍵盤方向鍵導覽
    if (
      isStealth &&
      !e.altKey &&
      !e.ctrlKey &&
      !e.metaKey &&
      (e.key === "ArrowUp" || e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "ArrowRight")
    ) {
      const activeTag = document.activeElement?.tagName;
      const isReadonlyBar =
        document.activeElement === nameBox || document.activeElement === formulaInput;
      if (!isReadonlyBar && (activeTag === "INPUT" || activeTag === "SELECT" || activeTag === "TEXTAREA")) {
        return;
      }

      const tbl = getActiveStealthTable();
      const grid = getNavigableGrid(tbl);
      if (grid.length === 0) return;

      e.preventDefault();
      const curCell = tbl.querySelector("td.excel-cell-active");
      let curR = 0;
      let curC = 0;
      if (curCell) {
        for (let r = 0; r < grid.length; r += 1) {
          const c = grid[r].indexOf(curCell);
          if (c !== -1) {
            curR = r;
            curC = c;
            break;
          }
        }
      }

      let nextR = curR;
      let nextC = curC;
      if (e.key === "ArrowUp") nextR = Math.max(0, curR - 1);
      else if (e.key === "ArrowDown") nextR = Math.min(grid.length - 1, curR + 1);
      else if (e.key === "ArrowLeft") nextC = Math.max(0, curC - 1);
      else if (e.key === "ArrowRight") nextC = Math.min(grid[nextR].length - 1, curC + 1);

      nextC = Math.min(nextC, grid[nextR].length - 1);
      const nextCell = grid[nextR]?.[nextC];
      if (nextCell) {
        selectCell(nextCell);
        nextCell.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }
  });

  // Excel Ribbon 控制項事件
  if (racedaySelect) {
    racedaySelect.addEventListener("change", (e) => onSelectRaceday(e.target.value));
  }
  if (goingSelect) {
    goingSelect.addEventListener("change", (e) => onSelectGoing(e.target.value));
  }
  if (presetSelect) {
    presetSelect.addEventListener("change", (e) => onSelectPreset(e.target.value));
  }
  if (dynamicCheck) {
    dynamicCheck.addEventListener("change", (e) => onToggleDynamic(Boolean(e.target.checked)));
  }
  if (filterSelect) {
    filterSelect.addEventListener("change", (e) => onSelectFilter(e.target.value));
  }
  if (hideLowProbCheck && typeof onToggleHideLowProb === "function") {
    hideLowProbCheck.addEventListener("change", (e) => onToggleHideLowProb(Boolean(e.target.checked)));
  }
  if (sortSelect) {
    sortSelect.addEventListener("change", (e) => onSelectSort(e.target.value));
  }

  // 表格儲存格點擊選取與批註懸停（同時支援 #raceTable 與 #r0OverviewSection）
  const bindTableCellHandlers = (containerEl) => {
    if (!containerEl) return;
    containerEl.addEventListener("click", (e) => {
      if (!isStealth) return;
      const cell = e.target.closest("td[data-excel-col], th");
      if (!cell || cell.classList.contains("excel-row-num") || cell.classList.contains("excel-row-num-th")) {
        return;
      }
      if (cell.closest("tr.excel-col-letters")) return;
      selectCell(cell);
    });

    const showComment = (cell, evt) => {
      if (!isStealth || !commentBox) return;
      const note = cell.getAttribute("data-excel-note");
      if (!note) return;
      commentBox.innerHTML = `<div class="excel-comment-author">註解（系統異動摘要）：</div>${escHtml(note)}`;
      commentBox.classList.remove("hidden");

      const pad = 12;
      const x = Math.min(evt.clientX + 14, window.innerWidth - 350);
      const y = Math.min(evt.clientY + 12, window.innerHeight - commentBox.offsetHeight - 40);
      commentBox.style.left = `${Math.max(pad, x)}px`;
      commentBox.style.top = `${Math.max(pad, y)}px`;
    };

    containerEl.addEventListener("mousemove", (e) => {
      if (!isStealth || !commentBox) return;
      const cell = e.target.closest("td.excel-has-note");
      if (cell) {
        showComment(cell, e);
      } else if (!commentBox.classList.contains("hidden")) {
        commentBox.classList.add("hidden");
      }
    });

    containerEl.addEventListener("mouseleave", () => {
      if (commentBox) commentBox.classList.add("hidden");
    });
  };

  bindTableCellHandlers(raceTable);
  bindTableCellHandlers(r0Section);

  function syncFromApp({
    caps = null,
    racedaysHtml,
    currentFile,
    raceday = null,
    races,
    currentRaceNo = 1,
    currentRace,
    activeGoingCat,
    presetKey,
    useDynamicModule,
    filterMode,
    hideLowProb,
    sortMode,
    evaluatedList,
    oddsTimeText = "",
    bettableRaceNos = null,
  }) {
    const canViewAllRacedays = caps ? Boolean(caps.canViewAllRacedays) : true;
    const maxAllowedRacedays =
      typeof caps?.maxAllowedRacedays === "number"
        ? caps.maxAllowedRacedays
        : canViewAllRacedays
          ? Infinity
          : 1;
    latestCanViewWeights = caps ? Boolean(caps.canViewWeights) : true;
    const maxAllowedRaceNo = caps?.maxAllowedRaceNo ?? Infinity;

    if (racedaySelect && typeof racedaysHtml === "string") {
      racedaySelect.innerHTML = racedaysHtml;
      if (currentFile) racedaySelect.value = currentFile;
      racedaySelect.disabled = maxAllowedRacedays <= 1 || racedaySelect.options.length <= 1;
    }
    if (dynamicCheck) {
      const dynSpan = dynamicCheck.closest(".excel-check-label")?.querySelector("span");
      if (dynSpan) {
        dynSpan.textContent = latestCanViewWeights ? "動態修正係數 (30% 落飛)" : "動態修正係數 (落飛)";
      }
    }
    if (goingSelect && activeGoingCat) {
      goingSelect.value = activeGoingCat;
    }
    if (presetSelect && presetKey) {
      presetSelect.value = presetKey;
    }
    if (dynamicCheck) {
      dynamicCheck.checked = Boolean(useDynamicModule);
    }
    if (filterSelect && filterMode) {
      filterSelect.value = filterMode;
    }
    if (hideLowProbCheck) {
      hideLowProbCheck.checked = Boolean(hideLowProb);
    }
    if (sortSelect && sortMode) {
      sortSelect.value = sortMode;
    }

    const timeSuffix = oddsTimeText ? ` | ${oddsTimeText}` : "";
    if (currentRaceNo === 0) {
      if (raceInfoStripEl) {
        raceInfoStripEl.textContent = `全場焦點 (事前基本面) | ${raceday?.date || ""} ${raceday?.venue_name || ""}${timeSuffix}`;
      }
      if (paceMiniEl) {
        paceMiniEl.textContent = "純事前基準";
      }
    } else if (currentRace) {
      const postStr = currentRace.post_time || currentRace.start_time || "";
      const railStr = currentRace.rail_code ? `Rail ${currentRace.rail_code}` : currentRace.surface || "";
      const qinStrip = formatExcelQuinellaStrip(computeRaceQuinellaRef(currentRace));
      const qinSuffix = qinStrip ? ` | ${qinStrip}` : "";
      if (raceInfoStripEl) {
        raceInfoStripEl.textContent = `R${currentRace.race_no}_Data | ${currentRace.distance_m}m ${currentRace.race_class} | ${railStr}${postStr ? ` | ${postStr}` : ""}${qinSuffix}${timeSuffix}`;
      }
      if (paceMiniEl) {
        paceMiniEl.textContent = currentRace.pace_forecast?.projected_pace || "正常步速";
      }
    }

    // 底部工作表分頁：最左側納入粗體「全場焦點」（純事前）＋ R1_Data..RN_Data（訪客鎖定 R3 起）
    if (sheetTabsEl && Array.isArray(races)) {
      const focusBtnHtml = `<button type="button" class="excel-sheet-tab excel-sheet-tab-focus ${currentRaceNo === 0 ? "active" : ""}" data-excel-race="0" title="事前基本面全場焦點（不計入臨場落飛）"><strong>全場焦點</strong></button>`;
      const raceTabsHtml = races
        .map((r) => {
          const isLocked = Number(r.race_no) > maxAllowedRaceNo;
          const active = !isLocked && r.race_no === currentRaceNo ? "active" : "";
          const suffix = isLocked ? " 🔒" : isValidRaceResult(r) ? "" : "*";
          const isBettable = !isLocked && bettableRaceNos instanceof Set && bettableRaceNos.has(r.race_no);
          const dotHtml = isBettable
            ? `<span class="excel-sheet-dot" title="模型首選會投注"></span>`
            : "";
          const bettableHint = isBettable ? "｜模型首選會投注" : "";
          const title = isLocked
            ? "權限僅開放頭兩場查看"
            : `第 ${r.race_no} 場 ${escHtml(r.race_name)} (${r.distance_m}米${bettableHint})`;
          return `<button type="button" class="excel-sheet-tab ${active} ${isLocked ? "locked" : ""}" data-excel-race="${r.race_no}" title="${title}" ${isLocked ? 'aria-disabled="true"' : ""}>R${r.race_no}_Data${suffix}${dotHtml}</button>`;
        })
        .join("");

      sheetTabsEl.innerHTML = focusBtnHtml + raceTabsHtml;

      sheetTabsEl.querySelectorAll(".excel-sheet-tab").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rno = Number(btn.dataset.excelRace);
          if (rno !== currentRaceNo || rno > maxAllowedRaceNo) onSelectRaceNo(rno);
        });
      });
    }

    if (statusSummaryEl) {
      if (currentRaceNo === 0) {
        const focusRowsCount = document.querySelectorAll("#focusTable tbody tr.focus-row").length;
        statusSummaryEl.textContent = `工作表: 全場焦點 | 事前焦點: ${focusRowsCount} 筆 | 就緒`;
      } else if (Array.isArray(evaluatedList)) {
        const active = evaluatedList.filter((x) => !x.horse.scratched);
        const posCount = active.filter((x) => x.isPositiveEv).length;
        statusSummaryEl.textContent = `計數: ${active.length} 筆 | 正偏差: ${posCount} 筆 | 就緒`;
      }
    }

    if (nameBox && formulaInput) {
      if (currentRaceNo === 0) {
        const firstFocusCell = document.querySelector("#focusTable tbody tr.focus-row td[data-excel-col='F']");
        if (firstFocusCell) selectCell(firstFocusCell);
        else {
          nameBox.value = "A1";
          formulaInput.value = "=PRE_RACE_FOCUS_SUMMARY()";
        }
      } else if (currentRace) {
        nameBox.value = "L2";
        formulaInput.value = "=ROUND(EV_CALC(I2,J2),2)";
      }
    }
  }

  return {
    isStealth: () => isStealth,
    setStealth: applyStealthClass,
    syncTitleForAuth,
    toggleStealth,
    syncFromApp,
  };
}
