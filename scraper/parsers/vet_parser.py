"""HKJC 傷患／獸醫紀錄與喘鳴症解析器，並維護 7 天靜態馬匹檔案快取（data/horse_cache/）。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

from scraper.config import HORSE_CACHE_DIR, VET_RECORD_HORSE_URL, VET_RECORD_RACE_URL
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import parse_hkjc_date

logger = logging.getLogger(__name__)

ROARER_KEYWORDS = ("喘鳴", "喉部", "聲帶", "呼吸雜音", "roarer", "laryngeal", "epiglottic", "wind")


def parse_ovehorse_html(html: str) -> list[dict[str, str]]:
    """解析單匹馬的 HKJC 傷患紀錄頁面（ovehorse?horseid=...），回傳日期與詳情列表。"""
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    records: list[dict[str, str]] = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        if "詳情" not in headers or "日期" not in headers:
            continue

        idx_date = headers.index("日期")
        idx_detail = headers.index("詳情")
        idx_pass = headers.index("通過日期") if "通過日期" in headers else -1

        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= max(idx_date, idx_detail):
                continue
            dt_raw = cols[idx_date].strip()
            detail = cols[idx_detail].strip()
            passed_raw = cols[idx_pass].strip() if 0 <= idx_pass < len(cols) else ""
            if not detail or detail in ("-", "--", "沒有紀錄"):
                continue
            records.append(
                {
                    "date": parse_hkjc_date(dt_raw) if dt_raw else "",
                    "detail": detail,
                    "passed_date": parse_hkjc_date(passed_raw) if passed_raw and passed_raw not in ("-", "--") else "",
                }
            )
        if records:
            break

    records.sort(key=lambda x: x.get("date") or "", reverse=True)
    return records


def parse_veterinaryrecord_html(html: str) -> dict[str, list[dict[str, str]]]:
    """解析單場次 HKJC 傷患紀錄總表（veterinaryrecord?RaceNo=...），回傳 horse_name -> 傷患紀錄列表。"""
    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    by_name: dict[str, list[dict[str, str]]] = {}

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        if "馬名" not in headers or "詳情" not in headers:
            continue

        idx_name = headers.index("馬名")
        idx_date = headers.index("日期") if "日期" in headers else 2
        idx_detail = headers.index("詳情")
        idx_pass = headers.index("通過日期") if "通過日期" in headers else -1

        current_name = ""
        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= idx_detail:
                continue
            raw_name = cols[idx_name].strip() if idx_name < len(cols) else ""
            if raw_name:
                current_name = re.sub(r"\s*\([A-Z]\d{3}\)\s*", "", raw_name).strip()
            if not current_name:
                continue

            dt_raw = cols[idx_date].strip() if idx_date < len(cols) else ""
            detail = cols[idx_detail].strip()
            passed_raw = cols[idx_pass].strip() if 0 <= idx_pass < len(cols) else ""
            if not detail or detail in ("-", "--"):
                continue

            by_name.setdefault(current_name, []).append(
                {
                    "date": parse_hkjc_date(dt_raw) if dt_raw else "",
                    "detail": detail,
                    "passed_date": parse_hkjc_date(passed_raw) if passed_raw and passed_raw not in ("-", "--") else "",
                }
            )
        if by_name:
            break

    for recs in by_name.values():
        recs.sort(key=lambda x: x.get("date") or "", reverse=True)
    return by_name


def fetch_race_vet_records(client: HKJCClient, race_no: int) -> dict[str, list[dict[str, str]]]:
    """一次抓取指定場次全場馬匹的公開傷患／獸醫紀錄（失敗時安全回傳空字典）。"""
    try:
        html = client.fetch_html(
            VET_RECORD_RACE_URL,
            category="vet",
            params={"RaceNo": str(race_no)},
        )
        return parse_veterinaryrecord_html(html)
    except Exception as exc:
        logger.debug("抓取第 %d 場傷患紀錄失敗（已安全略過）：%s", race_no, exc)
        return {}


def fetch_horse_vet_records(client: HKJCClient, horse_id: str) -> list[dict[str, str]]:
    """抓取單匹馬完整傷患／獸醫紀錄（失敗時安全回傳空列表）。"""
    if not horse_id:
        return []
    try:
        html = client.fetch_html(
            VET_RECORD_HORSE_URL,
            category="vet",
            params={"horseid": horse_id},
        )
        return parse_ovehorse_html(html)
    except Exception as exc:
        logger.debug("抓取馬匹 %s 傷患紀錄失敗（已安全略過）：%s", horse_id, exc)
        return []


def read_horse_static_cache(
    horse_id: str,
    cache_dir: Path = HORSE_CACHE_DIR,
    ttl_days: int = 7,
) -> Optional[dict[str, Any]]:
    """讀取 data/horse_cache/{horse_id}.json；若 7 天內有效則直接命中，避免重複爬取。"""
    if not horse_id:
        return None
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", horse_id)
    fpath = cache_dir / f"{safe_id}.json"
    if not fpath.exists():
        return None
    try:
        payload = json.loads(fpath.read_text(encoding="utf-8"))
        ts = payload.get("cached_at")
        if ts:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - dt <= timedelta(days=ttl_days):
                return payload
    except Exception:
        return None
    return None


def write_horse_static_cache(
    horse_id: str,
    horse_name: str,
    pedigree: dict[str, str],
    vet_records: list[dict[str, str]],
    cache_dir: Path = HORSE_CACHE_DIR,
) -> dict[str, Any]:
    """寫入靜態馬匹血統與傷患快取檔 data/horse_cache/{horse_id}.json。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", horse_id)
    is_roarer = any(
        any(kw in (r.get("detail") or "").lower() for kw in ROARER_KEYWORDS)
        for r in (vet_records or [])
    )
    payload = {
        "horse_id": horse_id,
        "horse_name": horse_name,
        "cached_at": datetime.now(timezone.utc).isoformat(),
        "pedigree": {
            "sire": (pedigree or {}).get("sire") or "",
            "dam": (pedigree or {}).get("dam") or "",
            "damsire": (pedigree or {}).get("damsire") or "",
        },
        "is_roarer": is_roarer,
        "vet_records": vet_records or [],
    }
    (cache_dir / f"{safe_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload
