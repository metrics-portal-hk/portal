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
    """依據同場未退出馬匹的跑法分布，推算該場預期步速。"""
    active = [h for h in horses if not h.get("scratched")]
    leader_count = sum(1 for h in active if (h.get("running_style") or {}).get("code") == "leader")
    stalker_count = sum(1 for h in active if (h.get("running_style") or {}).get("code") == "stalker")
    closer_count = sum(1 for h in active if (h.get("running_style") or {}).get("code") == "closer")

    if leader_count >= 3 or (leader_count >= 2 and stalker_count >= 4):
        projected_pace = "快步速"
        pace_code = "fast_pace"
    elif leader_count == 0 or (leader_count == 1 and stalker_count <= 2):
        projected_pace = "慢步速"
        pace_code = "slow_pace"
    else:
        projected_pace = "正常步速"
        pace_code = "normal_pace"

    return {
        "projected_pace": projected_pace,
        "pace_code": pace_code,
        "leader_count": leader_count,
        "stalker_count": stalker_count,
        "closer_count": closer_count,
    }
