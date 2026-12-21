"""
Mode B (ModeB_P06_EV110_F25) computation, settlement & daily summary helper.

Shared by scraper/run.py so every raceday history JSON automatically persists:
  - race["race_missing_form_pct"], race["missing_form_warning"]
  - race["mode_b"] (preserved pre-close snapshot or computed from Slim3 params + settled)
  - dataset["mode_b_daily_summary"]
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Optional

PARAMS_PATH = Path(__file__).resolve().parent.parent / "functions" / "slim3_modeb_params.json"


def _load_params() -> dict[str, Any]:
    default_params = {
        "model_name": "Slim3_ModeB_QIN",
        "strategy": "ModeB_P06_EV110_F25",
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
        if PARAMS_PATH.exists():
            data = json.loads(PARAMS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("weights"), list) and len(data["weights"]) == 4:
                return data
    except Exception:
        pass
    return default_params


def _zscore(vals: list[float]) -> list[float]:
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
    return [(e / s) if s > 0 else (1.0 / len(vals)) for e in exps]


def _harville_qin(p: list[float], i: int, j: int) -> float:
    pi, pj = p[i], p[j]
    t1 = (pi * pj / (1.0 - pi)) if (1.0 - pi) > 1e-9 else 0.0
    t2 = (pj * pi / (1.0 - pj)) if (1.0 - pj) > 1e-9 else 0.0
    return t1 + t2


def _extract_slim3_raw(horse: dict[str, Any], going_cat: str = "fast") -> list[float]:
    runs = horse.get("recent_runs") or []
    mf = horse.get("model_features") or {}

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
    r6 = (sum(pcts) / len(pcts)) if pcts else (float(mf.get("form_score") or 50.0) / 100.0)

    pf_raw = horse.get("pace_fit")
    if isinstance(pf_raw, (int, float)):
        pf = float(pf_raw)
    elif isinstance(pf_raw, dict) and isinstance(pf_raw.get("score"), (int, float)):
        pf = float(pf_raw["score"])
    else:
        key = "pace_matrix_slow_going_score" if str(going_cat).lower() == "slow" else "pace_matrix_fast_going_score"
        pf = float(mf.get(key) or 50.0) / 100.0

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


def compute_race_mode_b(race: dict[str, Any], params: Optional[dict[str, Any]] = None) -> tuple[float, dict[str, Any]]:
    params = params or _load_params()
    th = params.get("thresholds") or {}
    min_p_model = float(th.get("min_p_model", 0.06))
    min_ev_ratio = float(th.get("min_ev_ratio", 1.10))
    max_missing_pct = float(th.get("max_missing_form_pct", 0.25))
    top_k = int(th.get("top_k", 4))
    weights = [float(x) for x in (params.get("weights") or [1.1085, 0.0886, 0.0521, 0.0397])]
    tau = max(0.05, float(params.get("tau", 1.031)))
    strategy_name = str(params.get("strategy") or "ModeB_P06_EV110_F25")

    horses = [h for h in (race.get("horses") or []) if not h.get("scratched")]
    if not horses:
        return 0.0, {
            "status": "SKIP_NO_VALUE",
            "strategy": strategy_name,
            "reason": "無有效出賽馬匹",
            "qin_odds": None,
            "top4": [],
            "combos": [],
        }

    miss_cnt = sum(1 for h in horses if len(h.get("recent_runs") or []) == 0)
    race_missing_pct = round(miss_cnt / len(horses), 4)

    valid = [
        h for h in horses
        if isinstance(h.get("win_odds"), (int, float)) and float(h["win_odds"]) > 1.0
    ]
    if len(valid) < 2:
        return race_missing_pct, {
            "status": "SKIP_NO_VALUE",
            "strategy": strategy_name,
            "reason": "有效賠率馬匹不足，無法計算",
            "qin_odds": None,
            "top4": [],
            "combos": [],
        }

    inv = [1.0 / float(h["win_odds"]) for h in valid]
    inv_sum = sum(inv)
    q_norm = [v / inv_sum for v in inv]

    going_cat = str(race.get("going_category") or "fast")
    raws = [_extract_slim3_raw(h, going_cat) for h in valid]
    z1 = _zscore([r[0] for r in raws])
    z2 = _zscore([r[1] for r in raws])
    z3 = _zscore([r[2] for r in raws])

    logits = [
        (weights[0] * math.log(max(q_norm[i], 1e-6)) + weights[1] * z1[i] + weights[2] * z2[i] + weights[3] * z3[i]) / tau
        for i in range(len(valid))
    ]
    p_model = _softmax(logits)

    k = min(top_k, len(valid))
    cand_idx = sorted(range(len(valid)), key=lambda i: -p_model[i])[:k]
    top4_saddles = [int(valid[i]["saddle_no"]) for i in cand_idx]
    missing_blocked = race_missing_pct >= max_missing_pct

    combos: list[dict[str, Any]] = []
    for a in range(len(cand_idx)):
        i = cand_idx[a]
        for b in range(a + 1, len(cand_idx)):
            j = cand_idx[b]
            pm = _harville_qin(p_model, i, j)
            pq = _harville_qin(q_norm, i, j)
            ratio = (pm / pq) if pq > 1e-6 else 0.0
            pair_saddles = sorted([int(valid[i]["saddle_no"]), int(valid[j]["saddle_no"])])
            qualified = (not missing_blocked) and (pm >= min_p_model) and (ratio >= min_ev_ratio)
            combos.append({
                "pair": pair_saddles,
                "qin_odds": None,
                "p_model": round(pm, 4),
                "p_mkt": round(pq, 4),
                "ev_ratio": round(ratio, 4),
                "qualified": qualified,
                "is_pick": False,
            })

    combos.sort(key=lambda x: (-float(x["ev_ratio"]), -float(x["p_model"])))

    if missing_blocked:
        return race_missing_pct, {
            "status": "SKIP_MISSING_FORM",
            "strategy": strategy_name,
            "reason": "缺往績馬匹 ≥ 25%，自動跳過",
            "qin_odds": None,
            "top4": top4_saddles,
            "combos": combos,
        }

    pick_combo = next((c for c in combos if c["qualified"]), None)
    if pick_combo is not None:
        pick_combo["is_pick"] = True
        ps = pick_combo["pair"]
        return race_missing_pct, {
            "status": "BET",
            "strategy": strategy_name,
            "pick": ps,
            "pair": f"#{ps[0]} × #{ps[1]}",
            "qin_odds": pick_combo["qin_odds"],
            "p_model": pick_combo["p_model"],
            "p_mkt": pick_combo["p_mkt"],
            "ev_ratio": pick_combo["ev_ratio"],
            "top4": top4_saddles,
            "combos": combos,
            "reason": "達標中冷連贏",
        }

    return race_missing_pct, {
        "status": "SKIP_NO_VALUE",
        "strategy": strategy_name,
        "reason": "無達標中冷連贏（需 P≥6% 且 EV≥1.10）",
        "qin_odds": None,
        "top4": top4_saddles,
        "combos": combos,
    }


def _extract_qin_payout(actual_result: dict[str, Any], pair_saddles: list[int]) -> float:
    if len(pair_saddles) < 2:
        return 0.0
    a, b = sorted([int(pair_saddles[0]), int(pair_saddles[1])])
    divs = actual_result.get("dividends") or {}
    qin = divs.get("quinella")
    if isinstance(qin, dict):
        if isinstance(qin.get("payout_per_10"), (int, float)):
            return float(qin["payout_per_10"])
        for k, v in qin.items():
            parts = [int(p.strip()) for p in str(k).replace(",", "-").split("-") if p.strip().isdigit()]
            if len(parts) == 2 and sorted(parts) == [a, b] and isinstance(v, (int, float)):
                return float(v)
    elif isinstance(qin, list):
        for item in qin:
            if not isinstance(item, dict):
                continue
            parts = [
                int(p.strip())
                for p in str(item.get("combination", "")).replace(",", "-").split("-")
                if p.strip().isdigit()
            ]
            val = item.get("payout_per_10")
            if len(parts) == 2 and sorted(parts) == [a, b] and isinstance(val, (int, float)):
                return float(val)
    return 0.0


def settle_mode_b(race: dict[str, Any], mb: dict[str, Any]) -> dict[str, Any]:
    out = dict(mb)
    is_bet = out.get("status") == "BET" and isinstance(out.get("pick"), list) and len(out["pick"]) >= 2
    stake = 10 if is_bet else 0

    ar = race.get("actual_result") or {}
    top3 = ar.get("top3") or []
    is_finished = bool(race.get("is_finished")) and len(top3) >= 2

    if not is_finished:
        out["settled"] = False
        out["stake"] = stake
        out["hit"] = False
        out["payout"] = 0.0
        out["net_pl"] = 0.0
        return out

    top2 = {int(x.get("saddle_no")) for x in top3[:2] if x.get("saddle_no") is not None}
    hit = bool(is_bet and len(top2) == 2 and set(int(x) for x in out["pick"][:2]) == top2)
    payout = round(_extract_qin_payout(ar, out["pick"]), 1) if hit else 0.0
    net_pl = round(payout - stake, 1)

    out["settled"] = True
    out["stake"] = stake
    out["hit"] = hit
    out["payout"] = payout
    out["net_pl"] = net_pl
    return out


def enrich_and_settle_mode_b(
    dataset: dict[str, Any],
    frozen_mode_b_by_race: Optional[dict[int, dict[str, Any]]] = None,
) -> dict[str, Any]:
    params = _load_params()
    frozen_map = frozen_mode_b_by_race or {}
    races = dataset.get("races") or []

    bet_races = 0
    skip_missing = 0
    skip_no_val = 0
    settled_bets = 0
    hits = 0
    total_stake = 0.0
    total_payout = 0.0

    for race in races:
        rno = int(race.get("race_no") or 0)
        frozen = frozen_map.get(rno)
        existing = race.get("mode_b") if isinstance(race.get("mode_b"), dict) else None
        calc_pct, calc_mb = compute_race_mode_b(race, params)

        if isinstance(frozen, dict) and frozen.get("status"):
            mb = dict(frozen)
            mb.setdefault("decision_source", "live_frozen")
        elif existing and existing.get("status"):
            mb = dict(existing)
            mb.setdefault("decision_source", "live_frozen" if mb.get("snapshot_ts_hkt") else "post_backfill")
        else:
            mb = calc_mb
            mb.setdefault("decision_source", "post_backfill")

        if not isinstance(race.get("race_missing_form_pct"), (int, float)):
            race["race_missing_form_pct"] = calc_pct
        race["missing_form_warning"] = bool(race["race_missing_form_pct"] >= 0.25)

        settled_mb = settle_mode_b(race, mb)
        race["mode_b"] = settled_mb

        st = settled_mb.get("status")
        if st == "BET":
            bet_races += 1
        elif st == "SKIP_MISSING_FORM":
            skip_missing += 1
        else:
            skip_no_val += 1

        if settled_mb.get("settled") and st == "BET":
            settled_bets += 1
            total_stake += float(settled_mb.get("stake") or 0)
            total_payout += float(settled_mb.get("payout") or 0)
            if settled_mb.get("hit"):
                hits += 1

    net_pl = round(total_payout - total_stake, 1)
    hit_rate = round((hits / settled_bets * 100.0), 2) if settled_bets > 0 else 0.0
    roi_pct = round((net_pl / total_stake * 100.0), 2) if total_stake > 0 else 0.0

    rd = dataset.get("raceday") or {}
    dataset["mode_b_daily_summary"] = {
        "date": rd.get("date") or "",
        "venue": rd.get("venue_code") or "",
        "total_races": len(races),
        "bet_races": bet_races,
        "skip_missing_form": skip_missing,
        "skip_no_value": skip_no_val,
        "settled_bets": settled_bets,
        "hits": hits,
        "hit_rate": hit_rate,
        "total_stake": round(total_stake, 1),
        "total_payout": round(total_payout, 1),
        "net_pl": net_pl,
        "roi_pct": roi_pct,
    }
    return dataset
