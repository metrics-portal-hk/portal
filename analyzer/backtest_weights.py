"""HKJC 模型權重比例背景回測與網格搜索（Grid Search）腳本。

特色：
1. 載入今日（2026-12-09 跑馬地全 9 場）與自動偵測對上兩個香港本地賽馬日（嚴格排除海外轉播賽）。
2. 嚴格防未來資料洩漏（Zero Data Leakage）：
   - 針對每一個歷史賽馬日 D，僅使用 date < D 的過往賽績、試閘與快跳紀錄計算特徵分。
   - 該馬當日評分僅採用其賽前背負的當場評分（絕不取名次／時間／賽後新評分）。
3. 測試方案 A–D 與方案 E（5% 步進網格搜索），輸出完整中文對比報告與各場命中明細。

使用方式：
    py analyzer/backtest_weights.py
    py analyzer/backtest_weights.py --skip-scrape   # 僅使用既有 data/backtest_cache/ 重跑回測
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scraper.analytics.feature_scorer import DEFAULT_SOFTMAX_TEMP, compute_race_model_features
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, forecast_race_pace
from scraper.config import DATA_DIR, HISTORY_DIR, LOCAL_RESULTS_URL, VENUE_CODE_TO_ZH, VENUE_ZH_TO_CODE
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import fetch_horse_profile, parse_beaten_lengths
from scraper.parsers.racecard_parser import normalize_going
from scraper.parsers.results_parser import parse_local_results_html
from scraper.parsers.standard_time_parser import StandardTimeTable
from scraper.parsers.workout_parser import fetch_horse_workouts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("hkjc_backtest")

BACKTEST_CACHE_DIR = DATA_DIR / "backtest_cache"
STAKE_PER_BET = 100.0  # 每注 $100 平注
LONGSHOT_EV_THRESHOLD = 0.15
LONGSHOT_MIN_ODDS = 6.0

FEATURE_KEYS = ("rating", "form", "going", "pace_matrix", "trackwork", "draw_distance")
FEATURE_LABELS = ("評分優勢", "近6仗勢頭", "擅長場地", "場地×步速", "試閘快跳", "檔位同程")

FIXED_SCHEMES: list[tuple[str, tuple[int, int, int, int, int, int]]] = [
    ("方案 A（著重評分）", (35, 20, 15, 10, 10, 10)),
    ("方案 B（著重近況）", (15, 30, 10, 10, 25, 10)),
    ("方案 C（著重場地）", (10, 10, 25, 25, 15, 15)),
    ("方案 D（舊均衡）", (15, 15, 20, 20, 15, 15)),
]

TAU_EXPERIMENT_SCHEMES: list[tuple[str, tuple[int, int, int, int, int, int]]] = FIXED_SCHEMES + [
    ("方案 F（實戰優選改良版）", (30, 35, 15, 10, 5, 5)),
]


def _parse_int(raw: str) -> Optional[int]:
    m = re.search(r"-?\d+", (raw or "").replace(",", ""))
    return int(m.group(0)) if m else None


def _parse_float(raw: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", (raw or "").replace(",", ""))
    return float(m.group(0)) if m else None


def _clean_horse_name(raw: str) -> str:
    return re.sub(r"\s*\([A-Z0-9]+\)\s*$", "", (raw or "").strip())


def discover_previous_local_racedays(
    client: HKJCClient,
    anchor_date: str = "2026-12-09",
    count: int = 2,
) -> list[dict[str, Any]]:
    """從 HKJC localresults 頁面自動偵測 anchor_date 之前最近的 N 個香港本地賽馬日（嚴格限定 ST/HV）。"""
    html = client.fetch_html(
        LOCAL_RESULTS_URL,
        category="results",
        params={"racedate": anchor_date.replace("-", "/"), "Racecourse": "HV", "RaceNo": "1"},
        ttl_sec=3600,
    )
    soup = BeautifulSoup(html, "lxml")
    select = soup.select_one("select#selectId")
    candidate_dates: list[str] = []

    if select:
        for opt in select.find_all("option"):
            txt = opt.get_text(strip=True)
            m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", txt)
            if m:
                iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                if iso < anchor_date and iso not in candidate_dates:
                    candidate_dates.append(iso)

    found: list[dict[str, Any]] = []
    for dstr in candidate_dates:
        if len(found) >= count:
            break
        logger.info("探測候選歷史日期是否為香港本地賽馬日：%s", dstr)
        rdate_slash = dstr.replace("-", "/")
        # 依序試 ST 或 HV（先不帶 Racecourse 讓 HKJC 自動開該日第 1 場）
        page_html = client.fetch_html(
            LOCAL_RESULTS_URL,
            category="results",
            params={"racedate": rdate_slash},
            ttl_sec=7 * 24 * 3600,
        )
        if not page_html or "沒有相關資料" in page_html:
            continue

        psoup = BeautifulSoup(page_html, "lxml")
        # 從頂部場次條擷取本地場次連結（嚴格限定 Racecourse=ST 或 HV）
        local_races: dict[int, str] = {}
        for a in psoup.find_all("a", href=True):
            href = a["href"]
            if "localresults" in href.lower() and "raceno=" in href.lower():
                qs = parse_qs(urlparse(href).query)
                rd = (qs.get("racedate") or qs.get("RaceDate") or [""])[0].replace("/", "-")
                vc = (qs.get("Racecourse") or qs.get("racecourse") or [""])[0].upper()
                rno = (qs.get("RaceNo") or qs.get("raceno") or [""])[0]
                if rd == dstr and vc in ("ST", "HV") and rno.isdigit():
                    local_races[int(rno)] = vc

        # 檢查目前頁面本身是不是本地第 1 場
        top_text = psoup.get_text(" ", strip=True)[:3000]
        dd_mm_yyyy = f"{dstr[8:10]}/{dstr[5:7]}/{dstr[0:4]}"
        if dd_mm_yyyy not in top_text:
            continue

        venue_code = ""
        if local_races:
            venue_code = next(iter(local_races.values()))
        elif "沙田:" in top_text:
            venue_code = "ST"
        elif "跑馬地:" in top_text:
            venue_code = "HV"

        if venue_code not in ("ST", "HV"):
            logger.info("  -> %s 非本地賽事（可能為海外轉播賽），略過。", dstr)
            continue

        max_rno = max(local_races.keys()) if local_races else 1
        # 補齊 1..max_rno（目前頁面所在第 1 場不會出現在連結內）
        race_nos = list(range(1, max_rno + 1))
        logger.info("  -> 鎖定本地賽馬日：%s %s（共 %d 場）", dstr, VENUE_CODE_TO_ZH[venue_code], len(race_nos))
        found.append(
            {
                "date": dstr,
                "venue_code": venue_code,
                "venue_name": VENUE_CODE_TO_ZH[venue_code],
                "race_nos": race_nos,
            }
        )

    return found


def parse_historical_race_page(
    html: str,
    race_date: str,
    venue_code: str,
    race_no: int,
) -> Optional[dict[str, Any]]:
    """從單場 localresults HTML 解析場次條件、全部參賽馬（含 horse_id、檔位、負磅、終賠）及派彩。"""
    parsed_res = parse_local_results_html(html, expected_date=race_date, expected_race_no=race_no)
    if not parsed_res.get("is_finished"):
        return None

    soup = BeautifulSoup(html, "lxml")
    tables = soup.find_all("table")

    # 解析賽事條件表（班次、途程、評分區間、場地狀況、賽名、草地/全天候）
    race_class = "第四班"
    distance_m = 1200
    rating_band = ""
    going = "好地"
    going_category = "fast"
    race_name = f"第 {race_no} 場"
    surface = "草地"

    meta_text = ""
    for tbl in tables[:3]:
        txt = tbl.get_text(" | ", strip=True)
        if re.search(rf"第\s*{race_no}\s*場\s*\(\d+\)", txt):
            meta_text = txt
            rows = tbl.find_all("tr")
            if len(rows) >= 4:
                r_name_cells = [c.get_text(" ", strip=True) for c in rows[3].find_all("td")]
                if r_name_cells and r_name_cells[0]:
                    race_name = r_name_cells[0]
            break

    m_cls = re.search(r"(第[一二三四五]班|一級賽|二級賽|三級賽|四歲馬經典賽事|新馬賽|讓賽)", meta_text)
    if m_cls:
        race_class = m_cls.group(1)

    m_dist = re.search(r"(\d{3,4})\s*米", meta_text)
    if m_dist:
        distance_m = int(m_dist.group(1))

    m_band = re.search(r"\((\d+-\d+|\d+\+)\)", meta_text)
    if m_band:
        rating_band = m_band.group(1)

    m_going = re.search(r"場地狀況\s*[:：]\s*\|\s*([^|\n]+)", meta_text)
    if m_going:
        going, going_category = normalize_going(m_going.group(1))

    if "全天候" in meta_text or "泥地" in meta_text:
        surface = "全天候"

    # 解析全部馬匹（含 horse_id、檔位、負磅、騎師、練馬師、終賠、名次）
    result_table = None
    for tbl in tables:
        first_row = tbl.find("tr")
        if not first_row:
            continue
        hdrs = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in first_row.find_all(["th", "td"])]
        if "名次" in hdrs and "馬號" in hdrs and "獨贏賠率" in hdrs:
            result_table = tbl
            break

    if result_table is None:
        return None

    rows = result_table.find_all("tr")
    headers = [re.sub(r"\s+", "", c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
    col_idx = {h: i for i, h in enumerate(headers)}

    def get_col(cells: list[Any], *names: str) -> str:
        for n in names:
            idx = col_idx.get(n)
            if idx is not None and idx < len(cells):
                return cells[idx].get_text(" ", strip=True)
        return ""

    runners_out: list[dict[str, Any]] = []
    for row in rows[1:]:
        cells = row.find_all("td")
        if len(cells) < 10:
            continue
        saddle_no = _parse_int(get_col(cells, "馬號"))
        if saddle_no is None:
            continue

        rank_raw = get_col(cells, "名次")
        scratched = any(k in rank_raw for k in ("退出", "WV", "WX", "DNF", "FE", "UR"))
        rank = _parse_int(rank_raw) if re.match(r"^\d+(\s*平頭)?$", rank_raw.strip()) else None

        horse_name = _clean_horse_name(get_col(cells, "馬名"))
        horse_id = ""
        for a in row.find_all("a", href=True):
            if "horseid=" in a["href"].lower():
                qs = parse_qs(urlparse(a["href"]).query)
                horse_id = (qs.get("horseid") or qs.get("HorseId") or [""])[0]
                break

        win_odds = _parse_float(get_col(cells, "獨贏賠率"))
        weight_lb = _parse_int(get_col(cells, "實際負磅"))
        draw = _parse_int(get_col(cells, "檔位"))
        jockey = get_col(cells, "騎師")
        trainer = get_col(cells, "練馬師")
        beaten_lengths = parse_beaten_lengths(get_col(cells, "頭馬距離"), rank)
        finish_time = get_col(cells, "完成時間")

        runners_out.append(
            {
                "saddle_no": saddle_no,
                "horse_id": horse_id,
                "horse_name": horse_name,
                "draw": draw,
                "weight_lb": weight_lb,
                "jockey": jockey,
                "trainer": trainer,
                "scratched": scratched or (win_odds is None and rank is None),
                "win_odds": win_odds,
                "actual_result": {
                    "rank": rank,
                    "rank_text": rank_raw,
                    "beaten_lengths": beaten_lengths,
                    "finish_time": finish_time if finish_time not in ("-", "---") else None,
                    "win_odds": win_odds,
                },
            }
        )

    runners_out.sort(key=lambda x: x["saddle_no"])
    return {
        "race_no": race_no,
        "race_name": race_name,
        "race_class": race_class,
        "rating_band": rating_band,
        "distance_m": distance_m,
        "surface": surface,
        "going": going,
        "going_category": going_category,
        "is_finished": True,
        "actual_result": {
            "top3": parsed_res["top3"],
            "dividends": parsed_res["dividends"],
        },
        "runners": runners_out,
    }


def build_or_load_historical_raceday(
    client: HKJCClient,
    race_date: str,
    venue_code: str,
    race_nos: list[int],
    std_times: StandardTimeTable,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """抓取並建構單個歷史賽馬日的無洩漏回測資料集，存於 data/backtest_cache/。"""
    BACKTEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = BACKTEST_CACHE_DIR / f"{race_date}_{venue_code}.json"

    if cache_file.exists() and not force_rebuild:
        logger.info("載入既有回測快取：%s", cache_file.name)
        return json.loads(cache_file.read_text(encoding="utf-8"))

    logger.info("開始建立無洩漏回測數據：%s %s（共 %d 場）", race_date, VENUE_CODE_TO_ZH[venue_code], len(race_nos))
    races_out: list[dict[str, Any]] = []
    horse_mem: dict[str, dict[str, Any]] = {}

    for rno in race_nos:
        logger.info("  [%s] 抓取第 %d 場賽果與馬匹資料...", race_date, rno)
        html = client.fetch_html(
            LOCAL_RESULTS_URL,
            category="results",
            params={
                "racedate": race_date.replace("-", "/"),
                "Racecourse": venue_code,
                "RaceNo": str(rno),
            },
            ttl_sec=30 * 24 * 3600,
        )
        parsed = parse_historical_race_page(html, race_date, venue_code, rno)
        if not parsed:
            logger.warning("  [%s] 第 %d 場解析無效，略過。", race_date, rno)
            continue

        horses_out: list[dict[str, Any]] = []
        past_runs_by_horse: dict[str, list[dict[str, Any]]] = {}

        for runner in parsed["runners"]:
            hid = runner["horse_id"]
            hname = runner["horse_name"]
            if hid and hid in horse_mem:
                prof, wk = horse_mem[hid]["prof"], horse_mem[hid]["wk"]
            else:
                try:
                    prof = fetch_horse_profile(client, hid)
                except Exception as exc:
                    logger.warning("    抓取 %s 往績失敗：%s", hname, exc)
                    prof = {"current_rating": None, "season_start_rating": None, "last_win_rating": None, "past_runs": []}
                try:
                    wk = fetch_horse_workouts(client, hid, horse_name=hname)
                except Exception as exc:
                    logger.warning("    抓取 %s 晨操失敗：%s", hname, exc)
                    wk = {"barrier_trials": [], "fast_gallops": []}
                if hid:
                    horse_mem[hid] = {"prof": prof, "wk": wk}

            all_runs = prof.get("past_runs") or []

            # 關鍵防洩漏規則：只取嚴格早於 race_date 的過往賽績、試閘與快跳！
            pre_runs = [r for r in all_runs if r.get("date") and r["date"] < race_date]
            pre_trials = [t for t in (wk.get("barrier_trials") or []) if t.get("date") and t["date"] < race_date]
            pre_gallops = [g for g in (wk.get("fast_gallops") or []) if g.get("date") and g["date"] < race_date]

            # 當日賽前評分：優先從當日賽事列讀取賽前官方評分（絕不使用賽後評分或當日名次）
            same_day_row = next((r for r in all_runs if r.get("date") == race_date), None)
            rtg_on_day = (same_day_row or {}).get("rating")
            if rtg_on_day is None and pre_runs:
                rtg_on_day = pre_runs[0].get("rating")
            if rtg_on_day is None:
                rtg_on_day = prof.get("current_rating")

            enriched_runs = enrich_runs_with_pace(pre_runs, std_times)
            past_runs_by_horse[hid or str(runner["saddle_no"])] = enriched_runs

            last_win_rtg = next(
                (r["rating"] for r in enriched_runs if r.get("rank") == 1 and r.get("rating") is not None),
                None,
            )
            diff_last_win = (
                (rtg_on_day - last_win_rtg)
                if isinstance(rtg_on_day, int) and isinstance(last_win_rtg, int)
                else None
            )

            horses_out.append(
                {
                    "saddle_no": runner["saddle_no"],
                    "horse_id": hid,
                    "horse_name": hname,
                    "draw": runner["draw"],
                    "weight_lb": runner["weight_lb"],
                    "jockey": runner["jockey"],
                    "trainer": runner["trainer"],
                    "scratched": runner["scratched"],
                    "win_odds": runner["win_odds"],
                    "actual_result": runner["actual_result"],
                    "rating": {
                        "current": rtg_on_day,
                        "last_win_rating": last_win_rtg,
                        "diff_from_last_win": diff_last_win,
                    },
                    "running_style": analyze_running_style(enriched_runs),
                    "going_stats": analyze_going_stats(enriched_runs),
                    "going_pace_matrix": build_going_pace_matrix(enriched_runs),
                    "recent_runs": enriched_runs[:6],
                    "barrier_trials": pre_trials[:3],
                    "fast_gallops": pre_gallops[:5],
                    "model_features": {},
                }
            )

        pace_forecast = forecast_race_pace(horses_out)
        race_meta = {
            "venue_code": venue_code,
            "distance_m": parsed["distance_m"],
            "surface": parsed["surface"],
            "going_category": parsed["going_category"],
        }
        compute_race_model_features(horses_out, race_meta, pace_forecast, past_runs_by_horse)

        races_out.append(
            {
                "race_no": parsed["race_no"],
                "race_name": parsed["race_name"],
                "race_class": parsed["race_class"],
                "distance_m": parsed["distance_m"],
                "surface": parsed["surface"],
                "going": parsed["going"],
                "going_category": parsed["going_category"],
                "is_finished": True,
                "actual_result": parsed["actual_result"],
                "horses": horses_out,
            }
        )

    dataset = {
        "raceday": {
            "date": race_date,
            "venue_code": venue_code,
            "venue_name": VENUE_CODE_TO_ZH[venue_code],
            "total_races": len(races_out),
        },
        "races": races_out,
    }
    cache_file.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("已寫入回測快取：%s（共 %d 場）", cache_file, len(races_out))
    return dataset


def load_today_dataset(anchor_date: str = "2026-12-09") -> dict[str, Any]:
    """讀取本日（2026-12-09）完整 9 場已完賽資料，並再次核對所有場次均已完賽與具備開跑終賠。"""
    src = HISTORY_DIR / f"{anchor_date}.json"
    if not src.exists():
        raise FileNotFoundError(f"找不到本日數據：{src}")
    data = json.loads(src.read_text(encoding="utf-8"))
    finished = [r for r in (data.get("races") or []) if r.get("is_finished")]
    if len(finished) < len(data.get("races") or []):
        raise RuntimeError(f"本日 {anchor_date} 尚有未完賽場次，請先更新賽果。")
    return data


def _extract_fast_race_records(datasets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """將多日賽馬資料預萃取為緊湊數值結構，供數萬組 Grid Search 毫秒級高速運算。"""
    records: list[dict[str, Any]] = []
    for ds in datasets:
        rd = ds["raceday"]
        for race in ds.get("races") or []:
            if not race.get("is_finished") or not race.get("actual_result"):
                continue
            going_cat = race.get("going_category") or "fast"
            is_slow = going_cat == "slow"
            actual = race["actual_result"]
            top3 = actual.get("top3") or []
            winner_saddles = {x["saddle_no"] for x in top3 if x.get("rank") == 1}
            top3_saddles = {x["saddle_no"] for x in top3}

            # 每 $100 平注之獨贏與位置派彩
            win_payout_100: dict[int, float] = {}
            for d in (actual.get("dividends") or {}).get("win") or []:
                if d.get("saddle_no") is not None and d.get("payout_per_10") is not None:
                    win_payout_100[int(d["saddle_no"])] = float(d["payout_per_10"]) * (STAKE_PER_BET / 10.0)
            for w in top3:
                if w.get("rank") == 1 and w["saddle_no"] not in win_payout_100 and w.get("win_odds"):
                    win_payout_100[w["saddle_no"]] = float(w["win_odds"]) * STAKE_PER_BET

            place_payout_100: dict[int, float] = {}
            for d in (actual.get("dividends") or {}).get("place") or []:
                if d.get("saddle_no") is not None and d.get("payout_per_10") is not None:
                    place_payout_100[int(d["saddle_no"])] = float(d["payout_per_10"]) * (STAKE_PER_BET / 10.0)

            active_horses = []
            for h in race.get("horses") or []:
                if h.get("scratched"):
                    continue
                f = h.get("model_features") or {}
                feats = (
                    float(f.get("rating_score", 50.0)),
                    float(f.get("form_score", 50.0)),
                    float(f.get("going_slow_score", 50.0) if is_slow else f.get("going_fast_score", 50.0)),
                    float(
                        f.get("pace_matrix_slow_going_score", 50.0)
                        if is_slow
                        else f.get("pace_matrix_fast_going_score", 50.0)
                    ),
                    float(f.get("trackwork_score", 50.0)),
                    float(f.get("draw_distance_score", 50.0)),
                )
                sno = int(h["saddle_no"])
                odds = h.get("win_odds")
                odds_val = float(odds) if isinstance(odds, (int, float)) and odds > 1.0 else None
                active_horses.append(
                    {
                        "saddle_no": sno,
                        "horse_name": h.get("horse_name", ""),
                        "feats": feats,
                        "odds": odds_val,
                        "is_winner": sno in winner_saddles,
                        "is_top3": sno in top3_saddles,
                        "actual_rank": (h.get("actual_result") or {}).get("rank"),
                        "win_payout_100": win_payout_100.get(sno, 0.0),
                        "place_payout_100": place_payout_100.get(sno, 0.0),
                    }
                )

            if active_horses:
                records.append(
                    {
                        "date": rd["date"],
                        "venue_name": rd["venue_name"],
                        "race_no": race["race_no"],
                        "race_name": race.get("race_name", ""),
                        "top3": top3,
                        "horses": active_horses,
                    }
                )
    return records


def evaluate_weights_on_races(
    race_records: list[dict[str, Any]],
    weights_pct: tuple[int, int, int, int, int, int],
    temperature: float = DEFAULT_SOFTMAX_TEMP,
    collect_details: bool = False,
    min_ev_win_prob: float = 0.0,
    max_ev_odds: Optional[float] = None,
) -> dict[str, Any]:
    """計算指定權重組合於一組賽事上的所有回測指標（支援最低勝率與賠率上限雙重過濾）。"""
    w0, w1, w2, w3, w4, w5 = (x / 100.0 for x in weights_pct)
    inv_t = 1.0 / temperature

    total_races = len(race_records)
    top1_win_hits = 0
    top1_place_hits = 0
    top3_cover_win = 0
    top1_stake = 0.0
    top1_win_payout = 0.0
    top1_place_payout = 0.0

    ev_bets = 0
    ev_win_hits = 0
    ev_top3_hits = 0
    ev_stake = 0.0
    ev_payout = 0.0

    ls_bets = 0
    ls_win_hits = 0
    ls_top3_hits = 0
    ls_stake = 0.0
    ls_payout = 0.0

    details: list[dict[str, Any]] = []

    for rec in race_records:
        horses = rec["horses"]
        scores = []
        for h in horses:
            f0, f1, f2, f3, f4, f5 = h["feats"]
            scores.append(w0 * f0 + w1 * f1 + w2 * f2 + w3 * f3 + w4 * f4 + w5 * f5)

        max_s = max(scores)
        exps = [math.exp((s - max_s) * inv_t) for s in scores]
        sum_e = sum(exps)
        probs = [e / sum_e for e in exps]

        # 依模型勝率排序
        order = sorted(range(len(horses)), key=lambda i: probs[i], reverse=True)
        top1_idx = order[0]
        top3_indices = order[:3]

        h_top1 = horses[top1_idx]
        top1_stake += STAKE_PER_BET
        if h_top1["is_winner"]:
            top1_win_hits += 1
            top1_win_payout += h_top1["win_payout_100"]
        if h_top1["is_top3"]:
            top1_place_hits += 1
            top1_place_payout += h_top1["place_payout_100"]
        if any(horses[i]["is_winner"] for i in top3_indices):
            top3_cover_win += 1

        race_ev_hits = []
        race_ev_top3 = []
        race_ls_hits = []

        for idx, h in enumerate(horses):
            odds = h["odds"]
            if odds is None:
                continue
            prob = probs[idx]
            ev = prob * odds - 1.0

            passes_prob = prob >= min_ev_win_prob
            passes_odds = (max_ev_odds is None) or (odds <= max_ev_odds)

            if ev > 0.0 and passes_prob and passes_odds:
                ev_bets += 1
                ev_stake += STAKE_PER_BET
                if h["is_winner"]:
                    ev_win_hits += 1
                    ev_payout += h["win_payout_100"]
                    if collect_details:
                        race_ev_hits.append((h, ev, prob))
                if h["is_top3"]:
                    ev_top3_hits += 1
                    if collect_details:
                        race_ev_top3.append((h, ev, prob))

                if ev >= LONGSHOT_EV_THRESHOLD and odds >= LONGSHOT_MIN_ODDS:
                    ls_bets += 1
                    ls_stake += STAKE_PER_BET
                    if h["is_winner"]:
                        ls_win_hits += 1
                        ls_payout += h["win_payout_100"]
                        if collect_details:
                            race_ls_hits.append((h, ev, prob))
                    if h["is_top3"]:
                        ls_top3_hits += 1

        if collect_details:
            details.append(
                {
                    "date": rec["date"],
                    "race_no": rec["race_no"],
                    "race_name": rec["race_name"],
                    "actual_top3": rec["top3"],
                    "top1": {
                        "saddle_no": h_top1["saddle_no"],
                        "horse_name": h_top1["horse_name"],
                        "prob": probs[top1_idx],
                        "odds": h_top1["odds"],
                        "actual_rank": h_top1["actual_rank"],
                        "is_winner": h_top1["is_winner"],
                        "is_top3": h_top1["is_top3"],
                        "win_payout_100": h_top1["win_payout_100"],
                        "place_payout_100": h_top1["place_payout_100"],
                    },
                    "top3_picks": [
                        {
                            "saddle_no": horses[i]["saddle_no"],
                            "horse_name": horses[i]["horse_name"],
                            "prob": probs[i],
                            "actual_rank": horses[i]["actual_rank"],
                        }
                        for i in top3_indices
                    ],
                    "ev_win_hits": [
                        {
                            "saddle_no": h["saddle_no"],
                            "horse_name": h["horse_name"],
                            "odds": h["odds"],
                            "ev": ev_v,
                            "win_payout_100": h["win_payout_100"],
                        }
                        for h, ev_v, _ in race_ev_hits
                    ],
                    "ev_top3_hits": [
                        {
                            "saddle_no": h["saddle_no"],
                            "horse_name": h["horse_name"],
                            "actual_rank": h["actual_rank"],
                            "odds": h["odds"],
                            "ev": ev_v,
                            "place_payout_100": h["place_payout_100"],
                        }
                        for h, ev_v, _ in race_ev_top3
                    ],
                    "ls_win_hits": [
                        {
                            "saddle_no": h["saddle_no"],
                            "horse_name": h["horse_name"],
                            "odds": h["odds"],
                            "ev": ev_v,
                            "win_payout_100": h["win_payout_100"],
                        }
                        for h, ev_v, _ in race_ls_hits
                    ],
                }
            )

    def _roi(stake: float, payout: float) -> float:
        return ((payout - stake) / stake) * 100.0 if stake > 0 else 0.0

    return {
        "weights_pct": weights_pct,
        "total_races": total_races,
        "top1_win_hits": top1_win_hits,
        "top1_win_rate": (top1_win_hits / total_races * 100.0) if total_races else 0.0,
        "top1_win_roi": _roi(top1_stake, top1_win_payout),
        "top1_win_stake": top1_stake,
        "top1_win_payout": round(top1_win_payout, 1),
        "top1_place_hits": top1_place_hits,
        "top1_place_rate": (top1_place_hits / total_races * 100.0) if total_races else 0.0,
        "top1_place_roi": _roi(top1_stake, top1_place_payout),
        "top3_cover_win": top3_cover_win,
        "top3_cover_win_rate": (top3_cover_win / total_races * 100.0) if total_races else 0.0,
        "ev_bets": ev_bets,
        "ev_win_hits": ev_win_hits,
        "ev_top3_hits": ev_top3_hits,
        "ev_stake": ev_stake,
        "ev_payout": round(ev_payout, 1),
        "ev_roi": _roi(ev_stake, ev_payout),
        "ls_bets": ls_bets,
        "ls_win_hits": ls_win_hits,
        "ls_top3_hits": ls_top3_hits,
        "ls_stake": ls_stake,
        "ls_payout": round(ls_payout, 1),
        "ls_roi": _roi(ls_stake, ls_payout),
        "details": details if collect_details else None,
    }


def generate_grid_weights(step: int = 5, min_w: int = 0, max_w: int = 100) -> list[tuple[int, int, int, int, int, int]]:
    """產生所有總和為 100% 且步進為 step% 的 6 維權重組合。"""
    combos: list[tuple[int, int, int, int, int, int]] = []
    units = 100 // step
    min_u = min_w // step
    max_u = max_w // step

    for a in range(min_u, min(max_u, units) + 1):
        rem1 = units - a
        for b in range(min_u, min(max_u, rem1) + 1):
            rem2 = rem1 - b
            for c in range(min_u, min(max_u, rem2) + 1):
                rem3 = rem2 - c
                for d in range(min_u, min(max_u, rem3) + 1):
                    rem4 = rem3 - d
                    for e in range(min_u, min(max_u, rem4) + 1):
                        f = rem4 - e
                        if min_u <= f <= max_u:
                            combos.append((a * step, b * step, c * step, d * step, e * step, f * step))
    return combos


def run_grid_search(
    race_records: list[dict[str, Any]],
    combos: list[tuple[int, int, int, int, int, int]],
    min_ev_bets: int = 10,
) -> dict[str, Any]:
    """執行網格搜索，找出正值博率策略 ROI 最高與首選獨贏 ROI 最高的最佳權重。"""
    best_ev: Optional[dict[str, Any]] = None
    best_top1: Optional[dict[str, Any]] = None

    for w in combos:
        res = evaluate_weights_on_races(race_records, w, collect_details=False)
        if res["ev_bets"] >= min_ev_bets:
            if best_ev is None or (
                res["ev_roi"],
                res["top1_win_roi"],
                res["top3_cover_win_rate"],
            ) > (
                best_ev["ev_roi"],
                best_ev["top1_win_roi"],
                best_ev["top3_cover_win_rate"],
            ):
                best_ev = res

        if best_top1 is None or (
            res["top1_win_roi"],
            res["top1_win_hits"],
            res["ev_roi"],
        ) > (
            best_top1["top1_win_roi"],
            best_top1["top1_win_hits"],
            best_top1["ev_roi"],
        ):
            best_top1 = res

    return {
        "best_by_ev_roi": best_ev,
        "best_by_top1_roi": best_top1,
    }


def _fmt_weights(w: tuple[int, int, int, int, int, int]) -> str:
    return "/".join(f"{x}%" for x in w)


def print_markdown_report(
    datasets: list[dict[str, Any]],
    today_results: list[tuple[str, dict[str, Any]]],
    all3_results: list[tuple[str, dict[str, Any]]],
    best_today_detail: dict[str, Any],
    best_today_name: str,
) -> str:
    lines: list[str] = []
    rd_desc = "、".join(
        f"{d['raceday']['date']} {d['raceday']['venue_name']}（{d['raceday']['total_races']}場）"
        for d in datasets
    )
    lines.append(f"# HKJC 模型權重三日回測對比報告\n")
    lines.append(f"- **回測樣本（嚴格零未來資料洩漏）**：{rd_desc}")
    lines.append(f"- **權重欄位順序**：`{' / '.join(FEATURE_LABELS)}`")
    lines.append(f"- **下注設定**：每注平注 `$100`（依據馬會官方實際獨贏／位置派彩計算）\n")

    def append_table(title: str, rows: list[tuple[str, dict[str, Any]]]) -> None:
        lines.append(f"## {title}\n")
        lines.append(
            "| 方案 | 權重比例 (評/近/地/矩/操/檔) | 首選獨贏命中 (平注ROI) | 首選位置命中 | 前三選包辦頭馬 | 正值博策略 (投入/派彩/淨ROI) | 冷門高值博 (命中/注數/淨ROI) |"
        )
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: |")
        for name, r in rows:
            lines.append(
                f"| {name} | `{_fmt_weights(r['weights_pct'])}` "
                f"| {r['top1_win_hits']}/{r['total_races']} ({r['top1_win_rate']:.1f}%, {r['top1_win_roi']:+.1f}%) "
                f"| {r['top1_place_hits']}/{r['total_races']} ({r['top1_place_rate']:.1f}%) "
                f"| {r['top3_cover_win']}/{r['total_races']} ({r['top3_cover_win_rate']:.1f}%) "
                f"| ${r['ev_stake']:,.0f} / ${r['ev_payout']:,.0f} (**{r['ev_roi']:+.1f}%**, {r['ev_win_hits']}/{r['ev_bets']}注) "
                f"| {r['ls_win_hits']}/{r['ls_bets']}注 (**{r['ls_roi']:+.1f}%**) |"
            )
        lines.append("")

    append_table("一、今日（2026-12-09 跑馬地全 9 場）表現對比", today_results)
    append_table("二、近三個香港本地賽馬日合計表現對比", all3_results)

    lines.append(f"## 三、今日（2026-12-09）最佳權重各場實際命中明細 — {best_today_name}（`{_fmt_weights(best_today_detail['weights_pct'])}`）\n")
    lines.append("| 場次 | 賽事名稱 | 實際前三名 | 模型首選與結果 | 正值博率策略命中頭馬／入三甲明細 |")
    lines.append("| :---: | :--- | :--- | :--- | :--- |")
    for d in best_today_detail.get("details") or []:
        t3_str = " / ".join(
            f"第{x['rank']}名 {x['saddle_no']}號{x['horse_name']}"
            for x in d["actual_top3"]
        )
        tp = d["top1"]
        tp_status = (
            f"🏆命中頭馬（派${tp['win_payout_100']:.0f}）"
            if tp["is_winner"]
            else (f"✅入三甲第{tp['actual_rank']}名（位派${tp['place_payout_100']:.0f}）" if tp["is_top3"] else f"第{tp['actual_rank'] or '-'}名")
        )
        tp_str = f"{tp['saddle_no']}號{tp['horse_name']} ({tp['prob']*100:.1f}%) → {tp_status}"

        ev_parts = []
        for w in d["ev_win_hits"]:
            ev_parts.append(f"🏆頭馬 {w['saddle_no']}號{w['horse_name']} (終賠{w['odds']}倍, EV+{w['ev']*100:.0f}%, 派${w['win_payout_100']:.0f})")
        for p in d["ev_top3_hits"]:
            if p["actual_rank"] != 1:
                ev_parts.append(f"位第{p['actual_rank']}名 {p['saddle_no']}號{p['horse_name']} (終賠{p['odds']}倍, EV+{p['ev']*100:.0f}%)")
        ev_str = "；".join(ev_parts) if ev_parts else "未命中三甲"
        lines.append(f"| 第 {d['race_no']} 場 | {d['race_name']} | {t3_str} | {tp_str} | {ev_str} |")

    report_text = "\n".join(lines)
    print("\n" + report_text + "\n")
    return report_text


def run_tau_filter_experiment(anchor_date: str = "2026-12-09") -> str:
    """利用本地快取的三個賽馬日（共 29 場）執行 τ=12.0(原版) vs τ=7.5 vs τ=6.5 + 雙重過濾門檻驗證。"""
    today_ds = load_today_dataset(anchor_date)
    all_datasets = [today_ds]
    for fname in ("2026-12-06_ST.json", "2026-12-02_HV.json"):
        p = BACKTEST_CACHE_DIR / fname
        if p.exists():
            all_datasets.append(json.loads(p.read_text(encoding="utf-8")))

    today_recs = _extract_fast_race_records([today_ds])
    all3_recs = _extract_fast_race_records(all_datasets)

    configs = [
        ("原版基準 (τ=12.0, 無過濾)", 12.0, 0.0, None),
        ("τ=7.5 + 過濾 (勝率≥8%, 賠率≤35)", 7.5, 0.08, 35.0),
        ("τ=6.5 + 過濾 (勝率≥8%, 賠率≤35)", 6.5, 0.08, 35.0),
    ]

    lines: list[str] = []
    lines.append("# Softmax 溫度參數（τ）與雙重過濾門檻快速驗證報告\n")
    lines.append(f"- 樣本：2026-12-09 跑馬地 (9場)、2026-12-06 沙田 (11場)、2026-12-02 跑馬地 (9場)，共 **{len(all3_recs)} 場**")
    lines.append("- 過濾規則：正值博推薦須同時滿足 `EV > 0%`、`模型勝率 ≥ 8%`、`獨贏賠率 ≤ 35.0`；冷門高值博須滿足 `EV ≥ 15%`、`6.0 ≤ 賠率 ≤ 35.0`、`模型勝率 ≥ 8%`。\n")

    def render_section(title: str, recs: list[dict[str, Any]]) -> None:
        lines.append(f"## {title}\n")
        for cfg_label, tau, min_p, max_o in configs:
            lines.append(f"### {cfg_label}\n")
            lines.append(
                "| 方案 | 權重比例 (評/近/地/矩/操/檔) | 首選獨贏 (ROI) | 首選位置 | 前三包辦頭馬 | 正值博注數 | 正值博命中 | 正值博淨ROI (投入/派彩) | 冷門高值博 (命中/注數/淨ROI) |"
            )
            lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
            for name, w in TAU_EXPERIMENT_SCHEMES:
                r = evaluate_weights_on_races(
                    recs,
                    w,
                    temperature=tau,
                    min_ev_win_prob=min_p,
                    max_ev_odds=max_o,
                )
                lines.append(
                    f"| {name} | `{_fmt_weights(w)}` "
                    f"| {r['top1_win_hits']}/{r['total_races']} ({r['top1_win_roi']:+.1f}%) "
                    f"| {r['top1_place_hits']}/{r['total_races']} ({r['top1_place_rate']:.1f}%) "
                    f"| {r['top3_cover_win']}/{r['total_races']} ({r['top3_cover_win_rate']:.1f}%) "
                    f"| **{r['ev_bets']} 注** "
                    f"| {r['ev_win_hits']} 次 "
                    f"| **{r['ev_roi']:+.1f}%** (${r['ev_stake']:,.0f}/${r['ev_payout']:,.0f}) "
                    f"| {r['ls_win_hits']}/{r['ls_bets']}注 (**{r['ls_roi']:+.1f}%**) |"
                )
            lines.append("")

    render_section("一、近三個香港本地賽馬日合計（共 29 場）", all3_recs)
    render_section("二、今日單日（2026-12-09 跑馬地 9 場）", today_recs)

    report = "\n".join(lines)
    (BACKTEST_CACHE_DIR / "tau_experiment_report.md").write_text(report, encoding="utf-8")
    print(report)
    return report


def run_strategy_check(anchor_date: str = "2026-12-09") -> str:
    """針對 τ=6.5 + 方案 F (30/35/15/10/5/5) + 勝率≥8% + 賠率≤35.0 測試高門檻正值博與每場 Top-1 EV 單選。"""
    today_ds = load_today_dataset(anchor_date)
    all_datasets = [today_ds]
    for fname in ("2026-12-06_ST.json", "2026-12-02_HV.json"):
        p = BACKTEST_CACHE_DIR / fname
        if p.exists():
            all_datasets.append(json.loads(p.read_text(encoding="utf-8")))

    all3_recs = _extract_fast_race_records(all_datasets)
    today_recs = _extract_fast_race_records([today_ds])

    weights_f = (30, 35, 15, 10, 5, 5)
    w0, w1, w2, w3, w4, w5 = (x / 100.0 for x in weights_f)
    tau = 6.5
    inv_t = 1.0 / tau
    min_prob = 0.08
    max_odds = 35.0

    strategies = [
        ("基準：正值博全選 (EV > 0%)", 0.0, False),
        ("高門檻正值博 (EV ≥ +15%)", 0.15, False),
        ("高門檻正值博 (EV ≥ +20%)", 0.20, False),
        ("每場最強值博單選 Top-1 EV (EV ≥ +15%)", 0.15, True),
        ("每場最強值博單選 Top-1 EV (EV > 0%)", 0.0, True),
    ]

    def eval_strat(recs: list[dict[str, Any]], min_ev: float, top1_only: bool) -> dict[str, Any]:
        bets = 0
        win_hits = 0
        place_hits = 0
        win_payout = 0.0
        place_payout = 0.0
        hit_list: list[str] = []

        for rec in recs:
            horses = rec["horses"]
            scores = [
                w0 * h["feats"][0]
                + w1 * h["feats"][1]
                + w2 * h["feats"][2]
                + w3 * h["feats"][3]
                + w4 * h["feats"][4]
                + w5 * h["feats"][5]
                for h in horses
            ]
            max_s = max(scores)
            exps = [math.exp((s - max_s) * inv_t) for s in scores]
            sum_e = sum(exps)
            probs = [e / sum_e for e in exps]

            cands = []
            for h, prob in zip(horses, probs):
                odds = h["odds"]
                if odds is None:
                    continue
                ev = prob * odds - 1.0
                passes_ev = (ev > 0.0) if min_ev == 0.0 else (ev >= min_ev)
                if passes_ev and prob >= min_prob and odds <= max_odds:
                    cands.append((ev, prob, h))

            if not cands:
                continue

            cands.sort(key=lambda x: x[0], reverse=True)
            chosen = cands[:1] if top1_only else cands

            for ev_val, prob_val, h in chosen:
                bets += 1
                if h["is_winner"]:
                    win_hits += 1
                    win_payout += h["win_payout_100"]
                    hit_list.append(
                        f"{rec['date'][5:]} R{rec['race_no']} {h['saddle_no']}號{h['horse_name']} (終賠{h['odds']}倍, 勝率{prob_val*100:.1f}%, EV+{ev_val*100:.0f}%, 獨贏派${h['win_payout_100']:.0f})"
                    )
                if h["is_top3"]:
                    place_hits += 1
                    place_payout += h["place_payout_100"]

        stake = bets * STAKE_PER_BET
        win_roi = ((win_payout - stake) / stake * 100.0) if stake > 0 else 0.0
        place_roi = ((place_payout - stake) / stake * 100.0) if stake > 0 else 0.0
        return {
            "bets": bets,
            "win_hits": win_hits,
            "place_hits": place_hits,
            "stake": stake,
            "win_payout": round(win_payout, 1),
            "win_roi": win_roi,
            "place_payout": round(place_payout, 1),
            "place_roi": place_roi,
            "hit_list": hit_list,
        }

    lines: list[str] = []
    lines.append("# 精選策略口徑最終確認（τ=6.5 ＋ 方案 F 30/35/15/10/5/5 ＋ 勝率≥8% ＋ 賠率≤35.0）\n")

    for title, recs in [("一、三日合計（29 場）", all3_recs), ("二、今日單日（2026-12-09 9 場）", today_recs)]:
        lines.append(f"## {title}\n")
        lines.append("| 精選策略口徑 | 總注數 | 獨贏命中 (命中率) | 獨贏投入 / 派彩 | 獨贏淨ROI% | 位置入三甲 (入三甲率 / 位置平注ROI%) |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
        for label, min_ev, top1_only in strategies:
            r = eval_strat(recs, min_ev, top1_only)
            wr = (r["win_hits"] / r["bets"] * 100.0) if r["bets"] else 0.0
            pr = (r["place_hits"] / r["bets"] * 100.0) if r["bets"] else 0.0
            lines.append(
                f"| {label} | **{r['bets']} 注** | {r['win_hits']} 次 ({wr:.1f}%) "
                f"| ${r['stake']:,.0f} / ${r['win_payout']:,.0f} | **{r['win_roi']:+.1f}%** "
                f"| {r['place_hits']}/{r['bets']} ({pr:.1f}% / {r['place_roi']:+.1f}%) |"
            )
        lines.append("")

    # 列出三日高門檻 EV>=15% 與 Top-1 EV 實際命中頭馬明細
    top1_res = eval_strat(all3_recs, 0.15, True)
    ev15_res = eval_strat(all3_recs, 0.15, False)
    lines.append("### 三日實際命中頭馬明細")
    lines.append("- **高門檻正值博 (EV ≥ +15%) 命中頭馬**：")
    for item in ev15_res["hit_list"] or ["無"]:
        lines.append(f"  - {item}")
    lines.append("- **每場最強值博單選 Top-1 EV (EV ≥ +15%) 命中頭馬**：")
    for item in top1_res["hit_list"] or ["無"]:
        lines.append(f"  - {item}")

    out = "\n".join(lines)
    (BACKTEST_CACHE_DIR / "strategy_check_report.md").write_text(out, encoding="utf-8")
    print(out)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="HKJC 模型權重三日無洩漏回測與網格搜索")
    parser.add_argument("--anchor-date", type=str, default="2026-12-09", help="基準賽馬日期")
    parser.add_argument("--prev-days", type=int, default=2, help="額外回溯之本地賽馬日數（預設 2）")
    parser.add_argument("--skip-scrape", action="store_true", help="僅使用本地已快取的回測資料執行分析")
    parser.add_argument("--force-rebuild", action="store_true", help="強制重建歷史賽馬日回測檔")
    parser.add_argument("--tau-experiment", action="store_true", help="快速執行 τ=6.5 / 7.5 與雙重過濾門檻驗證")
    parser.add_argument("--strategy-check", action="store_true", help="針對 τ=6.5 + 方案 F 測試高門檻與 Top-1 EV 策略口徑")
    args = parser.parse_args()

    if args.tau_experiment:
        run_tau_filter_experiment(anchor_date=args.anchor_date)
        return

    if args.strategy_check:
        run_strategy_check(anchor_date=args.anchor_date)
        return

    BACKTEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today_ds = load_today_dataset(args.anchor_date)
    all_datasets = [today_ds]

    if args.skip_scrape:
        for f in sorted(BACKTEST_CACHE_DIR.glob("20*.json"), reverse=True):
            if not f.name.startswith(args.anchor_date):
                all_datasets.append(json.loads(f.read_text(encoding="utf-8")))
            if len(all_datasets) >= 1 + args.prev_days:
                break
    else:
        std_times = StandardTimeTable()
        with HKJCClient(use_playwright_fallback=False) as client:
            prev_meetings = discover_previous_local_racedays(
                client,
                anchor_date=args.anchor_date,
                count=args.prev_days,
            )
            for m in prev_meetings:
                ds = build_or_load_historical_raceday(
                    client=client,
                    race_date=m["date"],
                    venue_code=m["venue_code"],
                    race_nos=m["race_nos"],
                    std_times=std_times,
                    force_rebuild=args.force_rebuild,
                )
                all_datasets.append(ds)

    logger.info("已備妥 %d 個本地賽馬日，開始執行回測與 5%% 網格搜索...", len(all_datasets))
    today_records = _extract_fast_race_records([today_ds])
    all3_records = _extract_fast_race_records(all_datasets)

    # 評估方案 A-D
    today_fixed = [(name, evaluate_weights_on_races(today_records, w)) for name, w in FIXED_SCHEMES]
    all3_fixed = [(name, evaluate_weights_on_races(all3_records, w)) for name, w in FIXED_SCHEMES]

    # 方案 E：5% 步進完整網格搜索（總和 100%，全空間 0%..100% 共 53,130 組）
    t0 = time.time()
    combos = generate_grid_weights(step=5, min_w=0, max_w=100)
    logger.info("正在執行全空間 5%% 步進網格搜索（共 %d 組權重）...", len(combos))
    opt_today = run_grid_search(today_records, combos, min_ev_bets=15)
    opt_all3 = run_grid_search(all3_records, combos, min_ev_bets=45)
    logger.info("網格搜索完成，耗時 %.1f 秒。", time.time() - t0)

    e_today_ev_w = opt_today["best_by_ev_roi"]["weights_pct"]
    e_all3_ev_w = opt_all3["best_by_ev_roi"]["weights_pct"]
    e_today_top1_w = opt_today["best_by_top1_roi"]["weights_pct"]
    e_all3_top1_w = opt_all3["best_by_top1_roi"]["weights_pct"]

    today_rows = list(today_fixed) + [
        ("方案 E1（今日正值博最佳）", evaluate_weights_on_races(today_records, e_today_ev_w)),
        ("方案 E2（三日正值博最佳）", evaluate_weights_on_races(today_records, e_all3_ev_w)),
        ("參考：今日首選獨贏最佳", evaluate_weights_on_races(today_records, e_today_top1_w)),
    ]
    all3_rows = list(all3_fixed) + [
        ("方案 E1（今日正值博最佳）", evaluate_weights_on_races(all3_records, e_today_ev_w)),
        ("方案 E2（三日正值博最佳）", evaluate_weights_on_races(all3_records, e_all3_ev_w)),
        ("參考：三日首選獨贏最佳", evaluate_weights_on_races(all3_records, e_all3_top1_w)),
    ]

    best_today_detail = evaluate_weights_on_races(today_records, e_today_ev_w, collect_details=True)
    report_md = print_markdown_report(
        datasets=all_datasets,
        today_results=today_rows,
        all3_results=all3_rows,
        best_today_detail=best_today_detail,
        best_today_name="方案 E1（今日正值博最佳）",
    )

    # 儲存完整回測結果至 data/backtest_cache/backtest_report.json 與 .md 備查
    (BACKTEST_CACHE_DIR / "backtest_report.md").write_text(report_md, encoding="utf-8")
    (BACKTEST_CACHE_DIR / "backtest_report.json").write_text(
        json.dumps(
            {
                "racedays": [d["raceday"] for d in all_datasets],
                "today_results": [{**r, "scheme": n} for n, r in today_rows],
                "all3_results": [{**r, "scheme": n} for n, r in all3_rows],
                "best_today_detail": best_today_detail,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
