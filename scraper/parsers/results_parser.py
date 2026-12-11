"""HKJC 已完賽場次賽果與派彩解析器（頭馬、亞軍、季軍、獨贏／位置派彩與開跑最終賠率）。"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from analyzer.data_sanitizer import RE_DEAD_HEAT_RANK
from analyzer.data_validator import (
    extract_result_page_date_venue,
    is_race_eligible_for_results,
    verify_result_horses_match,
)
from scraper.config import LOCAL_RESULTS_URL
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import parse_beaten_lengths

logger = logging.getLogger(__name__)


def _parse_int(raw: str) -> Optional[int]:
    m = re.search(r"\d+", (raw or "").replace(",", ""))
    return int(m.group(0)) if m else None


def _parse_float(raw: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", (raw or "").replace(",", ""))
    return float(m.group(0)) if m else None


def _clean_horse_name(raw: str) -> str:
    """移除馬名尾端烙號，如 '領航多福 (L201)' -> '領航多福'。"""
    return re.sub(r"\s*\([A-Z0-9]+\)\s*$", "", (raw or "").strip())


def parse_local_results_html(
    html: str,
    expected_date: str,
    expected_race_no: int,
    expected_venue: Optional[str] = None,
) -> dict[str, Any]:
    """解析 HKJC localresults 頁面；若該場尚未完賽或日期／馬場／場次不符則回傳 is_finished=False。"""
    empty_result: dict[str, Any] = {
        "is_finished": False,
        "top3": [],
        "runners": {},
        "dividends": {
            "win": [],
            "place": [],
            "quinella": [],
        },
    }
    if not html or "沒有相關資料" in html:
        return empty_result

    # 層級 2 強校驗：排除 <select>/<option>/<nav>/<footer> 後解析真實賽果日期與馬場
    exp_iso = expected_date.replace("/", "-")[:10]
    exp_venue = (expected_venue or "").strip().upper() or None
    actual_date, actual_venue = extract_result_page_date_venue(html)
    if actual_date is None or actual_date != exp_iso:
        logger.warning(
            "[GUARD] Rejected mismatched result page: expected %s %s, got %s %s",
            exp_iso,
            exp_venue or "*",
            actual_date or "None",
            actual_venue or "?",
        )
        return empty_result
    if exp_venue and actual_venue and actual_venue != exp_venue:
        logger.warning(
            "[GUARD] Rejected mismatched result page: expected %s %s, got %s %s",
            exp_iso,
            exp_venue,
            actual_date,
            actual_venue,
        )
        return empty_result

    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["select", "option", "script", "style", "nav", "footer"]):
        tag.decompose()
    page_text = soup.get_text(" ", strip=True)

    if not re.search(rf"第\s*{expected_race_no}\s*場\s*\(\d+\)", page_text):
        return empty_result

    # 1. 解析名次與最終獨贏賠率表
    runners: dict[int, dict[str, Any]] = {}
    top3: list[dict[str, Any]] = []

    result_table = None
    dividend_table = None
    for tbl in soup.find_all("table"):
        first_row = tbl.find("tr")
        if not first_row:
            continue
        first_cells = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in first_row.find_all(["th", "td"])]
        if "名次" in first_cells and "馬號" in first_cells and "獨贏賠率" in first_cells:
            result_table = tbl
        elif first_cells and "派彩" in first_cells[0]:
            dividend_table = tbl

    if result_table is None:
        return empty_result

    rows = result_table.find_all("tr")
    headers = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
    col_idx = {h: i for i, h in enumerate(headers)}

    def get_col(cells: list[Any], *names: str) -> str:
        for n in names:
            idx = col_idx.get(n)
            if idx is not None and idx < len(cells):
                return cells[idx].get_text(" ", strip=True)
        return ""

    for row in rows[1:]:
        cells = row.find_all("td")
        if len(cells) < 8:
            continue
        rank_raw = get_col(cells, "名次")
        m_dh = RE_DEAD_HEAT_RANK.match(rank_raw.strip())
        rank = int(m_dh.group(1)) if m_dh else None
        is_dead_heat = bool(m_dh and "平頭" in rank_raw)
        saddle_no = _parse_int(get_col(cells, "馬號"))
        if saddle_no is None:
            continue

        horse_name = _clean_horse_name(get_col(cells, "馬名"))
        jockey = get_col(cells, "騎師")
        trainer = get_col(cells, "練馬師")
        beaten_raw = get_col(cells, "頭馬距離")
        beaten_lengths = parse_beaten_lengths(beaten_raw, rank)
        finish_time = get_col(cells, "完成時間")
        win_odds = _parse_float(get_col(cells, "獨贏賠率"))

        entry = {
            "rank": rank,
            "rank_text": rank_raw,
            "is_dead_heat": is_dead_heat,
            "saddle_no": saddle_no,
            "horse_name": horse_name,
            "jockey": jockey,
            "trainer": trainer,
            "beaten_lengths": beaten_lengths,
            "finish_time": finish_time if finish_time not in ("-", "---") else None,
            "win_odds": win_odds,
        }
        runners[saddle_no] = entry
        if isinstance(rank, int) and rank <= 3:
            top3.append(entry)

    if not top3:
        return empty_result

    top3.sort(key=lambda x: (x["rank"], x["saddle_no"]))

    # 2. 解析派彩表（正確處理 rowspan：位置／平頭獨贏可能跨多列）
    win_divs: list[dict[str, Any]] = []
    place_divs: list[dict[str, Any]] = []
    quinella_divs: list[dict[str, Any]] = []

    if dividend_table is not None:
        current_pool = ""
        for tr in dividend_table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) < 2:
                continue
            if cells[0] in ("彩池", "派彩"):
                continue

            if len(cells) >= 3:
                current_pool = cells[0].strip()
                combo = cells[1].strip()
                payout = _parse_float(cells[2])
            else:
                # rowspan 延續列：[勝出組合, 派彩]
                combo = cells[0].strip()
                payout = _parse_float(cells[1])

            if payout is None:
                continue

            if current_pool == "獨贏":
                sno = _parse_int(combo)
                win_divs.append({"saddle_no": sno, "combination": combo, "payout_per_10": payout})
            elif current_pool == "位置":
                sno = _parse_int(combo)
                place_divs.append({"saddle_no": sno, "combination": combo, "payout_per_10": payout})
            elif current_pool == "連贏":
                quinella_divs.append({"combination": combo, "payout_per_10": payout})

    return {
        "is_finished": True,
        "top3": top3,
        "runners": runners,
        "dividends": {
            "win": win_divs,
            "place": place_divs,
            "quinella": quinella_divs,
        },
    }


def fetch_race_result(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
    post_time_hkt: str = "",
    expected_horses: Optional[list[dict[str, Any]]] = None,
    now_hkt: Optional[Any] = None,
) -> dict[str, Any]:
    """抓取指定賽馬日與場次的實際賽果與派彩（具 3 層防錯配閘門）；未完賽或錯配則回傳 is_finished=False。"""
    empty_result = {
        "is_finished": False,
        "top3": [],
        "runners": {},
        "dividends": {"win": [], "place": [], "quinella": []},
    }

    # 層級 1：時間閘門（未來日期或未過開跑後 3 分鐘直接跳過）
    eligible, elig_reason = is_race_eligible_for_results(race_date, post_time_hkt, now_hkt=now_hkt)
    if not eligible:
        logger.info("[GUARD] 跳過第 %d 場賽果抓取：%s", race_no, elig_reason)
        return empty_result

    params = {
        "racedate": race_date.replace("-", "/"),
        "Racecourse": venue_code.upper(),
        "RaceNo": str(race_no),
    }
    try:
        html = client.fetch_html(LOCAL_RESULTS_URL, category="results", params=params)
        parsed = parse_local_results_html(
            html,
            expected_date=race_date,
            expected_race_no=race_no,
            expected_venue=venue_code,
        )
        if parsed.get("is_finished") and expected_horses is not None:
            ok_match, mismatches = verify_result_horses_match(expected_horses, parsed)
            if not ok_match:
                logger.warning(
                    "[GUARD] Rejected mismatched horses on %s %s R%d: %s",
                    race_date,
                    venue_code,
                    race_no,
                    "; ".join(mismatches),
                )
                return empty_result
        return parsed
    except Exception as exc:
        logger.warning("抓取第 %d 場賽果失敗：%s", race_no, exc)
        return empty_result
