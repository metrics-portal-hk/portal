/**
 * 已完賽場次覆盤（賽後回顧）計算與渲染模組
 * 採用實證驗證「P1b 止血注碼規則」與馬會官方派彩結算：
 * - 模型預測首選：僅於獨贏 < 6.0x 時下注 $10 獨贏 ＋ $30 位置（若 >= 6.0x 則列「高賠首選・建議觀望」$0）
 * - 正值博率策略（篩選上限前 2 名；覆盤僅投 EV 最高 1 匹）：< 15.0x 下注 $10W+$30P；15.0–35.0x 嚴格純位置 $0W+$30P
 * - 半冷高值博策略（篩選上限前 3 名）：< 15.0x 下注 $10W+$30P；15.0–35.0x 嚴格純位置 $0W+$30P；同場總注碼封頂 $120
 * - 少馬只派2位（出賽馬匹 <= 6 匹）：所有位置注碼自動轉為純獨贏
 */

import { evaluateRace } from "./ev_engine.js?v=20261211g";

function normalizeHorseName(name) {
  return String(name ?? "")
    .replace(/\s*\([A-Z0-9]+\)\s*$/i, "")
    .replace(/[\s・·\-_.'’"()（）]+/g, "")
    .trim()
    .toUpperCase();
}

/**
 * 前端最後防線：核對賽果頭三名馬號與馬名是否確實存在於本場排位表 horses，防止跨日錯配顯示錯誤覆盤／派彩
 */
export function isValidRaceResult(race) {
  if (!race || race.is_finished !== true || !race.actual_result) return false;
  const top3 = race.actual_result.top3;
  if (!Array.isArray(top3) || top3.length === 0) return false;
  const horses = race.horses || [];
  if (horses.length === 0) return false;

  const bySaddle = new Map();
  for (const h of horses) {
    if (h?.saddle_no != null) bySaddle.set(Number(h.saddle_no), h);
  }

  for (const entry of top3) {
    if (!entry || entry.saddle_no == null) return false;
    const cardHorse = bySaddle.get(Number(entry.saddle_no));
    if (!cardHorse) return false;
    const resName = normalizeHorseName(entry.horse_name);
    const cardName = normalizeHorseName(cardHorse.horse_name);
    if (!resName || !cardName || resName !== cardName) return false;
  }
  return true;
}

const UNIT_STAKE = 10; // 香港賽馬會每注 $10 基本單位
const LONGSHOT_BUDGET_CAP = 120;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtMoney(val) {
  const num = Number(val || 0);
  return `$${num.toFixed(1).replace(/\.0$/, "")}`;
}

function fmtSignedMoney(val) {
  const num = Number(val || 0);
  const sign = num > 0 ? "+" : num < 0 ? "-" : "";
  return `${sign}$${Math.abs(num).toFixed(1).replace(/\.0$/, "")}`;
}

function fmtRoi(stake, payout) {
  if (!stake || stake <= 0) return "--";
  const roi = ((payout - stake) / stake) * 100;
  return `${roi >= 0 ? "+" : ""}${roi.toFixed(1)}%`;
}

/**
 * 評估單場「模型預測首選（策略 A）」是否符合實際投注條件（P1b：獨贏 < 6.0x 且出賽數 > 0）
 * 作為分頁亮燈與覆盤／注碼結算的唯一共同判定邏輯（Single Source of Truth）
 */
export function evaluateModelTopPickBet(evaluatedList) {
  const active = (evaluatedList || []).filter((x) => !x?.horse?.scratched);
  const fieldSize = active.length;
  const item = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0] || null;
  const rawOdds = item?.effectiveOdds ?? null;
  const oddsNum = rawOdds !== null && rawOdds !== undefined ? Number(rawOdds) : NaN;
  const qualified = Boolean(item && Number.isFinite(oddsNum) && oddsNum > 0 && oddsNum < 6.0);
  const winStake = qualified ? (fieldSize <= 6 ? 40 : 10) : 0;
  const placeStake = qualified ? (fieldSize <= 6 ? 0 : 30) : 0;
  const stake = winStake + placeStake;
  return {
    item,
    fieldSize,
    odds: Number.isFinite(oddsNum) ? oddsNum : null,
    qualified,
    winStake,
    placeStake,
    stake,
    isBettable: stake > 0,
  };
}

/**
 * 依據 P1b 規則計算單一組合之動態 W/P 投入與官方派彩（支援 15x+ 純位置、<=6 匹轉獨贏及單場預算封頂）
 */
function evaluateP1bBasket(
  entries,
  winnerSaddles,
  top3Saddles,
  winPayoutMap,
  placePayoutMap,
  { fieldSize = 12, budgetCap = Infinity } = {}
) {
  const placeToWin = fieldSize <= 6;
  let winStake = 0;
  let placeStake = 0;
  let winPayout = 0;
  let placePayout = 0;
  let winHits = 0;
  let placeHits = 0;
  let top3Hits = 0;
  let usedBudget = 0;
  const settledItems = [];

  for (const item of entries) {
    const sno = item.horse.saddle_no;
    const odds = Number(item.effectiveOdds || 0);
    let wUnits = 0;
    let pUnits = 0;

    if (odds >= 15.0) {
      // 15.0x+ 冷門獨贏禁區：嚴格純位置 $0W + $30P（少馬 <=6 轉純獨贏 $30W）
      if (placeToWin) {
        wUnits = 3;
      } else {
        pUnits = 3;
      }
    } else {
      // < 15.0x：$10W + $30P（少馬 <=6 轉純獨贏 $40W）
      if (placeToWin) {
        wUnits = 4;
      } else {
        wUnits = 1;
        pUnits = 3;
      }
    }

    const plannedStake = (wUnits + pUnits) * UNIT_STAKE;
    if (usedBudget + plannedStake > budgetCap) {
      const rem = budgetCap - usedBudget;
      if (rem >= 30 && !placeToWin) {
        wUnits = 0;
        pUnits = 3;
      } else {
        continue;
      }
    }
    usedBudget += (wUnits + pUnits) * UNIT_STAKE;

    winStake += wUnits * UNIT_STAKE;
    placeStake += pUnits * UNIT_STAKE;

    const isWinner = winnerSaddles.has(sno);
    const placeDiv = placePayoutMap.get(sno) || 0;
    const isPlacePaid = placeDiv > 0;

    if (isWinner && wUnits > 0) {
      winHits += 1;
      winPayout += wUnits * (winPayoutMap.get(sno) || 0);
    } else if (isWinner) {
      winHits += 1;
    }

    if (isPlacePaid && pUnits > 0) {
      placeHits += 1;
      placePayout += pUnits * placeDiv;
    } else if (isPlacePaid) {
      placeHits += 1;
    }

    if (top3Saddles.has(sno)) {
      top3Hits += 1;
    }

    const stakeTag =
      wUnits > 0 && pUnits > 0
        ? `$${wUnits * 10}W+$${pUnits * 10}P`
        : wUnits > 0
          ? `純獨贏 $${wUnits * 10}W`
          : `純位 $${pUnits * 10}P`;

    settledItems.push({ item, wUnits, pUnits, stakeTag });
  }

  const stake = winStake + placeStake;
  const payout = Number((winPayout + placePayout).toFixed(1));
  return {
    items: settledItems.map((x) => x.item),
    settledItems,
    count: settledItems.length,
    winStake,
    placeStake,
    stake,
    winPayout: Number(winPayout.toFixed(1)),
    placePayout: Number(placePayout.toFixed(1)),
    payout,
    profit: Number((payout - stake).toFixed(1)),
    winHits,
    placeHits,
    top3Hits,
  };
}

/**
 * 計算單場已完賽賽事的 P1b 覆盤指標
 */
export function computeRaceReview(race, evaluatedList) {
  if (!isValidRaceResult(race)) return null;

  const actual = race.actual_result;
  const top3 = actual.top3 || [];
  const winDivs = actual.dividends?.win || [];
  const placeDivs = actual.dividends?.place || [];
  const quinellaDivs = actual.dividends?.quinella || [];

  const winnerSaddles = new Set(top3.filter((x) => x.rank === 1).map((x) => x.saddle_no));
  const top3Saddles = new Set(top3.map((x) => x.saddle_no));

  const winPayoutMap = new Map();
  for (const d of winDivs) {
    if (d.saddle_no != null) winPayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }
  for (const w of top3.filter((x) => x.rank === 1)) {
    if (!winPayoutMap.has(w.saddle_no) && w.win_odds) {
      winPayoutMap.set(w.saddle_no, Number((w.win_odds * UNIT_STAKE).toFixed(1)));
    }
  }

  const placePayoutMap = new Map();
  for (const d of placeDivs) {
    if (d.saddle_no != null) placePayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }

  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const topPickDecision = evaluateModelTopPickBet(evaluatedList);
  const fieldSize = topPickDecision.fieldSize;
  const topPick = topPickDecision.item;
  const topPickQualified = topPickDecision.qualified;

  const positiveEvList = active
    .filter((x) => x.isPositiveEv)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 2);
  const longshotList = active
    .filter((x) => x.isLongshotValue)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 3);

  // 1. 模型預測首選：僅於 < 6.0x 時下注（$10W + $30P）；>= 6.0x 則建議觀望（$0）
  const topPickBasket = evaluateP1bBasket(
    topPickDecision.isBettable ? [topPick] : [],
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap,
    { fieldSize }
  );
  const topPickRank = topPick?.horse?.actual_result?.rank ?? null;
  const topPickStats = {
    ...topPickBasket,
    item: topPick,
    qualified: topPickQualified,
    hitWin: topPick ? winnerSaddles.has(topPick.horse.saddle_no) : false,
    hitPlace: topPick ? (placePayoutMap.get(topPick.horse.saddle_no) || 0) > 0 : false,
    hitTop3: topPick ? top3Saddles.has(topPick.horse.saddle_no) : false,
    actualRank: topPickRank,
  };

  // 2. 正值博率策略：名單顯示最多 2 匹，覆盤僅投注 EV 最高第 1 匹（套用 15x+ 純位置止血）
  const topEvPick = positiveEvList.length > 0 ? [positiveEvList[0]] : [];
  const evBasket = evaluateP1bBasket(
    topEvPick,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap,
    { fieldSize }
  );
  const evStats = {
    ...evBasket,
    displayItems: positiveEvList,
    betItem: topEvPick[0] || null,
  };

  // 3. 半冷高值博策略：保留前 3 匹並套用 15x+ 純位置 + 單場 $120 總預算封頂
  const longshotStats = evaluateP1bBasket(
    longshotList,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap,
    { fieldSize, budgetCap: LONGSHOT_BUDGET_CAP }
  );

  return {
    fieldSize,
    top3,
    winDivs,
    placeDivs,
    quinellaDivs,
    winPayoutMap,
    placePayoutMap,
    topPickStats,
    evStats,
    longshotStats,
  };
}

/**
 * 彙總授權範圍內已完賽場次的模型覆盤累計績效（preview 權限嚴格限制僅計算頭兩場）
 */
export function computeRacedayReviewSummary(
  races,
  weights,
  temperature,
  useDynamicModule = false,
  maxAllowedRaceNo = Infinity
) {
  const scopedRaces = (races || []).filter((r) => Number(r.race_no) <= maxAllowedRaceNo);

  let finishedCount = 0;
  let topPickWinHits = 0;
  let topPickPlaceHits = 0;
  let topPickTop3Hits = 0;
  let topPickWinStake = 0;
  let topPickPlaceStake = 0;
  let topPickStake = 0;
  let topPickPayout = 0;
  let topPickBets = 0;

  let evWinStake = 0;
  let evPlaceStake = 0;
  let evStake = 0;
  let evPayout = 0;
  let evWinHits = 0;
  let evPlaceHits = 0;
  let evBets = 0;

  let lsWinStake = 0;
  let lsPlaceStake = 0;
  let lsStake = 0;
  let lsPayout = 0;
  let lsWinHits = 0;
  let lsPlaceHits = 0;
  let lsBets = 0;

  for (const race of scopedRaces) {
    if (!isValidRaceResult(race)) continue;
    const evaluated = evaluateRace(
      race,
      weights,
      temperature,
      race.going_category || "fast",
      useDynamicModule
    );
    const rev = computeRaceReview(race, evaluated);
    if (!rev) continue;

    finishedCount += 1;
    topPickWinStake += rev.topPickStats.winStake;
    topPickPlaceStake += rev.topPickStats.placeStake;
    topPickStake += rev.topPickStats.stake;
    topPickPayout += rev.topPickStats.payout;
    if (rev.topPickStats.qualified) {
      topPickBets += 1;
      if (rev.topPickStats.hitWin) topPickWinHits += 1;
      if (rev.topPickStats.hitPlace) topPickPlaceHits += 1;
      if (rev.topPickStats.hitTop3) topPickTop3Hits += 1;
    }

    evWinStake += rev.evStats.winStake;
    evPlaceStake += rev.evStats.placeStake;
    evStake += rev.evStats.stake;
    evPayout += rev.evStats.payout;
    evWinHits += rev.evStats.winHits;
    evPlaceHits += rev.evStats.placeHits;
    evBets += rev.evStats.count;

    lsWinStake += rev.longshotStats.winStake;
    lsPlaceStake += rev.longshotStats.placeStake;
    lsStake += rev.longshotStats.stake;
    lsPayout += rev.longshotStats.payout;
    lsWinHits += rev.longshotStats.winHits;
    lsPlaceHits += rev.longshotStats.placeHits;
    lsBets += rev.longshotStats.count;
  }

  return {
    finishedCount,
    totalRaces: scopedRaces.length,
    isPreviewScoped: Number.isFinite(maxAllowedRaceNo),
    topPickBets,
    topPickWinHits,
    topPickPlaceHits,
    topPickTop3Hits,
    topPickWinStake,
    topPickPlaceStake,
    topPickStake,
    topPickPayout: Number(topPickPayout.toFixed(1)),
    evWinStake,
    evPlaceStake,
    evStake,
    evPayout: Number(evPayout.toFixed(1)),
    evWinHits,
    evPlaceHits,
    evBets,
    lsWinStake,
    lsPlaceStake,
    lsStake,
    lsPayout: Number(lsPayout.toFixed(1)),
    lsWinHits,
    lsPlaceHits,
    lsBets,
  };
}

/**
 * 渲染已完賽場次覆盤面板（套用 P1b 止血注碼與馬會官方派彩）
 */
export function renderReviewPanel(sectionEl, race, evaluatedList, daySummary, presetLabel = "實戰優選") {
  if (!isValidRaceResult(race)) {
    sectionEl.classList.add("hidden");
    sectionEl.innerHTML = "";
    return;
  }

  const rev = computeRaceReview(race, evaluatedList);
  if (!rev) {
    sectionEl.classList.add("hidden");
    return;
  }

  sectionEl.classList.remove("hidden");

  const podiumLabels = { 1: "冠軍", 2: "亞軍", 3: "季軍" };
  const podiumHtml = rev.top3
    .map((r) => {
      const winPay = rev.winPayoutMap.get(r.saddle_no);
      const placePay = rev.placePayoutMap.get(r.saddle_no);
      const payText = [
        winPay != null ? `獨贏 ${fmtMoney(winPay)}` : null,
        placePay != null ? `位置 ${fmtMoney(placePay)}` : null,
      ]
        .filter(Boolean)
        .join("・");

      return `
        <div class="podium-item podium-r${r.rank}">
          <span class="podium-rank">${podiumLabels[r.rank] || `第${r.rank}名`}</span>
          <div class="podium-horse">
            <strong>${r.saddle_no}號 ${esc(r.horse_name)}</strong>
            <span class="podium-sub">${esc(r.jockey || "-")}・終賠 ${r.win_odds ?? "--"}・${esc(r.finish_time || "--")}</span>
          </div>
          <div class="podium-payout num">${payText || "--"}</div>
        </div>
      `;
    })
    .join("");

  // 策略 1：模型預測首選（P1b：<6.0x 出手 $10W+$30P；>=6.0x 觀望）
  const tp = rev.topPickStats;
  const tpCls = tp.profit > 0 ? "ev-high" : tp.profit < 0 ? "ev-neg" : "ev-neutral";
  const tpBadge = !tp.qualified
    ? `<span class="review-badge neutral">高賠觀望（${tp.item?.effectiveOdds ?? "--"}倍）</span>`
    : tp.hitWin
      ? `<span class="review-badge hit">命中頭馬＋位置</span>`
      : tp.hitPlace
        ? `<span class="review-badge place">命中位置（第${tp.actualRank}名）</span>`
        : `<span class="review-badge miss">未入三甲（第${tp.actualRank ?? "-"}名）</span>`;

  // 策略 2：正值博率策略
  const ev = rev.evStats;
  const evCls = ev.profit > 0 ? "ev-high" : ev.profit < 0 ? "ev-neg" : "ev-neutral";
  const evStakeTagMap = new Map(ev.settledItems.map((x) => [x.item.horse.saddle_no, x.stakeTag]));
  const evPicksHtml =
    ev.displayItems.length > 0
      ? ev.displayItems
          .map((x, idx) => {
            const rk = x.horse.actual_result?.rank;
            const rkTag = rk === 1 ? "🏆第1名" : rk ? `第${rk}名` : "-";
            const winCls = rk === 1 ? "pick-chip win" : rk && rk <= 3 ? "pick-chip place" : "pick-chip";
            const betTag = idx === 0 ? `★${evStakeTagMap.get(x.horse.saddle_no) || "唯一投注"}` : "次選觀察";
            return `<span class="${winCls}">${betTag} ${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (${x.effectiveOdds}x, ${rkTag})</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場無符合門檻之正值博率馬匹</span>`;

  // 策略 3：半冷高值博策略（P1b：15x+ 純位置，單場上限 $120）
  const ls = rev.longshotStats;
  const lsCls = ls.profit > 0 ? "ev-high" : ls.profit < 0 ? "ev-neg" : "ev-neutral";
  const lsPicksHtml =
    ls.settledItems.length > 0
      ? ls.settledItems
          .map(({ item: x, stakeTag }) => {
            const rk = x.horse.actual_result?.rank;
            const rkTag = rk === 1 ? "🏆第1名" : rk ? `第${rk}名` : "-";
            const winCls = rk === 1 ? "pick-chip win" : rk && rk <= 3 ? "pick-chip place" : "pick-chip";
            return `<span class="${winCls}">${esc(stakeTag)}・${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (${x.effectiveOdds}x, ${rkTag})</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場無符合門檻之半冷高值博馬匹（EV ≥ 15% 且賠率 6–35）</span>`;

  const dayTpProfit = daySummary.topPickPayout - daySummary.topPickStake;
  const dayEvProfit = daySummary.evPayout - daySummary.evStake;
  const dayLsProfit = daySummary.lsPayout - daySummary.lsStake;
  const scopeLabel = daySummary.isPreviewScoped
    ? `本日頭兩場累計覆盤（${daySummary.finishedCount} / ${daySummary.totalRaces} 場）`
    : `本日已完賽累計覆盤（${daySummary.finishedCount} / ${daySummary.totalRaces} 場）`;

  sectionEl.innerHTML = `
    <div class="review-header">
      <div class="review-title-wrap">
        <span class="badge-finished">已完賽</span>
        <h3>賽後覆盤與策略回顧（第 ${race.race_no} 場・${esc(presetLabel)}）</h3>
      </div>
      <span class="review-note">止血注碼規則（首選&lt;6x 才出手 / 15x+ 嚴格純位 / 半冷封頂 $120${rev.fieldSize <= 6 ? " / ≤6匹轉獨贏" : ""}）</span>
    </div>

    <div class="podium-grid">${podiumHtml}</div>

    <div class="review-strategies-grid">
      <div class="strategy-card">
        <div class="strategy-head">
          <span>模型首選（&lt;6x 投 $10W+$30P）</span>
          ${tpBadge}
        </div>
        <div class="strategy-main">
          ${tp.item ? `<strong>${tp.item.horse.saddle_no}號 ${esc(tp.item.horse.horse_name)}</strong>（勝率 ${(tp.item.winProb * 100).toFixed(1)}%，賠率 ${tp.item.effectiveOdds ?? "--"}${!tp.qualified ? "・高賠觀望 $0" : ""}）` : "--"}
        </div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(tp.stake)}（獨贏 ${fmtMoney(tp.winStake)} / 位置 ${fmtMoney(tp.placeStake)}）</span>
          <span>總派彩 ${fmtMoney(tp.payout)}（獨贏 ${fmtMoney(tp.winPayout)} / 位置 ${fmtMoney(tp.placePayout)}）</span>
          <strong class="${tpCls}">淨盈虧 ${fmtSignedMoney(tp.profit)}（ROI ${fmtRoi(tp.stake, tp.payout)}）</strong>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>正值博率（投最高 EV・15x+ 純位置）</span>
          <span class="review-badge ${ev.winHits > 0 ? "hit" : ev.placeHits > 0 ? "place" : "neutral"}">中 ${ev.winHits} 頭馬 / ${ev.placeHits} 位置</span>
        </div>
        <div class="strategy-picks">${evPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(ev.stake)}（獨贏 ${fmtMoney(ev.winStake)} / 位置 ${fmtMoney(ev.placeStake)}）</span>
          <span>總派彩 ${fmtMoney(ev.payout)}（獨贏 ${fmtMoney(ev.winPayout)} / 位置 ${fmtMoney(ev.placePayout)}）</span>
          <strong class="${evCls}">淨盈虧 ${fmtSignedMoney(ev.profit)}（ROI ${fmtRoi(ev.stake, ev.payout)}）</strong>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>半冷高值博（15x+ 純位・上限 $120）</span>
          <span class="review-badge ${ls.winHits > 0 ? "hit" : ls.placeHits > 0 ? "place" : "neutral"}">中 ${ls.winHits} 頭馬 / ${ls.placeHits} 位置</span>
        </div>
        <div class="strategy-picks">${lsPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(ls.stake)}（${ls.count} 匹：獨贏 ${fmtMoney(ls.winStake)} / 位置 ${fmtMoney(ls.placeStake)}）</span>
          <span>總派彩 ${fmtMoney(ls.payout)}（獨贏 ${fmtMoney(ls.winPayout)} / 位置 ${fmtMoney(ls.placePayout)}）</span>
          <strong class="${lsCls}">淨盈虧 ${fmtSignedMoney(ls.profit)}（ROI ${fmtRoi(ls.stake, ls.payout)}）</strong>
        </div>
      </div>
    </div>

    <div class="day-summary-bar num">
      <span class="day-summary-label">${scopeLabel}：</span>
      <span>首選&lt;6x <strong>${daySummary.topPickBets}注 ${daySummary.topPickWinHits}W/${daySummary.topPickPlaceHits}P</strong>（本金 ${fmtMoney(daySummary.topPickStake)}・派彩 ${fmtMoney(daySummary.topPickPayout)}）｜<strong class="${dayTpProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayTpProfit)} (${fmtRoi(daySummary.topPickStake, daySummary.topPickPayout)})</strong></span>
      <span>正值博（${daySummary.evBets} 注・${daySummary.evWinHits}W/${daySummary.evPlaceHits}P・本金 ${fmtMoney(daySummary.evStake)}）｜<strong class="${dayEvProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayEvProfit)} (${fmtRoi(daySummary.evStake, daySummary.evPayout)})</strong></span>
      <span>半冷高值博（${daySummary.lsBets} 注・${daySummary.lsWinHits}W/${daySummary.lsPlaceHits}P・本金 ${fmtMoney(daySummary.lsStake)}）｜<strong class="${dayLsProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayLsProfit)} (${fmtRoi(daySummary.lsStake, daySummary.lsPayout)})</strong></span>
    </div>
  `;
}
