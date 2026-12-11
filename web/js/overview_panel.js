/**
 * 全場焦點（純事前基本面參考）渲染模組
 * - 嚴格鎖定「純事前 16 維 Linear_F 與 5 維正交共振」數值（pre_race_win_prob / pre_race_ev / ortho_score / p1b_staking）
 * - 完全不計入臨場落飛：單場切換 30% 臨場落飛開關或權重預設，絕不影響本頁任何數字與名單
 * - 嚴格權限把關：preview 僅渲染第 1–2 場；standard / preview 嚴禁顯示任何模型係數或權重百分比
 * - 兼容正常馬會藍模式與 Excel 扮工模式（A..H 欄標與列號）
 */

import {
  escapeHtml,
  collectPrioritizedBadges,
} from "./table_view.js?v=20261211i";
import { computeRaceQuinellaRef, isValidRaceResult } from "./quinella_ref.js?v=20261211i";

function stripInternalTag(str) {
  return String(str ?? "").replace(/P1b\s*/gi, "").trim();
}

function fmtPct(prob) {
  if (prob === null || prob === undefined) return "--";
  return `${(prob * 100).toFixed(1)}%`;
}

function fmtEv(ev) {
  if (ev === null || ev === undefined) return "--";
  const pct = ev * 100;
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

function shortClassLabel(clsStr, ratingBand = "") {
  const s = String(clsStr || "").trim();
  if (s && s !== "讓賽") {
    return s
      .replace(/^第([一二三四五])班$/, "$1班")
      .replace(/國際一級賽/g, "G1")
      .replace(/國際二級賽/g, "G2")
      .replace(/國際三級賽/g, "G3")
      .replace(/四歲馬經典賽事/g, "經典")
      .replace(/級際賽/g, "級際");
  }
  const b = String(ratingBand || "");
  if (b === "40-0") return "五班";
  if (b === "60-40") return "四班";
  if (b === "80-60") return "三班";
  if (b === "100-80") return "二班";
  return b || "班際";
}

function getPreRaceStats(horse) {
  const prob =
    typeof horse.pre_race_win_prob === "number"
      ? horse.pre_race_win_prob
      : typeof horse.ev_snapshot?.model_win_prob === "number"
        ? horse.ev_snapshot.model_win_prob
        : null;
  const odds = typeof horse.win_odds === "number" && horse.win_odds > 1.0 ? horse.win_odds : null;
  let ev = typeof horse.pre_race_ev === "number" ? horse.pre_race_ev : null;
  if (ev === null && prob !== null && odds !== null) {
    ev = prob * odds - 1.0;
  }
  return { prob, odds, ev };
}

/**
 * 彙整所有合法授權場次之純事前「全場焦點」資料（嚴格 0% 臨場落飛）
 */
export function buildPreRaceFocusData(dataset, { maxAllowedRaceNo = Infinity } = {}) {
  const allRaces = dataset?.races || [];
  const allowedRaces = allRaces.filter((r) => Number(r.race_no) <= maxAllowedRaceNo);
  const rows = [];

  let softPriorityRaceCount = 0;
  let minefieldAlertCount = 0;

  for (const race of allowedRaces) {
    const active = (race.horses || []).filter((h) => !h.scratched);
    if (active.length === 0) continue;

    const tags = race.race_tags || {};
    const softSpots = tags.soft_spots || [];
    const minefields = tags.minefields || [];
    const hasWinSoftSpot =
      typeof tags.has_win_soft_spot === "boolean"
        ? tags.has_win_soft_spot
        : softSpots.some((s) => ["high_class", "small_field", "awt_dirt", "solo_lead"].includes(s.code));

    if (hasWinSoftSpot) softPriorityRaceCount += 1;
    minefieldAlertCount += minefields.length;

    const bySaddle = new Map();
    for (const h of active) {
      const p1b = h.p1b_staking || {};
      const roles = p1b.roles || [];
      const riskFlags = h.risk_flags || [];
      const hasAlert = Boolean(h.has_vet_red_90d) || riskFlags.length > 0;
      if (hasAlert && h.has_vet_red_90d) {
        minefieldAlertCount += 1;
      }

      if (roles.length === 0) continue;

      const { prob, odds, ev } = getPreRaceStats(h);
      // 決定排序優先度：首選<6x (4) > 正交共振/半冷純位 (3) > 正值博 (2) > 高賠觀望 (1)
      let orderScore = 1;
      if (roles.includes("首選<6x")) orderScore = 4;
      else if (roles.includes("正交共振") || roles.includes("半冷純位") || roles.includes("半冷高值博")) orderScore = 3;
      else if (roles.includes("正值博")) orderScore = 2;

      bySaddle.set(h.saddle_no, {
        race,
        horse: h,
        prob,
        odds,
        ev,
        roles,
        p1b,
        softSpots,
        minefields,
        hasWinSoftSpot,
        hasChaosMinefield: minefields.some((m) => m.code === "c34_chaos"),
        isTop1Sub6: roles.includes("首選<6x"),
        hasHorseMinefield: riskFlags.length > 0 || Boolean(h.has_vet_red_90d),
        riskFlags,
        orderScore,
      });
    }

    const raceRows = Array.from(bySaddle.values()).sort((a, b) => {
      if (b.orderScore !== a.orderScore) return b.orderScore - a.orderScore;
      return (b.prob ?? -1) - (a.prob ?? -1);
    });
    rows.push(...raceRows);
  }

  return {
    rows,
    allowedCount: allowedRaces.length,
    totalCount: allRaces.length,
    softPriorityRaceCount,
    focusHorseCount: rows.filter((r) => (r.p1b?.total_stake || 0) > 0).length,
    minefieldAlertCount,
  };
}

function getRoleChipCls(role) {
  if (role === "首選<6x") return "focus-role-top1";
  if (role === "正交共振") return "focus-role-ortho";
  if (role === "半冷純位" || role === "半冷高值博") return "focus-role-ls";
  if (role === "正值博") return "focus-role-ev";
  return "focus-role-watch";
}

/**
 * 渲染純事前「全場焦點」區塊（完全不受單場臨場落飛切換影響）
 */
export function renderPreRaceFocusOverview(
  sectionEl,
  {
    dataset,
    focusFilter = "all",
    caps,
    onChangeFocusFilter,
    onSelectHorse,
  }
) {
  if (!sectionEl || !dataset) return;
  const rd = dataset.raceday || {};
  const maxAllowed = caps?.maxAllowedRaceNo ?? Infinity;
  const isPreview = Number.isFinite(maxAllowed);

  const data = buildPreRaceFocusData(dataset, { maxAllowedRaceNo: maxAllowed });
  const lockedCount = Math.max(0, data.totalCount - data.allowedCount);

  let filteredRows = data.rows;
  if (focusFilter === "soft_spot") {
    filteredRows = filteredRows.filter((r) => r.hasWinSoftSpot);
  } else if (focusFilter === "top1_sub6") {
    filteredRows = filteredRows.filter((r) => r.isTop1Sub6);
  } else if (focusFilter === "hide_minefield") {
    filteredRows = filteredRows.filter((r) => !r.hasHorseMinefield && !r.hasChaosMinefield);
  }

  const filterPills = [
    { key: "all", label: `全部焦點 (${data.rows.length})` },
    { key: "soft_spot", label: "僅看高勝算環境" },
    { key: "top1_sub6", label: "僅看首選 <6x" },
    { key: "hide_minefield", label: "隱藏地雷馬" },
  ];

  const pillsHtml = filterPills
    .map(
      (p) =>
        `<button type="button" class="pill focus-filter-pill ${focusFilter === p.key ? "active" : ""}" data-focus-filter="${p.key}">${escapeHtml(p.label)}</button>`
    )
    .join("");

  const seenQinRaces = new Set();

  const rowsHtml =
    filteredRows.length === 0
      ? `
      <tr>
        <td class="excel-row-num" aria-hidden="true">2</td>
        <td colspan="8" style="text-align:center; padding:24px; color:#64748b;">
          目前篩選條件下暫無符合事前焦點條件之馬匹。
        </td>
      </tr>`
      : filteredRows
          .map((rec, idx) => {
            const { race, horse: h, prob, odds, ev, roles, p1b, softSpots, minefields } = rec;
            const excelRow = idx + 2;
            const shortCls = shortClassLabel(race.race_class, race.rating_band);
            const postStr = race.post_time || race.start_time || "--";
            const oddsStr = odds !== null ? Number(odds).toFixed(odds < 20 ? 1 : 0) : "--";

            let focusQinHtml = "";
            if (!seenQinRaces.has(race.race_no)) {
              seenQinRaces.add(race.race_no);
              const qRef = computeRaceQuinellaRef(race);
              if (qRef && qRef.ready) {
                if (qRef.quinella.tier === "priority") {
                  const qplTag = qRef.qpl.isSmallFieldLe6 ? "連贏參考" : "連贏 / 位置Q 參考";
                  focusQinHtml = `<span class="focus-qin-chip qin-priority" title="前 2 單注連贏／位置Q參考（高勝算環境）">${qplTag}：${escapeHtml(qRef.pairShort)}</span>`;
                } else if (qRef.quinella.tier === "standard") {
                  const qplTag = qRef.qpl.isSmallFieldLe6 ? "連贏參考" : "連贏 / 位置Q 參考";
                  focusQinHtml = `<span class="focus-qin-chip qin-standard" title="前 2 單注連贏／位置Q參考（一般場次）">${qplTag}：${escapeHtml(qRef.pairShort)}</span>`;
                } else if (qRef.quinella.tier === "chaos") {
                  focusQinHtml = qRef.qpl.bettable
                    ? `<span class="focus-qin-chip qin-chaos" title="大熱 >4.5x 混戰局：連贏觀望 $0，位置Q仍可小注護盤">連贏觀望｜位置Q：${escapeHtml(qRef.pairShort)}</span>`
                    : `<span class="focus-qin-chip qin-chaos" title="大熱 >4.5x 混戰且少馬場，連贏／位置Q建議觀望">連贏 / 位置Q：觀望</span>`;
                }
              }
            }

            // 高勝算環境／地雷微標籤（事前可知，最多各顯示重點）
            const envTags = [
              ...softSpots.slice(0, 2).map((s) => `<span class="env-chip env-soft" title="${escapeHtml(stripInternalTag(s.detail || ""))}">${escapeHtml(s.label)}</span>`),
              ...minefields.slice(0, 2).map((m) => `<span class="env-chip env-mine" title="${escapeHtml(stripInternalTag(m.detail || ""))}">${escapeHtml(m.label)}</span>`),
            ];
            const envHtml = envTags.length > 0 ? `<div class="focus-tags-stack">${envTags.join("")}</div>` : `<span class="drawer-muted">常規結構</span>`;
            const envPlain = [...softSpots, ...minefields].map((x) => x.label).join(" / ") || "常規結構";

            // 事前策略定位標籤
            const stratHtml = roles
              .map((rLabel) => `<span class="focus-role-chip ${getRoleChipCls(rLabel)}">${escapeHtml(rLabel)}</span>`)
              .join("");
            const stratPlain = roles.join(" / ");

            // 純事前訊號（嚴格排除臨場落飛訊號，最多 2 個，優先納入 90 日紅燈／過熱警號）
            const preBadges = collectPrioritizedBadges(h, null, { preRaceOnly: true }).slice(0, 2);
            const sigHtml =
              preBadges.length > 0
                ? `<div class="focus-tags-stack">${preBadges
                    .map(
                      (b) =>
                        `<span class="sig-badge ${b.cls}" title="${escapeHtml(stripInternalTag(b.detail || ""))}">${escapeHtml(b.text)}</span>`
                    )
                    .join("")}</div>`
                : `<span class="drawer-muted">--</span>`;
            const sigPlain = preBadges.map((b) => b.text).join(" / ") || "--";

            const stakeLabel = stripInternalTag(p1b.label || "--");
            const isPlaceOnly15 = odds !== null && odds >= 15.0 && (p1b.place_stake || 0) > 0 && (p1b.win_stake || 0) === 0;
            const stakeCls =
              (p1b.total_stake || 0) === 0
                ? "stake-watch"
                : isPlaceOnly15
                  ? "stake-place-only"
                  : "stake-core";
            const cleanNote = stripInternalTag(p1b.note || "");
            const stakeNote = cleanNote ? `<span class="focus-sub-note">${escapeHtml(cleanNote)}</span>` : "";

            const actualRank = isValidRaceResult(race) ? h.actual_result?.rank : null;
            const actualTag =
              actualRank === 1
                ? `<span class="actual-rank-badge r1">冠軍</span>`
                : actualRank === 2
                  ? `<span class="actual-rank-badge r2">亞軍</span>`
                  : actualRank === 3
                    ? `<span class="actual-rank-badge r3">季軍</span>`
                    : "";

            const evCls = ev !== null ? (ev >= 0.15 ? "ev-high" : ev > 0 ? "ev-pos" : "ev-neutral") : "ev-neutral";

            return `
              <tr class="focus-row ${rec.isTop1Sub6 ? "row-strong-value" : (p1b.total_stake || 0) > 0 ? "row-positive" : ""}" data-focus-race="${race.race_no}" data-focus-saddle="${h.saddle_no}" data-excel-row="${excelRow}" title="點擊跳轉第 ${race.race_no} 場並展開 ${escapeHtml(h.horse_name)} 明細">
                <td class="excel-row-num num" aria-hidden="true">${excelRow}</td>
                <td class="num" data-excel-col="A" data-excel-fx="第${race.race_no}場 ${race.distance_m}m ${escapeHtml(shortCls)}">
                  <div class="focus-race-cell">
                    <strong class="focus-race-pill">第 ${race.race_no} 場</strong>
                    <span class="focus-race-sub">${race.distance_m}m ${escapeHtml(shortCls)}・${escapeHtml(postStr)}</span>
                    ${focusQinHtml}
                  </div>
                </td>
                <td class="col-mobile-hide" data-excel-col="B" data-excel-fx="${escapeHtml(envPlain)}">${envHtml}</td>
                <td data-excel-col="C" data-excel-fx="${escapeHtml(stratPlain)}">
                  <div class="focus-tags-stack">${stratHtml}</div>
                </td>
                <td data-excel-col="D" data-excel-fx="${escapeHtml(`${h.saddle_no}號 ${h.horse_name}`)}">
                  <div class="focus-horse-cell">
                    <span class="saddle-badge">${h.saddle_no}</span>
                    <div>
                      <div class="focus-horse-name"><strong>${escapeHtml(h.horse_name)}</strong> ${actualTag}</div>
                      <span class="horse-sub-line">${escapeHtml(h.jockey || "-")} / ${h.draw ?? "-"}檔</span>
                    </div>
                  </div>
                </td>
                <td class="col-num num" data-excel-col="E" data-excel-fx="${oddsStr}">
                  <strong class="odds-win-val">${oddsStr}</strong>
                </td>
                <td class="col-num num" data-excel-col="F" data-excel-fx="${fmtPct(prob)}">
                  <strong>${fmtPct(prob)}</strong>
                  <div class="focus-ev-sub ${evCls}">EV ${fmtEv(ev)}</div>
                </td>
                <td class="num" data-excel-col="G" data-excel-fx="${escapeHtml(stakeLabel)}">
                  <span class="p1b-stake-badge ${stakeCls}">${escapeHtml(stakeLabel)}</span>
                  ${stakeNote}
                </td>
                <td class="col-mobile-hide" data-excel-col="H" data-excel-fx="${escapeHtml(sigPlain)}">${sigHtml}</td>
              </tr>
            `;
          })
          .join("");

  const lockBanner =
    lockedCount > 0
      ? `<div class="focus-lock-notice">🔒 第 3 場起已鎖定（共 ${lockedCount} 場），請點擊右上角「切換／登入帳號」登入查看全日事前焦點。</div>`
      : "";

  sectionEl.innerHTML = `
    <div class="focus-banner">
      <span class="focus-banner-dot" aria-hidden="true"></span>
      <span><strong>事前基本面參考</strong>｜採用清洗後 16 維 Linear_F 與 5 維正交共振（不計入臨場落飛；單場切換臨場開關不影響本表數值）</span>
    </div>

    <div class="focus-summary-strip num">
      <div class="focus-stat-cell">
        <span class="focus-stat-label">今日有效場次</span>
        <strong class="focus-stat-val">${data.allowedCount} 場${isPreview ? " (頭2場)" : ""}</strong>
      </div>
      <div class="focus-stat-cell">
        <span class="focus-stat-label">高勝算環境場數</span>
        <strong class="focus-stat-val">${data.softPriorityRaceCount} 場</strong>
      </div>
      <div class="focus-stat-cell">
        <span class="focus-stat-label">事前焦點馬數</span>
        <strong class="focus-stat-val">${data.focusHorseCount} 匹</strong>
      </div>
      <div class="focus-stat-cell">
        <span class="focus-stat-label">地雷警號提示數</span>
        <strong class="focus-stat-val">${data.minefieldAlertCount} 項</strong>
      </div>
    </div>

    <div class="focus-toolbar">
      <div class="focus-title-meta">
        <h2>全場焦點</h2>
        <span class="focus-meta-sub num">${escapeHtml(rd.date || "")} ${escapeHtml(rd.venue_name || "")}・顯示 ${filteredRows.length} 筆事前焦點</span>
      </div>
      <div class="filter-pills focus-filter-pills" role="group" aria-label="全場焦點篩選">
        ${pillsHtml}
      </div>
    </div>

    <div class="table-scroll">
      <table class="focus-table race-table" id="focusTable">
        <thead>
          <tr class="excel-col-letters" aria-hidden="true">
            <th class="excel-corner-cell">◢</th>
            <th>A</th>
            <th class="col-mobile-hide">B</th>
            <th>C</th>
            <th>D</th>
            <th>E</th>
            <th>F</th>
            <th>G</th>
            <th class="col-mobile-hide">H</th>
          </tr>
          <tr>
            <th class="excel-row-num-th" aria-hidden="true">1</th>
            <th>場次與班次</th>
            <th class="col-mobile-hide col-focus-env">高勝算環境／地雷</th>
            <th>事前策略定位</th>
            <th>馬號與馬名</th>
            <th class="col-num">參考賠率</th>
            <th class="col-num">事前勝率</th>
            <th>建議注碼</th>
            <th class="col-mobile-hide">核心事前訊號</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    ${lockBanner}
  `;

  sectionEl.querySelectorAll("button[data-focus-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (typeof onChangeFocusFilter === "function") {
        onChangeFocusFilter(btn.dataset.focusFilter);
      }
    });
  });

  sectionEl.querySelectorAll("tr.focus-row").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      const isStealth = document.body.classList.contains("excel-stealth");
      if (isStealth && !e.target.closest(".focus-race-cell, .focus-horse-cell")) return;
      const raceNo = Number(tr.dataset.focusRace);
      const saddleNo = Number(tr.dataset.focusSaddle);
      if (typeof onSelectHorse === "function") {
        onSelectHorse(raceNo, saddleNo);
      }
    });
    tr.addEventListener("dblclick", () => {
      if (!document.body.classList.contains("excel-stealth")) return;
      const raceNo = Number(tr.dataset.focusRace);
      const saddleNo = Number(tr.dataset.focusSaddle);
      if (typeof onSelectHorse === "function") {
        onSelectHorse(raceNo, saddleNo);
      }
    });
  });
}
