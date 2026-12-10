"""恆常維度 A：沿途走位與末段衝刺結構分析（結合跑道移欄 × 場地掛牌交叉評分）。"""

from __future__ import annotations

import math
from typing import Any, Optional

from scraper.parsers.sectional_parser import lookup_std_last_400m


def _clamp(val: float, lo: float = 5.0, hi: float = 98.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def analyze_running_sectional_profile(
    pre_race_runs: list[dict[str, Any]],
    recent_sectionals: Optional[list[dict[str, Any]]] = None,
    race_meta: Optional[dict[str, Any]] = None,
    draw: Optional[int] = None,
) -> dict[str, Any]:
    """解析近 3 仗沿途走位與末段 400 米分段時間差值，分類陣上表現並與跑道移欄／場地交叉評分。"""
    sec_by_date = {str(s["date"]): s for s in (recent_sectionals or []) if s.get("date")}
    meta = race_meta or {}
    rail_code = (meta.get("rail_code") or "").strip().upper()
    surface = meta.get("surface") or "草地"

    analyzed_runs: list[dict[str, Any]] = []
    early_burnout_cnt = 0
    stalk_hold_cnt = 0
    late_surge_cnt = 0
    best_surge_detail = ""
    avg_diff_vals: list[float] = []

    for run in (pre_race_runs or [])[:3]:
        rdate = str(run.get("date") or "")
        pos = run.get("running_positions") or []
        rk = run.get("rank")
        fsize = max(int(run.get("field_size") or 12), 6)
        bl = run.get("beaten_lengths")
        sec = sec_by_date.get(rdate)

        last_400 = sec.get("last_400m_sec") if sec else None
        last_400_rk = sec.get("last_400m_rank") if sec else None
        last_200 = sec.get("last_200m_sec") if sec else None
        last_200_rk = sec.get("last_200m_rank") if sec else None
        diff_sec: Optional[float] = None

        if isinstance(last_400, (int, float)):
            std_400 = lookup_std_last_400m(
                run.get("venue_code") or "ST",
                run.get("surface") or "草地",
                int(run.get("distance_m") or 1200),
                run.get("race_class") or "第三班",
            )
            diff_sec = round(float(last_400) - std_400, 2)
            avg_diff_vals.append(diff_sec)

        early_pos = pos[0] if pos else None
        pre_fin_pos = pos[-2] if len(pos) >= 2 else early_pos
        pos_delta = (
            (pre_fin_pos - rk)
            if isinstance(pre_fin_pos, int) and isinstance(rk, int)
            else 0
        )

        # 單仗表現歸類
        run_pattern = "steady_mid"
        is_back = isinstance(pre_fin_pos, int) and (
            pre_fin_pos >= 7 or pre_fin_pos >= math.ceil(fsize * 0.55)
        )
        is_front = isinstance(early_pos, int) and early_pos <= 4
        is_fast_finish = (
            (isinstance(last_400_rk, int) and last_400_rk <= 3)
            or (isinstance(diff_sec, float) and diff_sec <= -0.35)
            or (isinstance(last_200_rk, int) and last_200_rk <= 3)
        )
        is_weak_finish = (
            (isinstance(early_pos, int) and early_pos <= 3 and isinstance(rk, int) and (rk - early_pos) >= 4)
            or (isinstance(early_pos, int) and early_pos <= 3 and isinstance(diff_sec, float) and diff_sec >= 0.45)
        )

        if is_back and (is_fast_finish or (pos_delta >= 4 and isinstance(rk, int) and rk <= 5)):
            run_pattern = "late_surge"
            late_surge_cnt += 1
            if not best_surge_detail:
                pos_str = "-".join(str(p) for p in pos)
                bits = [f"{rdate[5:]} 走位 {pos_str}（第{rk}名）"]
                if isinstance(last_400, (int, float)):
                    rk_txt = f"全場第{last_400_rk}快" if last_400_rk else ""
                    diff_txt = f"快標準{abs(diff_sec):.2f}s" if isinstance(diff_sec, float) and diff_sec < 0 else ""
                    extra = "、".join(x for x in (rk_txt, diff_txt) if x)
                    bits.append(f"末400m {last_400:.2f}s{f'（{extra}）' if extra else ''}")
                else:
                    bits.append(f"直路追越 {pos_delta} 駒")
                best_surge_detail = "，".join(bits)
        elif is_weak_finish:
            run_pattern = "early_burnout"
            early_burnout_cnt += 1
        elif is_front and isinstance(rk, int) and (rk <= 5 or (isinstance(bl, (int, float)) and bl <= 3.0)):
            run_pattern = "stalk_hold"
            stalk_hold_cnt += 1

        analyzed_runs.append(
            {
                "date": rdate,
                "venue": run.get("venue") or "",
                "distance_m": run.get("distance_m"),
                "rank": rk,
                "running_positions": pos,
                "last_400m_sec": last_400,
                "last_400m_rank": last_400_rk,
                "last_200m_sec": last_200,
                "last_200m_rank": last_200_rk,
                "diff_vs_std_sec": diff_sec,
                "pattern": run_pattern,
            }
        )

    # 綜合近期陣上表現類型
    if late_surge_cnt >= 1 and late_surge_cnt >= early_burnout_cnt:
        profile_code = "late_surge"
        profile_label = "後列末段強衝"
        base_score = 62.0 + min(12.0, late_surge_cnt * 6.0)
    elif stalk_hold_cnt >= 1 and stalk_hold_cnt >= early_burnout_cnt:
        profile_code = "stalk_hold"
        profile_label = "跟前守好位"
        base_score = 60.0 + min(10.0, stalk_hold_cnt * 5.0)
    elif early_burnout_cnt >= 1:
        profile_code = "early_burnout"
        profile_label = "早段搶放透支"
        base_score = 40.0 - min(8.0, (early_burnout_cnt - 1) * 4.0)
    else:
        profile_code = "steady_mid"
        profile_label = "中游均速推進"
        base_score = 52.0

    # 末段 400 米對比標準時間差值直接加權（越負越快）
    avg_diff_sec = round(sum(avg_diff_vals) / len(avg_diff_vals), 2) if avg_diff_vals else None
    if avg_diff_sec is not None:
        base_score += max(-12.0, min(14.0, -avg_diff_sec * 18.0))

    # 結合跑道移欄位置 × 場地掛牌（快地 vs 慢地）交叉評分
    is_narrow = surface == "草地" and rail_code in ("C", "C+3")
    is_wide_a = surface == "草地" and rail_code in ("A", "A+3")
    is_inner = isinstance(draw, int) and 1 <= draw <= 4

    def score_for_going(going_cat: str) -> float:
        s = base_score
        if is_narrow and going_cat == "fast":
            if profile_code == "stalk_hold":
                s += 8.0
            elif profile_code == "late_surge":
                s -= 5.0
            if is_inner:
                s += 5.0
        elif is_wide_a or going_cat == "slow":
            if profile_code == "late_surge":
                s += 8.0
            elif profile_code == "early_burnout":
                s -= 6.0
        else:
            # B / B+2 或全天候：均勢微調
            if profile_code == "stalk_hold":
                s += 3.0
            elif profile_code == "late_surge":
                s += 3.0
        return _clamp(s)

    fast_score = score_for_going("fast")
    slow_score = score_for_going("slow")

    badge: Optional[str] = None
    badge_kind: Optional[str] = None
    if profile_code == "late_surge":
        badge = "末段強衝"
        badge_kind = "surge"
    elif profile_code == "early_burnout":
        badge = "搶放透支"
        badge_kind = "burnout"

    rail_note = (
        f"（{rail_code} 窄欄利跟前守好位）"
        if is_narrow
        else (f"（{rail_code} 欄利末段強衝）" if is_wide_a else "")
    )
    avg_txt = f"，近仗末400m均差 {avg_diff_sec:+.2f}s" if avg_diff_sec is not None else ""
    tooltip = (
        f"走位結構：{profile_label}{rail_note}{avg_txt}"
        + (f"；{best_surge_detail}" if best_surge_detail else "")
    )

    return {
        "profile_code": profile_code,
        "profile_label": profile_label,
        "badge": badge,
        "badge_kind": badge_kind,
        "avg_last_400m_diff_sec": avg_diff_sec,
        "fast_score": fast_score,
        "slow_score": slow_score,
        "detail": best_surge_detail or f"{profile_label}{avg_txt}",
        "tooltip": tooltip,
        "recent_splits": analyzed_runs,
    }
