/**
 * 獨立全螢幕可改寫模擬 Excel 扮工模式
 * - 完全獨立於業務資料與賽馬術語，僅儲存於 localStorage ("hkjc_boss_excel_v2")
 * - 支援 A–L × 1–35 網格編輯、簡易公式 (=SUM/AVERAGE/COUNT/+ - * /)、3 工作表、匯出 CSV、Alt+Q 切換
 */

const STORAGE_KEY = "hkjc_boss_excel_v2";
const COLS = ["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L"];
const DEFAULT_ROWS = 35;

function createDefaultWorkbook() {
  return {
    activeSheet: "Progress_Summary",
    sheets: {
      Progress_Summary: {
        label: "Progress_Summary",
        rowCount: DEFAULT_ROWS,
        cells: {
          A1: { v: "2026 年度核心基建與系統交付進度表", b: true },
          A2: { v: "部門：工程與營運規劃組", b: false },
          D2: { v: "更新週期：雙週檢討", b: false },
          A4: { v: "項目編號", b: true, a: "center" },
          B4: { v: "工作項目", b: true },
          C4: { v: "負責組別", b: true, a: "center" },
          D4: { v: "預計工時", b: true, a: "right" },
          E4: { v: "已完成工時", b: true, a: "right" },
          F4: { v: "進度百分比", b: true, a: "right" },
          G4: { v: "狀態", b: true, a: "center" },
          A5: { v: "PRJ-101", a: "center" },
          B5: { v: "雲端節點遷移與負載測試" },
          C5: { v: "架構組", a: "center" },
          D5: { v: "120", a: "right" },
          E5: { v: "108", a: "right" },
          F5: { v: "=E5/D5", a: "right" },
          G5: { v: "進行中", a: "center" },
          A6: { v: "PRJ-102", a: "center" },
          B6: { v: "資料庫權限稽核與備份演練" },
          C6: { v: "安全組", a: "center" },
          D6: { v: "80", a: "right" },
          E6: { v: "80", a: "right" },
          F6: { v: "=E6/D6", a: "right" },
          G6: { v: "已驗收", a: "center" },
          A7: { v: "PRJ-103", a: "center" },
          B7: { v: "前端響應式介面重構（第一期）" },
          C7: { v: "體驗組", a: "center" },
          D7: { v: "96", a: "right" },
          E7: { v: "84", a: "right" },
          F7: { v: "=E7/D7", a: "right" },
          G7: { v: "進行中", a: "center" },
          A8: { v: "PRJ-104", a: "center" },
          B8: { v: "自動化排程監控與告警整合" },
          C8: { v: "維運組", a: "center" },
          D8: { v: "64", a: "right" },
          E8: { v: "64", a: "right" },
          F8: { v: "=E8/D8", a: "right" },
          G8: { v: "已驗收", a: "center" },
          A9: { v: "PRJ-105", a: "center" },
          B9: { v: "季度報表匯出效能優化" },
          C9: { v: "數據組", a: "center" },
          D9: { v: "48", a: "right" },
          E9: { v: "36", a: "right" },
          F9: { v: "=E9/D9", a: "right" },
          G9: { v: "測試中", a: "center" },
          A10: { v: "PRJ-106", a: "center" },
          B10: { v: "災難復原切換文件修訂" },
          C10: { v: "維運組", a: "center" },
          D10: { v: "40", a: "right" },
          E10: { v: "32", a: "right" },
          F10: { v: "=E10/D10", a: "right" },
          G10: { v: "進行中", a: "center" },
          B12: { v: "總計工時", b: true },
          D12: { v: "=SUM(D5:D10)", b: true, a: "right" },
          E12: { v: "=SUM(E5:E10)", b: true, a: "right" },
          F12: { v: "=E12/D12", b: true, a: "right" },
          B13: { v: "平均單項工時", b: true },
          D13: { v: "=AVERAGE(D5:D10)", a: "right" },
          E13: { v: "=AVERAGE(E5:E10)", a: "right" },
          B14: { v: "納管項目數", b: true },
          D14: { v: "=COUNT(D5:D10)", a: "right" },
        },
      },
      Cost_Tracker: {
        label: "Cost_Tracker",
        rowCount: DEFAULT_ROWS,
        cells: {
          A1: { v: "Q4 營運與雲端資源費用明細表 (HKD)", b: true },
          A3: { v: "科目代碼", b: true, a: "center" },
          B3: { v: "費用說明", b: true },
          C3: { v: "核定預算", b: true, a: "right" },
          D3: { v: "實際支出", b: true, a: "right" },
          E3: { v: "剩餘額度", b: true, a: "right" },
          F3: { v: "執行率", b: true, a: "right" },
          A4: { v: "OP-201", a: "center" },
          B4: { v: "雲端運算執行個體託管" },
          C4: { v: "18500", a: "right" },
          D4: { v: "16240", a: "right" },
          E4: { v: "=C4-D4", a: "right" },
          F4: { v: "=D4/C4", a: "right" },
          A5: { v: "OP-202", a: "center" },
          B5: { v: "物件儲存與備份流量" },
          C5: { v: "6200", a: "right" },
          D5: { v: "5180", a: "right" },
          E5: { v: "=C5-D5", a: "right" },
          F5: { v: "=D5/C5", a: "right" },
          A6: { v: "OP-203", a: "center" },
          B6: { v: "內容傳遞與憑證授權" },
          C6: { v: "4800", a: "right" },
          D6: { v: "4200", a: "right" },
          E6: { v: "=C6-D6", a: "right" },
          F6: { v: "=D6/C6", a: "right" },
          A7: { v: "OP-204", a: "center" },
          B7: { v: "監控日誌保留與告警服務" },
          C7: { v: "3500", a: "right" },
          D7: { v: "2940", a: "right" },
          E7: { v: "=C7-D7", a: "right" },
          F7: { v: "=D7/C7", a: "right" },
          A8: { v: "OP-205", a: "center" },
          B8: { v: "行政雜支與團隊訓練" },
          C8: { v: "5000", a: "right" },
          D8: { v: "3850", a: "right" },
          E8: { v: "=C8-D8", a: "right" },
          F8: { v: "=D8/C8", a: "right" },
          B10: { v: "合計", b: true },
          C10: { v: "=SUM(C4:C8)", b: true, a: "right" },
          D10: { v: "=SUM(D4:D8)", b: true, a: "right" },
          E10: { v: "=SUM(E4:E8)", b: true, a: "right" },
          F10: { v: "=D10/C10", b: true, a: "right" },
        },
      },
      Scratchpad: {
        label: "Scratchpad",
        rowCount: DEFAULT_ROWS,
        cells: {
          A1: { v: "臨時工作草稿區", b: true },
          A2: { v: "可自由輸入數字或公式（例如 =SUM(A4:A8)）", b: false },
        },
      },
    },
  };
}

function loadWorkbook() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return createDefaultWorkbook();
    const parsed = JSON.parse(raw);
    if (parsed && parsed.sheets && parsed.activeSheet && parsed.sheets[parsed.activeSheet]) {
      return parsed;
    }
  } catch {
    // 忽略損毀儲存資料
  }
  return createDefaultWorkbook();
}

function saveWorkbook(wb) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(wb));
  } catch {
    // 忽略儲存空間限制
  }
}

function parseCellRef(ref) {
  const m = String(ref || "").trim().toUpperCase().match(/^([A-L])(\d+)$/);
  if (!m) return null;
  return { col: COLS.indexOf(m[1]), row: Number(m[2]) };
}

function expandRange(startRef, endRef) {
  const s = parseCellRef(startRef);
  const e = parseCellRef(endRef);
  if (!s || !e) return [];
  const c1 = Math.min(s.col, e.col);
  const c2 = Math.max(s.col, e.col);
  const r1 = Math.min(s.row, e.row);
  const r2 = Math.max(s.row, e.row);
  const refs = [];
  for (let r = r1; r <= r2; r += 1) {
    for (let c = c1; c <= c2; c += 1) {
      refs.push(`${COLS[c]}${r}`);
    }
  }
  return refs;
}

function evalCellFormula(sheet, ref, visited = new Set()) {
  const cell = sheet.cells?.[ref];
  if (!cell) return "";
  const raw = String(cell.v ?? "");
  if (!raw.startsWith("=")) return raw;
  if (visited.has(ref)) return "#REF!";
  visited.add(ref);

  let expr = raw.slice(1).trim();

  // SUM / AVERAGE / COUNT
  expr = expr.replace(/\b(SUM|AVERAGE|COUNT)\s*\(\s*([A-La-l]\d+)\s*:\s*([A-La-l]\d+)\s*\)/gi, (_, fn, a, b) => {
    const refs = expandRange(a, b);
    const nums = [];
    for (const r of refs) {
      const val = Number(evalCellFormula(sheet, r, new Set(visited)));
      if (Number.isFinite(val) && String(sheet.cells?.[r]?.v ?? "").trim() !== "") {
        nums.push(val);
      }
    }
    const ufn = fn.toUpperCase();
    if (ufn === "COUNT") return String(nums.length);
    if (nums.length === 0) return "0";
    const sum = nums.reduce((acc, x) => acc + x, 0);
    return ufn === "SUM" ? String(sum) : String(sum / nums.length);
  });

  // 單一儲存格參照
  expr = expr.replace(/\b([A-La-l]\d+)\b/g, (m) => {
    const val = evalCellFormula(sheet, m.toUpperCase(), new Set(visited));
    const num = Number(val);
    return val !== "" && Number.isFinite(num) ? String(num) : "0";
  });

  // 僅允許安全四則運算字元
  if (!/^[0-9+\-*/().\s]+$/.test(expr)) return "#ERR";
  try {
    const res = Function(`"use strict"; return (${expr});`)();
    if (typeof res !== "number" || !Number.isFinite(res)) return "#DIV/0!";
    return Number.isInteger(res) ? String(res) : res.toFixed(2).replace(/\.?0+$/, "");
  } catch {
    return "#ERR";
  }
}

export function initBossExcelController({ toggleBtnEl = null } = {}) {
  let wb = loadWorkbook();
  let isOpen = false;
  let activeCell = "A1";
  let activeTab = "常用";
  let prevTitle = document.title;

  // 建立獨立全螢幕覆蓋層
  const overlay = document.createElement("div");
  overlay.id = "bossExcelOverlay";
  overlay.className = "boss-excel-overlay hidden";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-label", "Project_Schedule_2026.xlsx");
  document.body.appendChild(overlay);

  function getSheet() {
    return wb.sheets[wb.activeSheet] || wb.sheets.Progress_Summary;
  }

  function formatDisplayValue(sheet, ref) {
    const cell = sheet.cells?.[ref];
    if (!cell) return "";
    const val = evalCellFormula(sheet, ref);
    if (val === "") return "";
    const raw = String(cell.v ?? "");
    if (raw.startsWith("=") && /^=\s*[A-L]\d+\s*\/\s*[A-L]\d+\s*$/i.test(raw)) {
      const n = Number(val);
      if (Number.isFinite(n)) return `${(n * 100).toFixed(1)}%`;
    }
    return val;
  }

  function updateStatusSummary() {
    const sheet = getSheet();
    const sumEl = overlay.querySelector("#bossExcelStats");
    if (!sumEl) return;

    const activeVal = Number(evalCellFormula(sheet, activeCell));
    const nums = [];
    for (const [k, cell] of Object.entries(sheet.cells || {})) {
      if (String(cell.v ?? "").trim() === "") continue;
      const v = Number(evalCellFormula(sheet, k));
      if (Number.isFinite(v)) nums.push(v);
    }
    if (Number.isFinite(activeVal) && String(sheet.cells?.[activeCell]?.v ?? "").trim() !== "") {
      const total = nums.reduce((a, b) => a + b, 0);
      const avg = nums.length > 0 ? total / nums.length : 0;
      sumEl.textContent = `平均: ${avg.toFixed(1)}  計數: ${nums.length}  加總: ${total.toFixed(1)}`;
    } else {
      sumEl.textContent = `計數: ${nums.length}`;
    }
  }

  function commitCellEdit(ref, rawValue) {
    const sheet = getSheet();
    const val = String(rawValue ?? "");
    if (!sheet.cells) sheet.cells = {};
    if (val === "" && !sheet.cells[ref]?.b && !sheet.cells[ref]?.a) {
      delete sheet.cells[ref];
    } else {
      sheet.cells[ref] = { ...(sheet.cells[ref] || {}), v: val };
    }
    saveWorkbook(wb);
  }

  function moveSelection(dCol, dRow) {
    const pos = parseCellRef(activeCell);
    if (!pos) return;
    const sheet = getSheet();
    const maxRows = sheet.rowCount || DEFAULT_ROWS;
    const nc = Math.max(0, Math.min(COLS.length - 1, pos.col + dCol));
    const nr = Math.max(1, Math.min(maxRows, pos.row + dRow));
    selectCell(`${COLS[nc]}${nr}`);
  }

  function selectCell(ref) {
    activeCell = ref;
    const sheet = getSheet();
    const nameBox = overlay.querySelector("#bossExcelNameBox");
    const fxInput = overlay.querySelector("#bossExcelFxInput");
    if (nameBox) nameBox.value = ref;
    if (fxInput) fxInput.value = String(sheet.cells?.[ref]?.v ?? "");
    overlay.querySelectorAll("td.boss-td.is-active").forEach((td) => td.classList.remove("is-active"));
    const targetTd = overlay.querySelector(`td.boss-td[data-ref="${ref}"]`);
    if (targetTd) {
      targetTd.classList.add("is-active");
      targetTd.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    updateStatusSummary();
  }

  function startInlineEdit(td, ref, initialKey = null) {
    if (!td || td.querySelector("input.boss-cell-editor")) return;
    const sheet = getSheet();
    const raw = initialKey !== null ? initialKey : String(sheet.cells?.[ref]?.v ?? "");
    const inp = document.createElement("input");
    inp.type = "text";
    inp.className = "boss-cell-editor";
    inp.value = raw;
    td.textContent = "";
    td.appendChild(inp);
    inp.focus();
    if (initialKey === null) inp.select();

    const finish = (moveDir = null) => {
      const nextVal = inp.value;
      commitCellEdit(ref, nextVal);
      renderGridValues();
      selectCell(ref);
      if (moveDir) moveSelection(moveDir.dc, moveDir.dr);
    };

    inp.addEventListener("input", () => {
      const fxInput = overlay.querySelector("#bossExcelFxInput");
      if (fxInput) fxInput.value = inp.value;
    });
    inp.addEventListener("blur", () => finish(null), { once: true });
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        inp.blur();
        moveSelection(0, 1);
      } else if (e.key === "Tab") {
        e.preventDefault();
        inp.blur();
        moveSelection(e.shiftKey ? -1 : 1, 0);
      } else if (e.key === "Escape") {
        e.preventDefault();
        renderGridValues();
        selectCell(ref);
      }
    });
  }

  function renderGridValues() {
    const sheet = getSheet();
    overlay.querySelectorAll("td.boss-td[data-ref]").forEach((td) => {
      const ref = td.getAttribute("data-ref");
      const cell = sheet.cells?.[ref];
      td.textContent = formatDisplayValue(sheet, ref);
      td.style.fontWeight = cell?.b ? "700" : "";
      td.style.textAlign = cell?.a || "";
    });
    updateStatusSummary();
  }

  function exportCsv() {
    const sheet = getSheet();
    const maxRows = sheet.rowCount || DEFAULT_ROWS;
    const lines = [];
    for (let r = 1; r <= maxRows; r += 1) {
      const cols = COLS.map((c) => {
        const val = formatDisplayValue(sheet, `${c}${r}`);
        return `"${String(val).replace(/"/g, '""')}"`;
      });
      lines.push(cols.join(","));
    }
    const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${sheet.label || "Sheet"}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function render() {
    const sheet = getSheet();
    const maxRows = sheet.rowCount || DEFAULT_ROWS;
    const tabs = ["常用", "插入", "版面配置", "公式", "檢視"];
    const headCols = COLS.map((c) => `<th>${c}</th>`).join("");
    let bodyRows = "";
    for (let r = 1; r <= maxRows; r += 1) {
      const tds = COLS.map((c) => {
        const ref = `${c}${r}`;
        const cell = sheet.cells?.[ref];
        const cls = `boss-td${ref === activeCell ? " is-active" : ""}`;
        const style = `${cell?.b ? "font-weight:700;" : ""}${cell?.a ? `text-align:${cell.a};` : ""}`;
        return `<td class="${cls}" data-ref="${ref}" style="${style}">${formatDisplayValue(sheet, ref)}</td>`;
      }).join("");
      bodyRows += `<tr><th class="boss-row-num">${r}</th>${tds}</tr>`;
    }

    const sheetTabsHtml = Object.keys(wb.sheets)
      .map((key) => {
        const active = key === wb.activeSheet ? "is-active" : "";
        return `<button type="button" class="boss-sheet-tab ${active}" data-sheet="${key}">${wb.sheets[key].label}</button>`;
      })
      .join("");

    overlay.innerHTML = `
      <div class="boss-titlebar">
        <div class="boss-title-left">
          <span class="boss-x-icon">X</span>
          <span class="boss-autosave">自動儲存</span>
          <span class="boss-title-doc">Project_Schedule_2026.xlsx - 已儲存</span>
        </div>
        <button type="button" id="bossMobileExitBtn" class="boss-mobile-exit" title="返回（Alt+Q）">✕</button>
      </div>
      <div class="boss-menubar">
        ${tabs.map((t) => `<button type="button" class="boss-menu-tab ${t === activeTab ? "is-active" : ""}" data-ribbon-tab="${t}">${t}</button>`).join("")}
      </div>
      <div class="boss-ribbon">
        <button type="button" class="boss-tool-btn" id="bossBoldBtn" title="粗體"><strong>B</strong></button>
        <button type="button" class="boss-tool-btn" data-align="left" title="靠左對齊">≡ 左</button>
        <button type="button" class="boss-tool-btn" data-align="center" title="置中對齊">≡ 中</button>
        <button type="button" class="boss-tool-btn" data-align="right" title="靠右對齊">≡ 右</button>
        <span class="boss-tool-sep"></span>
        <button type="button" class="boss-tool-btn" id="bossAddRowBtn">+ 新增列</button>
        <button type="button" class="boss-tool-btn" id="bossClearCellBtn">清除儲存格</button>
        <button type="button" class="boss-tool-btn" id="bossExportCsvBtn">匯出 CSV</button>
        <button type="button" class="boss-tool-btn" id="bossResetTplBtn">還原預設範本</button>
      </div>
      <div class="boss-fx-bar">
        <input type="text" id="bossExcelNameBox" class="boss-name-box" value="${activeCell}" readonly aria-label="儲存格位置" />
        <span class="boss-fx-label"><em>f</em><sub>x</sub></span>
        <input type="text" id="bossExcelFxInput" class="boss-fx-input" value="${String(sheet.cells?.[activeCell]?.v ?? "").replace(/"/g, "&quot;")}" aria-label="資料編輯列" />
      </div>
      <div class="boss-grid-wrap" tabindex="0">
        <table class="boss-grid">
          <thead>
            <tr><th class="boss-corner">◢</th>${headCols}</tr>
          </thead>
          <tbody>${bodyRows}</tbody>
        </table>
      </div>
      <div class="boss-statusbar">
        <div class="boss-sheet-tabs">${sheetTabsHtml}</div>
        <div class="boss-status-right">
          <span id="bossExcelStats">就緒</span>
          <span>100%</span>
          <button type="button" id="bossStatusExitBtn" class="boss-status-exit" title="返回系統（Alt+Q）">檢視模式 ✕</button>
        </div>
      </div>
    `;

    bindEvents();
    updateStatusSummary();
  }

  function bindEvents() {
    overlay.querySelector("#bossMobileExitBtn")?.addEventListener("click", () => close());
    overlay.querySelector("#bossStatusExitBtn")?.addEventListener("click", () => close());

    overlay.querySelectorAll("[data-ribbon-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeTab = btn.getAttribute("data-ribbon-tab") || "常用";
        overlay.querySelectorAll("[data-ribbon-tab]").forEach((b) => b.classList.toggle("is-active", b === btn));
      });
    });

    overlay.querySelector("#bossBoldBtn")?.addEventListener("click", () => {
      const sheet = getSheet();
      if (!sheet.cells) sheet.cells = {};
      const cur = sheet.cells[activeCell] || { v: "" };
      sheet.cells[activeCell] = { ...cur, b: !cur.b };
      saveWorkbook(wb);
      renderGridValues();
    });

    overlay.querySelectorAll("[data-align]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sheet = getSheet();
        if (!sheet.cells) sheet.cells = {};
        const cur = sheet.cells[activeCell] || { v: "" };
        sheet.cells[activeCell] = { ...cur, a: btn.getAttribute("data-align") };
        saveWorkbook(wb);
        renderGridValues();
      });
    });

    overlay.querySelector("#bossAddRowBtn")?.addEventListener("click", () => {
      const sheet = getSheet();
      sheet.rowCount = (sheet.rowCount || DEFAULT_ROWS) + 5;
      saveWorkbook(wb);
      render();
    });

    overlay.querySelector("#bossClearCellBtn")?.addEventListener("click", () => {
      const sheet = getSheet();
      if (sheet.cells) delete sheet.cells[activeCell];
      saveWorkbook(wb);
      renderGridValues();
      selectCell(activeCell);
    });

    overlay.querySelector("#bossExportCsvBtn")?.addEventListener("click", exportCsv);

    overlay.querySelector("#bossResetTplBtn")?.addEventListener("click", () => {
      wb = createDefaultWorkbook();
      activeCell = "A1";
      saveWorkbook(wb);
      render();
    });

    overlay.querySelectorAll(".boss-sheet-tab[data-sheet]").forEach((btn) => {
      btn.addEventListener("click", () => {
        wb.activeSheet = btn.getAttribute("data-sheet") || "Progress_Summary";
        activeCell = "A1";
        saveWorkbook(wb);
        render();
      });
    });

    const fxInput = overlay.querySelector("#bossExcelFxInput");
    fxInput?.addEventListener("input", () => {
      commitCellEdit(activeCell, fxInput.value);
      renderGridValues();
    });
    fxInput?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        moveSelection(0, 1);
        overlay.querySelector(".boss-grid-wrap")?.focus();
      }
    });

    const gridWrap = overlay.querySelector(".boss-grid-wrap");
    gridWrap?.addEventListener("click", (e) => {
      const td = e.target.closest("td.boss-td[data-ref]");
      if (!td) return;
      const ref = td.getAttribute("data-ref");
      if (ref === activeCell) {
        startInlineEdit(td, ref);
      } else {
        selectCell(ref);
      }
    });
    gridWrap?.addEventListener("dblclick", (e) => {
      const td = e.target.closest("td.boss-td[data-ref]");
      if (!td) return;
      startInlineEdit(td, td.getAttribute("data-ref"));
    });
    gridWrap?.addEventListener("keydown", (e) => {
      if (e.target.tagName === "INPUT") return;
      if (e.key === "ArrowUp") { e.preventDefault(); moveSelection(0, -1); }
      else if (e.key === "ArrowDown") { e.preventDefault(); moveSelection(0, 1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); moveSelection(-1, 0); }
      else if (e.key === "ArrowRight") { e.preventDefault(); moveSelection(1, 0); }
      else if (e.key === "Enter" || e.key === "F2") {
        e.preventDefault();
        const td = overlay.querySelector(`td.boss-td[data-ref="${activeCell}"]`);
        if (td) startInlineEdit(td, activeCell);
      } else if (e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        commitCellEdit(activeCell, "");
        renderGridValues();
        selectCell(activeCell);
      } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        const td = overlay.querySelector(`td.boss-td[data-ref="${activeCell}"]`);
        if (td) startInlineEdit(td, activeCell, e.key);
      }
    });
  }

  function open() {
    if (isOpen) return;
    isOpen = true;
    prevTitle = document.title;
    document.title = "Project_Schedule_2026.xlsx - Excel";
    render();
    overlay.classList.remove("hidden");
    overlay.querySelector(".boss-grid-wrap")?.focus();
  }

  function close({ preserveTitle = false } = {}) {
    if (!isOpen) return;
    isOpen = false;
    overlay.classList.add("hidden");
    if (!preserveTitle) {
      document.title = prevTitle || "香港賽馬賠率與值博率分析";
    }
  }

  function toggle() {
    if (isOpen) close();
    else open();
  }

  if (toggleBtnEl) {
    toggleBtnEl.addEventListener("click", () => toggle());
  }

  document.addEventListener("keydown", (e) => {
    if (document.body.classList.contains("auth-locked")) return;
    if (e.altKey && (e.key === "q" || e.key === "Q")) {
      e.preventDefault();
      toggle();
    }
  });

  return { open, close, toggle, isOpen: () => isOpen };
}
