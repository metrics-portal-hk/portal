"""擅長場地分類分析器：區分「快地（好至快、好地）」與「慢地／變化地（好至黏、黏、軟、重地）」。"""

from __future__ import annotations

from typing import Any, Optional


def _summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    starts = len(runs)
    if starts == 0:
        return {
            "starts": 0,
            "wins": 0,
            "places": 0,
            "top3_rate": None,
            "avg_rank": None,
            "avg_beaten_lengths": None,
        }

    valid_ranks = [r["rank"] for r in runs if isinstance(r.get("rank"), int)]
    wins = sum(1 for rk in valid_ranks if rk == 1)
    places = sum(1 for rk in valid_ranks if rk <= 3)
    top3_rate = round((places / starts) * 100.0, 1) if starts > 0 else None
    avg_rank = round(sum(valid_ranks) / len(valid_ranks), 2) if valid_ranks else None

    bls = [r["beaten_lengths"] for r in runs if isinstance(r.get("beaten_lengths"), (int, float))]
    avg_bl = round(sum(bls) / len(bls), 2) if bls else None

    return {
        "starts": starts,
        "wins": wins,
        "places": places,
        "top3_rate": top3_rate,
        "avg_rank": avg_rank,
        "avg_beaten_lengths": avg_bl,
    }


def _determine_specialty_label(fast: dict[str, Any], slow: dict[str, Any]) -> str:
    f_starts, s_starts = fast["starts"], slow["starts"]
    f_rate: Optional[float] = fast["top3_rate"]
    s_rate: Optional[float] = slow["top3_rate"]

    if f_starts + s_starts < 3:
        return "樣本不足"

    if f_starts >= 2 and s_starts >= 2 and f_rate is not None and s_rate is not None:
        diff = f_rate - s_rate
        if diff >= 18.0 and f_rate >= 30.0:
            return "快地專家"
        if diff <= -18.0 and s_rate >= 30.0:
            return "變化地專家"
        if f_rate >= 33.0 and s_rate >= 33.0:
            return "全能均衡"
        if diff >= 10.0:
            return "偏好快地"
        if diff <= -10.0:
            return "偏好變化地"
        return "場地均衡"

    if f_starts >= 3 and s_starts < 2:
        if f_rate is not None and f_rate >= 40.0:
            return "快地專家"
        return "主跑快地"

    if s_starts >= 3 and f_starts < 2:
        if s_rate is not None and s_rate >= 40.0:
            return "變化地專家"
        return "主跑變化地"

    return "場地均衡"


def analyze_going_stats(past_runs: list[dict[str, Any]]) -> dict[str, Any]:
    """依據過往有效賽績分析快地與慢地／變化地上名率與平均表現。"""
    valid_runs = [r for r in past_runs if isinstance(r.get("rank"), int)]
    fast_runs = [r for r in valid_runs if r.get("going_category") == "fast"]
    slow_runs = [r for r in valid_runs if r.get("going_category") == "slow"]

    fast_summary = _summarize_runs(fast_runs)
    slow_summary = _summarize_runs(slow_runs)
    specialty = _determine_specialty_label(fast_summary, slow_summary)

    return {
        "specialty_label": specialty,
        "fast": fast_summary,
        "slow": slow_summary,
    }
