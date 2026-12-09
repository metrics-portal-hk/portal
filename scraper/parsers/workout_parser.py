"""HKJC 試閘與快跳（晨操）紀錄解析器。"""

from __future__ import annotations

import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from scraper.config import TRACKWORK_URL
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import parse_hkjc_date


def _extract_final_400m(detail: str) -> Optional[float]:
    """從快操字串（如 '33.3 28.1 25.1 (1.26.5)'）提取末段 400 米時間（秒）。"""
    # 移除括號內的總時間與騎師名
    no_parens = re.sub(r"\([^)]*\)", " ", detail)
    nums = [float(x) for x in re.findall(r"\b(\d{2}\.\d)\b", no_parens)]
    if not nums:
        return None
    # 最後一段通常為最後 400 米締速（合理範圍 20.0 - 35.0 秒）
    last_split = nums[-1]
    return last_split if 18.0 <= last_split <= 38.0 else None


def _extract_section_times(detail: str) -> str:
    """提取分段與總時間字串（如 '29.8 25.3 (55.1)'）。"""
    m = re.search(r"((?:\d{1,2}\.\d{1,2}\s+)+\([0-9\.]+\))", detail)
    if m:
        return m.group(1).strip()
    m_alt = re.search(r"((?:\d{1,2}\.\d{1,2}\s*){2,})", detail)
    return m_alt.group(1).strip() if m_alt else ""


def _extract_rider(detail: str) -> str:
    """提取括號內的操練騎師／助手名稱（排除純數字時間括號）。"""
    for token in re.findall(r"\(([^)]+)\)", detail):
        if not re.match(r"^[0-9\.:\s]+$", token):
            return token.strip()
    return "助手"


def _evaluate_gallop_comment(final_400m: Optional[float], detail: str) -> str:
    """依據末段締速與拍跳資訊產生簡明香港賽馬評語。"""
    partner = ""
    parts = re.split(r"\([^)]+\)", detail)
    tail = parts[-1].strip() if parts else ""
    if tail and not re.match(r"^[0-9\.\s]+$", tail):
        partner = f"拍「{tail}」"

    if final_400m is None:
        return f"{partner}快跳完成".strip()
    if final_400m <= 23.0:
        pace_note = "末段急勁，狀態上佳"
    elif final_400m <= 24.5:
        pace_note = "末段增速理想，走勢暢順"
    elif final_400m <= 26.2:
        pace_note = "均速快跳，步姿穩定"
    else:
        pace_note = "輕鬆快跳，保持狀態"
    return f"{partner}{pace_note}" if partner else pace_note


def parse_trackwork_html(
    html: str,
    horse_name: str = "",
    max_trials: int = 3,
    max_gallops: int = 5,
) -> dict[str, list[dict[str, Any]]]:
    """解析 HKJC 馬匹晨操頁面（table.table_bd），分離近期試閘與近期快跳紀錄。"""
    soup = BeautifulSoup(html, "lxml")
    table = soup.select_one("table.table_bd")
    barrier_trials: list[dict[str, Any]] = []
    fast_gallops: list[dict[str, Any]] = []

    if not table:
        return {"barrier_trials": barrier_trials, "fast_gallops": fast_gallops}

    for row in table.find_all("tr")[1:]:
        cells = [c.get_text(" ", strip=True) for c in row.find_all("td")]
        if len(cells) < 4:
            continue

        date_str = parse_hkjc_date(cells[0])
        category = cells[1]
        track = cells[2]
        detail = cells[3]

        if "試閘" in category and len(barrier_trials) < max_trials:
            # 範例: "第1組 (巫顯東) 1200M 手機錶霸 24.1 22.6 23.2 (1.09.95)"
            m_dist = re.search(r"(\d{3,4})\s*[Mm米]", detail)
            distance_m = int(m_dist.group(1)) if m_dist else 1000
            rider = _extract_rider(detail)
            m_total = re.search(r"\(([0-9]+\.[0-9\.]+)\)", detail)
            finish_time = m_total.group(1) if m_total else ""
            final_400m = _extract_final_400m(detail)

            venue = "沙田"
            if "從化" in track:
                venue = "從化"
            elif "跑馬地" in track:
                venue = "跑馬地"
            surface = "草地" if "草" in track else "全天候"

            # 判斷是否勝出該組試閘（HKJC 格式於途程後顯示該組頭馬名）
            won_trial = bool(horse_name and horse_name in detail)
            rank = 1 if won_trial else None
            comment = (
                "試閘率先衝線，走勢吸引"
                if won_trial
                else (
                    f"末段 {final_400m:.1f} 秒，試閘貫注"
                    if final_400m and final_400m <= 23.5
                    else detail
                )
            )

            barrier_trials.append(
                {
                    "date": date_str,
                    "venue": venue,
                    "surface": surface,
                    "distance_m": distance_m,
                    "going": "好地",
                    "rank": rank,
                    "field_size": None,
                    "finish_time": finish_time,
                    "jockey": rider,
                    "comment": comment,
                }
            )

        elif ("快操" in category or "快跳" in category) and len(fast_gallops) < max_gallops:
            section_times = _extract_section_times(detail)
            final_400m = _extract_final_400m(detail)
            rider = _extract_rider(detail)
            comment = _evaluate_gallop_comment(final_400m, detail)

            fast_gallops.append(
                {
                    "date": date_str,
                    "track": track or "沙田全天候",
                    "section_times": section_times or detail,
                    "final_400m_sec": final_400m,
                    "rider": rider,
                    "comment": comment,
                }
            )

        if len(barrier_trials) >= max_trials and len(fast_gallops) >= max_gallops:
            break

    return {
        "barrier_trials": barrier_trials,
        "fast_gallops": fast_gallops,
    }


def fetch_horse_workouts(
    client: HKJCClient,
    horse_id: str,
    horse_name: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """抓取並解析單匹馬的試閘與快跳紀錄。"""
    if not horse_id:
        return {"barrier_trials": [], "fast_gallops": []}
    html = client.fetch_html(
        TRACKWORK_URL,
        category="trackwork",
        params={"horseid": horse_id},
    )
    return parse_trackwork_html(html, horse_name=horse_name)
