"""場地 × 步速表現矩陣計算器：將過往賽績完成時間對比官方標準時間，交叉分析 2x2 表現。"""

from __future__ import annotations

from typing import Any, Optional

from scraper.parsers.standard_time_parser import StandardTimeTable

# 香港賽馬經驗換算：約 1 馬位 ≈ 0.16 秒
SECONDS_PER_LENGTH = 0.16


def enrich_runs_with_pace(
    past_runs: list[dict[str, Any]],
    std_times: StandardTimeTable,
) -> list[dict[str, Any]]:
    """為每場過往賽績補上標準時間、時間差（秒）及步速分類（快步速／慢步速）。"""
    enriched: list[dict[str, Any]] = []
    for run in past_runs:
        item = dict(run)
        venue_code = item.get("venue_code") or ("HV" if item.get("venue") == "跑馬地" else "ST")
        surface = item.get("surface") or "草地"
        distance_m = int(item.get("distance_m") or 1200)
        race_class = item.get("race_class") or "第三班"

        std_sec = std_times.lookup(venue_code, surface, distance_m, race_class)
        finish_sec: Optional[float] = item.get("finish_time_sec")
        beaten_lengths: Optional[float] = item.get("beaten_lengths")

        time_diff: Optional[float] = None
        pace_category = "unknown"

        if std_sec is not None and finish_sec is not None:
            # 估計該場頭馬時間（若已知負馬位則扣除馬位時間，更能準確反映該場整體步速快慢）
            bl = float(beaten_lengths) if isinstance(beaten_lengths, (int, float)) else 0.0
            est_winner_sec = finish_sec - (bl * SECONDS_PER_LENGTH)
            # 頭馬時間對比標準時間差（負值 = 快於標準時間 = 快步速）
            race_diff = round(est_winner_sec - std_sec, 2)
            horse_diff = round(finish_sec - std_sec, 2)
            time_diff = horse_diff
            pace_category = "fast_pace" if race_diff < 0.0 else "slow_pace"
            item["race_pace_diff_sec"] = race_diff
        else:
            item["race_pace_diff_sec"] = None

        item["standard_time_sec"] = std_sec
        item["time_diff_sec"] = time_diff
        item["pace_category"] = pace_category
        enriched.append(item)

    return enriched


def _aggregate_cell(runs: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(runs)
    if count == 0:
        return {
            "runs": 0,
            "top3_rate": None,
            "avg_rank": None,
            "avg_beaten_lengths": None,
            "avg_time_diff_sec": None,
        }

    ranks = [r["rank"] for r in runs if isinstance(r.get("rank"), int)]
    top3 = sum(1 for rk in ranks if rk <= 3)
    bls = [r["beaten_lengths"] for r in runs if isinstance(r.get("beaten_lengths"), (int, float))]
    diffs = [r["time_diff_sec"] for r in runs if isinstance(r.get("time_diff_sec"), (int, float))]

    return {
        "runs": count,
        "top3_rate": round((top3 / count) * 100.0, 1),
        "avg_rank": round(sum(ranks) / len(ranks), 2) if ranks else None,
        "avg_beaten_lengths": round(sum(bls) / len(bls), 2) if bls else None,
        "avg_time_diff_sec": round(sum(diffs) / len(diffs), 2) if diffs else None,
    }


def build_going_pace_matrix(enriched_runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """建構 2×2 場地 × 步速表現矩陣。"""
    buckets: dict[str, list[dict[str, Any]]] = {
        "fast_going_fast_pace": [],
        "fast_going_slow_pace": [],
        "slow_going_fast_pace": [],
        "slow_going_slow_pace": [],
    }

    for run in enriched_runs:
        if not isinstance(run.get("rank"), int):
            continue
        gcat = run.get("going_category")
        pcat = run.get("pace_category")
        if gcat not in ("fast", "slow") or pcat not in ("fast_pace", "slow_pace"):
            continue
        key = f"{gcat}_going_{pcat}"
        buckets[key].append(run)

    return {k: _aggregate_cell(v) for k, v in buckets.items()}
