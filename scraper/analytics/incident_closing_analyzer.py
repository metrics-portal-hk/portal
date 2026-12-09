"""上仗競賽事件受阻偵測與沿途走位 × 末段衝刺（後段追勢）分析模組。"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

# 嚴格定義中文／英文競賽事件關鍵字（受阻／受困 vs 走外疊／搶口）
BLOCKED_KEYWORDS = (
    "受困", "阻擋", "受阻", "勒避", "勒住", "收慢", "無路可上", "無法望空",
    "擠迫", "擠壓", "碰撞", "受擠", "窒步", "緊迫競跑", "失去平衡", "被阻",
    "held up", "checked", "eased", "hampered", "blocked", "crowded", "tightened",
)

WIDE_KEYWORDS = (
    "走外疊", "外疊", "沒有遮擋", "無遮擋", "外閃",
    "raced wide", "wide without cover", "wide",
)

PULLED_KEYWORDS = (
    "沿途搶口", "搶口", "過分搶口", "口勁過重",
    "pulled", "over-raced", "keen",
)


def _extract_snippet(text: str, matched_kw: str, max_len: int = 86) -> str:
    """從完整競賽事件中擷取包含關鍵字的精簡句段。"""
    clean = re.sub(r"\s+", " ", text or "").strip()
    if len(clean) <= max_len:
        return clean
    sentences = re.split(r"(?<=[。！？.!?;；])", clean)
    for sent in sentences:
        if matched_kw.lower() in sent.lower():
            s = sent.strip()
            return s if len(s) <= max_len else s[: max_len - 1] + "…"
    return clean[: max_len - 1] + "…"


def analyze_last_run_incident(
    incident_text: Optional[str],
    prev_run_date: Optional[str] = None,
) -> dict[str, Any]:
    """解析上仗競賽事件文字，安全偵測「上仗受阻」、「上仗走外疊」與「上仗搶口」提示。"""
    raw = re.sub(r"\s+", " ", str(incident_text or "")).strip()
    if not raw:
        return {
            "has_incident": False,
            "prev_run_date": prev_run_date,
            "badges": [],
            "matched_keywords": [],
            "incident_text": "",
            "summary_excerpt": "",
            "tooltip": "",
        }

    low = raw.lower()
    blocked_hits = [kw for kw in BLOCKED_KEYWORDS if kw.lower() in low]
    wide_hits = [kw for kw in WIDE_KEYWORDS if kw.lower() in low]
    pulled_hits = [kw for kw in PULLED_KEYWORDS if kw.lower() in low]

    badges: list[dict[str, str]] = []
    if blocked_hits:
        badges.append({"code": "incident_blocked", "label": "上仗受阻", "kind": "blocked"})
    if wide_hits:
        badges.append({"code": "incident_wide", "label": "上仗走外疊", "kind": "wide"})
    elif pulled_hits:
        badges.append({"code": "incident_pulled", "label": "上仗搶口", "kind": "wide"})

    matched_all = blocked_hits + wide_hits + pulled_hits
    excerpt = _extract_snippet(raw, matched_all[0]) if matched_all else _extract_snippet(raw, "")
    date_prefix = f"（{prev_run_date}）" if prev_run_date else ""
    tooltip = f"上仗競賽事件{date_prefix}：{excerpt}" if badges else ""

    return {
        "has_incident": len(badges) > 0,
        "prev_run_date": prev_run_date,
        "badges": badges,
        "matched_keywords": matched_all[:5],
        "incident_text": raw,
        "summary_excerpt": excerpt,
        "tooltip": tooltip,
    }


def analyze_closing_kick(
    pre_race_runs: list[dict[str, Any]],
    recent_sectionals: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """比對馬匹近仗沿途走位與末段分段時間（最後 400 米／200 米），偵測「後段追勢」提示。"""
    sec_by_date: dict[str, dict[str, Any]] = {}
    for s in recent_sectionals or []:
        if s.get("date"):
            sec_by_date[str(s["date"])] = s

    highlights: list[dict[str, Any]] = []
    recent_splits: list[dict[str, Any]] = []

    for run in (pre_race_runs or [])[:3]:
        rdate = str(run.get("date") or "")
        pos_list = run.get("running_positions") or []
        field_size = int(run.get("field_size") or 12)
        finish_rank = run.get("rank")
        sec = sec_by_date.get(rdate)

        # 取得轉彎／最後一段前的沿途走位（倒數第二個位置點）
        pre_finish_pos = pos_list[-2] if len(pos_list) >= 2 else (pos_list[0] if pos_list else None)
        is_back_half = bool(
            isinstance(pre_finish_pos, int)
            and pre_finish_pos >= max(6, math.ceil(field_size * 0.55))
        )

        last_400 = sec.get("last_400m_sec") if sec else None
        last_400_rk = sec.get("last_400m_rank") if sec else None
        last_200 = sec.get("last_200m_sec") if sec else None
        last_200_rk = sec.get("last_200m_rank") if sec else None

        if sec or pos_list:
            recent_splits.append(
                {
                    "date": rdate,
                    "venue": run.get("venue") or "",
                    "distance_m": run.get("distance_m"),
                    "rank": finish_rank,
                    "running_positions": pos_list,
                    "last_400m_sec": last_400,
                    "last_400m_rank": last_400_rk,
                    "last_200m_sec": last_200,
                    "last_200m_rank": last_200_rk,
                    "field_size": (sec.get("field_size") if sec else None) or field_size,
                }
            )

        # 僅以前 2 仗判定是否具備即時「後段追勢」訊號
        if len(highlights) == 0 and run in (pre_race_runs or [])[:2] and is_back_half:
            fast_400 = isinstance(last_400_rk, int) and last_400_rk <= 3
            fast_200 = isinstance(last_200_rk, int) and last_200_rk <= 3
            pos_gain = (
                (pre_finish_pos - finish_rank)
                if isinstance(pre_finish_pos, int) and isinstance(finish_rank, int)
                else 0
            )
            strong_surge = pos_gain >= 4 and isinstance(finish_rank, int) and finish_rank <= 5

            if fast_400 or fast_200 or strong_surge:
                pos_str = "-".join(str(p) for p in pos_list)
                bits = [f"{rdate[5:]} 走位 {pos_str}（第{finish_rank}名）"]
                if last_400 is not None and last_400_rk is not None:
                    bits.append(f"末400m {last_400:.2f}s（全場第{last_400_rk}快）")
                if last_200 is not None and last_200_rk is not None:
                    bits.append(f"末200m {last_200:.2f}s（第{last_200_rk}快）")
                elif strong_surge and last_400 is None:
                    bits.append(f"直路追越 {pos_gain} 駒")
                highlights.append({"detail": "，".join(bits)})

    has_kick = len(highlights) > 0
    detail = highlights[0]["detail"] if has_kick else ""
    tooltip = f"後段追勢：{detail}" if has_kick else ""

    return {
        "has_closing_kick": has_kick,
        "badge": "後段追勢" if has_kick else None,
        "detail": detail,
        "tooltip": tooltip,
        "recent_splits": recent_splits[:3],
    }
