"""HKJC 爬蟲與賽馬數據分析主入口 CLI。

使用方式：
    py -m scraper.run                    # 自動偵測並抓取當日或未來最近賽馬日完整數據
    py -m scraper.run --max-races 3      # 僅抓取前 3 場（加快測試速度）
    py -m scraper.run --odds-only        # 僅更新現有 latest_raceday.json 的獨贏賠率
    py -m scraper.run --demo             # 產生離線香港賽馬日模擬數據（含沙田與跑馬地切換檔）
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from scraper.analytics.feature_scorer import compute_race_model_features
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, forecast_race_pace
from scraper.config import ARCHIVE_DIR, DATA_DIR, INDEX_PATH, LATEST_RACEDAY_PATH
from scraper.demo_generator import generate_demo_raceday
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import fetch_horse_profile
from scraper.parsers.odds_parser import fetch_race_win_odds
from scraper.parsers.racecard_parser import detect_raceday_and_races, fetch_racecard
from scraper.parsers.standard_time_parser import fetch_standard_times
from scraper.parsers.workout_parser import fetch_horse_workouts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("hkjc_scraper")


def save_raceday_outputs(dataset: dict[str, Any], set_as_latest: bool = True) -> Path:
    """輸出至 data/latest_raceday.json、data/archive/ 及更新 data/index.json。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    rd = dataset["raceday"]
    date_str = rd.get("date") or datetime.now().strftime("%Y-%m-%d")
    venue_code = rd.get("venue_code") or "ST"
    archive_filename = f"{date_str}_{venue_code}.json"
    archive_path = ARCHIVE_DIR / archive_filename

    serialized = json.dumps(dataset, ensure_ascii=False, indent=2)
    archive_path.write_text(serialized, encoding="utf-8")

    if set_as_latest:
        LATEST_RACEDAY_PATH.write_text(serialized, encoding="utf-8")
        logger.info("已輸出最新賽馬日數據：%s", LATEST_RACEDAY_PATH)

    # 更新 data/index.json（供前端頂部切換賽馬日）
    index_items: list[dict[str, Any]] = []
    if INDEX_PATH.exists():
        try:
            existing = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            index_items = existing.get("racedays") or []
        except Exception:
            index_items = []

    entry = {
        "id": f"{date_str}_{venue_code}",
        "date": date_str,
        "venue_code": venue_code,
        "venue_name": rd.get("venue_name") or venue_code,
        "meeting_type": rd.get("meeting_type") or "",
        "total_races": rd.get("total_races") or len(dataset.get("races") or []),
        "data_mode": dataset.get("data_mode", "live"),
        "file": f"archive/{archive_filename}",
        "generated_at": dataset.get("generated_at"),
    }
    index_items = [x for x in index_items if x.get("id") != entry["id"]]
    index_items.insert(0, entry)
    index_items.sort(key=lambda x: x.get("date", ""), reverse=True)

    INDEX_PATH.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "latest_file": "latest_raceday.json",
                "racedays": index_items,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return archive_path


def run_live_scrape(
    race_date: Optional[str] = None,
    venue_code: Optional[str] = None,
    max_races: Optional[int] = None,
    target_races: Optional[list[int]] = None,
    skip_workouts: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """執行完整 HKJC 網站爬蟲與賽馬特徵分析流程。"""
    with HKJCClient(force_refresh=force_refresh, use_playwright_fallback=False) as client:
        logger.info("正在自動偵測最近一個香港賽馬日排位表...")
        detected = detect_raceday_and_races(client, race_date=race_date, venue_code=venue_code)
        if not detected["race_params"]:
            raise RuntimeError("未能從 HKJC 排位表偵測到賽馬日場次，請稍後再試或使用 --demo 模式。")

        rd_date = detected["date"]
        rd_venue = detected["venue_code"]
        rd_venue_name = detected["venue_name"]
        logger.info(
            "偵測到賽馬日：%s %s（共 %d 場）",
            rd_date,
            rd_venue_name,
            detected["total_races"],
        )

        std_times = fetch_standard_times(client)

        race_params_list = detected["race_params"]
        if target_races:
            race_params_list = [p for p in race_params_list if int(p["RaceNo"]) in target_races]
        elif max_races:
            race_params_list = race_params_list[:max_races]

        races_out: list[dict[str, Any]] = []
        horse_cache_mem: dict[str, dict[str, Any]] = {}

        for rp in race_params_list:
            rno = int(rp["RaceNo"])
            logger.info("處理第 %d 場排位表...", rno)
            if detected.get("initial_race_no") == rno and detected.get("initial_race_data"):
                rc = detected["initial_race_data"]
            else:
                rc = fetch_racecard(client, rp)

            odds_map, odds_ts = fetch_race_win_odds(client, rd_date, rd_venue, rno)

            horses_out: list[dict[str, Any]] = []
            past_runs_by_horse: dict[str, list[dict[str, Any]]] = {}

            for h in rc.get("horses") or []:
                hid = h.get("horse_id") or ""
                hname = h.get("horse_name") or ""
                logger.info("  -> 抓取馬匹資料：%2d號 %s (%s)", h["saddle_no"], hname, hid)

                if hid and hid in horse_cache_mem:
                    prof, wk = horse_cache_mem[hid]["prof"], horse_cache_mem[hid]["wk"]
                else:
                    try:
                        prof = fetch_horse_profile(client, hid)
                    except Exception as exc:
                        logger.warning("     抓取馬匹 %s 賽績失敗：%s", hname, exc)
                        prof = {"current_rating": None, "season_start_rating": None, "last_win_rating": None, "past_runs": []}

                    if skip_workouts:
                        wk = {"barrier_trials": [], "fast_gallops": []}
                    else:
                        try:
                            wk = fetch_horse_workouts(client, hid, horse_name=hname)
                        except Exception as exc:
                            logger.warning("     抓取馬匹 %s 試閘/快跳失敗：%s", hname, exc)
                            wk = {"barrier_trials": [], "fast_gallops": []}

                    if hid:
                        horse_cache_mem[hid] = {"prof": prof, "wk": wk}

                enriched_runs = enrich_runs_with_pace(prof.get("past_runs") or [], std_times)
                past_runs_by_horse[hid or str(h["saddle_no"])] = enriched_runs

                cur_rtg = h.get("current_rating") if h.get("current_rating") is not None else prof.get("current_rating")
                last_win_rtg = prof.get("last_win_rating")
                diff_last_win = (
                    (cur_rtg - last_win_rtg)
                    if isinstance(cur_rtg, int) and isinstance(last_win_rtg, int)
                    else None
                )

                going_stats = analyze_going_stats(enriched_runs)
                running_style = analyze_running_style(enriched_runs)
                going_pace_matrix = build_going_pace_matrix(enriched_runs)

                horses_out.append(
                    {
                        "saddle_no": h["saddle_no"],
                        "horse_id": hid,
                        "horse_name": hname,
                        "draw": h.get("draw"),
                        "weight_lb": h.get("weight_lb"),
                        "jockey": h.get("jockey") or "",
                        "trainer": h.get("trainer") or "",
                        "gear": h.get("gear") or "",
                        "scratched": bool(h.get("scratched")),
                        "win_odds": odds_map.get(h["saddle_no"]),
                        "odds_updated_at": odds_ts,
                        "rating": {
                            "current": cur_rtg,
                            "season_start": prof.get("season_start_rating"),
                            "rating_change": h.get("rating_change"),
                            "last_win_rating": last_win_rtg,
                            "diff_from_last_win": diff_last_win,
                        },
                        "running_style": running_style,
                        "going_stats": going_stats,
                        "going_pace_matrix": going_pace_matrix,
                        "recent_runs": enriched_runs[:6],
                        "barrier_trials": wk.get("barrier_trials") or [],
                        "fast_gallops": wk.get("fast_gallops") or [],
                        "model_features": {},
                    }
                )

            pace_forecast = forecast_race_pace(horses_out)
            std_sec = std_times.lookup(
                rd_venue,
                rc.get("surface") or "草地",
                int(rc.get("distance_m") or 1200),
                rc.get("race_class") or "第三班",
            )
            race_meta = {
                "venue_code": rd_venue,
                "distance_m": rc.get("distance_m") or 1200,
                "surface": rc.get("surface") or "草地",
                "going_category": rc.get("going_category") or "fast",
            }
            compute_race_model_features(horses_out, race_meta, pace_forecast, past_runs_by_horse)

            races_out.append(
                {
                    "race_no": rno,
                    "race_name": rc.get("race_name") or f"第 {rno} 場",
                    "race_class": rc.get("race_class") or "第四班",
                    "rating_band": rc.get("rating_band") or "",
                    "distance_m": rc.get("distance_m") or 1200,
                    "surface": rc.get("surface") or "草地",
                    "going": rc.get("going") or "好地",
                    "going_category": rc.get("going_category") or "fast",
                    "start_time": rc.get("start_time") or "",
                    "standard_time_sec": std_sec,
                    "pace_forecast": pace_forecast,
                    "horses": horses_out,
                }
            )

        first_race = races_out[0] if races_out else {}
        first_hour = int((first_race.get("start_time") or "13:00").split(":")[0])
        dataset = {
            "schema_version": "1.0.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "data_mode": "live",
            "raceday": {
                "date": rd_date,
                "venue_code": rd_venue,
                "venue_name": rd_venue_name,
                "meeting_type": "夜賽" if first_hour >= 18 else "日賽",
                "rail_config": detected.get("initial_race_data", {}).get("rail_config") or "",
                "going_forecast": first_race.get("going") or "好地",
                "going_category": first_race.get("going_category") or "fast",
                "total_races": len(races_out),
            },
            "races": races_out,
        }
        logger.info(
            "完成爬取：網路請求 %d 次，本地快取命中 %d 次。",
            client.request_count,
            client.cache_hits,
        )
        return dataset


def run_odds_only_refresh() -> None:
    """僅重新抓取現有 data/latest_raceday.json 內各場次的最新獨贏賠率。"""
    if not LATEST_RACEDAY_PATH.exists():
        raise FileNotFoundError(f"找不到 {LATEST_RACEDAY_PATH}，請先執行完整抓取或 --demo。")

    dataset = json.loads(LATEST_RACEDAY_PATH.read_text(encoding="utf-8"))
    rd = dataset["raceday"]
    updated_count = 0

    with HKJCClient(force_refresh=True, use_playwright_fallback=False) as client:
        for race in dataset.get("races") or []:
            odds_map, odds_ts = fetch_race_win_odds(
                client,
                rd["date"],
                rd["venue_code"],
                race["race_no"],
            )
            if odds_map:
                updated_count += 1
                for h in race.get("horses") or []:
                    if h["saddle_no"] in odds_map:
                        h["win_odds"] = odds_map[h["saddle_no"]]
                        h["odds_updated_at"] = odds_ts

    dataset["generated_at"] = datetime.now(timezone.utc).isoformat()
    save_raceday_outputs(dataset, set_as_latest=True)
    logger.info("賠率刷新完成，共更新 %d 個場次。", updated_count)


def main() -> None:
    parser = argparse.ArgumentParser(description="HKJC 香港賽馬賠率與值博率數據爬蟲")
    parser.add_argument("--demo", action="store_true", help="產生離線香港賽馬日示範數據（含兩組賽馬日）")
    parser.add_argument("--odds-only", action="store_true", help="僅更新現有 latest_raceday.json 的獨贏賠率")
    parser.add_argument("--date", type=str, default=None, help="指定賽馬日期（YYYY-MM-DD）")
    parser.add_argument("--venue", type=str, default=None, help="指定馬場代碼（ST 或 HV）")
    parser.add_argument("--max-races", type=int, default=None, help="最多抓取前 N 場")
    parser.add_argument("--races", type=str, default=None, help="指定場次列表，如 1,2,8")
    parser.add_argument("--skip-workouts", action="store_true", help="略過試閘與快跳頁面以加快速度")
    parser.add_argument("--force-refresh", action="store_true", help="忽略本地快取強制重新抓取")

    args = parser.parse_args()

    if args.demo:
        logger.info("正在產生離線示範賽馬日數據（跑馬地夜賽 + 沙田日賽）...")
        hv_demo = generate_demo_raceday(race_date="2026-12-09", venue_code="HV", seed=20261209)
        save_raceday_outputs(hv_demo, set_as_latest=False)
        st_demo = generate_demo_raceday(race_date="2026-12-13", venue_code="ST", seed=20261213)
        save_raceday_outputs(st_demo, set_as_latest=True)
        logger.info("示範數據已寫入 data/latest_raceday.json 與 data/index.json。")
        return

    if args.odds_only:
        run_odds_only_refresh()
        return

    target_races = [int(x.strip()) for x in args.races.split(",") if x.strip().isdigit()] if args.races else None
    dataset = run_live_scrape(
        race_date=args.date,
        venue_code=args.venue,
        max_races=args.max_races,
        target_races=target_races,
        skip_workouts=args.skip_workouts,
        force_refresh=args.force_refresh,
    )
    save_raceday_outputs(dataset, set_as_latest=True)


if __name__ == "__main__":
    main()
