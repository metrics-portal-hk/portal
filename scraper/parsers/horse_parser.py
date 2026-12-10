"""HKJC 馬匹資料與過往賽績解析器（評分、上次贏馬評分、沿途走位、完成時間、負馬位）。"""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from scraper.config import HORSE_DETAIL_URL, VENUE_ZH_TO_CODE
from scraper.http_client import HKJCClient
from scraper.parsers.racecard_parser import normalize_going


def parse_beaten_lengths(raw: str, rank: Optional[int]) -> Optional[float]:
    """將香港賽馬「頭馬距離」字串轉換為數值（馬位）。頭馬負於頭馬距離為 0.0。"""
    if rank == 1:
        return 0.0
    if not raw:
        return None
    text = raw.strip()
    if text in ("-", "--", "N/A", ""):
        return None

    special_map = {
        "鼻位": 0.05,
        "短馬頭位": 0.1,
        "短頭": 0.1,
        "馬頭位": 0.2,
        "頭位": 0.2,
        "馬頸位": 0.3,
        "頸位": 0.3,
        "多位": 12.0,
        "遠": 15.0,
    }
    if text in special_map:
        return special_map[text]

    # 處理如 "5-1/4"、"1-1/2"、"3/4"、"2"
    m_mixed = re.match(r"^(\d+)-(\d+)/(\d+)$", text)
    if m_mixed:
        return round(int(m_mixed.group(1)) + int(m_mixed.group(2)) / int(m_mixed.group(3)), 2)

    m_frac = re.match(r"^(\d+)/(\d+)$", text)
    if m_frac:
        return round(int(m_frac.group(1)) / int(m_frac.group(2)), 2)

    m_num = re.match(r"^(\d+(?:\.\d+)?)$", text)
    if m_num:
        return float(m_num.group(1))

    return None


def parse_finish_time_sec(raw: str) -> Optional[float]:
    """將 HKJC 時間字串（如 '1.09.36' 或 '0.56.45' 或 '56.45'）轉為總秒數。"""
    if not raw:
        return None
    text = raw.strip()
    m_full = re.match(r"^(\d+)[\.:](\d{2})\.(\d{2})$", text)
    if m_full:
        mins = int(m_full.group(1))
        secs = int(m_full.group(2))
        hundredths = int(m_full.group(3))
        return round(mins * 60 + secs + hundredths / 100.0, 2)

    m_sec = re.match(r"^(\d{2,3})\.(\d{1,2})$", text)
    if m_sec:
        return round(float(text), 2)

    return None


def parse_hkjc_date(raw: str) -> str:
    """將 DD/MM/YY 或 DD/MM/YYYY 轉為 YYYY-MM-DD。"""
    text = raw.strip()
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$", text)
    if not m:
        return text
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 100:
        year += 2000
    return f"{year:04d}-{month:02d}-{day:02d}"


def normalize_race_class(raw: str) -> str:
    """將賽績表的班次代碼（'1'-'5', 'G1' 等）標準化為香港繁體中文名稱。"""
    text = (raw or "").strip()
    mapping = {
        "1": "第一班",
        "2": "第二班",
        "3": "第三班",
        "4": "第四班",
        "5": "第五班",
        "G1": "一級賽",
        "G2": "二級賽",
        "G3": "三級賽",
        "4YO": "四歲馬",
        "GRIFFIN": "新馬賽",
    }
    return mapping.get(text.upper(), text or "第四班")


def parse_running_positions(raw: str) -> list[int]:
    """解析沿途走位字串（如 '1 1 8' 或 '10 9 7 4'）為整數列表。"""
    if not raw or raw.strip() in ("-", "--"):
        return []
    return [int(x) for x in re.findall(r"\d+", raw)]


def _parse_int(raw: str) -> Optional[int]:
    m = re.search(r"-?\d+", raw.replace(",", ""))
    return int(m.group(0)) if m else None


def _parse_float(raw: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", raw.replace(",", ""))
    return float(m.group(0)) if m else None


def parse_horse_profile_html(html: str) -> dict[str, Any]:
    """解析 HKJC 馬匹資料頁（評分資訊 + 完整過往賽績列表）。"""
    soup = BeautifulSoup(html, "lxml")

    current_rating: Optional[int] = None
    season_start_rating: Optional[int] = None
    sire = ""
    dam = ""
    damsire = ""

    # 解析頂部摘要表（現時評分、季初評分、父系、母系、外祖父）
    for tr in soup.select("table.table_top_right tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
        if len(cells) >= 3:
            label = cells[0]
            val = cells[-1].strip()
            if "現時評分" in label:
                current_rating = _parse_int(val)
            elif "季初評分" in label:
                season_start_rating = _parse_int(val)
            elif label == "父系" or ("父系" in label and "同父系" not in label):
                sire = val
            elif label == "母系" or "母系" in label:
                dam = val
            elif "外祖父" in label:
                damsire = val

    # 解析過往賽績表 (table.bigborder)
    past_runs: list[dict[str, Any]] = []
    perf_table = soup.select_one("table.bigborder")
    if perf_table:
        rows = perf_table.find_all("tr")
        if rows:
            headers = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
            col_idx = {h: i for i, h in enumerate(headers)}

            def get_col(cells: list[Any], *keys: str) -> str:
                for k in keys:
                    idx = col_idx.get(k)
                    if idx is not None and idx < len(cells):
                        return cells[idx].get_text(" ", strip=True)
                return ""

            for row in rows[1:]:
                cells = row.find_all("td")
                if len(cells) < 12:
                    # 跳過馬季分隔列（如 "26/27 馬季"）
                    continue

                rank_raw = get_col(cells, "名次")
                rank = _parse_int(rank_raw) if rank_raw and rank_raw.isdigit() else None
                date_str = parse_hkjc_date(get_col(cells, "日期"))
                venue_track = get_col(cells, "馬場/跑道/賽道")
                venue_name = "沙田"
                venue_code = "ST"
                for zh, code in VENUE_ZH_TO_CODE.items():
                    if zh in venue_track:
                        venue_name = zh
                        venue_code = code
                        break
                surface = "全天候" if ("全天候" in venue_track or "泥" in venue_track) else "草地"

                distance_m = _parse_int(get_col(cells, "途程")) or 1200
                going_raw = get_col(cells, "場地狀況")
                going, going_category = normalize_going(going_raw)
                race_class = normalize_race_class(get_col(cells, "賽事班次"))
                draw = _parse_int(get_col(cells, "檔位"))
                rating = _parse_int(get_col(cells, "評分"))
                trainer = get_col(cells, "練馬師")
                jockey = get_col(cells, "騎師")
                beaten_raw = get_col(cells, "頭馬距離")
                beaten_lengths = parse_beaten_lengths(beaten_raw, rank)
                win_odds = _parse_float(get_col(cells, "獨贏賠率"))
                weight_lb = _parse_int(get_col(cells, "實際負磅"))
                running_positions = parse_running_positions(get_col(cells, "沿途走位"))
                finish_time_sec = parse_finish_time_sec(get_col(cells, "完成時間"))
                gear = get_col(cells, "配備")
                if gear in ("-", "--"):
                    gear = ""

                # 從場次連結擷取精確 RaceNo（供抓取 displaysectionaltime 末段 400 米分段時間）
                run_race_no: Optional[int] = None
                for a in row.find_all("a", href=True):
                    if "localresults" in a["href"].lower() and "raceno=" in a["href"].lower():
                        qs = parse_qs(urlparse(a["href"]).query)
                        rn = (qs.get("RaceNo") or qs.get("raceno") or [""])[0]
                        if rn.isdigit():
                            run_race_no = int(rn)
                        break

                # 估計出馬匹數（香港草地沙田多為 14 匹、跑馬地 12 匹；若名次或走位大於預設則動態上調）
                default_field = 12 if venue_code == "HV" else 14
                max_seen = max(running_positions + ([rank] if rank else [0]))
                field_size = max(default_field, max_seen)

                past_runs.append(
                    {
                        "date": date_str,
                        "race_no": run_race_no,
                        "venue": venue_name,
                        "venue_code": venue_code,
                        "surface": surface,
                        "distance_m": distance_m,
                        "race_class": race_class,
                        "going": going,
                        "going_category": going_category,
                        "rating": rating,
                        "draw": draw,
                        "weight_lb": weight_lb,
                        "rank": rank,
                        "field_size": field_size,
                        "beaten_lengths": beaten_lengths,
                        "running_positions": running_positions,
                        "finish_time_sec": finish_time_sec,
                        "win_odds": win_odds,
                        "jockey": jockey,
                        "trainer": trainer,
                        "gear": gear,
                    }
                )

    # 計算上次贏馬評分
    last_win_rating: Optional[int] = None
    for run in past_runs:
        if run.get("rank") == 1 and run.get("rating") is not None:
            last_win_rating = run["rating"]
            break

    return {
        "current_rating": current_rating,
        "season_start_rating": season_start_rating,
        "last_win_rating": last_win_rating,
        "pedigree": {"sire": sire, "dam": dam, "damsire": damsire},
        "past_runs": past_runs,
    }


def fetch_horse_profile(client: HKJCClient, horse_id: str) -> dict[str, Any]:
    """抓取並解析單匹馬的評分與過往賽績。"""
    if not horse_id:
        return {
            "current_rating": None,
            "season_start_rating": None,
            "last_win_rating": None,
            "pedigree": {"sire": "", "dam": "", "damsire": ""},
            "past_runs": [],
        }
    html = client.fetch_html(
        HORSE_DETAIL_URL,
        category="horse_profile",
        params={"horseid": horse_id},
    )
    return parse_horse_profile_html(html)
