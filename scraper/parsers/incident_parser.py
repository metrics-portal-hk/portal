"""HKJC 競賽事件報告解析器（支援 racereportext 各駒上次競賽事件摘要 與 racereportfull 全日賽後事件報告）。"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from scraper.config import RACE_REPORT_EXT_URL, RACE_REPORT_FULL_URL
from scraper.http_client import HKJCClient

logger = logging.getLogger(__name__)


def parse_racereportext_html(html: str) -> dict[str, dict[str, str]]:
    """解析 HKJC「各駒上次競賽事件摘要」頁面，回傳 brand_no / horse_name -> 事件字典。"""
    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    result: dict[str, dict[str, str]] = {}

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header_cells = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        if "馬名" not in header_cells:
            continue

        idx_brand = header_cells.index("烙號") if "烙號" in header_cells else 1
        idx_name = header_cells.index("馬名")
        idx_date = header_cells.index("日期") if "日期" in header_cells else 3
        idx_event = next((i for i, h in enumerate(header_cells) if "事件" in h or "評述" in h), len(header_cells) - 1)

        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= max(idx_name, idx_event):
                continue
            brand = cols[idx_brand].strip().upper() if idx_brand < len(cols) else ""
            name = re.sub(r"\s*\([A-Z]\d{3}\)\s*", "", cols[idx_name]).strip()
            event_txt = cols[idx_event].strip()
            date_raw = cols[idx_date].strip() if idx_date < len(cols) else ""
            if not name or not event_txt or event_txt in ("-", "--"):
                continue

            item = {
                "brand_no": brand,
                "horse_name": name,
                "date": date_raw,
                "incident_text": event_txt,
            }
            if brand:
                result[brand] = item
            result[name] = item

    return result


def parse_racereportfull_html(html: str) -> dict[str, dict[str, str]]:
    """解析 HKJC「競賽事件報告（全日完整版）」頁面，回傳 brand_no / horse_name -> 事件字典。"""
    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    result: dict[str, dict[str, str]] = {}

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header_cells = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        if "競賽事件" not in header_cells or "馬名" not in header_cells:
            continue

        idx_name = header_cells.index("馬名")
        idx_event = header_cells.index("競賽事件")

        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= max(idx_name, idx_event):
                continue
            name_cell = cols[idx_name]
            m_brand = re.search(r"\(([A-Z]\d{3})\)", name_cell)
            brand = m_brand.group(1).upper() if m_brand else ""
            name = re.sub(r"\s*\([A-Z]\d{3}\)\s*", "", name_cell).strip()
            event_txt = cols[idx_event].strip()
            if not name or not event_txt or event_txt in ("-", "--"):
                continue

            item = {
                "brand_no": brand,
                "horse_name": name,
                "incident_text": event_txt,
            }
            if brand:
                result[brand] = item
            result[name] = item

    return result


def fetch_race_last_incidents(client: HKJCClient, race_no: int) -> dict[str, dict[str, str]]:
    """抓取本賽馬日指定場次各駒上次競賽事件摘要（若無資料或失敗安全回傳空字典）。"""
    try:
        html = client.fetch_html(
            RACE_REPORT_EXT_URL,
            category="incident_ext",
            params={"RaceNo": str(race_no)},
        )
        return parse_racereportext_html(html)
    except Exception as exc:
        logger.debug("抓取第 %d 場各駒上次競賽事件摘要失敗（已略過）：%s", race_no, exc)
        return {}


def fetch_raceday_full_incidents(client: HKJCClient, date_iso: str) -> dict[str, dict[str, str]]:
    """抓取指定過往賽馬日全日競賽事件報告（30 天本地快取，若無資料安全回傳空字典）。"""
    if not date_iso or len(date_iso) < 10:
        return {}
    date_slash = date_iso[:10].replace("-", "/")
    try:
        html = client.fetch_html(
            RACE_REPORT_FULL_URL,
            category="incident_full",
            params={"Date": date_slash},
        )
        return parse_racereportfull_html(html)
    except Exception as exc:
        logger.debug("抓取 %s 全日競賽事件報告失敗（已略過）：%s", date_iso, exc)
        return {}
