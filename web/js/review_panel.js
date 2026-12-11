/**
 * 單場策略參考與賽後覆盤（賽後回顧）計算與渲染模組
 * - 上列 3 張核心策略卡：模型首選、正值博率（最多 2 匹／投最高 EV 1 匹）、半冷高值博（最多 3 匹／上限 $120）
 * - 下列 2 張配搭投注參考卡：連贏投注參考、位置Q投注參考（均與每日累計覆盤共用單一計算核心）
 * - 少馬只派 2 位（出賽馬匹 <= 6 匹）：位置注碼自動轉獨贏，位置Q 不設彩池（投入 $0）
 */

import { evaluateRace } from "./ev_engine.js?v=20261211i";
import { computeRaceQuinellaRef, isValidRaceResult } from "./quinella_ref.js?v=20261211i";

export { isValidRaceResult };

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

function fmtOdds(odds) {
  const n = Number(odds);
  if (!Number.isFinite(n) || n <= 0) return "--";
  return n < 20 ? n.toFixed(1) : n.toFixed(0);
}

function fmtHitRate(bets, hits) {
  if (!bets || bets <= 0) return "--";
  return `${((hits / bets) * 100).toFixed(1)}%`;
}

/**
 * 評估單場「模型預測首選（策略 A）」是否符合實際投注條件（獨贏 < 6.0x 且出賽數 > 0）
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

function computePlannedStakeSplit(entries, { fieldSize = 12, budgetCap = Infinity } = {}) {
  const placeToWin = fieldSize <= 6;
  let winStake = 0;
  let placeStake = 0;
  let usedBudget = 0;
  const planned = [];

  for (const item of entries) {
    const odds = Number(item.effectiveOdds || 0);
    let wUnits = 0;
    let pUnits = 0;
    if (odds >= 15.0) {
      if (placeToWin) wUnits = 3;
      else pUnits = 3;
    } else {
      if (placeToWin) wUnits = 4;
      else {
        wUnits = 1;
        pUnits = 3;
      }
    }
    const need = (wUnits + pUnits) * UNIT_STAKE;
    if (usedBudget + need > budgetCap) {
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
    const stakeTag =
      wUnits > 0 && pUnits > 0
        ? `$${wUnits * 10}W+$${pUnits * 10}P`
        : wUnits > 0
          ? `純獨贏 $${wUnits * 10}W`
          : `純位 $${pUnits * 10}P`;
    planned.push({ item, wUnits, pUnits, stakeTag });
  }
  return { planned, winStake, placeStake, stake: winStake + placeStake };
}

/**
 * 依據止血注碼規則計算單一組合之動態 W/P 投入與官方派彩（支援 15x+ 純位置、<=6 匹轉獨贏及單場預算封頂）
 */
function evaluateBasketSettlement(
  entries,
  winnerSaddles,
  top3Saddles,
  winPayoutMap,
  placePayoutMap,
  { fieldSize = 12, budgetCap = Infinity } = {}
) {
  const { planned, winStake, placeStake, stake } = computePlannedStakeSplit(entries, {
    fieldSize,
    budgetCap,
  });
  let winPayout = 0;
  let placePayout = 0;
  let winHits = 0;
  let placeHits = 0;
  let top3Hits = 0;

  for (const { item, wUnits, pUnits } of planned) {
    const sno = item.horse.saddle_no;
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
  }

  const payout = Number((winPayout + placePayout).toFixed(1));
  return {
    items: planned.map((x) => x.item),
    settledItems: planned,
    count: planned.length,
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
 * 計算單場已完賽賽事的 5 大策略覆盤指標（含連贏與位置Q）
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

  const topPickBasket = evaluateBasketSettlement(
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

  const topEvPick = positiveEvList.length > 0 ? [positiveEvList[0]] : [];
  const evBasket = evaluateBasketSettlement(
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

  const longshotStats = evaluateBasketSettlement(
    longshotList,
    winnerSaddles,
    top3Saddles,
    winPayoutMap,
    placePayoutMap,
    { fieldSize, budgetCap: LONGSHOT_BUDGET_CAP }
  );

  const quinellaRef = computeRaceQuinellaRef(race);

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
    quinellaRef,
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

  let qinBets = 0;
  let qinHits = 0;
  let qinStake = 0;
  let qinPayout = 0;

  let qplBets = 0;
  let qplHits = 0;
  let qplStake = 0;
  let qplPayout = 0;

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

    const qRef = rev.quinellaRef;
    if (qRef?.ready) {
      if (qRef.quinella?.bettable && qRef.quinella.settled) {
        qinBets += 1;
        qinStake += qRef.quinella.settled.stake;
        qinPayout += qRef.quinella.settled.payout;
        if (qRef.quinella.settled.hit) qinHits += 1;
      }
      if (qRef.qpl?.bettable && qRef.qpl.settled?.hasQplData) {
        qplBets += 1;
        qplStake += qRef.qpl.settled.stake;
        qplPayout += qRef.qpl.settled.payout;
        if (qRef.qpl.settled.hit) qplHits += 1;
      }
    }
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
    qinBets,
    qinHits,
    qinStake,
    qinPayout: Number(qinPayout.toFixed(1)),
    qplBets,
    qplHits,
    qplStake,
    qplPayout: Number(qplPayout.toFixed(1)),
  };
}

function buildPairPillsHtml(qRef) {
  if (!qRef?.ready || !qRef.top2 || qRef.top2.length < 2) return "";
  return qRef.top2
    .map(
      (item) =>
        `<span class="pair-pill num"><strong>${item.horse.saddle_no}號</strong> ${esc(item.horse.horse_name)} <span class="pair-pill-odds">(${fmtOdds(item.odds)}x)</span></span>`
    )
    .join(`<span class="pair-cross" aria-hidden="true">×</span>`);
}

function buildPairCardsHtml(qRef, isFinished) {
  if (!qRef || !qRef.visible) {
    return `
      <div class="review-pair-grid">
        <div class="strategy-card strategy-pair-card">
          <div class="strategy-head"><span>連贏投注參考</span><span class="review-badge neutral">出賽不足 2 匹</span></div>
          <div class="strategy-main horse-sub-line">本場有效出賽馬匹不足 2 匹，無連贏參考。</div>
        </div>
        <div class="strategy-card strategy-pair-card">
          <div class="strategy-head"><span>位置Q投注參考</span><span class="review-badge neutral">不設位置Q</span></div>
          <div class="strategy-main horse-sub-line">本場有效出賽馬匹不足 7 匹，不設位置Q彩池。</div>
        </div>
      </div>
    `;
  }

  const pairHtml = buildPairPillsHtml(qRef);
  const qin = qRef.quinella;
  const qpl = qRef.qpl;

  // 連贏投注參考卡
  let qinHeadBadge = "";
  let qinMainHtml = "";
  let qinMetricsHtml = "";

  if (!qRef.ready) {
    qinHeadBadge = `<span class="review-badge neutral">待開售賠率後生成</span>`;
    qinMainHtml = `<div class="strategy-main horse-sub-line">${esc(qin.note)}</div>`;
    qinMetricsHtml = `<div class="strategy-metrics num"><span>建議注碼：待開售</span></div>`;
  } else {
    const subChips = (qin.subTags || [])
      .map((s) => `<span class="pair-sub-chip" title="${esc(s.detail || "")}">${esc(s.label)}</span>`)
      .join("");

    if (isFinished && qin.settled) {
      const qs = qin.settled;
      const qProfitCls = qs.profit > 0 ? "ev-high" : qs.profit < 0 ? "ev-neg" : "ev-neutral";
      if (!qin.bettable) {
        qinHeadBadge = `<span class="review-badge chaos">混戰觀望・$0</span>`;
      } else if (qs.hit) {
        qinHeadBadge = `<span class="review-badge hit">命中・派 ${fmtMoney(qs.payout)}</span>`;
      } else {
        qinHeadBadge = `<span class="review-badge miss">未中</span>`;
      }
      qinMainHtml = `
        <div class="pair-combo-row ${qin.isChaosSkip ? "pair-combo-muted" : ""}">${pairHtml}</div>
        <div class="pair-tag-row">
          <span class="pair-env-badge pair-tier-${qin.tier}">${esc(qin.badge)}</span>
          ${subChips}
        </div>
      `;
      qinMetricsHtml = qin.bettable
        ? `
          <div class="strategy-metrics num">
            <span>投入 ${fmtMoney(qs.stake)}（賽果 ${esc(qs.actualText)}）</span>
            <span>派彩 ${fmtMoney(qs.payout)}</span>
            <strong class="${qProfitCls}">淨盈虧 ${fmtSignedMoney(qs.profit)}（ROI ${fmtRoi(qs.stake, qs.payout)}）</strong>
          </div>
        `
        : `
          <div class="strategy-metrics num">
            <span>投入 $0（混戰觀望・實際組合${qs.comboHit ? `中 ${fmtMoney(qs.actualMatchedPayout)}` : "未中"}・賽果 ${esc(qs.actualText)}）</span>
            <strong class="ev-neutral">淨盈虧 $0（不計入累計 ROI）</strong>
          </div>
        `;
    } else {
      const headCls =
        qin.tier === "priority"
          ? "priority"
          : qin.tier === "chaos"
            ? "chaos"
            : "neutral";
      qinHeadBadge = `<span class="review-badge ${headCls}">${esc(qin.badge)}</span>`;
      qinMainHtml = `
        <div class="pair-combo-row ${qin.isChaosSkip ? "pair-combo-muted" : ""}">${pairHtml}</div>
        ${subChips ? `<div class="pair-tag-row">${subChips}</div>` : ""}
      `;
      qinMetricsHtml = `
        <div class="strategy-metrics num">
          <span>${esc(qin.note)}</span>
          <strong>${qin.bettable ? "建議注碼：單注 $10" : "建議注碼：$0（混戰觀望）"}</strong>
        </div>
      `;
    }
  }

  // 位置Q投注參考卡
  let qplHeadBadge = "";
  let qplMainHtml = "";
  let qplMetricsHtml = "";

  if (!qRef.ready) {
    qplHeadBadge = `<span class="review-badge neutral">${esc(qpl.badge)}</span>`;
    qplMainHtml = `<div class="strategy-main horse-sub-line">${esc(qpl.note)}</div>`;
    qplMetricsHtml = `<div class="strategy-metrics num"><span>${qpl.isSmallFieldLe6 ? "少馬場（<=6匹）不設位置Q（投入 $0）" : "建議注碼：待開售"}</span></div>`;
  } else {
    const qplTagBadgeCls =
      qpl.tier === "priority"
        ? "priority"
        : qpl.tier === "qpl-hedge"
          ? "qpl-hedge"
          : "neutral";

    if (isFinished && qpl.settled) {
      const ps = qpl.settled;
      const pProfitCls = ps.profit > 0 ? "ev-high" : ps.profit < 0 ? "ev-neg" : "ev-neutral";
      if (qpl.isSmallFieldLe6) {
        qplHeadBadge = `<span class="review-badge neutral">不設位置Q・$0</span>`;
      } else if (!ps.hasQplData) {
        qplHeadBadge = `<span class="review-badge neutral">派彩待補</span>`;
      } else if (ps.hit) {
        qplHeadBadge = `<span class="review-badge hit">命中・派 ${fmtMoney(ps.payout)}</span>`;
      } else {
        qplHeadBadge = `<span class="review-badge miss">未中</span>`;
      }
      qplMainHtml = `
        <div class="pair-combo-row ${qpl.isSmallFieldLe6 ? "pair-combo-muted" : ""}">${pairHtml}</div>
        <div class="pair-tag-row">
          <span class="pair-env-badge pair-tier-${qpl.tier}">${esc(qpl.badge)}</span>
        </div>
      `;
      if (qpl.isSmallFieldLe6) {
        qplMetricsHtml = `
          <div class="strategy-metrics num">
            <span>少馬場（<=6匹）不設位置Q</span>
            <strong class="ev-neutral">投入 $0</strong>
          </div>
        `;
      } else if (!ps.hasQplData) {
        qplMetricsHtml = `
          <div class="strategy-metrics num">
            <span>官派位置Q資料待補</span>
            <strong class="ev-neutral">--</strong>
          </div>
        `;
      } else {
        qplMetricsHtml = `
          <div class="strategy-metrics num">
            <span>投入 ${fmtMoney(ps.stake)}（賽果 ${esc(ps.actualText)}）</span>
            <span>派彩 ${fmtMoney(ps.payout)}</span>
            <strong class="${pProfitCls}">淨盈虧 ${fmtSignedMoney(ps.profit)}（ROI ${fmtRoi(ps.stake, ps.payout)}）</strong>
          </div>
        `;
      }
    } else {
      qplHeadBadge = `<span class="review-badge ${qplTagBadgeCls}">${esc(qpl.badge)}</span>`;
      qplMainHtml = `
        <div class="pair-combo-row ${qpl.isSmallFieldLe6 ? "pair-combo-muted" : ""}">${pairHtml}</div>
      `;
      qplMetricsHtml = `
        <div class="strategy-metrics num">
          <span>${esc(qpl.note)}</span>
          <strong>${qpl.bettable ? "建議注碼：單注 $10" : "少馬場（<=6匹）不設位置Q（投入 $0）"}</strong>
        </div>
      `;
    }
  }

  return `
    <div class="review-pair-grid">
      <div class="strategy-card strategy-pair-card strategy-tier-${qin.tier}">
        <div class="strategy-head">
          <span>連贏投注參考（僅取前 2 單注）</span>
          ${qinHeadBadge}
        </div>
        ${qinMainHtml}
        ${qinMetricsHtml}
      </div>

      <div class="strategy-card strategy-pair-card strategy-tier-${qpl.tier}">
        <div class="strategy-head">
          <span>位置Q投注參考（僅取前 2 單注）</span>
          ${qplHeadBadge}
        </div>
        ${qplMainHtml}
        ${qplMetricsHtml}
      </div>
    </div>
  `;
}

function buildDailySummaryBarHtml(daySummary) {
  if (!daySummary || daySummary.finishedCount <= 0) return "";

  const dayTpProfit = daySummary.topPickPayout - daySummary.topPickStake;
  const dayEvProfit = daySummary.evPayout - daySummary.evStake;
  const dayLsProfit = daySummary.lsPayout - daySummary.lsStake;
  const dayQinProfit = daySummary.qinPayout - daySummary.qinStake;
  const dayQplProfit = daySummary.qplPayout - daySummary.qplStake;

  const scopeLabel = daySummary.isPreviewScoped
    ? `本日頭兩場累計覆盤（${daySummary.finishedCount} / ${daySummary.totalRaces} 場）`
    : `本日已完賽累計覆盤（${daySummary.finishedCount} / ${daySummary.totalRaces} 場）`;

  return `
    <div class="day-summary-bar num">
      <span class="day-summary-label">${scopeLabel}：</span>
      <span>模型首選（&lt;6x）<strong>${daySummary.topPickBets}注 ${daySummary.topPickWinHits}W/${daySummary.topPickPlaceHits}P</strong>｜投入 ${fmtMoney(daySummary.topPickStake)}・派彩 ${fmtMoney(daySummary.topPickPayout)}｜<strong class="${dayTpProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayTpProfit)} (${fmtRoi(daySummary.topPickStake, daySummary.topPickPayout)})</strong></span>
      <span>正值博率（${daySummary.evBets}注 ${daySummary.evWinHits}W/${daySummary.evPlaceHits}P）｜投入 ${fmtMoney(daySummary.evStake)}・派彩 ${fmtMoney(daySummary.evPayout)}｜<strong class="${dayEvProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayEvProfit)} (${fmtRoi(daySummary.evStake, daySummary.evPayout)})</strong></span>
      <span>半冷高值博（${daySummary.lsBets}注 ${daySummary.lsWinHits}W/${daySummary.lsPlaceHits}P）｜投入 ${fmtMoney(daySummary.lsStake)}・派彩 ${fmtMoney(daySummary.lsPayout)}｜<strong class="${dayLsProfit >= 0 ? "ev-high" : "ev-neg"}">${fmtSignedMoney(dayLsProfit)} (${fmtRoi(daySummary.lsStake, daySummary.lsPayout)})</strong></span>
      <span>連贏投注參考｜出手 <strong>${daySummary.qinBets} 場</strong>（命中 ${daySummary.qinHits} 場，命中率 ${fmtHitRate(daySummary.qinBets, daySummary.qinHits)}）｜總投入 ${fmtMoney(daySummary.qinStake)}｜總派彩 ${fmtMoney(daySummary.qinPayout)}｜<strong class="${dayQinProfit >= 0 ? "ev-high" : "ev-neg"}">淨盈虧 ${fmtSignedMoney(dayQinProfit)}（ROI ${fmtRoi(daySummary.qinStake, daySummary.qinPayout)}）</strong></span>
      <span>位置Q投注參考｜出手 <strong>${daySummary.qplBets} 場</strong>（命中 ${daySummary.qplHits} 場，命中率 ${fmtHitRate(daySummary.qplBets, daySummary.qplHits)}）｜總投入 ${fmtMoney(daySummary.qplStake)}｜總派彩 ${fmtMoney(daySummary.qplPayout)}｜<strong class="${dayQplProfit >= 0 ? "ev-high" : "ev-neg"}">淨盈虧 ${fmtSignedMoney(dayQplProfit)}（ROI ${fmtRoi(daySummary.qplStake, daySummary.qplPayout)}）</strong></span>
    </div>
  `;
}

function renderPreRaceReferencePanel(sectionEl, race, evaluatedList, daySummary, presetLabel) {
  const active = (evaluatedList || []).filter((x) => !x.horse.scratched);
  const topPickDecision = evaluateModelTopPickBet(evaluatedList);
  const fieldSize = topPickDecision.fieldSize;
  const topPick = topPickDecision.item;
  const hasAnyOdds = active.some((x) => typeof x.effectiveOdds === "number" && x.effectiveOdds > 0);

  const positiveEvList = active
    .filter((x) => x.isPositiveEv)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 2);
  const longshotList = active
    .filter((x) => x.isLongshotValue)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 3);

  const topEvPick = positiveEvList.length > 0 ? [positiveEvList[0]] : [];
  const evSplit = computePlannedStakeSplit(topEvPick, { fieldSize });
  const lsSplit = computePlannedStakeSplit(longshotList, { fieldSize, budgetCap: LONGSHOT_BUDGET_CAP });

  const tpBadge = !hasAnyOdds
    ? `<span class="review-badge neutral">待開售賠率後生成</span>`
    : topPickDecision.qualified
      ? `<span class="review-badge priority">建議出手</span>`
      : `<span class="review-badge chaos">高賠觀望（${topPick?.effectiveOdds != null ? fmtOdds(topPick.effectiveOdds) : "--"}倍）</span>`;

  const evTagMap = new Map(evSplit.planned.map((p) => [p.item.horse.saddle_no, p.stakeTag]));
  const evPicksHtml = !hasAnyOdds
    ? `<span class="horse-sub-line">待開售賠率後生成正值博候選</span>`
    : positiveEvList.length > 0
      ? positiveEvList
          .map((x, idx) => {
            const tag = idx === 0 ? `★${evTagMap.get(x.horse.saddle_no) || "主選"}` : "次選觀察";
            return `<span class="pick-chip">${tag} ${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (${fmtOdds(x.effectiveOdds)}x, EV +${(x.ev * 100).toFixed(1)}%)</span>`;
          })
          .join("")
      : `<span class="horse-sub-line">本場暫無符合門檻之正值博率馬匹</span>`;

  const lsPicksHtml = !hasAnyOdds
    ? `<span class="horse-sub-line">待開售賠率後生成半冷高值博候選</span>`
    : lsSplit.planned.length > 0
      ? lsSplit.planned
          .map(
            ({ item: x, stakeTag }) =>
              `<span class="pick-chip">${esc(stakeTag)}・${x.horse.saddle_no}號 ${esc(x.horse.horse_name)} (${fmtOdds(x.effectiveOdds)}x)</span>`
          )
          .join("")
      : `<span class="horse-sub-line">本場暫無符合門檻之半冷高值博馬匹（EV ≥ 15% 且賠率 6–35）</span>`;

  const qRef = computeRaceQuinellaRef(race);
  const pairCardsHtml = buildPairCardsHtml(qRef, false);
  const daySummaryHtml = buildDailySummaryBarHtml(daySummary);

  sectionEl.classList.remove("hidden");
  sectionEl.innerHTML = `
    <div class="review-header">
      <div class="review-title-wrap">
        <span class="badge-upcoming">待開跑</span>
        <h3>本場策略與投注參考（第 ${race.race_no} 場・${esc(presetLabel)}）</h3>
      </div>
      <span class="review-note">實戰止血規則（首選&lt;6x 才出手 / 15x+ 嚴格純位 / 半冷封頂 $120${fieldSize <= 6 ? " / ≤6匹轉獨贏" : ""}）</span>
    </div>

    <div class="review-strategies-grid">
      <div class="strategy-card">
        <div class="strategy-head">
          <span>模型首選（&lt;6x 投 $10W+$30P）</span>
          ${tpBadge}
        </div>
        <div class="strategy-main">
          ${topPick ? `<strong>${topPick.horse.saddle_no}號 ${esc(topPick.horse.horse_name)}</strong>（勝率 ${((topPick.winProb ?? 0) * 100).toFixed(1)}%，賠率 ${topPick.effectiveOdds != null ? fmtOdds(topPick.effectiveOdds) : "--"}${hasAnyOdds && !topPickDecision.qualified ? "・高賠觀望 $0" : ""}）` : "--"}
        </div>
        <div class="strategy-metrics num">
          <span>${topPickDecision.qualified ? `建議注碼：${fmtMoney(topPickDecision.stake)}（獨贏 ${fmtMoney(topPickDecision.winStake)} / 位置 ${fmtMoney(topPickDecision.placeStake)}）` : "建議注碼：$0"}</span>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>正值博率（投最高 EV・15x+ 純位置）</span>
          <span class="review-badge ${evSplit.planned.length > 0 ? "priority" : "neutral"}">${evSplit.planned.length > 0 ? `擬投 ${evSplit.planned.length} 匹` : "觀望"}</span>
        </div>
        <div class="strategy-picks">${evPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>建議注碼：${fmtMoney(evSplit.stake)}（獨贏 ${fmtMoney(evSplit.winStake)} / 位置 ${fmtMoney(evSplit.placeStake)}）</span>
        </div>
      </div>

      <div class="strategy-card">
        <div class="strategy-head">
          <span>半冷高值博（15x+ 純位・上限 $120）</span>
          <span class="review-badge ${lsSplit.planned.length > 0 ? "priority" : "neutral"}">${lsSplit.planned.length > 0 ? `擬投 ${lsSplit.planned.length} 匹` : "觀望"}</span>
        </div>
        <div class="strategy-picks">${lsPicksHtml}</div>
        <div class="strategy-metrics num">
          <span>建議注碼：${fmtMoney(lsSplit.stake)}（獨贏 ${fmtMoney(lsSplit.winStake)} / 位置 ${fmtMoney(lsSplit.placeStake)}）</span>
        </div>
      </div>
    </div>

    ${pairCardsHtml}
    ${daySummaryHtml}
  `;
}

/**
 * 渲染單場策略參考與賽後覆盤面板（未開跑顯示事前 5 卡；已完賽顯示頭三名 + 5 大策略結算 + 5 列累計覆盤）
 */
export function renderReviewPanel(sectionEl, race, evaluatedList, daySummary, presetLabel = "實戰優選") {
  if (!sectionEl || !race) {
    if (sectionEl) {
      sectionEl.classList.add("hidden");
      sectionEl.innerHTML = "";
    }
    return;
  }

  if (!isValidRaceResult(race)) {
    renderPreRaceReferencePanel(sectionEl, race, evaluatedList, daySummary, presetLabel);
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

  // 策略 1：模型首選（<6.0x 出手 $10W+$30P；>=6.0x 觀望）
  const tp = rev.topPickStats;
  const tpCls = tp.profit > 0 ? "ev-high" : tp.profit < 0 ? "ev-neg" : "ev-neutral";
  const tpBadge = !tp.qualified
    ? `<span class="review-badge neutral">高賠觀望（${tp.item?.effectiveOdds ?? "--"}倍）</span>`
    : tp.hitWin
      ? `<span class="review-badge hit">命中頭馬＋位置</span>`
      : tp.hitPlace
        ? `<span class="review-badge place">命中位置（第${tp.actualRank}名）</span>`
        : `<span class="review-badge miss">未入三甲（第${tp.actualRank ?? "-"}名）</span>`;

  // 策略 2：正值博率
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

  // 策略 3：半冷高值博（15x+ 純位置，單場上限 $120）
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

  // 策略 4 & 5：連贏投注參考 & 位置Q投注參考
  const pairCardsHtml = buildPairCardsHtml(rev.quinellaRef, true);
  const daySummaryHtml = buildDailySummaryBarHtml(daySummary);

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

    ${pairCardsHtml}
    ${daySummaryHtml}
  `;
}
