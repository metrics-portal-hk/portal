/**
 * 值博率（Expected Value）與可調權重評分引擎
 * 根據 6 大標準化特徵、臨場模擬場地及獨贏賠率，即時計算模型勝率、合理賠率與值博率。
 */

export const WEIGHT_PRESETS = [
  {
    key: "rating_focus",
    label: "著重評分",
    weights: {
      rating: 35,
      form: 20,
      going: 15,
      pace_matrix: 10,
      trackwork: 10,
      draw_distance: 10,
    },
  },
  {
    key: "form_focus",
    label: "著重近況",
    weights: {
      rating: 15,
      form: 30,
      going: 10,
      pace_matrix: 10,
      trackwork: 25,
      draw_distance: 10,
    },
  },
  {
    key: "going_focus",
    label: "著重場地",
    weights: {
      rating: 10,
      form: 10,
      going: 25,
      pace_matrix: 25,
      trackwork: 15,
      draw_distance: 15,
    },
  },
  {
    key: "balanced",
    label: "均衡",
    weights: {
      rating: 15,
      form: 15,
      going: 20,
      pace_matrix: 20,
      trackwork: 15,
      draw_distance: 15,
    },
  },
];

export const DEFAULT_PRESET_KEY = "balanced";

export function getPresetByKey(key) {
  return WEIGHT_PRESETS.find((p) => p.key === key) || WEIGHT_PRESETS.find((p) => p.key === DEFAULT_PRESET_KEY);
}

export const DEFAULT_WEIGHTS = { ...getPresetByKey(DEFAULT_PRESET_KEY).weights };

export const WEIGHT_DEFINITIONS = [
  { key: "rating", label: "評分與減分優勢", desc: "現時評分、對比上次贏馬評分與負磅" },
  { key: "form", label: "近 6 仗賽績勢頭", desc: "近期名次與負於頭馬距離加權" },
  { key: "going", label: "擅長場地契合", desc: "對應快地或慢地／變化地上名表現" },
  { key: "pace_matrix", label: "場地 × 步速矩陣", desc: "標準時間步速交叉表現與跑法契合" },
  { key: "trackwork", label: "近期試閘與快跳", desc: "試閘走勢、快跳頻率與末段締速" },
  { key: "draw_distance", label: "檔位與同程表現", desc: "馬場排檔統計與同程過往戰績" },
];

export const DEFAULT_TEMPERATURE = 12.0;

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
 * 依據本場設定的場地分類（fast / slow）抽取單匹馬的 6 大維度分數
 */
export function extractActiveFeatureScores(horse, goingCategory) {
  const f = horse.model_features || {};
  const isSlow = goingCategory === "slow";
  return {
    rating: Number(f.rating_score ?? 50),
    form: Number(f.form_score ?? 50),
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
 *
 * @param {object} race - 場次物件
 * @param {object} weights - 6 項權重
 * @param {number} temperature - Softmax 溫度參數 τ
 * @param {string} goingCategory - 'fast' 或 'slow'
 * @param {object} manualOddsMap - { [horseKey]: number } 手動覆寫的獨贏賠率
 */
export function evaluateRace(race, weights, temperature, goingCategory, manualOddsMap = {}) {
  const normW = normalizeWeights(weights);
  const tau = Math.max(4.0, Number(temperature) || DEFAULT_TEMPERATURE);
  const horses = race.horses || [];

  const activeItems = [];
  const computedBySaddle = new Map();

  for (const h of horses) {
    const scores = extractActiveFeatureScores(h, goingCategory);
    const composite =
      scores.rating * normW.rating +
      scores.form * normW.form +
      scores.going * normW.going +
      scores.pace_matrix * normW.pace_matrix +
      scores.trackwork * normW.trackwork +
      scores.draw_distance * normW.draw_distance;

    const oddsKey = `${race.race_no}_${h.saddle_no}`;
    const hasManualOdds = Object.prototype.hasOwnProperty.call(manualOddsMap, oddsKey);
    const effectiveOdds = hasManualOdds ? manualOddsMap[oddsKey] : h.win_odds;

    const item = {
      horse: h,
      scores,
      composite: Number(composite.toFixed(2)),
      effectiveOdds: typeof effectiveOdds === "number" && effectiveOdds > 1.0 ? effectiveOdds : null,
      hasManualOdds,
      winProb: null,
      fairOdds: null,
      ev: null,
      overlayRatio: null,
      isPositiveEv: false,
      isLongshotValue: false,
    };
    computedBySaddle.set(h.saddle_no, item);
    if (!h.scratched) {
      activeItems.push(item);
    }
  }

  // Softmax 轉換為勝率（減去最大值避免 exp 溢位）
  if (activeItems.length > 0) {
    const maxScore = Math.max(...activeItems.map((x) => x.composite));
    const exps = activeItems.map((x) => Math.exp((x.composite - maxScore) / tau));
    const sumExp = exps.reduce((a, b) => a + b, 0);

    activeItems.forEach((item, idx) => {
      const prob = exps[idx] / sumExp;
      item.winProb = prob;
      item.fairOdds = prob > 0 ? 1 / prob : null;

      if (item.effectiveOdds !== null && item.effectiveOdds > 1.0) {
        const ev = prob * item.effectiveOdds - 1.0;
        item.ev = ev;
        item.overlayRatio = item.fairOdds ? item.effectiveOdds / item.fairOdds : null;
        item.isPositiveEv = ev > 0;
        item.isLongshotValue = ev >= LONGSHOT_EV_THRESHOLD && item.effectiveOdds >= LONGSHOT_MIN_ODDS;
      }
    });
  }

  return horses.map((h) => computedBySaddle.get(h.saddle_no));
}
