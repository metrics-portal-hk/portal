"""恆常維度 B：健康紀錄、喘鳴症與血統適應性分析（Vet Records, Wind & Pedigree）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

# 嚴格定義 180 天內需特別留意的傷患與喘鳴症關鍵字
ROARER_KEYWORDS = ("喘鳴", "喉部", "聲帶", "呼吸雜音", "roarer", "laryngeal", "epiglottic")
SEVERE_VET_KEYWORDS = (
    "流鼻血", "氣管內有很多血", "氣管內有大量血液", "氣管內有血", "內窺鏡",
    "心律不正", "心律不正常", "不良於行", "氣管內有很多痰", "氣管多痰",
    "肌腱", "韌帶", "骨折", "手術", "eiph", "bleed", "heart", "lame", "tendon",
)

# 香港常見父系／外祖父場地與氣量特性參考庫（僅於欠缺同程／泥地／濕地往績時作補位加權）
# tags: stamina ('sprint' | 'mile' | 'stay'), dirt (bool), wet (bool)
SIRE_TRAITS: dict[str, dict[str, Any]] = {
    "PER INCANTO": {"stamina": "sprint", "dirt": False, "wet": True},
    "DEEP FIELD": {"stamina": "sprint", "dirt": True, "wet": False},
    "ZOUSTAR": {"stamina": "sprint", "dirt": False, "wet": True},
    "EXCEED AND EXCEL": {"stamina": "sprint", "dirt": True, "wet": False},
    "STARSPANGLEDBANNER": {"stamina": "sprint", "dirt": False, "wet": True},
    "WRITTEN TYCOON": {"stamina": "sprint", "dirt": True, "wet": False},
    "I AM INVINCIBLE": {"stamina": "sprint", "dirt": False, "wet": False},
    "SNITZEL": {"stamina": "sprint", "dirt": False, "wet": True},
    "CAPITALIST": {"stamina": "sprint", "dirt": True, "wet": False},
    "HARRY ANGEL": {"stamina": "sprint", "dirt": True, "wet": True},
    "STREET BOSS": {"stamina": "sprint", "dirt": True, "wet": True},
    "INTO MISCHIEF": {"stamina": "mile", "dirt": True, "wet": True},
    "AMERICAN PHAROAH": {"stamina": "stay", "dirt": True, "wet": True},
    "JUSTIFY": {"stamina": "stay", "dirt": True, "wet": True},
    "TORONADO": {"stamina": "mile", "dirt": False, "wet": True},
    "SAVABEEL": {"stamina": "stay", "dirt": False, "wet": True},
    "PROISIR": {"stamina": "stay", "dirt": False, "wet": True},
    "DUNDEEL": {"stamina": "stay", "dirt": False, "wet": True},
    "FRANKEL": {"stamina": "stay", "dirt": False, "wet": True},
    "ALMANZOR": {"stamina": "stay", "dirt": False, "wet": True},
    "SHAMUS AWARD": {"stamina": "stay", "dirt": False, "wet": False},
    "SO YOU THINK": {"stamina": "stay", "dirt": False, "wet": True},
    "PIERRO": {"stamina": "stay", "dirt": False, "wet": True},
    "SACRED FALLS": {"stamina": "stay", "dirt": False, "wet": True},
    "SHOCKING": {"stamina": "stay", "dirt": False, "wet": True},
    "RELIABLE MAN": {"stamina": "stay", "dirt": False, "wet": True},
    "TIVACI": {"stamina": "mile", "dirt": False, "wet": True},
    "SWEYNESSE": {"stamina": "mile", "dirt": True, "wet": True},
    "STAPHANOS": {"stamina": "stay", "dirt": False, "wet": True},
    "LOPE DE VEGA": {"stamina": "mile", "dirt": False, "wet": True},
    "KINGMAN": {"stamina": "mile", "dirt": False, "wet": True},
    "DUBAWI": {"stamina": "stay", "dirt": True, "wet": True},
    "OASIS DREAM": {"stamina": "sprint", "dirt": False, "wet": False},
    "U S NAVY FLAG": {"stamina": "mile", "dirt": True, "wet": True},
    "NOT A SINGLE DOUBT": {"stamina": "mile", "dirt": True, "wet": True},
    "FASTNET ROCK": {"stamina": "mile", "dirt": False, "wet": True},
    "LONHRO": {"stamina": "mile", "dirt": True, "wet": True},
    "KERMADEC": {"stamina": "stay", "dirt": False, "wet": True},
    "RIBCHESTER": {"stamina": "mile", "dirt": False, "wet": True},
    "BRAZEN BEAU": {"stamina": "sprint", "dirt": True, "wet": True},
    "SHAMEXPRESS": {"stamina": "sprint", "dirt": False, "wet": True},
    "HELLO YOUMZAIN": {"stamina": "sprint", "dirt": False, "wet": True},
    "TIME TEST": {"stamina": "mile", "dirt": False, "wet": True},
    "DERRYN": {"stamina": "mile", "dirt": True, "wet": True},
    "SCAT DADDY": {"stamina": "mile", "dirt": True, "wet": True},
    "CANDY RIDE": {"stamina": "stay", "dirt": True, "wet": True},
    "MORE THAN READY": {"stamina": "mile", "dirt": True, "wet": True},
    "MAURICE": {"stamina": "stay", "dirt": False, "wet": True},
    "SATONO ALADDIN": {"stamina": "stay", "dirt": False, "wet": True},
    "VADAMOS": {"stamina": "stay", "dirt": False, "wet": True},
    "TURN ME LOOSE": {"stamina": "stay", "dirt": False, "wet": True},
    "TARZINO": {"stamina": "stay", "dirt": False, "wet": True},
    "SUPER SETH": {"stamina": "mile", "dirt": False, "wet": True},
    "YES YES YES": {"stamina": "sprint", "dirt": False, "wet": False},
    "BLUE POINT": {"stamina": "sprint", "dirt": True, "wet": False},
    "TOO DARN HOT": {"stamina": "mile", "dirt": False, "wet": True},
    "NIGHT OF THUNDER": {"stamina": "mile", "dirt": False, "wet": True},
    "SIOUX NATION": {"stamina": "sprint", "dirt": False, "wet": True},
    "HAVANA GREY": {"stamina": "sprint", "dirt": False, "wet": True},
    "MEHMAS": {"stamina": "sprint", "dirt": False, "wet": True},
    "STAR WITNESS": {"stamina": "sprint", "dirt": True, "wet": True},
    "ALL TOO HARD": {"stamina": "mile", "dirt": True, "wet": False},
    "TORONADO (IRE)": {"stamina": "mile", "dirt": False, "wet": True},
}


def _clamp(val: float, lo: float = 5.0, hi: float = 98.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def _lookup_sire_trait(name: str) -> Optional[dict[str, Any]]:
    if not name:
        return None
    clean = name.strip().upper()
    if clean in SIRE_TRAITS:
        return SIRE_TRAITS[clean]
    # 去除括號國家碼如 "(IRE)" / "(AUS)"
    base = clean.split("(")[0].strip()
    return SIRE_TRAITS.get(base)


def _days_between(later_iso: str, earlier_iso: str) -> Optional[int]:
    try:
        d1 = datetime.strptime(later_iso[:10], "%Y-%m-%d").date()
        d2 = datetime.strptime(earlier_iso[:10], "%Y-%m-%d").date()
        return (d1 - d2).days
    except Exception:
        return None


def analyze_vet_and_pedigree(
    race_date_iso: str,
    race_meta: dict[str, Any],
    pedigree: Optional[dict[str, str]],
    vet_records: Optional[list[dict[str, str]]],
    pre_race_runs: list[dict[str, Any]],
    barrier_trials: list[dict[str, Any]],
    cls_dist_changes: Optional[dict[str, Any]] = None,
    rail_layoff: Optional[dict[str, Any]] = None,
    last_incident_text: str = "",
) -> dict[str, Any]:
    """評估健康紀錄／喘鳴風險（近 180 天）與父系／外祖父血統適應性，輸出快／慢地 0-100 評分。"""
    ped = pedigree or {}
    sire = (ped.get("sire") or "").strip()
    dam = (ped.get("dam") or "").strip()
    damsire = (ped.get("damsire") or "").strip()

    # 1. 健康與喘鳴風險檢測（嚴格只看 race_date_iso 之前，且重點針對近 180 天內）
    recent_vet_issues: list[dict[str, Any]] = []
    is_roarer = False
    latest_issue_date = ""

    for rec in vet_records or []:
        rdate = rec.get("date") or ""
        detail = rec.get("detail") or ""
        if rdate and race_date_iso and rdate >= race_date_iso:
            continue
        low = detail.lower()
        if any(k in low for k in ROARER_KEYWORDS):
            is_roarer = True
        days_ago = _days_between(race_date_iso, rdate) if (race_date_iso and rdate) else None
        is_recent_180 = days_ago is None or (0 <= days_ago <= 180)
        is_severe = any(k in low for k in SEVERE_VET_KEYWORDS) or any(k in low for k in ROARER_KEYWORDS)
        if is_recent_180 and is_severe:
            recent_vet_issues.append({"date": rdate, "detail": detail, "days_ago": days_ago})
            if rdate > latest_issue_date:
                latest_issue_date = rdate

    # 同步掃描上仗競賽事件是否提及內窺鏡出血、心律不正常或不良於行
    if last_incident_text:
        low_inc = last_incident_text.lower()
        if any(k in low_inc for k in ROARER_KEYWORDS):
            is_roarer = True
        if any(k in low_inc for k in ("流鼻血", "氣管內有很多血", "氣管內有大量血液", "心律不正常", "不良於行")):
            prev_dt = pre_race_runs[0].get("date") if pre_race_runs else ""
            if not any(x["date"] == prev_dt for x in recent_vet_issues):
                recent_vet_issues.append({"date": prev_dt, "detail": "上仗賽後獸醫檢驗異常（出血／心律／不良於行）", "days_ago": _days_between(race_date_iso, prev_dt) if prev_dt else 14})
                if prev_dt and prev_dt > latest_issue_date:
                    latest_issue_date = prev_dt

    # 計算最近傷患發生後至今之合格試閘次數
    trials_after_issue = 0
    if latest_issue_date:
        for t in barrier_trials or []:
            td = t.get("date") or ""
            if td > latest_issue_date and (not race_date_iso or td < race_date_iso):
                trials_after_issue += 1

    has_unconfirmed_vet = len(recent_vet_issues) > 0 and trials_after_issue < 2
    health_score = 76.0  # 健康紀錄良好基準分
    badges: list[dict[str, str]] = []
    health_notes: list[str] = []

    if is_roarer:
        badges.append({"code": "roarer", "label": "喘鳴紀錄", "kind": "roarer"})
        health_score -= 16.0 if trials_after_issue < 2 else 6.0
        health_notes.append("曾有喘鳴症／喉部紀錄")

    if recent_vet_issues:
        latest_txt = recent_vet_issues[0]["detail"]
        if has_unconfirmed_vet:
            badges.append({"code": "vet_risk", "label": "健康留意", "kind": "vet"})
            health_score -= 18.0
            health_notes.append(f"近180天獸醫紀錄（試閘{trials_after_issue}次未滿2次）：{latest_txt[:42]}")
        else:
            health_score -= 5.0
            health_notes.append(f"近180天曾有紀錄但已通過 {trials_after_issue} 次試閘：{latest_txt[:36]}")

    if (rail_layoff or {}).get("is_long_layoff_warn"):
        health_score -= 8.0
        health_notes.append(f"久休 {(rail_layoff or {}).get('days_off')} 日且試閘偏少")

    # 2. 血統適應性（針對新馬、初次增程 >= +200m、初跑全天候泥地、或欠缺本地濕地往績時啟用補位評分）
    dist = int(race_meta.get("distance_m") or 1200)
    surface = race_meta.get("surface") or "草地"
    is_dirt = "全天候" in surface or "泥" in surface
    is_new_horse = len(pre_race_runs) <= 1
    is_step_up = (cls_dist_changes or {}).get("distance_change_type") == "step_up"
    same_dist_runs = [r for r in pre_race_runs if abs(int(r.get("distance_m") or 0) - dist) <= 50]
    dirt_runs = [r for r in pre_race_runs if "全天候" in (r.get("surface") or "") or "泥" in (r.get("surface") or "")]
    slow_runs = [r for r in pre_race_runs if r.get("going_category") == "slow"]

    sire_trait = _lookup_sire_trait(sire)
    ds_trait = _lookup_sire_trait(damsire)

    ped_fast_adj = 0.0
    ped_slow_adj = 0.0
    ped_tags: list[str] = []

    if sire_trait or ds_trait:
        stamina_vals = [t["stamina"] for t in (sire_trait, ds_trait) if t]
        dirt_ok = any(t["dirt"] for t in (sire_trait, ds_trait) if t)
        wet_ok = any(t["wet"] for t in (sire_trait, ds_trait) if t)

        # 初次增程或欠缺同程往績（>= 1600m）
        if (is_new_horse or is_step_up or len(same_dist_runs) == 0) and dist >= 1600:
            if "stay" in stamina_vals:
                ped_fast_adj += 9.0
                ped_slow_adj += 9.0
                ped_tags.append("血統利增程")
            elif "mile" in stamina_vals and dist <= 1650:
                ped_fast_adj += 4.5
                ped_slow_adj += 4.5
            elif all(v == "sprint" for v in stamina_vals) and dist >= 1650:
                ped_fast_adj -= 7.0
                ped_slow_adj -= 7.0

        # 初跑全天候泥地
        if is_dirt and len(dirt_runs) == 0:
            if dirt_ok:
                ped_fast_adj += 9.0
                ped_slow_adj += 9.0
                ped_tags.append("血統宜泥地")
            else:
                ped_fast_adj -= 4.0

        # 慢地／變化地且欠缺本地濕地往績
        if len(slow_runs) == 0:
            if wet_ok:
                ped_slow_adj += 9.0
                if (race_meta.get("going_category") or "fast") == "slow":
                    ped_tags.append("血統宜變化地")
            else:
                ped_slow_adj -= 5.0

    for pt in ped_tags[:2]:
        badges.append({"code": "pedigree_fit", "label": pt, "kind": "pedigree"})

    fast_score = _clamp(health_score + ped_fast_adj)
    slow_score = _clamp(health_score + ped_slow_adj)

    ped_line = f"父系 {sire or '-'} / 外祖父 {damsire or '-'}" if (sire or damsire) else "暫無血統資料"
    health_summary = "；".join(health_notes) if health_notes else "近 180 天無重大傷患或喘鳴紀錄"
    tooltip = f"健康與血統：{health_summary}｜{ped_line}" + (f"（{'、'.join(ped_tags)}）" if ped_tags else "")

    return {
        "pedigree": {"sire": sire, "dam": dam, "damsire": damsire},
        "is_roarer": is_roarer,
        "has_vet_risk": has_unconfirmed_vet,
        "recent_vet_count": len(recent_vet_issues),
        "trials_after_issue": trials_after_issue,
        "recent_vet_issues": recent_vet_issues[:3],
        "pedigree_tags": ped_tags,
        "badges": badges,
        "fast_score": fast_score,
        "slow_score": slow_score,
        "health_summary": health_summary,
        "tooltip": tooltip,
    }
