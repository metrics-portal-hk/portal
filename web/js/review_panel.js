/**
 * 已完賽場次覆盤（賽後回顧）計算與渲染模組
 * 對比模型預測首選、正值博率（EV > 0）與冷門高值博策略對實際前 3 名與馬會獨贏派彩的理論回報與命中率。
 */

import { evaluateRace } from "./ev_engine.js?v=20261210h";

const STAKE_PER_BET = 10; // 香港賽馬會每注 $10 標準單位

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

  // 建立每 $10 獨贏派彩對照表
  const winPayoutMap = new Map();
  for (const d of winDivs) {
    if (d.saddle_no != null) winPayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }
  // 若派彩表缺漏則由頭馬最終賠率推算
  for (const w of top3.filter((x) => x.rank === 1)) {
    if (!winPayoutMap.has(w.saddle_no) && w.win_odds) {
      winPayoutMap.set(w.saddle_no, Number((w.win_odds * STAKE_PER_BET).toFixed(1)));
    }
  }

  const placePayoutMap = new Map();
  for (const d of placeDivs) {
    if (d.saddle_no != null) placePayoutMap.set(d.saddle_no, Number(d.payout_per_10));
  }

  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const topPick = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0] || null;
  const positiveEvList = active
    .filter((x) => x.isPositiveEv)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999));
  const longshotList = active
    .filter((x) => x.isLongshotValue)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999));

  // 1. 模型首選策略
  const topPickStats = {
    item: topPick,
    stake: topPick ? STAKE_PER_BET : 0,
    payout: 0,
    placePayout: 0,
    hitWin: false,
    hitTop3: false,
    actualRank: topPick?.horse?.actual_result?.rank ?? null,
  };
  if (topPick) {
    const sno = topPick.horse.saddle_no;
    topPickStats.hitWin = winnerSaddles.has(sno);
    topPickStats.hitTop3 = top3Saddles.has(sno);
    topPickStats.payout = winPayoutMap.get(sno) || 0;
    topPickStats.placePayout = placePayoutMap.get(sno) || 0;
  }

  // 2. 正值博率策略（每匹 EV > 0% 各買 $10 獨贏）
  const evStats = evaluateBasket(positiveEvList, winnerSaddles, top3Saddles, winPayoutMap);

  // 3. 冷門／半冷高值博策略（EV >= 15% 且賠率 >= 6.0 各買 $10 獨贏）
  const longshotStats = evaluateBasket(longshotList, winnerSaddles, top3Saddles, winPayoutMap);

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

function evaluateBasket(items, winnerSaddles, top3Saddles, winPayoutMap) {
  const stake = items.length * STAKE_PER_BET;
  let payout = 0;
  let winHits = 0;
  let top3Hits = 0;

  for (const item of items) {
    const sno = item.horse.saddle_no;
    if (winnerSaddles.has(sno)) {
      winHits += 1;
      payout += winPayoutMap.get(sno) || 0;
    }
    if (top3Saddles.has(sno)) {
      top3Hits += 1;
    }
  }

  return {
    items,
    count: items.length,
    stake,
    payout: Number(payout.toFixed(1)),
    profit: Number((payout - stake).toFixed(1)),
    winHits,
    top3Hits,
  };
}

/**
 * 彙總該賽馬日所有已完賽場次的模型覆盤累計績效
 */
export function computeRacedayReviewSummary(races, weights, temperature, useDynamicModule = false) {
  let finishedCount = 0;
  let topPickWinHits = 0;
  let topPickTop3Hits = 0;
  let topPickStake = 0;
  let topPickPayout = 0;

  let evStake = 0;
  let evPayout = 0;
  let evWinHits = 0;
  let evBets = 0;

  let lsStake = 0;
  let lsPayout = 0;
  let lsWinHits = 0;
  let lsBets = 0;

  for (const race of races || []) {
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
    topPickStake += rev.topPickStats.stake;
    topPickPayout += rev.topPickStats.payout;
    if (rev.topPickStats.hitWin) topPickWinHits += 1;
    if (rev.topPickStats.hitTop3) topPickTop3Hits += 1;

    evStake += rev.evStats.stake;
    evPayout += rev.evStats.payout;
    evWinHits += rev.evStats.winHits;
    evBets += rev.evStats.count;

    lsStake += rev.longshotStats.stake;
    lsPayout += rev.longshotStats.payout;
    lsWinHits += rev.longshotStats.winHits;
    lsBets += rev.longshotStats.count;
  }

  return {
    finishedCount,
    totalRaces: (races || []).length,
    topPickWinHits,
    topPickTop3Hits,
    topPickStake,
    topPickPayout: Number(topPickPayout.toFixed(1)),
    evStake,
    evPayout: Number(evPayout.toFixed(1)),
    evWinHits,
    evBets,
    lsStake,
    lsPayout: Number(lsPayout.toFixed(1)),
    lsWinHits,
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

  // 策略 1：模型預測首選
  const tp = rev.topPickStats;
  const tpProfit = tp.payout - tp.stake;
  const tpCls = tpProfit > 0 ? "ev-high" : tpProfit < 0 ? "ev-neg" : "ev-neutral";
  const tpBadge = tp.hitWin
    ? `<span class="review-badge hit">命中頭馬</span>`
    : tp.hitTop3
      ? `<span class="review-badge place">入前三名（第${tp.actualRank}名）</span>`
      : `<span class="review-badge miss">未入三甲（第${tp.actualRank ?? "-"}名）</span>`;

  // 策略 2：正值博率策略
  const ev = rev.evStats;
  const evCls = ev.profit > 0 ? "ev-high" : ev.profit < 0 ? "ev-neg" : "ev-neutral";
  const evPicksHtml =
    ev.items.length > 0
      ? ev.items
          .map((x) => {
            const rk = x.horse.actual_result?.rank;
            const rkTag = rk === 1 ? "🏆第1名" : rk && rk <= 3 ? `第${rk}名` : rk ? `第${rk}名` : "-";
            const winCls = rk === 1 ? "pick-chip win" : rk && rk <= 3 ? "pick-chip place" : "pick-chip";
            return `<span class="${winCls}">${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (EV +${(x.ev * 100).toFixed(0)}%, ${rkTag})</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場無正值博率（EV &gt; 0%）馬匹</span>`;

  // 策略 3：冷門高值博策略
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
      : `<span class="horse-sub-line">本場無冷門高值博馬匹（EV ≥ 15% 且賠率 ≥ 6）</span>`;

  // 全日覆盤累計列
  const dayTpProfit = daySummary.topPickPayout - daySummary.topPickStake;
  const dayEvProfit = daySummary.evPayout - daySummary.evStake;
  const dayLsProfit = daySummary.lsPayout - daySummary.lsStake;

  sectionEl.innerHTML = `
    <div class="review-header">
      <div class="review-title-wrap">
        <span class="badge-finished">已完賽</span>
        <h3>賽後覆盤與模型回顧（第 ${race.race_no} 場・${esc(presetLabel)}）</h3>
      </div>
      <span class="review-note">以馬會官方每注 $10 獨贏派彩計算；切換上方 3 組權重模式可即時回測表現</span>
    </div>

    <div class="podium-grid">${podiumHtml}</div>

    <div class="review-strategies-grid">
      <div class="strategy-card">
        <div class="strategy-head">
          <span>模型預測首選策略（$10 獨贏）</span>
          ${tpBadge}
        </div>
        <div class="strategy-main">
          ${tp.item ? `<strong>${tp.item.horse.saddle_no}號 ${esc(tp.item.horse.horse_name)}</strong>（模型勝率 ${(tp.item.winProb * 100).toFixed(1)}%，賠率 ${tp.item.effectiveOdds ?? "--"}）` : "--"}
        </div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(tp.stake)}</span>
          <span>獨贏派彩 ${fmtMoney(tp.payout)}</span>
          <strong class="${tpCls}">淨盈虧 ${fmtSignedMoney(tpProfit)}（ROI ${fmtRoi(tp.stake, tp.payout)}）</strong>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>正值博率策略（EV &gt; 0%・勝率 ≥ 8%・賠率 ≤ 35）</span>
          <span class="review-badge ${ev.winHits > 0 ? "hit" : "neutral"}">命中 ${ev.winHits} 頭馬 / ${ev.top3Hits} 三甲</span>
        </div>
        <div class="strategy-picks">${evPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(ev.stake)}（${ev.count} 注）</span>
          <span>派彩 ${fmtMoney(ev.payout)}</span>
          <strong class="${evCls}">淨盈虧 ${fmtSignedMoney(ev.profit)}（ROI ${fmtRoi(ev.stake, ev.payout)}）</strong>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>半冷高值博策略（EV ≥ 15%, 6 ≤ 賠率 ≤ 35, 勝率 ≥ 8%）</span>
          <span class="review-badge ${ls.winHits > 0 ? "hit" : "neutral"}">命中 ${ls.winHits} 頭馬 / ${ls.top3Hits} 三甲</span>
        </div>
        <div class="strategy-picks">${lsPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>投入 ${fmtMoney(ls.stake)}（${ls.count} 注）</span>
          <span>派彩 ${fmtMoney(ls.payout)}</span>
          <strong class="${lsCls}">淨盈虧 ${fmtSignedMoney(ls.profit)}（ROI ${fmtRoi(ls.stake, ls.payout)}）</strong>
        </div>
      </div>
    </div>

    <div class="day-summary-bar num">
      <span class="day-summary-label">本日已完賽累計覆盤（${daySummary.finishedCount} / ${daySummary.totalRaces} 場）：</span>
      <span>模型首選 <strong>${daySummary.topPickWinHits}/${daySummary.finishedCount} 頭馬</strong>（入三甲 ${daySummary.topPickTop3Hits}/${daySummary.finishedCount}）｜盈虧 <strong class="${dayTpProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayTpProfit)} (${fmtRoi(daySummary.topPickStake, daySummary.topPickPayout)})</strong></span>
      <span>正值博策略（${daySummary.evBets} 注，中 ${daySummary.evWinHits} 頭馬）｜盈虧 <strong class="${dayEvProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayEvProfit)} (${fmtRoi(daySummary.evStake, daySummary.evPayout)})</strong></span>
      <span>冷門高值博（${daySummary.lsBets} 注，中 ${daySummary.lsWinHits} 頭馬）｜盈虧 <strong class="${dayLsProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayLsProfit)} (${fmtRoi(daySummary.lsStake, daySummary.lsPayout)})</strong></span>
    </div>
  `;
}
