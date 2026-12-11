/**
 * 三級權限前端登入鎖（SHA-256 + 隨機鹽值雜湊驗證，嚴禁明文帳密）
 * - admin：開放全部功能、近 16 天全部賽馬日、8 維權重百分比、手動提取數據與重設 Token
 * - standard：開放近 2 個賽馬日查看；隱藏所有權重百分比、管理按鈕
 * - preview（免登入訪客預覽）：僅開放最新 1 個賽馬日第 1 與第 2 場數據，隱藏權重與管理按鈕
 */

import {
  logAccessEvent,
  logSessionResumeOnce,
  prefetchClientIp,
  resetSessionResumeFlag,
} from "./access_logger.js?v=20261211h";

export const AUTH_SIGNIN_TITLE = "Workspace Portal - Sign In";
const AUTH_STORAGE_KEY = "hkjc_portal_auth_v1";
const REMEMBER_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const SESSION_TTL_MS = 24 * 60 * 60 * 1000;

// 僅儲存加密鹽值、SHA-256 雜湊與權限角色
const AUTH_ACCOUNTS = [
  {
    role: "admin",
    salt: "42765d48a445075d3f3741fd0dfe4e2f",
    hash: "6eca6eae61b49146f8b053f9ff9d5c9f58cfa05eb7894d43d3f38a7d11cfe7ce",
  },
  {
    role: "standard",
    salt: "87644c8c8fc20cab0afc90969999c5b5",
    hash: "022928b2fe9c42539ba9815ff616dfc1f4a85dc07fbc42e2a5f9d38dd661ed0e",
  },
];

export function getRoleCapabilities(role) {
  if (role === "admin") {
    return {
      role: "admin",
      label: "完整管理",
      canViewWeights: true,
      canViewAllRacedays: true,
      maxAllowedRacedays: Infinity,
      canManageData: true,
      maxAllowedRaceNo: Infinity,
    };
  }
  if (role === "preview") {
    return {
      role: "preview",
      label: "訪客預覽",
      canViewWeights: false,
      canViewAllRacedays: false,
      maxAllowedRacedays: 1,
      canManageData: false,
      maxAllowedRaceNo: 2,
    };
  }
  return {
    role: "standard",
    label: "一般會員",
    canViewWeights: false,
    canViewAllRacedays: false,
    maxAllowedRacedays: 2,
    canManageData: false,
    maxAllowedRaceNo: Infinity,
  };
}

async function sha256Hex(text) {
  const bytes = new TextEncoder().encode(text);
  const digest = await window.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export async function verifyCredentials(username, password) {
  const u = String(username || "").trim();
  const p = String(password || "");
  if (!u || !p) return null;

  for (const acc of AUTH_ACCOUNTS) {
    const computed = await sha256Hex(`${acc.salt}:${u}:${p}`);
    if (computed === acc.hash) {
      return acc.role;
    }
  }
  return null;
}

function readStoredSession() {
  for (const store of [window.localStorage, window.sessionStorage]) {
    try {
      const raw = store.getItem(AUTH_STORAGE_KEY);
      if (!raw) continue;
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.role || !parsed.expiresAt) {
        store.removeItem(AUTH_STORAGE_KEY);
        continue;
      }
      if (Date.now() > Number(parsed.expiresAt)) {
        store.removeItem(AUTH_STORAGE_KEY);
        continue;
      }
      if (parsed.role === "admin" || parsed.role === "standard" || parsed.role === "preview") {
        const defaultAcct = parsed.role === "preview" ? "guest" : parsed.role;
        const acct = typeof parsed.acct === "string" && parsed.acct.trim() ? parsed.acct.trim() : defaultAcct;
        return { role: parsed.role, acct };
      }
    } catch {
      // 略過儲存讀取異常
    }
  }
  return null;
}

function writeStoredSession(role, remember7Days, acct = "") {
  clearStoredSession();
  const useLocal = Boolean(remember7Days) && role !== "preview";
  const cleanAcct = String(acct || "").trim().slice(0, 80) || (role === "preview" ? "guest" : role);
  const payload = JSON.stringify({
    role,
    acct: cleanAcct,
    issuedAt: Date.now(),
    expiresAt: Date.now() + (useLocal ? REMEMBER_TTL_MS : SESSION_TTL_MS),
  });
  try {
    const targetStore = useLocal ? window.localStorage : window.sessionStorage;
    targetStore.setItem(AUTH_STORAGE_KEY, payload);
  } catch {
    // 略過儲存配額異常
  }
}

export function clearStoredSession() {
  try {
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // ignore
  }
  try {
    window.sessionStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // ignore
  }
}

export function initAuthController({ onAuthenticated, onLoggedOut }) {
  const overlayEl = document.getElementById("authGateOverlay");
  const formEl = document.getElementById("authLoginForm");
  const userInput = document.getElementById("authUsername");
  const pwdInput = document.getElementById("authPassword");
  const togglePwdBtn = document.getElementById("authTogglePwd");
  const rememberCheck = document.getElementById("authRememberCheck");
  const submitBtn = document.getElementById("authSubmitBtn");
  const previewBtn = document.getElementById("authPreviewBtn");
  const errEl = document.getElementById("authErrorBox");
  const authActionBtn = document.getElementById("authActionBtn");
  const excelAuthActionBtn = document.getElementById("excelAuthActionBtn");
  const roleBadgeEl = document.getElementById("authRoleBadge");

  let currentRole = null;
  let currentAccount = "";

  // 背景預先查詢並快取公開 IP（1500ms 上限），避免後續事件等待
  prefetchClientIp();

  function setError(msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.classList.toggle("hidden", !msg);
  }

  function applyRoleChrome(role) {
    const caps = getRoleCapabilities(role);
    document.body.classList.toggle("role-hide-weights", !caps.canViewWeights);
    document.body.classList.toggle("role-no-manage", !caps.canManageData);

    const btnText = role === "preview" ? "切換／登入帳號" : "登出";
    const btnTitle =
      role === "preview"
        ? "返回登入畫面以切換完整或一般帳號"
        : "登出目前帳號並返回登入頁面";

    if (authActionBtn) {
      authActionBtn.textContent = btnText;
      authActionBtn.title = btnTitle;
    }
    if (excelAuthActionBtn) {
      excelAuthActionBtn.textContent = btnText;
      excelAuthActionBtn.title = btnTitle;
    }
    if (roleBadgeEl) {
      roleBadgeEl.textContent = `角色：${caps.label}`;
      roleBadgeEl.className = `meta-text auth-role-text role-${caps.role}`;
    }
  }

  function lockToSignIn({ emitLogout = false } = {}) {
    if (emitLogout && currentRole) {
      const logoutAcct = currentAccount || (currentRole === "preview" ? "guest" : currentRole);
      // 必須在移除 stealth 樣式前紀錄，以正確保留 [stealth] 頁面標記
      logAccessEvent("logout", currentRole, logoutAcct);
    }
    if (emitLogout) {
      resetSessionResumeFlag();
    }
    currentRole = null;
    currentAccount = "";
    clearStoredSession();
    document.body.classList.add("auth-locked");
    document.body.classList.remove("role-hide-weights", "role-no-manage");
    document.documentElement.classList.remove("excel-stealth-preload");
    document.title = AUTH_SIGNIN_TITLE;
    if (overlayEl) overlayEl.classList.remove("hidden");
    setError("");
    if (pwdInput) pwdInput.value = "";
    if (typeof onLoggedOut === "function") {
      onLoggedOut();
    }
    if (userInput) userInput.focus();
  }

  function unlockWithRole(role, acct = "") {
    currentRole = role;
    currentAccount = String(acct || "").trim() || (role === "preview" ? "guest" : role);
    document.body.classList.remove("auth-locked");
    if (overlayEl) overlayEl.classList.add("hidden");
    setError("");
    applyRoleChrome(role);
    if (typeof onAuthenticated === "function") {
      onAuthenticated(getRoleCapabilities(role));
    }
  }

  if (togglePwdBtn && pwdInput) {
    togglePwdBtn.addEventListener("click", () => {
      const nextShow = pwdInput.type === "password";
      pwdInput.type = nextShow ? "text" : "password";
      togglePwdBtn.textContent = nextShow ? "隱藏" : "顯示";
      togglePwdBtn.setAttribute("aria-label", nextShow ? "隱藏密碼" : "顯示密碼");
    });
  }

  if (formEl) {
    formEl.addEventListener("submit", async (e) => {
      e.preventDefault();
      setError("");
      if (submitBtn) submitBtn.disabled = true;
      try {
        const enteredUser = String(userInput?.value || "").trim();
        const matchedRole = await verifyCredentials(enteredUser, pwdInput?.value);
        if (!matchedRole) {
          setError("帳號或密碼錯誤，請重新確認。");
          if (pwdInput) {
            pwdInput.focus();
            pwdInput.select();
          }
          logAccessEvent("login_failed", "unknown", enteredUser);
          return;
        }
        writeStoredSession(matchedRole, Boolean(rememberCheck?.checked), enteredUser);
        unlockWithRole(matchedRole, enteredUser);
        logAccessEvent("login_success", matchedRole, enteredUser);
      } catch (err) {
        setError(`驗證程序發生錯誤：${err.message || "請使用支援 WebCrypto 的瀏覽器開啟"}`);
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  if (previewBtn) {
    previewBtn.addEventListener("click", () => {
      writeStoredSession("preview", false, "guest");
      unlockWithRole("preview", "guest");
      logAccessEvent("guest_preview", "preview", "guest");
    });
  }

  [authActionBtn, excelAuthActionBtn].forEach((btn) => {
    if (btn) {
      btn.addEventListener("click", () => lockToSignIn({ emitLogout: true }));
    }
  });

  // 啟動時檢查是否已有有效登入階段
  const existingSession = readStoredSession();
  if (existingSession) {
    unlockWithRole(existingSession.role, existingSession.acct);
    logSessionResumeOnce(existingSession.role, existingSession.acct);
  } else {
    lockToSignIn({ emitLogout: false });
  }

  return {
    getCurrentRole: () => currentRole,
    logout: () => lockToSignIn({ emitLogout: true }),
  };
}
