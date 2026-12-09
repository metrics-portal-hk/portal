/**
 * Excel 扮工模式（Office Stealth Mode）控制器
 * - 一鍵切換與快捷鍵（Alt + E / 連按兩次 Esc）
 * - localStorage 狀態記憶
 * - Excel 功能區下拉選單、底部 R1_Data..RN_Data 工作表分頁同步
 * - 儲存格點擊綠框選取、名稱方塊 (A1) 與公式列 (fx) 動態更新
 * - 儲存格紅／橘小三角批註懸停黃色批註框
 */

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

  function applyStealthClass(enabled) {
    isStealth = Boolean(enabled);
    document.body.classList.toggle("excel-stealth", isStealth);
    document.documentElement.classList.remove("excel-stealth-preload");
    document.title = isStealth ? EXCEL_PAGE_TITLE : NORMAL_PAGE_TITLE;

    if (!isStealth && commentBox) {
      commentBox.classList.add("hidden");
    }

    try {
      localStorage.setItem(STEALTH_STORAGE_KEY, isStealth ? "1" : "0");
    } catch {
      // ignore storage errors
    }
  }

  function toggleStealth() {
    applyStealthClass(!isStealth);
  }

  // 初始化套用上次記憶模式
  applyStealthClass(isStealth);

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
    if (racedaySelect && typeof racedaysHtml === "string") {
      racedaySelect.innerHTML = racedaysHtml;
      if (currentFile) racedaySelect.value = currentFile;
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

    // 底部工作表分頁：R1_Data, R2_Data, ...
    if (sheetTabsEl && Array.isArray(races)) {
      const curNo = currentRace?.race_no || 1;
      sheetTabsEl.innerHTML = races
        .map((r) => {
          const active = r.race_no === curNo ? "active" : "";
          const suffix = r.is_finished ? "" : "*";
          return `<button type="button" class="excel-sheet-tab ${active}" data-excel-race="${r.race_no}" title="第 ${r.race_no} 場 ${escHtml(r.race_name)} (${r.distance_m}米)">R${r.race_no}_Data${suffix}</button>`;
        })
        .join("");

      sheetTabsEl.querySelectorAll(".excel-sheet-tab").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rno = Number(btn.dataset.excelRace);
          if (rno !== curNo) onSelectRaceNo(rno);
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
    toggleStealth,
    syncFromApp,
  };
}
