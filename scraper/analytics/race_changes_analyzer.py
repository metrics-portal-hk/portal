"""排位異動分析模組：配備變動偵測（Gear Changes）、降班首戰與增縮程異動（Class & Distance Change）。"""

from __future__ import annotations

import re
from typing import Any, Optional

# 香港賽馬會官方配備名稱對照
GEAR_ZH_NAMES = {
    "B": "眼罩",
    "BO": "單邊眼罩",
    "BL": "左邊防斜跑刺墊",
    "BR": "右邊防斜跑刺墊",
    "CP": "羊毛面箍",
    "CO": "單邊羊毛面箍",
    "TT": "舌帶",
    "V": "開縫眼罩",
    "VO": "單邊開縫眼罩",
    "H": "頭罩",
    "P": "防沙眼罩",
    "PC": "半掩防沙眼罩",
    "PS": "單邊半掩防沙眼罩",
    "XB": "交叉鼻箍",
    "SR": "鼻箍",
    "E": "耳塞",
    "SB": "羊毛額箍",
    "CC": "喉托",
    "BK": "閘氈",
}

# 關鍵正向配備之模型狀態加分（約對應 +3% 至 +5% 狀態加權）
GEAR_BONUS_MAP = {
    ("B", "first"): 5.0,    # 初戴眼罩 (B1)
    ("CP", "first"): 4.0,   # 初戴羊毛面箍 (CP1)
    ("B", "reapply"): 3.5,  # 重戴眼罩 (B / B2)
    ("CP", "reapply"): 3.0, # 重戴羊毛面箍
    ("TT", "first"): 2.5,   # 初綁舌帶 (TT1)
    ("V", "first"): 3.0,    # 初戴開縫眼罩 (V1)
    ("BO", "first"): 3.0,   # 初戴單邊眼罩 (BO1)
    ("P", "first"): 2.0,    # 初戴防沙眼罩
    ("XB", "first"): 2.0,   # 初戴交叉鼻箍
}


def parse_gear_tokens(gear_str: str) -> list[tuple[str, str]]:
    """將 HKJC 配備字串（如 'B1/TT'、'B-/CP1'、'H/XB'）拆解為 (基礎代碼, 狀態標記 '1'|'2'|'-'|'') 列表。"""
    if not gear_str or gear_str.strip() in ("-", "--"):
        return []
    tokens: list[tuple[str, str]] = []
    for part in re.split(r"[/,\s]+", gear_str.strip().upper()):
        if not part or part in ("-", "--"):
            continue
        m = re.match(r"^([A-Z]+)([12\-]?)$", part)
        if m:
            tokens.append((m.group(1), m.group(2)))
    return tokens


def _format_gear_label(base: str, action: str, raw_code: str) -> str:
    name = GEAR_ZH_NAMES.get(base, base)
    if base == "TT":
        if action == "first":
            return f"初綁{name} ({raw_code})"
        if action == "reapply":
            return f"重綁{name} ({raw_code})"
        if action == "remove":
            return f"除{name} ({raw_code})"
    else:
        if action == "first":
            return f"初戴{name} ({raw_code})"
        if action == "reapply":
            return f"重戴{name} ({raw_code})"
        if action == "remove":
            return f"除{name} ({raw_code})"
    return f"配備變動 ({raw_code})"


def analyze_gear_changes(
    current_gear: str,
    all_pre_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """對比本場排位配備與該駒上仗／過往配備，自動提取關鍵配備異動標籤與正向加分。"""
    cur_clean = (current_gear or "").strip()
    if cur_clean in ("-", "--"):
        cur_clean = ""

    prev_gear = (all_pre_runs[0].get("gear") or "").strip() if all_pre_runs else ""
    if prev_gear in ("-", "--"):
        prev_gear = ""

    cur_tokens = parse_gear_tokens(cur_clean)
    prev_bases = {b for b, mod in parse_gear_tokens(prev_gear) if mod != "-"}

    # 歷史曾經配戴過的所有配備（用於判斷「重戴」vs「初戴」）
    ever_worn_bases: set[str] = set()
    for r in all_pre_runs:
        for b, mod in parse_gear_tokens(r.get("gear") or ""):
            if mod != "-":
                ever_worn_bases.add(b)

    tags: list[dict[str, Any]] = []
    seen_bases: set[str] = set()
    bonus = 0.0

    # 1. 先解析排位表顯式標記（1=初戴、2=重戴、-=除去）與本場新增配備
    cur_active_bases: set[str] = set()
    for base, mod in cur_tokens:
        if mod != "-":
            cur_active_bases.add(base)

        if mod == "1":
            action = "first"
            raw_code = f"{base}1"
            kind = "positive"
        elif mod == "2":
            action = "reapply"
            raw_code = f"{base}2"
            kind = "positive"
        elif mod == "-":
            action = "remove"
            raw_code = f"{base}-"
            kind = "remove"
        elif all_pre_runs and base not in prev_bases:
            # 排位表未寫 1/2，但與上仗比較屬新加入配備
            action = "reapply" if base in ever_worn_bases else "first"
            raw_code = f"{base}1" if action == "first" else base
            kind = "positive"
        else:
            continue

        seen_bases.add(base)
        tags.append(
            {
                "code": raw_code,
                "base": base,
                "action": action,
                "label": _format_gear_label(base, action, raw_code),
                "kind": kind,
            }
        )
        bonus += GEAR_BONUS_MAP.get((base, action), 0.0)

    # 2. 比對上仗有配戴但本場已移除（且未在排位表寫 '-'）的關鍵配備
    if all_pre_runs:
        for old_base in sorted(prev_bases - cur_active_bases):
            if old_base in seen_bases:
                continue
            raw_code = f"{old_base}-"
            tags.append(
                {
                    "code": raw_code,
                    "base": old_base,
                    "action": "remove",
                    "label": _format_gear_label(old_base, "remove", raw_code),
                    "kind": "remove",
                }
            )

    # 配備歷史（最近 6 仗）
    history = [
        {
            "date": r.get("date") or "",
            "gear": r.get("gear") or "無",
            "rank": r.get("rank"),
            "distance_m": r.get("distance_m"),
            "going": r.get("going") or "",
        }
        for r in all_pre_runs[:6]
    ]

    return {
        "current_gear": cur_clean or "無",
        "prev_gear": prev_gear or ("無" if all_pre_runs else "初出"),
        "has_change": len(tags) > 0,
        "tags": tags,
        "score_bonus": round(min(6.0, bonus), 1),
        "history": history,
    }


def resolve_class_level(race_class: str, rating_band: str = "") -> tuple[Optional[float], str]:
    """將賽事班次與評分區間轉為數值等級（數字越小班次越高），回傳 (等級, 標準名稱)。"""
    text = (race_class or "").strip()
    band = (rating_band or "").strip()

    mapping: list[tuple[tuple[str, ...], float, str]] = [
        (("一級賽", "G1"), 0.0, "一級賽"),
        (("二級賽", "G2"), 0.3, "二級賽"),
        (("三級賽", "G3"), 0.6, "三級賽"),
        (("第一班",), 1.0, "第一班"),
        (("第二班",), 2.0, "第二班"),
        (("第三班",), 3.0, "第三班"),
        (("第四班",), 4.0, "第四班"),
        (("第五班",), 5.0, "第五班"),
    ]
    for keywords, lvl, label in mapping:
        if any(k in text for k in keywords) or text in keywords:
            return lvl, label

    if text in ("1", "2", "3", "4", "5"):
        num = int(text)
        zh = {1: "第一班", 2: "第二班", 3: "第三班", 4: "第四班", 5: "第五班"}[num]
        return float(num), zh

    # 若賽事標題只標示「讓賽」或「盃賽」，依據香港賽馬會評分區間精準推算實際班次
    m_band = re.match(r"^(\d+)-(\d+)$", band)
    if m_band:
        hi = int(m_band.group(1))
        if hi >= 105:
            return 1.0, "第一班"
        if hi >= 95:
            return 2.0, "第二班"
        if hi >= 75:
            return 3.0, "第三班"
        if hi >= 55:
            return 4.0, "第四班"
        return 5.0, "第五班"

    if re.match(r"^(\d+)\+$", band):
        lo = int(band[:-1])
        if lo >= 85:
            return 1.0, "第一班"
        if lo >= 80:
            return 2.0, "第二班"

    return None, text or "--"


def analyze_class_and_distance_changes(
    race_class: str,
    rating_band: str,
    distance_m: int,
    all_pre_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """對比本場班次與途程與該駒上仗紀錄，偵測「降班首戰」及「增縮程（±200m 以上）」。"""
    cur_lvl, cur_cls_label = resolve_class_level(race_class, rating_band)

    if not all_pre_runs:
        return {
            "current_class_label": cur_cls_label,
            "prev_class_label": None,
            "is_class_drop": False,
            "class_drop_label": None,
            "class_change_detail": None,
            "class_drop_bonus": 0.0,
            "prev_distance_m": None,
            "distance_diff_m": None,
            "distance_change_type": None,
            "distance_change_label": None,
        }

    prev = all_pre_runs[0]
    prev_lvl, prev_cls_label = resolve_class_level(prev.get("race_class") or "")

    is_class_drop = False
    class_drop_label: Optional[str] = None
    class_change_detail: Optional[str] = None
    class_drop_bonus = 0.0

    if cur_lvl is not None and prev_lvl is not None:
        if cur_lvl > prev_lvl:
            is_class_drop = True
            class_drop_label = "降班首戰"
            class_change_detail = f"{prev_cls_label} → {cur_cls_label}"
            # 降一班加 6.5 分，跨兩班或分級賽降班加 8.5 分
            class_drop_bonus = 8.5 if (cur_lvl - prev_lvl) >= 1.5 else 6.5
        elif cur_lvl < prev_lvl:
            class_change_detail = f"升班（{prev_cls_label} → {cur_cls_label}）"

    prev_dist = prev.get("distance_m")
    dist_diff: Optional[int] = None
    dist_type: Optional[str] = None
    dist_label: Optional[str] = None

    if isinstance(prev_dist, int) and prev_dist > 0 and isinstance(distance_m, int) and distance_m > 0:
        dist_diff = distance_m - prev_dist
        if dist_diff >= 200:
            dist_type = "step_up"
            dist_label = f"增程 (+{dist_diff}m)"
        elif dist_diff <= -200:
            dist_type = "step_down"
            dist_label = f"縮程 ({dist_diff}m)"

    return {
        "current_class_label": cur_cls_label,
        "prev_class_label": prev_cls_label,
        "is_class_drop": is_class_drop,
        "class_drop_label": class_drop_label,
        "class_change_detail": class_change_detail,
        "class_drop_bonus": class_drop_bonus,
        "prev_distance_m": prev_dist,
        "distance_diff_m": dist_diff,
        "distance_change_type": dist_type,
        "distance_change_label": dist_label,
    }
