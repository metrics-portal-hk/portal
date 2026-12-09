"""HKJC 真實賽馬數據爬蟲與分析主入口 CLI（支援已完賽覆盤與 7 天滾動歷史存檔）。

使用方式：
    py -m scraper.run                    # 自動偵測並抓取當日或最近真實賽馬日（全部場次與賽果）
    py -m scraper.run --races 1,2,3      # 僅抓取指定場次
    py -m scraper.run --date 2026-12-09 --venue HV
    py -m scraper.run --results-only     # 僅刷新現有最新賽馬日的已完賽結果、派彩與賠率
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from scraper.analytics.feature_scorer import compute_race_model_features
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, forecast_race_pace
from scraper.config import (
    DATA_DIR,
    HISTORY_DIR,
    HISTORY_RETENTION_DAYS,
    INDEX_PATH,
    LATEST_RACEDAY_PATH,
)
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import fetch_horse_profile
from scraper.parsers.odds_parser import fetch_race_win_odds
from scraper.parsers.racecard_parser import detect_raceday_and_races, fetch_racecard
from scraper.parsers.results_parser import fetch_race_result
from scraper.parsers.standard_time_parser import fetch_standard_times
from scraper.parsers.workout_parser import fetch_horse_workouts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("hkjc_scraper")


def _parse_iso_date(raw: str) -> Optional[date]:
    try:
        return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def prune_and_rebuild_history_index(
    history_dir: Path = HISTORY_DIR,
    index_path: Path = INDEX_PATH,
    latest_path: Path = LATEST_RACEDAY_PATH,
    retention_days: int = HISTORY_RETENTION_DAYS,
    reference_date: Optional[date] = None,
) -> list[dict[str, Any]]:
    """清理超過 7 天的舊賽事紀錄（與非真實資料），並重新建置 data/index.json。"""
    history_dir.mkdir(parents=True, exist_ok=True)
    ref = reference_date or date.today()

    # 找出歷史檔中的最新日期，取 max(今天, 最新真實賽馬日) 作為 7 天窗口基準
    parsed_files: list[tuple[Path, date, dict[str, Any]]] = []
    for path in sorted(history_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("移除毀損的歷史檔：%s", path.name)
            path.unlink(missing_ok=True)
            continue

        # 嚴格禁止示範或無排位場次的假資料留在歷史目錄
        if payload.get("data_mode") != "live" or not (payload.get("races") or []):
            logger.info("移除非真實或空排位檔案：%s", path.name)
            path.unlink(missing_ok=True)
            continue

        rd = payload.get("raceday") or {}
        fdate = _parse_iso_date(rd.get("date") or path.stem)
        if fdate is None:
            path.unlink(missing_ok=True)
            continue
        parsed_files.append((path, fdate, payload))

    if parsed_files:
        max_date = max(x[1] for x in parsed_files)
        ref = max(ref, max_date)

    kept_entries: list[dict[str, Any]] = []
    kept_payloads: list[tuple[date, dict[str, Any]]] = []

    for path, fdate, payload in parsed_files:
        age_days = (ref - fdate).days
        if age_days > retention_days:
            logger.info("清理超過 %d 天的歷史賽事檔：%s（距今 %d 天）", retention_days, path.name, age_days)
            path.unlink(missing_ok=True)
            continue

        rd = payload.get("raceday") or {}
        races = payload.get("races") or []
        finished_count = sum(1 for r in races if r.get("is_finished"))
        entry = {
            "id": fdate.isoformat(),
            "date": fdate.isoformat(),
            "venue_code": rd.get("venue_code") or "ST",
            "venue_name": rd.get("venue_name") or "沙田",
            "meeting_type": rd.get("meeting_type") or "",
            "total_races": len(races),
            "finished_races": finished_count,
            "data_mode": "live",
            "file": f"history/{path.name}",
            "generated_at": payload.get("generated_at"),
        }
        kept_entries.append(entry)
        kept_payloads.append((fdate, payload))

    kept_entries.sort(key=lambda x: x["date"], reverse=True)
    kept_payloads.sort(key=lambda x: x[0], reverse=True)

    # 確保 data/latest_raceday.json 永遠與最新真實賽馬日同步
    if kept_payloads:
        latest_path.parent.mkdir(parents=True, exist_ok=True)
        latest_path.write_text(
            json.dumps(kept_payloads[0][1], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "retention_days": retention_days,
                "latest_file": "latest_raceday.json",
                "racedays": kept_entries,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return kept_entries


def save_raceday_outputs(dataset: dict[str, Any]) -> Path:
    """輸出至 data/history/YYYY-MM-DD.json、同步 data/latest_raceday.json 並維護 7 天滾動索引。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)

    rd = dataset["raceday"]
    date_str = rd.get("date") or datetime.now().strftime("%Y-%m-%d")
    history_path = HISTORY_DIR / f"{date_str}.json"

    serialized = json.dumps(dataset, ensure_ascii=False, indent=2)
    history_path.write_text(serialized, encoding="utf-8")

    ref_dt = _parse_iso_date(date_str) or date.today()
    entries = prune_and_rebuild_history_index(reference_date=ref_dt)
    logger.info(
        "已寫入 %s 與 %s（目前保留 %d 個 7 天內真實賽馬日）。",
        history_path,
        LATEST_RACEDAY_PATH,
        len(entries),
    )
    return history_path


def _apply_race_result_to_horses(
    horses: list[dict[str, Any]],
    race_result: dict[str, Any],
) -> None:
    """將已完賽場次的實際名次與開跑最終賠率套用至各馬匹資料。"""
    runners_map = race_result.get("runners") or {}
    for h in horses:
        sno = h["saddle_no"]
        res = runners_map.get(sno)
        if res:
            h["actual_result"] = {
                "rank": res.get("rank"),
                "rank_text": res.get("rank_text"),
                "beaten_lengths": res.get("beaten_lengths"),
                "finish_time": res.get("finish_time"),
                "win_odds": res.get("win_odds"),
            }
            # 若開跑前未抓到即時賠率，以馬會官方最終獨贏賠率補齊以進行精準值博率覆盤
            if h.get("win_odds") is None and res.get("win_odds") is not None:
                h["win_odds"] = res["win_odds"]
        else:
            h["actual_result"] = None


def run_live_scrape(
    race_date: Optional[str] = None,
    venue_code: Optional[str] = None,
    target_races: Optional[list[int]] = None,
    skip_workouts: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """執行完整 HKJC 網站真實爬蟲（全部場次排位表、賽績、試閘快跳、賠率與已完賽覆盤賽果）。"""
    with HKJCClient(force_refresh=force_refresh, use_playwright_fallback=False) as client:
        logger.info("正在自動偵測最新公佈排位的香港賽馬日...")
        detected = detect_raceday_and_races(client, race_date=race_date, venue_code=venue_code)
        if not detected["race_params"]:
            raise RuntimeError("未能從 HKJC 排位表偵測到已公佈之賽馬日場次。")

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

        races_out: list[dict[str, Any]] = []
        horse_cache_mem: dict[str, dict[str, Any]] = {}

        for rp in race_params_list:
            rno = int(rp["RaceNo"])
            logger.info("處理第 %d 場排位表與賽果...", rno)
            if detected.get("initial_race_no") == rno and detected.get("initial_race_data"):
                rc = detected["initial_race_data"]
            else:
                rc = fetch_racecard(client, rp)

            # 嘗試抓取即時獨贏賠率與已完賽官方賽果／派彩
            odds_map, odds_ts = fetch_race_win_odds(client, rd_date, rd_venue, rno)
            race_result = fetch_race_result(client, rd_date, rd_venue, rno)
            is_finished = bool(race_result.get("is_finished"))
            if is_finished:
                top_names = "、".join(
                    f"第{x['rank']}名 {x['saddle_no']}號{x['horse_name']}"
                    for x in (race_result.get("top3") or [])
                )
                logger.info("  [已完賽] 第 %d 場賽果：%s", rno, top_names)

            horses_out: list[dict[str, Any]] = []
            past_runs_by_horse: dict[str, list[dict[str, Any]]] = {}

            for h in rc.get("horses") or []:
                hid = h.get("horse_id") or ""
                hname = h.get("horse_name") or ""
                logger.info("  -> 馬匹：%2d號 %s (%s)", h["saddle_no"], hname, hid)

                if hid and hid in horse_cache_mem:
                    prof, wk = horse_cache_mem[hid]["prof"], horse_cache_mem[hid]["wk"]
                else:
                    try:
                        prof = fetch_horse_profile(client, hid)
                    except Exception as exc:
                        logger.warning("     抓取馬匹 %s 賽績失敗：%s", hname, exc)
                        prof = {
                            "current_rating": None,
                            "season_start_rating": None,
                            "last_win_rating": None,
                            "past_runs": [],
                        }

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

                # 防資料洩漏：嚴格排除當日或之後的賽績，確保賽後覆盤完全基於賽前資訊
                pre_race_runs = [
                    r for r in (prof.get("past_runs") or [])
                    if not r.get("date") or r["date"] < rd_date
                ]
                enriched_runs = enrich_runs_with_pace(pre_race_runs, std_times)
                past_runs_by_horse[hid or str(h["saddle_no"])] = enriched_runs

                cur_rtg = h.get("current_rating") if h.get("current_rating") is not None else prof.get("current_rating")
                last_win_rtg = next(
                    (r["rating"] for r in enriched_runs if r.get("rank") == 1 and r.get("rating") is not None),
                    None,
                )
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
                        "actual_result": None,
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

            if is_finished:
                _apply_race_result_to_horses(horses_out, race_result)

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
                    "is_finished": is_finished,
                    "actual_result": {
                        "top3": race_result.get("top3") or [],
                        "dividends": race_result.get("dividends") or {"win": [], "place": [], "quinella": []},
                    }
                    if is_finished
                    else None,
                    "horses": horses_out,
                }
            )

        races_out.sort(key=lambda x: x["race_no"])
        first_race = races_out[0] if races_out else {}
        first_hour = int((first_race.get("start_time") or "13:00").split(":")[0])
        finished_races = sum(1 for r in races_out if r.get("is_finished"))

        dataset = {
            "schema_version": "1.1.0",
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
                "finished_races": finished_races,
            },
            "races": races_out,
        }
        logger.info(
            "完成爬取：共 %d 場（其中 %d 場已完賽）；網路請求 %d 次，本地快取命中 %d 次。",
            len(races_out),
            finished_races,
            client.request_count,
            client.cache_hits,
        )
        return dataset


def run_results_and_odds_refresh() -> None:
    """僅重新抓取現有最新賽馬日的已完賽賽果、派彩與即時獨贏賠率。"""
    if not LATEST_RACEDAY_PATH.exists():
        raise FileNotFoundError(f"找不到 {LATEST_RACEDAY_PATH}，請先執行 py -m scraper.run。")

    dataset = json.loads(LATEST_RACEDAY_PATH.read_text(encoding="utf-8"))
    rd = dataset["raceday"]

    with HKJCClient(force_refresh=True, use_playwright_fallback=False) as client:
        for race in dataset.get("races") or []:
            rno = race["race_no"]
            odds_map, odds_ts = fetch_race_win_odds(client, rd["date"], rd["venue_code"], rno)
            if odds_map:
                for h in race.get("horses") or []:
                    if h["saddle_no"] in odds_map:
                        h["win_odds"] = odds_map[h["saddle_no"]]
                        h["odds_updated_at"] = odds_ts

            race_result = fetch_race_result(client, rd["date"], rd["venue_code"], rno)
            if race_result.get("is_finished"):
                race["is_finished"] = True
                race["actual_result"] = {
                    "top3": race_result.get("top3") or [],
                    "dividends": race_result.get("dividends") or {"win": [], "place": [], "quinella": []},
                }
                _apply_race_result_to_horses(race.get("horses") or [], race_result)

    rd["finished_races"] = sum(1 for r in (dataset.get("races") or []) if r.get("is_finished"))
    dataset["generated_at"] = datetime.now(timezone.utc).isoformat()
    save_raceday_outputs(dataset)


def main() -> None:
    parser = argparse.ArgumentParser(description="HKJC 香港賽馬真實數據與賽後覆盤爬蟲")
    parser.add_argument("--results-only", action="store_true", help="僅更新現有賽馬日的賽果、派彩與賠率")
    parser.add_argument("--date", type=str, default=None, help="指定賽馬日期（YYYY-MM-DD）")
    parser.add_argument("--venue", type=str, default=None, help="指定馬場代碼（ST 或 HV）")
    parser.add_argument("--races", type=str, default=None, help="指定場次列表，如 1,2,3")
    parser.add_argument("--skip-workouts", action="store_true", help="略過試閘與快跳頁面以加快速度")
    parser.add_argument("--force-refresh", action="store_true", help="忽略本地快取強制重新抓取")

    args = parser.parse_args()

    if args.results_only:
        run_results_and_odds_refresh()
        return

    target_races = [int(x.strip()) for x in args.races.split(",") if x.strip().isdigit()] if args.races else None
    dataset = run_live_scrape(
        race_date=args.date,
        venue_code=args.venue,
        target_races=target_races,
        skip_workouts=args.skip_workouts,
        force_refresh=args.force_refresh,
    )
    save_raceday_outputs(dataset)


if __name__ == "__main__":
    main()
