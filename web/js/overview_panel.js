/**
 * 全日焦點（R0 總覽）渲染模組
 * - 自動彙整當前角色有權查看場次中之「模型首選」、「正值博（最高 EV 1 匹）」與「半冷高值博（最多 3 匹）」
 * - 嚴格把關權限：preview 只渲染第 1–2 場焦點；standard / preview 嚴禁顯示任何權重百分比
 * - 兼容正常馬會藍模式與 Excel 扮工模式（A..H 欄標與列號）
 */

import {
  DEFAULT_TEMPERATURE,
  WEIGHT_PRESETS,
  evaluateRace,
  getPresetByKey,
} from "./ev_engine.js?v=20261211a";
import {
  collectPrioritizedBadges,
  escapeHtml,
  renderOddsSparklineSvg,
} from "./table_view.js?v=20261211a";

function fmtPct(prob) {
  if (prob === null || prob === undefined) return "--";
  return `${(prob * 100).toFixed(1)}%`;
}

function fmtEv(ev) {
  if (ev === null || ev === undefined) return "--";
  const pct = ev * 100;
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

/**
 * 彙整當日所有合法授權場次之焦點馬匹清單
 */
export function buildR0FocusRows(
  dataset,
  {
    weights,
    temperature = DEFAULT_TEMPERATURE,
    useDynamicModule = false,
    maxAllowedRaceNo = Infinity,
  }
) {
  const allRaces = dataset?.races || [];
  const allowedRaces = allRaces.filter((r) => Number(r.race_no) <= maxAllowedRaceNo);
  const rows = [];

  for (const race of allowedRaces) {
    const goingCat = race.going_category || "fast";
    const evaluated = evaluateRace(race, weights, temperature, goingCat, useDynamicModule);
    const active = evaluated.filter((x) => !x.horse.scratched);
    if (active.length === 0) continue;

    const topModel = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0];
    const topPosEv = [...active]
      .filter((x) => x.isPositiveEv)
      .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))[0];
    const longshots = active
      .filter((x) => x.isLongshotValue)
      .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
      .slice(0, 3);

    const bySaddle = new Map();
    const registerPick = (item, strategyLabel, strategyCls, orderScore) => {
      if (!item) return;
      const sno = item.horse.saddle_no;
      if (!bySaddle.has(sno)) {
        bySaddle.set(sno, {
          race,
          item,
          strategies: [],
          orderScore: 0,
        });
      }
      const rec = bySaddle.get(sno);
      rec.strategies.push({ label: strategyLabel, cls: strategyCls });
      rec.orderScore = Math.max(rec.orderScore, orderScore);
    };

    registerPick(topPosEv, "正值博首選", "r0-strat-pos", 3);
    longshots.forEach((ls) => registerPick(ls, "半冷高值博", "r0-strat-ls", 2));
    registerPick(topModel, "模型首選", "r0-strat-model", 1);

    const raceRows = Array.from(bySaddle.values()).sort((a, b) => {
      if (b.orderScore !== a.orderScore) return b.orderScore - a.orderScore;
      return (b.item.ev ?? -999) - (a.item.ev ?? -999);
    });
    rows.push(...raceRows);
  }

  return {
    rows,
    allowedCount: allowedRaces.length,
    totalCount: allRaces.length,
  };
}

/**
 * 渲染全日焦點（R0 總覽）區塊
 */
export function renderR0Overview(
  sectionEl,
  {
    dataset,
    presetKey,
    useDynamicModule,
    temperature = DEFAULT_TEMPERATURE,
    caps,
    onSelectPreset,
    onToggleDynamic,
    onSelectHorse,
  }
) {
  if (!sectionEl || !dataset) return;
  const rd = dataset.raceday || {};
  const maxAllowed = caps?.maxAllowedRaceNo ?? Infinity;
  const canViewWeights = Boolean(caps?.canViewWeights);
  const activePreset = getPresetByKey(presetKey);

  const { rows, allowedCount, totalCount } = buildR0FocusRows(dataset, {
    weights: activePreset.weights,
    temperature,
    useDynamicModule,
    maxAllowedRaceNo: maxAllowed,
  });

  const posCount = rows.filter((r) => r.strategies.some((s) => s.cls === "r0-strat-pos")).length;
  const lsCount = rows.filter((r) => r.strategies.some((s) => s.cls === "r0-strat-ls")).length;
  const lockedCount = Math.max(0, totalCount - allowedCount);

  const presetButtonsHtml = WEIGHT_PRESETS.map((p) => {
    const active = p.key === activePreset.key ? "active" : "";
    return `<button type="button" class="seg-btn preset-btn ${active}" data-r0-preset="${p.key}">${escapeHtml(p.label)}</button>`;
  }).join("");

  const dynText = canViewWeights
    ? "臨場落飛模組（30% 動態）"
    : "臨場落飛模組（動態）";

  const rowsHtml =
    rows.length === 0
      ? `
      <tr>
        <td class="excel-row-num" aria-hidden="true">2</td>
        <td colspan="8" style="text-align:center; padding:24px; color:#64748b;">
          目前可檢視場次暫無焦點馬匹數據。
        </td>
      </tr>`
      : rows
          .map((rec, idx) => {
            const { race, item, strategies } = rec;
            const h = item.horse;
            const excelRow = idx + 2;
            const postStr = race.post_time || race.start_time || "--";
            const oddsVal = item.effectiveOdds;
            const winStr = oddsVal !== null ? Number(oddsVal).toFixed(oddsVal < 20 ? 1 : 0) : "--";
            const topSignals = collectPrioritizedBadges(h, item).slice(0, 1);
            const sigHtml =
              topSignals.length > 0
                ? `<span class="sig-badge ${topSignals[0].cls}" title="${escapeHtml(topSignals[0].detail || "")}">${escapeHtml(topSignals[0].text)}</span>`
                : `<span class="drawer-muted">--</span>`;

            const stratHtml = strategies
              .map((s) => `<span class="r0-strat-chip ${s.cls}">${escapeHtml(s.label)}</span>`)
              .join("");

            const evCls =
              item.isStrongValue || item.isLongshotValue
                ? "ev-high"
                : item.isPositiveEv
                  ? "ev-pos"
                  : item.ev !== null && item.ev < -0.15
                    ? "ev-neg"
                    : "ev-neutral";

            const stratPlain = strategies.map((s) => s.label).join(" / ");
            const sigPlain = topSignals[0]?.text || "--";

            return `
              <tr class="r0-row ${item.isPositiveEv ? "row-positive" : ""}" data-r0-race="${race.race_no}" data-r0-saddle="${h.saddle_no}" data-excel-row="${excelRow}" title="點擊跳轉第 ${race.race_no} 場並展開 ${escapeHtml(h.horse_name)} 明細抽屜">
                <td class="excel-row-num num" aria-hidden="true">${excelRow}</td>
                <td class="num" data-excel-col="A" data-excel-fx="R${race.race_no}">
                  <strong class="r0-race-pill">R${race.race_no}</strong>
                  <span class="r0-dist-sub">${race.distance_m}m</span>
                </td>
                <td class="num" data-excel-col="B" data-excel-fx="${escapeHtml(postStr)}">${escapeHtml(postStr)}</td>
                <td data-excel-col="C" data-excel-fx="${escapeHtml(stratPlain)}">
                  <div class="r0-strat-wrap">${stratHtml}</div>
                </td>
                <td data-excel-col="D" data-excel-fx="${escapeHtml(`${h.saddle_no}號 ${h.horse_name}`)}">
                  <div class="r0-horse-cell">
                    <span class="saddle-badge">${h.saddle_no}</span>
                    <strong>${escapeHtml(h.horse_name)}</strong>
                    <span class="horse-sub-line">${escapeHtml(h.jockey || "-")}</span>
                  </div>
                </td>
                <td class="num" data-excel-col="E" data-excel-fx="${winStr}">
                  <div class="odds-readonly-win">
                    <strong class="odds-win-val">${winStr}</strong>
                    ${renderOddsSparklineSvg(h, 44, 16)}
                  </div>
                </td>
                <td class="col-num num" data-excel-col="F" data-excel-fx="${fmtPct(item.winProb)}">
                  <strong>${fmtPct(item.winProb)}</strong>
                </td>
                <td class="col-num num" data-excel-col="G" data-excel-fx="${fmtEv(item.ev)}">
                  <span class="ev-value ${evCls}">${fmtEv(item.ev)}</span>
                </td>
                <td data-excel-col="H" data-excel-fx="${escapeHtml(sigPlain)}">${sigHtml}</td>
              </tr>
            `;
          })
          .join("");

  const lockBanner =
    lockedCount > 0
      ? `<div class="r0-lock-notice">🔒 訪客預覽模式僅顯示第 1–2 場焦點馬匹；第 3 場起（共 ${lockedCount} 場）已鎖定，請登入帳號查看完整全日焦點。</div>`
      : "";

  sectionEl.innerHTML = `
    <div class="r0-header">
      <div class="r0-title-wrap">
        <h2>全日焦點（R0 總覽）</h2>
        <span class="r0-meta num">${escapeHtml(rd.date || "")} ${escapeHtml(rd.venue_name || "")}・涵蓋 ${allowedCount} 場・共 ${rows.length} 匹焦點馬（正值博 ${posCount}／半冷 ${lsCount}）</span>
      </div>
      <div class="r0-controls">
        <div class="segmented preset-segmented" role="group" aria-label="R0 模型權重切換">
          ${presetButtonsHtml}
        </div>
        <button type="button" class="btn btn-dynamic-toggle ${useDynamicModule ? "active" : ""}" data-r0-dyn="1" aria-pressed="${useDynamicModule}">
          <span class="toggle-dot"></span>
          <span>${dynText}</span>
        </button>
      </div>
    </div>

    <div class="table-scroll">
      <table class="r0-table race-table" id="r0Table">
        <thead>
          <tr class="excel-col-letters" aria-hidden="true">
            <th class="excel-corner-cell">◢</th>
            <th>A</th>
            <th>B</th>
            <th>C</th>
            <th>D</th>
            <th>E</th>
            <th>F</th>
            <th>G</th>
            <th>H</th>
          </tr>
          <tr>
            <th class="excel-row-num-th" aria-hidden="true">1</th>
            <th>場次</th>
            <th>開跑</th>
            <th>策略分類</th>
            <th>馬號／馬名</th>
            <th>獨贏＋走勢</th>
            <th class="col-num">模型勝率</th>
            <th class="col-num">EV%</th>
            <th>最高優先度訊號</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    ${lockBanner}
  `;

  sectionEl.querySelectorAll("button[data-r0-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (typeof onSelectPreset === "function") {
        onSelectPreset(btn.dataset.r0Preset);
      }
    });
  });

  const dynBtn = sectionEl.querySelector("button[data-r0-dyn]");
  if (dynBtn) {
    dynBtn.addEventListener("click", () => {
      if (typeof onToggleDynamic === "function") {
        onToggleDynamic(!useDynamicModule);
      }
    });
  }

  sectionEl.querySelectorAll("tr.r0-row").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      const isStealth = document.body.classList.contains("excel-stealth");
      // 扮工模式下：點擊馬名或場次連結直接跳轉，單擊一般數值格保留儲存格選取，雙擊任一格亦可跳轉
      if (isStealth && !e.target.closest(".r0-race-pill, .r0-horse-cell")) return;
      const raceNo = Number(tr.dataset.r0Race);
      const saddleNo = Number(tr.dataset.r0Saddle);
      if (typeof onSelectHorse === "function") {
        onSelectHorse(raceNo, saddleNo);
      }
    });
    tr.addEventListener("dblclick", () => {
      if (!document.body.classList.contains("excel-stealth")) return;
      const raceNo = Number(tr.dataset.r0Race);
      const saddleNo = Number(tr.dataset.r0Saddle);
      if (typeof onSelectHorse === "function") {
        onSelectHorse(raceNo, saddleNo);
      }
    });
  });
}
