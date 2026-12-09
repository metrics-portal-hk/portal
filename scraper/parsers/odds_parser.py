"""HKJC 即時獨贏賠率抓取器（透過官方 GraphQL 端點，支援安全回退）。"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from scraper.config import ODDS_GRAPHQL_URL
from scraper.http_client import HKJCClient

logger = logging.getLogger(__name__)

WIN_ODDS_QUERY = """
query racing($date: String, $venueCode: String, $oddsTypes: [OddsType], $raceNo: Int) {
  raceMeetings(date: $date, venueCode: $venueCode) {
    pmPools(oddsTypes: $oddsTypes, raceNo: $raceNo) {
      id
      status
      oddsType
      lastUpdateTime
      oddsNodes {
        combString
        hotFavourite
        oddsValue
      }
    }
  }
}
"""


def fetch_race_win_odds(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
) -> tuple[dict[int, float], Optional[str]]:
    """抓取指定賽馬日與場次的即時獨贏賠率。回傳 ({馬號: 獨贏賠率}, 更新時間 ISO)。"""
    payload = {
        "operationName": "racing",
        "variables": {
            "date": race_date.replace("/", "-"),
            "venueCode": venue_code.upper(),
            "raceNo": int(race_no),
            "oddsTypes": ["WIN"],
        },
        "query": WIN_ODDS_QUERY,
    }

    try:
        data: dict[str, Any] = client.post_json(
            ODDS_GRAPHQL_URL,
            payload=payload,
            category="odds",
        )
        meetings = (data.get("data") or {}).get("raceMeetings") or []
        odds_map: dict[int, float] = {}
        updated_at: Optional[str] = None

        for meeting in meetings:
            for pool in meeting.get("pmPools") or []:
                if pool.get("oddsType") != "WIN":
                    continue
                updated_at = pool.get("lastUpdateTime") or datetime.now(timezone.utc).isoformat()
                for node in pool.get("oddsNodes") or []:
                    comb = str(node.get("combString") or "").strip()
                    val_raw = str(node.get("oddsValue") or "").strip()
                    if comb.isdigit():
                        try:
                            val = float(val_raw)
                            if val > 1.0:
                                odds_map[int(comb)] = val
                        except ValueError:
                            continue
        return odds_map, updated_at
    except Exception as exc:
        logger.warning("抓取第 %d 場即時獨贏賠率失敗（可於前端手動輸入）：%s", race_no, exc)
        return {}, None
