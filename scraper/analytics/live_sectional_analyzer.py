"""獨立「臨場落飛」動態分析模組（30% 獨立動態權重）。

設計規格：
- 完全獨立於三組恆常權重模式（實戰優選／著重近況／著重場地），供前端一鍵開啟或關閉對比：
  * 關閉：100% 恆常基礎模型分
  * 開啟：70% 恆常基礎模型分 ＋ 30% 臨場落飛異動分
- 100% 專注於臨場賠率落飛與資金異動：
  1. 獨贏賠率急跌 >= 20% → 「急跌落飛 (-XX%)」高分
  2. 獨贏賠率急跌 10%–19% → 「有飛到 (-XX%)」加分
  3. 位置賠率異常偏低（低於獨贏賠率 22%，且獨贏 >= 4.0）→ 「位置有飛」輔助加分
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional


def _parse_iso_ts(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None


def _clamp(val: float, lo: float = 10.0, hi: float = 98.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def update_horse_odds_history(
    existing_history: Optional[list[dict[str, Any]]],
    win_odds: Optional[float],
    place_odds: Optional[float],
    odds_ts: Optional[str],
    max_snapshots: int = 36,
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


def analyze_live_odds_movement(
    horse: dict[str, Any],
    hkjc_odds_drop_value: Optional[float] = None,
) -> dict[str, Any]:
    """計算單匹馬的純「臨場落飛與資金異動」模組分數與異動徽章。"""
    win_odds = horse.get("win_odds")
    place_odds = horse.get("place_odds")
    history = horse.get("odds_history") or []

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

    # 若僅有單一快照，同步參考馬會 GraphQL 官方回傳的 oddsDropValue
    effective_drop_pct = drop_pct if (drop_pct is not None and drop_pct > 0) else 0.0
    if isinstance(hkjc_odds_drop_value, (int, float)) and hkjc_odds_drop_value > effective_drop_pct:
        effective_drop_pct = round(float(hkjc_odds_drop_value), 1)
        if drop_pct is None or drop_pct == 0.0:
            drop_pct = effective_drop_pct

    # 計算位置／獨贏賠率異常比（位置賠率低於獨贏賠率 22%）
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
        odds_score += min(34.0, 20.0 + (effective_drop_pct - 20.0) * 0.65)
    elif effective_drop_pct >= 10.0:
        market_signals.append(
            {
                "code": "steamer_mild",
                "label": f"有飛到 (-{effective_drop_pct:.0f}%)",
                "kind": "mild_steamer",
            }
        )
        odds_score += 10.0 + (effective_drop_pct - 10.0) * 0.85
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

    module_score = _clamp(odds_score)

    # 計算賠率變化速率（% / 分鐘，需至少 2 筆帶時間戳之快照且間隔 >= 0.5 分鐘）
    drop_rate_per_min: Optional[float] = None
    if len(history) >= 2 and isinstance(drop_pct, (int, float)):
        t_first = _parse_iso_ts(history[0].get("ts"))
        t_last = _parse_iso_ts(history[-1].get("ts"))
        if t_first and t_last:
            elapsed_min = (t_last - t_first).total_seconds() / 60.0
            if elapsed_min >= 0.5:
                drop_rate_per_min = round(float(drop_pct) / elapsed_min, 2)

    return {
        "module_score": module_score,
        "odds_drop_score": module_score,
        "opening_win_odds": opening_win,
        "prev_win_odds": prev_win,
        "latest_win_odds": latest_win,
        "odds_drop_pct": drop_pct,
        "drop_rate_per_min": drop_rate_per_min,
        "hkjc_odds_drop_value": hkjc_odds_drop_value,
        "place_win_ratio": place_win_ratio,
        "has_place_money": has_place_money,
        "market_signals": market_signals,
    }


def analyze_live_market_and_sectionals(
    horse: dict[str, Any],
    recent_sectionals: Optional[list[dict[str, Any]]] = None,
    hkjc_odds_drop_value: Optional[float] = None,
) -> dict[str, Any]:
    """向下相容包裝：已精簡為純「臨場落飛」獨立模組（略過分段時間參數）。"""
    _ = recent_sectionals
    return analyze_live_odds_movement(horse, hkjc_odds_drop_value=hkjc_odds_drop_value)
