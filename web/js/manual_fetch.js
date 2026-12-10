/**
 * 手動提取數據控制器：
 * - 本地／區網環境：呼叫 POST /api/fetch 並輪詢 GET /api/fetch/status
 * - GitHub Pages 線上環境：讀取 localStorage['gh_pat']（無硬編碼），觸發 GitHub Actions workflow_dispatch 並每 15 秒輪詢完成狀態
 */

const GH_PAT_STORAGE_KEY = "gh_pat";
const GH_OWNER = "metrics-portal-hk";
const GH_REPO = "portal";
const GH_WORKFLOW_FILE = "hkjc-auto-update.yml";
const GH_BRANCH = "main";

const FIXED_FETCH_MODE = "odds-only";
const FIXED_MODE_LABEL = "更新即時賠率";

/**
 * 判斷目前頁面是否運行於本地伺服器或區網 IP
 */
export function isLocalEnvironment(hostname = window.location.hostname) {
  const h = (hostname || "").toLowerCase();
  if (!h || h === "localhost" || h === "127.0.0.1" || h === "::1" || h.endsWith(".local")) {
    return true;
  }
  if (h.startsWith("192.168.") || h.startsWith("10.")) return true;
  if (/^172\.(1[6-9]|2\d|3[0-1])\./.test(h)) return true;
  return false;
}

export function getSavedGhPat() {
  try {
    return (localStorage.getItem(GH_PAT_STORAGE_KEY) || "").trim();
  } catch {
    return "";
  }
}

export function saveGhPat(token) {
  const clean = String(token || "").trim();
  if (clean) {
    localStorage.setItem(GH_PAT_STORAGE_KEY, clean);
  } else {
    localStorage.removeItem(GH_PAT_STORAGE_KEY);
  }
}

export function clearGhPat() {
  try {
    localStorage.removeItem(GH_PAT_STORAGE_KEY);
  } catch {
    // 略過
  }
}

export function initManualFetchController({
  fetchBtnEl,
  tokenBtnEl,
  modalEl,
  tokenInputEl,
  tokenSaveBtnEl,
  tokenClearBtnEl,
  tokenCancelBtnEl,
  tokenErrorEl,
  onStatus,
  onDataUpdated,
}) {
  const localMode = isLocalEnvironment();
  let isBusy = false;
  let pollTimer = null;
  let pendingTriggerAfterToken = false;

  function setBusyState(busy, label = FIXED_MODE_LABEL) {
    isBusy = busy;
    if (fetchBtnEl) {
      fetchBtnEl.disabled = busy;
      fetchBtnEl.textContent = label;
    }
  }

  function updateTokenButtonLabel() {
    if (!tokenBtnEl) return;
    if (localMode) {
      tokenBtnEl.classList.add("hidden");
      return;
    }
    tokenBtnEl.classList.remove("hidden");
    const hasToken = Boolean(getSavedGhPat());
    tokenBtnEl.textContent = hasToken ? "重設 Token" : "設定 Token";
    tokenBtnEl.title = hasToken
      ? "已儲存 GitHub Token（僅存於本機瀏覽器），點擊修改或清除"
      : "設定 GitHub Personal Access Token 以觸發雲端提取";
  }

  function openTokenModal(triggerOnSave = false, errMsg = "") {
    pendingTriggerAfterToken = triggerOnSave;
    tokenInputEl.value = getSavedGhPat();
    tokenErrorEl.textContent = errMsg;
    tokenErrorEl.classList.toggle("hidden", !errMsg);
    modalEl.classList.remove("hidden");
    tokenInputEl.focus();
  }

  function closeTokenModal() {
    pendingTriggerAfterToken = false;
    modalEl.classList.add("hidden");
    tokenErrorEl.textContent = "";
    tokenErrorEl.classList.add("hidden");
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function triggerLocalFetch(mode = FIXED_FETCH_MODE) {
    const modeLabel = FIXED_MODE_LABEL;
    setBusyState(true, "更新賠率中...");
    onStatus(`正在本地背景執行「${modeLabel}」...`, "info");

    try {
      const resp = await fetch("/api/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });

      if (resp.status === 404 || resp.status === 501) {
        throw new Error("目前本地伺服器尚未啟用 /api/fetch，請改用「py server.py」啟動本地伺服器。");
      }

      const data = await resp.json().catch(() => ({}));
      if (!resp.ok && resp.status !== 409) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }

      stopPolling();
      pollTimer = setInterval(async () => {
        try {
          const stResp = await fetch(`/api/fetch/status?_t=${Date.now()}`, { cache: "no-store" });
          const st = await stResp.json();
          if (st.status === "running") {
            onStatus(`本地提取中（${modeLabel}）：${st.last_line || "處理中..."}`, "info");
          } else if (st.status === "completed") {
            stopPolling();
            setBusyState(false);
            await onDataUpdated();
            onStatus(`數據已更新（本地完成：${modeLabel}）`, "success");
          } else if (st.status === "failed") {
            stopPolling();
            setBusyState(false);
            onStatus(`本地提取失敗：${st.error || "請查看伺服器終端紀錄"}`, "error");
          }
        } catch (pollErr) {
          stopPolling();
          setBusyState(false);
          onStatus(`無法查詢本地提取進度：${pollErr.message}`, "error");
        }
      }, 3000);
    } catch (err) {
      setBusyState(false);
      onStatus(`觸發本地提取失敗：${err.message}`, "error");
    }
  }

  async function triggerGitHubActionsFetch(mode = FIXED_FETCH_MODE) {
    const token = getSavedGhPat();
    if (!token) {
      openTokenModal(true);
      return;
    }

    const modeLabel = FIXED_MODE_LABEL;
    setBusyState(true, "雲端觸發中...");
    onStatus(`正在透過 GitHub Actions 觸發「${modeLabel}」...`, "info");

    const dispatchTimeMs = Date.now();
    const dispatchUrl = `https://api.github.com/repos/${GH_OWNER}/${GH_REPO}/actions/workflows/${GH_WORKFLOW_FILE}/dispatches`;
    const ghHeaders = {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
    };

    try {
      const resp = await fetch(dispatchUrl, {
        method: "POST",
        headers: ghHeaders,
        body: JSON.stringify({
          ref: GH_BRANCH,
          inputs: { mode },
        }),
      });

      if (resp.status === 401 || resp.status === 403) {
        setBusyState(false);
        openTokenModal(true, "GitHub Token 無效或缺少 Actions 寫入權限（需勾選 workflow / actions:write），請重新輸入。");
        return;
      }

      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        throw new Error(errBody.message || `GitHub API 回傳 HTTP ${resp.status}`);
      }

      setBusyState(true, "雲端更新中（約 1–2 分鐘）...");
      onStatus(`已觸發雲端工作流程（${modeLabel}），將每 15 秒檢查進度，完成後自動重載數據...`, "info");

      let pollCount = 0;
      const maxPolls = 40; // 最長輪詢 10 分鐘
      stopPolling();

      pollTimer = setInterval(async () => {
        pollCount += 1;
        if (pollCount > maxPolls) {
          stopPolling();
          setBusyState(false);
          onStatus("雲端工作流程執行時間較長，請稍後點擊賠率時間旁的「↻」重新載入。", "info");
          return;
        }

        try {
          const runsUrl = `https://api.github.com/repos/${GH_OWNER}/${GH_REPO}/actions/workflows/${GH_WORKFLOW_FILE}/runs?branch=${GH_BRANCH}&per_page=5&_t=${Date.now()}`;
          const rResp = await fetch(runsUrl, { headers: ghHeaders, cache: "no-store" });
          if (!rResp.ok) return;

          const rData = await rResp.json();
          const runs = rData.workflow_runs || [];
          const matched = runs.find(
            (r) => new Date(r.created_at).getTime() >= dispatchTimeMs - 20000
          );
          if (!matched) return;

          if (matched.status !== "completed") {
            const stText = matched.status === "queued" ? "排隊中" : "執行中";
            onStatus(`雲端提取${stText}（${modeLabel}・已等待約 ${pollCount * 15} 秒）...`, "info");
            return;
          }

          stopPolling();
          setBusyState(false);

          if (matched.conclusion === "success") {
            onStatus("雲端工作流程已完成，正在載入最新賽馬數據...", "info");
            await onDataUpdated();
            onStatus(`數據已更新（雲端完成：${modeLabel}；若 GitHub Pages 快取尚未同步，可於 30 秒後再點「↻」重載）`, "success");
          } else {
            onStatus(
              `雲端提取未成功（狀態：${matched.conclusion || "failed"}），請至 GitHub Actions 查看紀錄。`,
              "error"
            );
          }
        } catch {
          // 單次網路抖動不中斷輪詢
        }
      }, 15000);
    } catch (err) {
      setBusyState(false);
      onStatus(`觸發雲端提取失敗：${err.message}`, "error");
    }
  }

  if (fetchBtnEl) {
    fetchBtnEl.addEventListener("click", () => {
      if (isBusy) return;
      if (localMode) {
        triggerLocalFetch(FIXED_FETCH_MODE);
      } else {
        triggerGitHubActionsFetch(FIXED_FETCH_MODE);
      }
    });
  }

  if (tokenBtnEl) {
    tokenBtnEl.addEventListener("click", () => openTokenModal(false));
  }

  tokenSaveBtnEl.addEventListener("click", () => {
    const val = tokenInputEl.value.trim();
    if (!val) {
      tokenErrorEl.textContent = "請貼上有效的 GitHub Personal Access Token。";
      tokenErrorEl.classList.remove("hidden");
      return;
    }
    saveGhPat(val);
    updateTokenButtonLabel();
    const shouldRun = pendingTriggerAfterToken;
    closeTokenModal();
    if (shouldRun && !isBusy) {
      triggerGitHubActionsFetch(FIXED_FETCH_MODE);
    } else {
      onStatus("已將 GitHub Token 安全儲存於本機瀏覽器 localStorage。", "success");
    }
  });

  tokenClearBtnEl.addEventListener("click", () => {
    clearGhPat();
    tokenInputEl.value = "";
    updateTokenButtonLabel();
    closeTokenModal();
    onStatus("已清除本機儲存的 GitHub Token。", "info");
  });

  tokenCancelBtnEl.addEventListener("click", closeTokenModal);
  modalEl.addEventListener("click", (e) => {
    if (e.target === modalEl) closeTokenModal();
  });

  updateTokenButtonLabel();
}
