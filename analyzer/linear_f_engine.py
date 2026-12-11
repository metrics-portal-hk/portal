"""16 維 Z-Score Linear_F 事前量化評分引擎、5 維正交共振（ortho_score）、P1b 止血注碼與場次高勝算環境／地雷標記。

設計原則：
1. 線上推論 100% 獨立讀取靜態設定檔 `analyzer/linear_f_model.json`，完全不依賴 `data/backtest_3seasons_cache/` 或 `scripts/`。
2. 強制呼叫 `analyzer.data_sanitizer.sanitize_race_data` 執行 4 條資料清洗硬規則與班次補救。
3. 嚴格區分兩組機率／值博欄位：
   - `pre_race_win_prob` / `pre_race_fair_odds` / `pre_race_ev`：純事前 16 維 Linear_F（0% 臨場落飛），供「全場焦點」與事前分析鎖定使用。
   - `live_win_prob` / `live_ev`：8 維實戰優選融合 30% 臨場落飛模組，供單場即時追蹤切換使用。
4. 離線重新擬合係數入口（僅本機維護時手動執行）：
   py -m analyzer.linear_f_engine --fit-from-cache
   py -m analyzer.linear_f_engine --recompute-online
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from analyzer.data_sanitizer import (
    extract_incident_signals,
    infer_race_class,
    sanitize_raceday_payload,
)
from analyzer.data_validator import validate_and_heal_raceday
from scraper.analytics.feature_scorer import (
    DEFAULT_SOFTMAX_TEMP,
    DEFAULT_WEIGHTS,
    EV_MAX_ODDS,
    EV_MIN_WIN_PROB,
    recalculate_race_ev,
)
from scraper.config import DATA_DIR, HISTORY_DIR, INDEX_PATH, LATEST_RACEDAY_PATH

MODEL_CONFIG_PATH = Path(__file__).resolve().parent / "linear_f_model.json"

FEATURE_NAMES = [
    "f_recent6_form",
    "f_last_beaten",
    "f_sec400_z",
    "f_sec200_kick",
    "f_unlucky_last",
    "f_vet_red_90d",
    "f_career_bleed_roar",
    "f_rail_draw_bias",
    "f_pace_style_fit",
    "f_cd_going_apt",
    "f_jockey_90d",
    "f_trainer_90d",
    "f_jt_combo_365d",
    "f_class_drop",
    "f_weight_relief",
    "f_layoff_fresh",
]

ORTHO_WEIGHTS = {
    "f_pace_style_fit": 0.35,
    "f_rail_draw_bias": 0.25,
    "f_weight_relief": 0.15,
    "f_unlucky_last": 0.15,
    "f_class_drop": 0.10,
}

CLASS_MAP = {
    "第五班": 5.0,
    "第四班": 4.0,
    "第三班": 3.0,
    "第二班": 2.0,
    "第一班": 1.0,
    "三級賽": 0.0,
    "二級賽": 0.0,
    "一級賽": 0.0,
    "國際三級賽": 0.0,
    "國際二級賽": 0.0,
    "國際一級賽": 0.0,
    "級際賽": 0.0,
    "四歲馬經典賽事": 1.0,
}

HIGH_CLASS_SET = {
    "第一班",
    "第二班",
    "一級賽",
    "二級賽",
    "三級賽",
    "國際一級賽",
    "國際二級賽",
    "國際三級賽",
    "級際賽",
}

RE_PARENS = re.compile(r"\s*\([^)]*\)\s*")

_CACHED_MODEL_CFG: Optional[dict[str, Any]] = None


def clean_person_name(name: Optional[str]) -> str:
    return RE_PARENS.sub("", str(name or "")).strip()


def _get_dist_bucket(dist_m: Any) -> str:
    d = int(dist_m or 1200)
    if d <= 1200:
        return "sprint"
    if d <= 1650:
        return "mile"
    return "staying"


def _get_draw_bucket(draw: Any) -> str:
    if draw is None:
        return "mid"
    d = int(draw)
    if d <= 4:
        return "inner"
    if d <= 8:
        return "mid"
    return "outer"


def _get_class_num(cls_str: Optional[str]) -> Optional[float]:
    return CLASS_MAP.get(str(cls_str or "").strip())


def _parse_date_ord(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw).strip()[:10]).toordinal()
    except Exception:
        return None


def load_linear_f_model(force_reload: bool = False) -> dict[str, Any]:
    """載入靜態 `analyzer/linear_f_model.json` 係數與先驗設定檔。"""
    global _CACHED_MODEL_CFG
    if _CACHED_MODEL_CFG is not None and not force_reload:
        return _CACHED_MODEL_CFG
    if not MODEL_CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"找不到靜態模型檔 {MODEL_CONFIG_PATH}，請先執行 `py -m analyzer.linear_f_engine --fit-from-cache`。"
        )
    _CACHED_MODEL_CFG = json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8"))
    return _CACHED_MODEL_CFG


def _within_race_zscore(col_vals: list[Optional[float]]) -> list[float]:
    """純 Python 同場標準化 Z-Score（截斷至 [-3.0, +3.0]，缺值填 0.0）。"""
    valid = [float(v) for v in col_vals if v is not None and math.isfinite(float(v))]
    n = len(col_vals)
    if len(valid) < 2:
        return [0.0] * n
    mean = sum(valid) / len(valid)
    var = sum((x - mean) ** 2 for x in valid) / len(valid)
    std = math.sqrt(var)
    if std <= 1e-9:
        return [0.0] * n
    out: list[float] = []
    for v in col_vals:
        if v is None or not math.isfinite(float(v)):
            out.append(0.0)
        else:
            z = (float(v) - mean) / std
            out.append(max(-3.0, min(3.0, z)))
    return out


def _softmax(scores: list[float]) -> list[float]:
    if not scores:
        return []
    m = max(scores)
    exps = [math.exp(max(-30.0, min(30.0, s - m))) for s in scores]
    total = sum(exps) or 1.0
    return [e / total for e in exps]


def _estimate_early_pos_ratio(horse: dict[str, Any], pre_runs: list[dict[str, Any]]) -> Optional[float]:
    ratios: list[float] = []
    for r in pre_runs[:6]:
        rpos = r.get("running_positions") or []
        f_sz = int(r.get("field_size") or 12)
        if isinstance(rpos, list) and len(rpos) > 0 and isinstance(rpos[0], (int, float)) and rpos[0] > 0:
            ratios.append(float(rpos[0]) / max(f_sz, int(rpos[0]), 2))
    if ratios:
        return sum(ratios) / len(ratios)
    rs_pct = (horse.get("running_style") or {}).get("early_position_pct")
    if isinstance(rs_pct, (int, float)):
        return float(rs_pct)
    code = (horse.get("running_style") or {}).get("code")
    return {"leader": 0.16, "stalker": 0.36, "midfield": 0.56, "closer": 0.78}.get(code)


def _compute_live_module_overlay(race: dict[str, Any]) -> None:
    """為每匹馬同步計算融合 30% 臨場落飛模組的 `live_win_prob` / `live_ev`（供單場臨場切換對照）。"""
    w = DEFAULT_WEIGHTS
    tau = DEFAULT_SOFTMAX_TEMP
    going_cat = race.get("going_category") or "fast"
    active = [h for h in (race.get("horses") or []) if not h.get("scratched")]
    if not active:
        return

    live_comps: list[float] = []
    for h in active:
        f = h.get("model_features") or {}
        rs_score = f.get("running_sectional_slow_score", 52.0) if going_cat == "slow" else f.get("running_sectional_fast_score", 52.0)
        vp_score = f.get("vet_pedigree_slow_score", 76.0) if going_cat == "slow" else f.get("vet_pedigree_fast_score", 76.0)
        g_score = f.get("going_slow_score", 50.0) if going_cat == "slow" else f.get("going_fast_score", 50.0)
        m_score = f.get("pace_matrix_slow_going_score", 50.0) if going_cat == "slow" else f.get("pace_matrix_fast_going_score", 50.0)
        base_comp = (
            w["rating"] * f.get("rating_score", 50.0)
            + w["form"] * f.get("form_score", 50.0)
            + w["running_sectional"] * rs_score
            + w["vet_pedigree"] * vp_score
            + w["going"] * g_score
            + w["pace_matrix"] * m_score
            + w["trackwork"] * f.get("trackwork_score", 50.0)
            + w["draw_distance"] * f.get("draw_distance_score", 50.0)
        )
        dyn_mod = h.get("live_odds_module") or {}
        dyn_score = float(dyn_mod.get("module_score", 50.0)) if isinstance(dyn_mod.get("module_score"), (int, float)) else 50.0
        live_comp = 0.70 * base_comp + 0.30 * dyn_score
        live_comps.append(live_comp)

    max_c = max(live_comps)
    exps = [math.exp((c - max_c) / max(tau, 4.0)) for c in live_comps]
    sum_exp = sum(exps) or 1.0
    for h, e_val in zip(active, exps):
        prob = e_val / sum_exp
        w_odd = h.get("win_odds")
        ev = round(prob * float(w_odd) - 1.0, 4) if isinstance(w_odd, (int, float)) and w_odd > 1.0 else None
        h["live_win_prob"] = round(prob, 4)
        h["live_fair_odds"] = round(1.0 / prob, 2) if prob > 0 else None
        h["live_ev"] = ev


def apply_linear_f_and_tags_to_race(
    race: dict[str, Any],
    rd_date: str = "",
    venue_code: str = "ST",
    model_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """對單場賽事執行 16 維 Linear_F 事前推論、ortho_score、場次高勝算環境／地雷標記與 P1b 注碼建議。"""
    cfg = model_cfg or load_linear_f_model()
    priors = cfg.get("priors") or {}
    theta_map = cfg.get("theta_map") or {}
    theta = [float(theta_map.get(fn, 0.0)) for fn in FEATURE_NAMES]

    prior_w = float(priors.get("global_win_rate", 0.084))
    prior_p = float(priors.get("global_top3_rate", 0.252))
    prior_blend = 0.5 * prior_w + 0.5 * prior_p
    rail_draw_rates = priors.get("rail_draw_rates") or {}
    track_front_edges = priors.get("track_front_edges") or {}
    jockey_rates = priors.get("jockey_90d_rates") or {}
    trainer_rates = priors.get("trainer_90d_rates") or {}
    jt_rates = priors.get("jt_365d_rates") or {}

    horses_all = race.get("horses") or []
    active = [h for h in horses_all if not h.get("scratched")]
    n = len(active)
    if n == 0:
        return race

    t_ord = _parse_date_ord(rd_date)
    surf = str(race.get("surface") or "草地")
    dist_m = int(race.get("distance_m") or 1200)
    d_bkt = _get_dist_bucket(dist_m)
    rail_key = str(race.get("rail_code") or ("AWT" if "全天候" in surf else "A")).upper()
    going_cat = str(race.get("going_category") or "fast")
    race_cls = infer_race_class(race.get("race_class"), race.get("rating_band"), str(race.get("race_name") or ""))
    race["race_class"] = race_cls
    curr_cls_num = _get_class_num(race_cls)

    # 先過濾嚴格早於 rd_date 的過往賽績
    pre_runs_list: list[list[dict[str, Any]]] = []
    early_ratios: list[Optional[float]] = []
    for h in active:
        raw_runs = h.get("recent_runs") or []
        pre = [
            r for r in raw_runs
            if not rd_date or not r.get("date") or str(r["date"])[:10] < rd_date
        ]
        pre_runs_list.append(pre)
        early_ratios.append(_estimate_early_pos_ratio(h, pre))

    leader_count = sum(
        1
        for idx, h in enumerate(active)
        if (early_ratios[idx] is not None and early_ratios[idx] <= 0.28)
        or ((h.get("running_style") or {}).get("code") == "leader")
    )
    debut_count = sum(1 for pre in pre_runs_list if len(pre) == 0)
    pace_pressure = 1.0 if leader_count <= 1 else (0.0 if leader_count == 2 else -1.0)
    front_edge = float(track_front_edges.get(f"{venue_code}|{surf}|{rail_key}", 0.0))

    weights_valid = [float(h["weight_lb"]) for h in active if isinstance(h.get("weight_lb"), (int, float))]
    race_mean_wt = (sum(weights_valid) / len(weights_valid)) if weights_valid else 125.0

    # 建立 (K=16, N) 原始特徵矩陣欄位
    raw_cols: list[list[Optional[float]]] = [[None] * n for _ in range(len(FEATURE_NAMES))]
    inc_signals_list: list[dict[str, Any]] = []

    for i, h in enumerate(active):
        runs = pre_runs_list[i]
        inc_sig = extract_incident_signals(h, rd_date)
        inc_signals_list.append(inc_sig)

        # 1. f_recent6_form & 2. f_last_beaten
        if runs:
            w_sum = 0.0
            s_sum = 0.0
            for k_idx, pr in enumerate(runs[:6]):
                rk = pr.get("rank")
                if not isinstance(rk, int):
                    continue
                w = 0.8 ** k_idx
                f_sz = max(2, int(pr.get("field_size") or 12), rk)
                rk_score = max(0.0, (f_sz - rk) / (f_sz - 1.0))
                bl_raw = pr.get("beaten_lengths")
                bl = min(12.0, max(0.0, float(bl_raw if isinstance(bl_raw, (int, float)) else 6.0)))
                bl_score = 1.0 - bl / 12.0
                s_sum += w * (0.55 * rk_score + 0.45 * bl_score)
                w_sum += w
            if w_sum > 0:
                raw_cols[0][i] = s_sum / w_sum

            last_bl_raw = runs[0].get("beaten_lengths")
            last_bl = min(12.0, max(0.0, float(last_bl_raw if isinstance(last_bl_raw, (int, float)) else 6.0)))
            raw_cols[1][i] = -last_bl

        # 3. f_sec400_z & 4. f_sec200_kick（源自已清洗之 recent_splits）
        splits = [
            sp for sp in ((h.get("running_sectional") or {}).get("recent_splits") or [])
            if not rd_date or not sp.get("date") or str(sp["date"])[:10] < rd_date
        ][:3]
        if splits:
            w4, s4 = 0.0, 0.0
            w2, s2 = 0.0, 0.0
            for k_idx, sp in enumerate(splits):
                wk = 0.8 ** k_idx
                s400 = sp.get("last_400m_sec")
                s200 = sp.get("last_200m_sec")
                diff_std = sp.get("diff_vs_std_sec")
                if isinstance(diff_std, (int, float)):
                    s4 += wk * (-float(diff_std))
                    w4 += wk
                elif isinstance(s400, (int, float)):
                    s4 += wk * (23.8 - float(s400))
                    w4 += wk
                if isinstance(s400, (int, float)) and isinstance(s200, (int, float)):
                    mid2 = float(s400) - float(s200)
                    # 正值代表後 200m 絕對快且相對中段 200m 更能加速／不減速
                    kick_val = 0.65 * (12.0 - float(s200)) + 0.35 * (mid2 - float(s200))
                    s2 += wk * kick_val
                    w2 += wk
            if w4 > 0:
                raw_cols[2][i] = s4 / w4
            if w2 > 0:
                raw_cols[3][i] = s2 / w2

        # 5. f_unlucky_last, 6. f_vet_red_90d, 7. f_career_bleed_roar
        raw_cols[4][i] = float(inc_sig["unlucky_score"])
        raw_cols[5][i] = 1.0 if inc_sig["has_vet_red_90d"] else 0.0
        raw_cols[6][i] = 1.0 if inc_sig["has_career_bleed_roar"] else 0.0

        # 8. f_rail_draw_bias
        dr_bkt = _get_draw_bucket(h.get("draw"))
        rd_key = f"{venue_code}|{surf}|{d_bkt}|{rail_key}|{dr_bkt}"
        raw_cols[7][i] = float(rail_draw_rates.get(rd_key, prior_blend))

        # 9. f_pace_style_fit
        er = early_ratios[i]
        if er is not None:
            raw_cols[8][i] = (0.5 - er) * (pace_pressure + 4.0 * front_edge)

        # 10. f_cd_going_apt（PIT 貝葉斯平滑 m=6）
        if runs:
            cd_runs = [
                r for r in runs
                if str(r.get("surface") or "") == surf
                and _get_dist_bucket(r.get("distance_m")) == d_bkt
                and str(r.get("going_category") or "fast") == going_cat
            ]
            g_runs = [r for r in runs if str(r.get("going_category") or "fast") == going_cat]
            d_runs = [
                r for r in runs
                if str(r.get("surface") or "") == surf
                and _get_dist_bucket(r.get("distance_m")) == d_bkt
            ]

            def _t3_rate(lst: list[dict[str, Any]]) -> float:
                t3 = sum(1 for x in lst if isinstance(x.get("rank"), int) and x["rank"] <= 3)
                return (t3 + 6.0 * prior_p) / (len(lst) + 6.0)

            raw_cols[9][i] = 0.50 * _t3_rate(cd_runs) + 0.25 * _t3_rate(g_runs) + 0.25 * _t3_rate(d_runs)

        # 11. f_jockey_90d, 12. f_trainer_90d, 13. f_jt_combo_365d
        j_name = clean_person_name(h.get("jockey"))
        t_name = clean_person_name(h.get("trainer"))
        conn_jt = (h.get("connections") or {}).get("jockey_trainer") or {}
        obs_jt = None
        if isinstance(conn_jt.get("starts"), int) and conn_jt["starts"] > 0:
            obs_jt = (
                0.5 * ((float(conn_jt.get("win_rate") or 0.0) / 100.0) * conn_jt["starts"] + 15.0 * prior_w)
                + 0.5 * ((float(conn_jt.get("top3_rate") or 0.0) / 100.0) * conn_jt["starts"] + 15.0 * prior_p)
            ) / (conn_jt["starts"] + 15.0)
        jt_prior = jt_rates.get(f"{j_name}|{t_name}")
        raw_cols[10][i] = float(jockey_rates.get(j_name, prior_blend))
        raw_cols[11][i] = float(trainer_rates.get(t_name, prior_blend))
        if jt_prior is not None and obs_jt is not None:
            raw_cols[12][i] = 0.65 * float(jt_prior) + 0.35 * obs_jt
        else:
            raw_cols[12][i] = float(jt_prior if jt_prior is not None else (obs_jt if obs_jt is not None else prior_blend))

        # 14. f_class_drop
        prev_cls_num = _get_class_num(runs[0].get("race_class")) if runs else None
        if curr_cls_num is not None and prev_cls_num is not None:
            raw_cols[13][i] = float(curr_cls_num - prev_cls_num)
        elif (h.get("class_distance_changes") or {}).get("is_class_drop"):
            raw_cols[13][i] = 1.0
        else:
            raw_cols[13][i] = 0.0

        # 15. f_weight_relief
        curr_wt = float(h["weight_lb"]) if isinstance(h.get("weight_lb"), (int, float)) else race_mean_wt
        rel_wt = (race_mean_wt - curr_wt) / 10.0
        if runs and isinstance(runs[0].get("weight_lb"), (int, float)):
            chg_wt = (float(runs[0]["weight_lb"]) - curr_wt) / 10.0
            raw_cols[14][i] = 0.5 * chg_wt + 0.5 * rel_wt
        else:
            raw_cols[14][i] = rel_wt

        # 16. f_layoff_fresh
        days_off = (h.get("rail_layoff") or {}).get("days_off")
        if days_off is None and runs and t_ord is not None:
            prev_ord = _parse_date_ord(runs[0].get("date"))
            if prev_ord is not None:
                days_off = t_ord - prev_ord
        if isinstance(days_off, (int, float)):
            if 14 <= days_off <= 45:
                raw_cols[15][i] = 1.0
            elif days_off < 14:
                raw_cols[15][i] = 0.2
            elif days_off <= 75:
                raw_cols[15][i] = 0.0
            else:
                raw_cols[15][i] = -1.0

    # 同場標準化 Z-Score 矩陣 Z[i][k]
    z_cols = [_within_race_zscore(raw_cols[k]) for k in range(len(FEATURE_NAMES))]
    utilities = [
        sum(z_cols[k][i] * theta[k] for k in range(len(FEATURE_NAMES)))
        for i in range(n)
    ]
    pre_probs = _softmax(utilities)

    # 5 維市場低估正交共振分 ortho_score（固定實證比例 35/25/15/15/10，再做同場標準化）
    idx_map = {name: idx for idx, name in enumerate(FEATURE_NAMES)}
    ortho_raw = [
        sum(z_cols[idx_map[fname]][i] * w for fname, w in ORTHO_WEIGHTS.items())
        for i in range(n)
    ]
    ortho_z = _within_race_zscore([float(v) for v in ortho_raw])
    ortho_order = sorted(range(n), key=lambda idx: ortho_z[idx], reverse=True)
    ortho_ranks = {idx: rank_i + 1 for rank_i, idx in enumerate(ortho_order)}

    # 同步 8 維實戰優選 + 30% 臨場落飛分數作為 live_win_prob / live_ev
    _compute_live_module_overlay(race)

    # 市場前 3 熱門（供判定「谷草內檔過熱警號」）
    odds_ranked = sorted(
        [
            (i, float(h["win_odds"]))
            for i, h in enumerate(active)
            if isinstance(h.get("win_odds"), (int, float)) and h["win_odds"] > 1.0
        ],
        key=lambda x: x[1],
    )
    mkt_top3_indices = {i for i, _ in odds_ranked[:3]}

    # 寫回每匹馬之事前機率、EV、正交分與單駒風險旗標
    has_hv_trap_in_race = False
    for i, h in enumerate(active):
        prob = pre_probs[i]
        w_odd = h.get("win_odds")
        has_odds = isinstance(w_odd, (int, float)) and float(w_odd) > 1.0
        odds_f = float(w_odd) if has_odds else None
        ev = (prob * odds_f - 1.0) if odds_f is not None else None

        h["pre_race_win_prob"] = round(prob, 4)
        h["pre_race_fair_odds"] = round(1.0 / prob, 2) if prob > 0 else None
        h["pre_race_ev"] = round(ev, 4) if ev is not None else None
        h["ortho_score"] = round(ortho_z[i], 3)
        h["ortho_rank"] = ortho_ranks[i]
        h["has_vet_red_90d"] = inc_signals_list[i]["has_vet_red_90d"]
        h["vet_red_90d_reasons"] = inc_signals_list[i]["vet_red_90d_reasons"]

        # 單駒風險旗標 risk_flags
        risk_flags: list[dict[str, str]] = []
        draw_num = h.get("draw")
        er = early_ratios[i]
        style_code = (h.get("running_style") or {}).get("code")
        is_front_runner = (er is not None and er <= 0.50) or (style_code in ("leader", "stalker"))
        if (
            venue_code == "HV"
            and "草" in surf
            and 1000 <= dist_m <= 1200
            and isinstance(draw_num, int)
            and 1 <= draw_num <= 5
            and is_front_runner
            and i in mkt_top3_indices
        ):
            has_hv_trap_in_race = True
            risk_flags.append(
                {
                    "code": "hv_inner_trap",
                    "label": "谷草內檔過熱警號",
                    "severity": "warn",
                    "detail": f"跑馬地 {dist_m}m 排 {draw_num} 檔前置且為前3熱門，三季實測過度擁擠（-23.2% ROI）",
                }
            )

        if odds_f is not None and odds_f >= 15.0:
            risk_flags.append(
                {
                    "code": "longshot_no_win",
                    "label": "冷門獨贏禁區",
                    "severity": "rule",
                    "detail": f"獨贏賠率 {odds_f:.1f} 倍 >= 15x，P1b 規則強制純位置 $30P（禁買獨贏）",
                }
            )

        if h["has_vet_red_90d"]:
            reasons_txt = "；".join(h["vet_red_90d_reasons"][:2]) or "近 90 日內有健康或退出警示"
            risk_flags.append(
                {
                    "code": "vet_red_90d",
                    "label": "90日健康紅燈",
                    "severity": "danger",
                    "detail": reasons_txt,
                }
            )

        h["risk_flags"] = risk_flags

    # 場次高勝算環境標籤與地雷標籤（100% 事前可知）
    soft_spots: list[dict[str, str]] = []
    if race_cls in HIGH_CLASS_SET:
        soft_spots.append({"code": "high_class", "label": "一二班高班局", "detail": f"{race_cls}賽事結構清晰度較高"})
    if 7 <= n <= 10:
        soft_spots.append({"code": "small_field", "label": "少馬清晰局", "detail": f"僅 {n} 匹出賽，前段擁擠較低"})
    if "全天候" in surf:
        soft_spots.append({"code": "awt_dirt", "label": "泥地結構局", "detail": "沙田全天候泥地血統與跑法結構明確"})
    if leader_count <= 2:
        soft_spots.append({"code": "solo_lead", "label": "單頭領放局", "detail": f"同場領放型馬僅 {leader_count} 匹"})
    if race_cls == "第五班":
        soft_spots.append({"code": "class5_qin", "label": "五班連贏觀察", "detail": "第五班僅適宜連贏結構觀察，不宜獨贏盲買"})

    minefields: list[dict[str, str]] = []
    if has_hv_trap_in_race:
        minefields.append({"code": "hv_inner_trap", "label": "谷草內檔過熱警號", "detail": "谷草短途 1–5 檔前領熱門易被過熱壓低回報"})
    is_c34_chaos = race_cls in ("第三班", "第四班") and (n >= 13 or debut_count >= 2)
    if is_c34_chaos:
        why = f"{n}匹滿閘" if n >= 13 else f"含{debut_count}匹初出馬"
        minefields.append({"code": "c34_chaos", "label": "三四班大混戰", "detail": f"{race_cls}兼{why}，亂度偏高宜謹慎觀望"})
    if n <= 6:
        minefields.append({"code": "small_place_2", "label": "少馬只派2位", "detail": f"出賽僅 {n} 匹位置僅派前2名，P1b 位置注碼改為純獨贏"})

    # P1b 止血注碼分配（事前 Linear_F 與 5 維正交共振候選）
    top1_idx = max(range(n), key=lambda idx: pre_probs[idx])
    eligible_pos_indices = sorted(
        [
            i for i, h in enumerate(active)
            if h.get("pre_race_ev") is not None
            and h["pre_race_ev"] > 0.0
            and h["pre_race_win_prob"] >= EV_MIN_WIN_PROB
            and isinstance(h.get("win_odds"), (int, float))
            and h["win_odds"] <= EV_MAX_ODDS
        ],
        key=lambda idx: active[idx]["pre_race_ev"],
        reverse=True,
    )
    pos_ev_top2 = eligible_pos_indices[:2]
    longshot_top3 = [
        i for i in eligible_pos_indices
        if active[i]["pre_race_ev"] >= 0.15 and float(active[i]["win_odds"]) >= 6.0
    ][:3]
    ortho_picks = [
        i for i in ortho_order
        if active[i]["ortho_score"] >= 0.85
        and not active[i]["has_vet_red_90d"]
        and active[i]["pre_race_win_prob"] >= EV_MIN_WIN_PROB
        and isinstance(active[i].get("win_odds"), (int, float))
        and active[i]["win_odds"] <= EV_MAX_ODDS
    ][:2]

    is_place_to_win_race = n <= 6
    longshot_budget_used = 0
    longshot_budget_cap = 120

    for i, h in enumerate(active):
        w_odd = h.get("win_odds")
        odds_f = float(w_odd) if isinstance(w_odd, (int, float)) and w_odd > 1.0 else None
        is_top1 = i == top1_idx
        is_pos = i in pos_ev_top2
        is_ls = i in longshot_top3
        is_ortho = i in ortho_picks

        roles: list[str] = []
        if is_top1:
            roles.append("首選<6x" if (odds_f is not None and odds_f < 6.0) else "高賠首選觀望")
        if is_pos:
            roles.append("正值博")
        if is_ls:
            roles.append("半冷純位" if (odds_f is not None and odds_f >= 15.0) else "半冷高值博")
        if is_ortho and not is_ls:
            roles.append("正交共振")

        win_stake = 0
        place_stake = 0
        note = ""

        # 先決定是否有資格成為本場出手對象
        qualifies_core = (is_top1 and odds_f is not None and odds_f < 6.0) or is_pos or is_ls or is_ortho
        if qualifies_core and odds_f is not None:
            if odds_f >= 15.0:
                # 冷門獨贏禁區：嚴格純位置 $0W + $30P（少馬 <=6 轉純獨贏 $30W）
                if is_place_to_win_race:
                    win_stake, place_stake = 30, 0
                    note = "少馬只派2位・轉純獨贏"
                else:
                    win_stake, place_stake = 0, 30
                    note = "15x+ 禁買獨贏・純位置止血"
            else:
                # < 15.0x：偏重位置 $10W + $30P（少馬 <=6 轉純獨贏 $40W）
                if is_place_to_win_race:
                    win_stake, place_stake = 40, 0
                    note = "少馬只派2位・轉純獨贏"
                else:
                    win_stake, place_stake = 10, 30
                    note = "P1b 偏重位置配置"

            # 若屬於半冷邊緣候選（非 Top-1 <6x 且 odds >= 6.0），納入單場 $120 總預算封頂控管
            is_core_fav = is_top1 and odds_f < 6.0
            if not is_core_fav and (is_ls or odds_f >= 6.0):
                planned = win_stake + place_stake
                if longshot_budget_used + planned > longshot_budget_cap:
                    rem = longshot_budget_cap - longshot_budget_used
                    if rem >= 30 and not is_place_to_win_race:
                        win_stake, place_stake = 0, 30
                        note = "達單場$120上限・壓縮為純位"
                    else:
                        win_stake, place_stake = 0, 0
                        note = "達單場半冷$120預算上限・列觀望"
                longshot_budget_used += win_stake + place_stake
        elif is_top1 and (odds_f is None or odds_f >= 6.0):
            note = "高賠首選・建議觀望"

        if win_stake > 0 and place_stake > 0:
            label = f"${win_stake}W + ${place_stake}P"
        elif win_stake > 0:
            label = f"純獨贏 ${win_stake}W"
        elif place_stake > 0:
            label = f"純位置 ${place_stake}P"
        elif roles:
            label = "建議觀望"
        else:
            label = "--"

        h["p1b_staking"] = {
            "roles": roles,
            "label": label,
            "win_stake": win_stake,
            "place_stake": place_stake,
            "total_stake": win_stake + place_stake,
            "note": note,
        }

    # 非退出馬清零退馬欄位以免前端誤讀
    for h in horses_all:
        if h.get("scratched"):
            h["pre_race_win_prob"] = None
            h["pre_race_fair_odds"] = None
            h["pre_race_ev"] = None
            h["live_win_prob"] = None
            h["live_ev"] = None
            h["ortho_score"] = None
            h["ortho_rank"] = None
            h["has_vet_red_90d"] = False
            h["vet_red_90d_reasons"] = []
            h["risk_flags"] = []
            h["p1b_staking"] = {"roles": [], "label": "--", "win_stake": 0, "place_stake": 0, "total_stake": 0, "note": ""}

    # 場次分頁訊號燈精選判斷（修正 9/9 全亮問題）：
    # 必須非「三四班大混戰」地雷，且滿足高強度結構高勝算環境（高班 / 少馬 / 泥地）或「高勝算環境＋乾淨首選<6x」
    strong_structural_spots = [s for s in soft_spots if s["code"] in ("high_class", "small_field", "awt_dirt")]
    top1_h = active[top1_idx]
    top1_odds = top1_h.get("win_odds")
    top1_clean_sub6 = (
        isinstance(top1_odds, (int, float))
        and top1_odds < 6.0
        and len(top1_h.get("risk_flags") or []) == 0
    )
    is_priority_tab = (not is_c34_chaos) and (
        len(strong_structural_spots) > 0
        or top1_clean_sub6
    )

    race["race_tags"] = {
        "soft_spots": soft_spots,
        "minefields": minefields,
        "is_priority_tab": bool(is_priority_tab),
        "has_win_soft_spot": len(strong_structural_spots) > 0,
        "leader_count": leader_count,
        "debut_count": debut_count,
        "field_size": n,
    }
    return race


def apply_linear_f_and_tags_to_raceday(
    dataset: dict[str, Any],
    model_cfg: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """對整份賽馬日 JSON 套用自我檢測自癒 + 資料清洗 + Linear_F 事前推論 + 高勝算環境／地雷標記。"""
    validate_and_heal_raceday(dataset, verbose=True)
    sanitize_raceday_payload(dataset)
    rd = dataset.get("raceday") or {}
    rd_date = str(rd.get("date") or "")
    venue_code = str(rd.get("venue_code") or "ST")
    cfg = model_cfg or load_linear_f_model()
    for race in dataset.get("races") or []:
        apply_linear_f_and_tags_to_race(race, rd_date=rd_date, venue_code=venue_code, model_cfg=cfg)
    return dataset


# =====================================================================
# 離線維護 CLI 工具：擬合 Linear_F 係數 (--fit-from-cache) 與線上重算 (--recompute-online)
# =====================================================================

def fit_linear_f_from_cache_cli() -> Path:
    """僅於本機維護執行：從三季快取清洗並擬合 16 維 Linear_F 靜態係數檔 `analyzer/linear_f_model.json`。"""
    import numpy as np
    from scripts.benter_fusion_pipeline import (
        LAMBDA_GRID_F,
        build_pit_feature_dataset,
        compute_race_loglosses,
        fit_conditional_logit,
        get_class_num,
        get_dist_bucket,
        get_draw_bucket,
        load_and_sanitize_racedays,
        predict_probs,
    )

    sanitized_days, audit = load_and_sanitize_racedays()
    races = build_pit_feature_dataset(sanitized_days, audit)
    if len(races) < 100:
        raise RuntimeError(f"可用清洗場次過少（{len(races)} 場），中止擬合。")

    # 時序前 75% / 後 25% 交叉驗證挑選最優 L2 lambda
    split_idx = max(50, int(len(races) * 0.75))
    tr_sub = races[:split_idx]
    val_sub = races[split_idx:]

    best_lam = LAMBDA_GRID_F[0]
    best_ll = 1e9
    for lam in LAMBDA_GRID_F:
        th = fit_conditional_logit(tr_sub, lambda r: r["Z"], l2_reg=lam)
        pv = predict_probs(val_sub, lambda r: r["Z"], th)
        ll_v = float(compute_race_loglosses(val_sub, pv).mean())
        if ll_v < best_ll:
            best_ll = ll_v
            best_lam = lam

    theta_final = fit_conditional_logit(races, lambda r: r["Z"], l2_reg=best_lam)
    probs_in = predict_probs(races, lambda r: r["Z"], theta_final)
    ll_in = float(compute_race_loglosses(races, probs_in).mean())

    # 彙整全三季截至最新一日的緊湊 PIT 貝葉斯先驗對照表（供線上獨立推論使用，不需快取目錄）
    g_starts, g_wins, g_top3 = 0, 0, 0
    rail_draw_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    track_front_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    jockey_90: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    trainer_90: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    jt_365: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])

    max_ord = max(date.fromisoformat(d["date"]).toordinal() for d in sanitized_days)
    cut_90 = max_ord - 90
    cut_365 = max_ord - 365

    for rd in sanitized_days:
        t_ord = date.fromisoformat(rd["date"]).toordinal()
        venue = rd["venue_code"]
        for race in rd.get("races") or []:
            surf = str(race.get("surface") or "草地")
            d_bkt = get_dist_bucket(race.get("distance_m"))
            rail_key = str(race.get("rail_code") or ("AWT" if "全天候" in surf else "A"))
            active_fin = [
                h for h in (race.get("horses") or [])
                if not h.get("scratched") and isinstance(h.get("rank"), int)
            ]
            fcnt = len(active_fin)
            if fcnt < 2:
                continue
            for h in active_fin:
                rk = int(h["rank"])
                is_w = 1 if rk == 1 else 0
                is_p = 1 if rk <= 3 else 0
                g_starts += 1
                g_wins += is_w
                g_top3 += is_p

                dr_bkt = get_draw_bucket(h.get("draw"))
                rk_str = f"{venue}|{surf}|{d_bkt}|{rail_key}|{dr_bkt}"
                rd_c = rail_draw_counts[rk_str]
                rd_c[0] += 1
                rd_c[1] += is_w
                rd_c[2] += is_p

                rpos = h.get("running_positions") or []
                if isinstance(rpos, list) and rpos and rpos[0]:
                    early_r = float(rpos[0]) / fcnt
                    tf_c = track_front_counts[f"{venue}|{surf}|{rail_key}"]
                    if early_r < 0.35:
                        tf_c[0] += 1
                        tf_c[1] += is_p
                    else:
                        tf_c[2] += 1
                        tf_c[3] += is_p

                j_n = clean_person_name(h.get("jockey"))
                t_n = clean_person_name(h.get("trainer"))
                if t_ord >= cut_90:
                    if j_n:
                        jc = jockey_90[j_n]
                        jc[0] += 1
                        jc[1] += is_w
                        jc[2] += is_p
                    if t_n:
                        tc = trainer_90[t_n]
                        tc[0] += 1
                        tc[1] += is_w
                        tc[2] += is_p
                if t_ord >= cut_365 and j_n and t_n:
                    jtc = jt_365[f"{j_n}|{t_n}"]
                    jtc[0] += 1
                    jtc[1] += is_w
                    jtc[2] += is_p

    pw = g_wins / max(1, g_starts)
    pp = g_top3 / max(1, g_starts)

    def _blend_map(raw_dict: dict[str, list[int]], m: float, min_n: int = 1) -> dict[str, float]:
        out: dict[str, float] = {}
        for k, (cnt, ws, ps) in raw_dict.items():
            if cnt < min_n:
                continue
            wr = (ws + m * pw) / (cnt + m)
            pr = (ps + m * pp) / (cnt + m)
            out[k] = round(0.5 * wr + 0.5 * pr, 5)
        return out

    tf_edges: dict[str, float] = {}
    for k, (fn, fp, on, op) in track_front_counts.items():
        if fn + on < 10:
            continue
        fr = (fp + 30.0 * pp) / (fn + 30.0)
        orr = (op + 30.0 * pp) / (on + 30.0)
        tf_edges[k] = round(fr - orr, 5)

    payload = {
        "model_name": "Linear_F_16D_ZScore",
        "version": "1.0.0",
        "fitted_at": datetime.now(timezone.utc).isoformat(),
        "sample_races": len(races),
        "sample_racedays": audit.active_racedays,
        "lambda_opt": float(best_lam),
        "val_log_loss": round(best_ll, 5),
        "full_in_sample_log_loss": round(ll_in, 5),
        "feature_names": FEATURE_NAMES,
        "theta": [round(float(x), 6) for x in theta_final],
        "theta_map": {fn: round(float(val), 6) for fn, val in zip(FEATURE_NAMES, theta_final)},
        "ortho_weights": ORTHO_WEIGHTS,
        "priors": {
            "global_win_rate": round(pw, 5),
            "global_top3_rate": round(pp, 5),
            "rail_draw_rates": _blend_map(rail_draw_counts, 30.0, min_n=5),
            "track_front_edges": tf_edges,
            "jockey_90d_rates": _blend_map(jockey_90, 25.0, min_n=3),
            "trainer_90d_rates": _blend_map(trainer_90, 25.0, min_n=3),
            "jt_365d_rates": _blend_map(jt_365, 15.0, min_n=5),
        },
    }

    MODEL_CONFIG_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[OK] Saved {MODEL_CONFIG_PATH} ({MODEL_CONFIG_PATH.stat().st_size} bytes), {len(races)} races, lambda={best_lam}, ll={ll_in:.4f}")
    return MODEL_CONFIG_PATH


def recompute_online_data_cli() -> None:
    """使用靜態 Linear_F 模型重算 data/history/*.json、data/latest_raceday.json 與 data/index.json。"""
    from scraper.run import prune_and_rebuild_history_index

    cfg = load_linear_f_model(force_reload=True)
    hist_files = sorted(HISTORY_DIR.glob("*.json"))
    for hpath in hist_files:
        ds = json.loads(hpath.read_text(encoding="utf-8"))
        if ds.get("data_mode") != "live" or not (ds.get("races") or []):
            continue
        apply_linear_f_and_tags_to_raceday(ds, model_cfg=cfg)
        for race in ds.get("races") or []:
            recalculate_race_ev(race)
        hpath.write_text(json.dumps(ds, ensure_ascii=False, indent=2), encoding="utf-8")

        races = ds.get("races") or []
        prio_cnt = sum(1 for r in races if (r.get("race_tags") or {}).get("is_priority_tab"))
        classes = [f"R{r['race_no']}:{r.get('race_class')}" for r in races]
        print(f"[RECOMPUTED] {hpath.name}: {len(races)} races, priority_tabs={prio_cnt}/{len(races)}, classes={classes}")

    entries = prune_and_rebuild_history_index(
        history_dir=HISTORY_DIR,
        index_path=INDEX_PATH,
        latest_path=LATEST_RACEDAY_PATH,
    )
    print(f"[INDEX] Rebuilt data/index.json & data/latest_raceday.json ({len(entries)} live racedays)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Linear_F 16 維事前模型擬合與線上數據重算")
    parser.add_argument("--fit-from-cache", action="store_true", help="從三季本地快取擬合 Linear_F 係數至 linear_f_model.json")
    parser.add_argument("--recompute-online", action="store_true", help="重算 data/history/*.json 與 latest_raceday.json")
    args = parser.parse_args()

    if args.fit_from_cache:
        fit_linear_f_from_cache_cli()
    if args.recompute_online:
        recompute_online_data_cli()
    if not args.fit_from_cache and not args.recompute_online:
        parser.print_help()


if __name__ == "__main__":
    main()
