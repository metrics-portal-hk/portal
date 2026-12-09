"""將本地已快取的過往香港本地賽馬日（data/backtest_cache/）補齊所有分析維度並匯入 data/history/。

嚴格遵守：
1. 僅匯入香港本地賽馬日（ST 沙田 / HV 跑馬地），嚴格排除任何海外轉播賽。
2. 所有馬匹往績、試閘、騎練統計與分段時間皆嚴格限定 date < raceday_date，防止未來資料洩漏。
3. 優先使用本機 cache/ 已快取的 HKJC 官方 HTML 補齊跑道移欄、評分區間、配備異動、騎練王牌與末段分段。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

from scraper.analytics.connections_analyzer import (
    analyze_connections,
    analyze_rail_and_layoff,
    build_jockey_trainer_stats,
)
from scraper.analytics.feature_scorer import (
    compute_race_model_features,
    recalculate_race_ev,
)
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.live_sectional_analyzer import (
    analyze_live_odds_movement,
    update_horse_odds_history,
)
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import (
    analyze_running_style,
    evaluate_horse_pace_fit,
    forecast_race_pace,
)
from scraper.analytics.race_changes_analyzer import (
    analyze_class_and_distance_changes,
    analyze_gear_changes,
)
from scraper.config import (
    CACHE_DIR,
    DATA_DIR,
    HISTORY_DIR,
    HISTORY_RETENTION_DAYS,
    HORSE_DETAIL_URL,
    SECTIONAL_TIME_URL,
    VENUE_CODE_TO_ZH,
)
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import parse_horse_profile_html
from scraper.parsers.sectional_parser import parse_sectional_html
from scraper.parsers.standard_time_parser import StandardTimeTable
from scraper.run import prune_and_rebuild_history_index

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
logger = logging.getLogger("hkjc.import_history")

LOCAL_VENUES = {"ST", "HV"}


def _index_cached_results_meta() -> dict[tuple[str, int], dict[str, str]]:
    """掃描 cache/results/*.html，依 (YYYY-MM-DD, race_no) 提取跑道移欄與評分區間。"""
    meta_map: dict[tuple[str, int], dict[str, str]] = {}
    res_dir = CACHE_DIR / "results"
    if not res_dir.exists():
        return meta_map

    for fpath in res_dir.glob("*.html"):
        html = fpath.read_text(encoding="utf-8", errors="ignore")
        soup = BeautifulSoup(html, "html.parser")
        text = soup.get_text(" ", strip=True)

        m_date = re.search(r"賽事日期:\s*(\d{2})/(\d{2})/(\d{4})", text)
        m_race = re.search(r"第\s*(\d+)\s*場\s*\(\d+\)", text)
        if not m_date or not m_race:
            continue
        iso_date = f"{m_date.group(3)}-{m_date.group(2)}-{m_date.group(1)}"
        rno = int(m_race.group(1))

        rail_code = ""
        rail_config = ""
        if "全天候跑道" in text and not re.search(r'草地\s*-\s*"[^"]+"\s*賽道', text):
            rail_config = "全天候跑道"
        else:
            m_rail = re.search(r'草地\s*-\s*"([^"]+)"\s*賽道', text)
            if m_rail:
                rail_code = m_rail.group(1).strip().upper()
                rail_config = f"{rail_code} 跑道"

        rating_band = ""
        m_band = re.search(r"\((\d+\s*-\s*\d+|\d+\+)\)", text)
        if m_band:
            rating_band = re.sub(r"\s+", "", m_band.group(1))

        meta_map[(iso_date, rno)] = {
            "rail_code": rail_code,
            "rail_config": rail_config,
            "rating_band": rating_band,
        }
    return meta_map


def _load_cached_horse_profile(client: HKJCClient, horse_id: str, cache_mem: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """直接從本地 cache/horse_profile/ 讀取指定馬匹之官方檔案 HTML（不發網路請求）。"""
    if not horse_id:
        return {}
    if horse_id in cache_mem:
        return cache_mem[horse_id]
    for params in ({"horseid": horse_id}, {"HorseId": horse_id}, {"HorseId": horse_id, "Option": "1"}):
        cpath = client._build_cache_path("horse_profile", HORSE_DETAIL_URL, params=params)
        if cpath.exists():
            try:
                parsed = parse_horse_profile_html(cpath.read_text(encoding="utf-8", errors="ignore"))
                cache_mem[horse_id] = parsed
                return parsed
            except Exception:
                pass
    cache_mem[horse_id] = {}
    return {}


def _load_cached_sectional(
    client: HKJCClient,
    race_date_iso: str,
    race_no: int,
    cache_mem: dict[tuple[str, int], dict[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """直接從本地 cache/sectional/ 讀取指定過往場次之官方分段時間（不發網路請求）。"""
    key = (race_date_iso, int(race_no))
    if key in cache_mem:
        return cache_mem[key]
    parts = (race_date_iso or "").split("-")
    if len(parts) != 3:
        cache_mem[key] = {}
        return {}
    dd_mm_yyyy = f"{parts[2]}/{parts[1]}/{parts[0]}"
    cpath = client._build_cache_path(
        "sectional",
        SECTIONAL_TIME_URL,
        params={"racedate": dd_mm_yyyy, "RaceNo": str(race_no)},
    )
    if cpath.exists():
        try:
            parsed = parse_sectional_html(cpath.read_text(encoding="utf-8", errors="ignore"))
            cache_mem[key] = parsed
            return parsed
        except Exception:
            pass
    cache_mem[key] = {}
    return {}


def enrich_and_import_cached_raceday(
    cache_path: Path,
    client: HKJCClient,
    results_meta: dict[tuple[str, int], dict[str, str]],
    horse_profiles: dict[str, dict[str, Any]],
    sectionals_cache: dict[tuple[str, int], dict[str, dict[str, Any]]],
    std_times: StandardTimeTable,
) -> Optional[Path]:
    """讀取單一 backtest_cache 檔，補齊所有前端與模型欄位後寫入 data/history/YYYY-MM-DD.json。"""
    raw = json.loads(cache_path.read_text(encoding="utf-8"))
    rd = raw.get("raceday") or {}
    rd_date = rd.get("date") or ""
    venue_code = (rd.get("venue_code") or "").upper()
    if venue_code not in LOCAL_VENUES or not rd_date:
        logger.warning("略過非香港本地賽馬日：%s (%s)", cache_path.name, venue_code)
        return None

    venue_name = rd.get("venue_name") or VENUE_CODE_TO_ZH.get(venue_code, "沙田")
    meeting_type = rd.get("meeting_type") or ("夜賽" if venue_code == "HV" else "日賽")
    raw_races = raw.get("races") or []
    if not raw_races:
        logger.warning("略過空賽馬日：%s", cache_path.name)
        return None

    all_past_runs_pool: list[dict[str, Any]] = []
    past_runs_by_race_horse: dict[tuple[int, str], list[dict[str, Any]]] = {}
    races_out: list[dict[str, Any]] = []
    detected_day_rail = ""

    odds_ts_fallback = f"{rd_date}T22:55:00+08:00" if venue_code == "HV" else f"{rd_date}T17:55:00+08:00"

    for rr in raw_races:
        rno = int(rr["race_no"])
        meta = results_meta.get((rd_date, rno), {})
        surface = rr.get("surface") or "草地"
        rail_code = meta.get("rail_code") or ""
        rail_config = meta.get("rail_config") or ("全天候跑道" if "全天候" in surface else "")
        if rail_config and not detected_day_rail and "全天候" not in rail_config:
            detected_day_rail = rail_config
        rating_band = rr.get("rating_band") or meta.get("rating_band") or ""
        race_class = rr.get("race_class") or "第四班"
        distance_m = int(rr.get("distance_m") or 1200)
        going = rr.get("going") or "好地"
        going_cat = rr.get("going_category") or "fast"
        actual_res = rr.get("actual_result") or {}

        # 從官方位置派彩（每 $10）推算入位馬匹之實際位置賠率
        place_odds_by_saddle: dict[int, float] = {}
        for pdiv in (actual_res.get("dividends") or {}).get("place") or []:
            sno_p = pdiv.get("saddle_no")
            pay_p = pdiv.get("payout_per_10")
            if isinstance(sno_p, int) and isinstance(pay_p, (int, float)) and pay_p > 10:
                place_odds_by_saddle[sno_p] = round(float(pay_p) / 10.0, 1)

        horses_out: list[dict[str, Any]] = []
        win_odds_candidates = [
            float(h["win_odds"])
            for h in (rr.get("horses") or [])
            if not h.get("scratched") and isinstance(h.get("win_odds"), (int, float)) and h["win_odds"] > 1.0
        ]
        min_win_odds = min(win_odds_candidates) if win_odds_candidates else None

        for h in rr.get("horses") or []:
            hid = h.get("horse_id") or ""
            hname = h.get("horse_name") or ""
            sno = int(h["saddle_no"])

            prof = _load_cached_horse_profile(client, hid, horse_profiles)
            full_runs = prof.get("past_runs") or []

            # 嚴格取 date < rd_date 的過往賽績；若快取無完整檔則退回 backtest_cache 內的 recent_runs
            pre_runs_raw = [r for r in full_runs if (r.get("date") or "") < rd_date]
            if not pre_runs_raw and (h.get("recent_runs") or []):
                pre_runs_raw = [r for r in h["recent_runs"] if (r.get("date") or "") < rd_date]

            # 從當日該仗紀錄提取當日真實佩戴配備（gear）
            day_run = next((r for r in full_runs if (r.get("date") or "") == rd_date), None)
            cur_gear = (day_run.get("gear") if day_run else None) or h.get("gear") or ""

            # 補充歷史騎練樣本（嚴格 date < rd_date）
            for r_item in pre_runs_raw:
                all_past_runs_pool.append(
                    {
                        "date": r_item.get("date"),
                        "horse_id": hid,
                        "horse_name": hname,
                        "jockey": r_item.get("jockey"),
                        "trainer": r_item.get("trainer") or h.get("trainer"),
                        "rank": r_item.get("rank"),
                    }
                )

            enriched_runs = enrich_runs_with_pace(pre_runs_raw, std_times)
            past_runs_by_race_horse[(rno, hid)] = enriched_runs

            going_stats = analyze_going_stats(enriched_runs)
            running_style = analyze_running_style(enriched_runs)
            going_pace_matrix = build_going_pace_matrix(enriched_runs)

            gear_changes = analyze_gear_changes(cur_gear, enriched_runs)
            cls_dist_changes = analyze_class_and_distance_changes(
                race_class=race_class,
                rating_band=rating_band,
                distance_m=distance_m,
                all_pre_runs=enriched_runs,
            )

            barrier_trials = [
                t for t in (h.get("barrier_trials") or []) if not t.get("date") or t["date"] < rd_date
            ]
            fast_gallops = [
                g for g in (h.get("fast_gallops") or []) if not g.get("date") or g["date"] < rd_date
            ]

            rail_layoff = analyze_rail_and_layoff(
                race_date_iso=rd_date,
                surface=surface,
                rail_code=rail_code,
                draw=h.get("draw"),
                pre_race_runs=enriched_runs,
                barrier_trials=barrier_trials,
            )

            # 讀取本地已快取的近 3 仗末段 400 米分段時間（嚴格 date < rd_date）
            recent_sectionals: list[dict[str, Any]] = []
            short_code = hid.split("_")[-1] if hid else ""
            if short_code:
                for pr in enriched_runs[:3]:
                    pr_date = pr.get("date") or ""
                    pr_rno = pr.get("race_no_int")
                    if not pr_date or not pr_rno:
                        continue
                    sec_lookup = _load_cached_sectional(client, pr_date, int(pr_rno), sectionals_cache)
                    if sec_lookup and short_code in sec_lookup:
                        s_info = sec_lookup[short_code]
                        recent_sectionals.append(
                            {
                                "date": pr_date,
                                "venue": pr.get("venue") or "",
                                "venue_code": pr.get("venue_code") or "ST",
                                "surface": pr.get("surface") or "草地",
                                "distance_m": pr.get("distance_m") or distance_m,
                                "race_class": pr.get("race_class") or race_class,
                                "rank": pr.get("rank"),
                                "last_400m_sec": s_info.get("last_400m_sec"),
                                "last_400m_rank": s_info.get("last_400m_rank"),
                                "field_size": s_info.get("field_size"),
                            }
                        )

            cur_win_odds = h.get("win_odds")
            cur_place_odds = h.get("place_odds") or place_odds_by_saddle.get(sno)
            odds_history = update_horse_odds_history([], cur_win_odds, cur_place_odds, odds_ts_fallback)

            has_change_signal = bool(
                gear_changes["has_change"]
                or cls_dist_changes["is_class_drop"]
                or cls_dist_changes["distance_change_type"] != "same"
                or rail_layoff["is_narrow_inner_draw"]
                or rail_layoff["is_long_layoff_warn"]
            )

            horse_obj: dict[str, Any] = {
                "saddle_no": sno,
                "horse_id": hid,
                "horse_name": hname,
                "draw": h.get("draw"),
                "weight_lb": h.get("weight_lb"),
                "jockey": h.get("jockey") or "",
                "trainer": h.get("trainer") or "",
                "gear": cur_gear,
                "gear_changes": gear_changes,
                "class_distance_changes": cls_dist_changes,
                "connections": None,
                "rail_layoff": rail_layoff,
                "has_change_signal": has_change_signal,
                "pace_fit": None,
                "scratched": bool(h.get("scratched")),
                "win_odds": cur_win_odds,
                "place_odds": cur_place_odds,
                "odds_history": odds_history,
                "hot_favourite": bool(
                    min_win_odds is not None
                    and isinstance(cur_win_odds, (int, float))
                    and abs(float(cur_win_odds) - min_win_odds) < 1e-6
                ),
                "odds_updated_at": odds_ts_fallback,
                "live_odds_module": None,
                "actual_result": h.get("actual_result"),
                "rating": h.get("rating") or {
                    "current": None,
                    "season_start": None,
                    "rating_change": None,
                    "last_win_rating": None,
                    "diff_from_last_win": None,
                },
                "running_style": running_style,
                "going_stats": going_stats,
                "going_pace_matrix": going_pace_matrix,
                "recent_runs": enriched_runs[:6],
                "barrier_trials": barrier_trials,
                "fast_gallops": fast_gallops,
                "model_features": {},
            }

            mod = analyze_live_odds_movement(horse_obj)
            horse_obj["live_odds_module"] = mod
            if mod["market_signals"]:
                horse_obj["has_change_signal"] = True

            horses_out.append(horse_obj)

        pace_forecast = forecast_race_pace(horses_out)
        for h_obj in horses_out:
            h_obj["pace_fit"] = evaluate_horse_pace_fit(h_obj, pace_forecast, going_cat)

        std_sec = std_times.lookup(venue_code, surface, distance_m, race_class)
        races_out.append(
            {
                "race_no": rno,
                "race_name": rr.get("race_name") or f"第 {rno} 場",
                "race_class": race_class,
                "rating_band": rating_band,
                "distance_m": distance_m,
                "surface": surface,
                "rail_code": rail_code,
                "rail_config": rail_config,
                "going": going,
                "going_category": going_cat,
                "post_time": rr.get("post_time") or rr.get("start_time") or "",
                "start_time": rr.get("post_time") or rr.get("start_time") or "",
                "prize_hkd": rr.get("prize_hkd"),
                "standard_time_sec": std_sec,
                "pace_forecast": pace_forecast,
                "odds_source": "localresults_final",
                "odds_updated_at": odds_ts_fallback,
                "win_pool_investment": None,
                "place_pool_investment": None,
                "is_finished": bool(rr.get("is_finished", True)),
                "actual_result": actual_res if rr.get("is_finished", True) else None,
                "horses": horses_out,
            }
        )

    # 彙整全賽馬日嚴格事前（< rd_date）騎練統計，補上人馬／騎練徽章並重算模型特徵與值博率
    jt_stats_map = build_jockey_trainer_stats(
        all_past_runs_pool,
        before_date=rd_date,
        include_local_history=True,
    )
    for race_item in races_out:
        rno_i = race_item["race_no"]
        runs_map_i: dict[str, list[dict[str, Any]]] = {}
        for h_obj in race_item["horses"]:
            hid_i = h_obj.get("horse_id") or ""
            pre_runs_i = past_runs_by_race_horse.get((rno_i, hid_i), [])
            runs_map_i[hid_i] = pre_runs_i
            conn = analyze_connections(
                current_jockey_raw=h_obj.get("jockey") or "",
                current_trainer_raw=h_obj.get("trainer") or "",
                pre_race_runs=pre_runs_i,
                jt_stats_map=jt_stats_map,
            )
            h_obj["connections"] = conn
            if conn["has_connection_signal"]:
                h_obj["has_change_signal"] = True

        race_meta_i = {
            "venue_code": venue_code,
            "distance_m": race_item["distance_m"],
            "surface": race_item["surface"],
            "going_category": race_item["going_category"],
        }
        compute_race_model_features(
            race_item["horses"],
            race_meta_i,
            race_item["pace_forecast"],
            runs_map_i,
        )
        recalculate_race_ev(race_item)

    dataset = {
        "schema_version": "1.0",
        "data_mode": "live",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "raceday": {
            "date": rd_date,
            "venue_code": venue_code,
            "venue_name": venue_name,
            "meeting_type": meeting_type,
            "rail_config": detected_day_rail,
            "total_races": len(races_out),
            "finished_races": sum(1 for r in races_out if r.get("is_finished")),
            "odds_updated_at": odds_ts_fallback,
        },
        "races": races_out,
    }

    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    out_path = HISTORY_DIR / f"{rd_date}.json"
    out_path.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "已匯入 %s %s%s（%d 場，移欄：%s）-> %s",
        rd_date,
        venue_name,
        meeting_type,
        len(races_out),
        detected_day_rail or "-",
        out_path,
    )
    return out_path


def main() -> None:
    bt_dir = DATA_DIR / "backtest_cache"
    target_files = [
        bt_dir / "2026-12-06_ST.json",
        bt_dir / "2026-12-02_HV.json",
    ]
    results_meta = _index_cached_results_meta()
    horse_profiles: dict[str, dict[str, Any]] = {}
    sectionals_cache: dict[tuple[str, int], dict[str, dict[str, Any]]] = {}
    std_times = StandardTimeTable()

    with HKJCClient(use_playwright_fallback=False) as client:
        for fp in target_files:
            if not fp.exists():
                logger.warning("找不到快取檔：%s", fp)
                continue
            enrich_and_import_cached_raceday(fp, client, results_meta, horse_profiles, sectionals_cache, std_times)

    logger.info(
        "本地快取命中彙整：賽果 %d 場、馬匹檔案 %d 匹、分段時間 %d 場",
        len(results_meta),
        sum(1 for v in horse_profiles.values() if v),
        sum(1 for v in sectionals_cache.values() if v),
    )

    entries = prune_and_rebuild_history_index(retention_days=HISTORY_RETENTION_DAYS)
    logger.info(
        "已重建 data/index.json（保留期 %d 天，共 %d 個真實賽馬日）：%s",
        HISTORY_RETENTION_DAYS,
        len(entries),
        [f"{e['date']} {e['venue_name']} ({e['total_races']}場)" for e in entries],
    )


if __name__ == "__main__":
    main()
