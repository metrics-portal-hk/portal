/**
 * 「連贏投注參考（方案 6：彩池分流嚴選）」與「位置Q投注參考（方案 4：排除四班及三班大草地）」計算模組
 * - 共用算式：s_i = 1.075 * ln(q_i) + 0.03 * ortho_score_i，嚴格僅取前 2 名單注（#A × #B，$10/注）
 * - 連贏（QIN）精選條件：第一/二班 OR 第五班 OR 7–10 匹少馬 OR 新馬/分級賽，且大熱 <= 4.5x（有效馬匹 >= 2）
 *   其餘場次標示「非核心班次・僅供觀察（投入 $0）」或「混戰觀望（大熱 >4.5x・投入 $0）」，保留派彩對照但不計入累計 ROI
 * - 位置Q（QPL）精選條件：出賽 >= 7 匹、非第四班、排除三班 13–14 匹草地，且大熱 <= 4.5x
 *   其餘場次標示「觀察觀望（投入 $0）」（<= 6 匹標「少馬不設位置Q」），保留派彩對照但不計入累計 ROI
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

const NOVICE_GROUP_CLASSES = new Set([
  "新馬賽",
  "一級賽",
  "二級賽",
  "三級賽",
  "國際一級賽",
  "國際二級賽",
  "國際三級賽",
  "四歲馬經典賽事",
  "條件限制賽",
  "級際賽",
]);

function isClass12(cls) {
  return cls === "第一班" || cls === "第二班";
}

function isClass5(cls) {
  return cls === "第五班";
}

function isNoviceOrGroup(cls) {
  return NOVICE_GROUP_CLASSES.has(cls);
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

/**
 * 計算單場賽事之「連贏投注參考」與「位置Q投注參考」（Single Source of Truth）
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
        note: "待馬會開售獨贏賠率後自動生成連贏精選組合",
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
            : "待馬會開售獨贏賠率後自動生成位置Q精選組合",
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

  // 1. 連贏投注參考（方案 6：一二班 / 五班 / 7-10匹少馬 / 新馬分級賽 且大熱 <= 4.5x 才出手 $10）
  const qinChaosSkip = minWinOdds > 4.5;
  const qinMatchedTags = [];
  if (isClass12(raceClass)) qinMatchedTags.push({ label: "一二班高班局", detail: `${raceClass}連贏核心區間` });
  if (isClass5(raceClass)) qinMatchedTags.push({ label: "第五班觀察", detail: "第五班三季連贏正回報核心區間" });
  if (fieldSize >= 7 && fieldSize <= 10) qinMatchedTags.push({ label: "少馬清晰局", detail: `僅 ${fieldSize} 匹出賽，前段競爭較清晰` });
  if (isNoviceOrGroup(raceClass)) qinMatchedTags.push({ label: "新馬/分級賽", detail: `${raceClass}級別實力分層較明確` });

  const qinCoreMatch = qinMatchedTags.length > 0;
  const qinBettable = !qinChaosSkip && qinCoreMatch;
  const qinStake = qinBettable ? PAIR_STAKE : 0;

  let qinTier = "observe";
  let qinBadge = "非核心班次・僅供觀察（投入 $0）";
  let qinExcelTag = "[非核心觀察]";
  let qinSubTags = [];
  let qinNote = "非連贏精選班次／結構，僅列前 2 組合觀察（投入 $0）";

  if (qinChaosSkip) {
    qinTier = "chaos";
    qinBadge = "混戰觀望（大熱 >4.5x・投入 $0）";
    qinExcelTag = "[>4.5x觀望]";
    qinNote = "大熱 >4.5x 混戰局，僅供觀察不計入累計 ROI（投入 $0）";
  } else if (qinBettable) {
    qinTier = "priority";
    qinBadge = "精選分流連贏";
    qinExcelTag = "[精選連贏]";
    qinSubTags = qinMatchedTags.slice(0, 2);
    qinNote = "彩池分流嚴選場次・單注 $10（僅取前 2 名）";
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

  // 2. 位置Q投注參考（方案 4：>=7 匹、非第四班、排除三班 13-14 匹草地 且大熱 <= 4.5x）
  const isSmallFieldLe6 = fieldSize <= 6;
  const isClass4 = raceClass === "第四班";
  const isClass3BigTurf = raceClass === "第三班" && fieldSize >= 13 && surface.includes("草");
  const isOver45 = minWinOdds > 4.5;
  const qplBettable = !isSmallFieldLe6 && !isOver45 && !isClass4 && !isClass3BigTurf;
  const qplStake = qplBettable ? PAIR_STAKE : 0;

  let qplTier = "observe";
  let qplBadge = "觀察觀望（投入 $0）";
  let qplExcelTag = "[觀察$0]";
  let qplNote = "位置Q非精選場次，僅列組合觀察（投入 $0）";

  if (isSmallFieldLe6) {
    qplTier = "disabled";
    qplBadge = "少馬不設位置Q（<=6匹・投入 $0）";
    qplExcelTag = "[<=6匹無QPL]";
    qplNote = "少馬場（<=6匹）不設位置Q彩池（投入 $0）";
  } else if (isOver45) {
    qplTier = "observe";
    qplBadge = "觀察觀望（大熱 >4.5x・投入 $0）";
    qplExcelTag = "[>4.5x觀察]";
    qplNote = "大熱 >4.5x 混戰局，僅供觀察（投入 $0，不計入累計 ROI）";
  } else if (isClass4) {
    qplTier = "observe";
    qplBadge = "觀察觀望（第四班・投入 $0）";
    qplExcelTag = "[四班觀察]";
    qplNote = "方案 4 已剔除第四班常規場次，僅列組合對照（投入 $0）";
  } else if (isClass3BigTurf) {
    qplTier = "observe";
    qplBadge = "觀察觀望（三班大草地・投入 $0）";
    qplExcelTag = "[三班大草觀察]";
    qplNote = "方案 4 已剔除三班 13–14 匹滿閘草地，僅列組合對照（投入 $0）";
  } else {
    qplTier = "priority";
    qplExcelTag = "[位置Q精選]";
    if (surface.includes("全天候")) {
      qplBadge = "沙田泥地位置Q";
      qplNote = "方案 4 精選（全天候泥地具抗跌實證）・單注 $10";
    } else if (isClass5(raceClass)) {
      qplBadge = "第五班位置Q精選";
      qplNote = "方案 4 精選（第五班三季正回報核心）・單注 $10";
    } else if (raceClass === "第三班") {
      qplBadge = "三班精選位置Q";
      qplNote = "方案 4 精選（三班清晰結構場）・單注 $10";
    } else if (isClass12(raceClass)) {
      qplBadge = "一二班穩健位置Q";
      qplNote = "方案 4 精選（高班次穩定結構）・單注 $10";
    } else if (isNoviceOrGroup(raceClass)) {
      qplBadge = "新馬分級位置Q";
      qplNote = "方案 4 精選（新馬／分級賽）・單注 $10";
    } else {
      qplBadge = "高勝算位置Q精選";
      qplNote = "方案 4 精選・單注 $10（雙雙跑入前三名即派彩）";
    }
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
        ? "少馬不設位置Q"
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
      qinSuffix = "（觀察$0）";
    } else {
      qinSuffix = ref.quinella.settled.hit
        ? `（中${fmtMoney(ref.quinella.settled.payout)}）`
        : "（未中）";
    }
  }

  let qplSuffix = "";
  if (ref.qpl?.settled?.isFinished) {
    if (!ref.qpl.bettable) {
      qplSuffix = ref.qpl.isSmallFieldLe6 ? "（不設）" : "（觀察$0）";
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
