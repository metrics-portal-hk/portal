/**
 * 已完賽場次覆盤（賽後回顧）計算與渲染模組
 * 採用「獨贏＋位置」實戰注碼規則與馬會官方派彩結算：
 * - 模型預測首選（勝率最高第 1 匹）：$10 獨贏 ＋ $30 位置（每場 $40）
 * - 正值博率策略（篩選上限前 2 名；覆盤僅投 EV 最高 1 匹）：$10 獨贏 ＋ $30 位置（每場 $40）
 * - 半冷高值博策略（篩選上限前 3 名；保留馬匹全投）：每匹 $10 獨贏 ＋ $50 位置（每匹 $60，最多 $180）
 */

import { evaluateRace } from "./ev_engine.js?v=20261211a";

const UNIT_STAKE = 10; // 香港賽馬會每注 $10 基本單位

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
 * 計算單一組合「winUnits 註獨贏 + placeUnits 註位置」的投入與官方派彩（每單位 $10）
 */
function evaluateWinPlaceBasket(items, winUnits, placeUnits, winnerSaddles, top3Saddles, winPayoutMap, placePayoutMap) {
  let winStake = 0;
  let placeStake = 0;
  let winPayout = 0;
  let placePayout = 0;
  let winHits = 0;
  let placeHits = 0;
  let top3Hits = 0;

  for (const item of items) {
    const sno = item.horse.saddle_no;
    winStake += winUnits * UNIT_STAKE;
    placeStake += placeUnits * UNIT_STAKE;

    const isWinner = winnerSaddles.has(sno);
    const placeDiv = placePayoutMap.get(sno) || 0;
    const isPlacePaid = placeDiv > 0;

    if (isWinner) {
      winHits += 1;
      winPayout += winUnits * (winPayoutMap.get(sno) || 0);
    }
    if (isPlacePaid) {
      placeHits += 1;
      placePayout += placeUnits * placeDiv;
    }
    if (top3Saddles.has(sno)) {
      top3Hits += 1;
    }
  }

  const stake = winStake + placeStake;
  const payout = Number((winPayout + placePayout).toFixed(1));
  return {
    items,
    count: items.length,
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
 * 計算單場已完賽賽事的覆盤指標
 */
export function computeRaceReview(race, evaluatedList) {
  if (!race || !race.is_finished || !race.actual_result) return null;

  const actual = race.actual_result;
  const top3 = actual.top3 || [];
  const winDivs = actual.dividends?.win || [];
  const placeDivs = actual.dividends?.place || [];
  const quinellaDivs = actual.dividends?.quinella || [];

  const winnerSaddles = new Set(top3.filter((x) => x.rank === 1).map((x) => x.saddle_no));
  const top3Saddles = new Set(top3.map((x) => x.saddle_no));

  // 每 $10 獨贏派彩對照表
  const winPayoutMap = new Map();
  for (const d of winDivs) {
    if (d.saddle_no != null) winPayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }
  for (const w of top3.filter((x) => x.rank === 1)) {
    if (!winPayoutMap.has(w.saddle_no) && w.win_odds) {
      winPayoutMap.set(w.saddle_no, Number((w.win_odds * UNIT_STAKE).toFixed(1)));
    }
  }

  // 每 $10 位置派彩對照表
  const placePayoutMap = new Map();
  for (const d of placeDivs) {
    if (d.saddle_no != null) placePayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }

  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const topPick = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0] || null;
  const positiveEvList = active
    .filter((x) => x.isPositiveEv)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 2);
  const longshotList = active
    .filter((x) => x.isLongshotValue)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 3);

  // 1. 模型預測首選：$10 獨贏 + $30 位置（1W / 3P）
  const topPickBasket = evaluateWinPlaceBasket(
    topPick ? [topPick] : [],
    1,
    3,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap
  );
  const topPickStats = {
    ...topPickBasket,
    item: topPick,
    hitWin: topPickBasket.winHits > 0,
    hitPlace: topPickBasket.placeHits > 0,
    hitTop3: topPickBasket.top3Hits > 0,
    actualRank: topPick?.horse?.actual_result?.rank ?? null,
  };

  // 2. 正值博率策略：名單顯示最多 2 匹，覆盤僅投注 EV 最高第 1 匹（$10 獨贏 + $30 位置）
  const topEvPick = positiveEvList.length > 0 ? [positiveEvList[0]] : [];
  const evBasket = evaluateWinPlaceBasket(
    topEvPick,
    1,
    3,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap
  );
  const evStats = {
    ...evBasket,
    displayItems: positiveEvList,
    betItem: topEvPick[0] || null,
  };

  // 3. 半冷高值博策略：保留前 3 匹全數投注，每匹 $10 獨贏 + $50 位置（1W / 5P）
  const longshotStats = evaluateWinPlaceBasket(
    longshotList,
    1,
    5,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap
  );

  return {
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
    if (!race.is_finished || !race.actual_result) continue;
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
    if (rev.topPickStats.hitWin) topPickWinHits += 1;
    if (rev.topPickStats.hitPlace) topPickPlaceHits += 1;
    if (rev.topPickStats.hitTop3) topPickTop3Hits += 1;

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
 * 渲染已完賽場次覆盤面板
 */
export function renderReviewPanel(sectionEl, race, evaluatedList, daySummary, presetLabel = "實戰優選") {
  if (!race || !race.is_finished || !race.actual_result) {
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

  // 實際前 3 名卡片 HTML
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

  // 策略 1：模型預測首選（$10 獨贏 + $30 位置）
  const tp = rev.topPickStats;
  const tpCls = tp.profit > 0 ? "ev-high" : tp.profit < 0 ? "ev-neg" : "ev-neutral";
  const tpBadge = tp.hitWin
    ? `<span class="review-badge hit">命中頭馬＋位置</span>`
    : tp.hitPlace
      ? `<span class="review-badge place">命中位置（第${tp.actualRank}名）</span>`
      : `<span class="review-badge miss">未入三甲（第${tp.actualRank ?? "-"}名）</span>`;

  // 策略 2：正值博率策略（篩選最多 2 匹，僅投注最高 EV 1 匹 $10 獨贏 + $30 位置）
  const ev = rev.evStats;
  const evCls = ev.profit > 0 ? "ev-high" : ev.profit < 0 ? "ev-neg" : "ev-neutral";
  const evPicksHtml =
    ev.displayItems.length > 0
      ? ev.displayItems
          .map((x, idx) => {
            const rk = x.horse.actual_result?.rank;
            const rkTag = rk === 1 ? "🏆第1名" : rk ? `第${rk}名` : "-";
            const winCls = rk === 1 ? "pick-chip win" : rk && rk <= 3 ? "pick-chip place" : "pick-chip";
            const betTag = idx === 0 ? "★唯一投注" : "次選觀察";
            return `<span class="${winCls}">${betTag} ${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (EV +${(x.ev * 100).toFixed(0)}%, ${rkTag})</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場無符合門檻之正值博率馬匹</span>`;

  // 策略 3：半冷高值博策略（篩選最多 3 匹全投，每匹 $10 獨贏 + $50 位置）
  const ls = rev.longshotStats;
  const lsCls = ls.profit > 0 ? "ev-high" : ls.profit < 0 ? "ev-neg" : "ev-neutral";
  const lsPicksHtml =
    ls.items.length > 0
      ? ls.items
          .map((x) => {
            const rk = x.horse.actual_result?.rank;
            const rkTag = rk === 1 ? "🏆第1名" : rk ? `第${rk}名` : "-";
            const winCls = rk === 1 ? "pick-chip win" : rk && rk <= 3 ? "pick-chip place" : "pick-chip";
            return `<span class="${winCls}">${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (${x.effectiveOdds}倍, ${rkTag})</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場無符合門檻之半冷高值博馬匹（EV ≥ 15% 且賠率 6–35）</span>`;

  // 累計覆盤列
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
        <h3>賽後覆盤與模型回顧（第 ${race.race_no} 場・${esc(presetLabel)}）</h3>
      </div>
      <span class="review-note">以馬會官方每注 $10 獨贏＋位置派彩結算；切換權重模式可即時回測</span>
    </div>

    <div class="podium-grid">${podiumHtml}</div>

    <div class="review-strategies-grid">
      <div class="strategy-card">
        <div class="strategy-head">
          <span>模型預測首選策略（$10 獨贏 ＋ $30 位置）</span>
          ${tpBadge}
        </div>
        <div class="strategy-main">
          ${tp.item ? `<strong>${tp.item.horse.saddle_no}號 ${esc(tp.item.horse.horse_name)}</strong>（模型勝率 ${(tp.item.winProb * 100).toFixed(1)}%，賠率 ${tp.item.effectiveOdds ?? "--"}）` : "--"}
        </div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(tp.stake)}（獨贏 ${fmtMoney(tp.winStake)} / 位置 ${fmtMoney(tp.placeStake)}）</span>
          <span>總派彩 ${fmtMoney(tp.payout)}（獨贏 ${fmtMoney(tp.winPayout)} / 位置 ${fmtMoney(tp.placePayout)}）</span>
          <strong class="${tpCls}">淨盈虧 ${fmtSignedMoney(tp.profit)}（ROI ${fmtRoi(tp.stake, tp.payout)}）</strong>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>正值博率策略（限前 2 匹・投最高 EV 1 匹 $10 獨贏＋$30 位置）</span>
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
          <span>半冷高值博策略（限前 3 匹全投・每匹 $10 獨贏＋$50 位置）</span>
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
      <span>模型首選 <strong>${daySummary.topPickWinHits}W/${daySummary.topPickPlaceHits}P</strong>（本金 ${fmtMoney(daySummary.topPickStake)}・派彩 ${fmtMoney(daySummary.topPickPayout)}）｜<strong class="${dayTpProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayTpProfit)} (${fmtRoi(daySummary.topPickStake, daySummary.topPickPayout)})</strong></span>
      <span>正值博（${daySummary.evBets} 匹・${daySummary.evWinHits}W/${daySummary.evPlaceHits}P・本金 ${fmtMoney(daySummary.evStake)}）｜<strong class="${dayEvProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayEvProfit)} (${fmtRoi(daySummary.evStake, daySummary.evPayout)})</strong></span>
      <span>半冷高值博（${daySummary.lsBets} 匹・${daySummary.lsWinHits}W/${daySummary.lsPlaceHits}P・本金 ${fmtMoney(daySummary.lsStake)}）｜<strong class="${dayLsProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayLsProfit)} (${fmtRoi(daySummary.lsStake, daySummary.lsPayout)})</strong></span>
    </div>
  `;
}
