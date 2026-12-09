"""騎練配搭、人馬合作關係、跑道移欄 × 檔位與休戰間隔分析模組。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from scraper.config import DATA_DIR, HISTORY_DIR

# 香港前列常駐騎師及頂級客串／國際騎師名單（用於判定「強配升級」）
TOP_JOCKEYS = {
    "潘頓", "布文", "田泰安", "艾道拿", "莫雷拉", "麥道朗",
    "何澤堯", "艾兆禮", "巴度", "巴米高", "布宜學", "馬昆",
    "紀仁安", "杜苑欣", "奧爾民", "川田將雅", "蘇銘倫", "李慕華",
    "莫雅", "戴圖理", "希威森", "班德禮", "霍宏聲", "金美琪",
}

# 香港賽馬會長期高勝率騎練組合參考基準（僅於近期快取樣本 < 5 仗時作動態先驗補充；實戰樣本 >= 5 仗則完全以實測統計為準）
# 格式：(騎師, 練馬師): (先驗場數, 先驗勝出, 先驗亞軍, 先驗季軍)
HKJC_JT_BASELINE: dict[tuple[str, str], tuple[int, int, int, int]] = {
    ("潘頓", "蔡約翰"): (30, 8, 5, 4),
    ("潘頓", "伍鵬志"): (28, 7, 5, 3),
    ("潘頓", "呂健威"): (25, 6, 4, 4),
    ("潘頓", "大衛希斯"): (32, 8, 6, 4),
    ("潘頓", "沈集成"): (22, 5, 4, 3),
    ("潘頓", "羅富全"): (24, 5, 4, 4),
    ("潘頓", "廖康銘"): (22, 5, 4, 3),
    ("潘頓", "告東尼"): (20, 4, 4, 2),
    ("潘頓", "方嘉柏"): (20, 4, 3, 3),
    ("布文", "蔡約翰"): (24, 5, 4, 3),
    ("布文", "呂健威"): (22, 5, 3, 3),
    ("布文", "伍鵬志"): (20, 4, 3, 3),
    ("布文", "方嘉柏"): (24, 5, 4, 3),
    ("麥道朗", "沈集成"): (20, 6, 3, 2),
    ("麥道朗", "羅富全"): (15, 3, 3, 2),
    ("麥道朗", "蔡約翰"): (18, 4, 3, 2),
    ("莫雷拉", "蔡約翰"): (25, 6, 5, 3),
    ("莫雷拉", "方嘉柏"): (22, 4, 4, 3),
    ("何澤堯", "呂健威"): (30, 6, 5, 4),
    ("何澤堯", "伍鵬志"): (20, 4, 3, 3),
    ("艾道拿", "蔡約翰"): (25, 5, 4, 4),
    ("艾兆禮", "蔡約翰"): (22, 4, 4, 3),
    ("田泰安", "伍鵬志"): (20, 4, 3, 3),
}

# 窄跑道移欄代碼（草地 C / C+3 內檔 1-3 檔統計優勢顯著）
NARROW_RAIL_CODES = {"C", "C+3"}


def clean_person_name(raw: Optional[str]) -> str:
    """移除騎師減磅括號（如 '周俊樂 (-2)' -> '周俊樂'）並去除多餘空白。"""
    if not raw:
        return ""
    return re.sub(r"\s*\([^)]*\)\s*", "", str(raw)).strip()


def is_apprentice_or_claim_jockey(raw: Optional[str]) -> bool:
    """判斷是否屬於減磅見習／自由身騎師（如附有 (-2) 至 (-10) 標記）。"""
    text = str(raw or "")
    if re.search(r"\(-\d+\)", text):
        return True
    name = clean_person_name(text)
    return name in {"鍾易禮", "黃智弘", "黃寶妮", "巫顯東", "周俊樂", "潘明輝", "蔡明紹", "陳嘉熙", "黎應揚", "袁幸堯"}


def build_jockey_trainer_stats(
    all_runs_pool: list[dict[str, Any]],
    before_date: Optional[str] = None,
    include_local_history: bool = True,
) -> dict[tuple[str, str], dict[str, Any]]:
    """彙整所有去重後的真實賽績紀錄，計算每組 (騎師, 練馬師) 合作場數、冠亞季及勝率。"""
    seen_records: set[tuple[str, str, str, str]] = set()
    agg: dict[tuple[str, str], list[int]] = {}  # [starts, wins, seconds, thirds]

    def ingest_run(date_str: str, horse_key: str, jockey_raw: str, trainer_raw: str, rank: Any) -> None:
        if not isinstance(rank, int) or rank <= 0:
            return
        if before_date and date_str and date_str >= before_date:
            return
        j = clean_person_name(jockey_raw)
        t = clean_person_name(trainer_raw)
        if not j or not t:
            return
        rec_key = (date_str or "", horse_key or "", j, t)
        if rec_key in seen_records:
            return
        seen_records.add(rec_key)

        slot = agg.setdefault((j, t), [0, 0, 0, 0])
        slot[0] += 1
        if rank == 1:
            slot[1] += 1
        elif rank == 2:
            slot[2] += 1
        elif rank == 3:
            slot[3] += 1

    # 1. 納入本次抓取所有馬匹的完整過往賽績
    for item in all_runs_pool:
        ingest_run(
            str(item.get("date") or ""),
            str(item.get("horse_id") or item.get("horse_name") or ""),
            str(item.get("jockey") or ""),
            str(item.get("trainer") or ""),
            item.get("rank"),
        )

    # 2. 補充讀取本地歷史存檔與回測快取中的真實賽果（嚴格只讀 date < before_date 防洩漏）
    if include_local_history:
        scan_dirs = [HISTORY_DIR, DATA_DIR / "backtest_cache"]
        for dpath in scan_dirs:
            if not dpath.exists():
                continue
            for jf in dpath.glob("20*.json"):
                try:
                    ds = json.loads(jf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                rd_date = (ds.get("raceday") or {}).get("date") or ""
                for race in ds.get("races") or []:
                    for h in race.get("horses") or []:
                        hid = h.get("horse_id") or h.get("horse_name") or ""
                        ar = h.get("actual_result") or {}
                        if rd_date and isinstance(ar.get("rank"), int):
                            ingest_run(rd_date, hid, h.get("jockey") or "", h.get("trainer") or "", ar.get("rank"))
                        for r in h.get("recent_runs") or []:
                            ingest_run(
                                str(r.get("date") or ""),
                                hid,
                                r.get("jockey") or "",
                                r.get("trainer") or h.get("trainer") or "",
                                r.get("rank"),
                            )

    result: dict[tuple[str, str], dict[str, Any]] = {}
    for (j, t), (starts, wins, seconds, thirds) in agg.items():
        places = wins + seconds + thirds
        result[(j, t)] = {
            "jockey": j,
            "trainer": t,
            "starts": starts,
            "wins": wins,
            "seconds": seconds,
            "thirds": thirds,
            "top3": places,
            "win_rate": round((wins / starts) * 100.0, 1) if starts > 0 else 0.0,
            "top3_rate": round((places / starts) * 100.0, 1) if starts > 0 else 0.0,
            "source": "observed",
        }
    return result


def analyze_connections(
    current_jockey_raw: str,
    current_trainer_raw: str,
    pre_race_runs: list[dict[str, Any]],
    jt_stats_map: dict[tuple[str, str], dict[str, Any]],
    use_jt_baseline: bool = True,
) -> dict[str, Any]:
    """分析單匹馬的「人馬合作戰績」、「強配升級」與「騎練黃金組合」，並回傳正向加權分。"""
    cur_j = clean_person_name(current_jockey_raw)
    cur_t = clean_person_name(current_trainer_raw)

    # 1. 人馬合作戰績（W = 冠軍，P = 上名次數含冠亞季）
    jh_starts = 0
    jh_wins = 0
    jh_seconds = 0
    jh_thirds = 0
    for r in pre_race_runs:
        rk = r.get("rank")
        if not isinstance(rk, int):
            continue
        if clean_person_name(r.get("jockey")) == cur_j and cur_j:
            jh_starts += 1
            if rk == 1:
                jh_wins += 1
            elif rk == 2:
                jh_seconds += 1
            elif rk == 3:
                jh_thirds += 1

    jh_top3 = jh_wins + jh_seconds + jh_thirds  # 上名次數 P（含冠亞季）
    jh_win_rate = round((jh_wins / jh_starts) * 100.0, 1) if jh_starts > 0 else 0.0
    jh_top3_rate = round((jh_top3 / jh_starts) * 100.0, 1) if jh_starts > 0 else 0.0

    has_jh_win = jh_wins >= 1
    has_jh_synergy = (not has_jh_win) and (jh_top3 >= 2)

    if has_jh_win:
        jh_badge = f"人馬曾勝 ({jh_wins}W {jh_top3}P)"
        jh_badge_kind = "win"
    elif has_jh_synergy:
        jh_badge = f"人馬合拍 ({jh_top3}P)"
        jh_badge_kind = "synergy"
    else:
        jh_badge = None
        jh_badge_kind = None

    jh_tooltip = (
        f"人馬合作（{cur_j}）過往策騎此駒 {jh_starts} 仗："
        f"{jh_wins} 冠 {jh_seconds} 亞 {jh_thirds} 季（勝率 {jh_win_rate:.1f}% / 上名率 {jh_top3_rate:.1f}%）"
        if jh_starts > 0
        else f"本場騎師 {cur_j} 首次策騎此駒出賽"
    )

    # 2. 強配升級（上仗為見習生或非前列騎師，本場改配前列精英騎師）
    prev_j_raw = pre_race_runs[0].get("jockey") if pre_race_runs else ""
    prev_j = clean_person_name(prev_j_raw)
    is_jockey_upgrade = bool(
        cur_j
        and prev_j
        and cur_j != prev_j
        and (cur_j in TOP_JOCKEYS)
        and (not is_apprentice_or_claim_jockey(current_jockey_raw))
        and (prev_j not in TOP_JOCKEYS or is_apprentice_or_claim_jockey(prev_j_raw))
    )
    upgrade_badge = "強配升級" if is_jockey_upgrade else None
    upgrade_tooltip = f"騎師強配升級：上仗 {prev_j} → 本場改配前列騎師 {cur_j}" if is_jockey_upgrade else None

    # 3. 騎練黃金組合（合作 >= 5 次且勝率 >= 18%；實戰樣本不足 5 次時結合香港馬會長期基準動態更新）
    observed = jt_stats_map.get((cur_j, cur_t))
    if observed and observed.get("starts", 0) >= 5:
        jt_stat = dict(observed)
        jt_stat["source"] = "observed"
    elif use_jt_baseline and (cur_j, cur_t) in HKJC_JT_BASELINE:
        b_s, b_w, b_2, b_3 = HKJC_JT_BASELINE[(cur_j, cur_t)]
        o_s = (observed or {}).get("starts", 0)
        o_w = (observed or {}).get("wins", 0)
        o_2 = (observed or {}).get("seconds", 0)
        o_3 = (observed or {}).get("thirds", 0)
        tot_s = b_s + o_s
        tot_w = b_w + o_w
        tot_2 = b_2 + o_2
        tot_3 = b_3 + o_3
        tot_p = tot_w + tot_2 + tot_3
        jt_stat = {
            "jockey": cur_j,
            "trainer": cur_t,
            "starts": tot_s,
            "wins": tot_w,
            "seconds": tot_2,
            "thirds": tot_3,
            "top3": tot_p,
            "win_rate": round((tot_w / tot_s) * 100.0, 1) if tot_s > 0 else 0.0,
            "top3_rate": round((tot_p / tot_s) * 100.0, 1) if tot_s > 0 else 0.0,
            "observed_starts": o_s,
            "source": "baseline_blended",
        }
    elif observed:
        jt_stat = dict(observed)
        jt_stat["source"] = "observed"
    else:
        jt_stat = {
            "jockey": cur_j,
            "trainer": cur_t,
            "starts": 0,
            "wins": 0,
            "seconds": 0,
            "thirds": 0,
            "top3": 0,
            "win_rate": 0.0,
            "top3_rate": 0.0,
            "source": "none",
        }

    is_jt_ace = jt_stat["starts"] >= 5 and jt_stat["win_rate"] >= 18.0
    jt_badge = f"👑 騎練王牌 {jt_stat['win_rate']:.0f}%" if is_jt_ace else None
    if jt_stat["starts"] > 0:
        src_note = "（含馬會長期合作基準）" if jt_stat.get("source") == "baseline_blended" else ""
        jt_tooltip = (
            f"騎練合作（{cur_j} × {cur_t}）{src_note}共 {jt_stat['starts']} 仗："
            f"{jt_stat['wins']} 冠 {jt_stat['seconds']} 亞 {jt_stat['thirds']} 季"
            f"（勝率 {jt_stat['win_rate']:.1f}% / 上名率 {jt_stat['top3_rate']:.1f}%）"
        )
    else:
        jt_tooltip = f"騎練組合（{cur_j} × {cur_t}）暫無足夠合作樣本"

    # 適度正向加權（約對應 +2% 至 +4% 模型狀態加權，不破壞 30/35/15/10/5/5 核心權重結構）
    bonus = 0.0
    if has_jh_win:
        bonus += 3.0 if jh_wins == 1 else 4.0
    elif has_jh_synergy:
        bonus += 2.0
    if is_jockey_upgrade:
        bonus += 3.0
    if is_jt_ace:
        bonus += 3.0
    bonus = round(min(7.0, bonus), 1)

    return {
        "jockey_clean": cur_j,
        "trainer_clean": cur_t,
        "horse_jockey": {
            "starts": jh_starts,
            "wins": jh_wins,
            "seconds": jh_seconds,
            "thirds": jh_thirds,
            "places": jh_top3,
            "top3": jh_top3,
            "win_rate": jh_win_rate,
            "top3_rate": jh_top3_rate,
            "has_won": has_jh_win,
            "has_synergy": has_jh_synergy,
            "badge": jh_badge,
            "badge_kind": jh_badge_kind,
            "tooltip": jh_tooltip,
        },
        "jockey_upgrade": {
            "is_upgrade": is_jockey_upgrade,
            "prev_jockey": prev_j or None,
            "badge": upgrade_badge,
            "tooltip": upgrade_tooltip,
        },
        "jockey_trainer": {
            **jt_stat,
            "is_ace": is_jt_ace,
            "badge": jt_badge,
            "tooltip": jt_tooltip,
        },
        "score_bonus": bonus,
        "has_connection_signal": bool(has_jh_win or has_jh_synergy or is_jockey_upgrade or is_jt_ace),
    }


def analyze_rail_and_layoff(
    race_date_iso: str,
    surface: str,
    rail_code: str,
    draw: Optional[int],
    pre_race_runs: list[dict[str, Any]],
    barrier_trials: list[dict[str, Any]],
) -> dict[str, Any]:
    """分析「跑道移欄 × 檔位」及「休戰間隔（Days Off）」提示。"""
    rc = (rail_code or "").strip().upper()
    is_narrow_rail = (surface == "草地") and (rc in NARROW_RAIL_CODES)
    is_narrow_inner_draw = bool(is_narrow_rail and isinstance(draw, int) and 1 <= draw <= 3)

    rail_badge = "窄欄利內檔" if is_narrow_inner_draw else None
    rail_tooltip = (
        f"本場為草地 {rc} 窄跑道且排 {draw} 檔，內檔貼欄省腳程佔優"
        if is_narrow_inner_draw
        else None
    )

    days_off: Optional[int] = None
    last_run_date = pre_race_runs[0].get("date") if pre_race_runs else None
    if last_run_date and race_date_iso:
        try:
            d_cur = datetime.strptime(race_date_iso[:10], "%Y-%m-%d").date()
            d_prev = datetime.strptime(last_run_date[:10], "%Y-%m-%d").date()
            diff = (d_cur - d_prev).days
            if diff >= 0:
                days_off = diff
        except Exception:
            days_off = None

    # 計算休戰期間（上仗之後、本場之前）之試閘次數
    trials_since_last_run = 0
    if last_run_date:
        for t in barrier_trials or []:
            td = t.get("date") or ""
            if td > last_run_date and (not race_date_iso or td < race_date_iso):
                trials_since_last_run += 1

    is_long_layoff_warn = bool(days_off is not None and days_off > 60 and trials_since_last_run < 2)
    is_golden_window = bool(days_off is not None and 14 <= days_off <= 28)

    layoff_badge = f"久休復出 ({days_off}日)" if is_long_layoff_warn else None
    if is_long_layoff_warn:
        layoff_status = "久休復出（留意狀態）"
        layoff_tooltip = f"距上仗已休戰 {days_off} 日，期間試閘 {trials_since_last_run} 次（少於 2 次），宜留意臨場狀態"
    elif is_golden_window:
        layoff_status = f"黃金出賽間隔 ({days_off}日)"
        layoff_tooltip = f"距上仗 {days_off} 日，處於 14–28 天黃金間隔期"
    elif days_off is not None:
        layoff_status = f"距上仗 {days_off} 日"
        layoff_tooltip = f"距上仗 {days_off} 日，期間試閘 {trials_since_last_run} 次"
    else:
        layoff_status = "初出／無上仗紀錄"
        layoff_tooltip = "暫無上仗日期紀錄"

    return {
        "rail_code": rc,
        "is_narrow_rail": is_narrow_rail,
        "is_narrow_inner_draw": is_narrow_inner_draw,
        "rail_badge": rail_badge,
        "rail_tooltip": rail_tooltip,
        "rail_draw_bonus": 4.0 if is_narrow_inner_draw else 0.0,
        "days_off": days_off,
        "trials_since_last_run": trials_since_last_run,
        "is_long_layoff_warn": is_long_layoff_warn,
        "is_golden_window": is_golden_window,
        "layoff_badge": layoff_badge,
        "layoff_status": layoff_status,
        "layoff_tooltip": layoff_tooltip,
    }
