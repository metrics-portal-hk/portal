"""HKJC 排位表解析器：自動偵測當日或未來最近賽馬日、各場次資訊與參賽馬匹。"""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from analyzer.data_sanitizer import infer_race_class, sanitize_going_category
from scraper.config import (
    FAST_GOING_LABELS,
    GOING_CODE_TO_ZH,
    GOING_NORMALIZE_MAP,
    RACECARD_URL,
    SLOW_GOING_LABELS,
    VENUE_CODE_TO_ZH,
    VENUE_ZH_TO_CODE,
)
from scraper.http_client import HKJCClient


def normalize_going(raw_going: Optional[str]) -> tuple[str, str]:
    """將場地狀況標準化為香港繁體中文術語，並回傳 (標準名稱, 'fast'|'slow')。"""
    if not raw_going:
        return "好地", "fast"
    text = raw_going.strip()
    upper = text.upper()
    if upper in GOING_CODE_TO_ZH:
        text = GOING_CODE_TO_ZH[upper]
    normalized = GOING_NORMALIZE_MAP.get(text, text)

    if normalized in SLOW_GOING_LABELS or text in SLOW_GOING_LABELS or upper in SLOW_GOING_LABELS:
        return normalized, "slow"
    if any(k in normalized for k in ("黏", "軟", "重", "濕", "慢", "爛")):
        return normalized, "slow"
    if normalized in FAST_GOING_LABELS or text in FAST_GOING_LABELS or upper in FAST_GOING_LABELS:
        return normalized, "fast"
    return normalized, "fast"


def _parse_int(val: str) -> Optional[int]:
    m = re.search(r"-?\d+", val.replace(",", ""))
    return int(m.group(0)) if m else None


LOCAL_VENUE_CODES = {"ST", "HV"}


def detect_local_raceday_lightweight(client: HKJCClient) -> dict[str, Any]:
    """僅用輕量 HTTP 請求讀取 HKJC 排位表首頁，嚴格偵測最近本地賽馬日（僅限 ST 沙田或 HV 跑馬地，排除海外轉播賽）。"""
    html = client.fetch_html(RACECARD_URL, category="racecard", ttl_sec=0)
    soup = BeautifulSoup(html, "lxml")

    local_dates_venues: list[tuple[str, str, int]] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "racedate=" in href.lower() and "raceno=" in href.lower():
            qs = parse_qs(urlparse(href).query)
            rdate = (qs.get("racedate") or qs.get("RaceDate") or [None])[0]
            rcourse = (qs.get("Racecourse") or qs.get("racecourse") or [None])[0]
            rno_raw = (qs.get("RaceNo") or qs.get("raceno") or [None])[0]
            if rdate and rcourse and rno_raw and rno_raw.isdigit():
                vcode = rcourse.strip().upper()
                if vcode in LOCAL_VENUE_CODES:
                    local_dates_venues.append((rdate.replace("/", "-"), vcode, int(rno_raw)))

    parsed = parse_racecard_html(html)
    info_text = ""
    for div in soup.select("div.f_fs13"):
        txt = div.get_text(" ", strip=True)
        if re.search(r"第\s*\d+\s*場", txt):
            info_text = txt
            break

    # 明確檢查標題是否屬於海外轉播賽（如 S1/S2 或海外賽事字樣）
    is_overseas_only = any(k in info_text for k in ("海外賽事", "越洋轉播", "轉播賽")) and not local_dates_venues

    if local_dates_venues:
        date_str, venue_code, _ = local_dates_venues[0]
        total_races = max(x[2] for x in local_dates_venues)
        return {
            "is_local_meeting": True,
            "date": date_str,
            "venue_code": venue_code,
            "venue_name": VENUE_CODE_TO_ZH.get(venue_code, venue_code),
            "total_races": total_races,
        }

    # 若單一場次頁面未出現多場連結，僅在明確出現「沙田」或「跑馬地」且有排位馬匹時才視為本地賽事
    if (
        not is_overseas_only
        and parsed.get("date")
        and parsed.get("horses")
        and (("沙田" in info_text) or ("跑馬地" in info_text))
        and parsed.get("venue_code") in LOCAL_VENUE_CODES
    ):
        vcode = parsed["venue_code"]
        return {
            "is_local_meeting": True,
            "date": parsed["date"],
            "venue_code": vcode,
            "venue_name": VENUE_CODE_TO_ZH.get(vcode, vcode),
            "total_races": parsed.get("race_no") or 1,
        }

    return {
        "is_local_meeting": False,
        "date": "",
        "venue_code": "",
        "venue_name": "",
        "total_races": 0,
    }


def detect_raceday_and_races(
    client: HKJCClient,
    race_date: Optional[str] = None,
    venue_code: Optional[str] = None,
) -> dict[str, Any]:
    """自動偵測當日或未來最近一個賽馬日，以及該日所有場次連結。"""
    params: dict[str, str] = {}
    if race_date:
        params["racedate"] = race_date.replace("-", "/")
    if venue_code:
        params["Racecourse"] = venue_code.upper()

    html = client.fetch_html(RACECARD_URL, category="racecard", params=params or None)
    soup = BeautifulSoup(html, "lxml")

    # 從場次按鈕連結收集 (racedate, venue_code, race_no)
    race_links: dict[int, dict[str, str]] = {}
    detected_date: Optional[str] = None
    detected_venue: Optional[str] = None

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "racedate=" in href.lower() and "raceno=" in href.lower():
            qs = parse_qs(urlparse(href).query)
            rdate = (qs.get("racedate") or qs.get("RaceDate") or [None])[0]
            rcourse = (qs.get("Racecourse") or qs.get("racecourse") or [None])[0]
            rno_raw = (qs.get("RaceNo") or qs.get("raceno") or [None])[0]
            if rdate and rno_raw and rno_raw.isdigit():
                rno = int(rno_raw)
                norm_date = rdate.replace("/", "-")
                vcode = (rcourse or "ST").upper()
                detected_date = detected_date or norm_date
                detected_venue = detected_venue or vcode
                race_links[rno] = {
                    "racedate": rdate,
                    "Racecourse": vcode,
                    "RaceNo": str(rno),
                }

    # 取得目前頁面的場次編號（目前所在場次通常不是連結，而是圖片或純文字）
    current_race_info = parse_racecard_html(html)
    if current_race_info.get("race_no"):
        cur_no = current_race_info["race_no"]
        if current_race_info.get("date"):
            detected_date = detected_date or current_race_info["date"]
        if current_race_info.get("venue_code"):
            detected_venue = detected_venue or current_race_info["venue_code"]
        if cur_no not in race_links and detected_date:
            race_links[cur_no] = {
                "racedate": detected_date.replace("-", "/"),
                "Racecourse": detected_venue or "ST",
                "RaceNo": str(cur_no),
            }

    total_races = max(race_links.keys()) if race_links else (current_race_info.get("race_no") or 0)
    if total_races > 0 and detected_date:
        for rno in range(1, total_races + 1):
            race_links.setdefault(
                rno,
                {
                    "racedate": detected_date.replace("-", "/"),
                    "Racecourse": detected_venue or "ST",
                    "RaceNo": str(rno),
                },
            )

    return {
        "date": detected_date or current_race_info.get("date") or "",
        "venue_code": detected_venue or current_race_info.get("venue_code") or "ST",
        "venue_name": VENUE_CODE_TO_ZH.get(
            detected_venue or current_race_info.get("venue_code") or "ST",
            current_race_info.get("venue_name") or "沙田",
        ),
        "total_races": total_races,
        "race_params": [race_links[i] for i in sorted(race_links.keys())],
        "initial_race_no": current_race_info.get("race_no"),
        "initial_race_data": current_race_info,
    }


def parse_racecard_html(html: str) -> dict[str, Any]:
    """解析單一場次排位表 HTML，回傳場次中繼資料與馬匹列表。"""
    soup = BeautifulSoup(html, "lxml")

    # 1. 解析場次標題與基本資訊
    race_no: Optional[int] = None
    race_name = ""
    race_date = ""
    venue_name = "沙田"
    venue_code = "ST"
    start_time = ""
    surface = "草地"
    rail_config = ""
    distance_m = 1200
    going = "好地"
    going_category = "fast"
    race_class = "第四班"
    rating_band = ""

    info_text = ""
    for div in soup.select("div.f_fs13"):
        txt = div.get_text(" | ", strip=True)
        if re.search(r"第\s*\d+\s*場", txt):
            info_text = txt
            break

    if not info_text:
        info_text = soup.get_text(" | ", strip=True)

    m_race = re.search(r"第\s*(\d+)\s*場\s*[-－]\s*([^|]+)", info_text)
    if m_race:
        race_no = int(m_race.group(1))
        race_name = m_race.group(2).strip()

    m_date = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", info_text)
    if m_date:
        race_date = f"{int(m_date.group(1)):04d}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"

    for zh, code in VENUE_ZH_TO_CODE.items():
        if zh in info_text:
            venue_name = zh
            venue_code = code
            break

    m_time = re.search(r"(\d{1,2}):(\d{2})", info_text)
    if m_time:
        start_time = f"{int(m_time.group(1)):02d}:{int(m_time.group(2)):02d}"

    if "全天候" in info_text or "泥地" in info_text:
        surface = "全天候"
    else:
        surface = "草地"

    rail_code = ""
    m_rail = re.search(r'["「]([A-Z](?:\+\d)?)["」]\s*賽道', info_text)
    if m_rail:
        rail_code = m_rail.group(1).upper()
        rail_config = f"{rail_code} 跑道"

    m_dist = re.search(r"(\d{3,4})\s*米", info_text)
    if m_dist:
        distance_m = int(m_dist.group(1))

    # 場地狀況（通常緊接於「XXXX米, 好地至黏地」）
    m_going = re.search(r"\d{3,4}\s*米\s*[,，]\s*([^|,\n]+)", info_text)
    if m_going:
        going, going_category = normalize_going(m_going.group(1))

    m_band = re.search(r"評分\s*[:：]\s*([0-9]+-[0-9]+|[0-9]+\+)", info_text)
    if m_band:
        rating_band = m_band.group(1)

    m_cls = re.search(
        r"(第[一二三四五]班|一級賽|二級賽|三級賽|四歲馬經典賽事|條件限制賽|新馬賽|讓賽)",
        info_text,
    )
    if m_cls:
        race_class = m_cls.group(1)

    race_class = infer_race_class(race_class, rating_band, race_name)
    going_category = sanitize_going_category(surface, going, going_category)

    # 2. 解析排位表馬匹列表 (table.starter)
    horses: list[dict[str, Any]] = []
    starter_table = soup.select_one("table.starter")
    if starter_table:
        rows = starter_table.find_all("tr")
        if rows:
            headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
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
                saddle_raw = get_col(cells, "馬匹編號", "馬號")
                saddle_no = _parse_int(saddle_raw)
                if saddle_no is None:
                    continue

                horse_name = get_col(cells, "馬名")
                if not horse_name:
                    continue

                # 擷取 horse_id
                horse_id = ""
                for a in row.find_all("a", href=True):
                    if "horseid=" in a["href"].lower():
                        qs = parse_qs(urlparse(a["href"]).query)
                        horse_id = (qs.get("horseid") or qs.get("HorseId") or [""])[0]
                        break
                brand_no = get_col(cells, "烙號")
                if not horse_id and brand_no:
                    horse_id = brand_no

                # 偵測退出馬
                row_text = row.get_text(" ", strip=True)
                row_classes = " ".join(row.get("class") or []).lower()
                scratched = (
                    "退出" in row_text
                    or "scratch" in row_classes
                    or "withdrawn" in row_classes
                    or bool(row.find("s") or row.find("del"))
                )

                current_rating = _parse_int(get_col(cells, "評分"))
                rating_delta = _parse_int(get_col(cells, "評分+/-"))
                draw = _parse_int(get_col(cells, "檔位"))
                weight_lb = _parse_int(get_col(cells, "負磅"))
                jockey = get_col(cells, "騎師")
                trainer = get_col(cells, "練馬師")
                recent_form_str = get_col(cells, "6次近績")
                gear = get_col(cells, "配備")

                horses.append(
                    {
                        "saddle_no": saddle_no,
                        "horse_id": horse_id,
                        "brand_no": brand_no,
                        "horse_name": horse_name,
                        "draw": draw,
                        "weight_lb": weight_lb,
                        "jockey": jockey,
                        "trainer": trainer,
                        "gear": gear,
                        "recent_form_str": recent_form_str,
                        "scratched": scratched,
                        "current_rating": current_rating,
                        "rating_change": rating_delta,
                    }
                )

    return {
        "race_no": race_no,
        "race_name": race_name,
        "date": race_date,
        "venue_code": venue_code,
        "venue_name": venue_name,
        "start_time": start_time,
        "post_time": start_time,
        "surface": surface,
        "rail_code": rail_code,
        "rail_config": rail_config,
        "distance_m": distance_m,
        "going": going,
        "going_category": going_category,
        "race_class": race_class,
        "rating_band": rating_band,
        "horses": horses,
    }


def fetch_racecard(client: HKJCClient, race_params: dict[str, str]) -> dict[str, Any]:
    """抓取並解析單一場次的排位表。"""
    html = client.fetch_html(RACECARD_URL, category="racecard", params=race_params)
    data = parse_racecard_html(html)
    if not data.get("race_no") and race_params.get("RaceNo"):
        data["race_no"] = int(race_params["RaceNo"])
    if not data.get("date") and race_params.get("racedate"):
        data["date"] = race_params["racedate"].replace("/", "-")
    if race_params.get("Racecourse"):
        vcode = race_params["Racecourse"].upper()
        data["venue_code"] = vcode
        data["venue_name"] = VENUE_CODE_TO_ZH.get(vcode, data.get("venue_name", "沙田"))
    return data
