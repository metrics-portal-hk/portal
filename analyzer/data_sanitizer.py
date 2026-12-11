"""HKJC 共用資料清洗層（Data Sanitizer）。

供 `scraper/` 與 `analyzer/` 共用，落實三季實證驗證的 4 條硬清洗規則與班次解析補救：
1. 補救平頭馬（Dead-Heat）名次解析（如 "2 平頭馬" -> rank = 2，is_dead_heat = True）。
2. 過濾物理不可能的分段時間異常值（last_400m_sec ∉ [20.8, 30.0]、last_200m_sec ∉ [10.2, 16.5]、
   中段 200m ∉ [9.5, 16.0]、或大敗 > 15 馬位卻排末段前 3）。
3. 修正全天候泥地「封／濕／慢／軟」場地歸類為 `going_category = "slow"`。
4. 以真實競賽事件文字 `incident_text` 提取上仗受阻／走外疊及 90 日內健康／退出紅燈（取代有覆蓋偏差之舊快取）。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

RE_DEAD_HEAT_RANK = re.compile(r"^\s*(\d+)")
RE_UNLUCKY = re.compile(
    r"難以望空|受困|受擠迫|勒避|失蹄|沒有遮擋下走外疊|走大外疊|跌掉馬鞭|失去平衡|被碰撞|受妨礙"
)
RE_VET_RED = re.compile(
    r"氣管內有很多血|流鼻血|喘鳴症|心律不正常|著令退出|不良於行|必須試閘及格"
)
RE_BLEED_ROAR = re.compile(r"喘鳴症|流鼻血")

VALID_EXPLICIT_CLASSES = {
    "第一班",
    "第二班",
    "第三班",
    "第四班",
    "第五班",
    "一級賽",
    "二級賽",
    "三級賽",
    "國際一級賽",
    "國際二級賽",
    "國際三級賽",
    "四歲馬經典賽事",
    "條件限制賽",
    "新馬賽",
    "級際賽",
}


def infer_race_class(
    race_class: Optional[str],
    rating_band: Optional[str],
    race_name: str = "",
) -> str:
    """將籠統的「讓賽」或空班次依據官方評分區間 / 賽事名稱精準還原為真實香港班次。"""
    cls_str = str(race_class or "").strip()
    if cls_str in VALID_EXPLICIT_CLASSES:
        return cls_str

    name = str(race_name or "").strip()
    if any(k in name for k in ("一級賽", "國際一級賽")):
        return "一級賽"
    if any(k in name for k in ("二級賽", "國際二級賽")):
        return "二級賽"
    if any(k in name for k in ("三級賽", "國際三級賽")):
        return "三級賽"
    if "新馬" in name:
        return "新馬賽"
    if "經典" in name or "打吡" in name:
        return "四歲馬經典賽事"

    band = str(rating_band or "").strip()
    if band:
        if "+" in band:
            m_plus = re.search(r"(\d+)\s*\+", band)
            if m_plus:
                low = int(m_plus.group(1))
                return "一級賽" if low >= 100 else "第一班"
        m_range = re.search(r"(\d+)\s*[-－]\s*(\d+)", band)
        if m_range:
            hi = max(int(m_range.group(1)), int(m_range.group(2)))
            lo = min(int(m_range.group(1)), int(m_range.group(2)))
            if hi <= 45 and lo <= 10:
                return "第五班"
            if hi <= 65 and lo >= 25:
                return "第四班"
            if hi <= 85 and lo >= 50:
                return "第三班"
            if hi <= 105 and lo >= 70:
                return "第二班"
            return "第一班"

    if any(k in name for k in ("級賽", "盃", "錦標", "紀念賽")) and "讓賽" not in name:
        return "級際賽"

    return "第四班"


def sanitize_going_category(
    surface: Optional[str],
    going: Optional[str],
    going_category: Optional[str],
) -> str:
    """修正全天候泥地含「封／濕／慢／軟」者為 slow。"""
    surf = str(surface or "")
    g_txt = str(going or "")
    if "全天候" in surf and any(k in g_txt for k in ("封", "濕", "慢", "軟")):
        return "slow"
    if str(going_category or "").strip().lower() == "slow":
        return "slow"
    if any(k in g_txt for k in ("黏", "軟", "重", "濕", "慢", "爛")):
        return "slow"
    return "fast"


def is_valid_sectional(
    sec: Any,
    beaten_lengths: Optional[float] = None,
) -> bool:
    """驗證末段分段時間是否符合生理物理合理邊界。"""
    if not isinstance(sec, dict):
        return False
    s400 = sec.get("last_400m_sec")
    s200 = sec.get("last_200m_sec")
    if not isinstance(s400, (int, float)) or not isinstance(s200, (int, float)):
        return False
    if s400 < 20.8 or s400 > 30.0:
        return False
    if s200 < 10.2 or s200 > 16.5:
        return False
    mid_200 = float(s400) - float(s200)
    if mid_200 < 9.5 or mid_200 > 16.0:
        return False
    r400 = sec.get("last_400m_rank")
    if (
        isinstance(beaten_lengths, (int, float))
        and beaten_lengths > 15.0
        and isinstance(r400, (int, float))
        and r400 <= 3
    ):
        return False
    return True


def rescue_dead_heat_rank(record: dict[str, Any]) -> bool:
    """補救平頭馬（Dead-Heat）名次解析，如 "2 平頭馬" -> rank = 2, is_dead_heat = True。"""
    if not isinstance(record, dict):
        return False
    fixed = False
    if not record.get("scratched") and record.get("rank") is None:
        rtxt = str(record.get("rank_text") or "")
        m = RE_DEAD_HEAT_RANK.match(rtxt)
        if m:
            record["rank"] = int(m.group(1))
            record["is_dead_heat"] = True
            fixed = True

    actual = record.get("actual_result")
    if isinstance(actual, dict) and actual.get("rank") is None:
        atxt = str(actual.get("rank_text") or "")
        m2 = RE_DEAD_HEAT_RANK.match(atxt)
        if m2:
            actual["rank"] = int(m2.group(1))
            actual["is_dead_heat"] = True
            if record.get("rank") is None and not record.get("scratched"):
                record["rank"] = actual["rank"]
                record["is_dead_heat"] = True
            fixed = True
    return fixed


def _parse_date_ord(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw).strip()[:10]).toordinal()
    except Exception:
        return None


def extract_incident_signals(
    horse: dict[str, Any],
    race_date_iso: str = "",
) -> dict[str, Any]:
    """從歷史出賽與上仗 `incident_text` 提取受阻反彈及 90 日內健康／退出紅燈。"""
    t_ord = _parse_date_ord(race_date_iso)
    runs = horse.get("recent_runs") or []
    last_run = runs[0] if runs else None

    last_inc = horse.get("last_run_incident") or {}
    inc_txt = str(last_inc.get("incident_text") or (last_run or {}).get("incident_text") or "").strip()
    last_bl = (last_run or {}).get("beaten_lengths")
    bl_val = float(last_bl) if isinstance(last_bl, (int, float)) else 99.0

    is_unlucky_last = bool(inc_txt and bl_val <= 4.5 and RE_UNLUCKY.search(inc_txt))
    unlucky_bonus = 0.0
    if is_unlucky_last:
        splits = (horse.get("running_sectional") or {}).get("recent_splits") or []
        last_split_rank = splits[0].get("last_400m_rank") if splits else None
        unlucky_bonus = 1.5 if (isinstance(last_split_rank, (int, float)) and last_split_rank <= 4) else 1.0

    vet_red_reasons: list[str] = []
    has_career_bleed_roar = False

    # 1) 檢查近 90 日出賽與上仗事件文本（嚴格僅限早於 race_date_iso 的歷史資料）
    if last_inc and inc_txt:
        prev_ord = _parse_date_ord(last_inc.get("prev_run_date") or (last_run or {}).get("date"))
        within_90 = (t_ord is None) or (prev_ord is not None and 0 < (t_ord - prev_ord) <= 90)
        m_br = RE_BLEED_ROAR.search(inc_txt)
        if m_br:
            has_career_bleed_roar = True
        m_red = RE_VET_RED.search(inc_txt)
        if m_red and within_90:
            vet_red_reasons.append(f"上仗事件：{m_red.group(0)}")

    for r in runs:
        r_ord = _parse_date_ord(r.get("date"))
        if t_ord is not None and r_ord is not None and r_ord >= t_ord:
            continue
        r_inc = str(r.get("incident_text") or "")
        r_txt = str(r.get("rank_text") or "").strip().upper()
        if r_inc and RE_BLEED_ROAR.search(r_inc):
            has_career_bleed_roar = True
        within_90 = (t_ord is None) or (r_ord is not None and 0 < (t_ord - r_ord) <= 90)
        if within_90:
            if r_txt == "WV":
                vet_red_reasons.append(f"{r.get('date', '')} 著令退出(WV)")
            elif r_inc:
                m_red = RE_VET_RED.search(r_inc)
                if m_red:
                    vet_red_reasons.append(f"{r.get('date', '')} {m_red.group(0)}")

    # 2) 檢查 vet_pedigree 內已抽取之過往公開傷患紀錄（排除未來日期）
    vp = horse.get("vet_pedigree") or {}
    if vp.get("is_roarer"):
        has_career_bleed_roar = True
    for iss in vp.get("recent_vet_issues") or []:
        if isinstance(iss, dict):
            iss_dt = str(iss.get("date") or "").strip()
            iss_detail = str(iss.get("detail") or "").strip()
            iss_str = f"{iss_dt} {iss_detail}".strip()
        else:
            iss_str = str(iss)
            m_dt = re.search(r"\d{4}-\d{2}-\d{2}", iss_str)
            iss_dt = m_dt.group(0) if m_dt else ""
        if RE_BLEED_ROAR.search(iss_str):
            has_career_bleed_roar = True
        m_red = RE_VET_RED.search(iss_str)
        if m_red:
            iss_ord = _parse_date_ord(iss_dt) if iss_dt else None
            if t_ord is None or iss_ord is None or (0 < (t_ord - iss_ord) <= 90):
                vet_red_reasons.append(f"{iss_dt} {m_red.group(0)}".strip() if iss_dt else m_red.group(0))

    # 去重保序
    seen: set[str] = set()
    uniq_reasons: list[str] = []
    for reason in vet_red_reasons:
        if reason not in seen:
            seen.add(reason)
            uniq_reasons.append(reason)

    return {
        "is_unlucky_last": is_unlucky_last,
        "unlucky_score": unlucky_bonus,
        "has_vet_red_90d": len(uniq_reasons) > 0,
        "vet_red_90d_reasons": uniq_reasons,
        "has_career_bleed_roar": has_career_bleed_roar,
    }


def sanitize_race_data(race: dict[str, Any], race_date_iso: str = "") -> dict[str, Any]:
    """就地套用 4 條資料清洗硬規則與班次補救至單場賽事字典。"""
    if not isinstance(race, dict):
        return race

    race["race_class"] = infer_race_class(
        race.get("race_class"),
        race.get("rating_band"),
        str(race.get("race_name") or ""),
    )
    race["going_category"] = sanitize_going_category(
        race.get("surface"),
        race.get("going"),
        race.get("going_category"),
    )

    for h in race.get("horses") or []:
        rescue_dead_heat_rank(h)

        # 清洗當場馬匹附帶的 sectional（如回測快取或未來擴充欄位）
        if isinstance(h.get("sectional"), dict):
            if not is_valid_sectional(h["sectional"], h.get("beaten_lengths")):
                h["sectional"] = None

        # 清洗過往賽績內的異常分段時間與平頭名次
        for run in h.get("recent_runs") or []:
            rescue_dead_heat_rank(run)
            if isinstance(run.get("sectional"), dict):
                if not is_valid_sectional(run["sectional"], run.get("beaten_lengths")):
                    run["sectional"] = None

        # 清洗 running_sectional.recent_splits 中的物理異常分段
        rs = h.get("running_sectional")
        if isinstance(rs, dict) and isinstance(rs.get("recent_splits"), list):
            rs["recent_splits"] = [
                sp for sp in rs["recent_splits"] if is_valid_sectional(sp, sp.get("beaten_lengths"))
            ]

    actual_res = race.get("actual_result")
    if isinstance(actual_res, dict):
        for t3 in actual_res.get("top3") or []:
            rescue_dead_heat_rank(t3)

    return race


def sanitize_raceday_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """對整份賽馬日 JSON payload 執行資料清洗與班次校正。"""
    if not isinstance(payload, dict):
        return payload
    rd = payload.get("raceday") or {}
    rd_date = str(rd.get("date") or "")
    for race in payload.get("races") or []:
        sanitize_race_data(race, race_date_iso=rd_date)
    if rd and (payload.get("races") or []):
        first_r = payload["races"][0]
        rd["going_category"] = sanitize_going_category(
            first_r.get("surface"),
            rd.get("going_forecast") or first_r.get("going"),
            rd.get("going_category"),
        )
    return payload
