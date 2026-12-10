/**
 * Excel 扮工模式（Office Stealth Mode）控制器
 * - 一鍵切換與快捷鍵（Alt + E / 連按兩次 Esc）
 * - localStorage 狀態記憶
 * - Excel 功能區下拉選單、底部 R1_Data..RN_Data 工作表分頁同步
 * - 儲存格點擊綠框選取、名稱方塊 (A1) 與公式列 (fx) 動態更新
 * - 儲存格紅／橘小三角批註懸停黃色批註框
 */

import { AUTH_SIGNIN_TITLE } from "./auth.js?v=20261210m";

const STEALTH_STORAGE_KEY = "hkjc_excel_stealth_v1";
const NORMAL_PAGE_TITLE = "香港賽馬賠率與值博率分析儀表板 | HKJC Analytics";
const EXCEL_PAGE_TITLE = "Q4_Performance_Matrix_2026.xlsx - Excel";

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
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
  const refreshBtn = document.getElementById("excelRefreshBtn");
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

  function applyStealthClass(enabled, { preserveTitle = false } = {}) {
    isStealth = Boolean(enabled);
    const isAuthLocked = document.body.classList.contains("auth-locked");
    document.body.classList.toggle("excel-stealth", isStealth);
    document.documentElement.classList.remove("excel-stealth-preload");
    if (!preserveTitle && !isAuthLocked) {
      document.title = isStealth ? EXCEL_PAGE_TITLE : NORMAL_PAGE_TITLE;
    } else if (isAuthLocked) {
      document.title = AUTH_SIGNIN_TITLE;
    }

    if (!isStealth && commentBox) {
      commentBox.classList.add("hidden");
    }

    if (!preserveTitle) {
      try {
        localStorage.setItem(STEALTH_STORAGE_KEY, isStealth ? "1" : "0");
      } catch {
        // ignore storage errors
      }
    }
  }

  function syncTitleForAuth() {
    if (document.body.classList.contains("auth-locked")) {
      document.title = AUTH_SIGNIN_TITLE;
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

  // 初始化套用上次記憶模式（未登入前不覆蓋 Sign In 標題）
  applyStealthClass(isStealth, { preserveTitle: document.body.classList.contains("auth-locked") });

  // 1. 按鈕事件綁定
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => applyStealthClass(true));
  }
  if (exitBtn) {
    exitBtn.addEventListener("click", () => applyStealthClass(false));
  }
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => onRefreshData());
  }

  // 2. 快捷鍵：Alt + E 或 連按兩次 Esc (420ms 內) 瞬間無縫切換
  let lastEscTime = 0;
  document.addEventListener("keydown", (e) => {
    if (document.body.classList.contains("auth-locked")) return;
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === "e" || e.key === "E")) {
      e.preventDefault();
      toggleStealth();
      return;
    }
    if (e.key === "Escape") {
      // 若正在開著 Token 彈窗則優先讓彈窗處理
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
    }
  });

  // 3. Excel Ribbon 控制項事件回傳給主控制器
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

  // 4. 點擊排位表任一儲存格：亮起經典 #217346 綠框並同步名稱方塊 (A1) 與公式列 (fx)
  if (raceTable) {
    raceTable.addEventListener("click", (e) => {
      if (!isStealth) return;
      const cell = e.target.closest("td[data-excel-col], th");
      if (!cell || cell.classList.contains("excel-row-num") || cell.classList.contains("excel-row-num-th")) {
        return;
      }
      if (cell.closest("tr.excel-col-letters")) return;

      raceTable.querySelectorAll(".excel-cell-active").forEach((el) => el.classList.remove("excel-cell-active"));
      cell.classList.add("excel-cell-active");

      const tr = cell.closest("tr");
      const colLetter = cell.dataset.excelCol || (() => {
        const idx = Array.from(tr.children).indexOf(cell);
        return idx >= 1 ? String.fromCharCode(64 + idx) : "A";
      })();
      const rowNum = tr?.dataset?.excelRow || "1";
      const fxVal = cell.dataset.excelFx || cell.textContent.trim().replace(/\s+/g, " ");

      if (nameBox) nameBox.value = `${colLetter}${rowNum}`;
      if (formulaInput) formulaInput.value = fxVal;
    });

    // 5. 懸停含紅／橘小三角批註之儲存格時，顯示經典黃色 Excel 批註框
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

    raceTable.addEventListener("mousemove", (e) => {
      if (!isStealth || !commentBox) return;
      const cell = e.target.closest("td.excel-has-note");
      if (cell) {
        showComment(cell, e);
      } else if (!commentBox.classList.contains("hidden")) {
        commentBox.classList.add("hidden");
      }
    });

    raceTable.addEventListener("mouseleave", () => {
      if (commentBox) commentBox.classList.add("hidden");
    });
  }

  // 6. 供主控制器在資料或狀態變動時呼叫的同步 API
  function syncFromApp({
    caps = null,
    racedaysHtml,
    currentFile,
    races,
    currentRace,
    activeGoingCat,
    presetKey,
    useDynamicModule,
    filterMode,
    hideLowProb,
    sortMode,
    evaluatedList,
  }) {
    const canViewAllRacedays = caps ? Boolean(caps.canViewAllRacedays) : true;
    const canManageData = caps ? Boolean(caps.canManageData) : true;
    const canViewWeights = caps ? Boolean(caps.canViewWeights) : true;
    const maxAllowedRaceNo = caps?.maxAllowedRaceNo ?? Infinity;

    if (racedaySelect && typeof racedaysHtml === "string") {
      racedaySelect.innerHTML = racedaysHtml;
      if (currentFile) racedaySelect.value = currentFile;
      racedaySelect.disabled = !canViewAllRacedays;
    }
    if (refreshBtn) {
      refreshBtn.classList.toggle("hidden", !canManageData);
    }
    if (dynamicCheck) {
      const dynSpan = dynamicCheck.closest(".excel-check-label")?.querySelector("span");
      if (dynSpan) {
        dynSpan.textContent = canViewWeights ? "動態修正係數 (30% 落飛)" : "動態修正係數 (落飛)";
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

    if (currentRace) {
      const postStr = currentRace.post_time || currentRace.start_time || "";
      const railStr = currentRace.rail_code ? `Rail ${currentRace.rail_code}` : currentRace.surface || "";
      if (raceInfoStripEl) {
        raceInfoStripEl.textContent = `R${currentRace.race_no}_Data | ${currentRace.distance_m}m ${currentRace.race_class} | ${railStr}${postStr ? ` | ${postStr}` : ""}`;
      }
      if (paceMiniEl) {
        paceMiniEl.textContent = currentRace.pace_forecast?.projected_pace || "正常步速";
      }
    }

    // 底部工作表分頁：R1_Data, R2_Data, ...（訪客預覽第 3 場起標示 🔒 並禁止切換）
    if (sheetTabsEl && Array.isArray(races)) {
      const curNo = currentRace?.race_no || 1;
      sheetTabsEl.innerHTML = races
        .map((r) => {
          const isLocked = Number(r.race_no) > maxAllowedRaceNo;
          const active = !isLocked && r.race_no === curNo ? "active" : "";
          const suffix = isLocked ? " 🔒" : r.is_finished ? "" : "*";
          const title = isLocked
            ? "權限僅開放頭兩場查看"
            : `第 ${r.race_no} 場 ${escHtml(r.race_name)} (${r.distance_m}米)`;
          return `<button type="button" class="excel-sheet-tab ${active} ${isLocked ? "locked" : ""}" data-excel-race="${r.race_no}" title="${title}" ${isLocked ? 'aria-disabled="true"' : ""}>R${r.race_no}_Data${suffix}</button>`;
        })
        .join("");

      sheetTabsEl.querySelectorAll(".excel-sheet-tab").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rno = Number(btn.dataset.excelRace);
          if (rno !== curNo || rno > maxAllowedRaceNo) onSelectRaceNo(rno);
        });
      });
    }

    // 底部狀態列計數摘要（模擬 Excel 狀態列）
    if (statusSummaryEl && Array.isArray(evaluatedList)) {
      const active = evaluatedList.filter((x) => !x.horse.scratched);
      const posCount = active.filter((x) => x.isPositiveEv).length;
      statusSummaryEl.textContent = `計數: ${active.length} 筆 | 正偏差: ${posCount} 筆 | 就緒`;
    }

    // 每次重繪表格後預設選中 L2（首列值博率公式）或重置公式列
    if (nameBox && formulaInput && currentRace) {
      nameBox.value = "L2";
      formulaInput.value = "=ROUND(EV_CALC(I2,J2),2)";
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
