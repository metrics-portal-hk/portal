"""HKJC 爬蟲合規性與賽馬分析演算法單元測試。"""

import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from analyzer.data_sanitizer import (
    extract_incident_signals,
    infer_race_class,
    is_valid_sectional,
    rescue_dead_heat_rank,
    sanitize_going_category,
    sanitize_race_data,
)
from analyzer.data_validator import (
    HK_TZ,
    extract_result_page_date_venue,
    is_race_eligible_for_results,
    validate_and_heal_raceday,
    verify_result_horses_match,
)
from analyzer.linear_f_engine import apply_linear_f_and_tags_to_race, load_linear_f_model
from scripts.live_data_archiver import (
    _parse_full_graphql_snapshot,
    compute_derived_live_signals,
    compute_hk_season,
    compute_qin_implied_probs,
    compute_stern_place_probs,
    decide_live_window_cadence,
    load_archive_gz,
    save_archive_gz,
)
from scraper.analytics.connections_analyzer import (
    analyze_connections,
    analyze_rail_and_layoff,
    build_jockey_trainer_stats,
    clean_person_name,
)
from scraper.analytics.feature_scorer import (
    DEFAULT_SOFTMAX_TEMP,
    DEFAULT_WEIGHTS,
    WEIGHT_PRESETS,
    recalculate_race_ev,
)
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
from scraper.config import HISTORY_RETENTION_DAYS
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import (
    parse_beaten_lengths,
    parse_finish_time_sec,
    parse_running_positions,
)
from scraper.parsers.odds_parser import _parse_pm_pools_payload, _parse_pool_inv_payload
from scraper.parsers.racecard_parser import normalize_going
from scraper.parsers.results_parser import parse_local_results_html
from scraper.parsers.standard_time_parser import StandardTimeTable
from scraper.run import (
    HK_TZ,
    evaluate_live_window_state,
    evaluate_raceday_window,
    prune_and_rebuild_history_index,
)
from server import ALLOWED_MODES, FetchJobManager


class TestHKJCComplianceAndAnalytics(unittest.TestCase):
    def test_client_enforces_min_delay_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                HKJCClient(cache_dir=Path(tmp), min_delay=0.5, max_delay=2.0)

            client = HKJCClient(cache_dir=Path(tmp), min_delay=1.5, max_delay=3.0)
            client.close()

    def test_going_normalization_and_classification(self) -> None:
        self.assertEqual(normalize_going("好/快"), ("好至快地", "fast"))
        self.assertEqual(normalize_going("好地"), ("好地", "fast"))
        self.assertEqual(normalize_going("好地至黏地"), ("好至黏地", "slow"))
        self.assertEqual(normalize_going("軟地"), ("軟地", "slow"))
        self.assertEqual(normalize_going("重"), ("重地", "slow"))

    def test_beaten_lengths_and_time_parsing(self) -> None:
        self.assertEqual(parse_beaten_lengths("3", rank=1), 0.0)
        self.assertEqual(parse_beaten_lengths("5-1/4", rank=8), 5.25)
        self.assertEqual(parse_beaten_lengths("頸位", rank=2), 0.3)
        self.assertEqual(parse_beaten_lengths("短馬頭位", rank=2), 0.1)
        self.assertEqual(parse_finish_time_sec("1.09.36"), 69.36)
        self.assertEqual(parse_finish_time_sec("0.56.45"), 56.45)
        self.assertEqual(parse_running_positions("1 1 8"), [1, 1, 8])

    def test_going_stats_analyzer(self) -> None:
        runs = [
            {"rank": 1, "going_category": "fast", "beaten_lengths": 0.0},
            {"rank": 2, "going_category": "fast", "beaten_lengths": 0.5},
            {"rank": 3, "going_category": "fast", "beaten_lengths": 1.25},
            {"rank": 8, "going_category": "slow", "beaten_lengths": 5.5},
            {"rank": 9, "going_category": "slow", "beaten_lengths": 6.0},
        ]
        stats = analyze_going_stats(runs)
        self.assertEqual(stats["fast"]["starts"], 3)
        self.assertEqual(stats["fast"]["top3_rate"], 100.0)
        self.assertEqual(stats["slow"]["top3_rate"], 0.0)
        self.assertEqual(stats["specialty_label"], "快地專家")

    def test_running_style_classification(self) -> None:
        leader_runs = [
            {"running_positions": [1, 1, 2], "field_size": 12},
            {"running_positions": [2, 1, 1], "field_size": 12},
        ]
        closer_runs = [
            {"running_positions": [11, 10, 8, 3], "field_size": 12},
            {"running_positions": [12, 11, 9, 4], "field_size": 12},
        ]
        self.assertEqual(analyze_running_style(leader_runs)["label"], "前領")
        self.assertEqual(analyze_running_style(closer_runs)["label"], "後追")

        pace = forecast_race_pace(
            [
                {"scratched": False, "running_style": {"code": "leader"}},
                {"scratched": False, "running_style": {"code": "leader"}},
                {"scratched": False, "running_style": {"code": "leader"}},
                {"scratched": False, "running_style": {"code": "closer"}},
            ]
        )
        self.assertEqual(pace["projected_pace"], "前段火併（利後追）")
        self.assertEqual(pace["pace_shape_code"], "hot_pace")

    def test_going_pace_2x2_matrix(self) -> None:
        std_table = StandardTimeTable()
        # 跑馬地草地 1200 第三班 標準時間為 69.85 秒
        runs = [
            {
                "venue_code": "HV",
                "surface": "草地",
                "distance_m": 1200,
                "race_class": "第三班",
                "going_category": "fast",
                "rank": 1,
                "beaten_lengths": 0.0,
                "finish_time_sec": 69.15,  # 快於標準時間 (-0.70s) -> fast_pace
            },
            {
                "venue_code": "HV",
                "surface": "草地",
                "distance_m": 1200,
                "race_class": "第三班",
                "going_category": "slow",
                "rank": 4,
                "beaten_lengths": 2.0,
                "finish_time_sec": 70.90,  # 頭馬約 70.58s 慢於標準時間 -> slow_pace
            },
        ]
        enriched = enrich_runs_with_pace(runs, std_table)
        self.assertEqual(enriched[0]["pace_category"], "fast_pace")
        self.assertEqual(enriched[1]["pace_category"], "slow_pace")

        matrix = build_going_pace_matrix(enriched)
        self.assertEqual(matrix["fast_going_fast_pace"]["runs"], 1)
        self.assertEqual(matrix["fast_going_fast_pace"]["avg_rank"], 1.0)
        self.assertEqual(matrix["slow_going_slow_pace"]["runs"], 1)
        self.assertEqual(matrix["slow_going_slow_pace"]["avg_beaten_lengths"], 2.0)

    def test_results_parser_finished_and_unfinished(self) -> None:
        html_finished = """
        <html><body>
          <div>09/12/2026 第 1 場 (258)</div>
          <table>
            <tr><th>名次</th><th>馬號</th><th>馬名</th><th>騎師</th><th>練馬師</th>
                <th>實際負磅</th><th>排位體重</th><th>檔位</th><th>頭馬距離</th>
                <th>沿途走位</th><th>完成時間</th><th>獨贏賠率</th></tr>
            <tr><td>1</td><td>1</td><td>領航多福 (L201)</td><td>艾道拿</td><td>鄭俊偉</td>
                <td>135</td><td>1055</td><td>7</td><td>---</td><td>6 7 1</td><td>1:10.48</td><td>3.3</td></tr>
            <tr><td>2</td><td>11</td><td>果然僥倖 (H252)</td><td>巴米高</td><td>蘇偉賢</td>
                <td>123</td><td>1107</td><td>2</td><td>1</td><td>4 3 2</td><td>1:10.64</td><td>4.5</td></tr>
            <tr><td>3</td><td>7</td><td>海鑽石 (L072)</td><td>黎應揚</td><td>伍鵬志</td>
                <td>130</td><td>1154</td><td>4</td><td>1-3/4</td><td>3 4 3</td><td>1:10.78</td><td>14</td></tr>
          </table>
          <table>
            <tr><td colspan="3">派彩</td></tr>
            <tr><td>彩池</td><td>勝出組合</td><td>派彩 (HK$)</td></tr>
            <tr><td>獨贏</td><td>1</td><td>33.00</td></tr>
            <tr><td rowspan="3">位置</td><td>1</td><td>14.50</td></tr>
            <tr><td>11</td><td>16.00</td></tr>
            <tr><td>7</td><td>38.00</td></tr>
          </table>
        </body></html>
        """
        res = parse_local_results_html(html_finished, "2026-12-09", 1)
        self.assertTrue(res["is_finished"])
        self.assertEqual(len(res["top3"]), 3)
        self.assertEqual(res["top3"][0]["horse_name"], "領航多福")
        self.assertEqual(res["dividends"]["win"][0]["payout_per_10"], 33.0)
        self.assertEqual(len(res["dividends"]["place"]), 3)

        # 請求第 9 場但頁面只有第 1 場 -> 判定未完賽
        unfinished = parse_local_results_html(html_finished, "2026-12-09", 9)
        self.assertFalse(unfinished["is_finished"])

    def test_16_day_rolling_history_retention_and_no_demo(self) -> None:
        self.assertEqual(HISTORY_RETENTION_DAYS, 16)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hist_dir = tmp_path / "history"
            hist_dir.mkdir()
            index_path = tmp_path / "index.json"
            latest_path = tmp_path / "latest_raceday.json"

            def write_rd(fname: str, dstr: str, mode: str = "live") -> None:
                (hist_dir / fname).write_text(
                    json.dumps(
                        {
                            "data_mode": mode,
                            "generated_at": "2026-12-09T14:00:00Z",
                            "raceday": {"date": dstr, "venue_code": "HV", "venue_name": "跑馬地"},
                            "races": [{"race_no": 1, "is_finished": True}],
                        }
                    ),
                    encoding="utf-8",
                )

            write_rd("2026-12-09.json", "2026-12-09", "live")
            write_rd("2026-12-06.json", "2026-12-06", "live")
            write_rd("2026-12-02.json", "2026-12-02", "live")  # 7 天前 -> 保留
            write_rd("2026-11-25.json", "2026-11-25", "live")  # 14 天前 -> 保留（<= 16 天）
            write_rd("2026-11-20.json", "2026-11-20", "live")  # 19 天前 -> 超過 16 天自動清理
            write_rd("2026-12-13.json", "2026-12-13", "demo")  # 假資料 -> 應被自動刪除

            entries = prune_and_rebuild_history_index(
                history_dir=hist_dir,
                index_path=index_path,
                latest_path=latest_path,
                retention_days=16,
                reference_date=date(2026, 12, 9),
            )
            dates_kept = [e["date"] for e in entries]
            self.assertEqual(dates_kept, ["2026-12-09", "2026-12-06", "2026-12-02", "2026-11-25"])
            self.assertFalse((hist_dir / "2026-11-20.json").exists())
            self.assertFalse((hist_dir / "2026-12-13.json").exists())
            self.assertTrue(latest_path.exists())

    def test_graphql_win_pla_odds_and_ev_recalculation(self) -> None:
        pm_payload = {
            "data": {
                "raceMeetings": [
                    {
                        "pmPools": [
                            {
                                "oddsType": "WIN",
                                "oddsLastUpdateTime": "2026-12-09T22:57:45+08:00",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "4.5", "hotFavourite": True},
                                    {"combString": "02", "oddsValue": "12.0", "hotFavourite": False},
                                ],
                            },
                            {
                                "oddsType": "PLA",
                                "oddsLastUpdateTime": "2026-12-09T22:57:45+08:00",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "1.8", "hotFavourite": True},
                                    {"combString": "02", "oddsValue": "3.4", "hotFavourite": False},
                                ],
                            },
                        ]
                    }
                ]
            }
        }
        parsed = _parse_pm_pools_payload(pm_payload)
        self.assertEqual(parsed["win_odds"], {1: 4.5, 2: 12.0})
        self.assertEqual(parsed["place_odds"], {1: 1.8, 2: 3.4})
        self.assertEqual(parsed["hot_favourites"], [1])

        inv_payload = {
            "data": {
                "raceMeetings": [
                    {
                        "totalInvestment": "1163370506",
                        "poolInvs": [
                            {"oddsType": "WIN", "investment": "20500000"},
                            {"oddsType": "PLA", "investment": "15495808"},
                        ],
                    }
                ]
            }
        }
        inv = _parse_pool_inv_payload(inv_payload)
        self.assertEqual(inv["win_pool_investment"], 20500000)
        self.assertEqual(inv["place_pool_investment"], 15495808)

        race = {
            "going_category": "fast",
            "horses": [
                {
                    "saddle_no": 1,
                    "scratched": False,
                    "win_odds": 4.5,
                    "model_features": {
                        "rating_score": 70, "form_score": 70, "going_fast_score": 70,
                        "pace_matrix_fast_going_score": 70, "trackwork_score": 70, "draw_distance_score": 70,
                    },
                },
                {
                    "saddle_no": 2,
                    "scratched": False,
                    "win_odds": 12.0,
                    "model_features": {
                        "rating_score": 60, "form_score": 60, "going_fast_score": 60,
                        "pace_matrix_fast_going_score": 60, "trackwork_score": 60, "draw_distance_score": 60,
                    },
                },
            ],
        }
        recalculate_race_ev(race)
        p1 = race["horses"][0]["ev_snapshot"]["model_win_prob"]
        p2 = race["horses"][1]["ev_snapshot"]["model_win_prob"]
        self.assertAlmostEqual(p1 + p2, 1.0, places=3)
        self.assertGreater(race["horses"][1]["ev_snapshot"]["expected_value"], 0.0)

        # 驗證精選正值博率（勝率>=15%, 賠率<=10x, EV 5%-60%）及精選半冷（6-15x, 勝率>=12%, EV 15%-80%）均嚴格只保留 Top-1
        race_cap = {
            "going_category": "fast",
            "horses": [
                {"saddle_no": 1, "scratched": False, "win_odds": 2.0, "model_features": {"rating_score": 68, "form_score": 68, "running_sectional_fast_score": 68, "vet_pedigree_fast_score": 76, "going_fast_score": 68, "pace_matrix_fast_going_score": 68, "trackwork_score": 68, "draw_distance_score": 68}},
                {"saddle_no": 2, "scratched": False, "win_odds": 7.5, "model_features": {"rating_score": 60, "form_score": 60, "running_sectional_fast_score": 60, "vet_pedigree_fast_score": 76, "going_fast_score": 60, "pace_matrix_fast_going_score": 60, "trackwork_score": 60, "draw_distance_score": 60}},
                {"saddle_no": 3, "scratched": False, "win_odds": 8.5, "model_features": {"rating_score": 60, "form_score": 60, "running_sectional_fast_score": 60, "vet_pedigree_fast_score": 76, "going_fast_score": 60, "pace_matrix_fast_going_score": 60, "trackwork_score": 60, "draw_distance_score": 60}},
                {"saddle_no": 4, "scratched": False, "win_odds": 18.0, "model_features": {"rating_score": 60, "form_score": 60, "running_sectional_fast_score": 60, "vet_pedigree_fast_score": 76, "going_fast_score": 60, "pace_matrix_fast_going_score": 60, "trackwork_score": 60, "draw_distance_score": 60}},
            ],
        }
        recalculate_race_ev(race_cap)
        pos_saddles = [h["saddle_no"] for h in race_cap["horses"] if h["ev_snapshot"]["is_positive_ev"]]
        top1_saddles = [h["saddle_no"] for h in race_cap["horses"] if h["ev_snapshot"]["is_top_positive_ev"]]
        ls_saddles = [h["saddle_no"] for h in race_cap["horses"] if h["ev_snapshot"]["is_longshot_value"]]
        self.assertEqual(pos_saddles, [3])
        self.assertEqual(top1_saddles, [3])
        self.assertEqual(ls_saddles, [3])

    def test_weight_presets_and_practical_opt_default(self) -> None:
        self.assertEqual(DEFAULT_SOFTMAX_TEMP, 6.5)
        self.assertEqual(
            DEFAULT_WEIGHTS,
            {
                "rating": 0.25,
                "form": 0.30,
                "running_sectional": 0.10,
                "vet_pedigree": 0.05,
                "going": 0.10,
                "pace_matrix": 0.10,
                "trackwork": 0.05,
                "draw_distance": 0.05,
            },
        )
        self.assertEqual(set(WEIGHT_PRESETS.keys()), {"practical_opt", "form_focus", "going_focus"})
        self.assertNotIn("rating_focus", WEIGHT_PRESETS)
        for key, preset in WEIGHT_PRESETS.items():
            self.assertEqual(len(preset["weights"]), 8)
            self.assertAlmostEqual(sum(preset["weights"].values()), 1.0, places=6, msg=key)

    def test_local_raceday_gate_logic(self) -> None:
        st_sunday = {"is_local_meeting": True, "date": "2026-12-13", "venue_code": "ST", "venue_name": "沙田"}
        overseas = {"is_local_meeting": False, "date": "2026-12-12", "venue_code": "S1", "venue_name": "海外"}

        # 星期六 (2026-12-12) 檢查星期日沙田：odds-only 必須跳過；full (24h 內) 放行
        res_sat_odds = evaluate_raceday_window(st_sunday, mode="odds-only", today_hk=date(2026, 12, 12))
        self.assertFalse(res_sat_odds["should_run"])
        self.assertIn("今日無香港本地賽馬賽事，自動跳過", res_sat_odds["reason"])

        res_sat_full = evaluate_raceday_window(st_sunday, mode="full", today_hk=date(2026, 12, 12))
        self.assertTrue(res_sat_full["should_run"])

        # 星期日當天 (2026-12-13)：odds-only 與 results-only 皆放行
        res_sun_odds = evaluate_raceday_window(st_sunday, mode="odds-only", today_hk=date(2026, 12, 13))
        self.assertTrue(res_sun_odds["should_run"])
        res_sun_res = evaluate_raceday_window(st_sunday, mode="results-only", today_hk=date(2026, 12, 13))
        self.assertTrue(res_sun_res["should_run"])

        # 距離超過 48 小時 (2026-12-10 檢查 12-13)：full 必須跳過
        res_far_full = evaluate_raceday_window(st_sunday, mode="full", today_hk=date(2026, 12, 10))
        self.assertFalse(res_far_full["should_run"])
        self.assertIn("非賽前排位更新窗口，自動跳過", res_far_full["reason"])

        # 海外轉播賽：任何模式一律跳過
        res_overseas_odds = evaluate_raceday_window(overseas, mode="odds-only", today_hk=date(2026, 12, 12))
        self.assertFalse(res_overseas_odds["should_run"])
        res_overseas_full = evaluate_raceday_window(overseas, mode="full", today_hk=date(2026, 12, 12))
        self.assertFalse(res_overseas_full["should_run"])

    def test_local_fetch_server_mode_validation(self) -> None:
        self.assertEqual(set(ALLOWED_MODES.keys()), {"odds-only", "results-only", "full"})
        mgr = FetchJobManager()
        self.assertEqual(mgr.get_status()["status"], "idle")
        with self.assertRaises(ValueError):
            mgr.start_job("invalid-mode")

    def test_gear_class_distance_and_pace_pressure_signals(self) -> None:
        pre_runs = [
            {"date": "2026-11-20", "gear": "TT", "race_class": "第三班", "distance_m": 1200, "rank": 6},
            {"date": "2026-10-25", "gear": "B/TT", "race_class": "第三班", "distance_m": 1200, "rank": 3},
        ]
        # 排位顯示 B1/TT -> 初戴眼罩 + 正向加分
        g1 = analyze_gear_changes("B1/TT", pre_runs)
        self.assertTrue(g1["has_change"])
        self.assertTrue(any("初戴眼罩 (B1)" in t["label"] for t in g1["tags"]))
        self.assertGreaterEqual(g1["score_bonus"], 4.0)

        # 上仗無 B、更早曾戴 B，本場再戴 B -> 重戴眼罩 (B)
        g2 = analyze_gear_changes("B/TT", pre_runs)
        self.assertTrue(any("重戴眼罩 (B)" in t["label"] for t in g2["tags"]))
        self.assertGreaterEqual(g2["score_bonus"], 3.0)

        # 降班首戰（第三班 -> 第四班 via rating band 60-40）+ 增程 (+450m)
        cd = analyze_class_and_distance_changes("讓賽", "60-40", 1650, pre_runs)
        self.assertTrue(cd["is_class_drop"])
        self.assertEqual(cd["class_drop_label"], "降班首戰")
        self.assertEqual(cd["distance_change_type"], "step_up")
        self.assertEqual(cd["distance_change_label"], "增程 (+450m)")

        # 單頭領放（利前領）步速形勢與適應度評估
        solo_pf = forecast_race_pace(
            [
                {"saddle_no": 1, "horse_name": "領放王", "draw": 2, "scratched": False, "running_style": {"code": "leader"}},
                {"saddle_no": 2, "horse_name": "跟前馬", "draw": 4, "scratched": False, "running_style": {"code": "stalker"}},
                {"saddle_no": 3, "horse_name": "後追馬", "draw": 8, "scratched": False, "running_style": {"code": "closer"}},
            ]
        )
        self.assertEqual(solo_pf["pace_shape_code"], "solo_lead")
        self.assertEqual(solo_pf["projected_pace"], "單頭領放（利前領）")
        self.assertEqual(len(solo_pf["leaders"]), 1)

        fit_leader = evaluate_horse_pace_fit({"running_style": {"code": "leader", "label": "前領"}}, solo_pf, "fast")
        fit_closer = evaluate_horse_pace_fit({"running_style": {"code": "closer", "label": "後追"}}, solo_pf, "fast")
        self.assertEqual(fit_leader["level"], "great")
        self.assertEqual(fit_closer["level"], "poor")

    def test_pure_live_odds_30pct_module_and_live_window(self) -> None:
        # 1. 測試純「臨場落飛」30% 獨立模組（急跌 >= 20% + 位置有飛 < 22%，且完全不含分段時間欄位）
        hist = update_horse_odds_history([], 12.0, 2.8, "2026-12-09T18:00:00+08:00")
        hist = update_horse_odds_history(hist, 10.5, 2.3, "2026-12-09T18:30:00+08:00")
        hist = update_horse_odds_history(hist, 9.0, 1.8, "2026-12-09T19:00:00+08:00")
        horse = {"win_odds": 9.0, "place_odds": 1.8, "odds_history": hist}
        mod = analyze_live_odds_movement(horse)
        self.assertEqual(mod["opening_win_odds"], 12.0)
        self.assertEqual(mod["prev_win_odds"], 10.5)
        self.assertEqual(mod["latest_win_odds"], 9.0)
        self.assertEqual(mod["odds_drop_pct"], 25.0)
        self.assertEqual(mod["module_score"], mod["odds_drop_score"])
        self.assertNotIn("sectional_signals", mod)
        self.assertNotIn("recent_sectionals", mod)
        self.assertTrue(any("急跌落飛 (-25%)" in s["label"] for s in mod["market_signals"]))
        self.assertTrue(any("位置有飛" in s["label"] for s in mod["market_signals"]))
        self.assertGreater(mod["module_score"], 80.0)

        # 10%-19% 中幅落飛 -> 「有飛到 (-15%)」
        hist_mild = update_horse_odds_history([], 10.0, 2.9, "2026-12-09T18:00:00+08:00")
        hist_mild = update_horse_odds_history(hist_mild, 8.5, 2.5, "2026-12-09T18:45:00+08:00")
        mod_mild = analyze_live_odds_movement({"win_odds": 8.5, "place_odds": 2.5, "odds_history": hist_mild})
        self.assertTrue(any("有飛到 (-15%)" in s["label"] for s in mod_mild["market_signals"]))

        # 2. 測試 --live-window 時間窗口判斷（T-5 分鐘至 T+1 分鐘）
        sample_ds = {
            "raceday": {"date": "2026-12-13", "venue_code": "ST"},
            "races": [
                {"race_no": 1, "post_time": "13:00", "is_finished": True},
                {"race_no": 2, "post_time": "13:30", "is_finished": False},
                {"race_no": 3, "post_time": "14:00", "is_finished": False},
            ],
        }
        # T-12 分鐘（13:18）-> 尚未進入最後 5 分鐘 -> 單次抓取即退出
        st_far = evaluate_live_window_state(sample_ds, now_hk=datetime(2026, 12, 13, 13, 18, tzinfo=HK_TZ))
        self.assertFalse(st_far["in_final_window"])
        self.assertEqual(st_far["next_race_no"], 2)

        # T-4 分鐘（13:26）-> 進入第 2 場最後 5 分鐘高頻監控
        st_in = evaluate_live_window_state(sample_ds, now_hk=datetime(2026, 12, 13, 13, 26, tzinfo=HK_TZ))
        self.assertTrue(st_in["in_final_window"])
        self.assertEqual(st_in["active_race_no"], 2)
        self.assertEqual(st_in["t_label"], "T-4min")

        # T+0.5 分鐘（13:30:30）-> 仍在寬限 1 分鐘內
        st_post = evaluate_live_window_state(sample_ds, now_hk=datetime(2026, 12, 13, 13, 30, 30, tzinfo=HK_TZ))
        self.assertTrue(st_post["in_final_window"])
        self.assertEqual(st_post["active_race_no"], 2)

        # T+2 分鐘（13:32）-> 第 2 場已過開跑時間且距第 3 場 28 分鐘 -> 退出高頻迴圈
        st_after = evaluate_live_window_state(sample_ds, now_hk=datetime(2026, 12, 13, 13, 32, tzinfo=HK_TZ))
        self.assertFalse(st_after["in_final_window"])
        self.assertEqual(st_after["next_race_no"], 3)

        # 非今日賽事日期 -> 不啟動高頻迴圈
        st_other_day = evaluate_live_window_state(sample_ds, now_hk=datetime(2026, 12, 10, 13, 26, tzinfo=HK_TZ))
        self.assertFalse(st_other_day["in_final_window"])

    def test_incident_closing_kick_and_odds_rate(self) -> None:
        # 1. 受阻與走外疊關鍵字偵測（中英文 + 空值安全略過）
        inc1 = analyze_last_run_incident("直路早段受困而未能望空，最後二百米勒避，大部分途程走外疊。", "2026-11-25")
        self.assertTrue(inc1["has_incident"])
        labels = [b["label"] for b in inc1["badges"]]
        self.assertIn("上仗受阻", labels)
        self.assertIn("上仗走外疊", labels)

        inc_en = analyze_last_run_incident("Held up for clear running near the 300m and raced wide.", "2026-11-25")
        self.assertTrue(inc_en["has_incident"])
        self.assertEqual([b["label"] for b in inc_en["badges"]], ["上仗受阻", "上仗走外疊"])

        inc_empty = analyze_last_run_incident(None)
        self.assertFalse(inc_empty["has_incident"])
        self.assertEqual(inc_empty["badges"], [])

        # 2. 沿途後段走位 + 末段 400m/200m 前列快時間 -> 後段追勢
        kick = analyze_closing_kick(
            pre_race_runs=[
                {"date": "2026-11-25", "venue": "跑馬地", "distance_m": 1200, "rank": 4, "field_size": 12, "running_positions": [11, 10, 4]},
            ],
            recent_sectionals=[
                {"date": "2026-11-25", "last_400m_sec": 22.55, "last_400m_rank": 1, "last_200m_sec": 11.20, "last_200m_rank": 1, "field_size": 12},
            ],
        )
        self.assertTrue(kick["has_closing_kick"])
        self.assertEqual(kick["badge"], "後段追勢")
        self.assertIn("末400m 22.55s", kick["detail"])
        self.assertIn("末200m 11.20s", kick["detail"])

        # 3. 賠率變化速率（30 分鐘內跌 25% -> 0.83 %/分）
        hist = update_horse_odds_history([], 12.0, 2.8, "2026-12-09T18:00:00+08:00")
        hist = update_horse_odds_history(hist, 9.0, 1.8, "2026-12-09T18:30:00+08:00")
        mod = analyze_live_odds_movement({"win_odds": 9.0, "place_odds": 1.8, "odds_history": hist})
        self.assertAlmostEqual(mod["drop_rate_per_min"], 0.83, places=2)

    def test_8dim_running_sectional_vet_pedigree_and_multipool(self) -> None:
        # 1. 沿途走位與末段衝刺結構 × 移欄場地交叉評分
        rs_surge = analyze_running_sectional_profile(
            pre_race_runs=[
                {"date": "2026-11-25", "venue_code": "HV", "surface": "草地", "distance_m": 1200, "race_class": "第三班", "rank": 4, "field_size": 12, "running_positions": [10, 9, 4]},
            ],
            recent_sectionals=[{"date": "2026-11-25", "last_400m_sec": 22.50, "last_400m_rank": 1, "field_size": 12}],
            race_meta={"surface": "草地", "rail_code": "C+3"},
            draw=11,
        )
        self.assertEqual(rs_surge["profile_code"], "late_surge")
        self.assertEqual(rs_surge["badge"], "末段強衝")
        # C+3 窄欄快地略壓後追馬，慢地調高後列末段強衝
        self.assertGreater(rs_surge["slow_score"], rs_surge["fast_score"])

        # 2. 健康紀錄、喘鳴症與血統適應性
        vp_risk = analyze_vet_and_pedigree(
            race_date_iso="2026-12-09",
            race_meta={"distance_m": 1650, "surface": "草地", "going_category": "slow"},
            pedigree={"sire": "Savabeel", "dam": "TestDam", "damsire": "Zabeel"},
            vet_records=[{"date": "2026-10-15", "detail": "賽後內窺鏡檢查發現氣管內有大量血液及喘鳴症狀"}],
            pre_race_runs=[{"date": "2026-10-15", "distance_m": 1200, "surface": "草地", "going_category": "fast", "rank": 8}],
            barrier_trials=[{"date": "2026-11-20"}],  # 只有 1 次試閘 (< 2)
            cls_dist_changes={"distance_change_type": "step_up"},
        )
        self.assertTrue(vp_risk["is_roarer"])
        self.assertTrue(vp_risk["has_vet_risk"])
        badge_labels = [b["label"] for b in vp_risk["badges"]]
        self.assertIn("喘鳴紀錄", badge_labels)
        self.assertIn("健康留意", badge_labels)
        self.assertIn("血統利增程", badge_labels)
        self.assertIn("血統宜變化地", badge_labels)
        self.assertLess(vp_risk["fast_score"], 65.0)

        # 3. 30% 臨場落飛與 QIN/QPL 多彩池交叉（大戶全面落飛 vs 連贏暗飛 vs 防假落飛）
        hist_drop = update_horse_odds_history([], 10.0, 2.5, "2026-12-09T18:00:00+08:00")
        hist_drop = update_horse_odds_history(hist_drop, 8.5, 2.1, "2026-12-09T18:25:00+08:00")
        hist_drop = update_horse_odds_history(hist_drop, 7.5, 1.9, "2026-12-09T18:29:00+08:00")
        mod_sync = analyze_live_odds_movement(
            {"win_odds": 7.5, "place_odds": 1.9, "odds_history": hist_drop},
            qin_info={"implied_share": 0.16, "top10_count": 4},
            qpl_info={"implied_share": 0.15, "top10_count": 4},
            win_implied_prob=0.11,
        )
        self.assertTrue(mod_sync["has_multipool"])
        self.assertTrue(any(s["label"] == "大戶全面落飛" for s in mod_sync["market_signals"]))
        self.assertGreater(mod_sync["module_score"], 75.0)

        # 連贏暗飛（獨贏未大跌但 QIN/QPL 遠比獨贏偏熱）
        mod_stealth = analyze_live_odds_movement(
            {"win_odds": 12.0, "place_odds": 3.2, "odds_history": [{"ts": "2026-12-09T18:00:00+08:00", "win_odds": 12.0}]},
            qin_info={"implied_share": 0.13, "top10_count": 4},
            qpl_info={"implied_share": 0.12, "top10_count": 3},
            win_implied_prob=0.07,
        )
        self.assertTrue(any(s["label"] == "連贏暗飛" for s in mod_stealth["market_signals"]))

        # 防假落飛（獨贏微跌 12% 但連贏極冷）
        hist_fake = update_horse_odds_history([], 10.0, 3.0, "2026-12-09T18:00:00+08:00")
        hist_fake = update_horse_odds_history(hist_fake, 8.8, 2.8, "2026-12-09T18:28:00+08:00")
        mod_fake = analyze_live_odds_movement(
            {"win_odds": 8.8, "place_odds": 2.8, "odds_history": hist_fake},
            qin_info={"implied_share": 0.05, "top10_count": 0},
            qpl_info={"implied_share": 0.05, "top10_count": 0},
            win_implied_prob=0.10,
        )
        self.assertTrue(mod_fake["fake_drop_guard"])
        self.assertLess(mod_fake["module_score"], 55.0)

    def test_auth_module_uses_salted_sha256_only(self) -> None:
        auth_text = Path("web/js/auth.js").read_text(encoding="utf-8")
        self.assertIn("crypto.subtle.digest", auth_text)
        self.assertIn("42765d48a445075d3f3741fd0dfe4e2f", auth_text)
        self.assertIn("87644c8c8fc20cab0afc90969999c5b5", auth_text)
        self.assertNotIn("username:", auth_text)
        self.assertNotIn("pwd:", auth_text)

    def test_connections_rail_draw_and_layoff_analyzer(self) -> None:
        self.assertEqual(clean_person_name("周俊樂 (-2)"), "周俊樂")

        # 騎練歷史統計（5 仗 2 冠 1 亞 -> 勝率 40% >= 18% -> 騎練王牌）
        pool = [
            {"date": "2026-10-01", "horse_id": "H001", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 1},
            {"date": "2026-10-12", "horse_id": "H002", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 1},
            {"date": "2026-10-20", "horse_id": "H003", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 2},
            {"date": "2026-11-02", "horse_id": "H004", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 5},
            {"date": "2026-11-15", "horse_id": "H005", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 8},
            # 當日或之後場次必須被嚴格排除（防資料洩漏）
            {"date": "2026-12-09", "horse_id": "H006", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 1},
        ]
        jt_stats = build_jockey_trainer_stats(pool, before_date="2026-12-09", include_local_history=False)
        self.assertEqual(jt_stats[("潘頓", "蔡約翰")]["starts"], 5)
        self.assertEqual(jt_stats[("潘頓", "蔡約翰")]["wins"], 2)
        self.assertEqual(jt_stats[("潘頓", "蔡約翰")]["win_rate"], 40.0)

        # 上仗見習生周俊樂 (-2)，本場改配潘頓（曾合作贏 1 次、季軍 1 次 -> 1W 2P）+ 蔡約翰（王牌組合）
        pre_runs = [
            {"date": "2026-09-20", "jockey": "周俊樂 (-2)", "trainer": "蔡約翰", "rank": 6},
            {"date": "2026-06-15", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 1},
            {"date": "2026-05-10", "jockey": "潘頓", "trainer": "蔡約翰", "rank": 3},
        ]
        conn = analyze_connections("潘頓", "蔡約翰", pre_runs, jt_stats)
        self.assertTrue(conn["horse_jockey"]["has_won"])
        self.assertEqual(conn["horse_jockey"]["badge"], "人馬曾勝 (1W 2P)")
        self.assertTrue(conn["jockey_upgrade"]["is_upgrade"])
        self.assertEqual(conn["jockey_upgrade"]["badge"], "強配升級")
        self.assertTrue(conn["jockey_trainer"]["is_ace"])
        self.assertEqual(conn["jockey_trainer"]["badge"], "👑 騎練王牌 40%")
        self.assertGreater(conn["score_bonus"], 0.0)

        # 未曾贏馬但曾合作上名 2 次（亞軍 + 季軍）-> 「人馬合拍 (2P)」淺藍徽章，並驗證馬會基準騎練組合動態補充
        synergy_runs = [
            {"date": "2026-10-10", "jockey": "布文", "trainer": "呂健威", "rank": 2},
            {"date": "2026-09-12", "jockey": "布文", "trainer": "呂健威", "rank": 3},
        ]
        conn_syn = analyze_connections("布文", "呂健威", synergy_runs, {}, use_jt_baseline=True)
        self.assertFalse(conn_syn["horse_jockey"]["has_won"])
        self.assertTrue(conn_syn["horse_jockey"]["has_synergy"])
        self.assertEqual(conn_syn["horse_jockey"]["badge"], "人馬合拍 (2P)")
        self.assertTrue(conn_syn["jockey_trainer"]["is_ace"])
        self.assertGreaterEqual(conn_syn["score_bonus"], 5.0)

        # C+3 窄跑道排 2 檔 + 休戰 80 日且只試閘 1 次 -> 窄欄利內檔 + 久休復出 (80日)
        rl_warn = analyze_rail_and_layoff(
            race_date_iso="2026-12-09",
            surface="草地",
            rail_code="C+3",
            draw=2,
            pre_race_runs=pre_runs,
            barrier_trials=[{"date": "2026-11-25"}],
        )
        self.assertTrue(rl_warn["is_narrow_inner_draw"])
        self.assertEqual(rl_warn["rail_badge"], "窄欄利內檔")
        self.assertEqual(rl_warn["rail_draw_bonus"], 4.0)
        self.assertEqual(rl_warn["days_off"], 80)
        self.assertTrue(rl_warn["is_long_layoff_warn"])
        self.assertEqual(rl_warn["layoff_badge"], "久休復出 (80日)")

        # 休戰 80 日但已試閘 2 次，且跑道為 B 跑道 -> 不顯示窄欄或久休警告
        rl_ok = analyze_rail_and_layoff(
            race_date_iso="2026-12-09",
            surface="草地",
            rail_code="B",
            draw=2,
            pre_race_runs=pre_runs,
            barrier_trials=[{"date": "2026-11-10"}, {"date": "2026-11-28"}],
        )
        self.assertFalse(rl_ok["is_narrow_inner_draw"])
        self.assertFalse(rl_ok["is_long_layoff_warn"])
        self.assertIsNone(rl_ok["layoff_badge"])

    def test_data_sanitizer_4_rules_and_class_inference(self) -> None:
        # 1. 平頭馬名次補救
        dh_horse = {"saddle_no": 2, "scratched": False, "rank": None, "rank_text": "2 平頭馬"}
        self.assertTrue(rescue_dead_heat_rank(dh_horse))
        self.assertEqual(dh_horse["rank"], 2)
        self.assertTrue(dh_horse["is_dead_heat"])

        # 2. 物理異常分段過濾
        self.assertFalse(is_valid_sectional({"last_400m_sec": 20.80, "last_200m_sec": 14.09}))  # 中段 6.71s < 9.5
        self.assertFalse(is_valid_sectional({"last_400m_sec": 23.10, "last_200m_sec": 11.40, "last_400m_rank": 2}, beaten_lengths=18.0))
        self.assertTrue(is_valid_sectional({"last_400m_sec": 23.10, "last_200m_sec": 11.40, "last_400m_rank": 2}, beaten_lengths=1.5))

        # 3. 全天候泥地封地 -> slow
        self.assertEqual(sanitize_going_category("全天候", "濕慢地(封地)", "fast"), "slow")
        self.assertEqual(sanitize_going_category("草地", "好地", "fast"), "fast")

        # 4. incident_text 90日紅燈 & 真實班次推斷
        self.assertEqual(infer_race_class("讓賽", "40-0", "禮頓讓賽"), "第五班")
        self.assertEqual(infer_race_class("讓賽", "100-80", "黃泥涌讓賽"), "第二班")
        sig = extract_incident_signals(
            {
                "last_run_incident": {"prev_run_date": "2026-11-20", "incident_text": "沒有遮擋下走外疊，賽後發現氣管內有很多血。"},
                "recent_runs": [{"date": "2026-11-20", "beaten_lengths": 2.0, "incident_text": "沒有遮擋下走外疊，賽後發現氣管內有很多血。"}],
                "running_sectional": {"recent_splits": [{"date": "2026-11-20", "last_400m_rank": 3}]},
            },
            race_date_iso="2026-12-09",
        )
        self.assertTrue(sig["is_unlucky_last"])
        self.assertTrue(sig["has_vet_red_90d"])

    def test_linear_f_standalone_pre_race_and_p1b_rules(self) -> None:
        cfg = load_linear_f_model()
        race = {
            "race_no": 4,
            "race_name": "測試第四班讓賽",
            "race_class": "讓賽",
            "rating_band": "60-40",
            "distance_m": 1200,
            "surface": "草地",
            "rail_code": "B",
            "going": "好地",
            "going_category": "fast",
            "horses": [
                {
                    "saddle_no": 1, "horse_name": "內檔大熱", "draw": 2, "weight_lb": 132, "jockey": "潘頓", "trainer": "蔡約翰",
                    "scratched": False, "win_odds": 3.0, "running_style": {"code": "leader", "early_position_pct": 0.15},
                    "recent_runs": [{"date": "2026-11-20", "rank": 2, "field_size": 12, "beaten_lengths": 0.5, "running_positions": [1, 1, 2], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 130}],
                    "model_features": {"rating_score": 72, "form_score": 74, "running_sectional_fast_score": 68, "vet_pedigree_fast_score": 76, "going_fast_score": 70, "pace_matrix_fast_going_score": 70, "trackwork_score": 65, "draw_distance_score": 70},
                    "live_odds_module": {"module_score": 50.0},
                },
                {
                    "saddle_no": 2, "horse_name": "半冷純位馬", "draw": 7, "weight_lb": 118, "jockey": "艾道拿", "trainer": "鄭俊偉",
                    "scratched": False, "win_odds": 9.5, "running_style": {"code": "closer", "early_position_pct": 0.78},
                    "recent_runs": [{"date": "2026-11-20", "rank": 4, "field_size": 12, "beaten_lengths": 1.8, "running_positions": [10, 9, 4], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第三班", "weight_lb": 125}],
                    "last_run_incident": {"prev_run_date": "2026-11-20", "incident_text": "直路受困未能望空"},
                    "model_features": {"rating_score": 65, "form_score": 66, "running_sectional_fast_score": 72, "vet_pedigree_fast_score": 76, "going_fast_score": 68, "pace_matrix_fast_going_score": 66, "trackwork_score": 60, "draw_distance_score": 62},
                    "live_odds_module": {"module_score": 50.0},
                },
                {
                    "saddle_no": 3, "horse_name": "副車一", "draw": 9, "weight_lb": 125, "jockey": "田泰安", "trainer": "呂健威",
                    "scratched": False, "win_odds": 9.0, "running_style": {"code": "midfield", "early_position_pct": 0.55},
                    "recent_runs": [{"date": "2026-11-18", "rank": 6, "field_size": 12, "beaten_lengths": 4.2, "running_positions": [7, 7, 6], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 125}],
                    "model_features": {"rating_score": 52, "form_score": 52, "running_sectional_fast_score": 52, "vet_pedigree_fast_score": 76, "going_fast_score": 52, "pace_matrix_fast_going_score": 52, "trackwork_score": 52, "draw_distance_score": 52},
                    "live_odds_module": {"module_score": 88.0},
                },
                {
                    "saddle_no": 4, "horse_name": "副車二", "draw": 10, "weight_lb": 122, "jockey": "希威森", "trainer": "伍鵬志",
                    "scratched": False, "win_odds": 25.0, "running_style": {"code": "midfield", "early_position_pct": 0.60},
                    "recent_runs": [{"date": "2026-11-18", "rank": 8, "field_size": 12, "beaten_lengths": 6.0, "running_positions": [8, 8, 8], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 122}],
                    "model_features": {"rating_score": 48, "form_score": 48, "running_sectional_fast_score": 48, "vet_pedigree_fast_score": 76, "going_fast_score": 48, "pace_matrix_fast_going_score": 48, "trackwork_score": 48, "draw_distance_score": 48},
                    "live_odds_module": {"module_score": 50.0},
                },
                {
                    "saddle_no": 5, "horse_name": "副車三", "draw": 11, "weight_lb": 121, "jockey": "周俊樂", "trainer": "沈集成",
                    "scratched": False, "win_odds": 38.0, "running_style": {"code": "closer", "early_position_pct": 0.85},
                    "recent_runs": [{"date": "2026-11-18", "rank": 10, "field_size": 12, "beaten_lengths": 8.0, "running_positions": [11, 11, 10], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 121}],
                    "model_features": {"rating_score": 45, "form_score": 45, "running_sectional_fast_score": 45, "vet_pedigree_fast_score": 76, "going_fast_score": 45, "pace_matrix_fast_going_score": 45, "trackwork_score": 45, "draw_distance_score": 45},
                    "live_odds_module": {"module_score": 50.0},
                },
                {
                    "saddle_no": 6, "horse_name": "副車四", "draw": 12, "weight_lb": 120, "jockey": "楊明綸", "trainer": "丁冠豪",
                    "scratched": False, "win_odds": 42.0, "running_style": {"code": "closer", "early_position_pct": 0.88},
                    "recent_runs": [{"date": "2026-11-18", "rank": 11, "field_size": 12, "beaten_lengths": 9.0, "running_positions": [12, 12, 11], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 120}],
                    "model_features": {"rating_score": 44, "form_score": 44, "running_sectional_fast_score": 44, "vet_pedigree_fast_score": 76, "going_fast_score": 44, "pace_matrix_fast_going_score": 44, "trackwork_score": 44, "draw_distance_score": 44},
                    "live_odds_module": {"module_score": 50.0},
                },
                {
                    "saddle_no": 7, "horse_name": "副車五", "draw": 6, "weight_lb": 123, "jockey": "賀銘年", "trainer": "徐雨石",
                    "scratched": False, "win_odds": 32.0, "running_style": {"code": "midfield", "early_position_pct": 0.55},
                    "recent_runs": [{"date": "2026-11-18", "rank": 9, "field_size": 12, "beaten_lengths": 7.0, "running_positions": [9, 9, 9], "surface": "草地", "distance_m": 1200, "going_category": "fast", "race_class": "第四班", "weight_lb": 123}],
                    "model_features": {"rating_score": 46, "form_score": 46, "running_sectional_fast_score": 46, "vet_pedigree_fast_score": 76, "going_fast_score": 46, "pace_matrix_fast_going_score": 46, "trackwork_score": 46, "draw_distance_score": 46},
                    "live_odds_module": {"module_score": 50.0},
                },
            ],
        }
        sanitize_race_data(race, "2026-12-09")
        apply_linear_f_and_tags_to_race(race, rd_date="2026-12-09", venue_code="HV", model_cfg=cfg)
        self.assertEqual(race["race_class"], "第四班")
        total_pre = sum(h["pre_race_win_prob"] for h in race["horses"])
        self.assertAlmostEqual(total_pre, 1.0, places=3)

        # 驗證單頭領放已移出核心高勝算環境 soft_spots（只保留 pace_forecast），且 7 匹場 9.5x 精選半冷／正交候選嚴格採純位置止血
        spot_codes = [s["code"] for s in race["race_tags"]["soft_spots"]]
        self.assertNotIn("solo_lead", spot_codes)
        h1_flags = [f["code"] for f in race["horses"][0]["risk_flags"]]
        self.assertIn("hv_inner_trap", h1_flags)
        p1b_h2 = race["horses"][1]["p1b_staking"]
        self.assertEqual(p1b_h2["win_stake"], 0)
        self.assertIn(p1b_h2["place_stake"], (30, 40))
        # 25.0x / 38.0x 等高賠冷門已被收緊淘汰，不應再配發注碼
        self.assertEqual(race["horses"][3]["p1b_staking"]["total_stake"], 0)

        # 驗證 <=6 匹少馬場自動將位置轉純獨贏
        small_race = dict(race, horses=[dict(h) for h in race["horses"][:5]])
        apply_linear_f_and_tags_to_race(small_race, rd_date="2026-12-09", venue_code="HV", model_cfg=cfg)
        self.assertTrue(any(m["code"] == "small_place_2" for m in small_race["race_tags"]["minefields"]))
        self.assertEqual(small_race["horses"][1]["p1b_staking"]["place_stake"], 0)
        self.assertGreater(small_race["horses"][1]["p1b_staking"]["win_stake"], 0)

        # 驗證修改 live_odds_module 分數絕不改變 pre_race_win_prob，但會改變 live_win_prob
        pre_before = [h["pre_race_win_prob"] for h in race["horses"]]
        live_before = [h["live_win_prob"] for h in race["horses"]]
        race["horses"][2]["live_odds_module"]["module_score"] = 20.0
        apply_linear_f_and_tags_to_race(race, rd_date="2026-12-09", venue_code="HV", model_cfg=cfg)
        self.assertEqual([h["pre_race_win_prob"] for h in race["horses"]], pre_before)
        self.assertNotEqual([h["live_win_prob"] for h in race["horses"]], live_before)

    def test_live_data_archiver_math_compression_and_cadence(self) -> None:
        self.assertEqual(compute_hk_season("2026-12-09"), "2026-27")
        self.assertEqual(compute_hk_season("2027-02-15"), "2026-27")

        # 驗證 "---" 未開盤不等同於 "SCR" 退出馬
        pm_mock = {
            "data": {
                "raceMeetings": [
                    {
                        "pmPools": [
                            {
                                "oddsType": "WIN",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "4.0"},
                                    {"combString": "02", "oddsValue": "8.0"},
                                    {"combString": "03", "oddsValue": "SCR"},
                                    {"combString": "04", "oddsValue": "---"},
                                ],
                            },
                            {
                                "oddsType": "PLA",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "1.6"},
                                    {"combString": "02", "oddsValue": "2.4"},
                                ],
                            },
                            {
                                "oddsType": "QIN",
                                "oddsNodes": [
                                    {"combString": "01,02", "oddsValue": "9.5"},
                                ],
                            },
                            {
                                "oddsType": "QPL",
                                "oddsNodes": [
                                    {"combString": "01,02", "oddsValue": "4.2"},
                                ],
                            },
                        ]
                    }
                ]
            }
        }
        inv_mock = {
            "data": {
                "raceMeetings": [
                    {
                        "poolInvs": [
                            {"oddsType": "WIN", "investment": "1000000"},
                            {"oddsType": "PLA", "investment": "800000"},
                            {"oddsType": "QIN", "investment": "500000"},
                            {"combString": "", "oddsType": "QPL", "investment": "400000"},
                        ]
                    }
                ]
            }
        }
        snap = _parse_full_graphql_snapshot(pm_mock, inv_mock, going_fallback="好地")
        self.assertIsNotNone(snap)
        self.assertEqual(snap["scratched_nos"], [3])  # 只有 SCR，不含 "---"
        self.assertEqual(snap["win"], {"1": 4.0, "2": 8.0})
        self.assertEqual(snap["pla"], {"1": 1.6, "2": 2.4})
        self.assertEqual(snap["qin"], {"1-2": 9.5})
        self.assertEqual(snap["pools"]["qin_total"], 500000)

        # Stern gamma=0.81 位置總機率應等於名額數 (2 if field<=6 else 3)
        stern = compute_stern_place_probs({1: 2.5, 2: 4.0, 3: 6.0, 4: 10.0, 5: 15.0, 6: 20.0, 7: 30.0}, field_size=7)
        self.assertAlmostEqual(sum(stern.values()), 3.0, places=3)
        qin_p = compute_qin_implied_probs({"1-2": 6.0, "1-3": 12.0, "2-3": 18.0})
        self.assertAlmostEqual(sum(qin_p.values()), 1.0, places=4)

        # Derived T-5 -> T-1 急跌與彩池湧入計算
        race_entry = {
            "race_info": {"field_size": 7},
            "pre_race_card": [{"saddle_no": i, "scratched": False} for i in range(1, 8)],
            "odds_snapshots": [
                {
                    "ts_hkt": "2026-12-13T12:45:00+08:00",
                    "mins_to_post": 15.0,
                    "pools": {"win_total": 1000000, "pla_total": 500000, "qin_total": 300000, "qpl_total": 200000},
                    "win": {"1": 5.0, "2": 4.0, "3": 6.0, "4": 8.0, "5": 10.0, "6": 15.0, "7": 20.0},
                    "pla": {"1": 2.0, "2": 1.7, "3": 2.2, "4": 2.6, "5": 3.0, "6": 4.0, "7": 5.0},
                    "qin": {"1-2": 8.0, "1-3": 12.0},
                    "qpl": {},
                },
                {
                    "ts_hkt": "2026-12-13T12:55:00+08:00",
                    "mins_to_post": 5.0,
                    "pools": {"win_total": 1500000, "pla_total": 700000, "qin_total": 500000, "qpl_total": 300000},
                    "win": {"1": 4.0, "2": 4.5, "3": 6.0, "4": 8.0, "5": 10.0, "6": 15.0, "7": 20.0},
                    "pla": {"1": 1.8, "2": 1.8, "3": 2.2, "4": 2.6, "5": 3.0, "6": 4.0, "7": 5.0},
                    "qin": {"1-2": 6.0, "1-3": 10.0},
                    "qpl": {},
                },
                {
                    "ts_hkt": "2026-12-13T12:59:00+08:00",
                    "mins_to_post": 1.0,
                    "pools": {"win_total": 3000000, "pla_total": 1400000, "qin_total": 1000000, "qpl_total": 600000},
                    "win": {"1": 3.0, "2": 5.0, "3": 6.5, "4": 8.0, "5": 10.0, "6": 15.0, "7": 20.0},
                    "pla": {"1": 1.4, "2": 1.9, "3": 2.3, "4": 2.6, "5": 3.0, "6": 4.0, "7": 5.0},
                    "qin": {"1-2": 5.0, "1-3": 8.0},
                    "qpl": {},
                },
            ],
            "post_race_result": None,
        }
        derived = compute_derived_live_signals(race_entry)
        self.assertEqual(derived["horses"]["1"]["win_drop_t5_t1_pct"], 25.0)
        self.assertEqual(derived["horses"]["1"]["win_drop_t15_t1_pct"], 40.0)
        self.assertEqual(derived["late_pool_surge_pct"], 50.0)
        self.assertIsNotNone(derived["horses"]["1"]["pla_win_divergence"])
        self.assertIsNotNone(derived["horses"]["1"]["qin_win_divergence"])

        # 動態輪詢間隔判斷（30s / 120s / single_then_exit / exit）
        base_now = datetime(2026, 12, 13, 13, 0, tzinfo=timezone(timedelta(hours=8)))
        c_t5 = decide_live_window_cadence({1: base_now + timedelta(minutes=3)}, base_now)
        self.assertEqual((c_t5["action"], c_t5["sleep_sec"]), ("loop", 30))
        c_warm = decide_live_window_cadence({1: base_now + timedelta(minutes=10)}, base_now)
        self.assertEqual((c_warm["action"], c_warm["sleep_sec"]), ("loop", 120))
        c_far = decide_live_window_cadence({1: base_now + timedelta(minutes=30)}, base_now)
        self.assertEqual(c_far["action"], "single_then_exit")
        c_done = decide_live_window_cadence({1: base_now - timedelta(minutes=20)}, base_now)
        self.assertEqual(c_done["action"], "exit")

        # Gzip 讀寫往返測試
        with tempfile.TemporaryDirectory() as tmp:
            p_gz = Path(tmp) / "test.json.gz"
            save_archive_gz(p_gz, race_entry)
            loaded = load_archive_gz(p_gz)
            self.assertEqual(loaded["race_info"]["field_size"], 7)

    def test_future_result_guard_and_self_healing_validator(self) -> None:
        # 1. 時間閘門（Time Guard）：未來賽馬日與未過開跑 +3 分鐘皆拒絕
        now_dec11 = datetime(2026, 12, 11, 12, 20, tzinfo=HK_TZ)
        ok_future, _ = is_race_eligible_for_results("2026-12-13", "12:25", now_hkt=now_dec11)
        self.assertFalse(ok_future)

        now_raceday_early = datetime(2026, 12, 13, 12, 27, tzinfo=HK_TZ)  # 開跑後僅 +2 分鐘
        ok_early, _ = is_race_eligible_for_results("2026-12-13", "12:25", now_hkt=now_raceday_early)
        self.assertFalse(ok_early)

        now_raceday_ready = datetime(2026, 12, 13, 12, 29, tzinfo=HK_TZ)  # 開跑後 +4 分鐘
        ok_ready, _ = is_race_eligible_for_results("2026-12-13", "12:25", now_hkt=now_raceday_ready)
        self.assertTrue(ok_ready)

        # 2. 頁面日期與馬場強校驗：忽略 <select>/<option> 內的 13/12/2026，拒絕回退至 09/12/2026 HV 的假頁面
        fallback_html = """
        <html><body>
          <select name="racedate"><option value="13/12/2026" selected>13/12/2026</option></select>
          <div class="raceMeeting_select">
            <span class="f_fl f_fs13">賽事日期: 09/12/2026  跑馬地</span>
          </div>
          <div>09/12/2026 第 1 場 (258)</div>
          <table>
            <tr><th>名次</th><th>馬號</th><th>馬名</th><th>騎師</th><th>練馬師</th>
                <th>實際負磅</th><th>排位體重</th><th>檔位</th><th>頭馬距離</th>
                <th>沿途走位</th><th>完成時間</th><th>獨贏賠率</th></tr>
            <tr><td>1</td><td>1</td><td>領航多福 (L201)</td><td>艾道拿</td><td>鄭俊偉</td>
                <td>135</td><td>1055</td><td>7</td><td>---</td><td>6 7 1</td><td>1:10.48</td><td>3.3</td></tr>
            <tr><td>2</td><td>11</td><td>果然僥倖 (H252)</td><td>巴米高</td><td>蘇偉賢</td>
                <td>123</td><td>1107</td><td>2</td><td>1</td><td>4 3 2</td><td>1:10.64</td><td>4.5</td></tr>
            <tr><td>3</td><td>7</td><td>海鑽石 (L072)</td><td>黎應揚</td><td>伍鵬志</td>
                <td>130</td><td>1154</td><td>4</td><td>1-3/4</td><td>3 4 3</td><td>1:10.78</td><td>14</td></tr>
          </table>
        </body></html>
        """
        dt_parsed, venue_parsed = extract_result_page_date_venue(fallback_html)
        self.assertEqual((dt_parsed, venue_parsed), ("2026-12-09", "HV"))

        rejected = parse_local_results_html(
            fallback_html,
            expected_date="2026-12-13",
            expected_race_no=1,
            expected_venue="ST",
        )
        self.assertFalse(rejected["is_finished"])

        # 3. 馬名／ID 交叉核對：12/13 R1 真實馬名與 12/09 賽果頭三名不符必須拒絕
        dec13_horses = [
            {"saddle_no": 1, "horse_id": "HK_2024_K001", "horse_name": "健康快車"},
            {"saddle_no": 7, "horse_id": "HK_2024_K007", "horse_name": "萬勝君子"},
            {"saddle_no": 11, "horse_id": "HK_2024_K011", "horse_name": "維港盛勢"},
        ]
        mismatched_res = {
            "top3": [
                {"rank": 1, "saddle_no": 1, "horse_name": "領航多福", "win_odds": 3.3},
                {"rank": 2, "saddle_no": 11, "horse_name": "果然僥倖", "win_odds": 4.5},
                {"rank": 3, "saddle_no": 7, "horse_name": "海鑽石", "win_odds": 14.0},
            ]
        }
        ok_match, reasons = verify_result_horses_match(dec13_horses, mismatched_res)
        self.assertFalse(ok_match)
        self.assertEqual(len(reasons), 3)

        # 4. 自我檢測與自動更正 (validate_and_heal_raceday)：異常 A + 異常 B + 異常 D 自癒，且 0 誤殺已完賽歷史檔
        polluted_payload = {
            "raceday": {"date": "2026-12-13", "venue_code": "ST", "total_races": 2, "finished_races": 1},
            "races": [
                {
                    "race_no": 1,
                    "post_time": "12:25",
                    "odds_source": "playwright",
                    "is_finished": True,
                    "actual_result": {
                        "top3": mismatched_res["top3"],
                        "dividends": {"win": [{"saddle_no": 1, "payout_per_10": 33.0}], "place": [], "quinella": [{"combination": "1,11", "payout_per_10": 69.0}]},
                    },
                    "horses": [
                        {
                            "saddle_no": 1,
                            "horse_id": "HK_2024_K001",
                            "horse_name": "健康快車",
                            "win_odds": 3.3,
                            "place_odds": None,
                            "odds_history": [{"ts": "", "win_odds": 3.3, "place_odds": None}],
                            "actual_result": {"rank": 1, "win_odds": 3.3},
                        },
                        {
                            "saddle_no": 7,
                            "horse_id": "HK_2024_K007",
                            "horse_name": "萬勝君子",
                            "win_odds": 14.0,
                            "place_odds": None,
                            "odds_history": [{"ts": "", "win_odds": 14.0, "place_odds": None}],
                            "actual_result": {"rank": 3, "win_odds": 14.0},
                        },
                        {
                            "saddle_no": 11,
                            "horse_id": "HK_2024_K011",
                            "horse_name": "維港盛勢",
                            "win_odds": 4.5,
                            "place_odds": None,
                            "odds_history": [{"ts": "", "win_odds": 4.5, "place_odds": None}],
                            "actual_result": {"rank": 2, "win_odds": 4.5},
                        },
                    ],
                },
                {
                    "race_no": 2,
                    "post_time": "12:55",
                    "is_finished": False,
                    "actual_result": None,
                    "horses": [{"saddle_no": 1, "horse_name": "測試馬", "win_odds": None, "actual_result": None}],
                },
            ],
        }
        rep_future = validate_and_heal_raceday(polluted_payload, now_hkt=now_dec11, verbose=False)
        self.assertEqual(len(rep_future["healed_races"]), 1)
        self.assertEqual(rep_future["new_finished"], 0)
        self.assertFalse(polluted_payload["races"][0]["is_finished"])
        self.assertIsNone(polluted_payload["races"][0]["actual_result"])
        self.assertIsNone(polluted_payload["races"][0]["horses"][0]["actual_result"])
        self.assertIsNone(polluted_payload["races"][0]["horses"][0]["win_odds"])

        # 驗證即使時間設於賽後（模擬時間到達），異常 B（馬名錯配）依然會自動自癒清除
        polluted_b = json.loads(json.dumps(polluted_payload))
        polluted_b["races"][0]["is_finished"] = True
        polluted_b["races"][0]["actual_result"] = {"top3": mismatched_res["top3"], "dividends": {"win": [], "place": [], "quinella": []}}
        polluted_b["races"][0]["horses"][0]["win_odds"] = 3.3
        polluted_b["races"][0]["horses"][0]["actual_result"] = {"rank": 1, "win_odds": 3.3}
        rep_b = validate_and_heal_raceday(polluted_b, now_hkt=now_raceday_ready, verbose=False)
        self.assertEqual(len(rep_b["healed_races"]), 1)
        self.assertFalse(polluted_b["races"][0]["is_finished"])

        # 確認已完賽之真實歷史檔案（2026-12-09 / 2026-12-06 / 2026-12-02）0 誤殺
        for hist_file, exp_fin in (("2026-12-09.json", 9), ("2026-12-06.json", 11), ("2026-12-02.json", 9)):
            hist_path = Path("data/history") / hist_file
            if hist_path.exists():
                ds = json.loads(hist_path.read_text(encoding="utf-8"))
                rep_hist = validate_and_heal_raceday(ds, now_hkt=now_dec11, verbose=False)
                self.assertEqual(rep_hist["healed_races"], [], f"{hist_file} should have 0 healed races")
                self.assertEqual(rep_hist["new_finished"], exp_fin)

    def test_qpl_dividend_parser_and_validator_guard(self) -> None:
        from scraper.parsers.results_parser import parse_local_results_html

        synthetic_html = """
        <html><body>
          <div>賽事日期: 09/12/2026 跑馬地</div>
          <div>第 1 場 (241)</div>
          <table>
            <tr><th>名次</th><th>馬號</th><th>馬名</th><th>騎師</th><th>練馬師</th><th>頭馬距離</th><th>完成時間</th><th>獨贏賠率</th></tr>
            <tr><td>1</td><td>1</td><td>領航多福</td><td>潘頓</td><td>黎昭昇</td><td>-</td><td>1:09.12</td><td>3.3</td></tr>
            <tr><td>2</td><td>11</td><td>果然僥倖</td><td>田泰安</td><td>韋達</td><td>短馬頭</td><td>1:09.14</td><td>4.5</td></tr>
            <tr><td>3</td><td>7</td><td>海鑽石</td><td>班德禮</td><td>方嘉柏</td><td>1-1/4</td><td>1:09.35</td><td>14.0</td></tr>
          </table>
          <table>
            <tr><th>派彩</th><th></th><th></th></tr>
            <tr><td>彩池</td><td>勝出組合</td><td>派彩 (HK$)</td></tr>
            <tr><td>獨贏</td><td>1</td><td>33.00</td></tr>
            <tr><td rowspan="3">位置</td><td>1</td><td>15.50</td></tr>
            <tr><td>11</td><td>18.00</td></tr>
            <tr><td>7</td><td>36.50</td></tr>
            <tr><td>連贏</td><td>1,11</td><td>69.00</td></tr>
            <tr><td rowspan="3">位置Q</td><td>1,11</td><td>31.00</td></tr>
            <tr><td>1,7</td><td>83.00</td></tr>
            <tr><td>7,11</td><td>98.50</td></tr>
            <tr><td>二重彩</td><td>1,11</td><td>128.00</td></tr>
            <tr><td>單T</td><td>1,7,11</td><td>355.00</td></tr>
          </table>
        </body></html>
        """
        parsed = parse_local_results_html(
            synthetic_html,
            expected_date="2026-12-09",
            expected_race_no=1,
            expected_venue="HV",
        )
        self.assertTrue(parsed["is_finished"])
        qpl = parsed["dividends"]["quinella_place"]
        self.assertEqual(qpl, {"1-11": 31.0, "1-7": 83.0, "7-11": 98.5})

        # 驗證 data_validator 會移除大於等於同場連贏或包含非前三名之錯配 QPL
        bad_ds = {
            "raceday": {"date": "2026-12-09", "venue_code": "HV", "finished_races": 1},
            "races": [
                {
                    "race_no": 1,
                    "post_time": "19:15",
                    "is_finished": True,
                    "actual_result": {
                        "top3": parsed["top3"],
                        "dividends": {
                            "win": [{"saddle_no": 1, "payout_per_10": 33.0}],
                            "place": [{"saddle_no": 1, "payout_per_10": 15.5}, {"saddle_no": 11, "payout_per_10": 18.0}, {"saddle_no": 7, "payout_per_10": 36.5}],
                            "quinella": [{"combination": "1,11", "payout_per_10": 69.0}],
                            "quinella_place": {"1-11": 128.0, "1-7": 83.0, "2-9": 45.0},
                        },
                    },
                    "horses": [
                        {"saddle_no": 1, "horse_name": "領航多福", "actual_result": {"rank": 1, "win_odds": 3.3}},
                        {"saddle_no": 11, "horse_name": "果然僥倖", "actual_result": {"rank": 2, "win_odds": 4.5}},
                        {"saddle_no": 7, "horse_name": "海鑽石", "actual_result": {"rank": 3, "win_odds": 14.0}},
                    ],
                }
            ],
        }
        now_after = datetime(2026, 12, 11, 14, 30, tzinfo=timezone(timedelta(hours=8)))
        rep = validate_and_heal_raceday(bad_ds, now_hkt=now_after, verbose=False)
        self.assertTrue(len(rep["warnings"]) >= 1)
        cleaned_qpl = bad_ds["races"][0]["actual_result"]["dividends"]["quinella_place"]
        self.assertEqual(cleaned_qpl, {"1-7": 83.0})


if __name__ == "__main__":
    unittest.main()
