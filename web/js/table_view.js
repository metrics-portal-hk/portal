/**
 * 主排位表、單駒明細抽屜（Row Accordion）、賠率微型走勢線與 KPI 渲染模組
 * - 嚴格唯讀馬會官方賠率
 * - 訊號降噪：高飽和色僅保留給核心決策（正 EV / 急跌落飛 / 頭三名），其餘標籤低飽和且每列預設上限 2 個＋(+N)
 * - 點擊馬匹列平滑展開 3 欄明細抽屜（8 維分項 / 賠率軌跡與多彩池 / 完整訊號與上仗事件）
 */

import {
  DEFAULT_WEIGHTS,
  WEIGHT_DEFINITIONS,
  extractActiveFeatureScores,
} from "./ev_engine.js?v=20261211j";

function stripInternalCopy(str) {
  return String(str ?? "").replace(/P1b\s*/gi, "").trim();
}

export function escapeHtml(str) {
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
 * 提取並排序單駒所有異動與市場訊號，依優先度降序回傳：
 * - tier: "hot"（核心決策／強烈落飛高飽和標示）| "muted"（低飽和輔助標籤）
 * - options.preRaceOnly: true 時嚴格過濾所有臨場賠率落飛訊號，並優先凸顯 90日健康紅燈／風險旗標
 */
export function collectPrioritizedBadges(horse, item = null, { preRaceOnly = false } = {}) {
  const list = [];
  const liveMod = horse.live_odds_module || horse.live_sectional_module || {};
  const clsDist = horse.class_distance_changes || {};
  const gearChg = horse.gear_changes || {};
  const conn = horse.connections || {};
  const rl = horse.rail_layoff || {};
  const inc = horse.last_run_incident || {};
  const kick = horse.closing_kick || {};
  const rs = horse.running_sectional || {};
  const vp = horse.vet_pedigree || {};

  // 0. 90 日健康紅燈與單駒風險旗標（最高警示優先度）
  for (const rf of horse.risk_flags || []) {
    if (rf.code === "vet_red_90d") {
      list.push({
        text: "90日健康紅燈",
        tier: "hot",
        cls: "sig-danger",
        detail: rf.detail || "近 90 日內有傷患／退出紅燈紀錄",
        priority: 99,
      });
    } else if (rf.code === "hv_inner_trap") {
      list.push({
        text: "谷草內檔過熱",
        tier: "muted",
        cls: "sig-warn",
        detail: rf.detail || "谷草短途內檔前置熱門過度擁擠警號",
        priority: 89,
      });
    } else if (!preRaceOnly && rf.code === "longshot_no_win") {
      list.push({
        text: "15x+ 純位置",
        tier: "muted",
        cls: "sig-muted",
        detail: stripInternalCopy(rf.detail || "規則限制冷門獨贏，僅限純位置"),
        priority: 51,
      });
    }
  }

  if (!preRaceOnly) {
    // 1. 臨場落飛與多彩池異動（僅供單場即時檢視，絕不進入純事前全場焦點）
    const qinHint = liveMod.has_multipool
      ? `連贏熱度 ${((liveMod.qin_implied_prob || 0) * 100).toFixed(1)}%（前10熱配搭 ${liveMod.qin_top10_count || 0} 次）`
      : "";
    const oddsLine =
      liveMod.opening_win_odds && liveMod.latest_win_odds
        ? `初賠 ${liveMod.opening_win_odds} → 中段 ${liveMod.mid_win_odds ?? liveMod.opening_win_odds} → 現賠 ${liveMod.latest_win_odds}`
        : "";
    const marketDetail = [oddsLine, qinHint].filter(Boolean).join("｜");

    for (const ms of liveMod.market_signals || []) {
      let prio = 54;
      let tier = "muted";
      let cls = "sig-muted";
      if (ms.kind === "smart_money") {
        prio = 100;
        tier = "hot";
        cls = "sig-hot badge-smart-money";
      } else if (ms.kind === "steamer") {
        prio = 98;
        tier = "hot";
        cls = "sig-hot badge-steamer";
      } else if (ms.kind === "qin_stealth") {
        prio = 94;
        tier = "hot";
        cls = "sig-hot badge-qin-stealth";
      } else if (ms.kind === "mild_steamer") {
        prio = 55;
      } else if (ms.kind === "place_money") {
        prio = 52;
      } else if (ms.kind === "drift") {
        prio = 42;
      }
      list.push({
        text: ms.label,
        tier,
        cls,
        detail: marketDetail || ms.label,
        priority: prio,
      });
    }
  }

  // 2. 降班首戰（輔助高優先）
  if (clsDist.is_class_drop) {
    list.push({
      text: clsDist.class_drop_label || "降班首戰",
      tier: "muted",
      cls: "sig-muted sig-muted-gold",
      detail: clsDist.class_change_detail || "由較高班次降班出戰",
      priority: 78,
    });
  }

  // 3. 上仗競賽事件受阻／走外疊
  for (const ib of inc.badges || []) {
    list.push({
      text: ib.label,
      tier: "muted",
      cls: "sig-muted",
      detail: inc.tooltip || ib.label,
      priority: ib.kind === "blocked" ? 74 : 64,
    });
  }

  // 4. 沿途走位與末段衝刺結構
  if (rs.badge) {
    list.push({
      text: rs.badge,
      tier: "muted",
      cls: "sig-muted",
      detail: rs.tooltip || rs.badge,
      priority: rs.badge_kind === "surge" ? 72 : 58,
    });
  } else if (kick.has_closing_kick && kick.badge) {
    list.push({
      text: kick.badge,
      tier: "muted",
      cls: "sig-muted",
      detail: kick.tooltip || kick.badge,
      priority: 70,
    });
  }

  // 5. 配備異動（B1 / CP1 / TT1 / B-）
  for (const tag of gearChg.tags || []) {
    list.push({
      text: tag.label,
      tier: "muted",
      cls: "sig-muted",
      detail: `配備異動：${tag.label}（上仗配備：${gearChg.prev_gear || "無"}）`,
      priority: tag.kind === "remove" ? 63 : 68,
    });
  }

  // 6. 健康紀錄／喘鳴症與血統適應性
  for (const vb of vp.badges || []) {
    const isHealth = vb.kind === "roarer" || vb.kind === "vet";
    list.push({
      text: vb.label,
      tier: "muted",
      cls: "sig-muted",
      detail: vp.tooltip || vb.label,
      priority: isHealth ? 67 : 50,
    });
  }

  // 7. 騎練與人馬合作關係
  if (conn.jockey_trainer?.is_ace && conn.jockey_trainer?.badge) {
    list.push({
      text: conn.jockey_trainer.badge,
      tier: "muted",
      cls: "sig-muted",
      detail: conn.jockey_trainer.tooltip || conn.jockey_trainer.badge,
      priority: 62,
    });
  }
  if (conn.horse_jockey?.badge) {
    list.push({
      text: conn.horse_jockey.badge,
      tier: "muted",
      cls: "sig-muted",
      detail: conn.horse_jockey.tooltip || conn.horse_jockey.badge,
      priority: conn.horse_jockey.has_won ? 61 : 57,
    });
  }
  if (conn.jockey_upgrade?.is_upgrade && conn.jockey_upgrade?.badge) {
    list.push({
      text: conn.jockey_upgrade.badge,
      tier: "muted",
      cls: "sig-muted",
      detail: conn.jockey_upgrade.tooltip || conn.jockey_upgrade.badge,
      priority: 56,
    });
  }

  // 8. 跑道移欄內檔、久休復出、增縮程
  if (rl.is_narrow_inner_draw && rl.rail_badge) {
    list.push({
      text: rl.rail_badge,
      tier: "muted",
      cls: "sig-muted",
      detail: rl.rail_tooltip || rl.rail_badge,
      priority: 48,
    });
  }
  if (rl.is_long_layoff_warn && rl.layoff_badge) {
    list.push({
      text: rl.layoff_badge,
      tier: "muted",
      cls: "sig-muted",
      detail: rl.layoff_tooltip || rl.layoff_badge,
      priority: 45,
    });
  }
  if (clsDist.distance_change_type && clsDist.distance_change_type !== "same" && clsDist.distance_change_label) {
    list.push({
      text: clsDist.distance_change_label,
      tier: "muted",
      cls: "sig-muted",
      detail: `途程異動：${clsDist.distance_change_label}（上仗 ${clsDist.prev_distance_m ?? "-"} 米）`,
      priority: 40,
    });
  }

  // 若為 R0 等呼叫端需要，附掛高價值摘要標籤屬性但不重複塞入超過上限
  if (item && list.length === 0) {
    if (item.isStrongValue) {
      list.push({
        text: "實力值博",
        tier: "hot",
        cls: "sig-hot badge-strong-value",
        detail: "EV > 0% 且模型勝率 ≥ 15%（賠率 ≤ 35）",
        priority: 85,
      });
    } else if (item.isLongshotValue) {
      list.push({
        text: "半冷高值博",
        tier: "hot",
        cls: "sig-hot badge-longshot",
        detail: "EV ≥ 15% 且賠率 ≥ 6.0、勝率 ≥ 8%",
        priority: 84,
      });
    }
  }

  list.sort((a, b) => b.priority - a.priority);
  return list;
}

function renderLimitedBadgesHtml(badges, maxVisible = 2, { allowDetailTitle = true } = {}) {
  if (!badges || badges.length === 0) return "";
  const visible = badges.slice(0, maxVisible);
  const extraCount = badges.length - visible.length;

  const chipsHtml = visible
    .map((b) => {
      const tip = allowDetailTitle && b.detail ? ` title="${escapeHtml(b.detail)}"` : "";
      return `<span class="sig-badge ${b.cls}"${tip}>${escapeHtml(b.text)}</span>`;
    })
    .join("");

  const moreHtml =
    extraCount > 0
      ? `<span class="sig-more-chip" title="點擊該列展開查看全部 ${badges.length} 項訊號">+${extraCount}</span>`
      : "";

  return `${chipsHtml}${moreHtml}`;
}

/**
 * 抽取該駒合法獨贏賠率時間序列點
 */
export function extractOddsSeries(horse) {
  const pts = [];
  for (const entry of horse.odds_history || []) {
    const v = typeof entry === "number" ? entry : Number(entry?.win_odds ?? entry?.win);
    if (Number.isFinite(v) && v > 1.0) pts.push(v);
  }
  const liveMod = horse.live_odds_module || horse.live_sectional_module || {};
  if (pts.length < 2) {
    const seq = [
      liveMod.opening_win_odds,
      liveMod.mid_win_odds,
      liveMod.prev_win_odds,
      liveMod.latest_win_odds ?? horse.win_odds,
    ]
      .map(Number)
      .filter((v) => Number.isFinite(v) && v > 1.0);
    if (seq.length >= 2) {
      return seq;
    }
  }
  if (pts.length === 0 && typeof horse.win_odds === "number" && horse.win_odds > 1.0) {
    pts.push(horse.win_odds);
  }
  return pts;
}

/**
 * 繪製內嵌極簡 SVG 獨贏賠率走勢折線圖（預設 44×16px）
 */
export function renderOddsSparklineSvg(horse, width = 44, height = 16) {
  const pts = extractOddsSeries(horse);
  const liveMod = horse.live_odds_module || horse.live_sectional_module || {};
  const dropPct = typeof liveMod.odds_drop_pct === "number" ? liveMod.odds_drop_pct : null;

  if (pts.length === 0) {
    return `<svg class="odds-sparkline" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true"></svg>`;
  }

  const padX = 2;
  const padY = 2.5;
  const minV = Math.min(...pts);
  const maxV = Math.max(...pts);
  const span = maxV - minV;

  // 單點或完全無波動：柔和虛線或水平線
  if (pts.length === 1 || span < 1e-6) {
    const flatColor = dropPct !== null && dropPct >= 20 ? "#B8860B" : "#CBD5E1";
    const dash = pts.length === 1 ? ' stroke-dasharray="2 2"' : "";
    const midY = (height / 2).toFixed(1);
    return `
      <svg class="odds-sparkline" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="賠率走勢平穩">
        <line x1="${padX}" y1="${midY}" x2="${width - padX}" y2="${midY}" stroke="${flatColor}" stroke-width="1.4"${dash} stroke-linecap="round" />
      </svg>
    `;
  }

  const first = pts[0];
  const last = pts[pts.length - 1];
  let stroke = "#94A3B8";
  let trendDesc = "平穩";
  if (last < first * 0.98) {
    const isSharpDrop = (first - last) / first >= 0.2 || (dropPct !== null && dropPct >= 20);
    stroke = isSharpDrop ? "#B8860B" : "#15803D";
    trendDesc = "落飛下跌";
  } else if (last > first * 1.02) {
    stroke = "#C07A7A";
    trendDesc = "回飛走冷";
  }

  const innerW = width - padX * 2;
  const innerH = height - padY * 2;
  const coords = pts.map((v, idx) => {
    const x = padX + (pts.length === 1 ? innerW / 2 : (idx / (pts.length - 1)) * innerW);
    // 賠率數字較高在上方、跌賠往下沉，視覺直觀對應「急跌落飛」
    const norm = (v - minV) / span;
    const y = padY + (1 - norm) * innerH;
    return [Number(x.toFixed(1)), Number(y.toFixed(1))];
  });

  const pointsAttr = coords.map(([x, y]) => `${x},${y}`).join(" ");
  const [lastX, lastY] = coords[coords.length - 1];
  const tip = `賠率軌跡 (${trendDesc})：${pts.map((v) => v.toFixed(1)).join(" → ")}`;

  return `
    <svg class="odds-sparkline" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(tip)}">
      <title>${escapeHtml(tip)}</title>
      <polyline fill="none" stroke="${stroke}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" points="${pointsAttr}" />
      <circle cx="${lastX}" cy="${lastY}" r="1.9" fill="${stroke}" />
    </svg>
  `;
}

/**
 * 渲染單駒展開明細抽屜（Row Accordion — 3 欄排版）
 */
function renderHorseDetailDrawer({
  item,
  goingCategory,
  weights,
  canViewWeights,
  useDynamicModule,
  badges,
}) {
  const h = item.horse;
  const liveMod = h.live_odds_module || h.live_sectional_module || {};
  const conn = h.connections || {};
  const rl = h.rail_layoff || {};
  const inc = h.last_run_incident || {};
  const vp = h.vet_pedigree || {};
  const ped = vp.pedigree || {};
  const rs = h.running_sectional || {};
  const trials = h.barrier_trials || [];
  const gallops = h.fast_gallops || [];
  const scores = item.scores || extractActiveFeatureScores(h, goingCategory);
  const wMap = weights || DEFAULT_WEIGHTS;

  // 左欄：8 維恆常評分橫條圖（嚴守 RBAC：非 admin 絕不渲染百分比數字）
  const barsHtml = WEIGHT_DEFINITIONS.map((def) => {
    const score = Number(scores[def.key] ?? 50);
    const barW = Math.max(0, Math.min(100, score)).toFixed(0);
    const tierCls = score >= 75 ? "bar-high" : score >= 58 ? "bar-mid" : "bar-low";
    const weightBadge = canViewWeights
      ? `<span class="drawer-weight-pct num">(${wMap[def.key] ?? 0}%)</span>`
      : "";
    return `
      <div class="drawer-bar-row">
        <span class="drawer-bar-label">${escapeHtml(def.label)}${weightBadge}</span>
        <div class="drawer-bar-track">
          <div class="drawer-bar-fill ${tierCls}" style="width:${barW}%"></div>
        </div>
        <span class="drawer-bar-val num">${score.toFixed(1)}</span>
      </div>
    `;
  }).join("");

  const dynLine = useDynamicModule
    ? `<div class="drawer-score-summary num">綜合評分 <strong>${item.composite.toFixed(1)}</strong>（基礎 ${item.baseComposite.toFixed(1)}・臨場 ${item.dynamicScore.toFixed(1)}）</div>`
    : `<div class="drawer-score-summary num">綜合評分 <strong>${item.composite.toFixed(1)}</strong></div>`;

  // 中欄：賠率軌跡、多彩池資金、騎練人馬明細
  const openOdds = liveMod.opening_win_odds ?? h.win_odds;
  const midOdds = liveMod.mid_win_odds ?? openOdds;
  const curOdds = liveMod.latest_win_odds ?? h.win_odds;
  const fmtO = (v) => (typeof v === "number" && v > 0 ? v.toFixed(1) : "--");
  const dropPct = typeof liveMod.odds_drop_pct === "number" ? liveMod.odds_drop_pct : null;
  const dropStr =
    dropPct !== null && Math.abs(dropPct) >= 1
      ? `<span class="${dropPct > 0 ? "ev-pos" : "ev-neg"} num">${dropPct > 0 ? `↓-${dropPct.toFixed(1)}%` : `↑+${Math.abs(dropPct).toFixed(1)}%`}</span>`
      : `<span class="drawer-muted">平穩</span>`;

  const qinProb = liveMod.has_multipool ? `${((liveMod.qin_implied_prob || 0) * 100).toFixed(1)}%` : "無即時矩陣";
  const qplProb = liveMod.has_multipool ? `${((liveMod.qpl_implied_prob || 0) * 100).toFixed(1)}%` : "無即時矩陣";
  const qinTop10 = liveMod.has_multipool ? `前10熱配搭 ${liveMod.qin_top10_count || 0} 次` : "歷史賽日僅含終賠";

  const connItems = [
    conn.jockey_trainer?.tooltip || `騎練組合：${h.jockey || "-"} × ${h.trainer || "-"}`,
    conn.horse_jockey?.tooltip || null,
    conn.jockey_upgrade?.tooltip || null,
  ].filter(Boolean);

  // 右欄：全部訊號標籤展開 + 上仗競賽事件原文 + 試閘快跳 & 健康血統
  const allBadgesHtml =
    badges.length > 0
      ? badges
          .map(
            (b) => `
          <div class="drawer-signal-item">
            <span class="sig-badge ${b.cls}">${escapeHtml(b.text)}</span>
            <span class="drawer-signal-desc">${escapeHtml(b.detail || "")}</span>
          </div>`
          )
          .join("")
      : `<div class="drawer-muted">本場暫無特殊配備、降班或異動訊號</div>`;

  const incidentText =
    inc.incident_text || inc.summary_excerpt || "上仗無異常受阻、勒避或外疊紀錄。";

  const latestTrial = trials[0];
  const trialText = latestTrial
    ? `${latestTrial.date} ${latestTrial.venue || ""}${latestTrial.distance_m || ""}m ${latestTrial.finish_time || ""}${latestTrial.jockey ? ` (${latestTrial.jockey})` : ""}・${latestTrial.comment || "試閘紀錄"}`
    : "近期無試閘紀錄";

  const latestGallop = gallops[0];
  const gallopText = latestGallop
    ? `${latestGallop.date} ${latestGallop.track || ""} ${latestGallop.section_times || ""}${latestGallop.rider ? `・操練：${latestGallop.rider}` : ""}`
    : "近期無快跳紀錄";

  const pedLine =
    ped.sire || ped.damsire
      ? `父系 ${ped.sire || "--"} / 外祖父 ${ped.damsire || "--"}`
      : "血統資料待補充";
  const vetRedReasons = (h.vet_red_90d_reasons || []).join("；");
  const healthLine = `${vp.health_summary || "健康紀錄正常"}${rl.days_off != null ? `・休戰 ${rl.days_off} 日` : ""}${vetRedReasons ? `・⚠️ 90日紅燈：${vetRedReasons}` : ""}`;
  const p1b = h.p1b_staking || {};
  const cleanP1bNote = stripInternalCopy(p1b.note || "");
  const p1bLine = p1b.label && p1b.label !== "--"
    ? `${stripInternalCopy(p1b.label)}${cleanP1bNote ? `（${cleanP1bNote}）` : ""}`
    : "--";
  const preProbStr =
    typeof h.pre_race_win_prob === "number"
      ? `${(h.pre_race_win_prob * 100).toFixed(1)}%`
      : "--";

  return `
    <tr class="horse-detail-row" data-detail-for="${h.saddle_no}">
      <td colspan="14">
        <div class="horse-drawer-grid">
          <div class="drawer-col">
            <div class="drawer-col-head">
              <strong>8 維恆常評分結構</strong>
              ${dynLine}
            </div>
            <div class="drawer-bars">${barsHtml}</div>
          </div>

          <div class="drawer-col">
            <div class="drawer-col-head">
              <strong>賠率軌跡、多彩池與騎練</strong>
            </div>
            <div class="drawer-odds-box">
              <div class="drawer-spark-wrap">${renderOddsSparklineSvg(h, 92, 22)} ${dropStr}</div>
              <div class="drawer-kv num">初賠 <strong>${fmtO(openOdds)}</strong> → 中段 <strong>${fmtO(midOdds)}</strong> → 現賠 <strong>${fmtO(curOdds)}</strong></div>
              <div class="drawer-kv num">連贏 QIN 熱度 <strong>${qinProb}</strong>・位置Q <strong>${qplProb}</strong>（${escapeHtml(qinTop10)}）</div>
              ${rs.detail ? `<div class="drawer-kv">${escapeHtml(rs.detail)}</div>` : ""}
            </div>
            <div class="drawer-sub-head">騎練與人馬戰績</div>
            <ul class="drawer-list">
              ${connItems.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}
            </ul>
          </div>

          <div class="drawer-col">
            <div class="drawer-col-head">
              <strong>完整訊號（${badges.length} 項）與上仗事件</strong>
            </div>
            <div class="drawer-signals-list">${allBadgesHtml}</div>
            <div class="drawer-sub-head">上仗競賽事件原文</div>
            <p class="drawer-incident-text">${escapeHtml(incidentText)}</p>
            <div class="drawer-sub-head">晨操與健康血統</div>
            <div class="drawer-meta-lines">
              <div><strong>事前基準／注碼：</strong>Linear_F 勝率 ${preProbStr}・${escapeHtml(p1bLine)}</div>
              <div><strong>試閘：</strong>${escapeHtml(trialText)}</div>
              <div><strong>快跳：</strong>${escapeHtml(gallopText)}</div>
              <div><strong>健康：</strong>${escapeHtml(healthLine)}</div>
              <div><strong>血統：</strong>${escapeHtml(pedLine)}</div>
            </div>
          </div>
        </div>
      </td>
    </tr>
  `;
}

/**
 * 渲染本場 4 張摘要 KPI 卡片，並同步更新收摺切換列右側精簡摘要文字
 */
export function renderKpis(container, evaluatedList, summaryEl = null) {
  const active = evaluatedList.filter((x) => !x.horse.scratched);
  const posList = active.filter((x) => x.isPositiveEv);
  const strongList = active.filter((x) => x.isStrongValue);
  const longshots = active.filter((x) => x.isLongshotValue);

  const topModel = [...active].sort((a, b) => (b.winProb ?? -1) - (a.winProb ?? -1))[0];
  const topEv = [...posList].sort((a, b) => (b.ev ?? -999) - (a.ev ?? -999))[0];

  if (summaryEl) {
    const modelStr = topModel ? `${topModel.horse.saddle_no}號 ${topModel.horse.horse_name}` : "--";
    const evStr = topEv ? `${topEv.horse.saddle_no}號 ${topEv.horse.horse_name}` : "暫無";
    summaryEl.textContent = `${active.length}匹｜首選：${modelStr}｜最高EV：${evStr}`;
  }

  container.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">參賽馬匹／精選正值博</div>
      <div class="kpi-value num">${active.length} 匹 / ${posList.length} 匹</div>
      <div class="kpi-sub">勝率 ≥ 15%・賠率 ≤ 10・EV 5%–60%（Top-1 純位$40）</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">精選半冷／高把握純位</div>
      <div class="kpi-value num">${longshots.length} 匹 / ${strongList.length} 匹</div>
      <div class="kpi-sub">${
        longshots.length > 0
          ? `精選半冷：${longshots.map((x) => `${x.horse.saddle_no}號 ${escapeHtml(x.horse.horse_name)}`).join("、")}`
          : strongList.length > 0
            ? `高把握正值博：${strongList.map((x) => `${x.horse.saddle_no}號 ${escapeHtml(x.horse.horse_name)}`).join("、")}`
            : "本場無精選半冷（6–15x・勝率 ≥ 12%・EV 15%–80%）"
      }</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">模型估算首選</div>
      <div class="kpi-value">${
        topModel ? `${topModel.horse.saddle_no}號 ${escapeHtml(topModel.horse.horse_name)}` : "--"
      }</div>
      <div class="kpi-sub num">${
        topModel
          ? `模型勝率 ${formatPct(topModel.winProb)}・合理賠率 ${topModel.fairOdds?.toFixed(1) ?? "--"}`
          : "--"
      }</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">精選正值博首選</div>
      <div class="kpi-value">${
        topEv ? `${topEv.horse.saddle_no}號 ${escapeHtml(topEv.horse.horse_name)}` : "--"
      }</div>
      <div class="kpi-sub num">${
        topEv
          ? `值博率 ${formatEv(topEv.ev)}・勝率 ${formatPct(topEv.winProb)}・賠率 ${topEv.effectiveOdds?.toFixed(1)}`
          : "無高把握精選・本場觀望（$0）"
      }</div>
    </div>
  `;
}

/**
 * 渲染每場頂部「本場速覽」摘要列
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
      : `<span style="color:#64748b;">本場暫無符合精選門檻（勝率 ≥ 15%、賠率 ≤ 10、EV 5%–60%）之正值博馬，宜謹慎觀望</span>`;

  const risks = [];
  const fav =
    active.find((x) => x.horse.hot_favourite) ||
    [...active].sort((a, b) => (a.effectiveOdds ?? 999) - (b.effectiveOdds ?? 999))[0];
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

  const rTags = race.race_tags || {};
  const envBadgesHtml = [
    ...(rTags.soft_spots || []).map((s) => `<span class="env-chip env-soft" title="${escapeHtml(stripInternalCopy(s.detail || ""))}">${escapeHtml(s.label)}</span>`),
    ...(rTags.minefields || []).map((m) => `<span class="env-chip env-mine" title="${escapeHtml(stripInternalCopy(m.detail || ""))}">${escapeHtml(m.label)}</span>`),
  ].join("");

  container.innerHTML = `
    <div class="quick-brief-item">
      <span class="qb-label">形勢與移欄</span>
      <span class="qb-text"><strong>${escapeHtml(pf.projected_pace || "正常步速（均勢）")}</strong>・${escapeHtml(railNote)}・${escapeHtml(race.going || "好地")} ${envBadgesHtml ? `<span class="qb-env-chips">${envBadgesHtml}</span>` : ""}</span>
    </div>
    <div class="quick-brief-item qb-focus">
      <span class="qb-label">焦點正值博</span>
      <span class="qb-text num">${valueText}</span>
    </div>
    <div class="quick-brief-item qb-risk">
      <span class="qb-label">風險提示</span>
      <span class="qb-text">${escapeHtml(risks.slice(0, 2).join("；"))}</span>
    </div>
  `;
}

function buildExcelNoteInfo(horse, item, isValidResult = true) {
  const lines = [];
  let isHot = false;

  const actualRank = isValidResult ? horse.actual_result?.rank : null;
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
    if (ms.kind === "steamer" || ms.kind === "smart_money") isHot = true;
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
  expandedSaddles = new Set(),
  filterMode,
  sortMode,
  hideLowProb = false,
  useDynamicModule = false,
  goingCategory = "fast",
  weights = DEFAULT_WEIGHTS,
  canViewWeights = false,
  isValidResult = true,
  onToggleCompare,
  onToggleExpand,
  onQuickBet,
}) {
  let rows = [...evaluatedList];

  if (filterMode === "positive") {
    rows = rows.filter((x) => !x.horse.scratched && x.isPositiveEv);
  } else if (filterMode === "longshot") {
    rows = rows.filter((x) => !x.horse.scratched && x.isLongshotValue);
  } else if (filterMode === "signals") {
    rows = rows.filter((x) => !x.horse.scratched && Boolean(x.horse.has_change_signal));
  }

  if (hideLowProb) {
    rows = rows.filter((x) => !x.horse.scratched && (x.winProb ?? 0) >= 0.05);
  }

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
        <td colspan="13" style="text-align:center; padding: 28px; color: #64748b;">
          目前篩選條件下沒有符合的馬匹，請切換「全部馬匹」或調整篩選條件。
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
      const isExpanded = expandedSaddles.has(h.saddle_no);

      const rowClasses = ["horse-main-row"];
      if (isExpanded) rowClasses.push("row-expanded");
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
      const actualRank = isValidResult ? h.actual_result?.rank : null;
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

      const excelNote = buildExcelNoteInfo(h, item, isValidResult);
      const horseCellCls = excelNote.hasNote
        ? `cell-horse sticky-col-horse excel-has-note ${excelNote.isHot ? "excel-note-red" : "excel-note-orange"}`
        : "cell-horse sticky-col-horse";
      const horseNoteAttr = excelNote.hasNote ? ` data-excel-note="${escapeHtml(excelNote.text)}"` : "";
      const formPlain = (h.recent_runs || []).slice(0, 6).map((r) => r.rank ?? "-").join("-") || "-";
      const winOddsDisplay = oddsVal !== "" ? Number(oddsVal).toFixed(oddsVal < 20 ? 1 : 0) : "--";

      const liveMod = h.live_odds_module || h.live_sectional_module || {};
      const dropPct = typeof liveMod.odds_drop_pct === "number" ? liveMod.odds_drop_pct : null;
      const dropBadgeHtml =
        dropPct !== null && dropPct >= 10
          ? `<span class="odds-drop-mini ${dropPct >= 20 ? "is-sharp" : ""} num">-${Math.round(dropPct)}%</span>`
          : "";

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

      // 優先度排序與每列上限 2 個標籤＋(+N) 收合
      const prioritizedBadges = collectPrioritizedBadges(h, item);
      const desktopSignalRow =
        prioritizedBadges.length > 0
          ? `<div class="signal-tags-row">${renderLimitedBadgesHtml(prioritizedBadges, 2)}</div>`
          : "";

      // 手機精簡第 5 欄「核心標籤」（最多 1–2 個＋收合）
      const mobileCoreTagsHtml = renderLimitedBadgesHtml(prioritizedBadges, 2);

      const mainRowHtml = `
        <tr class="${rowClasses.join(" ")}" data-saddle="${h.saddle_no}" data-excel-row="${excelRowNum}" data-expanded="${isExpanded ? "true" : "false"}">
          <td class="excel-row-num num" aria-hidden="true">${excelRowNum}</td>
          <td class="col-check sticky-col-check col-mobile-hide" data-label="對比" data-excel-col="A" data-excel-fx="${isSelected ? "TRUE" : "FALSE"}">
            <input
              type="checkbox"
              class="compare-checkbox"
              data-saddle="${h.saddle_no}"
              ${isSelected ? "checked" : ""}
              ${disableCheck || h.scratched ? "disabled" : ""}
              aria-label="選擇 ${escapeHtml(h.horse_name)} 加入對比"
            />
          </td>
          <td class="col-num cell-saddle sticky-col-saddle col-mobile-hide" data-label="馬號" data-excel-col="B" data-excel-fx="${h.saddle_no}">
            <span class="saddle-badge">${h.saddle_no}</span>
          </td>
          <td class="${horseCellCls}" data-label="馬名" data-excel-col="C" data-excel-fx="${escapeHtml(`${h.horse_name} (${h.jockey || "-"}/${h.trainer || "-"})`)}"${horseNoteAttr}>
            <div class="horse-name-line">
              <span class="row-expand-chevron" title="點擊展開或收合單駒明細抽屜" aria-hidden="true">${isExpanded ? "▾" : "▸"}</span>
              <span class="mobile-saddle-chip num">${h.saddle_no}</span>
              <span class="horse-title-txt">${escapeHtml(h.horse_name)}</span>
              ${h.hot_favourite ? `<span class="badge-hot">大熱</span>` : ""}
              ${actualBadge}
              ${item.isStrongValue ? `<span class="badge-strong-value" title="EV > 0% 且模型勝率 ≥ 15%（賠率 ≤ 35）">實力值博</span>` : ""}
              ${item.isLongshotValue ? `<span class="badge-longshot">半冷高值博</span>` : ""}
              ${h.scratched ? `<span class="badge-scratched">退出</span>` : ""}
            </div>
            <div class="horse-sub-line horse-jt-line">
              <span>${escapeHtml(h.jockey || "-")} / ${escapeHtml(h.trainer || "-")}${h.gear ? `・${escapeHtml(h.gear)}` : ""}</span>
            </div>
            ${desktopSignalRow}
          </td>
          <td class="col-num cell-draw col-mobile-hide" data-label="檔／磅" data-excel-col="D" data-excel-fx="=CONCAT(${h.draw ?? 0},&quot;/&quot;,${h.weight_lb ?? 0})">
            <strong>${h.draw ?? "-"}檔</strong>
            <div class="horse-sub-line">${h.weight_lb ?? "-"}磅</div>
          </td>
          <td class="cell-rating col-mobile-hide" data-label="評分" data-excel-col="E" data-excel-fx="=${h.rating?.current ?? 0}${typeof h.rating?.diff_from_last_win === "number" ? `-${h.rating.last_win_rating}` : ""}">${renderRatingCell(h.rating)}</td>
          <td class="cell-form col-mobile-hide" data-label="近 6 仗" data-excel-col="F" data-excel-fx="${escapeHtml(formPlain)}">${renderFormStrip(h.recent_runs)}</td>
          <td class="cell-style col-mobile-hide" data-label="跑法" data-excel-col="G" data-excel-fx="${escapeHtml(style.label)}">
            <span class="tag ${getStyleClass(style.code)}">${escapeHtml(style.label)}</span>
          </td>
          <td class="cell-going col-mobile-hide" data-label="擅長場地" data-excel-col="H" data-excel-fx="${escapeHtml(h.going_stats?.specialty_label || "樣本不足")}">${renderGoingCell(h.going_stats)}</td>
          <td class="col-odds cell-odds" data-label="賠率＋走勢" data-excel-col="I" data-excel-fx="${winOddsDisplay !== "--" ? winOddsDisplay : "N/A"}">
            <div class="odds-readonly-win num">
              <strong class="odds-win-val">${winOddsDisplay}</strong>
              ${renderOddsSparklineSvg(h, 44, 16)}
              ${dropBadgeHtml}
            </div>
            <div class="pla-odds-line num">
              位 <strong>${plaVal ?? "--"}</strong>
              ${!h.scratched ? `<button type="button" class="btn-quick-bet" data-quick-bet="${h.saddle_no}" title="快速加入個人模擬／實戰注單">+記注</button>` : ""}
            </div>
          </td>
          <td class="col-num cell-prob" data-label="模型勝率" data-excel-col="J" data-excel-fx="=ROUND(MODEL_PROB(E${excelRowNum}:H${excelRowNum}),4)">
            <div class="prob-cell num">
              <strong>${formatPct(item.winProb)}</strong>
              <div class="prob-bar-bg">
                <div class="prob-bar-fill" style="width:${probWidth.toFixed(0)}%"></div>
              </div>
            </div>
          </td>
          <td class="col-num cell-fair col-mobile-hide" data-label="合理賠率" data-excel-col="K" data-excel-fx="=ROUND(1/J${excelRowNum},1)">
            <strong>${item.fairOdds ? item.fairOdds.toFixed(1) : "--"}</strong>
          </td>
          <td class="col-ev cell-ev" data-label="值博率 (EV)" data-excel-col="L" data-excel-fx="=ROUND(EV_CALC(I${excelRowNum},J${excelRowNum}),2)">
            <div class="ev-value num ${evCls}">${formatEv(item.ev)}</div>
            ${evDeltaHtml}
            <div class="ev-sub">${evSubText}</div>
          </td>
          <td class="col-mobile-only cell-mobile-tags" data-label="核心標籤">
            <div class="mobile-tags-stack">${mobileCoreTagsHtml || `<span class="drawer-muted">--</span>`}</div>
          </td>
        </tr>
      `;

      const drawerHtml = isExpanded
        ? renderHorseDetailDrawer({
            item,
            goingCategory,
            weights,
            canViewWeights,
            useDynamicModule,
            badges: prioritizedBadges,
          })
        : "";

      return mainRowHtml + drawerHtml;
    })
    .join("");

  // 綁定對比勾選與快速記注事件（阻止冒泡以免誤開合明細抽屜）
  tbody.querySelectorAll(".compare-checkbox").forEach((cb) => {
    cb.addEventListener("click", (e) => e.stopPropagation());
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

  // 點擊馬匹列展開／收合單駒明細抽屜
  if (typeof onToggleExpand === "function") {
    tbody.querySelectorAll("tr.horse-main-row").forEach((tr) => {
      tr.addEventListener("click", (e) => {
        if (e.target.closest(".compare-checkbox, .btn-quick-bet, input, button")) return;
        const isStealth = document.body.classList.contains("excel-stealth");
        // 扮工模式下：點擊展開箭頭才切換抽屜，避免單擊儲存格選取時頻繁跳動
        if (isStealth && !e.target.closest(".row-expand-chevron")) return;
        const saddle = Number(tr.dataset.saddle);
        onToggleExpand(saddle);
      });

      tr.addEventListener("dblclick", (e) => {
        if (!document.body.classList.contains("excel-stealth")) return;
        if (e.target.closest(".compare-checkbox, .btn-quick-bet, input, button")) return;
        const saddle = Number(tr.dataset.saddle);
        onToggleExpand(saddle);
      });
    });
  }
}
