/**
 * Standalone Full-Screen Editable Simulated Excel Mode
 * - Completely isolated from business data; persisted in localStorage ("hkjc_boss_excel_v3")
 * - Supports A-L x 1-35 editable grid, formulas (=SUM/AVERAGE/COUNT/+ - * /), 3 sheets, CSV export, Alt+Q toggle
 */

const STORAGE_KEY = "hkjc_boss_excel_v3";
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
          A1: { v: "2026 Master Works & Coordination Progress Schedule", b: true },
          A2: { v: "Division: Engineering & Site Coordination", b: false },
          D2: { v: "Review Cycle: Bi-Weekly", b: false },
          A4: { v: "Item", b: true, a: "center" },
          B4: { v: "Work Package", b: true },
          C4: { v: "Trade / Dept", b: true, a: "center" },
          D4: { v: "Planned Start", b: true, a: "center" },
          E4: { v: "Target Finish", b: true, a: "center" },
          F4: { v: "Progress (%)", b: true, a: "right" },
          G4: { v: "Status", b: true, a: "center" },
          H4: { v: "Remarks", b: true },
          A5: { v: "WP-01", a: "center" },
          B5: { v: "Site Hoarding & Traffic Diversion Setup" },
          C5: { v: "Civil / Logistics", a: "center" },
          D5: { v: "2026-10-05", a: "center" },
          E5: { v: "2026-11-15", a: "center" },
          F5: { v: "100", a: "right" },
          G5: { v: "Completed", a: "center" },
          H5: { v: "Signed off by site inspector" },
          A6: { v: "WP-02", a: "center" },
          B6: { v: "Underground Utility Detection & Trial Pits" },
          C6: { v: "Geotech / Survey", a: "center" },
          D6: { v: "2026-10-18", a: "center" },
          E6: { v: "2026-12-20", a: "center" },
          F6: { v: "90", a: "right" },
          G6: { v: "In Progress", a: "center" },
          H6: { v: "2 pits pending utility clearance" },
          A7: { v: "WP-03", a: "center" },
          B7: { v: "Foundation Piling & Cap Concrete Pour" },
          C7: { v: "Structural", a: "center" },
          D7: { v: "2026-11-02", a: "center" },
          E7: { v: "2027-01-30", a: "center" },
          F7: { v: "72", a: "right" },
          G7: { v: "In Progress", a: "center" },
          H7: { v: "Cube test batch #14 passed" },
          A8: { v: "WP-04", a: "center" },
          B8: { v: "MEP Riser & Chiller Plant Shop Drawings" },
          C8: { v: "MEP / BIM", a: "center" },
          D8: { v: "2026-11-10", a: "center" },
          E8: { v: "2026-12-28", a: "center" },
          F8: { v: "85", a: "right" },
          G8: { v: "Under Review", a: "center" },
          H8: { v: "Awaiting consultant Rev.C comment" },
          A9: { v: "WP-05", a: "center" },
          B9: { v: "Fire Services & LV Switchboard Submission" },
          C9: { v: "E&M", a: "center" },
          D9: { v: "2026-11-24", a: "center" },
          E9: { v: "2027-02-12", a: "center" },
          F9: { v: "55", a: "right" },
          G9: { v: "In Progress", a: "center" },
          H9: { v: "Long-lead switchgear PO issued" },
          A10: { v: "WP-06", a: "center" },
          B10: { v: "Facade Curtain Wall Wind Load Mockup" },
          C10: { v: "Facade", a: "center" },
          D10: { v: "2026-12-01", a: "center" },
          E10: { v: "2027-02-28", a: "center" },
          F10: { v: "40", a: "right" },
          G10: { v: "Scheduled", a: "center" },
          H10: { v: "Lab slot booked for Jan W2" },
          B12: { v: "Overall Average Progress (%)", b: true },
          F12: { v: "=AVERAGE(F5:F10)", b: true, a: "right" },
          B13: { v: "Active Work Packages", b: true },
          F13: { v: "=COUNT(F5:F10)", a: "right" },
        },
      },
      Cost_Tracker: {
        label: "Cost_Tracker",
        rowCount: DEFAULT_ROWS,
        cells: {
          A1: { v: "Q4 Material & Subcontract Cost Breakdown (HKD)", b: true },
          A3: { v: "Ref No.", b: true, a: "center" },
          B3: { v: "Description", b: true },
          C3: { v: "Unit", b: true, a: "center" },
          D3: { v: "Qty", b: true, a: "right" },
          E3: { v: "Unit Rate (HKD)", b: true, a: "right" },
          F3: { v: "Amount (HKD)", b: true, a: "right" },
          G3: { v: "Budget (HKD)", b: true, a: "right" },
          H3: { v: "Variance (HKD)", b: true, a: "right" },
          A4: { v: "MAT-101", a: "center" },
          B4: { v: "Grade 45D Ready-Mix Concrete Supply" },
          C4: { v: "m3", a: "center" },
          D4: { v: "240", a: "right" },
          E4: { v: "1180", a: "right" },
          F4: { v: "=D4*E4", a: "right" },
          G4: { v: "300000", a: "right" },
          H4: { v: "=G4-F4", a: "right" },
          A5: { v: "MAT-102", a: "center" },
          B5: { v: "High-Yield Deformed Steel Rebar (T25)" },
          C5: { v: "tonne", a: "center" },
          D5: { v: "38", a: "right" },
          E5: { v: "6450", a: "right" },
          F5: { v: "=D5*E5", a: "right" },
          G5: { v: "260000", a: "right" },
          H5: { v: "=G5-F5", a: "right" },
          A6: { v: "SUB-201", a: "center" },
          B6: { v: "Temporary Shoring & Sheet Piling Works" },
          C6: { v: "m2", a: "center" },
          D6: { v: "420", a: "right" },
          E6: { v: "920", a: "right" },
          F6: { v: "=D6*E6", a: "right" },
          G6: { v: "400000", a: "right" },
          H6: { v: "=G6-F6", a: "right" },
          A7: { v: "SUB-202", a: "center" },
          B7: { v: "MEP Pre-Fabricated Pipe Rack Installation" },
          C7: { v: "lot", a: "center" },
          D7: { v: "12", a: "right" },
          E7: { v: "14500", a: "right" },
          F7: { v: "=D7*E7", a: "right" },
          G7: { v: "185000", a: "right" },
          H7: { v: "=G7-F7", a: "right" },
          A8: { v: "LAB-301", a: "center" },
          B8: { v: "Site Surveying & Non-Destructive Testing" },
          C8: { v: "visit", a: "center" },
          D8: { v: "16", a: "right" },
          E8: { v: "4200", a: "right" },
          F8: { v: "=D8*E8", a: "right" },
          G8: { v: "75000", a: "right" },
          H8: { v: "=G8-F8", a: "right" },
          B10: { v: "Total (HKD)", b: true },
          F10: { v: "=SUM(F4:F8)", b: true, a: "right" },
          G10: { v: "=SUM(G4:G8)", b: true, a: "right" },
          H10: { v: "=SUM(H4:H8)", b: true, a: "right" },
        },
      },
      Scratchpad: {
        label: "Scratchpad",
        rowCount: DEFAULT_ROWS,
        cells: {
          A1: { v: "Working Notes & Ad-hoc Calculations", b: true },
          A2: { v: "Enter values or formulas (e.g. =SUM(A4:A8))", b: false },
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
    // Ignore corrupted storage
  }
  return createDefaultWorkbook();
}

function saveWorkbook(wb) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(wb));
  } catch {
    // Ignore quota errors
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

  expr = expr.replace(/\b([A-La-l]\d+)\b/g, (m) => {
    const val = evalCellFormula(sheet, m.toUpperCase(), new Set(visited));
    const num = Number(val);
    return val !== "" && Number.isFinite(num) ? String(num) : "0";
  });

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
  let activeTab = "Home";
  let prevTitle = document.title;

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
      sumEl.textContent = `Ready  |  Average: ${avg.toFixed(1)}  Count: ${nums.length}  Sum: ${total.toFixed(1)}`;
    } else {
      sumEl.textContent = `Ready  |  Count: ${nums.length}`;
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
    const tabs = ["File", "Home", "Insert", "Page Layout", "Formulas", "Data", "Review", "View"];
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
          <span class="boss-autosave">AutoSave On</span>
          <span class="boss-title-doc">Project_Schedule_2026.xlsx - Saved</span>
        </div>
        <button type="button" id="bossMobileExitBtn" class="boss-mobile-exit" title="Close (Alt+Q)">✕</button>
      </div>
      <div class="boss-menubar">
        ${tabs.map((t) => `<button type="button" class="boss-menu-tab ${t === activeTab ? "is-active" : ""}" data-ribbon-tab="${t}">${t}</button>`).join("")}
      </div>
      <div class="boss-ribbon">
        <button type="button" class="boss-tool-btn" id="bossBoldBtn" title="Bold"><strong>B</strong> Bold</button>
        <button type="button" class="boss-tool-btn" data-align="left" title="Align Left">Align Left</button>
        <button type="button" class="boss-tool-btn" data-align="center" title="Align Center">Align Center</button>
        <button type="button" class="boss-tool-btn" data-align="right" title="Align Right">Align Right</button>
        <span class="boss-tool-sep"></span>
        <button type="button" class="boss-tool-btn" id="bossAddRowBtn" title="Insert Row">+ Insert Row</button>
        <button type="button" class="boss-tool-btn" id="bossClearCellBtn" title="Clear Cell">Clear Cell</button>
        <button type="button" class="boss-tool-btn" id="bossExportCsvBtn" title="Export CSV">Export CSV</button>
        <button type="button" class="boss-tool-btn" id="bossResetTplBtn" title="Reset Default Template">Reset Default</button>
      </div>
      <div class="boss-fx-bar">
        <input type="text" id="bossExcelNameBox" class="boss-name-box" value="${activeCell}" readonly aria-label="Name Box" />
        <span class="boss-fx-label"><em>f</em><sub>x</sub></span>
        <input type="text" id="bossExcelFxInput" class="boss-fx-input" value="${String(sheet.cells?.[activeCell]?.v ?? "").replace(/"/g, "&quot;")}" aria-label="Formula Bar" />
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
          <span id="bossExcelStats">Ready</span>
          <span>100%</span>
          <button type="button" id="bossStatusExitBtn" class="boss-status-exit" title="Normal View (Alt+Q)">Normal ✕</button>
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
        activeTab = btn.getAttribute("data-ribbon-tab") || "Home";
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
