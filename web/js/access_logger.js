/**
 * Google Sheets 靜默訪問與登入紀錄模組（非阻塞 Fire-and-forget）
 * - 嚴禁記錄或傳送任何密碼明文（正確或錯誤密碼皆不接觸）
 * - IP 查詢以 AbortController 限制最多等候 1500ms 並快取於 sessionStorage
 * - session_resume 透過 sessionStorage 標記確保同分頁多次重整僅記錄 1 次
 */

export const ACCESS_LOG_ENDPOINT =
  "https://script.google.com/macros/s/AKfycbz2pHRTQCNKyvwS2ZlAv9nD8h0-rXwaobW30QIQgIL1_vCm5x78XDVF27MQsvmjAUUvQA/exec";

const IP_API_URL = "https://api.ipify.org?format=json";
const IP_CACHE_KEY = "portal_client_ip_v1";
const RESUME_LOGGED_KEY = "portal_resume_logged";
const IP_TIMEOUT_MS = 1500;

let inFlightIpPromise = null;

function parseDeviceInfo(ua = typeof navigator !== "undefined" ? navigator.userAgent : "") {
  const s = String(ua || "");
  let os = "Unknown OS";
  if (/iPhone/i.test(s)) os = "iPhone";
  else if (/iPad/i.test(s)) os = "iPad";
  else if (/Android/i.test(s)) os = "Android";
  else if (/Windows/i.test(s)) os = "Windows";
  else if (/Macintosh|Mac OS X/i.test(s)) os = "macOS";
  else if (/Linux/i.test(s)) os = "Linux";

  let browser = "Browser";
  if (/Edg\//i.test(s)) browser = "Edge";
  else if (/OPR\//i.test(s) || /Opera/i.test(s)) browser = "Opera";
  else if (/Firefox\//i.test(s)) browser = "Firefox";
  else if (/Chrome\//i.test(s) && !/Edg\//i.test(s)) browser = "Chrome";
  else if (/Safari\//i.test(s) && !/Chrome\//i.test(s)) browser = "Safari";

  return `${os} / ${browser}`.slice(0, 120);
}

function getScreenResolution() {
  try {
    const w = window.screen?.width || 0;
    const h = window.screen?.height || 0;
    return `${w}x${h}`;
  } catch {
    return "0x0";
  }
}

function getCurrentPageLabel() {
  try {
    const path = window.location?.pathname || "/";
    const isStealth = document.body?.classList?.contains("excel-stealth");
    return isStealth ? `${path} [stealth]` : path;
  } catch {
    return "/";
  }
}

async function fetchClientIp() {
  try {
    const cached = window.sessionStorage?.getItem(IP_CACHE_KEY);
    if (cached) return cached;
  } catch {
    // 略過 sessionStorage 例外
  }

  if (inFlightIpPromise) return inFlightIpPromise;

  inFlightIpPromise = (async () => {
    let timerId = null;
    try {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      if (controller) {
        timerId = setTimeout(() => {
          try {
            controller.abort();
          } catch {
            // ignore
          }
        }, IP_TIMEOUT_MS);
      }
      const resp = await fetch(IP_API_URL, {
        method: "GET",
        signal: controller ? controller.signal : undefined,
        cache: "no-store",
      });
      if (!resp || !resp.ok) return "unavailable";
      const data = await resp.json().catch(() => null);
      const ip = typeof data?.ip === "string" ? data.ip.trim() : "";
      if (!ip) return "unavailable";
      try {
        window.sessionStorage?.setItem(IP_CACHE_KEY, ip);
      } catch {
        // ignore storage quota errors
      }
      return ip;
    } catch {
      return "unavailable";
    } finally {
      if (timerId) clearTimeout(timerId);
      inFlightIpPromise = null;
    }
  })();

  return inFlightIpPromise;
}

export function prefetchClientIp() {
  try {
    fetchClientIp().catch(() => "unavailable");
  } catch {
    // 靜默略過
  }
}

/**
 * 背景非同步寫入 Google Sheets 訪問紀錄（完全不阻塞登入與介面切換）
 */
export function logAccessEvent(eventName, roleName, accountName) {
  try {
    const device = parseDeviceInfo();
    const screen = getScreenResolution();
    const page = getCurrentPageLabel();
    const cleanRole = String(roleName || "unknown");
    const cleanAccount =
      String(accountName || "")
        .trim()
        .slice(0, 80) || (cleanRole === "preview" ? "guest" : "unknown");

    (async () => {
      try {
        const resolvedIp = await fetchClientIp();
        const payload = {
          event: String(eventName || "unknown"),
          role: cleanRole,
          username: cleanAccount,
          device,
          screen,
          ip: resolvedIp || "unavailable",
          page,
        };
        await fetch(ACCESS_LOG_ENDPOINT, {
          method: "POST",
          mode: "no-cors",
          keepalive: true,
          headers: { "Content-Type": "text/plain;charset=utf-8" },
          body: JSON.stringify(payload),
        });
      } catch {
        // 離線、廣告攔截器或端點異常時靜默失敗，絕不報錯
      }
    })();
  } catch {
    // 靜默失敗
  }
}

export function logSessionResumeOnce(roleName, accountName) {
  try {
    if (window.sessionStorage?.getItem(RESUME_LOGGED_KEY) === "1") {
      return;
    }
    window.sessionStorage?.setItem(RESUME_LOGGED_KEY, "1");
    logAccessEvent("session_resume", roleName, accountName);
  } catch {
    // 即使 sessionStorage 不可用仍不阻塞畫面
  }
}

export function resetSessionResumeFlag() {
  try {
    window.sessionStorage?.removeItem(RESUME_LOGGED_KEY);
  } catch {
    // ignore
  }
}
