/**
 * 主排位表與 KPI 渲染模組（含即時手動修改獨贏賠率、冷門值博高亮與對比勾選）
 */

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatPct(prob) {
  if (prob === null || prob === undefined) return "--";
  return `${(prob * 100).toFixed(1)}%`;
}

function formatEv(ev) {
  if (ev === null || ev === undefined) return "--";
  const pct = ev * 100;
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

function getStyleClass(code) {
  return {
    leader: "style-leader",
    stalker: "style-stalker",
    midfield: "style-midfield",
    closer: "style-closer",
  }[code] || "style-unknown";
}

function getGoingTagClass(label) {
  if (!label) return "going-bal";
  if (label.includes("快地")) return "going-fast";
  if (label.includes("變化地")) return "going-slow";
  return "going-bal";
}

function renderRatingCell(rating) {
  const cur = rating?.current ?? "--";
  const lastWin = rating?.last_win_rating;
  const diff = rating?.diff_from_last_win;

  let diffHtml = `<div class="horse-sub-line">上次贏馬：未開勝門</div>`;
  if (lastWin !== null && lastWin !== undefined && diff !== null && diff !== undefined) {
    const sign = diff > 0 ? "+" : "";
    const cls = diff < 0 ? "diff-good" : diff > 3 ? "diff-high" : "diff-flat";
    const hint = diff < 0 ? "減分有利" : diff === 0 ? "平上次贏馬" : "高於贏馬分";
    diffHtml = `<div class="horse-sub-line">贏馬 ${lastWin} <span class="rating-diff ${cls}">(${sign}${diff} ${hint})</span></div>`;
  }
  return `<div class="rating-main num">${cur}</div>${diffHtml}`;
}

function renderFormStrip(recentRuns) {
  if (!recentRuns || recentRuns.length === 0) {
    return `<span class="horse-sub-line">無近績</span>`;
  }
  const chips = recentRuns.slice(0, 6).map((r) => {
    const rk = r.rank ?? "-";
    const cls = rk === 1 ? "r1" : rk === 2 ? "r2" : rk === 3 ? "r3" : "";
    const title = `${r.date} ${r.venue}${r.distance_m}米 ${r.going} 第${rk}名（負${r.beaten_lengths ?? "-"}馬位）`;
    return `<span class="form-chip ${cls}" title="${escapeHtml(title)}">${rk}</span>`;
  });
  return `<div class="form-strip">${chips.join("")}</div>`;
}

function renderGoingCell(goingStats) {
  const label = goingStats?.specialty_label || "樣本不足";
  const f = goingStats?.fast || {};
  const s = goingStats?.slow || {};
  const fText = f.starts > 0 ? `快 ${f.top3_rate ?? 0}% (${f.starts})` : "快 -";
  const sText = s.starts > 0 ? `慢 ${s.top3_rate ?? 0}% (${s.starts})` : "慢 -";
  return `
    <span class="tag ${getGoingTagClass(label)}">${escapeHtml(label)}</span>
    <div class="going-sub num">${fText} / ${sText}</div>
  `;
}

/**
 * 渲染本場 4 張摘要 KPI 卡片
 */
export function renderKpis(container, evaluatedList) {
  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const posList = active.filter((x) => x.isPositiveEv);
  const strongList = active.filter((x) => x.isStrongValue);
  const longshots = active.filter((x) => x.isLongshotValue);

  const topModel = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0];
  const topEv = [...posList].sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))[0];

  container.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">參賽馬匹／精選正值博</div>
      <div class="kpi-value">${active.length} 匹 / ${posList.length} 匹</div>
      <div class="kpi-sub">EV &gt; 0%・勝率 ≥ 8%・賠率 ≤ 35（僅取前 2 高 EV）</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">實力值博／半冷高值博</div>
      <div class="kpi-value">${strongList.length} 匹 / ${longshots.length} 匹</div>
      <div class="kpi-sub">${
        strongList.length > 0
          ? `實力值博：${strongList.map((x) => `${x.horse.saddle_no}號 ${escapeHtml(x.horse.horse_name)}`).join("、")}`
          : longshots.length > 0
            ? `半冷值博：${longshots.map((x) => `${x.horse.saddle_no}號 ${escapeHtml(x.horse.horse_name)}`).join("、")}`
            : "暫無達門檻馬匹（勝率 ≥ 15% 或 EV ≥ 15%）"
      }</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">模型估算首選（τ=6.5）</div>
      <div class="kpi-value">${
        topModel ? `${topModel.horse.saddle_no}號 ${escapeHtml(topModel.horse.horse_name)}` : "--"
      }</div>
      <div class="kpi-sub">${
        topModel
          ? `模型勝率 ${formatPct(topModel.winProb)}・合理賠率 ${topModel.fairOdds?.toFixed(1) ?? "--"}`
          : "--"
      }</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">本場最高有效值博率</div>
      <div class="kpi-value">${
        topEv ? `${topEv.horse.saddle_no}號 ${escapeHtml(topEv.horse.horse_name)}` : "--"
      }</div>
      <div class="kpi-sub">${
        topEv
          ? `值博率 ${formatEv(topEv.ev)}・勝率 ${formatPct(topEv.winProb)}・賠率 ${topEv.effectiveOdds?.toFixed(1)}`
          : "本場無符合過濾門檻之正值博馬"
      }</div>
    </div>
  `;
}

/**
 * 渲染每場頂部「本場速覽」摘要列（預期步速與移欄重點、最多 2 匹焦點正值博、主要風險提示）
 */
export function renderQuickBrief(container, { race, raceday, evaluatedList }) {
  if (!container || !race) return;
  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const pf = race.pace_forecast || {};
  const railCode = (race.rail_code || "").toUpperCase();
  const isNarrow = race.surface === "草地" && (railCode === "C" || railCode === "C+3");
  const railNote = isNarrow
    ? `草地 ${railCode} 窄跑道（利 1–3 檔內檔）`
    : race.rail_config || raceday?.rail_config || race.surface || "草地";

  // 焦點正值博（最多 2 匹）
  const topValList = active
    .filter((x) => x.isPositiveEv)
    .sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))
    .slice(0, 2);

  const valueText =
    topValList.length > 0
      ? topValList
          .map(
            (x) =>
              `<strong>${x.horse.saddle_no}號 ${escapeHtml(x.horse.horse_name)}</strong>（賠率 ${x.effectiveOdds?.toFixed(1) ?? "--"}・勝率 ${formatPct(x.winProb)}・<span class="ev-pos">EV ${formatEv(x.ev)}</span>）`
          )
          .join("；")
      : `<span style="color:#64748b;">本場暫無符合門檻（勝率 ≥ 8% 且賠率 ≤ 35）之正值博馬，宜謹慎觀望</span>`;

  // 自動歸納主要風險提示
  const risks = [];
  const fav = active.find((x) => x.horse.hot_favourite) || [...active].sort((a, b) => (a.effectiveOdds ?? 999) - (b.effectiveOdds ?? 999))[0];
  if (fav && fav.ev !== null && fav.ev < -0.15) {
    risks.push(`大熱 ${fav.horse.saddle_no}號${fav.horse.horse_name} 偏熱（EV ${formatEv(fav.ev)}）`);
  }
  if (pf.pace_shape_code === "hot_pace") {
    risks.push(`前段多達 ${pf.leader_count || 3} 匹前領馬火併，慎防放頭馬末段乏力`);
  } else if (pf.pace_shape_code === "solo_lead") {
    risks.push(`單頭領放形勢，後追馬易受慢步速制約`);
  }
  const blockedHorses = active.filter((x) => (x.horse.last_run_incident?.badges || []).some((b) => b.kind === "blocked"));
  if (blockedHorses.length > 0) {
    const names = blockedHorses.slice(0, 2).map((x) => `${x.horse.saddle_no}號${x.horse.horse_name}`).join("、");
    risks.push(`暗湧留意：${names} 上仗受阻`);
  }
  const vetRiskHorses = active.filter((x) => x.horse.vet_pedigree?.has_vet_risk || x.horse.vet_pedigree?.is_roarer);
  if (vetRiskHorses.length > 0) {
    const names = vetRiskHorses.slice(0, 2).map((x) => `${x.horse.saddle_no}號${x.horse.horse_name}`).join("、");
    risks.push(`健康／喘鳴留意：${names}`);
  }
  const smartMoney = active.filter((x) =>
    (x.horse.live_odds_module?.market_signals || []).some((m) => m.kind === "smart_money" || m.kind === "qin_stealth")
  );
  if (smartMoney.length > 0) {
    const names = smartMoney.slice(0, 2).map((x) => `${x.horse.saddle_no}號${x.horse.horse_name}`).join("、");
    risks.unshift(`多彩池異動：${names}`);
  }
  const layoffs = active.filter((x) => x.horse.rail_layoff?.is_long_layoff_warn);
  if (layoffs.length > 0) {
    risks.push(`${layoffs.length} 匹久休復出（試閘偏少）`);
  }
  const lowSample = active.filter((x) => (x.horse.recent_runs || []).length === 0).length;
  if (lowSample >= 2) {
    risks.push(`${lowSample} 匹初出／無往績馬增變數`);
  }
  if (risks.length === 0) {
    risks.push("本場數據樣本完整、步速形勢平穩，無明顯極端風險");
  }

  container.innerHTML = `
    <div class="quick-brief-item">
      <span class="qb-label">形勢與移欄</span>
      <span class="qb-text"><strong>${escapeHtml(pf.projected_pace || "正常步速（均勢）")}</strong>・${escapeHtml(railNote)}・${escapeHtml(race.going || "好地")}</span>
    </div>
    <div class="quick-brief-item qb-focus">
      <span class="qb-label">焦點正值博</span>
      <span class="qb-text">${valueText}</span>
    </div>
    <div class="quick-brief-item qb-risk">
      <span class="qb-label">風險提示</span>
      <span class="qb-text">${escapeHtml(risks.slice(0, 2).join("；"))}</span>
    </div>
  `;
}

function renderSignalBadges(horse) {
  const badges = [];
  const clsDist = horse.class_distance_changes || {};
  const gearChg = horse.gear_changes || {};
  const liveMod = horse.live_odds_module || horse.live_sectional_module || {};
  const conn = horse.connections || {};
  const rl = horse.rail_layoff || {};
  const inc = horse.last_run_incident || {};
  const kick = horse.closing_kick || {};
  const rs = horse.running_sectional || {};
  const vp = horse.vet_pedigree || {};

  // 走位與末段衝刺結構標籤（末段強衝 / 搶放透支）
  if (rs.badge) {
    const rsCls = rs.badge_kind === "surge" ? "badge-closing-kick" : "badge-early-burnout";
    const tip = rs.tooltip || "";
    const tipAttrs = tip
      ? ` title="${escapeHtml(tip)}" data-tooltip="${escapeHtml(tip)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge ${rsCls}"${tipAttrs}>${escapeHtml(rs.badge)}</span>`);
  } else if (kick.has_closing_kick && kick.badge) {
    const tip = kick.tooltip || "";
    const tipAttrs = tip
      ? ` title="${escapeHtml(tip)}" data-tooltip="${escapeHtml(tip)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge badge-closing-kick"${tipAttrs}>${escapeHtml(kick.badge)}</span>`);
  }

  // 健康紀錄／喘鳴症與血統適應性標籤
  for (const vb of vp.badges || []) {
    const vCls =
      vb.kind === "roarer" || vb.kind === "vet"
        ? "badge-vet-warn"
        : "badge-pedigree-fit";
    const tip = vp.tooltip || "";
    const tipAttrs = tip
      ? ` title="${escapeHtml(tip)}" data-tooltip="${escapeHtml(tip)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge ${vCls}"${tipAttrs}>${escapeHtml(vb.label)}</span>`);
  }

  // 上仗競賽事件受阻／走外疊提示
  for (const ib of inc.badges || []) {
    const cls = ib.kind === "blocked" ? "badge-incident-blocked" : "badge-incident-wide";
    const tip = inc.tooltip || "";
    const tipAttrs = tip
      ? ` title="${escapeHtml(tip)}" data-tooltip="${escapeHtml(tip)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge ${cls}"${tipAttrs}>${escapeHtml(ib.label)}</span>`);
  }

  // 人馬合作（人馬曾勝 / 人馬合拍）與強配升級徽章
  if (conn.horse_jockey?.badge) {
    const jhCls = conn.horse_jockey.has_won ? "badge-jh-win" : "badge-jh-synergy";
    const tipText = conn.horse_jockey.tooltip || "";
    const tipAttrs = tipText
      ? ` title="${escapeHtml(tipText)}" data-tooltip="${escapeHtml(tipText)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge ${jhCls}"${tipAttrs}>${escapeHtml(conn.horse_jockey.badge)}</span>`);
  }
  if (conn.jockey_upgrade?.is_upgrade && conn.jockey_upgrade?.badge) {
    const tipText = conn.jockey_upgrade.tooltip || "";
    const tipAttrs = tipText
      ? ` title="${escapeHtml(tipText)}" data-tooltip="${escapeHtml(tipText)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge badge-jockey-up"${tipAttrs}>${escapeHtml(conn.jockey_upgrade.badge)}</span>`);
  }

  // 跑道窄欄利內檔與久休復出提示
  if (rl.is_narrow_inner_draw && rl.rail_badge) {
    const tip = rl.rail_tooltip ? ` title="${escapeHtml(rl.rail_tooltip)}"` : "";
    badges.push(`<span class="sig-badge badge-rail-draw"${tip}>${escapeHtml(rl.rail_badge)}</span>`);
  }
  if (rl.is_long_layoff_warn && rl.layoff_badge) {
    const tip = rl.layoff_tooltip ? ` title="${escapeHtml(rl.layoff_tooltip)}"` : "";
    badges.push(`<span class="sig-badge badge-layoff"${tip}>${escapeHtml(rl.layoff_badge)}</span>`);
  }

  // 臨場落飛與多彩池資金異動徽章（大戶全面落飛 / 連贏暗飛 / 急跌落飛 / 臨門加速落飛 / 尾盤回飛 / 位置有飛）
  for (const ms of liveMod.market_signals || []) {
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
    const qinHint = liveMod.has_multipool
      ? `｜連贏熱度 ${((liveMod.qin_implied_prob || 0) * 100).toFixed(1)}%（前10熱配搭 ${liveMod.qin_top10_count || 0} 次）`
      : "";
    const tipText =
      liveMod.opening_win_odds && liveMod.latest_win_odds
        ? `初賠 ${liveMod.opening_win_odds} → 中段 ${liveMod.mid_win_odds ?? liveMod.opening_win_odds} → 現賠 ${liveMod.latest_win_odds}${qinHint}`
        : qinHint.replace(/^｜/, "");
    const tip = tipText
      ? ` title="${escapeHtml(tipText)}" data-tooltip="${escapeHtml(tipText)}" tabindex="0" role="button"`
      : "";
    badges.push(`<span class="sig-badge ${cls}"${tip}>${escapeHtml(ms.label)}</span>`);
  }

  if (clsDist.is_class_drop) {
    const tip = clsDist.class_change_detail ? ` title="${escapeHtml(clsDist.class_change_detail)}"` : "";
    badges.push(`<span class="sig-badge badge-class-drop"${tip}>${escapeHtml(clsDist.class_drop_label || "降班首戰")}</span>`);
  }

  if (clsDist.distance_change_type === "step_up" && clsDist.distance_change_label) {
    badges.push(`<span class="sig-badge badge-dist-up" title="上仗 ${clsDist.prev_distance_m}米">${escapeHtml(clsDist.distance_change_label)}</span>`);
  } else if (clsDist.distance_change_type === "step_down" && clsDist.distance_change_label) {
    badges.push(`<span class="sig-badge badge-dist-down" title="上仗 ${clsDist.prev_distance_m}米">${escapeHtml(clsDist.distance_change_label)}</span>`);
  }

  for (const tag of gearChg.tags || []) {
    const cls = tag.kind === "remove" ? "badge-gear-rem" : "badge-gear-pos";
    badges.push(`<span class="sig-badge ${cls}" title="上仗配備：${escapeHtml(gearChg.prev_gear || "無")}">${escapeHtml(tag.label)}</span>`);
  }

  if (badges.length === 0) return "";
  return `<div class="signal-tags-row">${badges.join("")}</div>`;
}

function buildExcelNoteInfo(horse, item) {
  const lines = [];
  let isHot = false;

  const actualRank = horse.actual_result?.rank;
  if (actualRank === 1) {
    lines.push("【實際賽果】冠軍");
    isHot = true;
  } else if (actualRank === 2) {
    lines.push("【實際賽果】亞軍");
  } else if (actualRank === 3) {
    lines.push("【實際賽果】季軍");
  }

  if (item.isStrongValue) {
    lines.push("【實力值博】EV > 0% 且模型勝率 ≥ 15%");
    isHot = true;
  } else if (item.isLongshotValue) {
    lines.push("【半冷高值博】EV ≥ 15% 且賠率 ≥ 6.0");
    isHot = true;
  }

  const rs = horse.running_sectional || {};
  if (rs.badge && rs.tooltip) {
    lines.push(`【走位結構】${rs.tooltip}`);
    if (rs.badge_kind === "surge") isHot = true;
  }

  const vp = horse.vet_pedigree || {};
  if ((vp.badges || []).length > 0 && vp.tooltip) {
    lines.push(`【健康血統】${vp.tooltip}`);
    if (vp.has_vet_risk || vp.is_roarer) isHot = true;
  }

  const inc = horse.last_run_incident || {};
  if (inc.has_incident && inc.tooltip) {
    lines.push(`【競賽事件】${inc.tooltip}`);
    if ((inc.badges || []).some((b) => b.kind === "blocked")) isHot = true;
  }

  const kick = horse.closing_kick || {};
  if (kick.has_closing_kick && kick.tooltip) {
    lines.push(`【末段追勢】${kick.tooltip}`);
  }

  const liveMod = horse.live_odds_module || horse.live_sectional_module || {};
  for (const ms of liveMod.market_signals || []) {
    lines.push(`【臨場落飛】${ms.label}`);
    if (ms.kind === "steamer") isHot = true;
  }

  const conn = horse.connections || {};
  if (conn.jockey_trainer?.is_ace && conn.jockey_trainer?.badge) {
    lines.push(`【騎練組合】${conn.jockey_trainer.tooltip || conn.jockey_trainer.badge}`);
    isHot = true;
  }
  if (conn.horse_jockey?.badge) {
    lines.push(`【人馬戰績】${conn.horse_jockey.tooltip || conn.horse_jockey.badge}`);
  }
  if (conn.jockey_upgrade?.is_upgrade && conn.jockey_upgrade?.tooltip) {
    lines.push(`【騎師變動】${conn.jockey_upgrade.tooltip}`);
  }

  const clsDist = horse.class_distance_changes || {};
  if (clsDist.is_class_drop) {
    lines.push(`【降班首戰】${clsDist.class_change_detail || "由較高班次降班"}`);
    isHot = true;
  }
  if (clsDist.distance_change_label && clsDist.distance_change_type && clsDist.distance_change_type !== "same") {
    lines.push(`【途程異動】${clsDist.distance_change_label}（上仗 ${clsDist.prev_distance_m ?? "-"}米）`);
  }

  const gearChg = horse.gear_changes || {};
  for (const tag of gearChg.tags || []) {
    lines.push(`【配備異動】${tag.label}（上仗：${gearChg.prev_gear || "無"}）`);
    if (tag.kind !== "remove") isHot = true;
  }

  const rl = horse.rail_layoff || {};
  if (rl.is_narrow_inner_draw && rl.rail_tooltip) {
    lines.push(`【移欄檔位】${rl.rail_tooltip}`);
  }
  if (rl.is_long_layoff_warn && rl.layoff_tooltip) {
    lines.push(`【休戰提示】${rl.layoff_tooltip}`);
  }

  return {
    hasNote: lines.length > 0,
    isHot,
    text: lines.join("\n"),
  };
}

/**
 * 渲染主排位與值博率表格（獨贏與位置賠率皆為馬會官方唯讀顯示）
 */
export function renderRaceTable({
  tbody,
  evaluatedList,
  selectedSaddles,
  filterMode,
  sortMode,
  hideLowProb = false,
  useDynamicModule = false,
  onToggleCompare,
  onQuickBet,
}) {
  let rows = [...evaluatedList];

  // 篩選
  if (filterMode === "positive") {
    rows = rows.filter((x) => !x.horse.scratched && x.isPositiveEv);
  } else if (filterMode === "longshot") {
    rows = rows.filter((x) => !x.horse.scratched && x.isLongshotValue);
  } else if (filterMode === "signals") {
    rows = rows.filter((x) => !x.horse.scratched && Boolean(x.horse.has_change_signal));
  }

  // 一鍵收合低勝算馬匹（模型估算勝率 < 5%）
  if (hideLowProb) {
    rows = rows.filter((x) => !x.horse.scratched && (x.winProb ?? 0) >= 0.05);
  }

  // 排序
  rows.sort((a, b) => {
    if (a.horse.scratched !== b.horse.scratched) return a.horse.scratched ? 1 : -1;
    switch (sortMode) {
      case "ev_desc":
        return (b.ev ?? -999) - (a.ev ?? -999);
      case "win_prob_desc":
        return (b.winProb ?? -1) - (a.winProb ?? -1);
      case "odds_asc":
        return (a.effectiveOdds ?? 9999) - (b.effectiveOdds ?? 9999);
      case "rating_desc":
        return (b.horse.rating?.current ?? -1) - (a.horse.rating?.current ?? -1);
      default:
        return a.horse.saddle_no - b.horse.saddle_no;
    }
  });

  if (rows.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td class="excel-row-num" aria-hidden="true">2</td>
        <td colspan="12" style="text-align:center; padding: 28px; color: #64748b;">
          目前篩選條件下沒有符合的馬匹，請切換「全部馬匹」或調整權重與賠率。
        </td>
      </tr>
    `;
    return;
  }

  const maxProb = Math.max(...evaluatedList.map((x) => x.winProb ?? 0), 0.01);

  tbody.innerHTML = rows
    .map((item, rowIdx) => {
      const h = item.horse;
      const excelRowNum = rowIdx + 2;
      const isSelected = selectedSaddles.has(h.saddle_no);
      const rowClasses = [];
      if (h.scratched) rowClasses.push("row-scratched");
      else if (item.isStrongValue) rowClasses.push("row-strong-value");
      else if (item.isLongshotValue) rowClasses.push("row-longshot");
      else if (item.isPositiveEv) rowClasses.push("row-positive");

      const style = h.running_style || { label: "資料不足", code: "unknown" };
      const probWidth = item.winProb ? Math.min(100, (item.winProb / maxProb) * 100) : 0;

      let evCls = "ev-neutral";
      if (item.isStrongValue || item.isLongshotValue) evCls = "ev-high";
      else if (item.isPositiveEv) evCls = "ev-pos";
      else if (item.ev !== null && item.ev < -0.15) evCls = "ev-neg";

      const oddsVal = item.effectiveOdds !== null ? item.effectiveOdds : "";
      const plaVal = typeof h.place_odds === "number" && h.place_odds > 1.0 ? h.place_odds.toFixed(1) : null;
      const disableCheck = !isSelected && selectedSaddles.size >= 4;
      const actualRank = h.actual_result?.rank;
      let actualBadge = "";
      if (actualRank === 1) actualBadge = `<span class="actual-rank-badge r1">實際 冠軍</span>`;
      else if (actualRank === 2) actualBadge = `<span class="actual-rank-badge r2">實際 亞軍</span>`;
      else if (actualRank === 3) actualBadge = `<span class="actual-rank-badge r3">實際 季軍</span>`;
      else if (typeof actualRank === "number") actualBadge = `<span class="actual-rank-badge">第${actualRank}名</span>`;

      const evSubText = item.evFilterNote
        ? `<span class="ev-filtered-note">${item.evFilterNote}</span>`
        : item.overlayRatio
          ? `倍數 ${item.overlayRatio.toFixed(2)}x`
          : "待輸入賠率";

      const jtAce = h.connections?.jockey_trainer;
      const jtAceTip = jtAce?.tooltip || "";
      const jtAceHtml =
        jtAce?.is_ace && jtAce?.badge
          ? ` <span class="sig-badge badge-jt-ace" title="${escapeHtml(jtAceTip)}" data-tooltip="${escapeHtml(jtAceTip)}" tabindex="0" role="button">${escapeHtml(jtAce.badge)}</span>`
          : "";

      const excelNote = buildExcelNoteInfo(h, item);
      const horseCellCls = excelNote.hasNote
        ? `cell-horse excel-has-note ${excelNote.isHot ? "excel-note-red" : "excel-note-orange"}`
        : "cell-horse";
      const horseNoteAttr = excelNote.hasNote ? ` data-excel-note="${escapeHtml(excelNote.text)}"` : "";
      const formPlain = (h.recent_runs || []).slice(0, 6).map((r) => r.rank ?? "-").join("-") || "-";
      const winOddsDisplay = oddsVal !== "" ? Number(oddsVal).toFixed(oddsVal < 20 ? 1 : 0) : "--";

      // 開啟 30% 臨場落飛模組時，於 EV 旁清晰呈現調整前後數值對比
      let evDeltaHtml = "";
      if (
        useDynamicModule &&
        item.baseEv !== null &&
        item.ev !== null &&
        Math.abs(item.ev - item.baseEv) >= 0.005
      ) {
        const diffPct = (item.ev - item.baseEv) * 100;
        const deltaCls = diffPct > 0 ? "delta-up" : "delta-down";
        const arrow = diffPct > 0 ? "▲" : "▼";
        evDeltaHtml = `<div class="ev-delta-line num" title="未啟用落飛模組基礎 EV：${formatEv(item.baseEv)} → 啟用後：${formatEv(item.ev)}">原 ${formatEv(item.baseEv)} <span class="${deltaCls}">${arrow}${diffPct > 0 ? "+" : ""}${diffPct.toFixed(1)}%</span></div>`;
      }

      return `
        <tr class="${rowClasses.join(" ")}" data-saddle="${h.saddle_no}" data-excel-row="${excelRowNum}">
          <td class="excel-row-num num" aria-hidden="true">${excelRowNum}</td>
          <td class="col-check" data-label="對比" data-excel-col="A" data-excel-fx="${isSelected ? "TRUE" : "FALSE"}">
            <input
              type="checkbox"
              class="compare-checkbox"
              data-saddle="${h.saddle_no}"
              ${isSelected ? "checked" : ""}
              ${disableCheck || h.scratched ? "disabled" : ""}
              aria-label="選擇 ${escapeHtml(h.horse_name)} 加入對比"
            />
          </td>
          <td class="col-num cell-saddle" data-label="馬號" data-excel-col="B" data-excel-fx="${h.saddle_no}">
            <span class="saddle-badge">${h.saddle_no}</span>
          </td>
          <td class="${horseCellCls}" data-label="馬名" data-excel-col="C" data-excel-fx="${escapeHtml(`${h.horse_name} (${h.jockey || "-"}/${h.trainer || "-"})`)}"${horseNoteAttr}>
            <div class="horse-name-line">
              <span>${escapeHtml(h.horse_name)}</span>
              ${h.hot_favourite ? `<span class="badge-hot">大熱</span>` : ""}
              ${actualBadge}
              ${item.isStrongValue ? `<span class="badge-strong-value" title="EV > 0% 且模型勝率 ≥ 15%（賠率 ≤ 35）">實力值博</span>` : ""}
              ${item.isLongshotValue ? `<span class="badge-longshot">半冷高值博</span>` : ""}
              ${h.scratched ? `<span class="badge-scratched">退出</span>` : ""}
            </div>
            <div class="horse-sub-line horse-jt-line">
              <span>${escapeHtml(h.jockey || "-")} / ${escapeHtml(h.trainer || "-")}${h.gear ? `・${escapeHtml(h.gear)}` : ""}</span>${jtAceHtml}
            </div>
            ${renderSignalBadges(h)}
          </td>
          <td class="col-num cell-draw" data-label="檔／磅" data-excel-col="D" data-excel-fx="=CONCAT(${h.draw ?? 0},&quot;/&quot;,${h.weight_lb ?? 0})">
            <strong>${h.draw ?? "-"}檔</strong>
            <div class="horse-sub-line">${h.weight_lb ?? "-"}磅</div>
          </td>
          <td class="cell-rating" data-label="評分" data-excel-col="E" data-excel-fx="=${h.rating?.current ?? 0}${typeof h.rating?.diff_from_last_win === "number" ? (h.rating.diff_from_last_win >= 0 ? `-${h.rating.last_win_rating}` : `-${h.rating.last_win_rating}`) : ""}">${renderRatingCell(h.rating)}</td>
          <td class="cell-form" data-label="近 6 仗" data-excel-col="F" data-excel-fx="${escapeHtml(formPlain)}">${renderFormStrip(h.recent_runs)}</td>
          <td class="cell-style" data-label="跑法" data-excel-col="G" data-excel-fx="${escapeHtml(style.label)}">
            <span class="tag ${getStyleClass(style.code)}">${escapeHtml(style.label)}</span>
          </td>
          <td class="cell-going" data-label="擅長場地" data-excel-col="H" data-excel-fx="${escapeHtml(h.going_stats?.specialty_label || "樣本不足")}">${renderGoingCell(h.going_stats)}</td>
          <td class="col-odds cell-odds" data-label="獨贏／位置" data-excel-col="I" data-excel-fx="${winOddsDisplay !== "--" ? winOddsDisplay : "N/A"}">
            <div class="odds-readonly-win num">
              <span class="odds-prefix">獨贏</span>
              <strong class="odds-win-val">${winOddsDisplay}</strong>
            </div>
            <div class="pla-odds-line num">
              位置 <strong>${plaVal ?? "--"}</strong>
              ${!h.scratched ? `<button type="button" class="btn-quick-bet" data-quick-bet="${h.saddle_no}" title="快速加入個人模擬／實戰注單">+記注</button>` : ""}
            </div>
          </td>
          <td class="col-num cell-prob" data-label="模型勝率" data-excel-col="J" data-excel-fx="=ROUND(MODEL_PROB(E${excelRowNum}:H${excelRowNum}),4)">
            <div class="prob-cell">
              <strong>${formatPct(item.winProb)}</strong>
              <div class="prob-bar-bg">
                <div class="prob-bar-fill" style="width:${probWidth.toFixed(0)}%"></div>
              </div>
            </div>
          </td>
          <td class="col-num cell-fair" data-label="合理賠率" data-excel-col="K" data-excel-fx="=ROUND(1/J${excelRowNum},1)">
            <strong>${item.fairOdds ? item.fairOdds.toFixed(1) : "--"}</strong>
          </td>
          <td class="col-ev cell-ev" data-label="值博率 (EV)" data-excel-col="L" data-excel-fx="=ROUND(EV_CALC(I${excelRowNum},J${excelRowNum}),2)">
            <div class="ev-value ${evCls}">${formatEv(item.ev)}</div>
            ${evDeltaHtml}
            <div class="ev-sub">${evSubText}</div>
          </td>
        </tr>
      `;
    })
    .join("");

  // 綁定對比勾選與快速記注事件
  tbody.querySelectorAll(".compare-checkbox").forEach((cb) => {
    cb.addEventListener("change", (e) => {
      const saddle = Number(e.target.dataset.saddle);
      onToggleCompare(saddle, e.target.checked);
    });
  });

  if (typeof onQuickBet === "function") {
    tbody.querySelectorAll(".btn-quick-bet").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const saddle = Number(btn.dataset.quickBet);
        const hit = evaluatedList.find((x) => x.horse.saddle_no === saddle);
        if (hit) onQuickBet(hit.horse);
      });
    });
  }
}
