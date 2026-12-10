/**
 * 值博率（Expected Value）與可調權重評分引擎
 * 根據 6 大標準化特徵、臨場模擬場地及獨贏賠率，即時計算模型勝率、合理賠率與值博率。
 */

export const WEIGHT_PRESETS = [
  {
    key: "practical_opt",
    label: "實戰優選",
    weights: {
      rating: 25,
      form: 30,
      running_sectional: 10,
      vet_pedigree: 5,
      going: 10,
      pace_matrix: 10,
      trackwork: 5,
      draw_distance: 5,
    },
  },
  {
    key: "form_focus",
    label: "著重近況",
    weights: {
      rating: 10,
      form: 25,
      running_sectional: 15,
      vet_pedigree: 5,
      going: 10,
      pace_matrix: 5,
      trackwork: 20,
      draw_distance: 10,
    },
  },
  {
    key: "going_focus",
    label: "著重場地",
    weights: {
      rating: 10,
      form: 10,
      running_sectional: 15,
      vet_pedigree: 10,
      going: 20,
      pace_matrix: 15,
      trackwork: 10,
      draw_distance: 10,
    },
  },
];

export const DEFAULT_PRESET_KEY = "practical_opt";

export function getPresetByKey(key) {
  return WEIGHT_PRESETS.find((p) => p.key === key) || WEIGHT_PRESETS.find((p) => p.key === DEFAULT_PRESET_KEY);
}

export const DEFAULT_WEIGHTS = { ...getPresetByKey(DEFAULT_PRESET_KEY).weights };

export const WEIGHT_DEFINITIONS = [
  { key: "rating", label: "評分優勢", desc: "現時評分、對比上次贏馬評分與降班優勢" },
  { key: "form", label: "近 6 仗勢頭", desc: "近期名次、負馬位與人馬騎練加權" },
  { key: "running_sectional", label: "走位與末段衝刺", desc: "沿途走位與末段 400m 分段結構 × 移欄場地" },
  { key: "vet_pedigree", label: "健康與血統", desc: "180 天傷患／喘鳴紀錄與父系血統適應性" },
  { key: "going", label: "擅長場地", desc: "對應快地或慢地／變化地上名表現" },
  { key: "pace_matrix", label: "步速矩陣", desc: "標準時間步速交叉表現與同場步速契合" },
  { key: "trackwork", label: "試閘與快跳", desc: "試閘走勢、快跳締速與配備變動" },
  { key: "draw_distance", label: "檔位與同程", desc: "馬場排檔統計、窄欄內檔與同程戰績" },
];

export const DEFAULT_TEMPERATURE = 6.5;

// 正值博雙重過濾門檻（剔除 50-99 倍無勝望大冷雜訊）
export const EV_MIN_WIN_PROB = 0.08;       // 模型估算勝率 >= 8%
export const EV_MAX_ODDS = 35.0;           // 獨贏賠率 <= 35.0
export const STRONG_VALUE_MIN_PROB = 0.15; // 實力值博：EV > 0% 且 勝率 >= 15%

// 冷門／半冷高值博判定門檻
export const LONGSHOT_EV_THRESHOLD = 0.15; // +15%
export const LONGSHOT_MIN_ODDS = 6.0;

/**
 * 將用戶權重正規化為總和 1.0
 */
export function normalizeWeights(weights) {
  const keys = Object.keys(DEFAULT_WEIGHTS);
  const sum = keys.reduce((acc, k) => acc + Math.max(0, Number(weights[k] ?? 0)), 0);
  const result = {};
  if (sum <= 0) {
    for (const k of keys) result[k] = DEFAULT_WEIGHTS[k] / 100;
    return result;
  }
  for (const k of keys) {
    result[k] = Math.max(0, Number(weights[k] ?? 0)) / sum;
  }
  return result;
}

/**
 * 依據本場設定的場地分類（fast / slow）抽取單匹馬的 8 大維度分數
 */
export function extractActiveFeatureScores(horse, goingCategory) {
  const f = horse.model_features || {};
  const isSlow = goingCategory === "slow";
  return {
    rating: Number(f.rating_score ?? 50),
    form: Number(f.form_score ?? 50),
    running_sectional: Number(
      isSlow ? (f.running_sectional_slow_score ?? 52) : (f.running_sectional_fast_score ?? 52)
    ),
    vet_pedigree: Number(
      isSlow ? (f.vet_pedigree_slow_score ?? 76) : (f.vet_pedigree_fast_score ?? 76)
    ),
    going: Number(isSlow ? (f.going_slow_score ?? 50) : (f.going_fast_score ?? 50)),
    pace_matrix: Number(
      isSlow ? (f.pace_matrix_slow_going_score ?? 50) : (f.pace_matrix_fast_going_score ?? 50)
    ),
    trackwork: Number(f.trackwork_score ?? 50),
    draw_distance: Number(f.draw_distance_score ?? 50),
  };
}

/**
 * 計算單場賽事所有馬匹的綜合評分、模型勝率 (%)、合理賠率與值博率
 * 嚴格依據馬會官方唯讀賠率計算；支援獨立開關「臨場落飛模組（30% 動態權重）」。
 *
 * @param {object} race - 場次物件
 * @param {object} weights - 6 項恆常基礎權重
 * @param {number} temperature - Softmax 溫度參數 τ (6.5)
 * @param {string} goingCategory - 'fast' 或 'slow'
 * @param {boolean} useDynamicModule - 是否啟用 30% 臨場落飛獨立模組
 */
export function evaluateRace(race, weights, temperature, goingCategory, useDynamicModule = false) {
  const normW = normalizeWeights(weights);
  const tau = Math.max(4.0, Number(temperature) || DEFAULT_TEMPERATURE);
  const horses = race.horses || [];

  const activeItems = [];
  const computedBySaddle = new Map();

  for (const h of horses) {
    const scores = extractActiveFeatureScores(h, goingCategory);
    const baseComposite =
      scores.rating * normW.rating +
      scores.form * normW.form +
      scores.running_sectional * normW.running_sectional +
      scores.vet_pedigree * normW.vet_pedigree +
      scores.going * normW.going +
      scores.pace_matrix * normW.pace_matrix +
      scores.trackwork * normW.trackwork +
      scores.draw_distance * normW.draw_distance;

    const dynMod = h.live_odds_module || h.live_sectional_module || null;
    const dynScore = typeof dynMod?.module_score === "number" ? dynMod.module_score : 50.0;
    const composite = useDynamicModule ? 0.70 * baseComposite + 0.30 * dynScore : baseComposite;

    const effectiveOdds = typeof h.win_odds === "number" && h.win_odds > 1.0 ? h.win_odds : null;

    const item = {
      horse: h,
      scores,
      baseComposite: Number(baseComposite.toFixed(2)),
      dynamicScore: Number(dynScore.toFixed(2)),
      composite: Number(composite.toFixed(2)),
      effectiveOdds,
      baseWinProb: null,
      baseFairOdds: null,
      baseEv: null,
      winProb: null,
      fairOdds: null,
      ev: null,
      probDelta: null,
      evDelta: null,
      overlayRatio: null,
      isPositiveEv: false,
      isTopPositiveEv: false,
      positiveEvRank: null,
      isStrongValue: false,
      isLongshotValue: false,
      longshotRank: null,
      evFilterNote: "",
    };
    computedBySaddle.set(h.saddle_no, item);
    if (!h.scratched) {
      activeItems.push(item);
    }
  }

  // Softmax 轉換為勝率（同步計算純恆常基礎勝率／EV 與啟用落飛模組後之差值）
  if (activeItems.length > 0) {
    const maxBase = Math.max(...activeItems.map((x) => x.baseComposite));
    const baseExps = activeItems.map((x) => Math.exp((x.baseComposite - maxBase) / tau));
    const sumBaseExp = baseExps.reduce((a, b) => a + b, 0);

    const maxScore = Math.max(...activeItems.map((x) => x.composite));
    const exps = activeItems.map((x) => Math.exp((x.composite - maxScore) / tau));
    const sumExp = exps.reduce((a, b) => a + b, 0);

    const eligiblePositive = [];
    const eligibleLongshot = [];

    activeItems.forEach((item, idx) => {
      const baseProb = baseExps[idx] / sumBaseExp;
      const prob = exps[idx] / sumExp;
      item.baseWinProb = baseProb;
      item.baseFairOdds = baseProb > 0 ? 1 / baseProb : null;
      item.winProb = prob;
      item.fairOdds = prob > 0 ? 1 / prob : null;
      item.probDelta = useDynamicModule ? prob - baseProb : 0;

      if (item.effectiveOdds !== null && item.effectiveOdds > 1.0) {
        const baseEv = baseProb * item.effectiveOdds - 1.0;
        const ev = prob * item.effectiveOdds - 1.0;
        item.baseEv = baseEv;
        item.ev = ev;
        item.evDelta = useDynamicModule ? ev - baseEv : 0;
        item.overlayRatio = item.fairOdds ? item.effectiveOdds / item.fairOdds : null;

        const passesProb = prob >= EV_MIN_WIN_PROB;
        const passesMaxOdds = item.effectiveOdds <= EV_MAX_ODDS;
        if (ev > 0 && passesProb && passesMaxOdds) {
          eligiblePositive.push(item);
          if (ev >= LONGSHOT_EV_THRESHOLD && item.effectiveOdds >= LONGSHOT_MIN_ODDS) {
            eligibleLongshot.push(item);
          }
        } else if (ev > 0) {
          if (!passesMaxOdds) item.evFilterNote = "賠率>35略過";
          else if (!passesProb) item.evFilterNote = "勝率<8%略過";
        }
      }
    });

    // 正值博策略：按 EV 由高至低只保留前 2 匹（其中第 1 名為覆盤唯一獨贏+位置投注對象）
    eligiblePositive.sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999));
    eligiblePositive.forEach((item, rankIdx) => {
      if (rankIdx < 2) {
        item.isPositiveEv = true;
        item.positiveEvRank = rankIdx + 1;
        item.isTopPositiveEv = rankIdx === 0;
        item.isStrongValue = item.winProb >= STRONG_VALUE_MIN_PROB;
      } else {
        item.evFilterNote = "僅取前2高EV";
      }
    });

    // 半冷高值博策略：按 EV 由高至低保留前 3 匹
    eligibleLongshot.sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999));
    eligibleLongshot.forEach((item, rankIdx) => {
      if (rankIdx < 3) {
        item.isLongshotValue = true;
        item.longshotRank = rankIdx + 1;
      }
    });
  }

  return horses.map((h) => computedBySaddle.get(h.saddle_no));
}
