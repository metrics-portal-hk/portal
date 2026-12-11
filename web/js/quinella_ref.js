/**
 * 全場次「前 2 單注連贏參考」計算與三級視覺分層渲染模組
 * - 涵蓋所有有效未退出馬匹 >= 2 匹之場次（含高勝算環境與一般／混戰場次）
 * - 計算公式：s_i = 1.075 * ln(q_i) + 0.03 * ortho_score_i，嚴格僅取前 2 名（單注 $10）
 * - 三級分層：
 *   * 層級 A（priority）：soft_spots 非空 且 min_win_odds <= 4.5
 *   * 層級 B（standard）：無 soft_spots 且 min_win_odds <= 4.5
 *   * 層級 C（chaos）：min_win_odds > 4.5（大熱 >4.5x 混戰局）
 */

import { isValidRaceResult } from "./review_panel.js?v=20261211h";

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function parseComboNums(comboText) {
  const nums = String(comboText || "")
    .split(/[^0-9]+/)
    .filter(Boolean)
    .map((x) => Number(x))
    .filter((n) => Number.isInteger(n) && n > 0)
    .sort((a, b) => a - b);
  return nums.length >= 2 ? nums.slice(0, 2) : [];
}

function fmtMoney(val) {
  const num = Number(val || 0);
  return `$${num.toFixed(1).replace(/\.0$/, "")}`;
}

function fmtOdds(odds) {
  const n = Number(odds);
  if (!Number.isFinite(n) || n <= 0) return "--";
  return n < 20 ? n.toFixed(1) : n.toFixed(0);
}

/**
 * 計算單場賽事之「前 2 單注連贏參考」與三級層級狀態
 * @param {object} race
 * @returns {object|null} 若有效未退出馬匹 < 2 匹回傳 null
 */
export function computeRaceQuinellaRef(race) {
  if (!race || !Array.isArray(race.horses)) return null;
  const active = race.horses.filter((h) => !h?.scratched);
  if (active.length < 2) return null;

  const softSpots = Array.isArray(race.race_tags?.soft_spots) ? race.race_tags.soft_spots : [];
  const raceClass = String(race.race_class || "");

  const valid = [];
  for (const h of active) {
    const rawOdds = h.win_odds ?? h.odds?.win ?? h.live_odds_module?.latest_win_odds;
    const odds = Number(rawOdds);
    if (Number.isFinite(odds) && odds > 0) {
      valid.push({ horse: h, odds });
    }
  }

  if (valid.length < 2) {
    return {
      visible: true,
      ready: false,
      tier: "pending",
      tierBadge: "待開售賠率後生成",
      softSpots,
      subTag: "",
      excelTag: "[待開售]",
      rightHint: "待馬會開售獨贏賠率後自動生成前 2 單注組合",
      pairShort: "",
      pairExcel: "",
      top2: [],
      settled: null,
    };
  }

  const invSum = valid.reduce((acc, item) => acc + 1.0 / item.odds, 0);
  if (!(invSum > 0)) return null;

  const scored = valid.map(({ horse, odds }) => {
    const q = (1.0 / odds) / invSum;
    const orthoRaw = Number(horse.ortho_score);
    const ortho = Number.isFinite(orthoRaw) ? orthoRaw : 0.0;
    const score = 1.075 * Math.log(q) + 0.03 * ortho;
    return { horse, odds, q, ortho, score };
  });

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (a.odds !== b.odds) return a.odds - b.odds;
    return Number(a.horse.saddle_no) - Number(b.horse.saddle_no);
  });

  const top2 = scored.slice(0, 2);
  const pairSaddles = [Number(top2[0].horse.saddle_no), Number(top2[1].horse.saddle_no)].sort((a, b) => a - b);
  const pairKey = `${pairSaddles[0]},${pairSaddles[1]}`;
  const pairShort = `#${pairSaddles[0]} × #${pairSaddles[1]}`;
  const pairExcel = `#${pairSaddles[0]}×#${pairSaddles[1]}`;
  const minWinOdds = Math.min(...valid.map((v) => v.odds));

  let tier = "standard";
  let tierBadge = "一般場次參考";
  let subTag = "";
  let excelTag = "[一般參考]";
  let rightHint = "參考組合・單注 $10（宜配合臨場判斷）";

  if (minWinOdds > 4.5) {
    tier = "chaos";
    tierBadge = "大熱 >4.5x 混戰局";
    excelTag = "[>4.5x觀望]";
    rightHint = "建議觀望・混戰場連贏命中率偏低";
  } else if (softSpots.length > 0) {
    tier = "priority";
    tierBadge = "高勝算環境";
    excelTag = "[高勝算]";
    rightHint = "優先參考・單注 $10（僅取前 2 名）";
  } else {
    if (raceClass === "第三班" || raceClass === "第四班") {
      subTag = "三四班常規局";
    }
  }

  let settled = null;
  if (isValidRaceResult(race)) {
    const qDivs = race.actual_result.dividends?.quinella || [];
    let matchedDiv = null;
    const actualList = [];
    for (const d of qDivs) {
      const nums = parseComboNums(d.combination);
      if (nums.length === 2) {
        const key = `${nums[0]},${nums[1]}`;
        actualList.push({
          key,
          comboText: `#${nums[0]}×#${nums[1]}`,
          payout: d.payout_per_10 != null ? Number(d.payout_per_10) : null,
        });
        if (key === pairKey) {
          matchedDiv = d;
        }
      }
    }

    if (matchedDiv) {
      const payout = Number(matchedDiv.payout_per_10 || 0);
      settled = {
        isFinished: true,
        hit: true,
        payout,
        net: payout - 10,
        actualText: actualList.map((a) => `${a.comboText} ${a.payout != null ? fmtMoney(a.payout) : ""}`.trim()).join(" / "),
      };
    } else {
      settled = {
        isFinished: true,
        hit: false,
        payout: 0,
        net: -10,
        actualText: actualList.length > 0
          ? actualList.map((a) => `${a.comboText} ${a.payout != null ? fmtMoney(a.payout) : ""}`.trim()).join(" / ")
          : "派彩待補",
      };
    }
  }

  return {
    visible: true,
    ready: true,
    tier,
    tierBadge,
    softSpots,
    subTag,
    excelTag,
    rightHint,
    minWinOdds,
    pairSaddles,
    pairKey,
    pairShort,
    pairExcel,
    top2,
    settled,
  };
}

/**
 * 產出 Excel 扮工模式頂部摘要列精簡連贏參考文字
 */
export function formatExcelQuinellaStrip(ref) {
  if (!ref || !ref.visible) return "";
  if (!ref.ready) return "前2單注連贏參考：待開售";

  let settleSuffix = "";
  if (ref.settled?.isFinished) {
    settleSuffix = ref.settled.hit
      ? `（中${fmtMoney(ref.settled.payout)}）`
      : `（未中・賽果${ref.settled.actualText}）`;
  }
  return `前2單注連贏參考：${ref.pairExcel} ${ref.excelTag}${settleSuffix}`;
}

/**
 * 渲染單場 KPI 下方的「前 2 單注連贏參考」三級分層橫幅
 */
export function renderQuinellaRefBar(containerEl, race) {
  if (!containerEl) return;
  const ref = computeRaceQuinellaRef(race);
  if (!ref || !ref.visible) {
    containerEl.className = "card qin-ref-bar hidden";
    containerEl.innerHTML = "";
    return;
  }

  containerEl.className = `card qin-ref-bar qin-tier-${ref.tier}`;

  if (!ref.ready) {
    containerEl.innerHTML = `
      <div class="qin-ref-left">
        <span class="qin-title">前 2 單注連贏參考</span>
        <span class="qin-tier-badge">${esc(ref.tierBadge)}</span>
      </div>
      <div class="qin-ref-right">${esc(ref.rightHint)}</div>
    `;
    return;
  }

  const tagChipsHtml =
    ref.tier === "priority"
      ? ref.softSpots
          .slice(0, 3)
          .map((s) => `<span class="qin-sub-chip" title="${esc(s.detail || "")}">${esc(s.label)}</span>`)
          .join("")
      : ref.subTag
        ? `<span class="qin-sub-chip qin-sub-muted">${esc(ref.subTag)}</span>`
        : "";

  const pairItemsHtml = ref.top2
    .map(
      (item) =>
        `<span class="qin-horse-pill num"><strong>${item.horse.saddle_no}號</strong> ${esc(item.horse.horse_name)} <span class="qin-odds">(${fmtOdds(item.odds)}x)</span></span>`
    )
    .join(`<span class="qin-cross" aria-hidden="true">×</span>`);

  let settleHtml = "";
  if (ref.settled?.isFinished) {
    if (ref.settled.hit) {
      settleHtml = `<span class="qin-settle-badge hit num">命中・派 ${fmtMoney(ref.settled.payout)}</span>`;
    } else {
      settleHtml = `<span class="qin-settle-badge miss num">未中・賽果 ${esc(ref.settled.actualText)}</span>`;
    }
  }

  containerEl.innerHTML = `
    <div class="qin-ref-left">
      <span class="qin-title">前 2 單注連贏參考</span>
      <span class="qin-tier-badge">${esc(ref.tierBadge)}</span>
      ${tagChipsHtml ? `<span class="qin-sub-tags">${tagChipsHtml}</span>` : ""}
    </div>
    <div class="qin-ref-pair ${ref.tier === "chaos" ? "qin-pair-muted" : ""}">
      ${pairItemsHtml}
    </div>
    <div class="qin-ref-right">
      <span class="qin-hint-text">${esc(ref.rightHint)}</span>
      ${settleHtml}
    </div>
  `;
}
