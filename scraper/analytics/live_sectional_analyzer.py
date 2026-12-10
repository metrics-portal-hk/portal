"""獨立「臨場落飛與多彩池資金」動態分析模組（30% 獨立動態權重）。

設計規格：
- 完全獨立於三組 8 維恆常權重模式（實戰優選／著重近況／著重場地），供前端一鍵開啟或關閉對比：
  * 關閉：100% 恆常基礎模型分
  * 開啟：70% 恆常基礎模型分 ＋ 30% 臨場落飛與多彩池模組分
- 模組內部分配（具備 QIN / QPL 時）：
  1. 獨贏／位置多時段賠率軌跡（佔模組內 60%，整體 18%）：
     - 記錄「開售初賠 → 賽前中段快照 → 最新即時賠率」與變化速率
     - 急跌落飛（>= 20%）、臨門加速落飛（最後 3 筆連跌 >= 10%）、有飛到（10%–19%）、尾盤回飛退熱（反彈 >= 15% 扣分）、位置有飛（位置/獨贏 < 22%）
  2. 連贏（QIN）／位置Q（QPL）資金集中度（佔模組內 40%，整體 12%）：
     - 獨贏與連贏／位置Q同步受捧 → 「大戶全面落飛」高分
     - 連贏／位置Q顯著比獨贏偏熱 → 「連贏暗飛」加分
     - 僅獨贏微跌但連贏極冷 → 壓低加分防假落飛
- 若歷史賽日或賽前初期缺少即時 QIN/QPL 快照：自動安全降級為 100% 獨贏／位置軌跡計算，絕不報錯。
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
    """將最新獨贏／位置賠率追加至歷史快照（保留開售初賠、賽前中段與臨場最後 5 分鐘每分鐘快照）。"""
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
            # 永遠保留開售初賠 + 中段代表快照 + 最新臨場快照
            mid_idx = len(history) // 2
            history = [history[0], history[mid_idx]] + history[-(max_snapshots - 2):]
    elif snap["ts"] and not last.get("ts"):
        last["ts"] = snap["ts"]

    return history


def analyze_live_odds_movement(
    horse: dict[str, Any],
    hkjc_odds_drop_value: Optional[float] = None,
    qin_info: Optional[dict[str, Any]] = None,
    qpl_info: Optional[dict[str, Any]] = None,
    win_implied_prob: Optional[float] = None,
) -> dict[str, Any]:
    """計算單匹馬的「臨場落飛（60%）＋ 連贏／位置Q多彩池資金集中度（40%）」模組分數與徽章。"""
    win_odds = horse.get("win_odds")
    place_odds = horse.get("place_odds")
    history = horse.get("odds_history") or []

    opening_win: Optional[float] = None
    mid_win: Optional[float] = None
    prev_win: Optional[float] = None
    latest_win: Optional[float] = float(win_odds) if isinstance(win_odds, (int, float)) and win_odds > 1.0 else None

    if history:
        opening_win = history[0].get("win_odds")
        mid_win = history[len(history) // 2].get("win_odds") if len(history) >= 3 else opening_win
        prev_win = history[-2].get("win_odds") if len(history) >= 2 else opening_win
        if latest_win is None:
            latest_win = history[-1].get("win_odds")
    elif latest_win is not None:
        opening_win = latest_win
        mid_win = latest_win
        prev_win = latest_win

    # 計算總跌幅百分比（開售最高點 vs 最新）與尾盤回飛反彈百分比（近期最低點 vs 最新）
    drop_pct: Optional[float] = None
    rebound_pct: float = 0.0
    is_final_accelerating = False

    if latest_win is not None and history:
        vals = [s["win_odds"] for s in history if isinstance(s.get("win_odds"), (int, float))]
        if vals:
            ref_high = max(vals)
            ref_low = min(vals[:-1]) if len(vals) >= 2 else latest_win
            if ref_high > 0:
                drop_pct = round(((ref_high - latest_win) / ref_high) * 100.0, 1)
            if ref_low > 0 and latest_win > ref_low:
                rebound_pct = round(((latest_win - ref_low) / ref_low) * 100.0, 1)
            # 臨門加速落飛：最近 3 筆快照連續下跌且累積跌幅 >= 10%
            if len(vals) >= 3 and vals[-3] > vals[-2] > vals[-1]:
                tail_drop = ((vals[-3] - vals[-1]) / vals[-3]) * 100.0
                if tail_drop >= 10.0:
                    is_final_accelerating = True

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

    # 1. 獨贏／位置多時段軌跡分（佔模組 60%）
    market_signals: list[dict[str, Any]] = []
    win_pla_score = 50.0
    is_late_drift = rebound_pct >= 15.0 and effective_drop_pct < 10.0

    if effective_drop_pct >= 20.0:
        market_signals.append(
            {
                "code": "steamer_strong",
                "label": f"急跌落飛 (-{effective_drop_pct:.0f}%)",
                "kind": "steamer",
            }
        )
        win_pla_score += min(34.0, 20.0 + (effective_drop_pct - 20.0) * 0.65)
    elif is_final_accelerating:
        market_signals.append(
            {
                "code": "steamer_accel",
                "label": f"臨門加速落飛 (-{effective_drop_pct:.0f}%)",
                "kind": "steamer",
            }
        )
        win_pla_score += min(28.0, 16.0 + effective_drop_pct * 0.5)
    elif effective_drop_pct >= 10.0:
        market_signals.append(
            {
                "code": "steamer_mild",
                "label": f"有飛到 (-{effective_drop_pct:.0f}%)",
                "kind": "mild_steamer",
            }
        )
        win_pla_score += 10.0 + (effective_drop_pct - 10.0) * 0.85
    elif is_late_drift:
        market_signals.append(
            {
                "code": "late_drift",
                "label": f"尾盤回飛 (+{rebound_pct:.0f}%)",
                "kind": "drift",
            }
        )
        win_pla_score -= min(14.0, 6.0 + (rebound_pct - 15.0) * 0.4)
    elif drop_pct is not None and drop_pct <= -20.0:
        win_pla_score -= min(12.0, abs(drop_pct + 15.0) * 0.3)

    if has_place_money:
        market_signals.append(
            {
                "code": "place_money",
                "label": "位置有飛",
                "kind": "place",
            }
        )
        win_pla_score += 11.0

    win_pla_score = _clamp(win_pla_score)

    # 2. 連贏（QIN）／位置Q（QPL）多彩池資金集中度（佔模組 40%，無數據時安全降級）
    qin_share = (qin_info or {}).get("implied_share")
    qpl_share = (qpl_info or {}).get("implied_share")
    qin_top10 = int((qin_info or {}).get("top10_count") or 0)
    qpl_top10 = int((qpl_info or {}).get("top10_count") or 0)
    has_multipool = isinstance(qin_share, (int, float)) or isinstance(qpl_share, (int, float))

    multipool_score: Optional[float] = None
    qin_heat_ratio: Optional[float] = None
    fake_drop_guard = False

    if has_multipool:
        shares = [float(s) for s in (qin_share, qpl_share) if isinstance(s, (int, float))]
        avg_q_share = sum(shares) / len(shares)
        # 若呼叫端未傳入標準化獨贏隱含勝率，由 0.82 / win_odds 近似換算
        est_win_prob = (
            float(win_implied_prob)
            if isinstance(win_implied_prob, (int, float)) and win_implied_prob > 0
            else (0.82 / float(latest_win) if isinstance(latest_win, (int, float)) and latest_win > 1.0 else None)
        )
        if est_win_prob and est_win_prob > 0:
            qin_heat_ratio = round(avg_q_share / est_win_prob, 2)

        mp = 50.0 + min(24.0, (qin_top10 + qpl_top10) * 3.0)
        if qin_heat_ratio is not None:
            mp += max(-18.0, min(22.0, (qin_heat_ratio - 1.0) * 45.0))

        is_q_hot = (qin_top10 >= 3) or (qin_heat_ratio is not None and qin_heat_ratio >= 1.15)
        is_q_stealth = (qin_heat_ratio is not None and qin_heat_ratio >= 1.22) or (qin_top10 >= 4 and effective_drop_pct < 10.0)
        is_q_cold = (qin_top10 == 0 and qpl_top10 == 0) and (qin_heat_ratio is not None and qin_heat_ratio <= 0.82)

        if effective_drop_pct >= 10.0 and is_q_hot:
            market_signals.insert(
                0,
                {
                    "code": "smart_money_sync",
                    "label": "大戶全面落飛",
                    "kind": "smart_money",
                },
            )
            mp += 14.0
        elif is_q_stealth:
            market_signals.append(
                {
                    "code": "qin_stealth",
                    "label": "連贏暗飛",
                    "kind": "qin_stealth",
                }
            )
            mp += 12.0
        elif 5.0 <= effective_drop_pct < 20.0 and is_q_cold:
            # 防假落飛保護：獨贏微跌但連贏／位置Q極冷 -> 壓低落飛加分
            fake_drop_guard = True
            win_pla_score = _clamp(50.0 + (win_pla_score - 50.0) * 0.4)
            mp -= 10.0

        multipool_score = _clamp(mp)
        module_score = _clamp(0.60 * win_pla_score + 0.40 * multipool_score)
    else:
        module_score = win_pla_score

    # 計算賠率變化速率（% / 分鐘）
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
        "odds_drop_score": win_pla_score,
        "multipool_score": multipool_score,
        "has_multipool": has_multipool,
        "opening_win_odds": opening_win,
        "mid_win_odds": mid_win,
        "prev_win_odds": prev_win,
        "latest_win_odds": latest_win,
        "odds_drop_pct": drop_pct,
        "rebound_pct": rebound_pct,
        "drop_rate_per_min": drop_rate_per_min,
        "hkjc_odds_drop_value": hkjc_odds_drop_value,
        "place_win_ratio": place_win_ratio,
        "has_place_money": has_place_money,
        "qin_implied_prob": qin_share,
        "qpl_implied_prob": qpl_share,
        "qin_top10_count": qin_top10,
        "qpl_top10_count": qpl_top10,
        "qin_heat_ratio": qin_heat_ratio,
        "fake_drop_guard": fake_drop_guard,
        "market_signals": market_signals,
    }


def analyze_live_market_and_sectionals(
    horse: dict[str, Any],
    recent_sectionals: Optional[list[dict[str, Any]]] = None,
    hkjc_odds_drop_value: Optional[float] = None,
) -> dict[str, Any]:
    """向下相容包裝。"""
    _ = recent_sectionals
    return analyze_live_odds_movement(horse, hkjc_odds_drop_value=hkjc_odds_drop_value)
