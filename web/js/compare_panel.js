/**
 * 2 至 4 匹馬並排深度對比面板（雷達圖、場地 × 步速 2×2 交叉表現圖表、試閘、快跳與近 6 仗）
 */

import { WEIGHT_DEFINITIONS } from "./ev_engine.js?v=20261211d";

const HORSE_COLORS = [
  { border: "#003366", bg: "rgba(0, 51, 102, 0.16)" },
  { border: "#B8860B", bg: "rgba(212, 175, 55, 0.22)" },
  { border: "#0055A5", bg: "rgba(0, 85, 165, 0.16)" },
  { border: "#15803D", bg: "rgba(21, 128, 61, 0.15)" },
];

const MATRIX_QUADRANTS = [
  { key: "fast_going_fast_pace", label: "快地 × 快步速" },
  { key: "fast_going_slow_pace", label: "快地 × 慢步速" },
  { key: "slow_going_fast_pace", label: "慢地 × 快步速" },
  { key: "slow_going_slow_pace", label: "慢地 × 慢步速" },
];

let radarChartInstance = null;
let matrixChartInstance = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtEv(ev) {
  if (ev === null || ev === undefined) return "--";
  const v = ev * 100;
  return `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
}

function destroyCharts() {
  if (radarChartInstance) {
    radarChartInstance.destroy();
    radarChartInstance = null;
  }
  if (matrixChartInstance) {
    matrixChartInstance.destroy();
    matrixChartInstance = null;
  }
}

export function renderComparePanel({
  sectionEl,
  selectedItems,
  matrixMetric,
  paceForecast = null,
  presetLabel = "實戰優選",
}) {
  if (!selectedItems || selectedItems.length < 2) {
    sectionEl.classList.add("hidden");
    destroyCharts();
    return;
  }

  sectionEl.classList.remove("hidden");
  document.getElementById("compareCountLabel").textContent = `${selectedItems.length} 匹・${presetLabel}`;

  // 1. 摘要對比卡
  const cardsEl = document.getElementById("compareSummaryCards");
  cardsEl.innerHTML = selectedItems
    .map((item, idx) => {
      const h = item.horse;
      const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
      const diff = h.rating?.diff_from_last_win;
      const diffStr =
        diff === null || diff === undefined
          ? "未開勝門"
          : `${diff > 0 ? "+" : ""}${diff}（贏馬 ${h.rating.last_win_rating}）`;
      const evCls = item.isLongshotValue
        ? "ev-high"
        : item.isPositiveEv
          ? "ev-pos"
          : "ev-neg";

      return `
        <div class="compare-horse-card" style="border-top-color:${color}">
          <div class="compare-card-head">
            <div>
              <strong>${h.saddle_no}號 ${esc(h.horse_name)}</strong>
              <div class="horse-sub-line">${esc(h.jockey)} / ${esc(h.trainer)}・${h.draw ?? "-"}檔 ${h.weight_lb ?? "-"}磅</div>
            </div>
            <span class="ev-value ${evCls}">${fmtEv(item.ev)}</span>
          </div>
          <div class="compare-kv">
            <div class="compare-kv-item">
              <span>現時評分 / 對比上次贏馬</span>
              <strong>${h.rating?.current ?? "--"} / ${diffStr}</strong>
            </div>
            <div class="compare-kv-item">
              <span>跑法 / 擅長場地</span>
              <strong>${esc(h.running_style?.label || "--")}・${esc(h.going_stats?.specialty_label || "--")}</strong>
            </div>
            <div class="compare-kv-item">
              <span>目前賠率 / 合理賠率</span>
              <strong>${item.effectiveOdds ? item.effectiveOdds.toFixed(1) : "--"} / ${item.fairOdds ? item.fairOdds.toFixed(1) : "--"}</strong>
            </div>
            <div class="compare-kv-item">
              <span>模型勝率 / 綜合評分</span>
              <strong>${item.winProb ? (item.winProb * 100).toFixed(1) + "%" : "--"} / ${item.composite.toFixed(1)}</strong>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  // 2. 圖表（雷達圖 + 2×2 場地×步速表現圖）
  renderCharts(selectedItems, matrixMetric);

  // 3. 2×2 精準數據矩陣表
  const matrixTable = document.getElementById("matrixCompareTable");
  const headCols = MATRIX_QUADRANTS.map((q) => `<th>${q.label}</th>`).join("");
  const bodyRows = selectedItems
    .map((item, idx) => {
      const h = item.horse;
      const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
      const m = h.going_pace_matrix || {};
      const cells = MATRIX_QUADRANTS.map((q) => {
        const c = m[q.key] || { runs: 0 };
        if (!c.runs) {
          return `<td><span style="color:#94a3b8;">無紀錄</span></td>`;
        }
        const tdStr =
          c.avg_time_diff_sec !== null && c.avg_time_diff_sec !== undefined
            ? `${c.avg_time_diff_sec >= 0 ? "+" : ""}${c.avg_time_diff_sec.toFixed(2)}s`
            : "--";
        return `
          <td>
            <div class="matrix-cell-main">均名 ${c.avg_rank ?? "--"} ｜ 負 ${c.avg_beaten_lengths ?? "--"} 位</div>
            <div class="matrix-cell-sub">${c.runs}仗・上名 ${c.top3_rate ?? 0}%・均時差 ${tdStr}</div>
          </td>
        `;
      }).join("");
      return `
        <tr>
          <td><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</td>
          ${cells}
        </tr>
      `;
    })
    .join("");

  matrixTable.innerHTML = `
    <thead>
      <tr>
        <th style="text-align:left;">馬匹</th>
        ${headCols}
      </tr>
    </thead>
    <tbody>${bodyRows}</tbody>
  `;

  // 3.3 騎練配搭、人馬合作戰績與休戰間隔明細
  const connEl = document.getElementById("connectionsCompareGrid");
  if (connEl) {
    connEl.innerHTML = selectedItems
      .map((item, idx) => {
        const h = item.horse;
        const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
        const conn = h.connections || {};
        const jh = conn.horse_jockey || {};
        const jt = conn.jockey_trainer || {};
        const upg = conn.jockey_upgrade || {};
        const rl = h.rail_layoff || {};

        const connBadges = [];
        if (jh.badge) {
          const jhCls = jh.has_won ? "badge-jh-win" : "badge-jh-synergy";
          connBadges.push(`<span class="sig-badge ${jhCls}" title="${esc(jh.tooltip || "")}" data-tooltip="${esc(jh.tooltip || "")}" tabindex="0" role="button">${esc(jh.badge)}</span>`);
        }
        if (upg.is_upgrade && upg.badge) {
          connBadges.push(`<span class="sig-badge badge-jockey-up" title="${esc(upg.tooltip || "")}" data-tooltip="${esc(upg.tooltip || "")}" tabindex="0" role="button">${esc(upg.badge)}</span>`);
        }
        if (jt.is_ace && jt.badge) {
          connBadges.push(`<span class="sig-badge badge-jt-ace" title="${esc(jt.tooltip || "")}" data-tooltip="${esc(jt.tooltip || "")}" tabindex="0" role="button">${esc(jt.badge)}</span>`);
        }
        if (rl.is_narrow_inner_draw && rl.rail_badge) {
          connBadges.push(`<span class="sig-badge badge-rail-draw" title="${esc(rl.rail_tooltip || "")}">${esc(rl.rail_badge)}</span>`);
        }
        if (rl.is_long_layoff_warn && rl.layoff_badge) {
          connBadges.push(`<span class="sig-badge badge-layoff" title="${esc(rl.layoff_tooltip || "")}">${esc(rl.layoff_badge)}</span>`);
        }

        const jhWinPct = jh.starts > 0 ? Number(jh.win_rate ?? ((jh.wins / jh.starts) * 100)).toFixed(1) : "0.0";
        const jhTop3Pct = jh.starts > 0 ? Number(jh.top3_rate ?? (((jh.top3 ?? jh.places ?? 0) / jh.starts) * 100)).toFixed(1) : "0.0";
        const jhRecordText =
          jh.starts > 0
            ? `${jh.starts} 仗：${jh.wins ?? 0} 冠 ${jh.seconds ?? 0} 亞 ${jh.thirds ?? 0} 季（勝率 ${jhWinPct}% / 上名 ${jhTop3Pct}%）`
            : "首次合作出賽";
        const jtRecordText =
          jt.starts > 0
            ? `${jt.starts} 仗：${jt.wins ?? 0} 冠 ${jt.seconds ?? 0} 亞 ${jt.thirds ?? 0} 季（勝率 ${Number(jt.win_rate || 0).toFixed(1)}% / 上名 ${Number(jt.top3_rate || 0).toFixed(1)}%）`
            : "近期樣本不足";
        const upgText = upg.is_upgrade
          ? `上仗 ${esc(upg.prev_jockey || "-")} → 今仗 ${esc(conn.jockey_clean || h.jockey || "-")}`
          : upg.prev_jockey
            ? `上仗 ${esc(upg.prev_jockey)} → 今仗 ${esc(conn.jockey_clean || h.jockey || "-")}`
            : "無上仗騎師對照";
        const layoffText =
          rl.days_off !== null && rl.days_off !== undefined
            ? `${rl.layoff_status}（期間試閘 ${rl.trials_since_last_run ?? 0} 次）`
            : rl.layoff_status || "無上仗日期紀錄";
        const railText = rl.is_narrow_inner_draw
          ? `草地 ${esc(rl.rail_code)} 窄欄排 ${h.draw} 檔（內檔佔優）`
          : rl.rail_code
            ? `${esc(rl.rail_code)} 跑道・排 ${h.draw ?? "-"} 檔`
            : `排 ${h.draw ?? "-"} 檔`;

        return `
          <div class="detail-col">
            <div class="detail-col-title">
              <span><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</span>
              <span class="horse-sub-line num">人馬／騎練加權：<strong>+${Number(conn.score_bonus || 0).toFixed(1)}</strong></span>
            </div>
            <div class="signal-tags-row" style="margin-bottom:8px;">
              ${connBadges.length > 0 ? connBadges.join("") : `<span class="horse-sub-line">無特別騎練或久休警示</span>`}
            </div>
            <div class="compare-kv">
              <div class="compare-kv-item">
                <span>人馬合作（${esc(conn.jockey_clean || h.jockey || "-")}）</span>
                <strong>${esc(jhRecordText)}</strong>
              </div>
              <div class="compare-kv-item">
                <span>騎師配搭變化</span>
                <strong>${upgText}</strong>
              </div>
              <div class="compare-kv-item compare-kv-full">
                <span>騎練組合（${esc(conn.jockey_clean || h.jockey || "-")} × ${esc(conn.trainer_clean || h.trainer || "-")}）</span>
                <strong>${esc(jtRecordText)}</strong>
              </div>
              <div class="compare-kv-item">
                <span>休戰間隔與試閘</span>
                <strong>${esc(layoffText)}</strong>
              </div>
              <div class="compare-kv-item">
                <span>跑道移欄 × 檔位</span>
                <strong>${railText}</strong>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // 3.4 臨場落飛賠率軌跡與資金異動（開售初賠 → 前次賠率 → 最新即時賠率）
  const liveOddsEl = document.getElementById("liveOddsCompareGrid");
  if (liveOddsEl) {
    liveOddsEl.innerHTML = selectedItems
      .map((item, idx) => {
        const h = item.horse;
        const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
        const mod = h.live_odds_module || h.live_sectional_module || {};
        const hist = h.odds_history || [];

        const openOdds = mod.opening_win_odds ?? (hist[0]?.win_odds ?? h.win_odds);
        const midOdds = mod.mid_win_odds ?? (hist.length >= 3 ? hist[Math.floor(hist.length / 2)].win_odds : openOdds);
        const curOdds = mod.latest_win_odds ?? h.win_odds;
        const dropPct = mod.odds_drop_pct;
        const dropText =
          typeof dropPct === "number" && dropPct > 0
            ? `<span class="ev-neg">▼ ${dropPct.toFixed(1)}%</span>`
            : typeof dropPct === "number" && dropPct < 0
              ? `<span style="color:#64748b;">▲ ${Math.abs(dropPct).toFixed(1)}%</span>`
              : `<span style="color:#64748b;">持平 (0.0%)</span>`;

        const ratioText =
          typeof mod.place_win_ratio === "number"
            ? `${(mod.place_win_ratio * 100).toFixed(1)}%${mod.has_place_money ? "（位置有飛）" : ""}`
            : "--";

        const multipoolText = mod.has_multipool
          ? `QIN ${((mod.qin_implied_prob || 0) * 100).toFixed(1)}%（前10熱 ${mod.qin_top10_count || 0}次）｜QPL ${((mod.qpl_implied_prob || 0) * 100).toFixed(1)}%（熱比 ${mod.qin_heat_ratio ?? "--"}x）`
          : "歷史賽日無即時 QIN/QPL（安全降級為獨贏／位置計算）";

        const sigBadges = (mod.market_signals || [])
          .map((ms) => {
            const cls =
              ms.kind === "smart_money"
                ? "badge-smart-money"
                : ms.kind === "qin_stealth"
                  ? "badge-qin-stealth"
                  : ms.kind === "steamer"
                    ? "badge-steamer"
                    : ms.kind === "mild_steamer"
                      ? "badge-mild-steamer"
                      : ms.kind === "drift"
                        ? "badge-late-drift"
                        : "badge-place-money";
            return `<span class="sig-badge ${cls}">${esc(ms.label)}</span>`;
          })
          .join("");

        const snapRows =
          hist.length > 0
            ? hist
                .slice(-6)
                .map((p, sIdx) => {
                  const rawTs = p.ts || "";
                  let timeLabel = sIdx === 0 ? "初賠快照" : `快照 #${sIdx + 1}`;
                  const mTm = rawTs.match(/T(\d{2}:\d{2})/);
                  if (mTm) timeLabel = mTm[1];
                  return `
                    <tr>
                      <td>${esc(timeLabel)}</td>
                      <td><strong class="num">${p.win_odds ?? "--"}</strong></td>
                      <td class="num">${p.place_odds ?? "--"}</td>
                    </tr>
                  `;
                })
                .join("")
            : `<tr><td colspan="3" style="color:#94a3b8;">暫無賠率變化快照</td></tr>`;

        return `
          <div class="detail-col">
            <div class="detail-col-title">
              <span><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</span>
              <span class="horse-sub-line num">臨場落飛分：<strong>${mod.module_score ?? 50}</strong></span>
            </div>
            <div class="signal-tags-row" style="margin-bottom:8px;">
              ${sigBadges || `<span class="horse-sub-line">賠率走勢平穩，暫無顯著落飛異動</span>`}
            </div>
            <div class="compare-kv" style="margin-bottom:8px;">
              <div class="compare-kv-item compare-kv-full">
                <span>賠率變化（初賠 → 中段 → 現賠）</span>
                <strong class="num">${openOdds ?? "--"} → ${midOdds ?? "--"} → ${curOdds ?? "--"} ${dropText}</strong>
              </div>
              <div class="compare-kv-item">
                <span>跌幅百分比 / 速率</span>
                <strong class="num">${typeof dropPct === "number" ? `${dropPct > 0 ? "-" : dropPct < 0 ? "+" : ""}${Math.abs(dropPct).toFixed(1)}%` : "--"}${typeof mod.drop_rate_per_min === "number" ? ` (${mod.drop_rate_per_min.toFixed(2)}%/分)` : ""}</strong>
              </div>
              <div class="compare-kv-item">
                <span>位置／獨贏賠率比</span>
                <strong class="num">${ratioText}</strong>
              </div>
              <div class="compare-kv-item compare-kv-full">
                <span>連贏（QIN）／位置Q（QPL）資金熱度</span>
                <strong class="num">${esc(multipoolText)}</strong>
              </div>
            </div>
            <div class="workout-group-label">臨場賠率快照軌跡（最近 6 筆）</div>
            <table class="mini-runs-table">
              <thead>
                <tr><th>快照時間</th><th>獨贏賠率</th><th>位置賠率</th></tr>
              </thead>
              <tbody>${snapRows}</tbody>
            </table>
          </div>
        `;
      })
      .join("");
  }

  // 3.5 配備變動歷史與同場步速形勢適應度評估
  const signalsEl = document.getElementById("signalsCompareGrid");
  if (signalsEl) {
    signalsEl.innerHTML = selectedItems
      .map((item, idx) => {
        const h = item.horse;
        const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
        const fit = h.pace_fit || {
          level: "neutral",
          rating_label: "步速均勢",
          reason: `本場預計${paceForecast?.projected_pace || "正常步速"}，此駒屬「${h.running_style?.label || "--"}」。`,
        };
        const gc = h.gear_changes || {};
        const cd = h.class_distance_changes || {};
        const inc = h.last_run_incident || {};
        const kick = h.closing_kick || {};
        const rs = h.running_sectional || {};
        const vp = h.vet_pedigree || {};

        const activeSignals = [];
        if (rs.badge) {
          activeSignals.push(`<span class="sig-badge ${rs.badge_kind === "surge" ? "badge-closing-kick" : "badge-early-burnout"}">${esc(rs.badge)}</span>`);
        }
        for (const vb of vp.badges || []) {
          activeSignals.push(`<span class="sig-badge ${vb.kind === "pedigree" ? "badge-pedigree-fit" : "badge-vet-warn"}">${esc(vb.label)}</span>`);
        }
        for (const ib of inc.badges || []) {
          const cls = ib.kind === "blocked" ? "badge-incident-blocked" : "badge-incident-wide";
          activeSignals.push(`<span class="sig-badge ${cls}">${esc(ib.label)}</span>`);
        }
        if (!rs.badge && kick.has_closing_kick && kick.badge) {
          activeSignals.push(`<span class="sig-badge badge-closing-kick">${esc(kick.badge)}</span>`);
        }
        if (cd.is_class_drop) {
          activeSignals.push(`<span class="sig-badge badge-class-drop">降班首戰（${esc(cd.class_change_detail || "")}）</span>`);
        }
        if (cd.distance_change_type === "step_up") {
          activeSignals.push(`<span class="sig-badge badge-dist-up">${esc(cd.distance_change_label)}</span>`);
        } else if (cd.distance_change_type === "step_down") {
          activeSignals.push(`<span class="sig-badge badge-dist-down">${esc(cd.distance_change_label)}</span>`);
        }
        for (const t of gc.tags || []) {
          const cls = t.kind === "remove" ? "badge-gear-rem" : "badge-gear-pos";
          activeSignals.push(`<span class="sig-badge ${cls}">${esc(t.label)}</span>`);
        }

        const gearHist = gc.history || [];
        const histRows =
          gearHist.length > 0
            ? gearHist
                .map(
                  (r) => `
                  <tr>
                    <td>${esc((r.date || "").slice(5))}</td>
                    <td>${r.distance_m ? `${r.distance_m}m` : "-"}</td>
                    <td><strong>${esc(r.gear || "無")}</strong></td>
                    <td>第 ${r.rank ?? "-"} 名</td>
                  </tr>
                `
                )
                .join("")
            : `<tr><td colspan="4" style="color:#94a3b8;">暫無歷史配備紀錄</td></tr>`;

        return `
          <div class="detail-col">
            <div class="detail-col-title">
              <span><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</span>
              <span class="pace-fit-badge fit-${esc(fit.level)}">${esc(fit.rating_label)}</span>
            </div>
            <div class="pace-fit-reason">${esc(fit.reason)}</div>
            ${rs.profile_label ? `<div class="pace-fit-reason"><strong>走位與末段結構：</strong>${esc(rs.tooltip || rs.profile_label)}</div>` : ""}
            ${vp.pedigree ? `<div class="pace-fit-reason"><strong>健康與血統：</strong>${esc(vp.health_summary || "")}｜父系 ${esc(vp.pedigree.sire || "-")} / 母系 ${esc(vp.pedigree.dam || "-")} / 外祖父 ${esc(vp.pedigree.damsire || "-")}</div>` : ""}
            ${inc.has_incident ? `<div class="pace-fit-reason"><strong>上仗事件：</strong>${esc(inc.summary_excerpt || inc.tooltip)}</div>` : ""}
            ${kick.has_closing_kick ? `<div class="pace-fit-reason"><strong>後段追勢：</strong>${esc(kick.detail)}</div>` : ""}
            <div class="workout-group-label">本場異動訊號</div>
            <div class="signal-tags-row">
              ${activeSignals.length > 0 ? activeSignals.join("") : `<span class="horse-sub-line">本場無明顯班次／途程／配備異動</span>`}
            </div>
            <div class="workout-group-label">配備變動歷史（本場：${esc(gc.current_gear || h.gear || "無")}）</div>
            <table class="mini-runs-table">
              <thead>
                <tr><th>日期</th><th>途程</th><th>配備</th><th>名次</th></tr>
              </thead>
              <tbody>${histRows}</tbody>
            </table>
          </div>
        `;
      })
      .join("");
  }

  // 4. 近期試閘與快跳並排紀錄
  const workoutsEl = document.getElementById("workoutsCompareGrid");
  workoutsEl.innerHTML = selectedItems
    .map((item, idx) => {
      const h = item.horse;
      const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
      const trials = h.barrier_trials || [];
      const gallops = h.fast_gallops || [];

      const trialsHtml =
        trials.length > 0
          ? trials
              .map(
                (t) => `
                <div class="workout-item">
                  <div class="workout-item-top">
                    <span>${esc(t.date)}・${esc(t.venue)}${esc(t.surface)} ${t.distance_m}米</span>
                    <span>${t.rank ? `第 ${t.rank} 名` : "完成"}${t.finish_time ? ` (${esc(t.finish_time)})` : ""}</span>
                  </div>
                  <div class="workout-comment">騎師：${esc(t.jockey || "-")}｜${esc(t.comment || "")}</div>
                </div>
              `
              )
              .join("")
          : `<div class="horse-sub-line">近期暫無試閘紀錄</div>`;

      const gallopsHtml =
        gallops.length > 0
          ? gallops
              .map((g) => {
                const isFast = typeof g.final_400m_sec === "number" && g.final_400m_sec <= 23.5;
                return `
                  <div class="workout-item">
                    <div class="workout-item-top">
                      <span>${esc(g.date)}・${esc(g.track)}</span>
                      <span class="${isFast ? "fast-split" : ""} num">${esc(g.section_times || "")}</span>
                    </div>
                    <div class="workout-comment">操練：${esc(g.rider || "助手")}｜${esc(g.comment || "")}</div>
                  </div>
                `;
              })
              .join("")
          : `<div class="horse-sub-line">近期暫無快跳紀錄</div>`;

      return `
        <div class="detail-col">
          <div class="detail-col-title">
            <span><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</span>
            <span class="horse-sub-line">試閘 ${trials.length} / 快跳 ${gallops.length}</span>
          </div>
          <div class="workout-group-label">近期試閘走勢</div>
          ${trialsHtml}
          <div class="workout-group-label">近期快跳紀錄</div>
          ${gallopsHtml}
        </div>
      `;
    })
    .join("");

  // 5. 近 6 仗詳細賽績
  const runsEl = document.getElementById("recentRunsCompareGrid");
  runsEl.innerHTML = selectedItems
    .map((item, idx) => {
      const h = item.horse;
      const color = HORSE_COLORS[idx % HORSE_COLORS.length].border;
      const runs = h.recent_runs || [];
      const rowsHtml =
        runs.length > 0
          ? runs
              .map((r) => {
                const posStr = (r.running_positions || []).join("-");
                const diffStr =
                  r.time_diff_sec !== null && r.time_diff_sec !== undefined
                    ? `${r.time_diff_sec >= 0 ? "+" : ""}${r.time_diff_sec.toFixed(2)}s`
                    : "--";
                const paceBadge =
                  r.pace_category === "fast_pace"
                    ? `<span class="pace-fast-tag">快</span>`
                    : r.pace_category === "slow_pace"
                      ? `<span class="pace-slow-tag">慢</span>`
                      : "-";
                return `
                  <tr>
                    <td>${esc((r.date || "").slice(5))}</td>
                    <td>${esc(r.venue)}${r.distance_m}</td>
                    <td>${esc(r.going)}</td>
                    <td><strong>${r.rank ?? "-"}</strong> (${r.beaten_lengths ?? "-"})</td>
                    <td>${esc(posStr || "-")}</td>
                    <td>${diffStr} ${paceBadge}</td>
                  </tr>
                `;
              })
              .join("")
          : `<tr><td colspan="6" style="color:#94a3b8;">無近 6 仗紀錄</td></tr>`;

      return `
        <div class="detail-col">
          <div class="detail-col-title">
            <span><span style="color:${color};">●</span> ${h.saddle_no}號 ${esc(h.horse_name)}</span>
            <span class="horse-sub-line">跑法：${esc(h.running_style?.label || "--")}</span>
          </div>
          <table class="mini-runs-table">
            <thead>
              <tr>
                <th>日期</th>
                <th>路程</th>
                <th>場地</th>
                <th>名次(馬位)</th>
                <th>走位</th>
                <th>對標準時間</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      `;
    })
    .join("");
}

function renderCharts(selectedItems, matrixMetric) {
  destroyCharts();
  if (typeof window.Chart === "undefined") return;

  // 雷達圖：6 大維度分數
  const radarCtx = document.getElementById("radarChart").getContext("2d");
  radarChartInstance = new window.Chart(radarCtx, {
    type: "radar",
    data: {
      labels: WEIGHT_DEFINITIONS.map((d) => d.label),
      datasets: selectedItems.map((item, idx) => {
        const c = HORSE_COLORS[idx % HORSE_COLORS.length];
        return {
          label: `${item.horse.saddle_no}號 ${item.horse.horse_name}`,
          data: WEIGHT_DEFINITIONS.map((d) => item.scores[d.key]),
          borderColor: c.border,
          backgroundColor: c.bg,
          borderWidth: 2,
          pointRadius: 3,
        };
      }),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      scales: {
        r: {
          min: 0,
          max: 100,
          grid: { color: "#E2E8F0" },
          angleLines: { color: "#CBD5E1" },
          ticks: { stepSize: 20, backdropColor: "transparent", color: "#64748B", font: { size: 11 } },
          pointLabels: { color: "#003366", font: { size: 11.5, weight: "600" } },
        },
      },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 12, font: { size: 12 } } },
      },
    },
  });

  // 2×2 場地 × 步速分組長條圖
  const isRank = matrixMetric === "avg_rank";
  document.getElementById("matrixChartTitle").textContent = isRank
    ? "場地 × 步速 2×2 表現對比（平均名次，越低越佳）"
    : "場地 × 步速 2×2 表現對比（平均負於頭馬距離／馬位，越低越佳）";

  const matrixCtx = document.getElementById("matrixChart").getContext("2d");
  matrixChartInstance = new window.Chart(matrixCtx, {
    type: "bar",
    data: {
      labels: MATRIX_QUADRANTS.map((q) => q.label),
      datasets: selectedItems.map((item, idx) => {
        const c = HORSE_COLORS[idx % HORSE_COLORS.length];
        const m = item.horse.going_pace_matrix || {};
        return {
          label: `${item.horse.saddle_no}號 ${item.horse.horse_name}`,
          data: MATRIX_QUADRANTS.map((q) => {
            const cell = m[q.key];
            if (!cell || !cell.runs) return null;
            return isRank ? cell.avg_rank : cell.avg_beaten_lengths;
          }),
          backgroundColor: c.border,
          borderRadius: 4,
          maxBarThickness: 28,
        };
      }),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      scales: {
        y: {
          beginAtZero: true,
          title: {
            display: true,
            text: isRank ? "平均名次（越低越佳）" : "平均負於頭馬馬位（越低越佳）",
            font: { size: 11.5 },
          },
        },
      },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 12, font: { size: 12 } } },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const v = ctx.raw;
              if (v === null || v === undefined) return `${ctx.dataset.label}：無出賽紀錄`;
              return isRank
                ? `${ctx.dataset.label}：平均第 ${v} 名`
                : `${ctx.dataset.label}：平均負 ${v} 馬位`;
            },
          },
        },
      },
    },
  });
}
