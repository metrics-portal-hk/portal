"""HKJC 寫檔前自我檢測與自動更正模組（Self-Healing Raceday Validator）＋ 3 層防錯配共用閘門。

職責：
1. 時間閘門（Time Guard）：防止抓取或標記「未來賽馬日」或「未過開跑時間 +3 分鐘」場次的賽果。
2. 頁面日期與馬場強校驗：忽略 <select>/<option>/<nav>/<footer> 雜訊，從賽果主內容解析真實日期與馬場。
3. 馬名／ID 交叉核對（Identity Check）：比對賽果頭三名與排位表同馬號之馬名（含空白與繁簡歸一）及 ID。
4. 寫檔前自動檢測與更正 4 類異常（A 未來誤完賽 / B 馬名錯配 / C 派彩與完賽數矛盾 / D 誤植舊終賠）。
"""

from __future__ import annotations

import copy
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

HK_TZ = timezone(timedelta(hours=8))

# 常見繁簡／異體馬名用字歸一表（僅用於馬名交叉核對比較，不改寫原顯示名）
_SIMPLIFIED_TO_TRAD = str.maketrans(
    "马龙飞胜宝乐风财发兴运金银威雄骏驹侠将领航幸钻万欢喜嘉华东亚进达号齐丰凯剑锋跃腾云电雷阳明亮耀彩红蓝绿黄白黑紫鸿鹏凤鹰狮虎豹狼熊鹿鹤燕雀声响气势劲圣贤杰英俊义礼忠诚爱恩荣富贵满顺宁康平稳高长远广深新双对联众群团战奋斗夺标冠军优秀绝极无敌灵机锐刚强壮健奔驰闯冲破开创启盛显赫扬传承继续恒实真正确定选择专业悦赏赞誉勋功绩成获赢裕硕春晓城都镇庄园林树叶竹松梅兰荷桃樱桂枫杨柳铁钢铜锡玛瑙珊瑚翡翠湾桥",
    "馬龍飛勝寶樂風財發興運金銀威雄駿駒俠將領航幸鑽萬歡喜嘉華東亞進達號齊豐凱劍鋒躍騰雲電雷陽明亮耀彩紅藍綠黃白黑紫鴻鵬鳳鷹獅虎豹狼熊鹿鶴燕雀聲響氣勢勁聖賢傑英俊義禮忠誠愛恩榮富貴滿順寧康平穩高長遠廣深新雙對聯眾群團戰奮鬥奪標冠軍優秀絕極無敵靈機銳剛強壯健奔馳闖衝破開創啟盛顯赫揚傳承繼續恆實真正確定選擇專業悅賞讚譽勳功績成獲贏裕碩春曉城都鎮莊園林樹葉竹松梅蘭荷桃櫻桂楓楊柳鐵鋼銅錫瑪瑙珊瑚翡翠灣橋",
)

_RE_BRAND_SUFFIX = re.compile(r"\s*\([A-Z0-9]+\)\s*$")
_RE_TITLE_DATE_VENUE = re.compile(
    r"賽事日期\s*[:：]?\s*(\d{1,2})/(\d{1,2})/(\d{4})(?:\s*(沙田|跑馬地))?"
)
_RE_SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_RE_ZH_DATE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


def normalize_horse_name(name: str) -> str:
    """移除尾端烙號、空白與標點，並作繁簡歸一，用於穩健比對馬名。"""
    s = _RE_BRAND_SUFFIX.sub("", str(name or "").strip())
    s = re.sub(r"[\s・·\-_.'’\"()（）]+", "", s)
    return s.translate(_SIMPLIFIED_TO_TRAD).upper()


def _extract_brand_code(horse: dict[str, Any]) -> str:
    b = str(horse.get("brand_no") or "").strip().upper()
    if b:
        return b
    hid = str(horse.get("horse_id") or "").strip().upper()
    if "_" in hid:
        tail = hid.split("_")[-1]
        if re.match(r"^[A-Z]\d{3}$", tail):
            return tail
    raw_name = str(horse.get("horse_name") or "")
    m = re.search(r"\(([A-Z]\d{3})\)", raw_name)
    return m.group(1).upper() if m else ""


def _parse_iso_date(raw: str) -> Optional[date]:
    try:
        return datetime.strptime(str(raw or "").strip()[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _parse_post_time_hk(race_date_iso: str, post_time_hkt: str) -> Optional[datetime]:
    d = _parse_iso_date(race_date_iso)
    if d is None or not post_time_hkt:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})", str(post_time_hkt))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=HK_TZ)


def is_race_eligible_for_results(
    race_date_iso: str,
    post_time_hkt: str = "",
    now_hkt: Optional[datetime] = None,
) -> tuple[bool, str]:
    """層級 1 時間閘門：僅當賽日 <= 今日 HKT 且（若有開跑時間）已過開跑後 3 分鐘才允許抓取／標記賽果。"""
    rdate = _parse_iso_date(race_date_iso)
    if rdate is None:
        return False, f"無效賽馬日期 {race_date_iso!r}"

    now_dt = now_hkt.astimezone(HK_TZ) if now_hkt else datetime.now(HK_TZ)
    today_hk = now_dt.date()

    if rdate > today_hk:
        return False, f"未來賽馬日 {rdate.isoformat()} > 今日 HKT {today_hk.isoformat()}"

    if rdate == today_hk and post_time_hkt:
        post_dt = _parse_post_time_hk(rdate.isoformat(), post_time_hkt)
        if post_dt is not None:
            cutoff = post_dt + timedelta(minutes=3)
            if now_dt < cutoff:
                return (
                    False,
                    f"尚未過開跑後 3 分鐘（開跑 {post_dt.strftime('%H:%M')} HKT，目前 {now_dt.strftime('%H:%M')} HKT）",
                )

    return True, ""


def extract_result_page_date_venue(html: str) -> tuple[Optional[str], Optional[str]]:
    """層級 2 強校驗：忽略 <select>/<option>/<nav>/<footer> 等外圍元件，擷取賽果主文實際日期與馬場。"""
    if not html:
        return None, None

    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["select", "option", "script", "style", "nav", "footer"]):
        tag.decompose()

    clean_text = soup.get_text(" ", strip=True)

    # 優先比對明確「賽事日期: DD/MM/YYYY 沙田/跑馬地」標題行
    m_title = _RE_TITLE_DATE_VENUE.search(clean_text)
    if m_title:
        dd, mm, yyyy = int(m_title.group(1)), int(m_title.group(2)), int(m_title.group(3))
        venue_zh = m_title.group(4) or ""
        try:
            iso_d = date(yyyy, mm, dd).isoformat()
        except ValueError:
            iso_d = None
        if not venue_zh:
            tail = clean_text[m_title.end() : m_title.end() + 30]
            if "沙田" in tail:
                venue_zh = "沙田"
            elif "跑馬地" in tail:
                venue_zh = "跑馬地"
        v_code = "ST" if venue_zh == "沙田" else ("HV" if venue_zh == "跑馬地" else None)
        if iso_d:
            return iso_d, v_code

    # 次優先：在排除下拉選單與導覽列後，尋找 DD/MM/YYYY 或 YYYY年M月D日
    m_slash = _RE_SLASH_DATE.search(clean_text)
    if m_slash:
        dd, mm, yyyy = int(m_slash.group(1)), int(m_slash.group(2)), int(m_slash.group(3))
        try:
            iso_d = date(yyyy, mm, dd).isoformat()
        except ValueError:
            iso_d = None
        if iso_d:
            ctx = clean_text[max(0, m_slash.start() - 15) : m_slash.end() + 35]
            v_code = "ST" if "沙田" in ctx else ("HV" if "跑馬地" in ctx else None)
            return iso_d, v_code

    m_zh = _RE_ZH_DATE.search(clean_text)
    if m_zh:
        yyyy, mm, dd = int(m_zh.group(1)), int(m_zh.group(2)), int(m_zh.group(3))
        try:
            iso_d = date(yyyy, mm, dd).isoformat()
        except ValueError:
            iso_d = None
        if iso_d:
            ctx = clean_text[max(0, m_zh.start() - 15) : m_zh.end() + 35]
            v_code = "ST" if "沙田" in ctx else ("HV" if "跑馬地" in ctx else None)
            return iso_d, v_code

    return None, None


def verify_result_horses_match(
    horses: list[dict[str, Any]],
    race_result: dict[str, Any],
) -> tuple[bool, list[str]]:
    """層級 3 馬名／ID 交叉核對：頭三名每匹皆須與排位表同 saddle_no 之馬名或 ID 吻合。"""
    if not horses:
        return False, ["排位表馬匹清單為空"]

    top3 = race_result.get("top3") or []
    if not top3:
        return False, ["賽果缺少頭三名名單"]

    by_sno: dict[int, dict[str, Any]] = {}
    for h in horses:
        sno = h.get("saddle_no")
        if sno is not None:
            by_sno[int(sno)] = h

    mismatches: list[str] = []
    for entry in top3:
        sno_raw = entry.get("saddle_no")
        if sno_raw is None:
            mismatches.append("頭三名缺少馬號")
            continue
        sno = int(sno_raw)
        card_h = by_sno.get(sno)
        if not card_h:
            mismatches.append(f"#{sno} ({entry.get('horse_name') or '?'}) 不存在於排位表")
            continue

        res_name_norm = normalize_horse_name(entry.get("horse_name") or "")
        card_name_norm = normalize_horse_name(card_h.get("horse_name") or "")
        name_ok = bool(res_name_norm and card_name_norm and res_name_norm == card_name_norm)

        res_brand = _extract_brand_code(entry)
        card_brand = _extract_brand_code(card_h)
        res_hid = str(entry.get("horse_id") or "").strip().upper()
        card_hid = str(card_h.get("horse_id") or "").strip().upper()
        id_ok = bool(
            (res_hid and card_hid and res_hid == card_hid)
            or (res_brand and card_brand and res_brand == card_brand)
        )

        if not (name_ok or id_ok):
            mismatches.append(
                f"#{sno} 賽果='{entry.get('horse_name')}' 與排位='{card_h.get('horse_name')}' 不符"
            )

    return len(mismatches) == 0, mismatches


def _clear_polluted_race_odds(race: dict[str, Any], removed_res_odds: dict[int, float]) -> int:
    """異常 D：清理因誤植賽果終賠而殘留於未開跑場次的 win_odds／odds_history／EV。"""
    cleared_count = 0
    odds_source = str(race.get("odds_source") or "").lower()
    for h in race.get("horses") or []:
        sno_raw = h.get("saddle_no")
        if sno_raw is None:
            continue
        sno = int(sno_raw)
        cur_w = h.get("win_odds")
        cur_p = h.get("place_odds")
        hist = h.get("odds_history") or []
        hist_has_valid_pla_or_ts = any(
            isinstance(x, dict) and (x.get("place_odds") is not None or bool(str(x.get("ts") or "").strip()))
            for x in hist
        )

        # 誤植特徵：目前 win_odds 來自誤植賽果終賠（或無地方賠率且來自 playwright/無時間戳單筆終賠）
        matched_removed = (
            sno in removed_res_odds
            and isinstance(cur_w, (int, float))
            and abs(float(cur_w) - float(removed_res_odds[sno])) < 1e-6
        )
        suspect_unbacked_win = (
            isinstance(cur_w, (int, float))
            and cur_p is None
            and not hist_has_valid_pla_or_ts
            and (matched_removed or odds_source in ("playwright", "", "results"))
        )

        if matched_removed or suspect_unbacked_win:
            h["win_odds"] = None
            h["place_odds"] = None
            h["odds_history"] = []
            h["hot_favourite"] = False
            h["odds_updated_at"] = None
            if isinstance(h.get("live_odds_module"), dict):
                h["live_odds_module"] = {
                    **h["live_odds_module"],
                    "opening_win_odds": None,
                    "mid_win_odds": None,
                    "latest_win_odds": None,
                    "odds_drop_pct": None,
                    "market_signals": [],
                    "live_module_score": 50.0,
                    "has_signal": False,
                }
            for k in ("fair_odds", "expected_value", "pre_race_fair_odds", "pre_race_ev", "live_fair_odds", "live_ev"):
                if k in h:
                    h[k] = None
            cleared_count += 1

    if cleared_count > 0:
        # 若整場所有有賠率馬匹均被清除，一併重置場次級錯誤賠率時間戳
        remaining_odds = [h.get("win_odds") for h in (race.get("horses") or []) if h.get("win_odds") is not None]
        if not remaining_odds:
            race["odds_updated_at"] = None
    return cleared_count


def validate_and_heal_raceday(
    raceday_data: dict[str, Any],
    now_hkt: Optional[datetime] = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """寫檔前自我檢測與自動更正 4 類異常，並輸出自檢摘要。"""
    rd = raceday_data.setdefault("raceday", {})
    rd_date = str(rd.get("date") or "")
    venue_code = str(rd.get("venue_code") or "")
    races = raceday_data.get("races") or []

    old_finished = rd.get("finished_races")
    healed_races: list[dict[str, Any]] = []
    warnings: list[str] = []

    for race in races:
        rno = int(race.get("race_no") or 0)
        post_str = str(race.get("post_time") or race.get("start_time") or "")
        horses = race.get("horses") or []

        has_race_res = bool(race.get("is_finished") or race.get("actual_result"))
        has_horse_res = any(h.get("actual_result") is not None for h in horses)
        has_any_res = has_race_res or has_horse_res

        eligible, elig_reason = is_race_eligible_for_results(rd_date, post_str, now_hkt=now_hkt)

        anomaly_reasons: list[str] = []
        if has_any_res and not eligible:
            anomaly_reasons.append(f"異常A(未開跑/未來場次誤標完賽: {elig_reason})")
        elif has_any_res:
            ar = race.get("actual_result") or {}
            if not ar or not (ar.get("top3") or []):
                anomaly_reasons.append("異常B(標記已完賽但缺少頭三名賽果)")
            else:
                ok_match, mismatches = verify_result_horses_match(horses, ar)
                if not ok_match:
                    anomaly_reasons.append(f"異常B(馬名/馬號錯配: {'; '.join(mismatches)})")

        if anomaly_reasons:
            removed_res_odds: dict[int, float] = {}
            for h in horses:
                har = h.get("actual_result")
                if isinstance(har, dict) and isinstance(har.get("win_odds"), (int, float)):
                    if h.get("saddle_no") is not None:
                        removed_res_odds[int(h["saddle_no"])] = float(har["win_odds"])
                h["actual_result"] = None

            ar_top3 = (race.get("actual_result") or {}).get("top3") or []
            for entry in ar_top3:
                if entry.get("saddle_no") is not None and isinstance(entry.get("win_odds"), (int, float)):
                    removed_res_odds.setdefault(int(entry["saddle_no"]), float(entry["win_odds"]))

            race["is_finished"] = False
            race["actual_result"] = None

            # 異常 D：清掉誤植自賽果頁的舊終賠
            cleared_odds_cnt = _clear_polluted_race_odds(race, removed_res_odds)
            if cleared_odds_cnt > 0:
                anomaly_reasons.append(f"異常D(清除誤植賠率 {cleared_odds_cnt} 駒)")

            healed_races.append({"race_no": rno, "reasons": anomaly_reasons, "cleared_odds": cleared_odds_cnt})
            continue

        # 異常 C：已通過上述檢查之完賽場次，核對獨贏派彩馬號與頭馬一致，並校驗位置Q（quinella_place）無跨池污染
        if race.get("is_finished") and race.get("actual_result"):
            ar = race["actual_result"]
            top3 = ar.get("top3") or []
            winner_snos = {
                int(x["saddle_no"])
                for x in top3
                if x.get("rank") == 1 and x.get("saddle_no") is not None
            }
            divs = ar.get("dividends") or {}
            win_divs = divs.get("win") or []
            if winner_snos and win_divs:
                valid_win_divs = [
                    wd for wd in win_divs
                    if wd.get("saddle_no") is None or int(wd["saddle_no"]) in winner_snos
                ]
                if len(valid_win_divs) != len(win_divs):
                    msg = f"異常C(R{rno} 獨贏派彩馬號與頭馬 {sorted(winner_snos)} 矛盾，已清除錯配派彩)"
                    warnings.append(msg)
                    divs["win"] = valid_win_divs

            qpl_divs = divs.get("quinella_place")
            if isinstance(qpl_divs, dict) and qpl_divs:
                allowed_snos = {
                    int(x["saddle_no"])
                    for x in top3
                    if x.get("saddle_no") is not None
                }
                for pd in divs.get("place") or []:
                    if pd.get("saddle_no") is not None:
                        allowed_snos.add(int(pd["saddle_no"]))
                for wd in divs.get("win") or []:
                    if wd.get("saddle_no") is not None:
                        allowed_snos.add(int(wd["saddle_no"]))

                qin_map: dict[str, float] = {}
                for qd in divs.get("quinella") or []:
                    nums = sorted(int(x) for x in re.findall(r"\d+", str(qd.get("combination") or "")))
                    if len(nums) == 2 and qd.get("payout_per_10") is not None:
                        qin_map[f"{nums[0]}-{nums[1]}"] = float(qd["payout_per_10"])

                is_dh = len(winner_snos) > 1 or len(top3) > 3 or any(x.get("is_dead_heat") for x in top3)
                bad_qpl_keys: list[str] = []
                for pair_key, pay_val in qpl_divs.items():
                    nums = [int(x) for x in re.findall(r"\d+", str(pair_key))]
                    try:
                        pay_num = float(pay_val)
                    except (TypeError, ValueError):
                        bad_qpl_keys.append(pair_key)
                        continue
                    if len(nums) != 2 or nums[0] == nums[1] or pay_num <= 0:
                        bad_qpl_keys.append(pair_key)
                        continue
                    norm_key = f"{min(nums)}-{max(nums)}"
                    if allowed_snos and (nums[0] not in allowed_snos or nums[1] not in allowed_snos):
                        bad_qpl_keys.append(pair_key)
                        continue
                    if norm_key in qin_map and not is_dh and pay_num >= qin_map[norm_key]:
                        bad_qpl_keys.append(pair_key)

                if bad_qpl_keys:
                    for bk in bad_qpl_keys:
                        qpl_divs.pop(bk, None)
                    msg = f"異常C(R{rno} 位置Q 派彩異常 {bad_qpl_keys}，已自動移除)"
                    warnings.append(msg)

    new_finished = sum(1 for r in races if r.get("is_finished"))
    if old_finished != new_finished:
        rd["finished_races"] = new_finished
        warnings.append(f"finished_races {old_finished} -> {new_finished}")
    else:
        rd["finished_races"] = new_finished

    tag = f"{rd_date or '?'}_{venue_code or '?'}"
    if healed_races or warnings:
        r_labels = ", ".join(f"R{item['race_no']}" for item in healed_races) or "none"
        summary = (
            f"[VALIDATOR] {tag}: healed {len(healed_races)} race(s) ({r_labels}), "
            f"finished_races {old_finished} -> {new_finished}"
        )
        if verbose:
            logger.warning(summary)
            for item in healed_races:
                logger.warning("  -> R%d 修正明細：%s", item["race_no"], "；".join(item["reasons"]))
            for w in warnings:
                logger.warning("  -> %s", w)
    else:
        summary = f"[VALIDATOR] {tag}: OK ({new_finished}/{len(races)} finished, 0 issues)"
        if verbose:
            logger.info(summary)

    return {
        "summary": summary,
        "healed_races": healed_races,
        "warnings": warnings,
        "old_finished": old_finished,
        "new_finished": new_finished,
        "cleared_odds_race_nos": [x["race_no"] for x in healed_races if x.get("cleared_odds", 0) > 0],
    }


def validate_and_heal_archive_doc(
    archive_doc: dict[str, Any],
    now_hkt: Optional[datetime] = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """對獨立 live_archive 壓縮歸檔文件進行同級賽果防錯配檢核與自癒。"""
    meta = archive_doc.get("meta") or {}
    rd_date = str(meta.get("date") or "")
    vcode = str(meta.get("venue_code") or "")
    races = archive_doc.get("races") or {}
    healed: list[int] = []

    for rno_key, r_obj in races.items():
        post_res = r_obj.get("post_race_result")
        if not post_res:
            continue
        rinfo = r_obj.get("race_info") or {}
        post_time = str(rinfo.get("scheduled_post_time_hkt") or "")
        eligible, elig_reason = is_race_eligible_for_results(rd_date, post_time, now_hkt=now_hkt)

        finish_order = post_res.get("finish_order") or []
        top3_view = [
            {"saddle_no": x.get("saddle_no"), "horse_name": x.get("horse_name"), "horse_id": x.get("horse_id"), "brand_no": x.get("brand_no")}
            for x in finish_order
            if isinstance(x.get("rank"), int) and x["rank"] <= 3
        ]
        card = r_obj.get("pre_race_card") or []
        matched, mismatches = verify_result_horses_match(card, {"top3": top3_view}) if card else (True, [])

        if not eligible or not matched:
            reason = elig_reason if not eligible else "; ".join(mismatches)
            logger.warning("[VALIDATOR][ARCHIVE] %s_%s R%s 清除異常賽後結果：%s", rd_date, vcode, rno_key, reason)
            r_obj["post_race_result"] = None
            healed.append(int(rno_key))

    if healed:
        archived_modes = meta.setdefault("archived_modes", {})
        reconciled_cnt = sum(1 for r in races.values() if r.get("post_race_result"))
        archived_modes["post_race_reconciled"] = (len(races) > 0 and reconciled_cnt == len(races))
        if verbose:
            logger.warning("[VALIDATOR][ARCHIVE] %s_%s: healed %d race(s) %s", rd_date, vcode, len(healed), healed)

    return {"healed_races": healed}
