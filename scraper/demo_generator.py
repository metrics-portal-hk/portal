"""離線香港賽馬日真實模擬數據產生器（用於非賽馬日或前端開發／端對端驗證）。"""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from scraper.analytics.feature_scorer import compute_race_model_features
from scraper.analytics.going_analyzer import analyze_going_stats
from scraper.analytics.matrix_analyzer import build_going_pace_matrix, enrich_runs_with_pace
from scraper.analytics.pace_style_analyzer import analyze_running_style, forecast_race_pace
from scraper.parsers.standard_time_parser import StandardTimeTable

JOCKEYS = [
    "潘頓", "布文", "田泰安", "何澤堯", "艾道拿", "艾兆禮",
    "蔡明紹", "巴度", "梁家俊", "周俊樂", "霍宏聲", "班德禮", "希威森", "董明朗",
]
TRAINERS = [
    "蔡約翰", "沈集成", "呂健威", "羅富全", "方嘉柏", "伍鵬志",
    "姚本輝", "大衛希斯", "告東尼", "廖康銘", "葉楚航", "徐雨石",
]
HORSE_NAME_POOLS = [
    [
        "金鑽貴人", "嘉應高昇", "浪漫勇士", "驕陽明駒", "錶之銀河", "永遠美麗",
        "加州星球", "賢者無敵", "美麗同享", "直線力山", "紅運帝王", "神虎龍駒",
    ],
    [
        "威武覺醒", "氣勢如虹", "桃花開", "星際快車", "銀亮光速", "開心寶寶",
        "晴王", "駿步騰飛", "金勝名駒", "天足貓", "超超比", "綠族無限",
    ],
    [
        "智取神駒", "包裝必勝", "安騁", "大至尊", "手機錶霸", "舉步生風",
        "魔術控制", "球星", "勁速威龍", "健康快車", "飛輪步", "朗日自強",
    ],
    [
        "川河帥駒", "步大威猛", "幸運有您", "八駿巨昇", "魅力寶駒", "高氣派",
        "盈妍威楓", "中華盛景", "當年情", "飛鷹翱翔", "縱橫天下", "陽明天空",
    ],
    [
        "輝煌精英", "新力高升", "駿馬快車", "仁心星", "龍之輝", "光年八十",
        "精算暴雪", "愛馬善", "實力派", "連連有盈", "佳運發", "天行健",
    ],
    [
        "駿奕快車", "英雄豪邁", "越駿歡欣", "發財先鋒", "多巴先生", "知足常樂",
        "將王", "譽滿杜拜", "遨遊氣泡", "安遇", "非惟僥倖", "又龍威",
    ],
]


def _generate_past_runs(
    rng: random.Random,
    base_date: datetime,
    venue_code: str,
    surface: str,
    target_dist: int,
    race_class: str,
    current_rating: int,
    style_profile: str,
    going_bias: str,
    pace_bias: str,
    std_times: StandardTimeTable,
    jockey_pool: list[str],
) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    num_runs = rng.randint(8, 12)
    run_date = base_date - timedelta(days=rng.randint(14, 28))
    rtg = current_rating

    for i in range(num_runs):
        going_cat = "fast" if rng.random() < (0.62 if going_bias != "slow" else 0.45) else "slow"
        going_label = (
            rng.choice(["好至快地", "好地"])
            if going_cat == "fast"
            else rng.choice(["好至黏地", "黏地", "軟地"])
        )
        pace_fast = rng.random() < 0.50

        # 根據馬匹場地與步速偏好模擬真實名次與負馬位
        perf_skill = 0.0
        if going_cat == going_bias:
            perf_skill += 1.9
        elif going_bias != "balanced":
            perf_skill -= 1.3
        if (pace_fast and pace_bias == "fast") or ((not pace_fast) and pace_bias == "slow"):
            perf_skill += 1.6
        elif pace_bias != "balanced":
            perf_skill -= 1.1

        field_size = 12 if venue_code == "HV" else 14
        raw_rank = int(round(rng.gauss(6.2 - perf_skill, 2.7)))
        rank = max(1, min(field_size, raw_rank))

        if rank == 1:
            beaten_lengths = 0.0
        elif rank == 2:
            beaten_lengths = round(rng.uniform(0.1, 1.5), 2)
        elif rank == 3:
            beaten_lengths = round(rng.uniform(0.75, 2.5), 2)
        else:
            beaten_lengths = round(max(1.2, (rank - 1) * rng.uniform(0.55, 0.95)), 2)

        # 生成符合跑法風格的沿途走位
        if style_profile == "leader":
            early1 = rng.randint(1, 2)
            early2 = rng.randint(1, 3)
        elif style_profile == "stalker":
            early1 = rng.randint(3, 5)
            early2 = rng.randint(2, 5)
        elif style_profile == "midfield":
            early1 = rng.randint(6, 9)
            early2 = rng.randint(5, 8)
        else:
            early1 = rng.randint(9, field_size)
            early2 = rng.randint(8, field_size)

        mid = max(1, min(field_size, int(round((early2 + rank) / 2))))
        running_positions = [early1, early2, mid, rank] if target_dist >= 1400 else [early1, early2, rank]

        dist = target_dist if rng.random() < 0.72 else rng.choice([1000, 1200, 1400, 1600, 1650])
        std_sec = std_times.lookup(venue_code, surface, dist, race_class) or 70.0
        winner_delta = rng.uniform(-0.85, -0.10) if pace_fast else rng.uniform(0.10, 1.15)
        finish_time_sec = round(std_sec + winner_delta + beaten_lengths * 0.16, 2)

        runs.append(
            {
                "date": run_date.strftime("%Y-%m-%d"),
                "venue": "跑馬地" if venue_code == "HV" else "沙田",
                "venue_code": venue_code,
                "surface": surface,
                "distance_m": dist,
                "race_class": race_class,
                "going": going_label,
                "going_category": going_cat,
                "rating": rtg,
                "draw": rng.randint(1, field_size),
                "weight_lb": rng.randint(116, 134),
                "rank": rank,
                "field_size": field_size,
                "beaten_lengths": beaten_lengths,
                "running_positions": running_positions,
                "finish_time_sec": finish_time_sec,
                "win_odds": round(rng.uniform(2.4, 38.0), 1),
                "jockey": rng.choice(jockey_pool),
            }
        )
        run_date -= timedelta(days=rng.randint(18, 35))
        rtg = max(25, rtg + (rng.randint(-5, -2) if rank == 1 else rng.randint(-1, 3)))

    return runs


def generate_demo_raceday(
    race_date: str = "2026-12-13",
    venue_code: str = "ST",
    seed: int = 20261213,
) -> dict[str, Any]:
    """產生一份完整、真實感高且完全符合 JSON Schema 的香港賽馬日數據。"""
    rng = random.Random(seed)
    std_times = StandardTimeTable()
    base_dt = datetime.strptime(race_date, "%Y-%m-%d")
    venue_name = "沙田" if venue_code == "ST" else "跑馬地"

    race_specs = [
        (1, "獅威讓賽", "第四班", "60-40", 1200, "草地", "好至快地", "13:00", 52),
        (2, "吐露港讓賽", "第三班", "80-60", 1400, "草地", "好至快地", "13:30", 70),
        (3, "香島讓賽", "第四班", "60-40", 1600, "草地", "好地", "14:00", 54),
        (4, "香港短途錦標預賽", "第二班", "100-80", 1200, "草地", "好至快地", "14:35", 88),
        (5, "沙田一哩盃", "第一班", "110-85", 1600, "草地", "好至黏地", "15:10", 96),
        (6, "全天候挑戰賽", "第三班", "80-60", 1650, "全天候", "好地", "15:45", 68),
    ]
    if venue_code == "HV":
        race_specs = [
            (1, "跑馬地夜賽讓賽", "第四班", "60-40", 1200, "草地", "好至黏地", "19:15", 52),
            (2, "快活谷錦標", "第三班", "80-60", 1650, "草地", "好至黏地", "19:45", 70),
            (3, "山光讓賽", "第四班", "60-40", 1000, "草地", "好地", "20:15", 54),
            (4, "浪琴國際騎師錦標賽", "第三班", "80-60", 1200, "草地", "好至黏地", "20:45", 74),
        ]

    races: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for idx, (rno, rname, rcls, rband, dist, surf, going, stime, base_rtg) in enumerate(race_specs):
        names = list(HORSE_NAME_POOLS[idx % len(HORSE_NAME_POOLS)])
        field_size = len(names)
        draws = list(range(1, field_size + 1))
        rng.shuffle(draws)

        going_cat = "slow" if any(k in going for k in ("黏", "軟", "重")) else "fast"
        std_sec = std_times.lookup(venue_code, surf, dist, rcls)

        horses: list[dict[str, Any]] = []
        past_runs_by_horse: dict[str, list[dict[str, Any]]] = {}

        # 刻意配置多樣化跑法、場地偏向與潛在冷門高值博馬
        style_cycle = ["leader", "leader", "stalker", "stalker", "stalker", "midfield", "midfield", "midfield", "midfield", "closer", "closer", "closer"]
        rng.shuffle(style_cycle)

        for i, hname in enumerate(names):
            saddle_no = i + 1
            hid = f"HK_DEMO_{venue_code}_{rno:02d}_{saddle_no:02d}"
            cur_rtg = base_rtg + rng.randint(-8, 10)
            season_start = cur_rtg + rng.randint(-6, 6)
            style_profile = style_cycle[i]
            going_bias = rng.choice(["fast", "fast", "slow", "balanced"])
            pace_bias = rng.choice(["fast", "slow", "balanced"])

            raw_runs = _generate_past_runs(
                rng=rng,
                base_date=base_dt,
                venue_code=venue_code,
                surface=surf,
                target_dist=dist,
                race_class=rcls,
                current_rating=cur_rtg,
                style_profile=style_profile,
                going_bias=going_bias,
                pace_bias=pace_bias,
                std_times=std_times,
                jockey_pool=JOCKEYS,
            )
            enriched_runs = enrich_runs_with_pace(raw_runs, std_times)
            past_runs_by_horse[hid] = enriched_runs

            last_win_rtg = next((r["rating"] for r in enriched_runs if r["rank"] == 1), None)
            diff_last_win = (cur_rtg - last_win_rtg) if last_win_rtg is not None else None

            going_stats = analyze_going_stats(enriched_runs)
            running_style = analyze_running_style(enriched_runs)
            going_pace_matrix = build_going_pace_matrix(enriched_runs)

            # 產生近期試閘與快跳
            trials = []
            for t_i in range(rng.randint(1, 2)):
                t_dt = base_dt - timedelta(days=rng.randint(7, 24) + t_i * 18)
                t_rank = rng.randint(1, 8)
                t_dist = rng.choice([800, 1000, 1200])
                trials.append(
                    {
                        "date": t_dt.strftime("%Y-%m-%d"),
                        "venue": rng.choice(["沙田", "從化"]),
                        "surface": rng.choice(["草地", "全天候"]),
                        "distance_m": t_dist,
                        "going": "好地",
                        "rank": t_rank,
                        "field_size": 10,
                        "finish_time": f"{t_dist // 1000}.{rng.randint(8, 11):02d}.{rng.randint(10, 95):02d}"
                        if t_dist >= 1000
                        else f"0.46.{rng.randint(10, 85):02d}",
                        "jockey": rng.choice(JOCKEYS[:8]),
                        "comment": (
                            "出閘敏銳，按韁率先衝線"
                            if t_rank == 1
                            else ("直路反應良好，走勢貫注" if t_rank <= 3 else "居中跟跑，狀態平穩")
                        ),
                    }
                )

            gallops = []
            for g_i in range(rng.randint(2, 4)):
                g_dt = base_dt - timedelta(days=3 + g_i * 4)
                s1 = round(rng.uniform(26.5, 30.2), 1)
                s2 = round(rng.uniform(22.3, 25.8), 1)
                total = round(s1 + s2, 1)
                gallops.append(
                    {
                        "date": g_dt.strftime("%Y-%m-%d"),
                        "track": rng.choice(["沙田全天候大跑道", "沙田草地", "從化草地"]),
                        "section_times": f"{s1:.1f} {s2:.1f} ({total:.1f})",
                        "final_400m_sec": s2,
                        "rider": rng.choice([rng.choice(JOCKEYS[:8]), "助手"]),
                        "comment": (
                            "末段急勁，火氣十足"
                            if s2 <= 23.0
                            else ("走勢暢順，末段增速理想" if s2 <= 24.3 else "均速快跳，步姿穩定")
                        ),
                    }
                )

            horses.append(
                {
                    "saddle_no": saddle_no,
                    "horse_id": hid,
                    "horse_name": hname,
                    "draw": draws[i],
                    "weight_lb": max(115, min(135, 125 + (cur_rtg - base_rtg))),
                    "jockey": JOCKEYS[i % len(JOCKEYS)],
                    "trainer": TRAINERS[(i + idx) % len(TRAINERS)],
                    "gear": rng.choice(["", "TT", "B", "CP", "H/TT", "XB"]),
                    "scratched": False,
                    "win_odds": None,
                    "odds_updated_at": now_iso,
                    "rating": {
                        "current": cur_rtg,
                        "season_start": season_start,
                        "rating_change": cur_rtg - season_start,
                        "last_win_rating": last_win_rtg,
                        "diff_from_last_win": diff_last_win,
                    },
                    "running_style": running_style,
                    "going_stats": going_stats,
                    "going_pace_matrix": going_pace_matrix,
                    "recent_runs": enriched_runs[:6],
                    "barrier_trials": trials,
                    "fast_gallops": gallops,
                    "model_features": {},
                }
            )

        pace_forecast = forecast_race_pace(horses)
        race_meta = {
            "venue_code": venue_code,
            "distance_m": dist,
            "surface": surf,
            "going_category": going_cat,
        }
        compute_race_model_features(horses, race_meta, pace_forecast, past_runs_by_horse)

        # 以真實市場含抽水 (~17.5%) 及合理市場偏差生成獨贏賠率（保留 1-2 匹半冷／冷門高值博馬）
        composite_scores = []
        for h in horses:
            f = h["model_features"]
            g_score = f["going_fast_score"] if going_cat == "fast" else f["going_slow_score"]
            m_score = f["pace_matrix_fast_going_score"] if going_cat == "fast" else f["pace_matrix_slow_going_score"]
            comp = (
                0.20 * f["rating_score"]
                + 0.25 * f["form_score"]
                + 0.15 * g_score
                + 0.15 * m_score
                + 0.15 * f["trackwork_score"]
                + 0.10 * f["draw_distance_score"]
            )
            composite_scores.append(comp)

        exps = [math.exp(s / 12.0) for s in composite_scores]
        sum_exp = sum(exps)
        probs = [e / sum_exp for e in exps]

        # 加入市場雜訊（模擬熱門被捧熱、實力冷門被忽略的情況）
        noisy_probs = []
        for idx_h, p in enumerate(probs):
            if idx_h in (2, 7):  # 製造具值博率的半冷／冷門馬
                factor = rng.uniform(0.55, 0.72)
            elif p == max(probs):  # 大熱門通常略微偏熱
                factor = rng.uniform(1.22, 1.38)
            else:
                factor = rng.uniform(0.82, 1.25)
            noisy_probs.append(p * factor)
        sum_np = sum(noisy_probs)
        for h, np_val in zip(horses, noisy_probs):
            market_prob = (np_val / sum_np) * 1.175  # HKJC 獨贏彩池約 17.5% 抽水
            raw_odds = max(1.6, min(99.0, 1.0 / max(market_prob, 0.01)))
            h["win_odds"] = round(raw_odds, 1) if raw_odds < 20 else float(round(raw_odds))

        races.append(
            {
                "race_no": rno,
                "race_name": rname,
                "race_class": rcls,
                "rating_band": rband,
                "distance_m": dist,
                "surface": surf,
                "going": going,
                "going_category": going_cat,
                "start_time": stime,
                "standard_time_sec": std_sec,
                "pace_forecast": pace_forecast,
                "horses": horses,
            }
        )

    return {
        "schema_version": "1.0.0",
        "generated_at": now_iso,
        "data_mode": "demo",
        "raceday": {
            "date": race_date,
            "venue_code": venue_code,
            "venue_name": venue_name,
            "meeting_type": "日賽" if venue_code == "ST" else "夜賽",
            "rail_config": "A 跑道" if venue_code == "ST" else "B 跑道",
            "going_forecast": races[0]["going"],
            "going_category": races[0]["going_category"],
            "total_races": len(races),
        },
        "races": races,
    }
