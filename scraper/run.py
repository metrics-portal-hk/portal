"""HKJC 真實賽馬數據爬蟲與分析主入口 CLI（支援即時 WIN/PLA 賠率快速更新、臨場最後 5 分鐘每分鐘監控、已完賽覆盤與 16 天滾動歷史）。

使用方式：
    py -m scraper.run                             # 完整抓取最新真實賽馬日（排位、往績、試閘快跳、WIN/PLA 賠率與賽果）
    py scraper/fetch_hkjc.py --odds-only          # 快速模式：只更新 WIN/PLA 即時賠率、彩池與重算 EV
    py -m scraper.run --live-window               # 臨場高頻監控：開跑前 5 分鐘內每 60 秒更新直至開跑，否則單次更新即退出
    py -m scraper.run --results-only              # 刷新已完賽賽果、派彩與賠率
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from analyzer.data_sanitizer import sanitize_raceday_payload
from analyzer.data_validator import validate_and_heal_raceday, verify_result_horses_match
from analyzer.linear_f_engine import apply_linear_f_and_tags_to_raceday
from scraper.analytics.connections_analyzer import (
    analyze_connections,
    analyze_rail_and_layoff,
    build_jockey_trainer_stats,
)
from scraper.analytics.feature_scorer import compute_race_model_features, recalculate_race_ev
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.incident_closing_analyzer import (
    analyze_closing_kick,
    analyze_last_run_incident,
)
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
from scraper.analytics.running_sectional_analyzer import analyze_running_sectional_profile
from scraper.analytics.vet_pedigree_analyzer import analyze_vet_and_pedigree
from scraper.config import (
    DATA_DIR,
    HISTORY_DIR,
    HISTORY_RETENTION_DAYS,
    INDEX_PATH,
    LATEST_RACEDAY_PATH,
    PROJECT_ROOT,
    SECTIONAL_TIME_URL,
)
from scraper.http_client import HKJCClient
from scraper.mode_b_helper import enrich_and_settle_mode_b
from scraper.parsers.horse_parser import fetch_horse_profile
from scraper.parsers.incident_parser import fetch_race_last_incidents
from scraper.parsers.odds_parser import fetch_race_wp_odds
from scraper.parsers.racecard_parser import (
    detect_local_raceday_lightweight,
    detect_raceday_and_races,
    fetch_racecard,
)
from scraper.parsers.results_parser import fetch_race_result
from scraper.parsers.sectional_parser import (
    fetch_race_sectionals,
    lookup_std_last_400m,
    parse_sectional_html,
)
from scraper.parsers.standard_time_parser import fetch_standard_times
from scraper.parsers.vet_parser import (
    fetch_race_vet_records,
    read_horse_static_cache,
    write_horse_static_cache,
)
from scraper.parsers.workout_parser import fetch_horse_workouts

HK_TZ = timezone(timedelta(hours=8))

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
    """清理超過指定保留天數（預設 16 天）的舊賽事紀錄（與非真實資料），並重新建置 data/index.json。"""
    history_dir.mkdir(parents=True, exist_ok=True)
    ref = reference_date or date.today()

    # 找出歷史檔中的最新日期，取 max(今天, 最新真實賽馬日) 作為滾動保留窗口基準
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
    """寫檔前自我檢測＋自動更正，並輸出至 data/history/YYYY-MM-DD.json 與 data/latest_raceday.json。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)

    report = validate_and_heal_raceday(dataset, verbose=True)
    cleared_nos = set(report.get("cleared_odds_race_nos") or [])
    if cleared_nos:
        for race in dataset.get("races") or []:
            if int(race.get("race_no") or 0) in cleared_nos:
                recalculate_race_ev(race)
        apply_linear_f_and_tags_to_raceday(dataset)

    enrich_and_settle_mode_b(dataset)

    rd = dataset["raceday"]
    date_str = rd.get("date") or datetime.now().strftime("%Y-%m-%d")
    history_path = HISTORY_DIR / f"{date_str}.json"

    serialized = json.dumps(dataset, ensure_ascii=False, indent=2)
    history_path.write_text(serialized, encoding="utf-8")

    ref_dt = _parse_iso_date(date_str) or date.today()
    entries = prune_and_rebuild_history_index(reference_date=ref_dt)
    logger.info(
        "已寫入 %s 與 %s（目前保留 %d 個 %d 天內真實賽馬日）。",
        history_path,
        LATEST_RACEDAY_PATH,
        len(entries),
        HISTORY_RETENTION_DAYS,
    )
    return history_path


def _apply_race_result_to_horses(
    horses: list[dict[str, Any]],
    race_result: dict[str, Any],
) -> bool:
    """將已完賽場次的實際名次與開跑最終賠率套用至各馬匹資料（先作馬名／馬號防錯配核對）。"""
    ok_match, mismatches = verify_result_horses_match(horses, race_result)
    if not ok_match:
        logger.warning("[GUARD] 拒絕套用錯配馬匹賽果：%s", "; ".join(mismatches))
        for h in horses:
            h["actual_result"] = None
        return False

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
    return True


def apply_post_race_sectionals_to_race(
    client: HKJCClient,
    horses: list[dict[str, Any]],
    race_no: int,
    race_date_iso: str,
    venue_code: str,
    surface: str,
    distance_m: int,
    race_class: str,
) -> int:
    """抓取並回填單場賽後沿途走位（actual_result.running_position）與尾 400 米段速（running_sectional）。"""
    try:
        sec_map = fetch_race_sectionals(client, race_date_iso, int(race_no))
    except Exception as exc:
        logger.warning("第 %d 場分段時間抓取略過：%s", race_no, exc)
        return 0
    if not sec_map:
        return 0

    std_400 = lookup_std_last_400m(venue_code, surface, int(distance_m or 1200), race_class)
    filled = 0
    for h in horses:
        if h.get("scratched"):
            continue
        sno = h.get("saddle_no")
        hid = str(h.get("horse_id") or "")
        brand = hid.split("_")[-1] if "_" in hid else ""
        hname = str(h.get("horse_name") or "").strip()

        sec_item = (
            sec_map.get(f"saddle:{sno}")
            or (sec_map.get(brand) if brand else None)
            or (sec_map.get(hname) if hname else None)
        )
        if not sec_item:
            continue

        ar = h.get("actual_result")
        if isinstance(ar, dict) and sec_item.get("running_position"):
            ar["running_position"] = sec_item["running_position"]

        rs = h.get("running_sectional")
        if not isinstance(rs, dict):
            rs = {}
            h["running_sectional"] = rs

        l400 = sec_item.get("last_400m_sec")
        if l400 is not None:
            rs["last_400m_sec"] = l400
            rs["last_400m_rank"] = sec_item.get("last_400m_rank")
            rs["last_200m_sec"] = sec_item.get("last_200m_sec")
            rs["last_200m_rank"] = sec_item.get("last_200m_rank")
            rs["section_splits"] = sec_item.get("section_splits") or []

            diff_sec = round(float(l400) - float(std_400), 2)
            splits = list(rs.get("recent_splits") or [])
            if not any(
                isinstance(s, dict) and s.get("date") == race_date_iso and int(s.get("race_no") or 0) == int(race_no)
                for s in splits
            ):
                splits.insert(
                    0,
                    {
                        "date": race_date_iso,
                        "race_no": int(race_no),
                        "last_400m_sec": l400,
                        "last_400m_rank": sec_item.get("last_400m_rank"),
                        "last_200m_sec": sec_item.get("last_200m_sec"),
                        "std_last_400m": std_400,
                        "diff_sec": diff_sec,
                    },
                )
            rs["recent_splits"] = splits[:6]
            diffs = [float(s["diff_sec"]) for s in rs["recent_splits"] if isinstance(s, dict) and isinstance(s.get("diff_sec"), (int, float))]
            if diffs:
                rs["avg_last_400m_diff_sec"] = round(sum(diffs) / len(diffs), 2)
            filled += 1
        elif sec_item.get("running_position"):
            filled += 1
    return filled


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
        all_past_runs_pool: list[dict[str, Any]] = []
        past_runs_by_race_horse: dict[tuple[int, str], list[dict[str, Any]]] = {}

        # 若本賽馬日已有舊檔，保留歷史賠率快照（供追蹤初賠 → 現賠之臨場落飛）
        existing_odds_history: dict[tuple[int, int], list[dict[str, Any]]] = {}
        existing_file = HISTORY_DIR / f"{rd_date}.json"
        if existing_file.exists():
            try:
                old_ds = json.loads(existing_file.read_text(encoding="utf-8"))
                for old_r in old_ds.get("races") or []:
                    old_rno = old_r.get("race_no")
                    for old_h in old_r.get("horses") or []:
                        old_sno = old_h.get("saddle_no")
                        hist = old_h.get("odds_history") or []
                        if not hist and isinstance(old_h.get("win_odds"), (int, float)):
                            hist = [
                                {
                                    "ts": old_h.get("odds_updated_at") or "",
                                    "win_odds": old_h["win_odds"],
                                    "place_odds": old_h.get("place_odds"),
                                }
                            ]
                        if old_rno and old_sno and hist:
                            existing_odds_history[(int(old_rno), int(old_sno))] = hist
            except Exception:
                pass

        for rp in race_params_list:
            rno = int(rp["RaceNo"])
            logger.info("處理第 %d 場排位表與賽果...", rno)
            if detected.get("initial_race_no") == rno and detected.get("initial_race_data"):
                rc = detected["initial_race_data"]
            else:
                rc = fetch_racecard(client, rp)

            # 優先透過 bet.hkjc.com 背後 GraphQL API（受限時自動 Playwright 備援）抓取 WIN/PLA 即時賠率與彩池
            wp_info = fetch_race_wp_odds(client, rd_date, rd_venue, rno)
            win_odds_map = wp_info.get("win_odds") or {}
            place_odds_map = wp_info.get("place_odds") or {}
            win_drop_map = wp_info.get("win_odds_drop") or {}
            qin_metrics_map = wp_info.get("qin_metrics") or {}
            qpl_metrics_map = wp_info.get("qpl_metrics") or {}
            hot_favs = set(wp_info.get("hot_favourites") or [])
            odds_ts = wp_info.get("odds_updated_at")

            rc_post_time = rc.get("post_time") or rc.get("start_time") or ""
            race_result = fetch_race_result(
                client,
                rd_date,
                rd_venue,
                rno,
                post_time_hkt=rc_post_time,
                expected_horses=rc.get("horses") or [],
            )
            race_incidents_map = fetch_race_last_incidents(client, rno)
            race_vet_map = fetch_race_vet_records(client, rno)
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
                hid_key = hid or str(h["saddle_no"])
                past_runs_by_horse[hid_key] = enriched_runs
                past_runs_by_race_horse[(rno, hid_key)] = enriched_runs
                for pr_item in enriched_runs:
                    all_past_runs_pool.append(
                        {
                            "date": pr_item.get("date"),
                            "horse_id": hid_key,
                            "jockey": pr_item.get("jockey"),
                            "trainer": pr_item.get("trainer") or h.get("trainer"),
                            "rank": pr_item.get("rank"),
                        }
                    )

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
                gear_changes = analyze_gear_changes(h.get("gear") or "", enriched_runs)
                cls_dist_changes = analyze_class_and_distance_changes(
                    race_class=rc.get("race_class") or "",
                    rating_band=rc.get("rating_band") or "",
                    distance_m=int(rc.get("distance_m") or 1200),
                    all_pre_runs=enriched_runs,
                )
                has_change_signal = bool(
                    gear_changes["has_change"]
                    or cls_dist_changes["is_class_drop"]
                    or cls_dist_changes["distance_change_type"] is not None
                )

                cur_win_odds = win_odds_map.get(h["saddle_no"])
                cur_place_odds = place_odds_map.get(h["saddle_no"])
                odds_history = update_horse_odds_history(
                    existing_odds_history.get((rno, h["saddle_no"])),
                    cur_win_odds,
                    cur_place_odds,
                    odds_ts,
                )

                race_rail_code = rc.get("rail_code") or ""
                rail_layoff = analyze_rail_and_layoff(
                    race_date_iso=rd_date,
                    surface=rc.get("surface") or "草地",
                    rail_code=race_rail_code,
                    draw=h.get("draw"),
                    pre_race_runs=enriched_runs,
                    barrier_trials=wk.get("barrier_trials") or [],
                )

                # 上仗競賽事件受阻偵測（若無資料安全略過）
                brand_no = h.get("brand_no") or (hid.split("_")[-1] if "_" in hid else "")
                inc_entry = race_incidents_map.get(brand_no) or race_incidents_map.get(hname) or {}
                prev_date_str = enriched_runs[0].get("date") if enriched_runs else inc_entry.get("date")
                last_run_incident = analyze_last_run_incident(inc_entry.get("incident_text"), prev_run_date=prev_date_str)

                # 沿途走位與末段 400m/200m 衝刺對比（讀取本地快取分段檔，零額外耗時網路請求）
                cached_splits: list[dict[str, Any]] = []
                for pr_item in enriched_runs[:3]:
                    pr_dt = pr_item.get("date") or ""
                    pr_rno = pr_item.get("race_no")
                    if pr_dt and pr_rno:
                        parts_dt = pr_dt.split("-")
                        if len(parts_dt) == 3:
                            sec_cpath = client._build_cache_path(
                                "sectional",
                                SECTIONAL_TIME_URL,
                                params={"racedate": f"{parts_dt[2]}/{parts_dt[1]}/{parts_dt[0]}", "RaceNo": str(pr_rno)},
                            )
                            if sec_cpath.exists():
                                smap = parse_sectional_html(sec_cpath.read_text(encoding="utf-8", errors="ignore"))
                                hit = smap.get(brand_no) or smap.get(hname)
                                if hit:
                                    cached_splits.append({"date": pr_dt, **hit})
                closing_kick = analyze_closing_kick(enriched_runs, cached_splits)

                # 恆常維度 A：沿途走位與末段衝刺結構（結合移欄 × 場地交叉評分）
                race_meta_for_horse = {
                    "venue_code": rd_venue,
                    "distance_m": int(rc.get("distance_m") or 1200),
                    "surface": rc.get("surface") or "草地",
                    "rail_code": race_rail_code,
                    "going_category": rc.get("going_category") or "fast",
                }
                running_sectional = analyze_running_sectional_profile(
                    enriched_runs,
                    recent_sectionals=cached_splits,
                    race_meta=race_meta_for_horse,
                    draw=h.get("draw"),
                )

                # 恆常維度 B：健康紀錄、喘鳴症與血統適應性（優先命中 data/horse_cache/ 7 天靜態快取）
                static_cache = read_horse_static_cache(hid)
                pedigree_data = (prof.get("pedigree") or {}) if any((prof.get("pedigree") or {}).values()) else ((static_cache or {}).get("pedigree") or {})
                vet_records = race_vet_map.get(hname) or (static_cache or {}).get("vet_records") or []
                if hid and (static_cache is None or race_vet_map.get(hname)):
                    write_horse_static_cache(hid, hname, pedigree_data, vet_records)

                vet_pedigree = analyze_vet_and_pedigree(
                    race_date_iso=rd_date,
                    race_meta=race_meta_for_horse,
                    pedigree=pedigree_data,
                    vet_records=vet_records,
                    pre_race_runs=enriched_runs,
                    barrier_trials=wk.get("barrier_trials") or [],
                    cls_dist_changes=cls_dist_changes,
                    rail_layoff=rail_layoff,
                    last_incident_text=last_run_incident.get("incident_text") or "",
                )

                if (
                    rail_layoff["is_narrow_inner_draw"]
                    or rail_layoff["is_long_layoff_warn"]
                    or last_run_incident["has_incident"]
                    or closing_kick["has_closing_kick"]
                    or running_sectional.get("badge")
                    or vet_pedigree.get("badges")
                ):
                    has_change_signal = True

                horse_obj: dict[str, Any] = {
                    "saddle_no": h["saddle_no"],
                    "horse_id": hid,
                    "horse_name": hname,
                    "draw": h.get("draw"),
                    "weight_lb": h.get("weight_lb"),
                    "jockey": h.get("jockey") or "",
                    "trainer": h.get("trainer") or "",
                    "gear": h.get("gear") or "",
                    "gear_changes": gear_changes,
                    "class_distance_changes": cls_dist_changes,
                    "connections": None,
                    "rail_layoff": rail_layoff,
                    "last_run_incident": last_run_incident,
                    "closing_kick": closing_kick,
                    "running_sectional": running_sectional,
                    "vet_pedigree": vet_pedigree,
                    "has_change_signal": has_change_signal,
                    "pace_fit": None,
                    "scratched": bool(h.get("scratched")),
                    "win_odds": cur_win_odds,
                    "place_odds": cur_place_odds,
                    "odds_history": odds_history,
                    "hot_favourite": h["saddle_no"] in hot_favs,
                    "odds_updated_at": odds_ts,
                    "live_odds_module": None,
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
                horses_out.append(horse_obj)

            if is_finished:
                if not _apply_race_result_to_horses(horses_out, race_result):
                    is_finished = False
                    race_result = {
                        "is_finished": False,
                        "top3": [],
                        "runners": {},
                        "dividends": {"win": [], "place": [], "quinella": [], "quinella_place": {}},
                    }
                else:
                    apply_post_race_sectionals_to_race(
                        client,
                        horses_out,
                        rno,
                        rd_date,
                        rd_venue,
                        race_meta.get("surface") or "",
                        int(race_meta.get("distance_m") or 1200),
                        race_meta.get("race_class") or "",
                    )

            # 計算獨立「臨場落飛與多彩池（WIN/PLA + QIN/QPL）」模組（30% 動態權重）
            win_inv_sum = sum(
                1.0 / float(x["win_odds"])
                for x in horses_out
                if not x.get("scratched") and isinstance(x.get("win_odds"), (int, float)) and x["win_odds"] > 1.0
            )
            for h_obj in horses_out:
                if not h_obj.get("odds_history") and h_obj.get("win_odds"):
                    h_obj["odds_history"] = update_horse_odds_history(
                        [],
                        h_obj.get("win_odds"),
                        h_obj.get("place_odds"),
                        h_obj.get("odds_updated_at") or odds_ts,
                    )
                w_odd = h_obj.get("win_odds")
                win_imp = (
                    (1.0 / float(w_odd)) / win_inv_sum
                    if win_inv_sum > 0 and isinstance(w_odd, (int, float)) and w_odd > 1.0
                    else None
                )
                mod = analyze_live_odds_movement(
                    h_obj,
                    hkjc_odds_drop_value=win_drop_map.get(h_obj["saddle_no"]),
                    qin_info=qin_metrics_map.get(h_obj["saddle_no"]),
                    qpl_info=qpl_metrics_map.get(h_obj["saddle_no"]),
                    win_implied_prob=win_imp,
                )
                h_obj["live_odds_module"] = mod
                if mod["market_signals"]:
                    h_obj["has_change_signal"] = True

            pace_forecast = forecast_race_pace(horses_out)
            going_cat_now = rc.get("going_category") or "fast"
            for h_obj in horses_out:
                h_obj["pace_fit"] = evaluate_horse_pace_fit(h_obj, pace_forecast, going_cat_now)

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
                "going_category": going_cat_now,
            }
            compute_race_model_features(horses_out, race_meta, pace_forecast, past_runs_by_horse)

            race_entry = {
                "race_no": rno,
                "race_name": rc.get("race_name") or f"第 {rno} 場",
                "race_class": rc.get("race_class") or "第四班",
                "rating_band": rc.get("rating_band") or "",
                "distance_m": rc.get("distance_m") or 1200,
                "surface": rc.get("surface") or "草地",
                "rail_code": rc.get("rail_code") or "",
                "rail_config": rc.get("rail_config") or "",
                "going": rc.get("going") or "好地",
                "going_category": rc.get("going_category") or "fast",
                "post_time": rc.get("post_time") or rc.get("start_time") or "",
                "start_time": rc.get("post_time") or rc.get("start_time") or "",
                "standard_time_sec": std_sec,
                "pace_forecast": pace_forecast,
                "odds_updated_at": odds_ts,
                "odds_source": wp_info.get("source"),
                "win_pool_investment": wp_info.get("win_pool_investment"),
                "place_pool_investment": wp_info.get("place_pool_investment"),
                "is_finished": is_finished,
                "actual_result": {
                    "top3": race_result.get("top3") or [],
                    "dividends": race_result.get("dividends") or {"win": [], "place": [], "quinella": [], "quinella_place": {}},
                }
                if is_finished
                else None,
                "horses": horses_out,
            }
            races_out.append(race_entry)

        # 全日彙整騎練合作統計（結合全場過往賽績與本地歷史存檔，嚴格排除當日賽果防洩漏）並重算含人馬加權之模型特徵
        jt_stats_map = build_jockey_trainer_stats(all_past_runs_pool, before_date=rd_date, include_local_history=True)
        for race_entry in races_out:
            rno_i = race_entry["race_no"]
            race_runs_map: dict[str, list[dict[str, Any]]] = {}
            for h_obj in race_entry["horses"]:
                hid_key = h_obj.get("horse_id") or str(h_obj.get("saddle_no"))
                pre_runs = past_runs_by_race_horse.get((rno_i, hid_key), h_obj.get("recent_runs") or [])
                race_runs_map[hid_key] = pre_runs
                conn = analyze_connections(
                    h_obj.get("jockey") or "",
                    h_obj.get("trainer") or "",
                    pre_runs,
                    jt_stats_map,
                )
                h_obj["connections"] = conn
                if conn["has_connection_signal"]:
                    h_obj["has_change_signal"] = True

            race_meta_i = {
                "venue_code": rd_venue,
                "distance_m": race_entry["distance_m"],
                "surface": race_entry["surface"],
                "going_category": race_entry["going_category"],
            }
            compute_race_model_features(
                race_entry["horses"],
                race_meta_i,
                race_entry["pace_forecast"],
                race_runs_map,
            )
            recalculate_race_ev(race_entry)

        races_out.sort(key=lambda x: x["race_no"])
        first_race = races_out[0] if races_out else {}
        first_hour = int((first_race.get("start_time") or "13:00").split(":")[0])
        finished_races = sum(1 for r in races_out if r.get("is_finished"))
        latest_odds_ts = max(
            (r["odds_updated_at"] for r in races_out if r.get("odds_updated_at")),
            default=datetime.now(timezone.utc).isoformat(),
        )

        dataset = {
            "schema_version": "1.2.0",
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
                "odds_updated_at": latest_odds_ts,
            },
            "races": races_out,
        }
        apply_linear_f_and_tags_to_raceday(dataset)
        logger.info(
            "完成爬取：共 %d 場（其中 %d 場已完賽）；網路請求 %d 次，本地快取命中 %d 次。",
            len(races_out),
            finished_races,
            client.request_count,
            client.cache_hits,
        )
        return dataset


def run_odds_only_update(
    race_date: Optional[str] = None,
    target_races: Optional[list[int]] = None,
    check_results: bool = True,
) -> dict[str, Any]:
    """快速更新模式（--odds-only）：只重抓即時 WIN/PLA 賠率與彩池並重算 EV，不重抓馬匹往績。"""
    source_path = (HISTORY_DIR / f"{race_date}.json") if race_date else LATEST_RACEDAY_PATH
    if not source_path.exists():
        raise FileNotFoundError(f"找不到 {source_path}，請先執行完整抓取 py -m scraper.run。")

    dataset = json.loads(source_path.read_text(encoding="utf-8"))
    validate_and_heal_raceday(dataset, verbose=True)
    rd = dataset["raceday"]
    rd_date = rd["date"]
    rd_venue = rd["venue_code"]

    updated_races = 0
    latest_odds_ts: Optional[str] = None
    meeting_total_inv: Optional[int] = rd.get("total_investment")

    with HKJCClient(force_refresh=True, use_playwright_fallback=True) as client:
        for race in dataset.get("races") or []:
            rno = race["race_no"]
            if target_races and rno not in target_races:
                continue

            wp = fetch_race_wp_odds(client, rd_date, rd_venue, rno, include_pool_investment=True)
            win_map = wp.get("win_odds") or {}
            pla_map = wp.get("place_odds") or {}
            win_drop_map = wp.get("win_odds_drop") or {}
            qin_metrics_map = wp.get("qin_metrics") or {}
            qpl_metrics_map = wp.get("qpl_metrics") or {}
            hot_favs = set(wp.get("hot_favourites") or [])
            odds_ts = wp.get("odds_updated_at")

            if win_map or pla_map:
                updated_races += 1
                race["odds_updated_at"] = odds_ts
                race["odds_source"] = wp.get("source")
                if wp.get("win_pool_investment") is not None:
                    race["win_pool_investment"] = wp["win_pool_investment"]
                if wp.get("place_pool_investment") is not None:
                    race["place_pool_investment"] = wp["place_pool_investment"]
                if wp.get("meeting_total_investment") is not None:
                    meeting_total_inv = wp["meeting_total_investment"]
                if odds_ts and (not latest_odds_ts or str(odds_ts) > str(latest_odds_ts)):
                    latest_odds_ts = str(odds_ts)

                for h in race.get("horses") or []:
                    sno = h["saddle_no"]
                    if sno in win_map:
                        h["win_odds"] = win_map[sno]
                    if sno in pla_map:
                        h["place_odds"] = pla_map[sno]
                    h["hot_favourite"] = sno in hot_favs
                    if odds_ts:
                        h["odds_updated_at"] = odds_ts

                win_inv_sum = sum(
                    1.0 / float(x["win_odds"])
                    for x in (race.get("horses") or [])
                    if not x.get("scratched") and isinstance(x.get("win_odds"), (int, float)) and x["win_odds"] > 1.0
                )
                for h in race.get("horses") or []:
                    sno = h["saddle_no"]
                    h["odds_history"] = update_horse_odds_history(
                        h.get("odds_history"),
                        h.get("win_odds"),
                        h.get("place_odds"),
                        odds_ts,
                    )
                    w_odd = h.get("win_odds")
                    win_imp = (
                        (1.0 / float(w_odd)) / win_inv_sum
                        if win_inv_sum > 0 and isinstance(w_odd, (int, float)) and w_odd > 1.0
                        else None
                    )
                    mod = analyze_live_odds_movement(
                        h,
                        hkjc_odds_drop_value=win_drop_map.get(sno),
                        qin_info=qin_metrics_map.get(sno),
                        qpl_info=qpl_metrics_map.get(sno),
                        win_implied_prob=win_imp,
                    )
                    h["live_odds_module"] = mod
                    h.pop("live_sectional_module", None)
                    if mod["market_signals"]:
                        h["has_change_signal"] = True

                logger.info(
                    "第 %d 場即時賠率更新完成（來源：%s，獨贏 %d / 位置 %d / QIN %d / QPL %d）",
                    rno,
                    wp.get("source"),
                    len(win_map),
                    len(pla_map),
                    len(qin_metrics_map),
                    len(qpl_metrics_map),
                )

            # 針對尚未完賽的場次順帶檢查是否剛完賽，即時補齊賽果與派彩（具 3 層防錯配閘門）
            if check_results and not race.get("is_finished"):
                rc_post_time = race.get("post_time") or race.get("start_time") or ""
                race_result = fetch_race_result(
                    client,
                    rd_date,
                    rd_venue,
                    rno,
                    post_time_hkt=rc_post_time,
                    expected_horses=race.get("horses") or [],
                )
                if race_result.get("is_finished"):
                    if _apply_race_result_to_horses(race.get("horses") or [], race_result):
                        race["is_finished"] = True
                        race["actual_result"] = {
                            "top3": race_result.get("top3") or [],
                            "dividends": race_result.get("dividends") or {"win": [], "place": [], "quinella": [], "quinella_place": {}},
                        }
                        apply_post_race_sectionals_to_race(
                            client,
                            race.get("horses") or [],
                            rno,
                            rd_date,
                            rd_venue,
                            race.get("surface") or "",
                            int(race.get("distance_m") or 1200),
                            race.get("race_class") or "",
                        )
                        logger.info("第 %d 場已更新為完賽並寫入賽果派彩。", rno)

            recalculate_race_ev(race)

    now_iso = datetime.now(timezone.utc).isoformat()
    rd["finished_races"] = sum(1 for r in (dataset.get("races") or []) if r.get("is_finished"))
    rd["odds_updated_at"] = latest_odds_ts or now_iso
    if meeting_total_inv is not None:
        rd["total_investment"] = meeting_total_inv
    dataset["schema_version"] = "1.2.0"
    dataset["generated_at"] = now_iso

    apply_linear_f_and_tags_to_raceday(dataset)
    save_raceday_outputs(dataset)
    logger.info("快速賠率與值博率更新完成（共刷新 %d 場，更新時間 %s）。", updated_races, rd["odds_updated_at"])
    return dataset


def evaluate_raceday_window(
    detection: dict[str, Any],
    mode: str,
    today_hk: Optional[date] = None,
) -> dict[str, Any]:
    """依據香港時間今日日期與執行模式判斷是否放行抓取。"""
    ref_today = today_hk or datetime.now(HK_TZ).date()
    is_local = bool(detection.get("is_local_meeting"))
    rdate_str = detection.get("date") or ""
    vcode = (detection.get("venue_code") or "").upper()
    vname = detection.get("venue_name") or ""
    rdate = _parse_iso_date(rdate_str)

    if not is_local or rdate is None or vcode not in ("ST", "HV"):
        msg = "今日無香港本地賽馬賽事，自動跳過" if mode in ("odds-only", "results-only") else "非賽前排位更新窗口，自動跳過"
        return {
            "should_run": False,
            "reason": msg,
            "today_hk": ref_today.isoformat(),
            "raceday_date": "",
            "venue_code": "",
            "venue_name": "",
        }

    delta_days = (rdate - ref_today).days

    if mode in ("odds-only", "results-only"):
        if delta_days == 0:
            return {
                "should_run": True,
                "reason": f"確認今日（{ref_today.isoformat()}）有本地賽事：{vname}（{vcode}），放行執行 {mode}",
                "today_hk": ref_today.isoformat(),
                "raceday_date": rdate.isoformat(),
                "venue_code": vcode,
                "venue_name": vname,
            }
        return {
            "should_run": False,
            "reason": f"今日無香港本地賽馬賽事，自動跳過（香港今日 {ref_today.isoformat()}，最近本地賽馬日為 {rdate.isoformat()} {vname}）",
            "today_hk": ref_today.isoformat(),
            "raceday_date": rdate.isoformat(),
            "venue_code": vcode,
            "venue_name": vname,
        }

    # mode == "full"：最近本地賽馬日在今日或未來 48 小時內（0 <= delta_days <= 2）才放行
    if 0 <= delta_days <= 2:
        return {
            "should_run": True,
            "reason": f"進入賽前排位更新窗口（{rdate.isoformat()} {vname}，距香港今日 {delta_days} 天），放行執行 full",
            "today_hk": ref_today.isoformat(),
            "raceday_date": rdate.isoformat(),
            "venue_code": vcode,
            "venue_name": vname,
        }

    return {
        "should_run": False,
        "reason": f"非賽前排位更新窗口，自動跳過（香港今日 {ref_today.isoformat()}，最近本地賽馬日為 {rdate.isoformat()} {vname}）",
        "today_hk": ref_today.isoformat(),
        "raceday_date": rdate.isoformat(),
        "venue_code": vcode,
        "venue_name": vname,
    }


def run_check_raceday(
    mode: str = "odds-only",
    today_override: Optional[str] = None,
) -> dict[str, Any]:
    """輕量本地賽馬日檢測（僅使用 httpx，不啟動 Playwright），並自動寫入 GITHUB_OUTPUT。"""
    today_hk = _parse_iso_date(today_override) if today_override else datetime.now(HK_TZ).date()
    try:
        with HKJCClient(force_refresh=True, use_playwright_fallback=False) as client:
            detection = detect_local_raceday_lightweight(client)
    except Exception as exc:
        logger.warning("輕量檢測讀取 HKJC 排位表失敗，安全跳過本次執行：%s", exc)
        detection = {"is_local_meeting": False, "date": "", "venue_code": "", "venue_name": "", "total_races": 0}

    decision = evaluate_raceday_window(detection, mode=mode, today_hk=today_hk)
    should_str = "true" if decision["should_run"] else "false"

    print(decision["reason"])
    print(f"should_run={should_str}")
    if decision["raceday_date"]:
        print(f"raceday_date={decision['raceday_date']}")
    if decision["venue_code"]:
        print(f"venue_code={decision['venue_code']}")

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as fh:
            fh.write(f"should_run={should_str}\n")
            fh.write(f"raceday_date={decision['raceday_date']}\n")
            fh.write(f"venue_code={decision['venue_code']}\n")

    return decision


def _parse_post_time_hk(rd_date: str, post_time_str: str) -> Optional[datetime]:
    """將賽馬日日期與 HH:MM 開跑時間轉換為香港時間（HKT）timezone-aware datetime。"""
    if not rd_date or not post_time_str:
        return None
    parts = post_time_str.strip().split(":")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    d = _parse_iso_date(rd_date)
    if d is None:
        return None
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=HK_TZ)


def evaluate_live_window_state(
    dataset: dict[str, Any],
    now_hk: Optional[datetime] = None,
) -> dict[str, Any]:
    """判斷目前香港時間是否處於任何一場未開跑賽事的「開跑前 5 分鐘內（T-5 至 T+1 分鐘）」。"""
    now_dt = now_hk.astimezone(HK_TZ) if now_hk else datetime.now(HK_TZ)
    rd = dataset.get("raceday") or {}
    rd_date = rd.get("date") or ""
    today_str = now_dt.strftime("%Y-%m-%d")

    if rd_date != today_str:
        return {
            "in_final_window": False,
            "reason": f"資料檔日期（{rd_date}）非香港今日（{today_str}），不啟動高頻迴圈。",
            "active_race_no": None,
            "post_time": "",
            "minutes_to_post": None,
            "t_label": "",
            "next_race_no": None,
            "next_post_time": "",
            "minutes_to_next": None,
        }

    upcoming: list[tuple[float, int, str]] = []
    for race in dataset.get("races") or []:
        if race.get("is_finished"):
            continue
        pt_str = (race.get("post_time") or race.get("start_time") or "").strip()
        post_dt = _parse_post_time_hk(rd_date, pt_str)
        if post_dt is None:
            continue
        mins = (post_dt - now_dt).total_seconds() / 60.0
        rno = int(race["race_no"])
        if -1.0 <= mins <= 5.0:
            rounded = int(round(mins))
            if rounded > 0:
                t_label = f"T-{rounded}min"
            elif rounded == 0:
                t_label = "T-0min"
            else:
                t_label = f"T+{abs(rounded)}min"
            return {
                "in_final_window": True,
                "reason": f"第 {rno} 場（{pt_str} HKT）進入開跑前最後 5 分鐘（剩餘 {mins:.1f} 分鐘，{t_label}）。",
                "active_race_no": rno,
                "post_time": pt_str,
                "minutes_to_post": round(mins, 2),
                "t_label": t_label,
                "next_race_no": rno,
                "next_post_time": pt_str,
                "minutes_to_next": round(mins, 2),
            }
        if mins > 5.0:
            upcoming.append((mins, rno, pt_str))

    if upcoming:
        upcoming.sort(key=lambda x: x[0])
        mins_next, next_rno, next_pt = upcoming[0]
        return {
            "in_final_window": False,
            "reason": f"距離第 {next_rno} 場（{next_pt} HKT）尚餘 {mins_next:.1f} 分鐘（超過 5 分鐘），執行單次賠率更新後安全結束。",
            "active_race_no": None,
            "post_time": "",
            "minutes_to_post": None,
            "t_label": "",
            "next_race_no": next_rno,
            "next_post_time": next_pt,
            "minutes_to_next": round(mins_next, 2),
        }

    return {
        "in_final_window": False,
        "reason": "今日已無即將開跑場次，執行單次更新後安全結束。",
        "active_race_no": None,
        "post_time": "",
        "minutes_to_post": None,
        "t_label": "",
        "next_race_no": None,
        "next_post_time": "",
        "minutes_to_next": None,
    }


def git_sync_live_odds(commit_msg: str) -> bool:
    """將 data/ 變更即時提交並推送至 GitHub（含 git pull --rebase 防衝突）。"""
    try:
        subprocess.run(["git", "add", "data/"], cwd=PROJECT_ROOT, check=True)
        diff_res = subprocess.run(["git", "diff", "--staged", "--quiet"], cwd=PROJECT_ROOT)
        if diff_res.returncode == 0:
            logger.info("data/ 無實際變動，略過本次提交：%s", commit_msg)
            return False

        subprocess.run(["git", "commit", "-m", commit_msg], cwd=PROJECT_ROOT, check=True)
        subprocess.run(["git", "pull", "--rebase", "origin", "main"], cwd=PROJECT_ROOT, check=True)
        subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=PROJECT_ROOT, check=True)
        logger.info("已即時推送至 GitHub：%s", commit_msg)
        return True
    except Exception as exc:
        logger.warning("即時推送 GitHub 失敗（將於下次週期重試）：%s", exc)
        return False


def run_live_window(
    race_date: Optional[str] = None,
    auto_push: bool = False,
    interval_sec: int = 60,
    max_loops: int = 8,
) -> dict[str, Any]:
    """臨場高頻監控模式（--live-window）：
    - 若處於任一場次開跑前 5 分鐘內（T-5 至 T+1 分鐘）：每 60 秒執行一次輕量 --odds-only 並即時推送，直至該場開跑。
    - 若距離下一場開跑超過 5 分鐘：執行單次 --odds-only 更新快照後立即退出，不浪費雲端時數。
    """
    source_path = (HISTORY_DIR / f"{race_date}.json") if race_date else LATEST_RACEDAY_PATH
    if not source_path.exists():
        raise FileNotFoundError(f"找不到 {source_path}，請先執行完整抓取 py -m scraper.run。")

    dataset = json.loads(source_path.read_text(encoding="utf-8"))
    state = evaluate_live_window_state(dataset)
    logger.info("[live-window] %s", state["reason"])

    if not state["in_final_window"]:
        updated = run_odds_only_update(race_date=race_date, check_results=True)
        if auto_push:
            hk_hm = datetime.now(HK_TZ).strftime("%H:%M")
            git_sync_live_odds(f"chore: live odds snapshot ({hk_hm} HKT)")
        return {"mode": "single_snapshot", "loops": 1, "state": state, "dataset": updated}

    target_rno = state["active_race_no"]
    loops = 0
    latest_ds = dataset

    while loops < max_loops:
        loop_start = time.monotonic()
        loops += 1
        cur_state = evaluate_live_window_state(latest_ds)
        t_label = cur_state.get("t_label") or state.get("t_label") or "T-0min"
        logger.info(
            "[live-window] 第 %d 次高頻提取（第 %s 場 %s）...",
            loops,
            target_rno,
            t_label,
        )

        # 僅刷新目標場次與尚未完賽場次的即時賠率，確保 60 秒內快速完成
        pending_races = [
            int(r["race_no"])
            for r in (latest_ds.get("races") or [])
            if not r.get("is_finished")
        ]
        latest_ds = run_odds_only_update(
            race_date=race_date,
            target_races=pending_races or None,
            check_results=True,
        )

        if auto_push:
            git_sync_live_odds(f"chore: live odds R{target_rno} {t_label}")

        # 檢查該場是否已正式開跑（> T+1 分鐘或已完賽）
        after_state = evaluate_live_window_state(latest_ds)
        if not after_state["in_final_window"] or after_state["active_race_no"] != target_rno:
            logger.info("[live-window] 第 %s 場已開跑或離開最後 5 分鐘窗口，安全結束高頻迴圈。", target_rno)
            break

        elapsed = time.monotonic() - loop_start
        sleep_sec = max(5.0, float(interval_sec) - elapsed)
        logger.info("[live-window] 本輪耗時 %.1f 秒，將於 %.1f 秒後進行下一次提取...", elapsed, sleep_sec)
        time.sleep(sleep_sec)

    return {"mode": "high_freq_window", "loops": loops, "race_no": target_rno, "dataset": latest_ds}


def main() -> None:
    parser = argparse.ArgumentParser(description="HKJC 香港賽馬真實數據、即時賠率與賽後覆盤爬蟲")
    parser.add_argument(
        "--check-raceday",
        action="store_true",
        help="輕量檢測香港賽馬會是否有本地賽事（僅使用 httpx，輸出 should_run=true/false 並正常結束）",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=["full", "odds-only", "results-only", "live-window"],
        default="odds-only",
        help="配合 --check-raceday 使用之檢測模式（full / odds-only / results-only / live-window）",
    )
    parser.add_argument(
        "--today",
        type=str,
        default=None,
        help="測試用：覆寫香港時間今日日期（YYYY-MM-DD）",
    )
    parser.add_argument(
        "--odds-only",
        action="store_true",
        help="快速模式：僅更新 WIN/PLA 即時賠率、彩池與重算值博率（不重抓馬匹往績）",
    )
    parser.add_argument(
        "--live-window",
        action="store_true",
        help="臨場高頻監控模式：開跑前 5 分鐘內每 60 秒提取一次賠率直至開跑，其餘時段單次抓取後安全結束",
    )
    parser.add_argument(
        "--auto-push",
        action="store_true",
        help="配合 --live-window 使用：每次提取完畢自動 git pull --rebase 並推送 data/ 至 GitHub",
    )
    parser.add_argument("--results-only", action="store_true", help="更新現有賽馬日的賽果、派彩與賠率")
    parser.add_argument("--date", type=str, default=None, help="指定賽馬日期（YYYY-MM-DD）")
    parser.add_argument("--venue", type=str, default=None, help="指定馬場代碼（ST 或 HV）")
    parser.add_argument("--races", type=str, default=None, help="指定場次列表，如 1,2,9")
    parser.add_argument("--skip-workouts", action="store_true", help="略過試閘與快跳頁面以加快速度")
    parser.add_argument("--force-refresh", action="store_true", help="忽略本地快取強制重新抓取")

    args = parser.parse_args()

    if args.check_raceday:
        check_mode = "odds-only" if args.mode == "live-window" else args.mode
        run_check_raceday(mode=check_mode, today_override=args.today)
        return

    if args.live_window:
        run_live_window(race_date=args.date, auto_push=args.auto_push)
        return

    target_races = [int(x.strip()) for x in args.races.split(",") if x.strip().isdigit()] if args.races else None

    if args.odds_only or args.results_only:
        run_odds_only_update(
            race_date=args.date,
            target_races=target_races,
            check_results=True,
        )
        return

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
