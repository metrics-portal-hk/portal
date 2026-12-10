"""HKJC 即時獨贏（WIN）與位置（PLA）賠率及彩池總額抓取器。

策略：
1. 優先透過 bet.hkjc.com 背後之官方 GraphQL API（info.cld.hkjc.com/graphql/base/ 與 base-get/）直接抓取
   WIN、PLA 即時賠率與彩池總額，速度快且穩定。
2. 若 GraphQL API 受限或回傳空值，自動切換以 Playwright 開啟
   https://bet.hkjc.com/ch/racing/wp/{YYYY-MM-DD}/{VENUE}/{RACE_NO} 攔截即時回應／擷取 DOM。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from scraper.config import (
    BET_WP_URL_TEMPLATE,
    DEFAULT_HEADERS,
    ODDS_GRAPHQL_GET_URL,
    ODDS_GRAPHQL_URL,
    REQUEST_TIMEOUT_SEC,
)
from scraper.http_client import HKJCClient

logger = logging.getLogger(__name__)

# HKJC bet.hkjc.com 官方白名單 GraphQL 查詢（獨贏 + 位置即時賠率）
PM_POOL_QUERY = (
    "query sp4e_racing_pmPool($date:String$venueCode:String$oddsTypes:[OddsType]$raceNo:Int)"
    "{raceMeetings(date:$date venueCode:$venueCode)"
    "{pmPools(oddsTypes:$oddsTypes raceNo:$raceNo)"
    "{id status sellStatus oddsType lastUpdateTime oddsLastUpdateTime guarantee minTicketCost "
    "name_en name_ch leg{number races}cWinSelections{composite name_ch name_en starters}"
    "oddsNodes{combString oddsValue hotFavourite oddsDropValue bankerOdds{combString oddsValue}}}}}"
)

# HKJC bet.hkjc.com 官方白名單 GraphQL 查詢（各彩池投注總額與全日總額）
POOL_INV_QUERY = (
    "query racing($date:String$venueCode:String$oddsTypes:[OddsType]$raceNo:Int)"
    "{raceMeetings(date:$date venueCode:$venueCode)"
    "{totalInvestment poolInvs:pmPools(oddsTypes:$oddsTypes raceNo:$raceNo)"
    "{id leg{number races}status sellStatus oddsType investment mergedPoolId lastUpdateTime}}}"
)

ALL_INV_ODDS_TYPES = [
    "WIN", "PLA", "QIN", "QPL", "CWA", "CWB", "CWC", "IWN",
    "FCT", "TCE", "TRI", "FF", "QTT", "DBL", "TBL", "DT", "TT", "SixUP",
]


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def _parse_int(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if s.isdigit():
        return int(s)
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else None


def _compute_pair_pool_metrics(pair_odds: dict[tuple[int, int], float]) -> dict[int, dict[str, Any]]:
    """從 QIN（連贏）或 QPL（位置Q）組合賠率矩陣，計算每匹馬的隱含彩池熱度與進入最熱前 10 配搭次數。"""
    if not pair_odds:
        return {}
    inv_by_horse: dict[int, float] = {}
    total_inv = 0.0
    for (a, b), odds_val in pair_odds.items():
        if odds_val <= 1.0:
            continue
        inv = 1.0 / odds_val
        inv_by_horse[a] = inv_by_horse.get(a, 0.0) + inv
        inv_by_horse[b] = inv_by_horse.get(b, 0.0) + inv
        total_inv += inv

    if total_inv <= 0:
        return {}

    # 選出賠率最低（最熱）之前 10 組配搭
    top10_pairs = sorted(pair_odds.items(), key=lambda kv: kv[1])[:10]
    top10_counts: dict[int, int] = {}
    for (a, b), _ in top10_pairs:
        top10_counts[a] = top10_counts.get(a, 0) + 1
        top10_counts[b] = top10_counts.get(b, 0) + 1

    # 標準化：每對包含 2 匹馬，總和除以 (2 * total_inv) 得到相對單匹份額（與獨贏勝率同尺度可比）
    metrics: dict[int, dict[str, Any]] = {}
    for saddle, h_inv in inv_by_horse.items():
        share = h_inv / (2.0 * total_inv)
        metrics[saddle] = {
            "implied_share": round(share, 4),
            "top10_count": top10_counts.get(saddle, 0),
        }
    return metrics


def _parse_pm_pools_payload(data: dict[str, Any]) -> dict[str, Any]:
    """從 sp4e_racing_pmPool 回應解析 WIN / PLA / QIN / QPL 賠率、官方落飛指標、大熱標記與多彩池熱度。"""
    win_odds: dict[int, float] = {}
    place_odds: dict[int, float] = {}
    win_odds_drop: dict[int, float] = {}
    qin_pairs: dict[tuple[int, int], float] = {}
    qpl_pairs: dict[tuple[int, int], float] = {}
    hot_favourites: set[int] = set()
    odds_updated_at: Optional[str] = None

    meetings = (data.get("data") or {}).get("raceMeetings") or []
    for meeting in meetings:
        for pool in meeting.get("pmPools") or []:
            otype = pool.get("oddsType")
            if otype not in ("WIN", "PLA", "QIN", "QPL"):
                continue
            ts = pool.get("oddsLastUpdateTime") or pool.get("lastUpdateTime")
            if ts and (not odds_updated_at or str(ts) > str(odds_updated_at)):
                odds_updated_at = str(ts)

            for node in pool.get("oddsNodes") or []:
                comb = str(node.get("combString") or "").strip()
                val = _parse_float(node.get("oddsValue"))
                if val is None or val <= 1.0:
                    continue

                if otype in ("WIN", "PLA"):
                    if not comb.isdigit():
                        continue
                    saddle = int(comb)
                    if otype == "WIN":
                        win_odds[saddle] = val
                        drop_val = _parse_float(node.get("oddsDropValue"))
                        if drop_val is not None:
                            win_odds_drop[saddle] = round(drop_val, 2)
                        if node.get("hotFavourite"):
                            hot_favourites.add(saddle)
                    else:
                        place_odds[saddle] = val
                elif otype in ("QIN", "QPL"):
                    parts = [int(x) for x in re.findall(r"\d+", comb)]
                    if len(parts) == 2 and parts[0] != parts[1]:
                        pair_key = (min(parts[0], parts[1]), max(parts[0], parts[1]))
                        if otype == "QIN":
                            qin_pairs[pair_key] = val
                        else:
                            qpl_pairs[pair_key] = val

    qin_metrics = _compute_pair_pool_metrics(qin_pairs)
    qpl_metrics = _compute_pair_pool_metrics(qpl_pairs)

    return {
        "win_odds": win_odds,
        "place_odds": place_odds,
        "win_odds_drop": win_odds_drop,
        "qin_metrics": qin_metrics,
        "qpl_metrics": qpl_metrics,
        "has_multipool": bool(qin_metrics or qpl_metrics),
        "hot_favourites": sorted(hot_favourites),
        "odds_updated_at": odds_updated_at,
    }


def _parse_pool_inv_payload(data: dict[str, Any]) -> dict[str, Optional[int]]:
    """從 poolInvs 回應解析該場獨贏、位置彩池總額及全日總投注額。"""
    win_inv: Optional[int] = None
    place_inv: Optional[int] = None
    meeting_total: Optional[int] = None

    meetings = (data.get("data") or {}).get("raceMeetings") or []
    for meeting in meetings:
        if meeting.get("totalInvestment") is not None:
            meeting_total = _parse_int(meeting.get("totalInvestment"))
        for pool in meeting.get("poolInvs") or []:
            otype = pool.get("oddsType")
            inv = _parse_int(pool.get("investment"))
            if otype == "WIN" and inv is not None:
                win_inv = inv
            elif otype == "PLA" and inv is not None:
                place_inv = inv

    return {
        "win_pool_investment": win_inv,
        "place_pool_investment": place_inv,
        "meeting_total_investment": meeting_total,
    }


def _fetch_via_graphql(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
    include_pool_investment: bool = True,
) -> Optional[dict[str, Any]]:
    """優先透過 info.cld.hkjc.com GraphQL API 直接抓取 WIN/PLA 賠率與彩池總額。"""
    norm_date = race_date.replace("/", "-")
    vcode = venue_code.upper()
    rno = int(race_no)

    pm_vars = {
        "date": norm_date,
        "venueCode": vcode,
        "raceNo": rno,
        "oddsTypes": ["WIN", "PLA", "QIN", "QPL"],
    }

    # 先嘗試官方 POST 端點（base/），若遇到限制則改試 GET 端點（base-get/）
    pm_data: Optional[dict[str, Any]] = None
    try:
        res = client.post_json(
            ODDS_GRAPHQL_URL,
            payload={
                "operationName": "sp4e_racing_pmPool",
                "variables": pm_vars,
                "query": PM_POOL_QUERY,
            },
            category="odds",
        )
        if not res.get("errors"):
            pm_data = res
    except Exception as exc:
        logger.debug("GraphQL POST base/ 失敗，嘗試 base-get/：%s", exc)

    if pm_data is None:
        try:
            res = client.get_json(
                ODDS_GRAPHQL_GET_URL,
                params={
                    "query": PM_POOL_QUERY,
                    "operationName": "sp4e_racing_pmPool",
                    "variables": json.dumps(pm_vars, separators=(",", ":")),
                },
                category="odds",
            )
            if not res.get("errors"):
                pm_data = res
        except Exception as exc:
            logger.warning("GraphQL GET base-get/ 抓取第 %d 場賠率失敗：%s", rno, exc)

    if pm_data is None:
        return None

    parsed = _parse_pm_pools_payload(pm_data)
    if not parsed["win_odds"] and not parsed["place_odds"]:
        return None

    inv_info: dict[str, Optional[int]] = {
        "win_pool_investment": None,
        "place_pool_investment": None,
        "meeting_total_investment": None,
    }
    if include_pool_investment:
        inv_vars = {
            "date": norm_date,
            "venueCode": vcode,
            "raceNo": rno,
            "oddsTypes": ALL_INV_ODDS_TYPES,
        }
        try:
            inv_res = client.post_json(
                ODDS_GRAPHQL_URL,
                payload={
                    "operationName": "racing",
                    "variables": inv_vars,
                    "query": POOL_INV_QUERY,
                },
                category="odds",
            )
            if not inv_res.get("errors"):
                inv_info = _parse_pool_inv_payload(inv_res)
        except Exception as exc:
            logger.debug("抓取第 %d 場彩池總額失敗（非致命）：%s", rno, exc)

    return {
        **parsed,
        **inv_info,
        "odds_updated_at": parsed["odds_updated_at"] or datetime.now(timezone.utc).isoformat(),
        "source": "graphql",
    }


def _fetch_via_playwright(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
) -> dict[str, Any]:
    """備援引擎：以 Playwright 開啟 bet.hkjc.com/ch/racing/wp/{date}/{venue}/{race_no} 擷取即時賠率與彩池。"""
    from playwright.sync_api import sync_playwright

    norm_date = race_date.replace("/", "-")
    vcode = venue_code.upper()
    url = BET_WP_URL_TEMPLATE.format(date=norm_date, venue=vcode, race_no=int(race_no))

    logger.info("GraphQL API 受限，切換 Playwright 開啟即時賠率頁：%s", url)
    client._throttle()

    captured_pm: list[dict[str, Any]] = []
    captured_inv: list[dict[str, Any]] = []

    if client._pw is None:
        client._pw = sync_playwright().start()
        client._browser = client._pw.chromium.launch(headless=True)

    context = client._browser.new_context(
        user_agent=DEFAULT_HEADERS["User-Agent"],
        locale="zh-HK",
    )
    page = context.new_page()

    def on_response(resp: Any) -> None:
        if "info.cld.hkjc.com/graphql" not in resp.url:
            return
        try:
            body = resp.json()
        except Exception:
            return
        meetings = (body.get("data") or {}).get("raceMeetings") or []
        for m in meetings:
            if m.get("pmPools"):
                captured_pm.append(body)
            if m.get("poolInvs"):
                captured_inv.append(body)

    page.on("response", on_response)
    try:
        page.goto(url, wait_until="networkidle", timeout=int(REQUEST_TIMEOUT_SEC * 1000))
        page.wait_for_timeout(1200)
    finally:
        context.close()

    merged: dict[str, Any] = {
        "win_odds": {},
        "place_odds": {},
        "win_odds_drop": {},
        "hot_favourites": [],
        "win_pool_investment": None,
        "place_pool_investment": None,
        "meeting_total_investment": None,
        "odds_updated_at": None,
        "source": "playwright",
    }

    for payload in captured_pm:
        p = _parse_pm_pools_payload(payload)
        merged["win_odds"].update(p["win_odds"])
        merged["place_odds"].update(p["place_odds"])
        merged["win_odds_drop"].update(p.get("win_odds_drop") or {})
        if p["hot_favourites"]:
            merged["hot_favourites"] = p["hot_favourites"]
        if p["odds_updated_at"]:
            merged["odds_updated_at"] = p["odds_updated_at"]

    for payload in captured_inv:
        inv = _parse_pool_inv_payload(payload)
        for k, v in inv.items():
            if v is not None:
                merged[k] = v

    if not merged["odds_updated_at"] and (merged["win_odds"] or merged["place_odds"]):
        merged["odds_updated_at"] = datetime.now(timezone.utc).isoformat()

    return merged


def fetch_race_wp_odds(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
    include_pool_investment: bool = True,
    allow_playwright_fallback: bool = True,
) -> dict[str, Any]:
    """抓取指定場次的即時獨贏（WIN）與位置（PLA）賠率及彩池總額。"""
    result = _fetch_via_graphql(
        client,
        race_date=race_date,
        venue_code=venue_code,
        race_no=race_no,
        include_pool_investment=include_pool_investment,
    )
    if result is not None:
        return result

    if allow_playwright_fallback:
        try:
            return _fetch_via_playwright(client, race_date, venue_code, race_no)
        except Exception as exc:
            logger.warning("Playwright 備援抓取第 %d 場賠率亦失敗：%s", race_no, exc)

    return {
        "win_odds": {},
        "place_odds": {},
        "win_odds_drop": {},
        "hot_favourites": [],
        "win_pool_investment": None,
        "place_pool_investment": None,
        "meeting_total_investment": None,
        "odds_updated_at": None,
        "source": "none",
    }


def fetch_race_win_odds(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_no: int,
) -> tuple[dict[int, float], Optional[str]]:
    """向後相容介面：回傳 ({馬號: 獨贏賠率}, 更新時間 ISO)。"""
    res = fetch_race_wp_odds(client, race_date, venue_code, race_no, include_pool_investment=False)
    return res["win_odds"], res["odds_updated_at"]
