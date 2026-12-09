"""馬匹跑法風格自動歸類（前領／跟前／居中／後追）與同場步速預測模組。"""

from __future__ import annotations

from typing import Any


def analyze_running_style(past_runs: list[dict[str, Any]], max_sample: int = 10) -> dict[str, Any]:
    """依據過往賽績的「沿途走位」自動歸類為「前領」、「跟前」、「居中」或「後追」。"""
    pct_samples: list[float] = []
    pos_samples: list[float] = []
    weights: list[float] = []

    for idx, run in enumerate(past_runs[:max_sample]):
        positions = run.get("running_positions") or []
        if len(positions) < 2:
            continue
        # 排除終點名次，取早段與中段走位（如 4 段取前 2 段，3 段取前 2 段偏重早段，2 段取第 1 段）
        if len(positions) >= 4:
            early_slice = positions[:2]
        elif len(positions) == 3:
            early_slice = [positions[0], positions[0], positions[1]]
        else:
            early_slice = [positions[0]]

        early_avg = sum(early_slice) / len(early_slice)
        field_size = max(int(run.get("field_size") or 12), max(positions), 6)
        # 轉換為 0..1 相對位置（第 1 名對應接近 0，包尾對應 1）
        rel_pct = (early_avg - 1.0) / max(field_size - 1.0, 1.0)

        # 近期賽事權重較高
        w = max(0.45, 1.0 - idx * 0.07)
        pct_samples.append(rel_pct)
        pos_samples.append(early_avg)
        weights.append(w)

    if not pct_samples:
        return {
            "label": "資料不足",
            "code": "unknown",
            "avg_early_pos_pct": None,
            "avg_early_pos": None,
            "sample_size": 0,
        }

    total_w = sum(weights)
    weighted_pct = sum(p * w for p, w in zip(pct_samples, weights)) / total_w
    weighted_pos = sum(p * w for p, w in zip(pos_samples, weights)) / total_w

    if weighted_pos <= 2.2 or weighted_pct <= 0.20:
        label, code = "前領", "leader"
    elif weighted_pct <= 0.45:
        label, code = "跟前", "stalker"
    elif weighted_pct <= 0.70:
        label, code = "居中", "midfield"
    else:
        label, code = "後追", "closer"

    return {
        "label": label,
        "code": code,
        "avg_early_pos_pct": round(weighted_pct, 3),
        "avg_early_pos": round(weighted_pos, 2),
        "sample_size": len(pct_samples),
    }


def forecast_race_pace(horses: list[dict[str, Any]]) -> dict[str, Any]:
    """依據同場未退出馬匹的跑法分布，判定同場步速壓力形勢與領放馬名單。

    形勢分類：
    - 單頭領放（利前領）：全場僅 0 至 1 匹前領馬，且跟前馬偏少（<= 3 匹）。
    - 前段火併（利後追）：全場 3 匹或以上前領馬，預期早段步速偏快。
    - 正常步速（均勢）：前領馬 2 匹，或前領加跟前馬比例適中。
    """
    active = [h for h in horses if not h.get("scratched")]
    leaders = [
        {
            "saddle_no": h.get("saddle_no"),
            "horse_name": h.get("horse_name") or "",
            "draw": h.get("draw"),
        }
        for h in active
        if (h.get("running_style") or {}).get("code") == "leader"
    ]
    stalkers = [
        {
            "saddle_no": h.get("saddle_no"),
            "horse_name": h.get("horse_name") or "",
            "draw": h.get("draw"),
        }
        for h in active
        if (h.get("running_style") or {}).get("code") == "stalker"
    ]

    leader_count = len(leaders)
    stalker_count = len(stalkers)
    closer_count = sum(1 for h in active if (h.get("running_style") or {}).get("code") == "closer")

    if leader_count >= 3:
        projected_pace = "前段火併（利後追）"
        pace_shape_code = "hot_pace"
        pace_code = "fast_pace"
    elif leader_count <= 1 and stalker_count <= 3:
        projected_pace = "單頭領放（利前領）"
        pace_shape_code = "solo_lead"
        pace_code = "slow_pace"
    else:
        projected_pace = "正常步速（均勢）"
        pace_shape_code = "even_pace"
        pace_code = "normal_pace"

    return {
        "projected_pace": projected_pace,
        "pace_shape_code": pace_shape_code,
        "pace_code": pace_code,
        "leader_count": leader_count,
        "stalker_count": stalker_count,
        "closer_count": closer_count,
        "leaders": leaders,
        "stalkers": stalkers,
    }


def evaluate_horse_pace_fit(
    horse: dict[str, Any],
    pace_forecast: dict[str, Any],
    going_category: str = "fast",
) -> dict[str, Any]:
    """評估單匹馬對本場步速形勢的適應度（供前端並排深度對比面板展示）。"""
    style = horse.get("running_style") or {}
    style_code = style.get("code") or "unknown"
    style_label = style.get("label") or "資料不足"
    shape = pace_forecast.get("pace_shape_code") or "even_pace"
    matrix = horse.get("going_pace_matrix") or {}

    if shape == "solo_lead":
        target_cell = matrix.get(f"{going_category}_going_slow_pace") or {}
        has_good_matrix = (target_cell.get("runs") or 0) >= 2 and (target_cell.get("top3_rate") or 0) >= 35.0
        if style_code == "leader":
            return {
                "level": "great",
                "rating_label": "極利本場步速",
                "reason": "預計單頭領放，此駒屬前領跑法，有望輕鬆控制早段步速"
                + ("，且慢步速矩陣戰績突出。" if has_good_matrix else "。"),
            }
        if style_code == "stalker":
            return {
                "level": "good",
                "rating_label": "有利步速形勢",
                "reason": "預計單頭領放，跟前守好位不致落後太遠，直路率先發力佔優。",
            }
        if style_code == "closer":
            return {
                "level": "poor",
                "rating_label": "較蝕步速形勢",
                "reason": "預計早段步速偏慢，後追馬末段難於追及前領馬群。",
            }
        return {
            "level": "neutral",
            "rating_label": "步速中性",
            "reason": f"預計單頭領放，此駒屬「{style_label}」，需視早段能否主動跟前。",
        }

    if shape == "hot_pace":
        target_cell = matrix.get(f"{going_category}_going_fast_pace") or {}
        has_good_matrix = (target_cell.get("runs") or 0) >= 2 and (target_cell.get("top3_rate") or 0) >= 35.0
        if style_code == "closer":
            return {
                "level": "great",
                "rating_label": "極利本場步速",
                "reason": "預計前段火併消耗大，此駒屬後追跑法，末段衝刺甚具優勢"
                + ("，且快步速矩陣表現出色。" if has_good_matrix else "。"),
            }
        if style_code == "midfield":
            return {
                "level": "good",
                "rating_label": "有利步速形勢",
                "reason": "預計前段步速偏快，居中留力可坐收漁人之利。",
            }
        if style_code == "leader":
            return {
                "level": "poor",
                "rating_label": "前段消耗較大",
                "reason": "同場有 3 匹或以上前領馬，早段搶放火併容易令末段轉弱。",
            }
        return {
            "level": "neutral",
            "rating_label": "步速中性",
            "reason": f"預計前段火併，此駒屬「{style_label}」，走位留放將成關鍵。",
        }

    # 正常步速（均勢）
    if style_code in ("stalker", "leader"):
        return {
            "level": "good",
            "rating_label": "走位主動",
            "reason": f"預計正常步速均勢，此駒屬「{style_label}」，容易佔據有利位置。",
        }
    return {
        "level": "neutral",
        "rating_label": "步速均勢",
        "reason": f"預計正常步速均勢，此駒屬「{style_label}」，勝負回歸本身實力與檔位發揮。",
    }
