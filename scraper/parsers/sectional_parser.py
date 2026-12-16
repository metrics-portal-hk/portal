"""HKJC 分段時間（displaysectionaltime）解析器：擷取每匹馬的最後 400 米分段時間及全場末段名次。"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from scraper.config import SECTIONAL_TIME_URL
from scraper.http_client import HKJCClient

logger = logging.getLogger(__name__)

# 香港各馬場／跑道／途程／班次標準末段 400 米時間基準表（秒）
STD_LAST_400M_BASE = {
    # (venue_code, surface, distance_band): 第三班標準末段 400 米（秒）
    ("ST", "草地", "sprint"): 22.85,  # 1000-1200m
    ("ST", "草地", "mile"): 23.15,    # 1400-1600m
    ("ST", "草地", "stay"): 23.55,    # 1800m+
    ("ST", "全天候", "sprint"): 23.25,
    ("ST", "全天候", "mile"): 23.75,
    ("ST", "全天候", "stay"): 24.10,
    ("HV", "草地", "sprint"): 23.35,  # 1000-1200m
    ("HV", "草地", "mile"): 23.75,    # 1650m
    ("HV", "草地", "stay"): 24.05,    # 1800m+
}

CLASS_LAST_400M_OFFSET = {
    "一級賽": -0.35,
    "二級賽": -0.30,
    "三級賽": -0.25,
    "第一班": -0.25,
    "第二班": -0.15,
    "第三班": 0.00,
    "第四班": +0.18,
    "第五班": +0.38,
}


def lookup_std_last_400m(
    venue_code: str,
    surface: str,
    distance_m: int,
    race_class: str,
) -> float:
    """回傳該馬場、跑道、途程與班次的參考標準末段 400 米時間（秒）。"""
    vcode = (venue_code or "ST").upper()
    surf = "全天候" if ("全天候" in (surface or "") or "泥" in (surface or "")) else "草地"
    band = "sprint" if distance_m <= 1200 else ("mile" if distance_m <= 1650 else "stay")
    base = STD_LAST_400M_BASE.get((vcode, surf, band), 23.30)

    offset = 0.0
    for k, v in CLASS_LAST_400M_OFFSET.items():
        if k in (race_class or ""):
            offset = v
            break
    return round(base + offset, 2)


def _extract_brand_no(horse_cell_text: str) -> str:
    """從 '勝在當下 (K532)' 提取烙號 'K532'。"""
    m = re.search(r"\(([A-Z]\d{3})\)", horse_cell_text or "")
    return m.group(1) if m else ""


def _extract_clean_name(horse_cell_text: str) -> str:
    return re.sub(r"\s*\([A-Z0-9]+\)\s*$", "", (horse_cell_text or "").strip())


def parse_sectional_html(html: str) -> dict[str, dict[str, Any]]:
    """解析 HKJC displaysectionaltime 頁面，回傳以烙號／馬名為鍵的末段 400 米時間與全場末段名次。"""
    if not html or "沒有相關資料" in html:
        return {}

    soup = BeautifulSoup(html, "lxml")
    table = soup.select_one("table.race_table")
    if not table:
        return {}

    rows = table.find_all("tr")
    parsed_entries: list[dict[str, Any]] = []

    for row in rows[3:]:
        cells = row.find_all("td")
        if len(cells) < 5:
            continue

        rank_raw = cells[0].get_text(" ", strip=True)
        finish_rank = int(rank_raw) if rank_raw.isdigit() else None
        saddle_raw = cells[1].get_text(" ", strip=True)
        saddle_no = int(saddle_raw) if saddle_raw.isdigit() else None
        horse_text = cells[2].get_text(" ", strip=True)
        brand_no = _extract_brand_no(horse_text)
        horse_name = _extract_clean_name(horse_text)
        if not horse_name:
            continue

        # 欄位 3 到倒數第 2 欄為第 1 段至第 6 段；提取沿途走位、各段時間、最後 400m 與最後 200m 時間
        running_positions: list[int] = []
        section_splits: list[float] = []
        last_400m: Optional[float] = None
        last_200m: Optional[float] = None
        for seg_cell in cells[3:-1]:
            seg_txt = seg_cell.get_text(" ", strip=True)
            if not seg_txt:
                continue
            pos_m = re.match(r"^\s*(\d{1,2})\b", seg_txt)
            if pos_m:
                running_positions.append(int(pos_m.group(1)))
            nums = [float(x) for x in re.findall(r"\b(\d{1,2}\.\d{2})\b", seg_txt)]
            if nums:
                section_splits.append(nums[0])

        for seg_cell in reversed(cells[3:-1]):
            seg_txt = seg_cell.get_text(" ", strip=True)
            if not seg_txt:
                continue
            nums = [float(x) for x in re.findall(r"\b(\d{2}\.\d{2})\b", seg_txt)]
            # 第一個介於 19.50 與 33.00 的數值為最後 400m；最後一個介於 9.00 與 16.50 的數值為最後 200m
            candidates_400 = [n for n in nums if 19.50 <= n <= 33.00]
            candidates_200 = [n for n in nums if 9.00 <= n <= 16.50]
            if candidates_400:
                last_400m = candidates_400[0]
                if candidates_200:
                    last_200m = candidates_200[-1]
                break

        if last_400m is None and not running_positions:
            continue

        parsed_entries.append(
            {
                "saddle_no": saddle_no,
                "brand_no": brand_no,
                "horse_name": horse_name,
                "finish_rank": finish_rank,
                "running_position": "-".join(str(p) for p in running_positions) if running_positions else None,
                "section_splits": section_splits,
                "last_400m_sec": last_400m,
                "last_200m_sec": last_200m,
            }
        )

    if not parsed_entries:
        return {}

    # 計算全場最後 400 米與最後 200 米締速排名（1 = 全場最快末段）
    sorted_times = sorted(e["last_400m_sec"] for e in parsed_entries if e["last_400m_sec"] is not None)
    sorted_200 = sorted(e["last_200m_sec"] for e in parsed_entries if e["last_200m_sec"] is not None)
    field_size = len(parsed_entries)
    by_key: dict[str, dict[str, Any]] = {}

    for e in parsed_entries:
        sec_rank = (sorted_times.index(e["last_400m_sec"]) + 1) if e["last_400m_sec"] is not None else None
        sec_200_rank = (
            (sorted_200.index(e["last_200m_sec"]) + 1)
            if e["last_200m_sec"] is not None
            else None
        )
        item = {
            "running_position": e["running_position"],
            "section_splits": e["section_splits"],
            "last_400m_sec": e["last_400m_sec"],
            "last_400m_rank": sec_rank,
            "last_200m_sec": e["last_200m_sec"],
            "last_200m_rank": sec_200_rank,
            "field_size": field_size,
            "finish_rank": e["finish_rank"],
        }
        if e["saddle_no"] is not None:
            by_key[f"saddle:{e['saddle_no']}"] = item
        if e["brand_no"]:
            by_key[e["brand_no"]] = item
        by_key[e["horse_name"]] = item

    return by_key


def fetch_race_sectionals(
    client: HKJCClient,
    race_date_iso: str,
    race_no: int,
) -> dict[str, dict[str, Any]]:
    """抓取指定過往賽事的官方分段時間（30 天本地快取）。"""
    parts = (race_date_iso or "").split("-")
    if len(parts) != 3 or not race_no:
        return {}
    dd_mm_yyyy = f"{parts[2]}/{parts[1]}/{parts[0]}"
    try:
        html = client.fetch_html(
            SECTIONAL_TIME_URL,
            category="sectional",
            params={"racedate": dd_mm_yyyy, "RaceNo": str(race_no)},
        )
        return parse_sectional_html(html)
    except Exception as exc:
        logger.debug("抓取 %s 第 %d 場分段時間失敗：%s", race_date_iso, race_no, exc)
        return {}
