"""HKJC 爬蟲合規性與賽馬分析演算法單元測試。"""

import tempfile
import unittest
from pathlib import Path

from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, forecast_race_pace
from scraper.http_client import HKJCClient
from scraper.parsers.horse_parser import (
    parse_beaten_lengths,
    parse_finish_time_sec,
    parse_running_positions,
)
from scraper.parsers.racecard_parser import normalize_going
from scraper.parsers.standard_time_parser import StandardTimeTable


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
        self.assertEqual(pace["projected_pace"], "快步速")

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


if __name__ == "__main__":
    unittest.main()
