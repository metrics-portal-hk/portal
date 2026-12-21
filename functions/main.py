"""HKJC 雲端雙層即時更新引擎（Firebase Functions Python 2nd Gen, region=asia-east2）。

架構：
1. sync_raceday_static / sync_raceday_static_pm（每日 11:00 / 17:30 HKT）
   + sync_raceday_static_http（手動 HTTP 測試端點）
   - 偵測香港時間今日是否有本地賽事（ST / HV），非賽馬日直接秒退。
   - 抓取今日場次、開跑時間與馬會基本面靜態基線（優先併入 GitHub Pages 已計算的
     Linear_F / ortho_score；若尚未產出則以 HKJC 官方排位頁與 GraphQL 安全降級）。
   - 寫入 Firebase RTDB `/static/today`。

2. poll_live_odds（每 1 分鐘排程，asia-east2）
   - 先讀 `/static/today`：非賽馬日或 `all_finished == True` 立即秒退（近零成本）。
   - 距預定開跑 > 5 分鐘：單次抓取賠率、重算四彩池（W/P/QIN/QPL）與投注建議，
     寫入 `/live/latest` 與 `/live/status` 後即結束。
   - 距預定開跑 <= 5 分鐘至實際封盤／開閘（含延遲開跑保護最長 +12 分鐘）：
     於函式內執行約 52 秒迴圈，每 8 秒抓取馬會賠率、重算並即時寫入
     `/live/latest` 與 `/live/status`。
   - 全場完賽後標記 `all_finished: true`，後續排程秒退。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import firebase_admin
import httpx
from firebase_admin import db
from firebase_functions import https_fn, options, scheduler_fn

# ---------------------------------------------------------------------------
# 基礎設定與常數
# ---------------------------------------------------------------------------
REGION = "asia-east2"
HK_TZ = timezone(timedelta(hours=8))
RTDB_URL = "https://hkjc-horse-default-rtdb.asia-southeast1.firebasedatabase.app"
PAGES_BASE_URL = "https://metrics-portal-hk.github.io/portal"
SLIM3_PARAMS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "slim3_modeb_params.json")


def _load_slim3_params() -> dict[str, Any]:
    default_params = {
        "model_name": "Slim3_ModeB_QIN",
        "strategy": "ModeB_P06_EV110_F25",
        "features": ["log_q", "rank_pct_6_z", "pace_fit_score_z", "unlucky_closing_adj_z"],
        "weights": [1.10851523, 0.08859239, 0.05207257, 0.03974803],
        "tau": 1.030999,
        "thresholds": {
            "min_p_model": 0.06,
            "min_ev_ratio": 1.10,
            "max_missing_form_pct": 0.25,
            "top_k": 4,
        },
    }
    try:
        with open(SLIM3_PARAMS_PATH, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("weights"), list) and len(loaded["weights"]) == 4:
                return loaded
    except Exception as exc:
        logger.warning("載入 slim3_modeb_params.json 失敗，使用內建預設權重：%s", exc)
    return default_params


_SLIM3_PARAMS = _load_slim3_params()


def _extract_slim3_raw(horse: dict[str, Any], going_cat: str = "fast") -> list[float]:
    """從靜態馬匹資料萃取 3 個 Slim3 原始訊號：[rank_pct_6, pace_fit_score, unlucky_closing_adj]。"""
    runs = horse.get("recent_runs") or []
    mf = horse.get("model_features") or {}

    # 1) rank_pct_6: 近 6 仗名次百分位平均，缺失時退回 form_score / 100
    pcts: list[float] = []
    for run in runs[:6]:
        if not isinstance(run, dict):
            continue
        pos = run.get("finishing_pos") or run.get("rank") or run.get("placing")
        fld = run.get("field_size") or run.get("starters") or 12
        try:
            pos_f = float(pos)
            fld_f = max(float(fld), 2.0)
            if pos_f >= 1.0:
                pcts.append(max(0.0, min(1.0, 1.0 - (pos_f - 1.0) / (fld_f - 1.0))))
        except (TypeError, ValueError):
            pass
    if pcts:
        r6 = sum(pcts) / len(pcts)
    else:
        r6 = float(mf.get("form_score") or 50.0) / 100.0

    # 2) pace_fit_score: 依場地快慢取 pace_matrix 分數，若有數值 pace_fit 則優先
    pf_raw = horse.get("pace_fit")
    if isinstance(pf_raw, (int, float)):
        pf = float(pf_raw)
    elif isinstance(pf_raw, dict) and isinstance(pf_raw.get("score"), (int, float)):
        pf = float(pf_raw["score"])
    else:
        key = "pace_matrix_slow_going_score" if str(going_cat).lower() == "slow" else "pace_matrix_fast_going_score"
        pf = float(mf.get(key) or 50.0) / 100.0

    # 3) unlucky_closing_adj: 結合上仗受阻訊號與末段強衝指標
    uc = 0.0
    inc = horse.get("last_run_incident")
    if isinstance(inc, dict) and (inc.get("is_unlucky") or inc.get("has_incident") or inc.get("flag")):
        uc += 0.5
    ck = horse.get("closing_kick")
    if isinstance(ck, dict) and (ck.get("is_strong_closer") or ck.get("flag")):
        uc += 0.5
    elif isinstance(ck, (int, float)):
        uc += float(ck)
    sec = horse.get("running_sectional")
    if isinstance(sec, dict) and isinstance(sec.get("closing_score"), (int, float)):
        uc += (float(sec["closing_score"]) - 50.0) / 100.0

    return [round(r6, 5), round(pf, 5), round(uc, 5)]


def _zscore_list(vals: list[float]) -> list[float]:
    n = len(vals)
    if n == 0:
        return []
    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / n
    std = math.sqrt(var)
    if std < 1e-9:
        return [0.0] * n
    return [(x - mean) / std for x in vals]


def _softmax(vals: list[float]) -> list[float]:
    if not vals:
        return []
    m = max(vals)
    exps = [math.exp(max(-40.0, min(40.0, x - m))) for x in vals]
    s = sum(exps)
    if s <= 0:
        return [1.0 / len(vals)] * len(vals)
    return [e / s for e in exps]


def _harville_qin_prob(p: list[float], i: int, j: int) -> float:
    pi, pj = p[i], p[j]
    t1 = (pi * pj / (1.0 - pi)) if (1.0 - pi) > 1e-9 else 0.0
    t2 = (pj * pi / (1.0 - pj)) if (1.0 - pj) > 1e-9 else 0.0
    return t1 + t2


def _compute_mode_b_qin(
    runners: list[dict[str, Any]],
    race_missing_form_pct: float,
    qin_odds: Optional[dict[str, float]] = None,
) -> dict[str, Any]:
    """計算模式 B（ModeB_P06_EV110_F25，僅限連贏 QIN），保留前 4 名全部 6 組明細。"""
    th = _SLIM3_PARAMS.get("thresholds") or {}
    min_p_model = float(th.get("min_p_model", 0.06))
    min_ev_ratio = float(th.get("min_ev_ratio", 1.10))
    max_missing_pct = float(th.get("max_missing_form_pct", 0.25))
    top_k = int(th.get("top_k", 4))
    weights = [float(x) for x in (_SLIM3_PARAMS.get("weights") or [1.1085, 0.0886, 0.0521, 0.0397])]
    tau = max(0.05, float(_SLIM3_PARAMS.get("tau", 1.031)))
    strategy_name = str(_SLIM3_PARAMS.get("strategy") or "ModeB_P06_EV110_F25")
    qin_map = qin_odds or {}

    valid_runners = [
        r for r in runners
        if isinstance(r.get("market_q_i"), (int, float)) and float(r["market_q_i"]) > 0
    ]
    if len(valid_runners) < 2:
        return {
            "status": "SKIP_NO_VALUE",
            "strategy": strategy_name,
            "reason": "有效賠率馬匹不足，無法計算",
            "qin_odds": None,
            "top4": [],
            "combos": [],
        }

    q_vals = [float(r["market_q_i"]) for r in valid_runners]
    q_sum = sum(q_vals)
    q_norm = [q / q_sum for q in q_vals] if q_sum > 0 else q_vals

    r6_raw = [float((r.get("slim3_raw") or [0.5, 0.5, 0.0])[0]) for r in valid_runners]
    pf_raw = [float((r.get("slim3_raw") or [0.5, 0.5, 0.0])[1]) for r in valid_runners]
    uc_raw = [float((r.get("slim3_raw") or [0.5, 0.5, 0.0])[2]) for r in valid_runners]
    z1 = _zscore_list(r6_raw)
    z2 = _zscore_list(pf_raw)
    z3 = _zscore_list(uc_raw)

    logits = [
        (weights[0] * math.log(max(q_norm[i], 1e-6)) + weights[1] * z1[i] + weights[2] * z2[i] + weights[3] * z3[i]) / tau
        for i in range(len(valid_runners))
    ]
    p_model = _softmax(logits)

    k = min(top_k, len(valid_runners))
    cand_idx = sorted(range(len(valid_runners)), key=lambda i: -p_model[i])[:k]
    top4_saddles = [int(valid_runners[i]["saddle_no"]) for i in cand_idx]
    missing_blocked = race_missing_form_pct >= max_missing_pct
    snapshot_ts_hkt = _now_hk().isoformat(timespec="seconds")

    # 純觀測影子欄位：真實 QIN 全表去水隱含機率（不改變既有 BET/SKIP 決策與排序）
    expected_pairs = len(valid_runners) * (len(valid_runners) - 1) // 2
    valid_qin_pairs = {
        str(pk): float(ov)
        for pk, ov in qin_map.items()
        if isinstance(ov, (int, float)) and float(ov) > 1.0
    }
    p_qin_true_map: dict[str, float] = {}
    if expected_pairs >= 1 and len(valid_qin_pairs) >= max(3, int(expected_pairs * 0.90)):
        qin_inv_sum = sum(1.0 / ov for ov in valid_qin_pairs.values())
        if qin_inv_sum > 0:
            p_qin_true_map = {pk: (1.0 / ov) / qin_inv_sum for pk, ov in valid_qin_pairs.items()}

    combos: list[dict[str, Any]] = []
    for a in range(len(cand_idx)):
        i = cand_idx[a]
        for b in range(a + 1, len(cand_idx)):
            j = cand_idx[b]
            pm = _harville_qin_prob(p_model, i, j)
            pq = _harville_qin_prob(q_norm, i, j)
            ratio = (pm / pq) if pq > 1e-6 else 0.0
            pair_saddles = sorted([int(valid_runners[i]["saddle_no"]), int(valid_runners[j]["saddle_no"])])
            pkey = f"{pair_saddles[0]}-{pair_saddles[1]}"
            q_odd = qin_map.get(pkey)
            p_qin_true = p_qin_true_map.get(pkey)
            ev_true_qin = (pm / p_qin_true) if (p_qin_true is not None and p_qin_true > 1e-6) else None
            proxy_gap = (pq - p_qin_true) if p_qin_true is not None else None
            qualified = (not missing_blocked) and (pm >= min_p_model) and (ratio >= min_ev_ratio)
            combos.append({
                "pair": pair_saddles,
                "qin_odds": round(float(q_odd), 1) if isinstance(q_odd, (int, float)) else None,
                "p_model": round(pm, 4),
                "p_mkt": round(pq, 4),
                "ev_ratio": round(ratio, 4),
                "p_qin_true": round(p_qin_true, 4) if p_qin_true is not None else None,
                "ev_true_qin": round(ev_true_qin, 4) if ev_true_qin is not None else None,
                "proxy_gap": round(proxy_gap, 5) if proxy_gap is not None else None,
                "qualified": qualified,
                "is_pick": False,
            })

    combos.sort(key=lambda x: (-float(x["ev_ratio"]), -float(x["p_model"])))

    if missing_blocked:
        return {
            "status": "SKIP_MISSING_FORM",
            "strategy": strategy_name,
            "reason": "缺往績馬匹 ≥ 25%，自動跳過",
            "qin_odds": None,
            "p_qin_true": None,
            "ev_true_qin": None,
            "proxy_gap": None,
            "decision_source": "live_frozen",
            "snapshot_ts_hkt": snapshot_ts_hkt,
            "top4": top4_saddles,
            "combos": combos,
        }

    pick_combo = next((c for c in combos if c["qualified"]), None)
    if pick_combo is not None:
        pick_combo["is_pick"] = True
        ps = pick_combo["pair"]
        return {
            "status": "BET",
            "strategy": strategy_name,
            "pick": ps,
            "pair": f"#{ps[0]} × #{ps[1]}",
            "qin_odds": pick_combo["qin_odds"],
            "p_model": pick_combo["p_model"],
            "p_mkt": pick_combo["p_mkt"],
            "ev_ratio": pick_combo["ev_ratio"],
            "p_qin_true": pick_combo["p_qin_true"],
            "ev_true_qin": pick_combo["ev_true_qin"],
            "proxy_gap": pick_combo["proxy_gap"],
            "decision_source": "live_frozen",
            "snapshot_ts_hkt": snapshot_ts_hkt,
            "top4": top4_saddles,
            "combos": combos,
            "reason": "達標中冷連贏",
        }

    return {
        "status": "SKIP_NO_VALUE",
        "strategy": strategy_name,
        "reason": "無達標中冷連贏（需 P≥6% 且 EV≥1.10）",
        "qin_odds": None,
        "p_qin_true": None,
        "ev_true_qin": None,
        "proxy_gap": None,
        "decision_source": "live_frozen",
        "snapshot_ts_hkt": snapshot_ts_hkt,
        "top4": top4_saddles,
        "combos": combos,
    }

RACECARD_URL = "https://racing.hkjc.com/zh-hk/local/information/racecard"
ODDS_GRAPHQL_URL = "https://info.cld.hkjc.com/graphql/base/"
ODDS_GRAPHQL_GET_URL = "https://info.cld.hkjc.com/graphql/base-get/"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en-US;q=0.7,en;q=0.6",
    "Referer": "https://racing.hkjc.com/zh-hk/local/information/racecard",
}

GQL_HEADERS = {
    **DEFAULT_HEADERS,
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": "https://bet.hkjc.com",
    "Referer": "https://bet.hkjc.com/",
}

# HKJC bet.hkjc.com 官方白名單 GraphQL 查詢
PM_POOL_QUERY = (
    "query sp4e_racing_pmPool($date:String$venueCode:String$oddsTypes:[OddsType]$raceNo:Int)"
    "{raceMeetings(date:$date venueCode:$venueCode)"
    "{pmPools(oddsTypes:$oddsTypes raceNo:$raceNo)"
    "{id status sellStatus oddsType lastUpdateTime oddsLastUpdateTime guarantee minTicketCost "
    "name_en name_ch leg{number races}cWinSelections{composite name_ch name_en starters}"
    "oddsNodes{combString oddsValue hotFavourite oddsDropValue bankerOdds{combString oddsValue}}}}}"
)

HIGH_FREQ_BEFORE_SEC = 480.0   # T-8 分鐘
MED_FREQ_BEFORE_SEC = 3600.0   # T-60 分鐘
DELAY_SAFETY_CAP_SEC = 720.0   # 預定開跑後 +12 分鐘強制轉下一場
ALL_RACES_GRACE_SEC = 1800.0   # 最後一場預定開跑後 +30 分鐘標記完賽
LOOP_BUDGET_SEC = 52.0         # 單次 1 分鐘排程內高頻迴圈上限
HIGH_FREQ_INTERVAL_SEC = 8.0   # 臨場 8 秒輪詢間隔
MED_INTERVAL_SEC = 180.0       # 中頻 180 秒輪詢間隔
FAR_INTERVAL_SEC = 3600.0      # 遠距 60 分鐘輪詢間隔
JITTER_TOLERANCE_SEC = 15.0    # 排程抖動容差 15 秒

CLOSED_POOL_STATUSES = {
    "CLOSED", "INTERIM", "PAY", "FINAL", "RESULT", "RESULTS",
    "LOCKED", "ABANDONED", "CANCELLED",
}
CLOSED_SELL_STATUSES = {
    "CLOSED", "STOPSELL", "STOP_SELL", "STOPPED", "LOCKED",
    "INACTIVE", "COMPLETED", "NOTSELLING",
}

CLASS_12_SET = {"第一班", "第二班"}
NOVICE_GROUP_SET = {
    "新馬賽", "一級賽", "二級賽", "三級賽",
    "國際一級賽", "國際二級賽", "國際三級賽",
    "四歲馬經典賽事", "條件限制賽", "級際賽",
}

# P1b 門檻（與 analyzer / live_raceday_server 對齊）
EV_MIN_THRESHOLD = 0.0
EV_MAX_THRESHOLD = 0.60
EV_MIN_WIN_PROB = 0.08
EV_MAX_ODDS = 35.0
LONGSHOT_MIN_EV = 0.15
LONGSHOT_MAX_EV = 1.00
LONGSHOT_MIN_WIN_PROB = 0.08
LONGSHOT_MIN_ODDS = 6.0
LONGSHOT_MAX_ODDS = 35.0

logger = logging.getLogger("hkjc_cloud")
logger.setLevel(logging.INFO)

if not firebase_admin._apps:
    firebase_admin.initialize_app(options={"databaseURL": RTDB_URL})

options.set_global_options(region=REGION)


# ---------------------------------------------------------------------------
# 時間與工具函式
# ---------------------------------------------------------------------------
def _now_hk() -> datetime:
    return datetime.now(HK_TZ)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        v = float(str(raw).strip().replace(",", ""))
        return v if (math.isfinite(v) and v > 0) else None
    except ValueError:
        return None


def _parse_post_time_hk(rd_date: str, post_time_str: str) -> Optional[datetime]:
    raw = str(post_time_str or "").strip()
    if not rd_date or not raw:
        return None
    parts = raw.split(":")
    if len(parts) < 2:
        return None
    try:
        d = datetime.fromisoformat(rd_date[:10]).date()
        hh = int(parts[0])
        mm = int(parts[1][:2])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=HK_TZ)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 馬會排位與 GraphQL 抓取
# ---------------------------------------------------------------------------
def _detect_today_raceday(today_str: str) -> Optional[dict[str, Any]]:
    """讀取 HKJC racecard 輕量判斷香港時間今日是否有本地賽事（ST / HV）。"""
    with httpx.Client(headers=DEFAULT_HEADERS, timeout=12.0, follow_redirects=True) as client:
        resp = client.get(RACECARD_URL)
        resp.raise_for_status()
        html = resp.text

    m_date = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", html)
    if not m_date:
        return None
    y, mo, da = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
    detected_date = f"{y:04d}-{mo:02d}-{da:02d}"
    if detected_date != today_str:
        logger.info("非今日賽事：racecard=%s, today=%s", detected_date, today_str)
        return None

    m_venue = re.search(r"(跑馬地|沙田)", html)
    if not m_venue:
        return None
    venue_zh = m_venue.group(1)
    venue_code = "HV" if venue_zh == "跑馬地" else "ST"

    race_nos = sorted({int(x) for x in re.findall(r"RaceNo=(\d+)", html)})
    if not race_nos:
        race_nos = [1]

    return {
        "date": detected_date,
        "venue_code": venue_code,
        "venue_zh": venue_zh,
        "race_nos": race_nos,
        "total_races": len(race_nos),
    }


def _extract_post_time_from_html(html: str) -> str:
    # 例如：2026年12月16日 星期三 跑馬地 18:40
    m = re.search(r"(跑馬地|沙田)[^\n<]{0,30}?(\d{1,2}:\d{2})", html)
    if m:
        return m.group(2).zfill(5)
    m2 = re.search(r"\b(1[1-9]|2[0-3]):([0-5]\d)\b", html[:12000])
    if m2:
        return f"{m2.group(1)}:{m2.group(2)}"
    return ""


def _fetch_static_seed_from_pages(date_str: str) -> Optional[dict[str, Any]]:
    """嘗試從 GitHub Pages 讀取已計算好的當日靜態分析 JSON（含 Linear_F / ortho_score）。"""
    url = f"{PAGES_BASE_URL}/data/history/{date_str}.json"
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("races"):
                    return data
    except Exception as exc:
        logger.warning("GitHub Pages 靜態基線載入略過（%s）：%s", url, exc)
    return None


def _fetch_race_pm_pools(
    client: httpx.Client,
    date_str: str,
    venue_code: str,
    race_no: int,
    max_retries: int = 2,
) -> dict[str, Any]:
    """請求馬會 GraphQL pmPools，回傳解析結果與 HTTP 狀態碼。"""
    norm_date = date_str.replace("/", "-")
    pm_vars = {
        "date": norm_date,
        "venueCode": venue_code.upper(),
        "raceNo": int(race_no),
        "oddsTypes": ["WIN", "PLA", "QIN", "QPL"],
    }
    payload = {
        "operationName": "sp4e_racing_pmPool",
        "variables": pm_vars,
        "query": PM_POOL_QUERY,
    }

    pm_data: Optional[dict[str, Any]] = None
    http_status = 0
    last_err = ""

    for attempt in range(1, max_retries + 1):
        try:
            resp = client.post(ODDS_GRAPHQL_URL, json=payload)
            http_status = resp.status_code
            resp.raise_for_status()
            body = resp.json()
            if not body.get("errors"):
                pm_data = body
                break
            last_err = str(body.get("errors"))[:200]
        except Exception as exc:
            last_err = str(exc)
            if attempt < max_retries:
                time.sleep(0.35 * attempt)

    if pm_data is None:
        try:
            resp = client.get(
                ODDS_GRAPHQL_GET_URL,
                params={
                    "query": PM_POOL_QUERY,
                    "operationName": "sp4e_racing_pmPool",
                    "variables": json.dumps(pm_vars, separators=(",", ":")),
                },
            )
            http_status = resp.status_code
            resp.raise_for_status()
            body = resp.json()
            if not body.get("errors"):
                pm_data = body
        except Exception as exc:
            last_err = str(exc)

    if pm_data is None:
        return {
            "ok": False,
            "http_status": http_status,
            "error": last_err,
            "win_odds": {},
            "place_odds": {},
            "qin_odds": {},
            "win_odds_drop": {},
            "hot_favourites": [],
            "pool_status": "",
            "sell_status": "",
            "is_closed": False,
            "odds_updated_at": _now_iso(),
        }

    parsed = _parse_pm_pools_payload(pm_data)
    parsed["ok"] = True
    parsed["http_status"] = http_status
    return parsed


def _parse_pm_pools_payload(data: dict[str, Any]) -> dict[str, Any]:
    win_odds: dict[str, float] = {}
    place_odds: dict[str, float] = {}
    qin_odds: dict[str, float] = {}
    win_odds_drop: dict[str, float] = {}
    hot_favourites: set[int] = set()
    odds_updated_at: Optional[str] = None
    statuses: list[str] = []
    sell_statuses: list[str] = []
    win_status = ""
    win_sell_status = ""

    meetings = (data.get("data") or {}).get("raceMeetings") or []
    for meeting in meetings:
        for pool in meeting.get("pmPools") or []:
            otype = str(pool.get("oddsType") or "").upper()
            st = str(pool.get("status") or "").strip().upper()
            ss = str(pool.get("sellStatus") or "").strip().upper()
            if st:
                statuses.append(st)
            if ss:
                sell_statuses.append(ss)
            if otype == "WIN":
                win_status = st
                win_sell_status = ss
            ts = pool.get("oddsLastUpdateTime") or pool.get("lastUpdateTime")
            if ts and (odds_updated_at is None or str(ts) > odds_updated_at):
                odds_updated_at = str(ts)

            for node in pool.get("oddsNodes") or []:
                comb = str(node.get("combString") or "").strip()
                if not comb:
                    continue
                val = _parse_float(node.get("oddsValue"))
                if val is None:
                    continue
                if otype == "WIN" and comb.isdigit():
                    win_odds[str(int(comb))] = val
                    drop_v = node.get("oddsDropValue")
                    if drop_v is not None:
                        dv = _parse_float(drop_v)
                        if dv is not None:
                            win_odds_drop[str(int(comb))] = dv
                    if node.get("hotFavourite"):
                        hot_favourites.add(int(comb))
                elif otype == "PLA" and comb.isdigit():
                    place_odds[str(int(comb))] = val
                elif otype == "QIN":
                    parts = re.split(r"[,\-\s/]+", comb)
                    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                        a, b = int(parts[0]), int(parts[1])
                        if a > 0 and b > 0 and a != b:
                            x, y = (a, b) if a < b else (b, a)
                            qin_odds[f"{x}-{y}"] = val

    primary_status = win_status or (statuses[0] if statuses else "")
    primary_sell = win_sell_status or (sell_statuses[0] if sell_statuses else "")
    is_closed = (
        primary_status in CLOSED_POOL_STATUSES
        or primary_sell in CLOSED_SELL_STATUSES
        or (bool(statuses) and all(s in CLOSED_POOL_STATUSES for s in statuses))
        or (bool(sell_statuses) and all(s in CLOSED_SELL_STATUSES for s in sell_statuses))
    )

    return {
        "win_odds": win_odds,
        "place_odds": place_odds,
        "qin_odds": qin_odds,
        "win_odds_drop": win_odds_drop,
        "hot_favourites": sorted(hot_favourites),
        "odds_updated_at": odds_updated_at or _now_iso(),
        "pool_status": primary_status,
        "sell_status": primary_sell,
        "is_closed": is_closed,
    }


def _as_str_dict(obj: Any) -> dict[str, Any]:
    """相容 Firebase RTDB 將連續數字鍵（如 1..9）轉為 JSON list 的行為。"""
    if isinstance(obj, dict):
        return {str(k): v for k, v in obj.items() if isinstance(v, dict)}
    if isinstance(obj, list):
        return {str(idx): v for idx, v in enumerate(obj) if isinstance(v, dict)}
    return {}


# ---------------------------------------------------------------------------
# 記憶體快速重算（W / P / QIN / QPL）
# ---------------------------------------------------------------------------
def _recompute_race_live(race_static: dict[str, Any], pool: dict[str, Any]) -> dict[str, Any]:
    win_odds = pool.get("win_odds") or {}
    place_odds = pool.get("place_odds") or {}
    win_odds_drop = pool.get("win_odds_drop") or {}
    hot_set = set(pool.get("hot_favourites") or [])

    base_horses = _as_str_dict(race_static.get("horses"))
    # 若靜態基線無馬匹列表，以 GraphQL win_odds 馬號自動補齊
    saddle_keys = sorted(
        {str(k) for k in base_horses.keys()} | {str(k) for k in win_odds.keys()},
        key=lambda x: int(x) if x.isdigit() else 999,
    )

    runners: list[dict[str, Any]] = []
    for sk in saddle_keys:
        bh = base_horses.get(sk) or {}
        if bh.get("scratched"):
            continue
        sno = int(sk) if sk.isdigit() else 0
        w_odd = win_odds.get(sk)
        p_odd = place_odds.get(sk)
        runners.append({
            "saddle_no": sno,
            "horse_name": bh.get("horse_name", ""),
            "win_odds": w_odd,
            "place_odds": p_odd,
            "odds_drop": win_odds_drop.get(sk),
            "hot_favourite": sno in hot_set,
            "ortho_score": float(bh.get("ortho_score") or 0.0),
            "static_win_prob": bh.get("pre_race_win_prob"),
            "has_vet_red_90d": bool(bh.get("has_vet_red_90d", False)),
            "missing_form": bool(bh.get("missing_form", False)),
            "slim3_raw": bh.get("slim3_raw") or [0.5, 0.5, 0.0],
        })

    n = len(runners)
    valid_odds = [
        (i, float(r["win_odds"]))
        for i, r in enumerate(runners)
        if isinstance(r["win_odds"], (int, float)) and float(r["win_odds"]) > 1.0
    ]
    inv_sum = sum(1.0 / o for _, o in valid_odds)
    min_odds = min((o for _, o in valid_odds), default=None)

    for i, r in enumerate(runners):
        w_odd = r["win_odds"]
        odds_f = float(w_odd) if isinstance(w_odd, (int, float)) and float(w_odd) > 1.0 else None
        q_i = ((1.0 / odds_f) / inv_sum) if (odds_f is not None and inv_sum > 0) else None
        r["market_q_i"] = round(q_i, 5) if q_i is not None else None

        prob = r["static_win_prob"]
        if not isinstance(prob, (int, float)) or prob <= 0:
            prob = q_i
        r["pre_race_win_prob"] = round(float(prob), 5) if isinstance(prob, (int, float)) else None
        if isinstance(r["pre_race_win_prob"], (int, float)) and odds_f is not None:
            r["pre_race_ev"] = round(float(r["pre_race_win_prob"]) * odds_f - 1.0, 4)
        else:
            r["pre_race_ev"] = None

    top1_idx = max(range(n), key=lambda idx: float(runners[idx]["pre_race_win_prob"] or 0.0)) if n > 0 else -1
    top1_r = runners[top1_idx] if top1_idx >= 0 else None

    is_place_to_win = n <= 6
    w_recs: list[dict[str, Any]] = []
    p_recs: list[dict[str, Any]] = []

    if top1_r and isinstance(top1_r.get("win_odds"), (int, float)) and float(top1_r["win_odds"]) < 6.0:
        if is_place_to_win:
            w_recs.append({"saddle_no": top1_r["saddle_no"], "stake": 40, "note": "少馬只派2位・轉純獨贏"})
        else:
            w_recs.append({"saddle_no": top1_r["saddle_no"], "stake": 10, "note": "首選<6x 偏重位置配置"})
            p_recs.append({"saddle_no": top1_r["saddle_no"], "stake": 30, "note": "首選<6x 偏重位置配置"})

    # 精選正值博 Top-1
    pos_cands = sorted(
        [
            r for r in runners
            if r["saddle_no"] != (top1_r["saddle_no"] if top1_r else -1)
            and isinstance(r.get("pre_race_ev"), (int, float))
            and EV_MIN_THRESHOLD <= r["pre_race_ev"] <= EV_MAX_THRESHOLD
            and float(r.get("pre_race_win_prob") or 0.0) >= EV_MIN_WIN_PROB
            and isinstance(r.get("win_odds"), (int, float))
            and float(r["win_odds"]) <= EV_MAX_ODDS
        ],
        key=lambda x: float(x["pre_race_ev"]),
        reverse=True,
    )
    if pos_cands:
        pr = pos_cands[0]
        if is_place_to_win:
            w_recs.append({"saddle_no": pr["saddle_no"], "stake": 40, "note": "精選正值博 Top-1・轉純獨贏"})
        else:
            p_recs.append({"saddle_no": pr["saddle_no"], "stake": 40, "note": "精選正值博 Top-1・純位置 $40P"})

    # QIN（方案 6）& QPL（方案 4）
    race_cls = str(race_static.get("race_class") or "")
    surf = str(race_static.get("surface") or "")
    pair_scored: list[tuple[float, float, int]] = []
    for r in runners:
        q_val = r.get("market_q_i")
        if not isinstance(q_val, (int, float)) or q_val <= 0:
            continue
        score = 1.075 * math.log(q_val) + 0.03 * float(r["ortho_score"] or 0.0)
        pair_scored.append((score, float(r.get("win_odds") or 999.0), int(r["saddle_no"])))
    pair_scored.sort(key=lambda x: (-x[0], x[1], x[2]))

    qin_rec: dict[str, Any] = {"ready": False, "bettable": False, "stake": 0, "pair": ""}
    qpl_rec: dict[str, Any] = {"ready": False, "bettable": False, "stake": 0, "pair": ""}
    if len(pair_scored) >= 2 and min_odds is not None:
        saddles = sorted([pair_scored[0][2], pair_scored[1][2]])
        pair_label = f"#{saddles[0]} × #{saddles[1]}"
        chaos_skip = min_odds > 4.5
        qin_core = (
            race_cls in CLASS_12_SET
            or race_cls == "第五班"
            or (7 <= n <= 10)
            or race_cls in NOVICE_GROUP_SET
        )
        qin_bettable = (not chaos_skip) and qin_core
        qin_rec = {
            "ready": True,
            "bettable": qin_bettable,
            "stake": 10 if qin_bettable else 0,
            "pair": pair_label,
            "reason": "精選連贏單注" if qin_bettable else ("大熱 >4.5x 混戰觀望" if chaos_skip else "非核心班次・僅供觀察"),
        }

        is_c3_big_turf = race_cls == "第三班" and n >= 13 and ("草" in surf)
        qpl_bettable = (n >= 7) and (race_cls != "第四班") and (not is_c3_big_turf) and (not chaos_skip)
        qpl_rec = {
            "ready": True,
            "bettable": qpl_bettable,
            "stake": 10 if qpl_bettable else 0,
            "pair": pair_label,
            "reason": (
                "精選位置Q單注"
                if qpl_bettable
                else ("少馬場（<=6匹）不設位置Q" if n <= 6 else ("大熱 >4.5x 混戰觀望" if chaos_skip else "排除條件・僅供觀察"))
            ),
        }

    # 缺往績比例與模式 B（僅限連贏 QIN）
    if n > 0:
        missing_count = sum(1 for r in runners if r.get("missing_form"))
        race_missing_form_pct = round(missing_count / n, 4)
    else:
        race_missing_form_pct = float(race_static.get("race_missing_form_pct") or 0.0)
    missing_form_warning = race_missing_form_pct >= 0.25
    mode_b_rec = _compute_mode_b_qin(runners, race_missing_form_pct, pool.get("qin_odds") or {})

    # RTDB 精簡結構：以馬號作 key 方便前端 O(1) 合併
    odds_map = {str(r["saddle_no"]): r["win_odds"] for r in runners if r["win_odds"] is not None}
    place_map = {str(r["saddle_no"]): r["place_odds"] for r in runners if r["place_odds"] is not None}
    q_map = {str(r["saddle_no"]): r["market_q_i"] for r in runners if r["market_q_i"] is not None}
    ev_map = {str(r["saddle_no"]): r["pre_race_ev"] for r in runners if r["pre_race_ev"] is not None}

    return {
        "race_no": int(race_static["race_no"]),
        "post_time": race_static.get("post_time", ""),
        "pool_status": pool.get("pool_status", ""),
        "sell_status": pool.get("sell_status", ""),
        "is_closed": bool(pool.get("is_closed", False)),
        "odds_updated_at": pool.get("odds_updated_at", _now_iso()),
        "win_odds": odds_map,
        "place_odds": place_map,
        "market_q_i": q_map,
        "pre_race_ev": ev_map,
        "hot_favourites": pool.get("hot_favourites") or [],
        "race_missing_form_pct": race_missing_form_pct,
        "missing_form_warning": missing_form_warning,
        "mode_b": mode_b_rec,
        "live_recommendations": {
            "top_pick": (
                {
                    "saddle_no": top1_r["saddle_no"],
                    "horse_name": top1_r["horse_name"],
                    "win_odds": top1_r["win_odds"],
                    "pre_race_win_prob": top1_r["pre_race_win_prob"],
                    "market_q_i": top1_r["market_q_i"],
                    "pre_race_ev": top1_r["pre_race_ev"],
                }
                if top1_r
                else None
            ),
            "W": w_recs,
            "P": p_recs,
            "QIN": qin_rec,
            "QPL": qpl_rec,
        },
    }


# ---------------------------------------------------------------------------
# 靜態層執行核心
# ---------------------------------------------------------------------------
def _run_sync_raceday_static() -> dict[str, Any]:
    now_hk = _now_hk()
    today_str = now_hk.strftime("%Y-%m-%d")
    detected = _detect_today_raceday(today_str)
    if not detected:
        payload = {
            "date": today_str,
            "has_racing": False,
            "all_finished": True,
            "synced_at": _now_iso(),
        }
        db.reference("/static/today").set(payload)
        db.reference("/live/status").update({
            "poll_mode": "idle",
            "poll_interval_sec": FAR_INTERVAL_SEC,
            "all_finished": True,
            "active_race_no": None,
            "seconds_to_post": None,
            "delayed_sec": 0,
        })
        return {"has_racing": False, "date": today_str, "hkjc_http_status": 200, "static_written": True}

    venue_code = detected["venue_code"]
    race_nos = detected["race_nos"]
    seed = _fetch_static_seed_from_pages(today_str)
    seed_races = {int(r["race_no"]): r for r in (seed.get("races") or [])} if seed else {}

    races_static: dict[str, dict[str, Any]] = {}
    first_gql_status = 0

    with httpx.Client(headers=GQL_HEADERS, timeout=10.0, follow_redirects=True, http2=False) as gql_client:
        with httpx.Client(headers=DEFAULT_HEADERS, timeout=10.0, follow_redirects=True) as html_client:
            for rno in race_nos:
                sr = seed_races.get(rno) or {}
                post_time = str(sr.get("post_time") or "").strip()
                if not post_time:
                    try:
                        rc_url = f"{RACECARD_URL}?RaceDate={today_str.replace('-', '/')}&Racecourse={venue_code}&RaceNo={rno}"
                        rc_resp = html_client.get(rc_url)
                        if rc_resp.status_code == 200:
                            post_time = _extract_post_time_from_html(rc_resp.text)
                    except Exception as exc:
                        logger.warning("抓取第 %d 場開跑時間略過：%s", rno, exc)

                horses_dict: dict[str, dict[str, Any]] = {}
                going_cat = str(sr.get("going_category") or "fast")
                active_cnt = 0
                missing_cnt = 0
                for h in sr.get("horses") or []:
                    sno = h.get("saddle_no")
                    if sno is None:
                        continue
                    is_scr = bool(h.get("scratched", False))
                    is_miss = len(h.get("recent_runs") or []) == 0
                    if not is_scr:
                        active_cnt += 1
                        if is_miss:
                            missing_cnt += 1
                    horses_dict[str(int(sno))] = {
                        "saddle_no": int(sno),
                        "horse_name": h.get("horse_name", ""),
                        "ortho_score": float(h.get("ortho_score") or 0.0),
                        "pre_race_win_prob": h.get("pre_race_win_prob"),
                        "has_vet_red_90d": bool(h.get("has_vet_red_90d", False)),
                        "scratched": is_scr,
                        "missing_form": is_miss,
                        "slim3_raw": _extract_slim3_raw(h, going_cat),
                    }
                race_missing_pct = round(missing_cnt / active_cnt, 4) if active_cnt > 0 else 0.0

                # 驗證 HKJC GraphQL 連通性（只需記錄第一場或全部檢查）
                if first_gql_status == 0:
                    probe = _fetch_race_pm_pools(gql_client, today_str, venue_code, rno)
                    first_gql_status = int(probe.get("http_status") or 0)

                races_static[str(rno)] = {
                    "race_no": int(rno),
                    "post_time": post_time,
                    "race_class": str(sr.get("race_class") or ""),
                    "surface": str(sr.get("surface") or ""),
                    "is_finished": bool(sr.get("is_finished", False)),
                    "race_missing_form_pct": race_missing_pct,
                    "missing_form_warning": race_missing_pct >= 0.25,
                    "horses": horses_dict,
                }

    static_payload = {
        "date": today_str,
        "venue_code": venue_code,
        "venue_zh": detected["venue_zh"],
        "total_races": len(race_nos),
        "has_racing": True,
        "all_finished": False,
        "seed_source": "github-pages" if seed else "hkjc-racecard-only",
        "hkjc_graphql_status": first_gql_status,
        "synced_at": _now_iso(),
        "races": races_static,
    }
    db.reference("/static/today").set(static_payload)
    logger.info("已寫入 /static/today：%s %s 共 %d 場 (GraphQL HTTP %d)", today_str, venue_code, len(race_nos), first_gql_status)
    return {
        "has_racing": True,
        "date": today_str,
        "venue_code": venue_code,
        "venue_zh": detected["venue_zh"],
        "total_races": len(race_nos),
        "seed_source": static_payload["seed_source"],
        "hkjc_graphql_status": first_gql_status,
        "static_written": True,
    }


# ---------------------------------------------------------------------------
# 臨場高頻層執行核心
# ---------------------------------------------------------------------------
def _determine_active_race(static_data: dict[str, Any], closed_set: set[int], now_hk: datetime) -> dict[str, Any]:
    rd_date = str(static_data.get("date") or "")
    races_map = _as_str_dict(static_data.get("races"))
    sorted_races = sorted(races_map.values(), key=lambda r: int(r.get("race_no", 0)))

    next_race = None
    last_post_dt: Optional[datetime] = None

    for r in sorted_races:
        rno = int(r["race_no"])
        pdt = _parse_post_time_hk(rd_date, r.get("post_time", ""))
        if pdt is not None and (last_post_dt is None or pdt > last_post_dt):
            last_post_dt = pdt
        if rno in closed_set or r.get("is_finished"):
            continue
        if pdt is not None and (now_hk - pdt).total_seconds() > DELAY_SAFETY_CAP_SEC:
            closed_set.add(rno)
            continue
        next_race = (r, pdt)
        break

    if next_race is None:
        all_done = True
        if last_post_dt is not None and (now_hk - last_post_dt).total_seconds() < ALL_RACES_GRACE_SEC:
            # 仍有最後場次緩衝期
            all_done = len(closed_set) >= len(sorted_races)
        return {"active_race": None, "seconds_to_post": None, "delayed_sec": 0, "all_finished": all_done}

    # 安全上限：已超過最後一場預定開跑時間 + ALL_RACES_GRACE_SEC 時，強制標記全場完賽
    if last_post_dt is not None and (now_hk - last_post_dt).total_seconds() >= ALL_RACES_GRACE_SEC:
        return {"active_race": None, "seconds_to_post": None, "delayed_sec": 0, "all_finished": True}

    r_obj, pdt = next_race
    if pdt is None:
        return {"active_race": r_obj, "seconds_to_post": None, "delayed_sec": 0, "all_finished": False}

    diff_sec = (pdt - now_hk).total_seconds()
    delayed_sec = int(abs(diff_sec)) if diff_sec < 0 else 0
    return {
        "active_race": r_obj,
        "seconds_to_post": int(diff_sec),
        "delayed_sec": delayed_sec,
        "all_finished": False,
    }


def _poll_once_and_publish(
    client: httpx.Client,
    static_data: dict[str, Any],
    closed_set: set[int],
    poll_mode: str,
    prev_races_live: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    t0 = time.perf_counter()
    now_hk = _now_hk()
    date_str = str(static_data["date"])
    venue_code = str(static_data["venue_code"])
    races_static = _as_str_dict(static_data.get("races"))

    ctx = _determine_active_race(static_data, closed_set, now_hk)
    active_r = ctx["active_race"]

    races_live = dict(prev_races_live)
    active_pool_status = ""
    active_sell_status = ""
    last_http_status = 0

    if poll_mode == "high" and active_r is not None:
        target_nos = [int(active_r["race_no"])]
    else:
        # 低頻模式：更新當前與未來尚未封盤的前 3 場，節省請求數
        target_nos = [
            int(r["race_no"])
            for r in sorted(races_static.values(), key=lambda x: int(x["race_no"]))
            if int(r["race_no"]) not in closed_set and not r.get("is_finished")
        ][:3]

    for rno in target_nos:
        rs = races_static.get(str(rno))
        if not rs:
            continue
        prev_r = races_live.get(str(rno)) or {}
        if prev_r.get("is_closed") and isinstance(prev_r.get("mode_b"), dict) and prev_r["mode_b"].get("status"):
            closed_set.add(rno)
            continue
        pool = _fetch_race_pm_pools(client, date_str, venue_code, rno)
        last_http_status = int(pool.get("http_status") or last_http_status)
        if not pool.get("ok"):
            continue
        live_obj = _recompute_race_live(rs, pool)
        races_live[str(rno)] = live_obj
        if isinstance(live_obj.get("mode_b"), dict) and live_obj["mode_b"].get("status"):
            try:
                db.reference(f"/history/{date_str}/mode_b/{rno}").set(live_obj["mode_b"])
            except Exception as exc:
                logger.warning("寫入 /history/%s/mode_b/%d 略過：%s", date_str, rno, exc)
        if pool.get("is_closed"):
            closed_set.add(rno)
        if active_r is not None and rno == int(active_r["race_no"]):
            active_pool_status = str(pool.get("pool_status") or "")
            active_sell_status = str(pool.get("sell_status") or "")

    recalc_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    effective_mode = "idle" if ctx["all_finished"] else poll_mode
    effective_interval = (
        HIGH_FREQ_INTERVAL_SEC
        if effective_mode == "high"
        else MED_INTERVAL_SEC
        if effective_mode == "medium"
        else FAR_INTERVAL_SEC
    )
    status_payload = {
        "date": date_str,
        "venue_code": venue_code,
        "last_poll_at": _now_iso(),
        "last_recalc_ms": recalc_ms,
        "poll_mode": effective_mode,
        "poll_interval_sec": effective_interval,
        "active_race_no": int(active_r["race_no"]) if active_r else None,
        "post_time": active_r.get("post_time", "") if active_r else "",
        "seconds_to_post": ctx["seconds_to_post"],
        "delayed_sec": ctx["delayed_sec"],
        "pool_status": active_pool_status,
        "sell_status": active_sell_status,
        "hkjc_http_status": last_http_status,
        "closed_races": sorted(closed_set),
        "all_finished": bool(ctx["all_finished"]),
    }
    latest_payload = {
        "date": date_str,
        "venue_code": venue_code,
        "odds_updated_at": _now_iso(),
        "live_status": status_payload,
        "races": races_live,
    }

    db.reference("/live/latest").set(latest_payload)
    db.reference("/live/status").set(status_payload)
    return status_payload, races_live


# ---------------------------------------------------------------------------
# Firebase Cloud Functions（2nd Gen，香港區域 asia-east2）
# ---------------------------------------------------------------------------
@scheduler_fn.on_schedule(
    schedule="0 11 * * *",
    timezone="Asia/Hong_Kong",
    region=REGION,
    memory=options.MemoryOption.MB_256,
    timeout_sec=120,
)
def sync_raceday_static(event: scheduler_fn.ScheduledEvent) -> None:
    res = _run_sync_raceday_static()
    logger.info("sync_raceday_static 完成：%s", res)


@scheduler_fn.on_schedule(
    schedule="30 17 * * *",
    timezone="Asia/Hong_Kong",
    region=REGION,
    memory=options.MemoryOption.MB_256,
    timeout_sec=120,
)
def sync_raceday_static_pm(event: scheduler_fn.ScheduledEvent) -> None:
    res = _run_sync_raceday_static()
    logger.info("sync_raceday_static_pm 完成：%s", res)


@https_fn.on_request(
    region=REGION,
    memory=options.MemoryOption.MB_256,
    timeout_sec=120,
)
def sync_raceday_static_http(req: https_fn.Request) -> https_fn.Response:
    """手動觸發與香港 IP 連通性測試端點。"""
    try:
        res = _run_sync_raceday_static()
        return https_fn.Response(
            json.dumps(res, ensure_ascii=False),
            status=200,
            content_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        logger.exception("sync_raceday_static_http 失敗")
        return https_fn.Response(
            json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
            status=500,
            content_type="application/json; charset=utf-8",
        )


@scheduler_fn.on_schedule(
    schedule="* * * * *",
    timezone="Asia/Hong_Kong",
    region=REGION,
    memory=options.MemoryOption.MB_256,
    timeout_sec=60,
)
def poll_live_odds(event: scheduler_fn.ScheduledEvent) -> None:
    """每 1 分鐘排程；T-5 分鐘至封盤前於函式內每 8 秒高頻更新 RTDB。"""
    static_data = db.reference("/static/today").get()
    if not isinstance(static_data, dict):
        return
    today_str = _now_hk().strftime("%Y-%m-%d")
    if (
        not static_data.get("has_racing")
        or static_data.get("all_finished")
        or str(static_data.get("date") or "") != today_str
    ):
        # 確保非賽馬日或已完賽後，/live/status 不會卡死於 high/medium
        cur_mode = db.reference("/live/status/poll_mode").get()
        if cur_mode != "idle":
            db.reference("/live/status").update({
                "poll_mode": "idle",
                "poll_interval_sec": FAR_INTERVAL_SEC,
                "all_finished": True,
                "active_race_no": None,
                "seconds_to_post": None,
                "delayed_sec": 0,
            })
        return

    raw_live = db.reference("/live/latest").get()
    existing_live = raw_live if isinstance(raw_live, dict) else {}
    # 嚴格檢查日期：防止新賽馬日誤繼承上一賽馬日之 closed_races 與 prev_status
    is_same_live_day = str(existing_live.get("date") or "") == today_str
    prev_races_live = _as_str_dict(existing_live.get("races")) if is_same_live_day else {}
    raw_status = existing_live.get("live_status") if is_same_live_day else {}
    prev_status = raw_status if isinstance(raw_status, dict) else {}
    raw_closed = prev_status.get("closed_races")
    closed_set = {int(x) for x in (raw_closed if isinstance(raw_closed, list) else []) if str(x).isdigit()}

    ctx = _determine_active_race(static_data, closed_set, _now_hk())
    if ctx["all_finished"]:
        for rno_k, r_val in prev_races_live.items():
            if isinstance(r_val, dict) and isinstance(r_val.get("mode_b"), dict):
                try:
                    db.reference(f"/history/{today_str}/mode_b/{rno_k}").set(r_val["mode_b"])
                except Exception:
                    pass
        db.reference("/static/today/all_finished").set(True)
        db.reference("/live/status").update({
            "poll_mode": "idle",
            "poll_interval_sec": FAR_INTERVAL_SEC,
            "all_finished": True,
            "active_race_no": None,
            "seconds_to_post": None,
            "delayed_sec": 0,
        })
        return

    sec_to_post = ctx["seconds_to_post"]
    if sec_to_post is not None and sec_to_post <= HIGH_FREQ_BEFORE_SEC:
        target_mode = "high"
    elif sec_to_post is not None and sec_to_post <= MED_FREQ_BEFORE_SEC:
        target_mode = "medium"
    else:
        target_mode = "far"

    # 節流秒退：far / medium 且檔位未升級時，未達目標間隔（預留 15s 容差）直接結束
    tier_rank = {"far": 0, "low": 0, "medium": 1, "high": 2}
    prev_mode = str(prev_status.get("poll_mode") or "")
    if target_mode in ("far", "medium") and prev_mode in tier_rank and tier_rank[target_mode] <= tier_rank[prev_mode]:
        last_poll_raw = str(prev_status.get("last_poll_at") or "").strip()
        if last_poll_raw:
            try:
                last_poll_dt = datetime.fromisoformat(last_poll_raw.replace("Z", "+00:00"))
                elapsed_since = (datetime.now(timezone.utc) - last_poll_dt.astimezone(timezone.utc)).total_seconds()
                min_wait = (
                    (FAR_INTERVAL_SEC - JITTER_TOLERANCE_SEC)
                    if target_mode == "far"
                    else (MED_INTERVAL_SEC - JITTER_TOLERANCE_SEC)
                )
                if elapsed_since < min_wait:
                    return
            except ValueError:
                pass

    with httpx.Client(headers=GQL_HEADERS, timeout=8.0, follow_redirects=True, http2=False) as client:
        if target_mode != "high":
            status_payload, _ = _poll_once_and_publish(client, static_data, closed_set, target_mode, prev_races_live)
            if status_payload.get("all_finished"):
                db.reference("/static/today/all_finished").set(True)
                db.reference("/live/status").update({
                    "poll_mode": "idle",
                    "poll_interval_sec": FAR_INTERVAL_SEC,
                    "all_finished": True,
                    "active_race_no": None,
                })
            return

        # T-8 高頻模式：函式內執行約 52 秒，每 8 秒抓一次
        deadline = time.monotonic() + LOOP_BUDGET_SEC
        cur_races = prev_races_live
        while True:
            loop_t0 = time.monotonic()
            status_payload, cur_races = _poll_once_and_publish(client, static_data, closed_set, "high", cur_races)
            if status_payload.get("all_finished"):
                db.reference("/static/today/all_finished").set(True)
                db.reference("/live/status").update({
                    "poll_mode": "idle",
                    "poll_interval_sec": FAR_INTERVAL_SEC,
                    "all_finished": True,
                    "active_race_no": None,
                })
                break
            # 若當前場次已封盤且下一場不在 T-8，提前結束本輪迴圈
            next_sec = status_payload.get("seconds_to_post")
            if next_sec is not None and next_sec > HIGH_FREQ_BEFORE_SEC:
                break
            elapsed = time.monotonic() - loop_t0
            sleep_sec = max(0.5, HIGH_FREQ_INTERVAL_SEC - elapsed)
            if time.monotonic() + sleep_sec >= deadline:
                break
            time.sleep(sleep_sec)
