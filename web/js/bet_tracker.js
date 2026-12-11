/**
 * 本地個人注單與盈虧記錄器（localStorage 持久化）
 * 與模型理論 ROI 完全分開計算，自動對照馬會官方賽果與派彩結算個人實際淨盈虧與 ROI%。
 */

import { isValidRaceResult } from "./quinella_ref.js?v=20261211j";

const BET_STORAGE_KEY = "hkjc_personal_bets_v1";

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtMoney(val) {
  const n = Number(val || 0);
  return `$${n.toFixed(1).replace(/\.0$/, "")}`;
}

function fmtSigned(val) {
  const n = Number(val || 0);
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toFixed(1).replace(/\.0$/, "")}`;
}

export function loadPersonalBets() {
  try {
    const raw = localStorage.getItem(BET_STORAGE_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

export function savePersonalBets(bets) {
  try {
    localStorage.setItem(BET_STORAGE_KEY, JSON.stringify(bets));
  } catch {
    // ignore quota error
  }
}

function settleBetAgainstDataset(bet, dataset) {
  if (!dataset || (dataset.raceday?.date || "") !== bet.raceday_date) {
    return { status: "unmatched", payout: null, net: null, label: "其他賽馬日" };
  }
  const race = (dataset.races || []).find((r) => Number(r.race_no) === Number(bet.race_no));
  if (!isValidRaceResult(race)) {
    return { status: "pending", payout: null, net: null, label: "待開跑／未結算" };
  }

  const stake = Number(bet.stake || 0);
  const sno = Number(bet.saddle_no);
  const actual = race.actual_result;
  const top3 = actual.top3 || [];
  const winDivs = actual.dividends?.win || [];
  const placeDivs = actual.dividends?.place || [];

  if (bet.bet_type === "PLA") {
    const divHit = placeDivs.find((d) => Number(d.saddle_no) === sno);
    if (divHit && Number(divHit.payout_per_10) > 0) {
      const payout = (stake / 10) * Number(divHit.payout_per_10);
      return { status: "won", payout, net: payout - stake, label: `命中位置 (${fmtMoney(payout)})` };
    }
    const inTop3 = top3.some((x) => Number(x.saddle_no) === sno);
    if (inTop3 && Number(bet.odds) > 1) {
      const payout = stake * Number(bet.odds);
      return { status: "won", payout, net: payout - stake, label: `命中位置 (${fmtMoney(payout)})` };
    }
    return { status: "lost", payout: 0, net: -stake, label: "未中" };
  }

  // WIN 獨贏
  const winHit = winDivs.find((d) => Number(d.saddle_no) === sno);
  if (winHit && Number(winHit.payout_per_10) > 0) {
    const payout = (stake / 10) * Number(winHit.payout_per_10);
    return { status: "won", payout, net: payout - stake, label: `命中頭馬 (${fmtMoney(payout)})` };
  }
  const isWinner = top3.some((x) => x.rank === 1 && Number(x.saddle_no) === sno);
  if (isWinner && Number(bet.odds) > 1) {
    const payout = stake * Number(bet.odds);
    return { status: "won", payout, net: payout - stake, label: `命中頭馬 (${fmtMoney(payout)})` };
  }
  return { status: "lost", payout: 0, net: -stake, label: "未中" };
}

export function initBetTrackerController({
  sectionEl,
  getContext,
  isExpanded = () => false,
  onToggleExpand = null,
}) {
  let bets = loadPersonalBets();
  let scope = "raceday"; // 'race' | 'raceday' | 'all'
  let defaultStake = 100;

  function addBet({ horse, betType = "WIN", stake = defaultStake, tag = "模擬" }) {
    const ctx = getContext();
    if (!ctx?.dataset || !ctx?.race || !horse) return;
    const cleanStake = Math.max(10, Number(stake) || 100);
    defaultStake = cleanStake;

    const odds =
      betType === "PLA"
        ? (typeof horse.place_odds === "number" && horse.place_odds > 1 ? horse.place_odds : null)
        : (typeof horse.win_odds === "number" && horse.win_odds > 1 ? horse.win_odds : null);

    const record = {
      id: `b_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      created_at: new Date().toISOString(),
      raceday_date: ctx.dataset.raceday?.date || "",
      venue_name: ctx.dataset.raceday?.venue_name || "",
      race_no: ctx.race.race_no,
      saddle_no: horse.saddle_no,
      horse_name: horse.horse_name,
      bet_type: betType === "PLA" ? "PLA" : "WIN",
      stake: cleanStake,
      odds,
      tag: tag === "實戰" ? "實戰" : "模擬",
    };

    bets.unshift(record);
    savePersonalBets(bets);
    if (typeof onToggleExpand === "function" && !isExpanded()) {
      onToggleExpand(true);
    }
    render();
  }

  function removeBet(id) {
    bets = bets.filter((b) => b.id !== id);
    savePersonalBets(bets);
    render();
  }

  function clearScopedBets() {
    const ctx = getContext();
    const curDate = ctx?.dataset?.raceday?.date || "";
    const curRaceNo = ctx?.race?.race_no;
    if (scope === "race") {
      bets = bets.filter((b) => !(b.raceday_date === curDate && Number(b.race_no) === Number(curRaceNo)));
    } else if (scope === "raceday") {
      bets = bets.filter((b) => b.raceday_date !== curDate);
    } else {
      bets = [];
    }
    savePersonalBets(bets);
    render();
  }

  function render() {
    if (!sectionEl) return;
    const ctx = getContext();
    const dataset = ctx?.dataset;
    const race = ctx?.race;
    if (!dataset || !race) {
      sectionEl.classList.add("hidden");
      return;
    }
    sectionEl.classList.remove("hidden");

    const curDate = dataset.raceday?.date || "";
    const curRaceNo = race.race_no;
    const activeHorses = (race.horses || []).filter((h) => !h.scratched);

    const scopedBets = bets.filter((b) => {
      if (scope === "race") return b.raceday_date === curDate && Number(b.race_no) === Number(curRaceNo);
      if (scope === "raceday") return b.raceday_date === curDate;
      return true;
    });

    let settledCount = 0;
    let wonCount = 0;
    let settledStake = 0;
    let settledPayout = 0;
    let totalStakeAll = 0;

    const settledRows = scopedBets.map((b) => {
      const s = settleBetAgainstDataset(b, dataset);
      totalStakeAll += Number(b.stake || 0);
      if (s.status === "won" || s.status === "lost") {
        settledCount += 1;
        if (s.status === "won") wonCount += 1;
        settledStake += Number(b.stake || 0);
        settledPayout += Number(s.payout || 0);
      }
      return { bet: b, settlement: s };
    });

    const netPL = settledPayout - settledStake;
    const roiText = settledStake > 0 ? `${netPL >= 0 ? "+" : ""}${((netPL / settledStake) * 100).toFixed(1)}%` : "--";
    const plCls = netPL > 0 ? "pl-pos" : netPL < 0 ? "pl-neg" : "";

    const horseOptionsHtml = activeHorses
      .map(
        (h) =>
          `<option value="${h.saddle_no}">${h.saddle_no}號 ${esc(h.horse_name)}（獨贏 ${h.win_odds ?? "--"}${h.place_odds ? ` / 位置 ${h.place_odds}` : ""}）</option>`
      )
      .join("");

    const rowsHtml =
      settledRows.length > 0
        ? settledRows
            .map(({ bet, settlement }) => {
              const stCls =
                settlement.status === "won"
                  ? "bet-st-won"
                  : settlement.status === "lost"
                    ? "bet-st-lost"
                    : "bet-st-pending";
              const netStr =
                settlement.net !== null && settlement.net !== undefined
                  ? `<span class="${settlement.net >= 0 ? "pl-pos" : "pl-neg"} num">${fmtSigned(settlement.net)}</span>`
                  : "--";
              return `
                <tr>
                  <td class="num">${esc(bet.raceday_date.slice(5))} R${bet.race_no}</td>
                  <td><strong>${bet.saddle_no}號 ${esc(bet.horse_name)}</strong> <span class="bet-tag-chip">${esc(bet.tag)}</span></td>
                  <td>${bet.bet_type === "PLA" ? "位置" : "獨贏"}</td>
                  <td class="num">${bet.odds ? Number(bet.odds).toFixed(1) : "--"}</td>
                  <td class="num">${fmtMoney(bet.stake)}</td>
                  <td><span class="bet-status ${stCls}">${esc(settlement.label)}</span></td>
                  <td>${netStr}</td>
                  <td><button type="button" class="bet-del-btn" data-del-bet="${esc(bet.id)}" title="刪除此筆注單">&times;</button></td>
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="8" style="text-align:center;color:#64748b;padding:14px;">尚未加入個人注單；可於上方直接新增，或點擊排位表各駒「+記注」快速記錄。</td></tr>`;

    const expanded = Boolean(isExpanded());
    const dayBetsCount = bets.filter((b) => b.raceday_date === curDate).length;
    const toggleSummaryText =
      bets.length > 0
        ? `已記錄 ${bets.length} 筆（本日 ${dayBetsCount} 筆）${settledStake > 0 ? `｜${fmtSigned(netPL)}` : ""}`
        : "尚無記錄";

    sectionEl.classList.toggle("is-expanded", expanded);
    sectionEl.innerHTML = `
      <button
        type="button"
        class="section-toggle-bar section-toggle-bar-flush"
        id="betTrackerToggleBtn"
        aria-expanded="${expanded ? "true" : "false"}"
        aria-controls="betTrackerBody"
      >
        <span class="section-toggle-left">
          <span class="section-toggle-caret" aria-hidden="true">${expanded ? "▾" : "▸"}</span>
          <span class="section-toggle-label">${expanded ? "收摺個人注單與實際盈虧記錄器" : "展開個人注單與實際盈虧記錄器"}</span>
        </span>
        <span class="section-inline-summary num">${esc(toggleSummaryText)}</span>
      </button>

      <div id="betTrackerBody" class="collapsible-section-body collapsible-card-body ${expanded ? "" : "hidden"}">
        <div class="bet-tracker-head">
          <div>
            <h3>個人注單與實際盈虧記錄器（本機 localStorage）</h3>
            <p class="bet-tracker-sub">獨立於模型理論 ROI，自動對照馬會官方賽果派彩結算個人模擬／實戰淨盈虧</p>
          </div>
          <div class="bet-scope-bar">
            <div class="segmented segmented-sm" role="group" aria-label="注單範圍">
              <button type="button" class="seg-btn ${scope === "race" ? "active" : ""}" data-bet-scope="race">本場 (R${curRaceNo})</button>
              <button type="button" class="seg-btn ${scope === "raceday" ? "active" : ""}" data-bet-scope="raceday">本日 (${curDate.slice(5)})</button>
              <button type="button" class="seg-btn ${scope === "all" ? "active" : ""}" data-bet-scope="all">全部 (${bets.length})</button>
            </div>
            ${scopedBets.length > 0 ? `<button type="button" class="btn btn-outline btn-sm" id="betClearScopedBtn">清空此範圍</button>` : ""}
          </div>
        </div>

        <div class="bet-summary-grid">
          <div class="bet-stat-box">
            <span>個人總注數 / 已結算</span>
            <strong class="num">${scopedBets.length} 注 / ${settledCount} 注（中 ${wonCount}）</strong>
          </div>
          <div class="bet-stat-box">
            <span>總投入 / 已結算投入</span>
            <strong class="num">${fmtMoney(totalStakeAll)} / ${fmtMoney(settledStake)}</strong>
          </div>
          <div class="bet-stat-box">
            <span>官方派彩總額</span>
            <strong class="num">${fmtMoney(settledPayout)}</strong>
          </div>
          <div class="bet-stat-box">
            <span>個人實際淨盈虧 / ROI</span>
            <strong class="num ${plCls}">${settledStake > 0 ? `${fmtSigned(netPL)} (${roiText})` : "--"}</strong>
          </div>
        </div>

        <form id="betAddForm" class="bet-add-form">
          <select id="betHorseSelect" class="select-input select-sm" aria-label="選擇馬匹">${horseOptionsHtml}</select>
          <select id="betTypeSelect" class="select-input select-sm" aria-label="彩池">
            <option value="WIN">獨贏 (WIN)</option>
            <option value="PLA">位置 (PLA)</option>
          </select>
          <select id="betTagSelect" class="select-input select-sm" aria-label="性質">
            <option value="模擬">模擬</option>
            <option value="實戰">實戰</option>
          </select>
          <label class="bet-stake-wrap">
            <span>注額 HK$</span>
            <input id="betStakeInput" type="number" min="10" step="10" value="${defaultStake}" class="bet-stake-input num" />
          </label>
          <button type="submit" class="btn btn-primary btn-sm">+ 加入個人注單</button>
        </form>

        <div class="table-scroll">
          <table class="mini-runs-table bet-list-table">
            <thead>
              <tr>
                <th>場次</th>
                <th>馬匹／性質</th>
                <th>彩池</th>
                <th>賠率</th>
                <th>投入</th>
                <th>結算狀態</th>
                <th>淨盈虧</th>
                <th></th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    `;

    const toggleBtn = sectionEl.querySelector("#betTrackerToggleBtn");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        if (typeof onToggleExpand === "function") {
          onToggleExpand(!isExpanded());
        }
        render();
      });
    }

    sectionEl.querySelectorAll("button[data-bet-scope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        scope = btn.dataset.betScope;
        render();
      });
    });

    const clearBtn = sectionEl.querySelector("#betClearScopedBtn");
    if (clearBtn) {
      clearBtn.addEventListener("click", clearScopedBets);
    }

    const form = sectionEl.querySelector("#betAddForm");
    if (form) {
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        const sno = Number(sectionEl.querySelector("#betHorseSelect")?.value);
        const horse = activeHorses.find((h) => h.saddle_no === sno);
        const betType = sectionEl.querySelector("#betTypeSelect")?.value || "WIN";
        const tag = sectionEl.querySelector("#betTagSelect")?.value || "模擬";
        const stake = Number(sectionEl.querySelector("#betStakeInput")?.value || defaultStake);
        if (horse) addBet({ horse, betType, stake, tag });
      });
    }

    sectionEl.querySelectorAll("button[data-del-bet]").forEach((btn) => {
      btn.addEventListener("click", () => removeBet(btn.dataset.delBet));
    });
  }

  return {
    addBet,
    render,
    getBetsCount: () => bets.length,
  };
}
