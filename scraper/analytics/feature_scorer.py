"""8 大維度標準化特徵評分器（0-100 分），供前端值博率模型即時切換 3 組權重模式並計算勝率。"""

from __future__ import annotations

import math
from typing import Any, Optional

WEIGHT_PRESETS = {
    "practical_opt": {
        "label": "實戰優選",
        "weights": {
            "rating": 0.25,
            "form": 0.30,
            "running_sectional": 0.10,
            "vet_pedigree": 0.05,
            "going": 0.10,
            "pace_matrix": 0.10,
            "trackwork": 0.05,
            "draw_distance": 0.05,
        },
    },
    "form_focus": {
        "label": "著重近況",
        "weights": {
            "rating": 0.10,
            "form": 0.25,
            "running_sectional": 0.15,
            "vet_pedigree": 0.05,
            "going": 0.10,
            "pace_matrix": 0.05,
            "trackwork": 0.20,
            "draw_distance": 0.10,
        },
    },
    "going_focus": {
        "label": "著重場地",
        "weights": {
            "rating": 0.10,
            "form": 0.10,
            "running_sectional": 0.15,
            "vet_pedigree": 0.10,
            "going": 0.20,
            "pace_matrix": 0.15,
            "trackwork": 0.10,
            "draw_distance": 0.10,
        },
    },
}

DEFAULT_PRESET_KEY = "practical_opt"
DEFAULT_WEIGHTS = dict(WEIGHT_PRESETS[DEFAULT_PRESET_KEY]["weights"])
DEFAULT_SOFTMAX_TEMP = 6.5

# 精選正值博率門檻（Top-1 純位置 $40P）
EV_MIN_WIN_PROB = 0.15
EV_MAX_ODDS = 10.0
EV_MIN_THRESHOLD = 0.05
EV_MAX_THRESHOLD = 0.60
STRONG_VALUE_MIN_WIN_PROB = 0.15

# 精選半冷高值博門檻（6-15x・Top-1 純位置 $30P）
LONGSHOT_MIN_WIN_PROB = 0.12
LONGSHOT_MIN_ODDS = 6.0
LONGSHOT_MAX_ODDS = 15.0
LONGSHOT_MIN_EV = 0.15
LONGSHOT_MAX_EV = 0.80


def _clamp(val: float, lo: float = 5.0, hi: float = 98.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def _score_rating(
    horse: dict[str, Any],
    field_avg_rating: float,
) -> float:
    """1. 評分與減分優勢分：同場相對評分 + 對比上次贏馬評分差值 + 負磅調整 + 降班首戰加分。"""
    rtg_obj = horse.get("rating") or {}
    cur = rtg_obj.get("current")
    diff_win = rtg_obj.get("diff_from_last_win")
    weight = horse.get("weight_lb")

    score = 52.0
    if isinstance(cur, (int, float)):
        score += (cur - field_avg_rating) * 1.15
    if isinstance(diff_win, (int, float)):
        # 低於上次贏馬評分（負值）加分，高出過多扣分
        score += max(-18.0, min(18.0, -diff_win * 2.2))
    else:
        # 尚未開勝門略減分
        score -= 4.0

    if isinstance(weight, (int, float)):
        # 負磅越輕微調加分（以 125 磅為基準）
        score += (125.0 - weight) * 0.45

    # 降班首戰額外優勢加分
    cls_dist = horse.get("class_distance_changes") or {}
    if cls_dist.get("is_class_drop"):
        score += float(cls_dist.get("class_drop_bonus") or 6.5)

    return _clamp(score)


def _score_recent_form(
    recent_runs: list[dict[str, Any]],
    connections_bonus: float = 0.0,
) -> float:
    """2. 近 6 仗賽績勢頭與人馬騎練正向加權（人馬曾勝／強配升級／騎練王牌約 +2% 至 +4% 加成）。"""
    valid = [r for r in recent_runs[:6] if isinstance(r.get("rank"), int)]
    if not valid:
        return _clamp(45.0 + float(connections_bonus or 0.0))

    recency_weights = [1.0, 0.85, 0.70, 0.55, 0.42, 0.30]
    total_w = 0.0
    weighted_sum = 0.0

    for idx, run in enumerate(valid):
        w = recency_weights[idx] if idx < len(recency_weights) else 0.25
        rank = run["rank"]
        field_size = max(int(run.get("field_size") or 12), rank, 6)
        bl = run.get("beaten_lengths")

        # 名次分（頭馬 95 分，包尾約 20 分）
        rank_pct = 1.0 - (rank - 1) / max(field_size - 1, 1)
        run_score = 22.0 + rank_pct * 70.0
        if rank == 1:
            run_score += 6.0
        elif rank <= 3:
            run_score += 3.0

        # 負馬位修正（只負 1-2 個馬位即使名次稍後仍具競爭力）
        if isinstance(bl, (int, float)):
            if bl <= 1.0:
                run_score += 6.0
            elif bl <= 2.5:
                run_score += 2.0
            elif bl >= 7.0:
                run_score -= min(14.0, (bl - 6.0) * 1.5)

        weighted_sum += run_score * w
        total_w += w

    return _clamp((weighted_sum / total_w) + float(connections_bonus or 0.0))


def _score_going_bucket(summary: dict[str, Any]) -> float:
    """3. 場地適應度分（帶貝氏平滑，避免 1 場極端樣本過度放大）。"""
    starts = int(summary.get("starts") or 0)
    if starts == 0:
        return 48.0

    top3_rate = float(summary.get("top3_rate") or 0.0)
    avg_bl = summary.get("avg_beaten_lengths")
    avg_rank = summary.get("avg_rank")

    raw = 30.0 + (top3_rate * 0.55)
    if isinstance(avg_bl, (int, float)):
        raw += max(-15.0, min(15.0, (3.5 - avg_bl) * 3.5))
    elif isinstance(avg_rank, (int, float)):
        raw += max(-12.0, min(12.0, (6.5 - avg_rank) * 2.5))

    # 樣本數平滑（3 場達 60% 信心，6 場以上達 85%+）
    confidence = starts / (starts + 2.5)
    smoothed = 50.0 * (1.0 - confidence) + raw * confidence
    return _clamp(smoothed)


def _score_pace_matrix_for_going(
    matrix: dict[str, dict[str, Any]],
    going_cat: str,
    pace_shape_code: str,
    running_style_code: str,
) -> float:
    """4. 場地 × 步速矩陣與同場步速壓力動態聯動加權。

    - 單頭領放（solo_lead）：大幅提升前領馬與慢步速矩陣佳者之加權。
    - 前段火併（hot_pace）：大幅提升後追馬與快步速矩陣佳者之加權。
    """
    if pace_shape_code == "hot_pace":
        target_keys = [f"{going_cat}_going_fast_pace"]
        style_bonus = {"closer": 12.0, "midfield": 5.0, "stalker": -1.0, "leader": -9.0}.get(
            running_style_code, 0.0
        )
        matrix_boost_mult = 1.25
    elif pace_shape_code == "solo_lead":
        target_keys = [f"{going_cat}_going_slow_pace"]
        style_bonus = {"leader": 12.0, "stalker": 5.5, "midfield": -1.5, "closer": -8.0}.get(
            running_style_code, 0.0
        )
        matrix_boost_mult = 1.25
    else:
        target_keys = [f"{going_cat}_going_fast_pace", f"{going_cat}_going_slow_pace"]
        style_bonus = {"stalker": 4.0, "leader": 2.0, "midfield": 2.0, "closer": 0.0}.get(
            running_style_code, 0.0
        )
        matrix_boost_mult = 1.0

    total_runs = 0
    weighted_raw = 0.0
    for key in target_keys:
        cell = matrix.get(key) or {}
        runs = int(cell.get("runs") or 0)
        if runs <= 0:
            continue
        top3 = float(cell.get("top3_rate") or 0.0)
        avg_bl = cell.get("avg_beaten_lengths")
        avg_rk = cell.get("avg_rank")
        cell_score = 32.0 + top3 * 0.48
        if isinstance(avg_bl, (int, float)):
            cell_score += max(-14.0, min(14.0, (3.5 - avg_bl) * 3.2))
        if isinstance(avg_rk, (int, float)):
            cell_score += max(-10.0, min(10.0, (6.0 - avg_rk) * 2.0))
        weighted_raw += cell_score * runs
        total_runs += runs

    if total_runs == 0:
        return _clamp(50.0 + style_bonus)

    raw_avg = weighted_raw / total_runs
    confidence = total_runs / (total_runs + 2.0)
    # 針對單頭領放／前段火併放大對應步速矩陣的偏離度加權
    deviation = (raw_avg - 50.0) * matrix_boost_mult
    blended = 50.0 + deviation * confidence + style_bonus
    return _clamp(blended)


def _score_trackwork(
    barrier_trials: list[dict[str, Any]],
    fast_gallops: list[dict[str, Any]],
    gear_bonus: float = 0.0,
) -> float:
    """5. 近期試閘、快跳狀態與關鍵正向配備變動（+3% 至 +5% 狀態加權）評分。"""
    score = 48.0

    # 試閘加權
    if barrier_trials:
        latest_trial = barrier_trials[0]
        rank = latest_trial.get("rank")
        comment = latest_trial.get("comment") or ""
        if rank == 1:
            score += 16.0
        elif isinstance(rank, int) and rank <= 3:
            score += 10.0
        elif "貫注" in comment or "吸引" in comment or "率先" in comment:
            score += 9.0
        else:
            score += 4.0

    # 快跳次數與末段締速
    gallop_count = len(fast_gallops)
    score += min(10.0, gallop_count * 2.5)

    finals = [
        g["final_400m_sec"]
        for g in fast_gallops[:3]
        if isinstance(g.get("final_400m_sec"), (int, float))
    ]
    if finals:
        best_final = min(finals)
        if best_final <= 22.8:
            score += 14.0
        elif best_final <= 23.8:
            score += 9.0
        elif best_final <= 25.0:
            score += 4.0
        elif best_final >= 27.0:
            score -= 4.0

    # 正向配備變動加分（如初戴眼罩 B1 +5.0、初戴羊毛面箍 CP1 +4.0、重戴眼罩 +3.5）
    score += float(gear_bonus or 0.0)

    return _clamp(score)


def _score_draw_and_distance(
    horse: dict[str, Any],
    race_meta: dict[str, Any],
    past_runs: list[dict[str, Any]],
) -> float:
    """6. 檔位優勢與同途程賽績評分。"""
    score = 52.0
    draw = horse.get("draw")
    venue = race_meta.get("venue_code") or "ST"
    dist = int(race_meta.get("distance_m") or 1200)
    surface = race_meta.get("surface") or "草地"

    # 檔位統計微調（跑馬地轉彎急，內檔 1-5 檔優勢較大；沙田 1000 直路外檔反較佳）
    if isinstance(draw, int):
        if venue == "ST" and dist == 1000 and surface == "草地":
            if draw >= 10:
                score += 8.0
            elif draw <= 4:
                score -= 5.0
        elif venue == "HV":
            if draw <= 4:
                score += 9.0
            elif draw >= 10:
                score -= 8.0
        else:
            if draw <= 5:
                score += 5.0
            elif draw >= 12:
                score -= 6.0

    # 同途程（誤差 ±50 米）過往表現
    same_dist = [
        r for r in past_runs
        if isinstance(r.get("rank"), int) and abs(int(r.get("distance_m") or 0) - dist) <= 50
    ]
    if same_dist:
        wins = sum(1 for r in same_dist if r["rank"] == 1)
        top3 = sum(1 for r in same_dist if r["rank"] <= 3)
        rate = top3 / len(same_dist)
        score += (rate - 0.25) * 28.0 + min(10.0, wins * 4.0)

    # 窄跑道移欄（C / C+3）內檔 1-3 檔額外加分
    rl_info = horse.get("rail_layoff") or {}
    if rl_info.get("is_narrow_inner_draw"):
        score += float(rl_info.get("rail_draw_bonus") or 4.0)

    return _clamp(score)


def compute_race_model_features(
    horses: list[dict[str, Any]],
    race_meta: dict[str, Any],
    pace_forecast: dict[str, Any],
    past_runs_by_horse: dict[str, list[dict[str, Any]]],
) -> None:
    """就地為該場所有馬匹填入 model_features（0-100 標準化特徵分數）。"""
    ratings = [
        h["rating"]["current"]
        for h in horses
        if not h.get("scratched") and isinstance((h.get("rating") or {}).get("current"), (int, float))
    ]
    field_avg_rating = sum(ratings) / len(ratings) if ratings else 60.0
    pace_shape_code = pace_forecast.get("pace_shape_code") or (
        "hot_pace"
        if pace_forecast.get("pace_code") == "fast_pace"
        else ("solo_lead" if pace_forecast.get("pace_code") == "slow_pace" else "even_pace")
    )

    for h in horses:
        hid = h.get("horse_id") or str(h.get("saddle_no"))
        all_runs = past_runs_by_horse.get(hid, h.get("recent_runs") or [])
        going_stats = h.get("going_stats") or {}
        matrix = h.get("going_pace_matrix") or {}
        style_code = (h.get("running_style") or {}).get("code") or "unknown"
        gear_bonus = float((h.get("gear_changes") or {}).get("score_bonus") or 0.0)
        conn_bonus = float((h.get("connections") or {}).get("score_bonus") or 0.0)

        rs_info = h.get("running_sectional") or {}
        vp_info = h.get("vet_pedigree") or {}

        h["model_features"] = {
            "rating_score": _score_rating(h, field_avg_rating),
            "form_score": _score_recent_form(h.get("recent_runs") or [], connections_bonus=conn_bonus),
            "running_sectional_fast_score": float(rs_info.get("fast_score", 52.0)),
            "running_sectional_slow_score": float(rs_info.get("slow_score", 52.0)),
            "vet_pedigree_fast_score": float(vp_info.get("fast_score", 76.0)),
            "vet_pedigree_slow_score": float(vp_info.get("slow_score", 76.0)),
            "going_fast_score": _score_going_bucket(going_stats.get("fast") or {}),
            "going_slow_score": _score_going_bucket(going_stats.get("slow") or {}),
            "pace_matrix_fast_going_score": _score_pace_matrix_for_going(
                matrix, "fast", pace_shape_code, style_code
            ),
            "pace_matrix_slow_going_score": _score_pace_matrix_for_going(
                matrix, "slow", pace_shape_code, style_code
            ),
            "trackwork_score": _score_trackwork(
                h.get("barrier_trials") or [],
                h.get("fast_gallops") or [],
                gear_bonus=gear_bonus,
            ),
            "draw_distance_score": _score_draw_and_distance(h, race_meta, all_runs),
        }


def recalculate_race_ev(
    race: dict[str, Any],
    weights: Optional[dict[str, float]] = None,
    temperature: float = DEFAULT_SOFTMAX_TEMP,
) -> None:
    """依據最新獨贏賠率與已儲存之 model_features，就地重算全場基準勝率、合理賠率與值博率（EV）。"""
    w = weights or DEFAULT_WEIGHTS
    going_cat = race.get("going_category") or "fast"
    horses = race.get("horses") or []
    active = [h for h in horses if not h.get("scratched")]
    if not active:
        return

    composites: list[float] = []
    for h in active:
        f = h.get("model_features") or {}
        rs_score = (
            f.get("running_sectional_slow_score", 52.0)
            if going_cat == "slow"
            else f.get("running_sectional_fast_score", 52.0)
        )
        vp_score = (
            f.get("vet_pedigree_slow_score", 76.0)
            if going_cat == "slow"
            else f.get("vet_pedigree_fast_score", 76.0)
        )
        g_score = f.get("going_slow_score", 50.0) if going_cat == "slow" else f.get("going_fast_score", 50.0)
        m_score = (
            f.get("pace_matrix_slow_going_score", 50.0)
            if going_cat == "slow"
            else f.get("pace_matrix_fast_going_score", 50.0)
        )
        comp = (
            w.get("rating", 0.25) * f.get("rating_score", 50.0)
            + w.get("form", 0.30) * f.get("form_score", 50.0)
            + w.get("running_sectional", 0.10) * rs_score
            + w.get("vet_pedigree", 0.05) * vp_score
            + w.get("going", 0.10) * g_score
            + w.get("pace_matrix", 0.10) * m_score
            + w.get("trackwork", 0.05) * f.get("trackwork_score", 50.0)
            + w.get("draw_distance", 0.05) * f.get("draw_distance_score", 50.0)
        )
        composites.append(comp)

    max_c = max(composites)
    exps = [math.exp((c - max_c) / max(temperature, 4.0)) for c in composites]
    sum_exp = sum(exps) or 1.0

    ev_items: list[tuple[dict[str, Any], float, float, Optional[float], Optional[float]]] = []
    eligible_pos: list[tuple[int, float]] = []
    eligible_ls: list[tuple[int, float]] = []

    for idx, (h, comp, e_val) in enumerate(zip(active, composites, exps)):
        prob = e_val / sum_exp
        fair_odds = round(1.0 / prob, 2) if prob > 0 else None
        win_odds = h.get("win_odds")
        ev = round(prob * float(win_odds) - 1.0, 4) if isinstance(win_odds, (int, float)) and win_odds > 1.0 else None
        ev_items.append((h, comp, prob, fair_odds, ev))
        if ev is not None and isinstance(win_odds, (int, float)) and win_odds > 1.0:
            odd_f = float(win_odds)
            if (EV_MIN_THRESHOLD <= ev <= EV_MAX_THRESHOLD) and prob >= EV_MIN_WIN_PROB and odd_f <= EV_MAX_ODDS:
                eligible_pos.append((idx, ev))
            if (LONGSHOT_MIN_EV <= ev <= LONGSHOT_MAX_EV) and prob >= LONGSHOT_MIN_WIN_PROB and (LONGSHOT_MIN_ODDS <= odd_f <= LONGSHOT_MAX_ODDS):
                eligible_ls.append((idx, ev))

    eligible_pos.sort(key=lambda pair: pair[1], reverse=True)
    eligible_ls.sort(key=lambda pair: pair[1], reverse=True)
    top1_pos_index = eligible_pos[0][0] if eligible_pos else None
    top1_ls_index = eligible_ls[0][0] if eligible_ls else None

    for idx, (h, comp, prob, fair_odds, ev) in enumerate(ev_items):
        is_pos_ev = idx == top1_pos_index
        is_strong_val = bool(is_pos_ev and prob >= STRONG_VALUE_MIN_WIN_PROB)
        is_ls_val = idx == top1_ls_index
        h["ev_snapshot"] = {
            "composite_score": round(comp, 2),
            "model_win_prob": round(prob, 4),
            "fair_odds": fair_odds,
            "expected_value": ev,
            "is_positive_ev": is_pos_ev,
            "is_top_positive_ev": is_pos_ev,
            "is_strong_value": is_strong_val,
            "is_longshot_value": is_ls_val,
        }
