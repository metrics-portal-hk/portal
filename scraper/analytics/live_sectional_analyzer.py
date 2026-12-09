"""獨立「臨場落飛＋末段 400 米分段時間」動態分析模組（30% 獨立動態權重）。

設計規格：
- 完全獨立於三組恆常權重模式（實戰優選／著重近況／著重場地），供前端一鍵開啟或關閉對比：
  * 關閉：100% 恆常基礎模型分
  * 開啟：70% 恆常基礎模型分 ＋ 30% 本模組分數
- 模組內部分配：
  1. 臨場落飛與資金異動（主力權重 72%，對應整體約 21.6%）：
     - 獨贏賠率急跌 >= 20% → 「急跌落飛 (-XX%)」高分
     - 獨贏賠率急跌 10%–19% → 「有飛到 (-XX%)」中高分
     - 位置／獨贏賠率異常比（位置賠率 < 獨贏賠率 × 22%，且獨贏 >= 4.0）→ 「位置有飛」加分
  2. 末段 400 米分段時間修正（輔助權重 28%，對應整體約 8.4%；無落飛時提供基本盤）：
     - 上仗未入三甲（第 4 至第 8 名）但末段 400 米造出全場前 3 快或快於標準 >= 0.35 秒 → 「末段強勁（輸形勢）」
"""

from __future__ import annotations

from typing import Any, Optional

from scraper.parsers.sectional_parser import lookup_std_last_400m


def _clamp(val: float, lo: float = 10.0, hi: float = 98.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def update_horse_odds_history(
    existing_history: Optional[list[dict[str, Any]]],
    win_odds: Optional[float],
    place_odds: Optional[float],
    odds_ts: Optional[str],
    max_snapshots: int = 24,
) -> list[dict[str, Any]]:
    """將最新獨贏／位置賠率追加至歷史快照（若與最新一筆賠率相同則不重複堆疊）。"""
    history = list(existing_history or [])
    if not isinstance(win_odds, (int, float)) or win_odds <= 1.0:
        return history

    snap = {
        "ts": odds_ts or "",
        "win_odds": round(float(win_odds), 2),
        "place_odds": round(float(place_odds), 2) if isinstance(place_odds, (int, float)) and place_odds > 1.0 else None,
    }
    if not history:
        return [snap]

    last = history[-1]
    if last.get("win_odds") != snap["win_odds"] or last.get("place_odds") != snap["place_odds"]:
        history.append(snap)
        if len(history) > max_snapshots:
            # 永遠保留第一筆開售初賠 + 最新 (max_snapshots - 1) 筆
            history = [history[0]] + history[-(max_snapshots - 1):]
    elif snap["ts"] and not last.get("ts"):
        last["ts"] = snap["ts"]

    return history


def analyze_live_market_and_sectionals(
    horse: dict[str, Any],
    recent_sectionals: list[dict[str, Any]],
    hkjc_odds_drop_value: Optional[float] = None,
) -> dict[str, Any]:
    """計算單匹馬的臨場落飛與末段 400 米分段時間模組分數與異動徽章。"""
    win_odds = horse.get("win_odds")
    place_odds = horse.get("place_odds")
    history = horse.get("odds_history") or []

    # 1. 臨場落飛與資金異動分析
    opening_win: Optional[float] = None
    prev_win: Optional[float] = None
    latest_win: Optional[float] = float(win_odds) if isinstance(win_odds, (int, float)) and win_odds > 1.0 else None

    if history:
        opening_win = history[0].get("win_odds")
        prev_win = history[-2].get("win_odds") if len(history) >= 2 else opening_win
        if latest_win is None:
            latest_win = history[-1].get("win_odds")
    elif latest_win is not None:
        opening_win = latest_win
        prev_win = latest_win

    # 計算賠率跌幅百分比：比較歷史開售初賠／最高快照 vs 最新即時賠率
    drop_pct: Optional[float] = None
    if latest_win is not None and history:
        ref_high = max(
            [s["win_odds"] for s in history if isinstance(s.get("win_odds"), (int, float))],
            default=latest_win,
        )
        if ref_high > 0:
            drop_pct = round(((ref_high - latest_win) / ref_high) * 100.0, 1)

    # 若首輪只有單一快照，同步參考馬會 GraphQL 官方回傳的 oddsDropValue
    effective_drop_pct = drop_pct if (drop_pct is not None and drop_pct > 0) else 0.0
    if isinstance(hkjc_odds_drop_value, (int, float)) and hkjc_odds_drop_value > effective_drop_pct:
        effective_drop_pct = round(float(hkjc_odds_drop_value), 1)
        if drop_pct is None or drop_pct == 0.0:
            drop_pct = effective_drop_pct

    # 計算位置／獨贏賠率異常比
    place_win_ratio: Optional[float] = None
    has_place_money = False
    if (
        isinstance(latest_win, (int, float))
        and latest_win >= 4.0
        and isinstance(place_odds, (int, float))
        and place_odds > 1.0
    ):
        place_win_ratio = round(float(place_odds) / float(latest_win), 3)
        if place_win_ratio < 0.22:
            has_place_money = True

    market_signals: list[dict[str, Any]] = []
    odds_score = 50.0

    if effective_drop_pct >= 20.0:
        market_signals.append(
            {
                "code": "steamer_strong",
                "label": f"急跌落飛 (-{effective_drop_pct:.0f}%)",
                "kind": "steamer",
            }
        )
        odds_score += min(32.0, 18.0 + (effective_drop_pct - 20.0) * 0.6)
    elif effective_drop_pct >= 10.0:
        market_signals.append(
            {
                "code": "steamer_mild",
                "label": f"有飛到 (-{effective_drop_pct:.0f}%)",
                "kind": "mild_steamer",
            }
        )
        odds_score += 9.0 + (effective_drop_pct - 10.0) * 0.8
    elif drop_pct is not None and drop_pct <= -20.0:
        # 明顯回飛略微扣分
        odds_score -= min(12.0, abs(drop_pct + 15.0) * 0.3)

    if has_place_money:
        market_signals.append(
            {
                "code": "place_money",
                "label": "位置有飛",
                "kind": "place",
            }
        )
        odds_score += 11.0

    odds_score = _clamp(odds_score)

    # 2. 末段 400 米分段時間修正分析（近 3 仗）
    enriched_secs: list[dict[str, Any]] = []
    for item in recent_sectionals[:3]:
        sec_val = item.get("last_400m_sec")
        if not isinstance(sec_val, (int, float)):
            continue
        std_val = item.get("std_last_400m_sec")
        if std_val is None:
            std_val = lookup_std_last_400m(
                item.get("venue_code") or "ST",
                item.get("surface") or "草地",
                int(item.get("distance_m") or 1200),
                item.get("race_class") or "第三班",
            )
        diff = round(float(sec_val) - float(std_val), 2)
        enriched_secs.append(
            {
                "date": item.get("date") or "",
                "venue": item.get("venue") or "",
                "distance_m": item.get("distance_m"),
                "rank": item.get("rank"),
                "last_400m_sec": round(float(sec_val), 2),
                "std_last_400m_sec": round(float(std_val), 2),
                "diff_sec": diff,
                "last_400m_rank": item.get("last_400m_rank"),
                "field_size": item.get("field_size"),
            }
        )

    sectional_signals: list[dict[str, Any]] = []
    sectional_score = 50.0
    is_strong_finish_unlucky = False

    if enriched_secs:
        # 計算近 3 仗末段對比標準時間平均差值（越負越快）
        diffs = [s["diff_sec"] for s in enriched_secs]
        avg_diff = sum(diffs) / len(diffs)
        # 每快於標準 0.1 秒加約 3.2 分
        sectional_score += max(-18.0, min(22.0, -avg_diff * 32.0))

        # 全場前 3 快末段次數獎勵
        top3_finishes = sum(
            1 for s in enriched_secs if isinstance(s.get("last_400m_rank"), int) and s["last_400m_rank"] <= 3
        )
        sectional_score += min(10.0, top3_finishes * 4.0)

        # 檢測「上仗未入三甲（第 4 至第 8 名），但末段 400 米造出全場前 3 快或大幅快於標準 >= 0.35 秒」
        latest_sec = enriched_secs[0]
        rk = latest_sec.get("rank")
        sec_rk = latest_sec.get("last_400m_rank")
        if isinstance(rk, int) and 4 <= rk <= 8:
            if (isinstance(sec_rk, int) and sec_rk <= 3) or latest_sec["diff_sec"] <= -0.35:
                is_strong_finish_unlucky = True
                reason_bits = []
                if isinstance(sec_rk, int) and sec_rk <= 3:
                    reason_bits.append(f"全場第{sec_rk}快末段")
                if latest_sec["diff_sec"] <= -0.35:
                    reason_bits.append(f"快標準{abs(latest_sec['diff_sec']):.2f}s")
                sectional_signals.append(
                    {
                        "code": "strong_finish",
                        "label": "末段強勁（輸形勢）",
                        "detail": f"上仗第{rk}名但末段 {latest_sec['last_400m_sec']:.2f}s（{'、'.join(reason_bits)}）",
                        "kind": "sectional",
                    }
                )
                sectional_score += 12.0

    sectional_score = _clamp(sectional_score)

    # 3. 模組綜合分：落飛資金佔主力 72%（整體約 21.6%），末段分段佔輔助 28%（整體約 8.4%）
    module_score = _clamp(0.72 * odds_score + 0.28 * sectional_score)

    return {
        "module_score": module_score,
        "odds_drop_score": odds_score,
        "sectional_score": sectional_score,
        "opening_win_odds": opening_win,
        "prev_win_odds": prev_win,
        "latest_win_odds": latest_win,
        "odds_drop_pct": drop_pct,
        "hkjc_odds_drop_value": hkjc_odds_drop_value,
        "place_win_ratio": place_win_ratio,
        "has_place_money": has_place_money,
        "is_strong_finish_unlucky": is_strong_finish_unlucky,
        "market_signals": market_signals,
        "sectional_signals": sectional_signals,
        "recent_sectionals": enriched_secs,
    }
