"""獨立持續數據歸檔系統：賽前排位 ＋ T-5 全盤口高頻軌跡（WIN/PLA/QIN/QPL）＋ 賽後 T+24h 完整對賬。

設計與隔離規範：
- 嚴格獨立於網站前端（index.html、web/）與現有線上爬蟲工作流，絕不修改網頁或覆蓋 data/history/。
- 所有歸檔數據以 gzip 壓縮格式（.json.gz）儲存於 data/live_archive/{season}/{date}_{venue}.json.gz。
- 共用 scraper/ 與 analyzer/ 之合規節流（1.5–3.0s 延遲）、GraphQL 查詢與 Data Sanitizer 4 條清洗硬規則。

使用方式：
    py scripts/live_data_archiver.py --mode pre_race [--date YYYY-MM-DD] [--venue ST|HV] [--dry-run]
    py scripts/live_data_archiver.py --mode live_window [--max-minutes 13] [--dry-run]
    py scripts/live_data_archiver.py --mode post_race [--date YYYY-MM-DD] [--venue ST|HV]
    py scripts/live_data_archiver.py --mode local_daemon [--date YYYY-MM-DD] [--venue ST|HV]
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import math
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.data_sanitizer import (
    infer_race_class,
    is_valid_sectional,
    rescue_dead_heat_rank,
    sanitize_going_category,
    sanitize_race_data,
)
from analyzer.data_validator import (
    extract_result_page_date_venue,
    is_race_eligible_for_results,
    validate_and_heal_archive_doc,
    verify_result_horses_match,
)
from analyzer.linear_f_engine import apply_linear_f_and_tags_to_raceday
from scraper.analytics.connections_analyzer import analyze_connections, analyze_rail_and_layoff, build_jockey_trainer_stats
from scraper.analytics.feature_scorer import compute_race_model_features
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, evaluate_horse_pace_fit, forecast_race_pace
from scraper.analytics.race_changes_analyzer import analyze_class_and_distance_changes, analyze_gear_changes
from scraper.analytics.running_sectional_analyzer import analyze_running_sectional_profile
from scraper.analytics.vet_pedigree_analyzer import analyze_vet_and_pedigree
from scraper.config import (
    BARRIER_TRIAL_URL,
    DATA_DIR,
    HISTORY_DIR,
    LOCAL_RESULTS_URL,
    ODDS_GRAPHQL_GET_URL,
    ODDS_GRAPHQL_URL,
    RACECARD_URL,
    RACE_REPORT_FULL_URL,
    VENUE_CODE_TO_ZH,
)
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import fetch_horse_profile, parse_beaten_lengths, parse_hkjc_date, parse_running_positions
from scraper.parsers.incident_parser import parse_racereportfull_html
from scraper.parsers.odds_parser import ALL_INV_ODDS_TYPES, PM_POOL_QUERY, POOL_INV_QUERY
from scraper.parsers.racecard_parser import (
    detect_local_raceday_lightweight,
    detect_raceday_and_races,
    normalize_going,
    parse_racecard_html,
)
from scraper.parsers.sectional_parser import fetch_race_sectionals
from scraper.parsers.standard_time_parser import fetch_standard_times
from scraper.parsers.vet_parser import fetch_race_vet_records, read_horse_static_cache, write_horse_static_cache
from scraper.parsers.workout_parser import fetch_horse_workouts

HK_TZ = timezone(timedelta(hours=8))
LIVE_ARCHIVE_DIR = DATA_DIR / "live_archive"
ARCHIVE_INDEX_PATH = LIVE_ARCHIVE_DIR / "archive_index.json"
FIXTURES_PATH = LIVE_ARCHIVE_DIR / "fixtures_2026_27.json"
FIXTURE_URL = "https://racing.hkjc.com/racing/information/Chinese/Racing/Fixture.aspx"
STERN_GAMMA = 0.81

WEEKDAY_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]

HOLIDAY_FALLBACK_2027: dict[str, dict[str, str]] = {
    "2027-01-01": {
        "venue_code": "ST",
        "meeting_type": "日賽",
        "note": "元旦賽馬日（法定假期）",
    },
    "2027-02-08": {
        "venue_code": "ST",
        "meeting_type": "日賽",
        "note": "農曆年初三賀歲賽馬日（法定假期）",
    },
    "2027-03-29": {
        "venue_code": "ST",
        "meeting_type": "日賽",
        "note": "復活節星期一（假期保底備援）",
    },
    "2027-04-05": {
        "venue_code": "ST",
        "meeting_type": "日賽",
        "note": "清明節（假期保底備援）",
    },
    "2027-07-01": {
        "venue_code": "ST",
        "meeting_type": "黃昏賽",
        "note": "香港回歸紀念日／七一賽馬日（法定假期）",
    },
}

OFFICIAL_SPECIAL_NOTES: dict[str, str] = {
    "2026-12-29": "除夕前夕特別調動夜賽",
    "2027-02-11": "農曆新年後週四調動夜賽",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("live_archiver")


# =====================================================================
# 1. 馬季計算、Gzip 壓縮讀寫與歸檔索引
# =====================================================================

def compute_hk_season(date_iso: str) -> str:
    """依香港賽馬會跨年馬季規則（9月開鑼至翌年7月）計算馬季字串，例如 '2026-12-09' -> '2026-27'。"""
    dt = date.fromisoformat(date_iso[:10])
    start_year = dt.year if dt.month >= 9 else dt.year - 1
    return f"{start_year}-{str(start_year + 1)[-2:]}"


def archive_path_for(date_iso: str, venue_code: str) -> Path:
    season = compute_hk_season(date_iso)
    return LIVE_ARCHIVE_DIR / season / f"{date_iso}_{venue_code.upper()}.json.gz"


def load_archive_gz(path: Path) -> dict[str, Any]:
    raw = gzip.decompress(path.read_bytes()).decode("utf-8")
    return json.loads(raw)


def save_archive_gz(path: Path, payload: dict[str, Any]) -> int:
    if isinstance(payload, dict) and "races" in payload and "meta" in payload:
        validate_and_heal_archive_doc(payload, verbose=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(serialized, compresslevel=6)
    path.write_bytes(compressed)
    return len(compressed)


def now_hkt() -> datetime:
    return datetime.now(HK_TZ)


def now_hkt_iso() -> str:
    return now_hkt().isoformat(timespec="seconds")


def parse_hkt_post_dt(date_iso: str, post_time_str: str) -> Optional[datetime]:
    if not date_iso or not post_time_str:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(post_time_str))
    if not m:
        return None
    d = date.fromisoformat(date_iso[:10])
    return datetime(d.year, d.month, d.day, int(m.group(1)), int(m.group(2)), tzinfo=HK_TZ)


def rebuild_archive_index() -> dict[str, Any]:
    """掃描 data/live_archive/{season}/*.json.gz 並建立輕量索引 data/live_archive/archive_index.json。"""
    LIVE_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    for gz_path in sorted(LIVE_ARCHIVE_DIR.glob("*/*.json.gz")):
        try:
            doc = load_archive_gz(gz_path)
        except Exception as exc:
            logger.warning("讀取歸檔 %s 失敗：%s", gz_path, exc)
            continue
        meta = doc.get("meta") or {}
        races = doc.get("races") or {}
        total_snaps = 0
        t5_races = 0
        reconciled_races = 0
        for r_obj in races.values():
            snaps = r_obj.get("odds_snapshots") or []
            total_snaps += len(snaps)
            if any(
                isinstance(s.get("mins_to_post"), (int, float))
                and -2.0 <= float(s["mins_to_post"]) <= 6.0
                for s in snaps
            ):
                t5_races += 1
            if r_obj.get("post_race_result"):
                reconciled_races += 1

        rel_file = gz_path.relative_to(LIVE_ARCHIVE_DIR).as_posix()
        entries.append(
            {
                "date": meta.get("date") or "",
                "venue_code": meta.get("venue_code") or "",
                "season": meta.get("season") or gz_path.parent.name,
                "file": rel_file,
                "size_kb": round(gz_path.stat().st_size / 1024.0, 2),
                "total_races": len(races),
                "total_snapshots": total_snaps,
                "t5_covered_races": t5_races,
                "reconciled_races": reconciled_races,
                "pre_race_archived": bool((meta.get("archived_modes") or {}).get("pre_race")),
                "post_race_reconciled": bool((meta.get("archived_modes") or {}).get("post_race_reconciled")),
                "last_updated_hkt": meta.get("last_updated_hkt") or "",
            }
        )

    entries.sort(key=lambda x: (x["date"], x["venue_code"]), reverse=True)
    index_payload = {
        "updated_at_hkt": now_hkt_iso(),
        "total_racedays": len(entries),
        "racedays": entries,
    }
    ARCHIVE_INDEX_PATH.write_text(
        json.dumps(index_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return index_payload


# =====================================================================
# 2. 賽前排位完整欄位抓取（體重/減磅/90日試閘名次/Pre-Race Linear_F）
# =====================================================================

def _parse_jockey_allowance(jockey_raw: str) -> tuple[str, int]:
    """從 '周俊樂 (-2)' 解析乾淨騎師名與見習生減磅數字。"""
    raw = str(jockey_raw or "").strip()
    m = re.search(r"\(\s*-(\d+)\s*\)", raw)
    allowance = int(m.group(1)) if m else 0
    clean = re.sub(r"\s*\([^)]*\)\s*", "", raw).strip()
    return clean, allowance


def parse_racecard_starter_extras(html: str) -> dict[int, dict[str, Any]]:
    """從排位表 HTML 的 table.starter 解析 parse_racecard_html 未提取的體重、體重變化與品牌烙號。"""
    extras: dict[int, dict[str, Any]] = {}
    if not html:
        return extras
    soup = BeautifulSoup(html, "lxml")
    tbl = soup.select_one("table.starter")
    if not tbl:
        return extras
    rows = tbl.find_all("tr")
    if len(rows) < 2:
        return extras
    headers = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
    col_idx = {h: i for i, h in enumerate(headers)}

    def _get(cells: list[Any], *names: str) -> str:
        for nm in names:
            idx = col_idx.get(nm)
            if idx is not None and idx < len(cells):
                return cells[idx].get_text(" ", strip=True)
        return ""

    def _to_int(raw: str) -> Optional[int]:
        m = re.search(r"-?\d+", (raw or "").replace(",", ""))
        return int(m.group(0)) if m else None

    for tr in rows[1:]:
        cells = tr.find_all("td")
        if len(cells) < 8:
            continue
        sno = _to_int(_get(cells, "馬匹編號", "馬號"))
        if sno is None:
            continue
        bw = _to_int(_get(cells, "排位體重"))
        bw_diff = _to_int(_get(cells, "排位體重+/-", "體重+/-"))
        rtg = _to_int(_get(cells, "評分"))
        extras[sno] = {
            "body_weight_lb": bw,
            "body_weight_diff": bw_diff,
            "exact_rating": rtg,
            "brand_no": _get(cells, "烙號").strip().upper(),
        }
    return extras


def parse_btresult_date_map(html: str) -> dict[tuple[str, str], dict[str, Any]]:
    """解析 HKJC btresult 頁面（單日全部試閘組別），回傳 (horse_id/brand_no 或 horse_name) -> {rank, total_runners, finish_time, distance_m}。"""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not html or "沒有相關資料" in html:
        return out
    soup = BeautifulSoup(html, "lxml")

    for tbl in soup.find_all("table"):
        rows = tbl.find_all("tr")
        if len(rows) < 2:
            continue
        heads = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
        if "馬名" not in heads or "沿途走位" not in heads:
            continue

        idx_name = heads.index("馬名")
        idx_time = heads.index("完成時間") if "完成時間" in heads else -1
        idx_pos = heads.index("沿途走位")

        runners_in_heat: list[dict[str, Any]] = []
        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= idx_name:
                continue
            name_cell = cols[idx_name].strip()
            if not name_cell:
                continue
            m_br = re.search(r"\(([A-Z]\d{3})\)", name_cell)
            brand = m_br.group(1).upper() if m_br else ""
            clean_name = re.sub(r"\s*\([A-Z0-9]+\)\s*", "", name_cell).strip()
            ft = cols[idx_time].strip() if 0 <= idx_time < len(cols) else ""
            pos_str = cols[idx_pos].strip() if 0 <= idx_pos < len(cols) else ""
            # 退出／未完成試閘者不計入完成排名
            if ft in ("-", "---", "WV", "UR", "FE", "PU"):
                continue
            runners_in_heat.append(
                {
                    "brand": brand,
                    "name": clean_name,
                    "finish_time": ft,
                    "running_positions": pos_str,
                }
            )

        total_runners = len(runners_in_heat)
        for pos_idx, item in enumerate(runners_in_heat, start=1):
            info = {
                "rank": pos_idx,
                "total_runners": total_runners,
                "finish_time": item["finish_time"],
            }
            if item["brand"]:
                out[("brand", item["brand"])] = info
            if item["name"]:
                out[("name", item["name"])] = info

    return out


def _enrich_recent_trials_90d(
    client: Optional[HKJCClient],
    trials: list[dict[str, Any]],
    race_date_iso: str,
    brand_no: str,
    horse_name: str,
    bt_cache: dict[str, dict[tuple[str, str], dict[str, Any]]],
) -> list[dict[str, Any]]:
    """過濾並補齊賽前 90 日內試閘之真實名次與總匹數（共用 btresult 快取，避免重複請求）。"""
    ref_ord = date.fromisoformat(race_date_iso[:10]).toordinal()
    out: list[dict[str, Any]] = []
    for tr in trials or []:
        t_date = str(tr.get("date") or "").strip()[:10]
        if not t_date:
            continue
        try:
            t_ord = date.fromisoformat(t_date).toordinal()
        except Exception:
            continue
        if not (0 < (ref_ord - t_ord) <= 90):
            continue

        rank = tr.get("rank")
        total_runners = tr.get("total_runners") or tr.get("field_size")

        if client is not None and (rank is None or total_runners is None):
            if t_date not in bt_cache:
                parts = t_date.split("-")
                if len(parts) == 3:
                    try:
                        html_bt = client.fetch_html(
                            BARRIER_TRIAL_URL,
                            category="barrier_trial",
                            params={"racedate": f"{parts[2]}/{parts[1]}/{parts[0]}"},
                        )
                        bt_cache[t_date] = parse_btresult_date_map(html_bt)
                    except Exception:
                        bt_cache[t_date] = {}
                else:
                    bt_cache[t_date] = {}

            bt_day = bt_cache.get(t_date) or {}
            hit = (bt_day.get(("brand", brand_no.upper())) if brand_no else None) or bt_day.get(("name", horse_name))
            if hit:
                rank = hit.get("rank", rank)
                total_runners = hit.get("total_runners", total_runners)

        out.append(
            {
                "date": t_date,
                "venue": tr.get("venue") or "",
                "surface": tr.get("surface") or "",
                "distance_m": tr.get("distance_m"),
                "finish_time": tr.get("finish_time") or "",
                "rank": rank,
                "total_runners": total_runners,
                "jockey": tr.get("jockey") or "",
                "comment": tr.get("comment") or "",
            }
        )
    return out


# =====================================================================
# 3. 全盤口 GraphQL 抓取（WIN / PLA / QIN / QPL ＋ 彩池總投注額）
# =====================================================================

def _parse_full_graphql_snapshot(
    pm_payload: Optional[dict[str, Any]],
    inv_payload: Optional[dict[str, Any]],
    going_fallback: str = "",
    scheduled_post_dt: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """解析完整 GraphQL 盤口快照（WIN / PLA / QIN / QPL 兩兩配對 ＋ 4 池投注總額 ＋ 退出馬）。"""
    if not pm_payload:
        return None

    win_map: dict[str, float] = {}
    pla_map: dict[str, float] = {}
    qin_map: dict[str, float] = {}
    qpl_map: dict[str, float] = {}
    scratched_set: set[int] = set()
    active_win_set: set[int] = set()
    odds_ts: Optional[str] = None

    meetings = (pm_payload.get("data") or {}).get("raceMeetings") or []
    for meeting in meetings:
        for pool in meeting.get("pmPools") or []:
            otype = pool.get("oddsType")
            if otype not in ("WIN", "PLA", "QIN", "QPL"):
                continue
            ts_raw = pool.get("oddsLastUpdateTime") or pool.get("lastUpdateTime")
            if ts_raw and (not odds_ts or str(ts_raw) > str(odds_ts)):
                odds_ts = str(ts_raw)

            for node in pool.get("oddsNodes") or []:
                comb = str(node.get("combString") or "").strip()
                raw_val = str(node.get("oddsValue") or "").strip().upper()
                if otype in ("WIN", "PLA") and comb.isdigit():
                    sno_int = int(comb)
                    if raw_val in ("SCR", "SC", "REFUND"):
                        scratched_set.add(sno_int)
                        continue
                    if raw_val in ("", "---", "-"):
                        continue
                try:
                    val = float(raw_val.replace(",", ""))
                except ValueError:
                    continue
                if val <= 1.0:
                    continue

                if otype == "WIN" and comb.isdigit():
                    sno = int(comb)
                    win_map[str(sno)] = round(val, 2)
                    active_win_set.add(sno)
                elif otype == "PLA" and comb.isdigit():
                    sno = int(comb)
                    pla_map[str(sno)] = round(val, 2)
                elif otype in ("QIN", "QPL"):
                    parts = [int(x) for x in re.findall(r"\d+", comb)]
                    if len(parts) == 2 and parts[0] != parts[1]:
                        key = f"{min(parts[0], parts[1])}-{max(parts[0], parts[1])}"
                        if otype == "QIN":
                            qin_map[key] = round(val, 2)
                        else:
                            qpl_map[key] = round(val, 2)

    if not win_map and not pla_map and not qin_map:
        return None

    pools_tot: dict[str, Optional[int]] = {
        "win_total": None,
        "pla_total": None,
        "qin_total": None,
        "qpl_total": None,
    }
    if inv_payload:
        for meeting in (inv_payload.get("data") or {}).get("raceMeetings") or []:
            for p_item in meeting.get("poolInvs") or []:
                otype = p_item.get("oddsType")
                raw_inv = str(p_item.get("investment") or "").replace(",", "").strip()
                if raw_inv.isdigit():
                    inv_val = int(raw_inv)
                    if otype == "WIN":
                        pools_tot["win_total"] = inv_val
                    elif otype == "PLA":
                        pools_tot["pla_total"] = inv_val
                    elif otype == "QIN":
                        pools_tot["qin_total"] = inv_val
                    elif otype == "QPL":
                        pools_tot["qpl_total"] = inv_val

    snap_dt = now_hkt()
    mins_to_post: Optional[float] = None
    if scheduled_post_dt is not None:
        mins_to_post = round((scheduled_post_dt - snap_dt).total_seconds() / 60.0, 2)

    return {
        "ts_hkt": snap_dt.isoformat(timespec="seconds"),
        "odds_server_ts": odds_ts,
        "mins_to_post": mins_to_post,
        "going_live": going_fallback or "",
        "scratched_nos": sorted(scratched_set),
        "pools": pools_tot,
        "win": win_map,
        "pla": pla_map,
        "qin": qin_map,
        "qpl": qpl_map,
    }


def fetch_full_pool_snapshot(
    client: HKJCClient,
    date_iso: str,
    venue_code: str,
    race_no: int,
    going_fallback: str = "",
    scheduled_post_dt: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """透過 GraphQL 抓取單場完整 WIN / PLA / QIN / QPL 全盤口快照與 4 彩池投注總額。"""
    norm_date = date_iso.replace("/", "-")
    vcode = venue_code.upper()
    rno = int(race_no)

    pm_vars = {
        "date": norm_date,
        "venueCode": vcode,
        "raceNo": rno,
        "oddsTypes": ["WIN", "PLA", "QIN", "QPL"],
    }
    pm_payload: Optional[dict[str, Any]] = None
    try:
        res = client.post_json(
            ODDS_GRAPHQL_URL,
            payload={"operationName": "sp4e_racing_pmPool", "variables": pm_vars, "query": PM_POOL_QUERY},
            category="odds",
            ttl_sec=0,
        )
        if not res.get("errors"):
            pm_payload = res
    except Exception as exc:
        logger.debug("Archiver GraphQL POST 失敗 R%d：%s", rno, exc)

    if pm_payload is None:
        try:
            res = client.get_json(
                ODDS_GRAPHQL_GET_URL,
                params={
                    "query": PM_POOL_QUERY,
                    "operationName": "sp4e_racing_pmPool",
                    "variables": json.dumps(pm_vars, separators=(",", ":")),
                },
                category="odds",
                ttl_sec=0,
            )
            if not res.get("errors"):
                pm_payload = res
        except Exception as exc:
            logger.debug("Archiver GraphQL GET 失敗 R%d：%s", rno, exc)

    if pm_payload is None:
        return None

    inv_payload: Optional[dict[str, Any]] = None
    inv_vars = {
        "date": norm_date,
        "venueCode": vcode,
        "raceNo": rno,
        "oddsTypes": ALL_INV_ODDS_TYPES,
    }
    try:
        inv_res = client.post_json(
            ODDS_GRAPHQL_URL,
            payload={"operationName": "racing", "variables": inv_vars, "query": POOL_INV_QUERY},
            category="odds",
            ttl_sec=0,
        )
        if not inv_res.get("errors"):
            inv_payload = inv_res
    except Exception:
        pass

    return _parse_full_graphql_snapshot(
        pm_payload,
        inv_payload,
        going_fallback=going_fallback,
        scheduled_post_dt=scheduled_post_dt,
    )


# =====================================================================
# 4. 臨場衍生資金指標（Stern γ=0.81 PLA-WIN 偏離、QIN 矩陣邊際勝率、T-5 急跌與彩池湧入）
# =====================================================================

def compute_stern_place_probs(win_odds_map: dict[int, float], field_size: int) -> dict[int, float]:
    """依 Stern (gamma = 0.81) + Harville 順序抽樣計算全場每匹馬理論入位機率。"""
    runners = [(sno, odd) for sno, odd in win_odds_map.items() if odd > 1.0]
    n = len(runners)
    if n < 2:
        return {}
    n_places = 2 if max(field_size, n) <= 6 else 3

    inv_win = {sno: 1.0 / odd for sno, odd in runners}
    sum_inv = sum(inv_win.values()) or 1.0
    q = {sno: val / sum_inv for sno, val in inv_win.items()}
    s = {sno: (prob ** STERN_GAMMA) for sno, prob in q.items()}
    sum_s = sum(s.values()) or 1.0
    p1 = {sno: val / sum_s for sno, val in s.items()}

    if n_places == 1 or n == 1:
        return dict(p1)

    place_prob = {sno: p1[sno] for sno in p1}
    if n_places == 2:
        for i in p1:
            p2_i = 0.0
            for j in p1:
                if j == i:
                    continue
                denom_j = sum_s - s[j]
                if denom_j > 0:
                    p2_i += p1[j] * (s[i] / denom_j)
            place_prob[i] = min(1.0, place_prob[i] + p2_i)
        return place_prob

    # 3 位位置（標準 7 匹或以上賽事）
    s_keys = list(p1.keys())
    for i in s_keys:
        p2_i = 0.0
        p3_i = 0.0
        for j in s_keys:
            if j == i:
                continue
            denom_j = sum_s - s[j]
            if denom_j <= 0:
                continue
            p2_i += p1[j] * (s[i] / denom_j)
            for k in s_keys:
                if k == i or k == j:
                    continue
                denom_jk = denom_j - s[k]
                if denom_jk > 0:
                    p3_i += p1[j] * (s[k] / denom_j) * (s[i] / denom_jk)
        place_prob[i] = min(1.0, place_prob[i] + p2_i + p3_i)
    return place_prob


def compute_qin_implied_probs(qin_map: dict[str, float]) -> dict[int, float]:
    """從 QIN 兩兩配對賠率矩陣反推每匹馬的邊際隱含勝率（sum = 1.0）。"""
    if not qin_map:
        return {}
    inv_by_horse: dict[int, float] = {}
    total_inv = 0.0
    for key, odd in qin_map.items():
        if not isinstance(odd, (int, float)) or odd <= 1.0:
            continue
        parts = key.split("-")
        if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            continue
        a, b = int(parts[0]), int(parts[1])
        inv = 1.0 / float(odd)
        inv_by_horse[a] = inv_by_horse.get(a, 0.0) + inv
        inv_by_horse[b] = inv_by_horse.get(b, 0.0) + inv
        total_inv += inv
    if total_inv <= 0:
        return {}
    return {sno: h_inv / (2.0 * total_inv) for sno, h_inv in inv_by_horse.items()}


def _pick_snapshot_near(
    snaps: list[dict[str, Any]],
    target_min: float,
    lo_min: float,
    hi_min: float,
) -> Optional[dict[str, Any]]:
    candidates = [
        s for s in snaps
        if isinstance(s.get("mins_to_post"), (int, float))
        and lo_min <= float(s["mins_to_post"]) <= hi_min
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda s: abs(float(s["mins_to_post"]) - target_min))


def compute_derived_live_signals(
    race_entry: dict[str, Any],
) -> dict[str, Any]:
    """根據已記錄之 odds_snapshots 與（如有）post_race_result 計算衍生臨場資金指標。"""
    snaps = sorted(race_entry.get("odds_snapshots") or [], key=lambda s: s.get("ts_hkt") or "")
    race_info = race_entry.get("race_info") or {}
    field_size = int(race_info.get("field_size") or len(race_entry.get("pre_race_card") or []) or 12)
    post_res = race_entry.get("post_race_result") or {}

    final_map: dict[int, float] = {}
    for rr in post_res.get("finish_order") or []:
        if not rr.get("scratched") and isinstance(rr.get("win_odds_final"), (int, float)):
            final_map[int(rr["saddle_no"])] = float(rr["win_odds_final"])

    if not snaps and not final_map:
        return {}

    snap_open = snaps[0] if snaps else None
    snap_t60 = _pick_snapshot_near(snaps, 60.0, 35.0, 240.0)
    snap_t15 = _pick_snapshot_near(snaps, 15.0, 10.0, 28.0)
    snap_t5 = _pick_snapshot_near(snaps, 5.0, 3.0, 8.5)
    snap_t1 = _pick_snapshot_near(snaps, 1.0, -1.5, 2.95)
    snap_last = snaps[-1] if snaps else None

    # 挑選用於計算 PLA / QIN 結構偏離之代表盤口快照（優先 T-1，其次 T-5，再次最新快照）
    ref_t1 = snap_t1 or snap_t5 or snap_last
    ref_t5 = snap_t5 or snap_t15 or snap_open

    win_ref_map: dict[int, float] = {}
    pla_ref_map: dict[int, float] = {}
    qin_t1_probs: dict[int, float] = {}
    qin_t5_probs: dict[int, float] = {}

    if ref_t1:
        win_ref_map = {int(k): float(v) for k, v in (ref_t1.get("win") or {}).items() if float(v) > 1.0}
        pla_ref_map = {int(k): float(v) for k, v in (ref_t1.get("pla") or {}).items() if float(v) > 1.0}
        qin_t1_probs = compute_qin_implied_probs(ref_t1.get("qin") or {})
    if ref_t5:
        qin_t5_probs = compute_qin_implied_probs(ref_t5.get("qin") or {})

    stern_place = compute_stern_place_probs(win_ref_map, field_size) if win_ref_map else {}
    n_places = 2 if field_size <= 6 else 3
    pla_inv_sum = sum(1.0 / odd for odd in pla_ref_map.values() if odd > 1.0)
    pla_implied = (
        {sno: min(1.0, n_places * ((1.0 / odd) / pla_inv_sum)) for sno, odd in pla_ref_map.items()}
        if pla_inv_sum > 0
        else {}
    )
    win_inv_sum = sum(1.0 / odd for odd in win_ref_map.values() if odd > 1.0)
    win_implied = (
        {sno: (1.0 / odd) / win_inv_sum for sno, odd in win_ref_map.items()}
        if win_inv_sum > 0
        else {}
    )

    # T-5 至 T-0 彩池新增投注額佔比（late_pool_surge_pct）
    late_pool_surge_pct: Optional[float] = None
    if snap_t5 and snap_last and snap_t5 is not snap_last:
        def _pool_sum(sp: dict[str, Any]) -> int:
            pl = sp.get("pools") or {}
            w = pl.get("win_total")
            p = pl.get("pla_total")
            if isinstance(w, int) and w > 0:
                return w + (p or 0) + (pl.get("qin_total") or 0) + (pl.get("qpl_total") or 0)
            return 0

        p5 = _pool_sum(snap_t5)
        plast = _pool_sum(snap_last)
        if plast > 0 and p5 > 0 and plast >= p5:
            late_pool_surge_pct = round((plast - p5) / plast * 100.0, 2)

    all_saddles: set[int] = set(final_map.keys())
    for c_item in race_entry.get("pre_race_card") or []:
        if not c_item.get("scratched"):
            all_saddles.add(int(c_item["saddle_no"]))
    for s in snaps:
        for k in (s.get("win") or {}).keys():
            if str(k).isdigit():
                all_saddles.add(int(k))

    per_horse: dict[str, Any] = {}
    for sno in sorted(all_saddles):
        k = str(sno)
        o_open = (snap_open.get("win") or {}).get(k) if snap_open else None
        o_t60 = (snap_t60.get("win") or {}).get(k) if snap_t60 else None
        o_t15 = (snap_t15.get("win") or {}).get(k) if snap_t15 else None
        o_t5 = (snap_t5.get("win") or {}).get(k) if snap_t5 else None
        o_t1 = (snap_t1.get("win") or {}).get(k) if snap_t1 else None
        o_final = final_map.get(sno) or ((snap_last.get("win") or {}).get(k) if snap_last else None)

        p_t5 = (snap_t5.get("pla") or {}).get(k) if snap_t5 else None
        p_t1 = (snap_t1.get("pla") or {}).get(k) if snap_t1 else None

        drop_15_1 = (
            round((float(o_t15) - float(o_t1)) / float(o_t15) * 100.0, 2)
            if isinstance(o_t15, (int, float)) and isinstance(o_t1, (int, float)) and o_t15 > 1.0
            else None
        )
        drop_5_1 = (
            round((float(o_t5) - float(o_t1)) / float(o_t5) * 100.0, 2)
            if isinstance(o_t5, (int, float)) and isinstance(o_t1, (int, float)) and o_t5 > 1.0
            else None
        )

        pla_div = (
            round(pla_implied[sno] - stern_place[sno], 4)
            if sno in pla_implied and sno in stern_place
            else None
        )
        qin_p5 = round(qin_t5_probs[sno], 4) if sno in qin_t5_probs else None
        qin_p1 = round(qin_t1_probs[sno], 4) if sno in qin_t1_probs else None
        qin_div = (
            round(qin_t1_probs[sno] - win_implied[sno], 4)
            if sno in qin_t1_probs and sno in win_implied
            else None
        )

        per_horse[k] = {
            "open_win_odds": o_open,
            "t60_win_odds": o_t60,
            "t15_win_odds": o_t15,
            "t5_win_odds": o_t5,
            "t1_win_odds": o_t1,
            "final_win_odds": o_final,
            "win_drop_t15_t1_pct": drop_15_1,
            "win_drop_t5_t1_pct": drop_5_1,
            "t5_pla_odds": p_t5,
            "t1_pla_odds": p_t1,
            "pla_win_divergence": pla_div,
            "qin_implied_prob_t5": qin_p5,
            "qin_implied_prob_t1": qin_p1,
            "qin_win_divergence": qin_div,
            "late_pool_surge_pct": late_pool_surge_pct,
        }

    return {
        "late_pool_surge_pct": late_pool_surge_pct,
        "snapshot_count": len(snaps),
        "has_t5_t1": bool(snap_t5 and snap_t1),
        "horses": per_horse,
    }


# =====================================================================
# 5. 賽後完整解析（含位置Q、沿途走位、已清洗分段與全文競賽事件）
# =====================================================================

def parse_full_post_race_results_html(
    html: str,
    expected_date: str,
    expected_race_no: int,
    expected_venue: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """解析馬會 localresults 頁面之完整賽果表與 4 彩池派彩（具 3 層防錯配日期／馬場校驗）。"""
    if not html or "沒有相關資料" in html:
        return None

    exp_iso = expected_date.replace("/", "-")[:10]
    exp_venue = (expected_venue or "").strip().upper() or None
    actual_date, actual_venue = extract_result_page_date_venue(html)
    if actual_date is None or actual_date != exp_iso:
        logger.warning(
            "[GUARD][ARCHIVE] Rejected mismatched result page: expected %s %s, got %s %s",
            exp_iso,
            exp_venue or "*",
            actual_date or "None",
            actual_venue or "?",
        )
        return None
    if exp_venue and actual_venue and actual_venue != exp_venue:
        logger.warning(
            "[GUARD][ARCHIVE] Rejected mismatched result page: expected %s %s, got %s %s",
            exp_iso,
            exp_venue,
            actual_date,
            actual_venue,
        )
        return None

    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["select", "option", "script", "style", "nav", "footer"]):
        tag.decompose()
    page_text = soup.get_text(" ", strip=True)
    if not re.search(rf"第\s*{expected_race_no}\s*場\s*\(\d+\)", page_text):
        return None

    # 解析實跑場地掛牌
    going_final = ""
    for tr in soup.find_all("tr"):
        txt = tr.get_text(" ", strip=True)
        if "場地狀況" in txt:
            tds = [x.get_text(" ", strip=True) for x in tr.find_all("td")]
            for idx_t, val_t in enumerate(tds):
                if "場地狀況" in val_t and idx_t + 1 < len(tds):
                    going_final, _ = normalize_going(tds[idx_t + 1])
                    break
            if going_final:
                break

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
        return None

    rows = result_table.find_all("tr")
    headers = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
    col_idx = {h: i for i, h in enumerate(headers)}

    def _col(cells: list[Any], *names: str) -> str:
        for nm in names:
            idx = col_idx.get(nm)
            if idx is not None and idx < len(cells):
                return cells[idx].get_text(" ", strip=True)
        return ""

    runners: list[dict[str, Any]] = []
    for tr in rows[1:]:
        cells = tr.find_all("td")
        if len(cells) < 8:
            continue
        rank_raw = _col(cells, "名次").strip()
        sno_raw = _col(cells, "馬號")
        m_sno = re.search(r"\d+", sno_raw)
        if not m_sno:
            continue
        sno = int(m_sno.group(0))

        name_cell = _col(cells, "馬名")
        m_br = re.search(r"\(([A-Z]\d{3})\)", name_cell)
        brand_no = m_br.group(1).upper() if m_br else ""
        horse_name = re.sub(r"\s*\([A-Z0-9]+\)\s*", "", name_cell).strip()

        is_scratched = rank_raw.upper() in ("WV", "WR", "WX", "UR", "FE", "PU", "TNP", "DISQ") and not re.match(r"^\d+", rank_raw)
        rank_val: Optional[int] = None
        is_dh = False
        m_rk = re.match(r"^\s*(\d+)", rank_raw)
        if m_rk:
            rank_val = int(m_rk.group(1))
            is_dh = "平頭" in rank_raw

        bl_raw = _col(cells, "頭馬距離")
        bl_val = parse_beaten_lengths(bl_raw, rank_val)
        pos_raw = _col(cells, "沿途走位")
        running_positions = parse_running_positions(pos_raw)
        ft_raw = _col(cells, "完成時間")
        bw_raw = _col(cells, "排位體重")
        m_bw = re.search(r"\d+", bw_raw)
        body_wt = int(m_bw.group(0)) if m_bw else None
        odds_raw = _col(cells, "獨贏賠率")
        m_odd = re.search(r"\d+(?:\.\d+)?", odds_raw.replace(",", ""))
        win_odds_final = float(m_odd.group(0)) if m_odd else None

        rec = {
            "saddle_no": sno,
            "brand_no": brand_no,
            "horse_name": horse_name,
            "scratched": bool(is_scratched and rank_val is None),
            "rank": rank_val,
            "rank_text": rank_raw,
            "is_dead_heat": is_dh,
            "beaten_lengths": bl_val,
            "finish_time": ft_raw if ft_raw not in ("-", "---") else None,
            "running_positions": running_positions,
            "body_weight_lb": body_wt,
            "win_odds_final": win_odds_final,
        }
        rescue_dead_heat_rank(rec)
        runners.append(rec)

    if not runners:
        return None

    dividends: dict[str, list[dict[str, Any]]] = {
        "win": [],
        "place": [],
        "quinella": [],
        "quinella_place": [],
    }
    if dividend_table is not None:
        cur_pool = ""
        for tr in dividend_table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) < 2 or cells[0] in ("彩池", "派彩"):
                continue
            if len(cells) >= 3:
                cur_pool = cells[0].strip()
                combo = cells[1].strip()
                pay_raw = cells[2]
            else:
                combo = cells[0].strip()
                pay_raw = cells[1]
            m_pay = re.search(r"\d+(?:\.\d+)?", pay_raw.replace(",", ""))
            if not m_pay:
                continue
            payout = float(m_pay.group(0))
            m_s = re.search(r"\d+", combo)
            sno_div = int(m_s.group(0)) if m_s else None

            if cur_pool == "獨贏":
                dividends["win"].append({"saddle_no": sno_div, "combination": combo, "payout_per_10": payout})
            elif cur_pool == "位置":
                dividends["place"].append({"saddle_no": sno_div, "combination": combo, "payout_per_10": payout})
            elif cur_pool == "連贏":
                dividends["quinella"].append({"combination": combo, "payout_per_10": payout})
            elif cur_pool in ("位置Q", "位置Ｑ"):
                dividends["quinella_place"].append({"combination": combo, "payout_per_10": payout})

    return {
        "going_final": going_final,
        "runners": runners,
        "dividends": dividends,
    }


def fetch_full_incidents_by_race_and_horse(
    client: HKJCClient,
    date_iso: str,
) -> dict[tuple[int, str], str]:
    """解析 racereportfull 全日完整競賽事件報告，回傳 (race_no, brand_no 或 horse_name) -> 完整競賽事件原文。"""
    slash_date = date_iso[:10].replace("-", "/")
    try:
        html = client.fetch_html(
            RACE_REPORT_FULL_URL,
            category="incident_full",
            params={"racedate": slash_date},
        )
    except Exception as exc:
        logger.warning("抓取 %s racereportfull 失敗：%s", date_iso, exc)
        return {}

    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    by_race_key: dict[tuple[int, str], str] = {}
    fallback_flat = parse_racereportfull_html(html)

    cur_race_no = 0
    for el in soup.find_all(["p", "div", "span", "h2", "h3", "h4", "table"]):
        if el.name != "table":
            txt = el.get_text(" ", strip=True)
            m_r = re.search(r"第\s*(\d+)\s*場\s*\(\d+\)", txt)
            if m_r:
                cur_race_no = int(m_r.group(1))
            continue

        rows = el.find_all("tr")
        if len(rows) < 2:
            continue
        heads = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
        if "競賽事件" not in heads or "馬名" not in heads:
            continue
        idx_name = heads.index("馬名")
        idx_event = heads.index("競賽事件")
        # 若上方標題未捕捉到場次，依出現順序自動遞增場次
        race_no_here = cur_race_no if cur_race_no > 0 else 1

        for tr in rows[1:]:
            cols = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cols) <= max(idx_name, idx_event):
                continue
            name_cell = cols[idx_name]
            m_br = re.search(r"\(([A-Z]\d{3})\)", name_cell)
            brand = m_br.group(1).upper() if m_br else ""
            name = re.sub(r"\s*\([A-Z]\d{3}\)\s*", "", name_cell).strip()
            event_txt = cols[idx_event].strip()
            if not name or not event_txt or event_txt in ("-", "--"):
                continue
            if brand:
                by_race_key[(race_no_here, brand)] = event_txt
            by_race_key[(race_no_here, name)] = event_txt

    # 補充扁平鍵值作為第二重保險
    for k, v in fallback_flat.items():
        if v.get("incident_text"):
            by_race_key.setdefault((0, k), v["incident_text"])

    return by_race_key


# =====================================================================
# 6. 模式一：pre_race（建立賽前排位快照 ＋ 封存事前 Linear_F ＋ 開盤快照）
# =====================================================================

def _build_archive_from_history_json(
    history_payload: dict[str, Any],
    client: Optional[HKJCClient] = None,
    fetch_racecard_extras: bool = True,
) -> dict[str, Any]:
    """從現有標準化賽馬日 JSON（如 2026-12-09.json）建立無未來函數洩漏之完整歸檔骨架。"""
    apply_linear_f_and_tags_to_raceday(history_payload)
    rd = history_payload.get("raceday") or {}
    rd_date = str(rd.get("date") or "")
    vcode = str(rd.get("venue_code") or "ST").upper()
    vname = rd.get("venue_name") or VENUE_CODE_TO_ZH.get(vcode, vcode)

    races_dict: dict[str, Any] = {}
    bt_cache: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}

    for race in history_payload.get("races") or []:
        rno = int(race["race_no"])
        sanitize_race_data(race, race_date_iso=rd_date)

        # 若可連線或有本地快取，補抓排位表「體重／體重變化／精準評分／烙號」
        rc_extras: dict[int, dict[str, Any]] = {}
        if client is not None and fetch_racecard_extras:
            try:
                html_rc = client.fetch_html(
                    RACECARD_URL,
                    category="racecard",
                    params={
                        "racedate": rd_date.replace("-", "/"),
                        "Racecourse": vcode,
                        "RaceNo": str(rno),
                    },
                )
                rc_extras = parse_racecard_starter_extras(html_rc)
            except Exception as exc:
                logger.debug("補抓 R%d 排位表體重略過：%s", rno, exc)

        r_tags = race.get("race_tags") or {}
        active_horses = [h for h in (race.get("horses") or []) if not h.get("scratched")]
        pre_race_card: list[dict[str, Any]] = []

        for h in race.get("horses") or []:
            sno = int(h["saddle_no"])
            hid = str(h.get("horse_id") or "")
            hname = str(h.get("horse_name") or "")
            ext = rc_extras.get(sno) or {}
            brand_no = ext.get("brand_no") or h.get("brand_no") or (hid.split("_")[-1] if "_" in hid else "")
            clean_j, allowance = _parse_jockey_allowance(h.get("jockey") or "")
            rtg_obj = h.get("rating") or {}
            exact_rtg = ext.get("exact_rating") if ext.get("exact_rating") is not None else rtg_obj.get("current")

            trials_90d = _enrich_recent_trials_90d(
                client=client,
                trials=h.get("barrier_trials") or [],
                race_date_iso=rd_date,
                brand_no=brand_no,
                horse_name=hname,
                bt_cache=bt_cache,
            )
            vp = h.get("vet_pedigree") or {}
            rs = h.get("running_style") or {}
            pre_race_card.append(
                {
                    "saddle_no": sno,
                    "horse_id": hid,
                    "brand_no": brand_no,
                    "horse_name": hname,
                    "draw": h.get("draw"),
                    "jockey": clean_j,
                    "trainer": str(h.get("trainer") or "").strip(),
                    "scratched": bool(h.get("scratched")),
                    "exact_rating": exact_rtg,
                    "weight_lb": h.get("weight_lb"),
                    "jockey_allowance": allowance,
                    "body_weight_lb": ext.get("body_weight_lb"),
                    "body_weight_diff": ext.get("body_weight_diff"),
                    "gear": h.get("gear") or "",
                    "gear_changes": h.get("gear_changes") or {},
                    "recent_trials": trials_90d,
                    "vet_records_recent": vp.get("recent_vet_issues") or [],
                    "is_roarer": bool(vp.get("is_roarer")),
                    "expected_running_style": {
                        "code": rs.get("code") or "unknown",
                        "label": rs.get("label") or "資料不足",
                        "early_position_pct": rs.get("early_position_pct"),
                    },
                    "pre_race_model": {
                        "pre_race_win_prob": h.get("pre_race_win_prob"),
                        "pre_race_fair_odds": h.get("pre_race_fair_odds"),
                        "ortho_score": h.get("ortho_score"),
                        "ortho_rank": h.get("ortho_rank"),
                        "has_vet_red_90d": bool(h.get("has_vet_red_90d")),
                        "race_soft_spots": [s.get("label") for s in (r_tags.get("soft_spots") or [])],
                        "race_minefields": [m.get("label") for m in (r_tags.get("minefields") or [])],
                    },
                }
            )

        # 將現有歷史快照轉為初始 odds_snapshots（如有）
        snapshots: list[dict[str, Any]] = []
        win_init: dict[str, float] = {}
        pla_init: dict[str, float] = {}
        for h in race.get("horses") or []:
            if not h.get("scratched"):
                if isinstance(h.get("win_odds"), (int, float)) and h["win_odds"] > 1.0:
                    win_init[str(h["saddle_no"])] = float(h["win_odds"])
                if isinstance(h.get("place_odds"), (int, float)) and h["place_odds"] > 1.0:
                    pla_init[str(h["saddle_no"])] = float(h["place_odds"])
        if win_init:
            snapshots.append(
                {
                    "ts_hkt": str(race.get("odds_updated_at") or now_hkt_iso()),
                    "mins_to_post": None,
                    "going_live": race.get("going") or rd.get("going_forecast") or "",
                    "scratched_nos": [int(h["saddle_no"]) for h in (race.get("horses") or []) if h.get("scratched")],
                    "pools": {
                        "win_total": race.get("win_pool_investment"),
                        "pla_total": race.get("place_pool_investment"),
                        "qin_total": None,
                        "qpl_total": None,
                    },
                    "win": win_init,
                    "pla": pla_init,
                    "qin": {},
                    "qpl": {},
                }
            )

        race_entry = {
            "race_info": {
                "race_name": race.get("race_name") or f"第 {rno} 場",
                "race_class": race.get("race_class") or "第四班",
                "rating_band": race.get("rating_band") or "",
                "distance_m": int(race.get("distance_m") or 1200),
                "surface": race.get("surface") or "草地",
                "scheduled_post_time_hkt": race.get("post_time") or race.get("start_time") or "",
                "field_size": len(active_horses),
            },
            "pre_race_card": pre_race_card,
            "odds_snapshots": snapshots,
            "derived_live_signals": {},
            "post_race_result": None,
        }
        race_entry["derived_live_signals"] = compute_derived_live_signals(race_entry)
        races_dict[str(rno)] = race_entry

    first_going = rd.get("going_forecast") or (
        (history_payload.get("races") or [{}])[0].get("going") or "好地"
    )
    first_rail = ""
    if history_payload.get("races"):
        first_rail = history_payload["races"][0].get("rail_code") or ""

    return {
        "schema_version": "archive_1.0.0",
        "meta": {
            "date": rd_date,
            "venue_code": vcode,
            "venue_name": vname,
            "season": compute_hk_season(rd_date),
            "rail_code": first_rail,
            "going_initial": first_going,
            "going_history": [{"ts_hkt": now_hkt_iso(), "going": first_going}] if first_going else [],
            "archived_modes": {
                "pre_race": True,
                "live_snapshots_count": sum(len(r["odds_snapshots"]) for r in races_dict.values()),
                "post_race_reconciled": False,
            },
            "last_updated_hkt": now_hkt_iso(),
        },
        "races": races_dict,
    }


def run_pre_race(
    date_iso: Optional[str] = None,
    venue_code: Optional[str] = None,
    dry_run: bool = False,
    max_races_dry: int = 2,
) -> Optional[dict[str, Any]]:
    """執行賽前排位完整歸檔並抓取第一筆開售全盤口快照。"""
    with HKJCClient(force_refresh=False, use_playwright_fallback=False) as client:
        today_str = now_hkt().strftime("%Y-%m-%d")
        if date_iso is None:
            det = detect_local_raceday_lightweight(client)
            if not det.get("is_local_meeting") or det.get("venue_code") not in ("ST", "HV"):
                logger.info("[pre_race] 今日（%s）無香港本地賽事，安全跳過。", today_str)
                return None
            target_date = det["date"]
            target_venue = det["venue_code"]
            if target_date != today_str:
                if not dry_run:
                    logger.info(
                        "[pre_race] 今日（%s）非香港本地賽馬日（最近：%s），安全跳過。",
                        today_str,
                        target_date,
                    )
                    return None
                delta_days = (date.fromisoformat(target_date) - date.fromisoformat(today_str)).days
                if delta_days < 0 or delta_days > 2:
                    logger.info("[pre_race] 今日（%s）非賽前 48 小時窗口（最近：%s），安全跳過。", today_str, target_date)
                    return None
        else:
            target_date = date_iso
            target_venue = (venue_code or "ST").upper()

        logger.info("[pre_race] 開始抓取賽前排位：%s %s（dry_run=%s）", target_date, target_venue, dry_run)
        detected = detect_raceday_and_races(client, race_date=target_date, venue_code=target_venue)
        race_params_list = detected.get("race_params") or []
        if not race_params_list:
            logger.warning("[pre_race] 未偵測到排位表場次（%s %s），結束。", target_date, target_venue)
            return None
        if dry_run:
            race_params_list = race_params_list[:max_races_dry]

        std_times = fetch_standard_times(client)
        bt_cache: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        horse_cache_mem: dict[str, dict[str, Any]] = {}
        all_past_runs_pool: list[dict[str, Any]] = []
        past_runs_by_race_horse: dict[tuple[int, str], list[dict[str, Any]]] = {}

        # 先組裝標準 raceday payload 供 Linear_F 與 8 維引擎事前推論（0% 未來洩漏）
        races_for_model: list[dict[str, Any]] = []
        race_extras_by_no: dict[int, dict[int, dict[str, Any]]] = {}
        race_raw_trials_by_key: dict[tuple[int, int], list[dict[str, Any]]] = {}

        for rp in race_params_list:
            rno = int(rp["RaceNo"])
            logger.info("  [pre_race] 解析第 %d 場排位與馬匹資料...", rno)
            html_rc = client.fetch_html(RACECARD_URL, category="racecard", params=rp)
            rc = parse_racecard_html(html_rc)
            if not rc.get("race_no"):
                rc["race_no"] = rno
            rc["date"] = target_date
            rc["venue_code"] = target_venue
            rc["venue_name"] = VENUE_CODE_TO_ZH.get(target_venue, target_venue)
            race_extras_by_no[rno] = parse_racecard_starter_extras(html_rc)

            race_vet_map = {} if dry_run else fetch_race_vet_records(client, rno)
            horses_model: list[dict[str, Any]] = []
            past_runs_by_horse: dict[str, list[dict[str, Any]]] = {}

            for h in rc.get("horses") or []:
                hid = h.get("horse_id") or ""
                hname = h.get("horse_name") or ""
                sno = int(h["saddle_no"])
                ext = race_extras_by_no[rno].get(sno) or {}
                brand_no = ext.get("brand_no") or h.get("brand_no") or ""

                if hid and hid in horse_cache_mem:
                    prof, wk = horse_cache_mem[hid]["prof"], horse_cache_mem[hid]["wk"]
                else:
                    try:
                        prof = fetch_horse_profile(client, hid)
                    except Exception:
                        prof = {"current_rating": None, "season_start_rating": None, "past_runs": []}
                    try:
                        wk = fetch_horse_workouts(client, hid, horse_name=hname)
                    except Exception:
                        wk = {"barrier_trials": [], "fast_gallops": []}
                    if hid:
                        horse_cache_mem[hid] = {"prof": prof, "wk": wk}

                pre_runs = [
                    r for r in (prof.get("past_runs") or [])
                    if not r.get("date") or r["date"] < target_date
                ]
                enriched_runs = enrich_runs_with_pace(pre_runs, std_times)
                hid_key = hid or str(sno)
                past_runs_by_horse[hid_key] = enriched_runs
                past_runs_by_race_horse[(rno, hid_key)] = enriched_runs
                for pr in enriched_runs:
                    all_past_runs_pool.append(
                        {
                            "date": pr.get("date"),
                            "horse_id": hid_key,
                            "jockey": pr.get("jockey"),
                            "trainer": pr.get("trainer") or h.get("trainer"),
                            "rank": pr.get("rank"),
                        }
                    )

                cur_rtg = ext.get("exact_rating") if ext.get("exact_rating") is not None else (
                    h.get("current_rating") if h.get("current_rating") is not None else prof.get("current_rating")
                )
                last_win_rtg = next(
                    (r["rating"] for r in enriched_runs if r.get("rank") == 1 and r.get("rating") is not None),
                    None,
                )
                diff_last_win = (cur_rtg - last_win_rtg) if isinstance(cur_rtg, int) and isinstance(last_win_rtg, int) else None

                going_stats = analyze_going_stats(enriched_runs)
                running_style = analyze_running_style(enriched_runs)
                going_pace_matrix = build_going_pace_matrix(enriched_runs)
                gear_changes = analyze_gear_changes(h.get("gear") or "", enriched_runs)
                cls_dist_changes = analyze_class_and_distance_changes(
                    race_class=rc.get("race_class") or "",
                    rating_band=rc.get("rating_band") or "",
                    distance_m=int(rc.get("distance_m") or 1200),
                    all_pre_runs=enriched_runs,
                )
                rl = analyze_rail_and_layoff(
                    race_date_iso=target_date,
                    surface=rc.get("surface") or "草地",
                    rail_code=rc.get("rail_code") or "",
                    draw=h.get("draw"),
                    pre_race_runs=enriched_runs,
                    barrier_trials=wk.get("barrier_trials") or [],
                )
                race_meta_h = {
                    "venue_code": target_venue,
                    "distance_m": int(rc.get("distance_m") or 1200),
                    "surface": rc.get("surface") or "草地",
                    "rail_code": rc.get("rail_code") or "",
                    "going_category": rc.get("going_category") or "fast",
                }
                rs_prof = analyze_running_sectional_profile(enriched_runs, [], race_meta_h, h.get("draw"))

                static_cache = read_horse_static_cache(hid)
                ped_data = (prof.get("pedigree") or {}) if any((prof.get("pedigree") or {}).values()) else ((static_cache or {}).get("pedigree") or {})
                vet_records = race_vet_map.get(hname) or (static_cache or {}).get("vet_records") or []
                if hid and not dry_run and (static_cache is None or race_vet_map.get(hname)):
                    write_horse_static_cache(hid, hname, ped_data, vet_records)
                vp_info = analyze_vet_and_pedigree(
                    race_date_iso=target_date,
                    race_meta=race_meta_h,
                    pedigree=ped_data,
                    vet_records=vet_records,
                    pre_race_runs=enriched_runs,
                    barrier_trials=wk.get("barrier_trials") or [],
                    cls_dist_changes=cls_dist_changes,
                    rail_layoff=rl,
                    last_incident_text="",
                )

                trials_90d = _enrich_recent_trials_90d(
                    client=client,
                    trials=wk.get("barrier_trials") or [],
                    race_date_iso=target_date,
                    brand_no=brand_no,
                    horse_name=hname,
                    bt_cache=bt_cache,
                )
                race_raw_trials_by_key[(rno, sno)] = trials_90d

                horses_model.append(
                    {
                        "saddle_no": sno,
                        "horse_id": hid,
                        "brand_no": brand_no,
                        "horse_name": hname,
                        "draw": h.get("draw"),
                        "weight_lb": h.get("weight_lb"),
                        "jockey": h.get("jockey") or "",
                        "trainer": h.get("trainer") or "",
                        "gear": h.get("gear") or "",
                        "gear_changes": gear_changes,
                        "class_distance_changes": cls_dist_changes,
                        "connections": None,
                        "rail_layoff": rl,
                        "running_sectional": rs_prof,
                        "vet_pedigree": vp_info,
                        "scratched": bool(h.get("scratched")),
                        "win_odds": None,
                        "place_odds": None,
                        "rating": {
                            "current": cur_rtg,
                            "last_win_rating": last_win_rtg,
                            "diff_from_last_win": diff_last_win,
                        },
                        "running_style": running_style,
                        "going_stats": going_stats,
                        "going_pace_matrix": going_pace_matrix,
                        "recent_runs": enriched_runs[:6],
                        "barrier_trials": trials_90d,
                        "fast_gallops": wk.get("fast_gallops") or [],
                        "model_features": {},
                    }
                )

            pace_forecast = forecast_race_pace(horses_model)
            for hm in horses_model:
                hm["pace_fit"] = evaluate_horse_pace_fit(hm, pace_forecast, rc.get("going_category") or "fast")
            race_meta_i = {
                "venue_code": target_venue,
                "distance_m": rc.get("distance_m") or 1200,
                "surface": rc.get("surface") or "草地",
                "going_category": rc.get("going_category") or "fast",
            }
            compute_race_model_features(horses_model, race_meta_i, pace_forecast, past_runs_by_horse)

            races_for_model.append(
                {
                    "race_no": rno,
                    "race_name": rc.get("race_name") or f"第 {rno} 場",
                    "race_class": infer_race_class(rc.get("race_class"), rc.get("rating_band"), rc.get("race_name") or ""),
                    "rating_band": rc.get("rating_band") or "",
                    "distance_m": int(rc.get("distance_m") or 1200),
                    "surface": rc.get("surface") or "草地",
                    "rail_code": rc.get("rail_code") or "",
                    "going": rc.get("going") or "好地",
                    "going_category": rc.get("going_category") or "fast",
                    "post_time": rc.get("post_time") or rc.get("start_time") or "",
                    "start_time": rc.get("start_time") or "",
                    "pace_forecast": pace_forecast,
                    "horses": horses_model,
                }
            )

        jt_stats_map = build_jockey_trainer_stats(all_past_runs_pool, before_date=target_date, include_local_history=True)
        for race_entry in races_for_model:
            rno_i = race_entry["race_no"]
            rmap = {}
            for hm in race_entry["horses"]:
                hid_key = hm.get("horse_id") or str(hm["saddle_no"])
                pre_runs = past_runs_by_race_horse.get((rno_i, hid_key), hm.get("recent_runs") or [])
                rmap[hid_key] = pre_runs
                hm["connections"] = analyze_connections(hm.get("jockey") or "", hm.get("trainer") or "", pre_runs, jt_stats_map)
            compute_race_model_features(
                race_entry["horses"],
                {"venue_code": target_venue, "distance_m": race_entry["distance_m"], "surface": race_entry["surface"], "going_category": race_entry["going_category"]},
                race_entry["pace_forecast"],
                rmap,
            )

        dataset_for_model = {
            "raceday": {
                "date": target_date,
                "venue_code": target_venue,
                "venue_name": VENUE_CODE_TO_ZH.get(target_venue, target_venue),
                "going_forecast": (races_for_model[0].get("going") if races_for_model else "好地"),
            },
            "races": races_for_model,
        }
        archive_doc = _build_archive_from_history_json(dataset_for_model, client=None, fetch_racecard_extras=False)

        # 套用精準體重、體重變化與已補齊之 90 日試閘名次，並抓第一筆開售全盤口快照
        for rno_str, r_obj in archive_doc["races"].items():
            rno_i = int(rno_str)
            extras = race_extras_by_no.get(rno_i) or {}
            for c_item in r_obj["pre_race_card"]:
                sno = int(c_item["saddle_no"])
                ext = extras.get(sno) or {}
                if ext.get("body_weight_lb") is not None:
                    c_item["body_weight_lb"] = ext["body_weight_lb"]
                if ext.get("body_weight_diff") is not None:
                    c_item["body_weight_diff"] = ext["body_weight_diff"]
                if ext.get("exact_rating") is not None:
                    c_item["exact_rating"] = ext["exact_rating"]
                if (rno_i, sno) in race_raw_trials_by_key:
                    c_item["recent_trials"] = race_raw_trials_by_key[(rno_i, sno)]

            post_dt = parse_hkt_post_dt(target_date, r_obj["race_info"].get("scheduled_post_time_hkt") or "")
            snap = fetch_full_pool_snapshot(
                client,
                target_date,
                target_venue,
                rno_i,
                going_fallback=archive_doc["meta"].get("going_initial") or "",
                scheduled_post_dt=post_dt,
            )
            if snap:
                r_obj["odds_snapshots"].append(snap)
                r_obj["derived_live_signals"] = compute_derived_live_signals(r_obj)

        archive_doc["meta"]["archived_modes"]["live_snapshots_count"] = sum(
            len(r["odds_snapshots"]) for r in archive_doc["races"].values()
        )

        if dry_run:
            total_snaps = archive_doc["meta"]["archived_modes"]["live_snapshots_count"]
            sample_r1 = next(iter(archive_doc["races"].values()), {})
            sample_card = (sample_r1.get("pre_race_card") or [{}])[0]
            logger.info(
                "[pre_race DRY-RUN OK] %s %s：%d 場，抓獲 %d 筆盤口快照；R1 第1駒樣本：評分=%s 體重=%s(%s) 減磅=%s 試閘90日=%d次",
                target_date,
                target_venue,
                len(archive_doc["races"]),
                total_snaps,
                sample_card.get("exact_rating"),
                sample_card.get("body_weight_lb"),
                sample_card.get("body_weight_diff"),
                sample_card.get("jockey_allowance"),
                len(sample_card.get("recent_trials") or []),
            )
            return archive_doc

        out_path = archive_path_for(target_date, target_venue)
        # 若同日已存有舊快照或賽果，保留之
        if out_path.exists():
            try:
                old = load_archive_gz(out_path)
                for rno_str, r_obj in archive_doc["races"].items():
                    old_r = (old.get("races") or {}).get(rno_str) or {}
                    if old_r.get("odds_snapshots") and not r_obj["odds_snapshots"]:
                        r_obj["odds_snapshots"] = old_r["odds_snapshots"]
                    elif old_r.get("odds_snapshots") and r_obj["odds_snapshots"]:
                        r_obj["odds_snapshots"] = old_r["odds_snapshots"] + r_obj["odds_snapshots"]
                    if old_r.get("post_race_result"):
                        r_obj["post_race_result"] = old_r["post_race_result"]
                    r_obj["derived_live_signals"] = compute_derived_live_signals(r_obj)
                archive_doc["meta"]["archived_modes"]["post_race_reconciled"] = bool(
                    (old.get("meta") or {}).get("archived_modes", {}).get("post_race_reconciled")
                )
            except Exception:
                pass

        nbytes = save_archive_gz(out_path, archive_doc)
        rebuild_archive_index()
        logger.info("[pre_race] 已寫入壓縮歸檔 %s（%.1f KB）", out_path, nbytes / 1024.0)
        return archive_doc


# =====================================================================
# 7. 模式二 & 四：live_window 滑動輪詢器 ＋ local_daemon 本機連續錄製
# =====================================================================

def decide_live_window_cadence(
    race_post_dts: dict[int, datetime],
    now_dt: datetime,
    is_daemon: bool = False,
) -> dict[str, Any]:
    """依據所有未開跑／臨場場次距離開跑分鐘數，決定本輪抓取哪些場次與休眠間隔（純函式）。"""
    if not race_post_dts:
        return {"action": "exit", "reason": "無開跑時間資料", "sleep_sec": 0, "target_races": []}

    mins_map = {
        rno: (pdt - now_dt).total_seconds() / 60.0
        for rno, pdt in sorted(race_post_dts.items())
    }
    # 尚未完全結束的場次（距離開跑 >= -15 分鐘）
    active_mins = {rno: m for rno, m in mins_map.items() if m >= -15.0}
    if not active_mins:
        return {"action": "exit", "reason": "今日所有場次已超過尾場開跑 +15 分鐘", "sleep_sec": 0, "target_races": []}

    # T-5 黃金急跌區（-2 至 +6 分鐘）
    t5_races = [rno for rno, m in active_mins.items() if -2.0 <= m <= 6.0]
    if t5_races:
        # 順帶涵蓋下一場 upcoming 作為輔助軌跡
        extra = [rno for rno, m in active_mins.items() if 6.0 < m <= 40.0][:1]
        return {
            "action": "loop",
            "reason": f"進入 T-5 黃金急跌區（R{t5_races}），高頻錄製",
            "sleep_sec": 20 if is_daemon else 30,
            "target_races": sorted(set(t5_races + extra)),
        }

    # +6 至 +16 分鐘區間：每 2 分鐘抓取一筆
    warm_races = [rno for rno, m in active_mins.items() if 6.0 < m <= 16.0]
    if warm_races:
        return {
            "action": "loop",
            "reason": f"進入賽前 +6~+16 分鐘區間（R{warm_races}），每 2 分鐘錄製",
            "sleep_sec": 120,
            "target_races": warm_races,
        }

    # +16 至 +65 分鐘區間：GitHub Actions 只抓 1 筆就結束省額度；daemon 則每 5 分鐘續盯
    upcoming_races = [rno for rno, m in active_mins.items() if 16.0 < m <= 65.0]
    all_pending = [rno for rno, m in active_mins.items() if m > 0.0]
    if upcoming_races or all_pending:
        picks = upcoming_races or all_pending[:3]
        if is_daemon:
            return {
                "action": "loop",
                "reason": "本機錄製等待下場開跑（每 5 分鐘擷取背景快照）",
                "sleep_sec": 300,
                "target_races": picks,
            }
        return {
            "action": "single_then_exit",
            "reason": "距離下場開跑 > 16 分鐘，本輪錄製 1 筆全盤口快照後退出省額度",
            "sleep_sec": 0,
            "target_races": picks,
        }

    return {"action": "exit", "reason": "今日賽事盤口已結束", "sleep_sec": 0, "target_races": []}


def _record_snapshots_once(
    client: HKJCClient,
    archive_doc: dict[str, Any],
    target_races: list[int],
    dry_run: bool = False,
) -> int:
    meta = archive_doc["meta"]
    date_iso = meta["date"]
    vcode = meta["venue_code"]
    going_hist = meta.setdefault("going_history", [])
    added = 0

    for rno in target_races:
        r_obj = (archive_doc.get("races") or {}).get(str(rno))
        if not r_obj:
            continue
        post_str = (r_obj.get("race_info") or {}).get("scheduled_post_time_hkt") or ""
        post_dt = parse_hkt_post_dt(date_iso, post_str)
        snap = fetch_full_pool_snapshot(
            client,
            date_iso,
            vcode,
            rno,
            going_fallback=meta.get("going_initial") or "",
            scheduled_post_dt=post_dt,
        )
        if not snap:
            continue

        # 檢查場地掛牌變動
        cur_going = snap.get("going_live") or ""
        if cur_going and (not going_hist or going_hist[-1].get("going") != cur_going):
            going_hist.append({"ts_hkt": snap["ts_hkt"], "going": cur_going})

        if not dry_run:
            r_obj.setdefault("odds_snapshots", []).append(snap)
            r_obj["derived_live_signals"] = compute_derived_live_signals(r_obj)
        else:
            # dry-run 時也在記憶體預覽 compute_derived_live_signals（驗證公式不崩潰）
            tmp_race = dict(r_obj, odds_snapshots=(r_obj.get("odds_snapshots") or []) + [snap])
            compute_derived_live_signals(tmp_race)

        added += 1
        logger.info(
            "  [snapshot] R%d (%s, T%+.1fm): WIN=%d / PLA=%d / QIN=%d / QPL=%d 池額 WIN=%s",
            rno,
            snap["ts_hkt"][11:19],
            -(snap["mins_to_post"] or 0.0),
            len(snap["win"]),
            len(snap["pla"]),
            len(snap["qin"]),
            len(snap["qpl"]),
            snap["pools"].get("win_total"),
        )
    return added


def run_live_window_or_daemon(
    date_iso: Optional[str] = None,
    venue_code: Optional[str] = None,
    max_minutes: int = 13,
    is_daemon: bool = False,
    dry_run: bool = False,
) -> Optional[dict[str, Any]]:
    """執行滑動窗口高頻錄製（--mode live_window）或本機連續錄製（--mode local_daemon）。"""
    today_str = now_hkt().strftime("%Y-%m-%d")
    with HKJCClient(force_refresh=True, use_playwright_fallback=False) as client:
        if date_iso is None:
            det = detect_local_raceday_lightweight(client)
            if not det.get("is_local_meeting") or det.get("venue_code") not in ("ST", "HV"):
                logger.info("[live_window] 今日非香港本地賽馬日（僅海外轉播或休賽），安全跳過。")
                return None
            if det["date"] != today_str:
                logger.info("[live_window] 今日（%s）無本地賽事（最近本地賽馬日：%s），安全跳過。", today_str, det["date"])
                return None
            target_date = det["date"]
            target_venue = det["venue_code"]
        else:
            target_date = date_iso
            target_venue = (venue_code or "ST").upper()

        arch_path = archive_path_for(target_date, target_venue)
        if arch_path.exists():
            archive_doc = load_archive_gz(arch_path)
        else:
            logger.info("[live_window] 尚未存在 %s，自動先行補跑 pre_race...", arch_path.name)
            archive_doc = run_pre_race(
                date_iso=target_date,
                venue_code=target_venue,
                dry_run=dry_run,
                max_races_dry=2,
            )
            if not archive_doc:
                return None

        post_dts: dict[int, datetime] = {}
        for rno_str, r_obj in (archive_doc.get("races") or {}).items():
            pdt = parse_hkt_post_dt(target_date, (r_obj.get("race_info") or {}).get("scheduled_post_time_hkt") or "")
            if pdt is not None:
                post_dts[int(rno_str)] = pdt

        start_mono = time.monotonic()
        max_sec = float("inf") if is_daemon else max(15.0, float(max_minutes) * 60.0)
        total_added = 0

        while True:
            decision = decide_live_window_cadence(post_dts, now_hkt(), is_daemon=is_daemon)
            logger.info("[live_window] %s", decision["reason"])
            if decision["action"] == "exit":
                break

            t_list = decision["target_races"]
            if dry_run:
                t_list = t_list[:2]

            loop_t0 = time.monotonic()
            added_now = _record_snapshots_once(client, archive_doc, t_list, dry_run=dry_run)
            total_added += added_now

            if not dry_run and added_now > 0:
                archive_doc["meta"]["archived_modes"]["live_snapshots_count"] = sum(
                    len(r.get("odds_snapshots") or []) for r in archive_doc["races"].values()
                )
                archive_doc["meta"]["last_updated_hkt"] = now_hkt_iso()
                save_archive_gz(arch_path, archive_doc)

            if decision["action"] == "single_then_exit" or dry_run:
                break

            elapsed_total = time.monotonic() - start_mono
            if elapsed_total >= max_sec:
                logger.info("[live_window] 已達單次執行窗口上限（%d 分鐘），安全結束並存檔。", max_minutes)
                break

            sleep_target = max(5.0, float(decision["sleep_sec"]) - (time.monotonic() - loop_t0))
            if elapsed_total + sleep_target > max_sec:
                break
            time.sleep(sleep_target)

        if not dry_run and total_added > 0:
            rebuild_archive_index()
        logger.info("[live_window] 完成：本輪共寫入 %d 筆全盤口快照（dry_run=%s）。", total_added, dry_run)
        return archive_doc


# =====================================================================
# 8. 模式三：post_race（T+24h 完整對賬 ＋ Data Sanitizer ＋ 全文事件）
# =====================================================================

def reconcile_raceday_post_race(
    client: HKJCClient,
    date_iso: str,
    venue_code: str,
) -> Path:
    """對指定已完賽本地賽馬日執行完整賽後對賬、Data Sanitizer 清洗與 gzip 壓縮寫出。"""
    arch_path = archive_path_for(date_iso, venue_code)
    if arch_path.exists():
        archive_doc = load_archive_gz(arch_path)
    else:
        hist_path = HISTORY_DIR / f"{date_iso}.json"
        if hist_path.exists():
            logger.info("[post_race] 從現有 %s 建立賽前基礎歸檔骨架...", hist_path.name)
            hist_payload = json.loads(hist_path.read_text(encoding="utf-8"))
            archive_doc = _build_archive_from_history_json(hist_payload, client=client, fetch_racecard_extras=True)
        else:
            logger.info("[post_race] 本機無歷史檔，從排位表建構 %s %s 骨架...", date_iso, venue_code)
            archive_doc = run_pre_race(date_iso=date_iso, venue_code=venue_code, dry_run=False)
            if archive_doc is None:
                raise RuntimeError(f"無法建立 {date_iso} {venue_code} 歸檔骨架。")

    incidents_map = fetch_full_incidents_by_race_and_horse(client, date_iso)
    logger.info("[post_race] 已解析 %s 全日競賽事件報告（%d 條鍵值索引）", date_iso, len(incidents_map))

    races = archive_doc.get("races") or {}
    reconciled_cnt = 0
    for rno_str in sorted(races.keys(), key=lambda x: int(x)):
        rno = int(rno_str)
        r_obj = races[rno_str]
        post_time = str((r_obj.get("race_info") or {}).get("scheduled_post_time_hkt") or "")
        eligible, elig_reason = is_race_eligible_for_results(date_iso, post_time)
        if not eligible:
            logger.info("[GUARD][ARCHIVE] %s %s R%d 尚未開跑／未來賽日，跳過賽後對賬：%s", date_iso, venue_code, rno, elig_reason)
            continue

        html_res = client.fetch_html(
            LOCAL_RESULTS_URL,
            category="results",
            params={"racedate": date_iso.replace("-", "/"), "Racecourse": venue_code.upper(), "RaceNo": str(rno)},
        )
        res_parsed = parse_full_post_race_results_html(
            html_res,
            expected_date=date_iso,
            expected_race_no=rno,
            expected_venue=venue_code,
        )
        if not res_parsed:
            logger.warning("[post_race] %s %s R%d 尚無官方賽果，略過。", date_iso, venue_code, rno)
            continue

        card_horses = r_obj.get("pre_race_card") or []
        top3_check = [
            {
                "saddle_no": rr.get("saddle_no"),
                "horse_name": rr.get("horse_name"),
                "brand_no": rr.get("brand_no"),
            }
            for rr in (res_parsed.get("runners") or [])
            if isinstance(rr.get("rank"), int) and rr["rank"] <= 3
        ]
        if card_horses:
            ok_match, mismatches = verify_result_horses_match(card_horses, {"top3": top3_check})
            if not ok_match:
                logger.warning(
                    "[GUARD][ARCHIVE] %s %s R%d 馬名錯配，拒絕寫入：%s",
                    date_iso,
                    venue_code,
                    rno,
                    "; ".join(mismatches),
                )
                continue

        sec_map = fetch_race_sectionals(client, date_iso, rno)

        # 建立 pre_race_card 的馬名／烙號／馬號對照，以便精準關聯馬匹 ID 與全文事件
        card_by_sno = {int(c["saddle_no"]): c for c in (r_obj.get("pre_race_card") or [])}
        surf = (r_obj.get("race_info") or {}).get("surface") or "草地"
        going_final = res_parsed.get("going_final") or archive_doc["meta"].get("going_initial") or "好地"
        going_cat_final = sanitize_going_category(surf, going_final, "fast")

        finish_order: list[dict[str, Any]] = []
        for rr in res_parsed["runners"]:
            sno = int(rr["saddle_no"])
            card_h = card_by_sno.get(sno) or {}
            brand = rr.get("brand_no") or card_h.get("brand_no") or ""
            hname = rr.get("horse_name") or card_h.get("horse_name") or ""

            # 嚴格套用 Data Sanitizer 物理異常分段檢查（無效分段直接設為 None）
            raw_sec = (sec_map.get(brand) if brand else None) or sec_map.get(hname)
            clean_sec = None
            if is_valid_sectional(raw_sec, rr.get("beaten_lengths")):
                clean_sec = {
                    "last_400m_sec": raw_sec.get("last_400m_sec"),
                    "last_400m_rank": raw_sec.get("last_400m_rank"),
                    "last_200m_sec": raw_sec.get("last_200m_sec"),
                    "last_200m_rank": raw_sec.get("last_200m_rank"),
                }

            inc_text = (
                incidents_map.get((rno, brand))
                or incidents_map.get((rno, hname))
                or incidents_map.get((0, brand))
                or incidents_map.get((0, hname))
                or ""
            )

            finish_order.append(
                {
                    "saddle_no": sno,
                    "horse_id": card_h.get("horse_id") or "",
                    "brand_no": brand,
                    "horse_name": hname,
                    "scratched": bool(rr.get("scratched")),
                    "rank": rr.get("rank"),
                    "rank_text": rr.get("rank_text") or "",
                    "is_dead_heat": bool(rr.get("is_dead_heat")),
                    "beaten_lengths": rr.get("beaten_lengths"),
                    "finish_time": rr.get("finish_time"),
                    "running_positions": rr.get("running_positions") or [],
                    "body_weight_lb": rr.get("body_weight_lb"),
                    "win_odds_final": rr.get("win_odds_final"),
                    "sectional": clean_sec,
                    "incident_text": inc_text,
                }
            )
            # 若 pre_race_card 尚未填入體重（歷史補齊時），保留實跑當日排位體重參考
            if card_h and card_h.get("body_weight_lb") is None and rr.get("body_weight_lb") is not None:
                card_h["body_weight_lb"] = rr["body_weight_lb"]

        r_obj["post_race_result"] = {
            "reconciled_at_hkt": now_hkt_iso(),
            "going_final": going_final,
            "going_category_final": going_cat_final,
            "finish_order": finish_order,
            "dividends": res_parsed["dividends"],
        }
        r_obj["derived_live_signals"] = compute_derived_live_signals(r_obj)
        reconciled_cnt += 1

    if reconciled_cnt > 0:
        archive_doc["meta"]["archived_modes"]["post_race_reconciled"] = (reconciled_cnt == len(races))
        archive_doc["meta"]["archived_modes"]["live_snapshots_count"] = sum(
            len(r.get("odds_snapshots") or []) for r in races.values()
        )
        archive_doc["meta"]["last_updated_hkt"] = now_hkt_iso()

    nbytes = save_archive_gz(arch_path, archive_doc)
    rebuild_archive_index()
    logger.info(
        "[post_race] 對賬完成 %s %s：%d/%d 場已寫入（壓縮大小 %.1f KB -> %s）",
        date_iso,
        venue_code,
        reconciled_cnt,
        len(races),
        nbytes / 1024.0,
        arch_path,
    )
    return arch_path


def run_post_race(
    date_iso: Optional[str] = None,
    venue_code: Optional[str] = None,
) -> list[Path]:
    """檢查過去 3 天內待對賬歸檔（或指定賽馬日），執行賽後完整對賬。"""
    written: list[Path] = []
    with HKJCClient(force_refresh=False, use_playwright_fallback=False) as client:
        if date_iso:
            vcode = (venue_code or "ST").upper()
            written.append(reconcile_raceday_post_race(client, date_iso, vcode))
            return written

        today_d = now_hkt().date()
        targets: list[tuple[str, str]] = []
        for gz_path in sorted(LIVE_ARCHIVE_DIR.glob("*/*.json.gz")):
            try:
                doc = load_archive_gz(gz_path)
            except Exception:
                continue
            meta = doc.get("meta") or {}
            d_str = str(meta.get("date") or "")
            v_str = str(meta.get("venue_code") or "").upper()
            if not d_str or v_str not in ("ST", "HV"):
                continue
            try:
                age = (today_d - date.fromisoformat(d_str)).days
            except Exception:
                continue
            if not (0 <= age <= 3):
                continue

            races = doc.get("races") or {}
            is_done = bool((meta.get("archived_modes") or {}).get("post_race_reconciled"))
            missing_incident = any(
                not any((rr.get("incident_text") or "") for rr in ((r.get("post_race_result") or {}).get("finish_order") or []))
                for r in races.values()
            )
            if (not is_done) or missing_incident:
                targets.append((d_str, v_str))

        if not targets:
            logger.info("[post_race] 過去 3 天內無待對賬或缺競賽事件之賽馬日歸檔，安全跳過。")
            return written

        for d_str, v_str in targets:
            written.append(reconcile_raceday_post_race(client, d_str, v_str))
    return written


def fetch_and_save_fixtures_2026_27(
    start_date: str = "2026-12-12",
    end_date: str = "2027-07-31",
) -> dict[str, Any]:
    """從馬會官方 Fixture.aspx 抓取 2026/27 餘下本地賽馬日，與 2027 法定假期保底日期合併並存為 fixtures_2026_27.json。"""
    months = [(2026, 12), (2027, 1), (2027, 2), (2027, 3), (2027, 4), (2027, 5), (2027, 6), (2027, 7)]
    merged: dict[str, dict[str, Any]] = {}

    with HKJCClient(force_refresh=False, use_playwright_fallback=False) as client:
        for yr, mo in months:
            html = client.fetch_html(
                FIXTURE_URL,
                category="racecard",
                params={"CalYear": str(yr), "CalMonth": f"{mo:02d}"},
            )
            soup = BeautifulSoup(html, "lxml")
            cal = soup.select_one("table.calendar") or next(
                (t for t in soup.find_all("table") if "星期日" in t.get_text()),
                None,
            )
            if not cal:
                continue

            for td in cal.find_all("td"):
                alts = [(img.get("alt") or "").upper() for img in td.find_all("img")]
                srcs = [(img.get("src") or "").lower() for img in td.find_all("img")]
                vcode = (
                    "ST"
                    if ("ST" in alts or any("st.gif" in s for s in srcs))
                    else ("HV" if ("HV" in alts or any("hv.gif" in s for s in srcs)) else None)
                )
                if vcode not in ("ST", "HV"):
                    continue
                m_day = re.match(r"^\s*(\d{1,2})\b", td.get_text(" ", strip=True))
                if not m_day:
                    continue
                d_obj = date(yr, mo, int(m_day.group(1)))
                d_str = d_obj.isoformat()
                if not (start_date <= d_str <= end_date):
                    continue

                mtype = (
                    "黃昏賽"
                    if (any("dusk" in s or "twilight" in s for s in srcs) or "T" in alts)
                    else ("夜賽" if ("N" in alts or any("night.gif" in s for s in srcs)) else "日賽")
                )
                wd = d_obj.weekday()  # 0=Mon..6=Sun; Wed=2, Sat=5, Sun=6
                is_non_std = wd not in (2, 5, 6)
                fb_note = (HOLIDAY_FALLBACK_2027.get(d_str) or {}).get("note") or OFFICIAL_SPECIAL_NOTES.get(d_str) or ""
                merged[d_str] = {
                    "date": d_str,
                    "month": mo,
                    "day": int(d_str.split("-")[2]),
                    "weekday": WEEKDAY_ZH[wd],
                    "venue_code": vcode,
                    "venue_name": VENUE_CODE_TO_ZH.get(vcode, vcode),
                    "meeting_type": mtype,
                    "is_non_standard_day": is_non_std,
                    "needs_wed_day_window": bool(wd == 2 and mtype in ("日賽", "黃昏賽")),
                    "source": "hkjc_official",
                    "note": fb_note,
                }

    # 與 2027 法定假期核心保底日期做聯集合併（避免官方尚待公佈或調整）
    for d_str, info in HOLIDAY_FALLBACK_2027.items():
        if not (start_date <= d_str <= end_date) or d_str in merged:
            continue
        d_obj = date.fromisoformat(d_str)
        wd = d_obj.weekday()
        vcode = info["venue_code"]
        mtype = info["meeting_type"]
        merged[d_str] = {
            "date": d_str,
            "month": d_obj.month,
            "day": d_obj.day,
            "weekday": WEEKDAY_ZH[wd],
            "venue_code": vcode,
            "venue_name": VENUE_CODE_TO_ZH.get(vcode, vcode),
            "meeting_type": mtype,
            "is_non_standard_day": wd not in (2, 5, 6),
            "needs_wed_day_window": bool(wd == 2 and mtype in ("日賽", "黃昏賽")),
            "source": "holiday_fallback",
            "note": info["note"],
        }

    fixtures_list = [merged[k] for k in sorted(merged.keys())]
    non_std_list = [f for f in fixtures_list if f["is_non_standard_day"]]
    wed_day_list = [f for f in fixtures_list if f["needs_wed_day_window"]]

    payload = {
        "season": "2026-27",
        "range": {"start": start_date, "end": end_date},
        "updated_at_hkt": now_hkt_iso(),
        "total_racedays": len(fixtures_list),
        "non_standard_count": len(non_std_list),
        "wed_day_or_twilight_count": len(wed_day_list),
        "non_standard_dates": non_std_list,
        "wed_day_or_twilight_dates": wed_day_list,
        "fixtures": fixtures_list,
    }
    LIVE_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    FIXTURES_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "[fetch_fixtures] 已儲存 %s：共 %d 個本地賽馬日（非三／六／日特別日 %d 個，週三日／黃昏賽 %d 個）",
        FIXTURES_PATH,
        len(fixtures_list),
        len(non_std_list),
        len(wed_day_list),
    )
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="HKJC 賽前＋T-5全盤口＋賽後T+24h 持續數據歸檔器")
    parser.add_argument(
        "--mode",
        required=True,
        choices=["pre_race", "live_window", "post_race", "local_daemon", "fetch_fixtures"],
        help="執行模式：pre_race / live_window / post_race / local_daemon / fetch_fixtures",
    )
    parser.add_argument("--date", type=str, default=None, help="指定賽馬日（YYYY-MM-DD）")
    parser.add_argument("--venue", type=str, default=None, help="指定馬場（ST 或 HV）")
    parser.add_argument("--max-minutes", type=int, default=13, help="live_window 最大執行分鐘數（預設 13）")
    parser.add_argument("--dry-run", action="store_true", help="測試模式（不覆寫正式 data/live_archive/）")
    args = parser.parse_args()

    if args.mode == "fetch_fixtures":
        fetch_and_save_fixtures_2026_27()
    elif args.mode == "pre_race":
        run_pre_race(date_iso=args.date, venue_code=args.venue, dry_run=args.dry_run)
    elif args.mode == "live_window":
        run_live_window_or_daemon(
            date_iso=args.date,
            venue_code=args.venue,
            max_minutes=args.max_minutes,
            is_daemon=False,
            dry_run=args.dry_run,
        )
    elif args.mode == "local_daemon":
        run_live_window_or_daemon(
            date_iso=args.date,
            venue_code=args.venue,
            max_minutes=600,
            is_daemon=True,
            dry_run=args.dry_run,
        )
    elif args.mode == "post_race":
        run_post_race(date_iso=args.date, venue_code=args.venue)


if __name__ == "__main__":
    main()
