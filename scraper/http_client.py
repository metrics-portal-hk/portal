"""HKJC 合規 HTTP 請求客戶端：強制 1.5-3 秒隨機延遲、指數退避重試、本地分級快取與 Playwright 備援。"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from scraper.config import (
    CACHE_DIR,
    CACHE_TTL,
    DEFAULT_HEADERS,
    MAX_DELAY_SEC,
    MAX_RETRIES,
    MIN_DELAY_SEC,
    REQUEST_TIMEOUT_SEC,
    RETRY_BACKOFF_BASE_SEC,
)

logger = logging.getLogger(__name__)


class HKJCClient:
    """封裝對香港賽馬會網站的所有請求，確保速率限制、重試與本地快取規範。"""

    def __init__(
        self,
        cache_dir: Path = CACHE_DIR,
        min_delay: float = MIN_DELAY_SEC,
        max_delay: float = MAX_DELAY_SEC,
        max_retries: int = MAX_RETRIES,
        force_refresh: bool = False,
        use_playwright_fallback: bool = True,
    ) -> None:
        if min_delay < 1.5:
            raise ValueError("依據專案規範，隨機延遲下限不得低於 1.5 秒。")
        if max_delay < min_delay:
            raise ValueError("max_delay 必須大於或等於 min_delay。")

        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.max_retries = max_retries
        self.force_refresh = force_refresh
        self.use_playwright_fallback = use_playwright_fallback

        self._last_request_ts: float = 0.0
        self._client = httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=REQUEST_TIMEOUT_SEC,
            follow_redirects=True,
            http2=False,
        )
        self._pw = None
        self._browser = None
        self.request_count = 0
        self.cache_hits = 0

    def close(self) -> None:
        """釋放 HTTP 與 Playwright 資源。"""
        self._client.close()
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None

    def __enter__(self) -> "HKJCClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _build_cache_path(
        self,
        category: str,
        url: str,
        params: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        ext: str = "html",
    ) -> Path:
        key_payload = json.dumps(
            {"url": url, "params": params or {}, "body": body or {}},
            sort_keys=True,
            ensure_ascii=False,
        )
        digest = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:20]
        cat_dir = self.cache_dir / category
        cat_dir.mkdir(parents=True, exist_ok=True)
        return cat_dir / f"{digest}.{ext}"

    def _read_cache(self, path: Path, ttl_sec: int) -> Optional[str]:
        if self.force_refresh or not path.exists():
            return None
        age = time.time() - path.stat().st_mtime
        if age <= ttl_sec:
            self.cache_hits += 1
            logger.debug("快取命中 (%s, %.0fs/%ds)", path.name, age, ttl_sec)
            return path.read_text(encoding="utf-8")
        return None

    def _write_cache(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _throttle(self) -> float:
        """每次對外網路請求之間強制加入 1.5 至 3.0 秒隨機延遲。"""
        delay = random.uniform(self.min_delay, self.max_delay)
        if self._last_request_ts > 0:
            elapsed = time.time() - self._last_request_ts
            remaining = delay - elapsed
            if remaining > 0:
                logger.debug("速率限制等待 %.2f 秒...", remaining)
                time.sleep(remaining)
        self._last_request_ts = time.time()
        return delay

    def fetch_html(
        self,
        url: str,
        category: str = "racecard",
        params: Optional[dict[str, Any]] = None,
        ttl_sec: Optional[int] = None,
        require_selector: Optional[str] = None,
    ) -> str:
        """抓取 HTML 頁面（支援快取、隨機延遲、錯誤重試與 Playwright 動態渲染備援）。"""
        ttl = ttl_sec if ttl_sec is not None else CACHE_TTL.get(category, 3600)
        cache_path = self._build_cache_path(category, url, params=params, ext="html")
        cached = self._read_cache(cache_path, ttl)
        if cached is not None:
            return cached

        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                self._throttle()
                self.request_count += 1
                resp = self._client.get(url, params=params)
                if resp.status_code == 404:
                    raise httpx.HTTPStatusError(
                        "HTTP 404 Not Found",
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"暫時性 HTTP 錯誤 {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                html = resp.text

                # 若頁面屬於前端 JS 動態渲染（找不到必要內容），切換 Playwright 渲染備援
                if (
                    self.use_playwright_fallback
                    and require_selector
                    and require_selector not in html
                ):
                    logger.info(
                        "頁面 %s 未包含預期內容 '%s'，嘗試以 Playwright 渲染...",
                        url,
                        require_selector,
                    )
                    rendered = self._fetch_html_playwright(url, params=params)
                    if rendered:
                        html = rendered

                self._write_cache(cache_path, html)
                return html
            except httpx.HTTPStatusError as exc:
                last_err = exc
                if exc.response is not None and exc.response.status_code == 404:
                    break
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)

        # 若 httpx 多次失敗且允許 Playwright，最後嘗試一次瀏覽器抓取
        if self.use_playwright_fallback:
            try:
                rendered = self._fetch_html_playwright(url, params=params)
                if rendered:
                    self._write_cache(cache_path, rendered)
                    return rendered
            except Exception as pw_exc:
                logger.warning("Playwright 備援亦失敗：%s", pw_exc)

        raise RuntimeError(f"無法抓取頁面 {url}（已重試 {self.max_retries} 次）：{last_err}")

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        category: str = "odds",
        ttl_sec: Optional[int] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """發送 JSON / GraphQL POST 請求（含快取、隨機延遲與錯誤重試）。"""
        ttl = ttl_sec if ttl_sec is not None else CACHE_TTL.get(category, 60)
        cache_path = self._build_cache_path(category, url, body=payload, ext="json")
        cached = self._read_cache(cache_path, ttl)
        if cached is not None:
            return json.loads(cached)

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://bet.hkjc.com",
            "Referer": "https://bet.hkjc.com/",
        }
        if extra_headers:
            headers.update(extra_headers)

        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                self._throttle()
                self.request_count += 1
                resp = self._client.post(url, json=payload, headers=headers)
                if resp.status_code == 404:
                    raise httpx.HTTPStatusError(
                        "HTTP 404 Not Found",
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"暫時性 HTTP 錯誤 {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                data = resp.json()
                self._write_cache(cache_path, json.dumps(data, ensure_ascii=False))
                return data
            except httpx.HTTPStatusError as exc:
                last_err = exc
                if exc.response is not None and exc.response.status_code in (400, 404):
                    break
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "GET JSON 請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "JSON 請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)

        raise RuntimeError(f"無法取得 JSON 資料 {url}：{last_err}")

    def get_json(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        category: str = "odds",
        ttl_sec: Optional[int] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """發送 JSON / GraphQL GET 請求（含 1.5-3 秒隨機延遲、錯誤重試與本地快取）。"""
        ttl = ttl_sec if ttl_sec is not None else CACHE_TTL.get(category, 60)
        cache_path = self._build_cache_path(category, url, params=params, ext="json")
        cached = self._read_cache(cache_path, ttl)
        if cached is not None:
            return json.loads(cached)

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "application/json",
            "Origin": "https://bet.hkjc.com",
            "Referer": "https://bet.hkjc.com/",
        }
        if extra_headers:
            headers.update(extra_headers)

        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                self._throttle()
                self.request_count += 1
                resp = self._client.get(url, params=params, headers=headers)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"暫時性 HTTP 錯誤 {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                data = resp.json()
                self._write_cache(cache_path, json.dumps(data, ensure_ascii=False))
                return data
            except httpx.HTTPStatusError as exc:
                last_err = exc
                if exc.response is not None and exc.response.status_code in (400, 404):
                    break
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "GET JSON 請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8)
                    logger.warning(
                        "GET JSON 請求失敗 (%s) 第 %d/%d 次，%.1f 秒後重試：%s",
                        url,
                        attempt,
                        self.max_retries,
                        backoff,
                        exc,
                    )
                    time.sleep(backoff)

        raise RuntimeError(f"無法取得 GET JSON 資料 {url}：{last_err}")

    def _fetch_html_playwright(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
    ) -> str:
        """使用 Playwright Headless Chromium 渲染動態網頁。"""
        from playwright.sync_api import sync_playwright

        full_url = str(httpx.URL(url, params=params))
        self._throttle()
        if self._pw is None:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)

        context = self._browser.new_context(
            user_agent=DEFAULT_HEADERS["User-Agent"],
            locale="zh-HK",
        )
        page = context.new_page()
        try:
            page.goto(full_url, wait_until="networkidle", timeout=int(REQUEST_TIMEOUT_SEC * 1000))
            return page.content()
        finally:
            context.close()
