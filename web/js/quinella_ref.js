/**
 * 「連贏投注參考」與「位置Q投注參考」計算模組（Single Source of Truth）
 * - 涵蓋所有有效未退出馬匹 >= 2 匹之場次（含高勝算環境、一般場次及混戰場次）
 * - 共同算式：s_i = 1.075 * ln(q_i) + 0.03 * ortho_score_i，嚴格僅取前 2 名單注（#A × #B，$10/注）
 * - 連贏（Quinella）門檻：min_win_odds <= 4.5 才投入 $10；>4.5x 列為「混戰觀望（大熱 >4.5x・投入 $0）」
 * - 位置Q（Quinella Place）門檻：出賽馬匹 >= 7 匹投入 $10（含 >4.5x 混戰止血場）；<=6 匹列為「少馬場（<=6匹）不設位置Q（投入 $0）」
 */

export function normalizeHorseName(name) {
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

const PAIR_STAKE = 10;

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

/**
 * 計算單場賽事之「連贏投注參考」與「位置Q投注參考」（共用前 2 名單注配搭 #A × #B）
 * @param {object} race
 * @returns {object|null} 若有效未退出馬匹 < 2 匹回傳 null
 */
export function computeRaceQuinellaRef(race) {
  if (!race || !Array.isArray(race.horses)) return null;
  const active = race.horses.filter((h) => !h?.scratched);
  if (active.length < 2) return null;

  const fieldSize = active.length;
  const softSpots = Array.isArray(race.race_tags?.soft_spots) ? race.race_tags.soft_spots : [];
  const raceClass = String(race.race_class || "");
  const surface = String(race.surface || "");
  const isFinished = isValidRaceResult(race);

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
      fieldSize,
      softSpots,
      raceClass,
      surface,
      isFinished,
      minWinOdds: null,
      pairSaddles: [],
      pairKey: "",
      pairKeyHyphen: "",
      pairShort: "",
      pairExcel: "",
      top2: [],
      quinella: {
        ready: false,
        bettable: false,
        isChaosSkip: false,
        stake: 0,
        tier: "pending",
        badge: "待開售賠率後生成",
        excelTag: "[待開售]",
        subTags: [],
        note: "待馬會開售獨贏賠率後自動生成前 2 單注組合",
        settled: null,
      },
      qpl: {
        ready: false,
        bettable: false,
        isSmallFieldLe6: fieldSize <= 6,
        stake: 0,
        tier: fieldSize <= 6 ? "disabled" : "pending",
        badge: fieldSize <= 6 ? "少馬場（<=6匹）不設位置Q（投入 $0）" : "待開售賠率後生成",
        excelTag: fieldSize <= 6 ? "[<=6匹無QPL]" : "[待開售]",
        subTags: [],
        note:
          fieldSize <= 6
            ? "出賽馬匹 <= 6 匹，不設位置Q彩池（投入 $0）"
            : "待馬會開售獨贏賠率後自動生成位置Q前 2 單注組合",
        settled: null,
      },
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
  const pairKeyHyphen = `${pairSaddles[0]}-${pairSaddles[1]}`;
  const pairShort = `#${pairSaddles[0]} × #${pairSaddles[1]}`;
  const pairExcel = `#${pairSaddles[0]}×#${pairSaddles[1]}`;
  const minWinOdds = Math.min(...valid.map((v) => v.odds));

  // 1. 連贏投注參考規則（大熱 <= 4.5x 投入 $10；> 4.5x 混戰觀望 $0）
  const qinChaosSkip = minWinOdds > 4.5;
  const qinBettable = !qinChaosSkip;
  const qinStake = qinBettable ? PAIR_STAKE : 0;

  let qinTier = "standard";
  let qinBadge = "一般場次參考";
  let qinExcelTag = "[一般參考]";
  let qinSubTags = [];
  let qinNote = "單注 $10（一般場次參考，宜配合臨場判斷）";

  if (qinChaosSkip) {
    qinTier = "chaos";
    qinBadge = "混戰觀望（大熱 >4.5x・投入 $0）";
    qinExcelTag = "[>4.5x觀望]";
    qinNote = "混戰觀望（大熱 >4.5x・投入 $0）";
  } else if (softSpots.length > 0) {
    qinTier = "priority";
    qinBadge = "高勝算環境";
    qinExcelTag = "[高勝算]";
    qinSubTags = [
      ...(raceClass === "第五班" ? [{ label: "五班雙強觀察", detail: "五班高勝算環境雙強配搭" }] : []),
      ...softSpots.slice(0, 2),
    ];
    qinNote = "高勝算優先・單注 $10（僅取前 2 名）";
  } else if (raceClass === "第三班" || raceClass === "第四班") {
    qinSubTags = [{ label: "三四班常規局", detail: "第三／四班常規讓賽格局" }];
  } else if (raceClass === "第五班") {
    qinSubTags = [{ label: "五班雙強觀察", detail: "五班雙強配搭參考" }];
  }

  let qinSettled = null;
  if (isFinished) {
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

    const comboHit = Boolean(matchedDiv);
    const actualMatchedPayout = matchedDiv ? Number(matchedDiv.payout_per_10 || 0) : 0;
    const settledHit = qinBettable && comboHit;
    const settledPayout = settledHit ? actualMatchedPayout : 0;
    const actualText =
      actualList.length > 0
        ? actualList.map((a) => `${a.comboText} ${a.payout != null ? fmtMoney(a.payout) : ""}`.trim()).join(" / ")
        : "派彩待補";

    qinSettled = {
      isFinished: true,
      hit: settledHit,
      comboHit,
      stake: qinStake,
      payout: settledPayout,
      actualMatchedPayout,
      profit: Number((settledPayout - qinStake).toFixed(1)),
      actualText,
    };
  }

  // 2. 位置Q投注參考規則（>=7 匹投入 $10，含 >4.5x 混戰止血場；<=6 匹不設位置Q $0）
  const isSmallFieldLe6 = fieldSize <= 6;
  const qplBettable = !isSmallFieldLe6;
  const qplStake = qplBettable ? PAIR_STAKE : 0;

  let qplTier = "standard";
  let qplBadge = "一般場次參考";
  let qplExcelTag = "[一般QPL]";
  let qplNote = "單注 $10（雙雙跑入前三名即獲派彩）";

  if (isSmallFieldLe6) {
    qplTier = "disabled";
    qplBadge = "少馬場（<=6匹）不設位置Q（投入 $0）";
    qplExcelTag = "[<=6匹無QPL]";
    qplNote = "少馬場（<=6匹）不設位置Q（投入 $0）";
  } else if (minWinOdds > 4.5) {
    qplTier = "qpl-hedge";
    qplBadge = "混戰位置Q止血參考";
    qplExcelTag = "[混戰QPL]";
    qplNote = "大熱 >4.5x 混戰局・連贏觀望但位置Q小注 $10 止血護盤";
  } else if (surface.includes("全天候")) {
    qplTier = "priority";
    qplBadge = "泥地位置Q較抗跌";
    qplExcelTag = "[泥地QPL]";
    qplNote = "沙田全天候泥地實證抗跌・單注 $10";
  } else if (raceClass === "第五班") {
    qplTier = "priority";
    qplBadge = "五班雙強觀察";
    qplExcelTag = "[五班QPL]";
    qplNote = "五班雙強配搭・位置Q單注 $10";
  } else if (raceClass === "第三班") {
    qplTier = "priority";
    qplBadge = "三班位置Q較抗跌";
    qplExcelTag = "[三班QPL]";
    qplNote = "三班實證位置Q較抗跌・單注 $10";
  } else if (softSpots.length > 0) {
    qplTier = "priority";
    qplBadge = "高勝算穩健參考";
    qplExcelTag = "[高勝算QPL]";
    qplNote = "高勝算環境位置Q穩健參考・單注 $10";
  }

  let qplSettled = null;
  if (isFinished) {
    const rawQpl = race.actual_result.dividends?.quinella_place;
    const qplMap = rawQpl && typeof rawQpl === "object" && !Array.isArray(rawQpl) ? rawQpl : {};
    const actualList = [];
    for (const [rawKey, rawPay] of Object.entries(qplMap)) {
      const nums = parseComboNums(rawKey);
      const p = Number(rawPay);
      if (nums.length === 2 && Number.isFinite(p) && p > 0) {
        const norm = `${nums[0]}-${nums[1]}`;
        actualList.push({
          key: norm,
          comboText: `#${nums[0]}×#${nums[1]}`,
          payout: p,
        });
      }
    }
    actualList.sort((a, b) => a.payout - b.payout);

    const hasQplData = actualList.length > 0;
    const matchedEntry = actualList.find((x) => x.key === pairKeyHyphen) || null;
    const comboHit = Boolean(matchedEntry);
    const actualMatchedPayout = matchedEntry ? matchedEntry.payout : 0;
    const settledHit = qplBettable && hasQplData && comboHit;
    const settledPayout = settledHit ? actualMatchedPayout : 0;
    const effectiveStake = qplBettable && hasQplData ? qplStake : 0;
    const actualText = hasQplData
      ? actualList.map((a) => `${a.comboText} ${fmtMoney(a.payout)}`).join(" / ")
      : isSmallFieldLe6
        ? "少馬場不設位置Q"
        : "派彩待補";

    qplSettled = {
      isFinished: true,
      hasQplData,
      hit: settledHit,
      comboHit,
      stake: effectiveStake,
      payout: settledPayout,
      actualMatchedPayout,
      profit: Number((settledPayout - effectiveStake).toFixed(1)),
      actualText,
    };
  }

  return {
    visible: true,
    ready: true,
    fieldSize,
    softSpots,
    raceClass,
    surface,
    isFinished,
    minWinOdds,
    pairSaddles,
    pairKey,
    pairKeyHyphen,
    pairShort,
    pairExcel,
    top2,
    quinella: {
      ready: true,
      bettable: qinBettable,
      isChaosSkip: qinChaosSkip,
      stake: qinStake,
      tier: qinTier,
      badge: qinBadge,
      excelTag: qinExcelTag,
      subTags: qinSubTags,
      note: qinNote,
      settled: qinSettled,
    },
    qpl: {
      ready: true,
      bettable: qplBettable,
      isSmallFieldLe6,
      stake: qplStake,
      tier: qplTier,
      badge: qplBadge,
      excelTag: qplExcelTag,
      subTags: [],
      note: qplNote,
      settled: qplSettled,
    },
  };
}

/**
 * 產出 Excel 扮工模式頂部摘要列精簡「連贏投注參考」＋「位置Q投注參考」文字
 */
export function formatExcelQuinellaStrip(ref) {
  if (!ref || !ref.visible) return "";
  if (!ref.ready) {
    return "連贏投注參考：待開售｜位置Q投注參考：待開售";
  }

  let qinSuffix = "";
  if (ref.quinella?.settled?.isFinished) {
    if (!ref.quinella.bettable) {
      qinSuffix = "（觀望$0）";
    } else {
      qinSuffix = ref.quinella.settled.hit
        ? `（中${fmtMoney(ref.quinella.settled.payout)}）`
        : "（未中）";
    }
  }

  let qplSuffix = "";
  if (ref.qpl?.settled?.isFinished) {
    if (!ref.qpl.bettable) {
      qplSuffix = "（不設）";
    } else if (!ref.qpl.settled.hasQplData) {
      qplSuffix = "（待補）";
    } else {
      qplSuffix = ref.qpl.settled.hit
        ? `（中${fmtMoney(ref.qpl.settled.payout)}）`
        : "（未中）";
    }
  }

  return `連贏投注參考：${ref.pairExcel} ${ref.quinella.excelTag}${qinSuffix}｜位置Q投注參考：${ref.pairExcel} ${ref.qpl.excelTag}${qplSuffix}`;
}
