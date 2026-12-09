"""HKJC 跑道標準時間表解析與查詢模組（支援官方基準值與動態更新）。"""

from __future__ import annotations

import logging
import re
from typing import Optional

from bs4 import BeautifulSoup

from scraper.config import DEFAULT_STANDARD_TIMES, STANDARD_TIME_URL
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import parse_finish_time_sec

logger = logging.getLogger(__name__)


class StandardTimeTable:
    """依 (馬場代碼, 跑道類型, 途程, 班次) 查詢官方標準時間（秒）。"""

    def __init__(self, table: Optional[dict[tuple[str, str, int, str], float]] = None) -> None:
        self._table: dict[tuple[str, str, int, str], float] = dict(DEFAULT_STANDARD_TIMES)
        if table:
            self._table.update(table)

    def lookup(
        self,
        venue_code: str,
        surface: str,
        distance_m: int,
        race_class: str,
    ) -> Optional[float]:
        """查找精確標準時間；若該班次無直接紀錄則回退至最接近班次（如第三班／第四班）。"""
        vcode = (venue_code or "ST").upper()
        surf = "全天候" if "全天候" in (surface or "") or "泥" in (surface or "") else "草地"

        # 精確對應
        cls_key = self._normalize_class_key(race_class)
        exact = self._table.get((vcode, surf, distance_m, cls_key))
        if exact is not None:
            return exact

        # 班次回退順序
        for fallback_cls in ("第三班", "第四班", "第二班", "第一班", "第五班"):
            val = self._table.get((vcode, surf, distance_m, fallback_cls))
            if val is not None:
                return val

        # 若無此途程，使用線性插值估計（僅作為極端少見途程之備援）
        same_track = [
            (d, sec)
            for (vc, sf, d, ck), sec in self._table.items()
            if vc == vcode and sf == surf and ck == "第三班"
        ]
        if same_track:
            same_track.sort()
            nearest_d, nearest_sec = min(same_track, key=lambda x: abs(x[0] - distance_m))
            if nearest_d > 0:
                return round(nearest_sec * (distance_m / nearest_d), 2)
        return None

    @staticmethod
    def _normalize_class_key(race_class: str) -> str:
        text = (race_class or "").strip()
        if any(k in text for k in ("一級", "二級", "三級", "第一班", "1")):
            return "第一班"
        if "第二班" in text or text == "2":
            return "第二班"
        if "第三班" in text or "四歲" in text or text == "3":
            return "第三班"
        if "第四班" in text or "新馬" in text or text == "4":
            return "第四班"
        if "第五班" in text or text == "5":
            return "第五班"
        return "第三班"


def fetch_standard_times(client: HKJCClient) -> StandardTimeTable:
    """嘗試從 HKJC 跑道標準時間頁更新標準時間表；失敗時安全回退至內建官方基準表。"""
    parsed: dict[tuple[str, str, int, str], float] = {}
    try:
        html = client.fetch_html(STANDARD_TIME_URL, category="standard_times")
        soup = BeautifulSoup(html, "lxml")

        current_venue = "ST"
        current_surface = "草地"
        for elem in soup.find_all(["h2", "h3", "h4", "p", "table"]):
            if elem.name != "table":
                txt = elem.get_text(" ", strip=True)
                if "跑馬地" in txt:
                    current_venue = "HV"
                    current_surface = "草地"
                elif "沙田" in txt and "全天候" in txt:
                    current_venue = "ST"
                    current_surface = "全天候"
                elif "沙田" in txt and "草地" in txt:
                    current_venue = "ST"
                    current_surface = "草地"
                continue

            rows = elem.find_all("tr")
            if len(rows) < 2:
                continue
            headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
            class_cols: list[tuple[int, str]] = []
            for idx, h in enumerate(headers):
                for cls_label in ("第一班", "第二班", "第三班", "第四班", "第五班"):
                    if cls_label in h:
                        class_cols.append((idx, cls_label))
                        break
            if not class_cols:
                continue

            for r in rows[1:]:
                cells = [c.get_text(" ", strip=True) for c in r.find_all(["th", "td"])]
                if not cells:
                    continue
                m_dist = re.search(r"(\d{3,4})", cells[0])
                if not m_dist:
                    continue
                dist = int(m_dist.group(1))
                for col_i, cls_label in class_cols:
                    if col_i < len(cells):
                        sec = parse_finish_time_sec(cells[col_i])
                        if sec and 50.0 <= sec <= 200.0:
                            parsed[(current_venue, current_surface, dist, cls_label)] = sec
    except Exception as exc:
        logger.warning("抓取官方標準時間頁失敗，將使用內建標準時間基準表：%s", exc)

    return StandardTimeTable(parsed)
