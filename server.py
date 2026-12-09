"""HKJC 本地儀表板伺服器：提供靜態檔案託管與 POST /api/fetch 背景觸發獨立爬蟲模組。

啟動方式：
    py server.py              # 預設監聽 http://localhost:8000
    py server.py --port 8080  # 自訂埠號
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent

ALLOWED_MODES: dict[str, list[str]] = {
    "odds-only": [sys.executable, "scraper/fetch_hkjc.py", "--odds-only"],
    "results-only": [sys.executable, "-m", "scraper.run", "--results-only"],
    "full": [sys.executable, "-m", "scraper.run"],
}


class FetchJobManager:
    """管理本地背景爬蟲任務，確保同一時間只執行一項爬蟲作業並提供狀態查詢。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "status": "idle",
            "job_id": None,
            "mode": None,
            "started_at": None,
            "finished_at": None,
            "exit_code": None,
            "last_line": "",
            "error": None,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start_job(self, mode: str) -> tuple[bool, dict[str, Any]]:
        if mode not in ALLOWED_MODES:
            raise ValueError(f"不支援的提取模式：{mode}")

        with self._lock:
            if self._state["status"] == "running":
                return False, dict(self._state)

            job_id = uuid.uuid4().hex[:10]
            self._state = {
                "status": "running",
                "job_id": job_id,
                "mode": mode,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "exit_code": None,
                "last_line": f"已啟動爬蟲（模式：{mode}）...",
                "error": None,
            }
            snapshot = dict(self._state)

        thread = threading.Thread(target=self._run_subprocess, args=(job_id, mode), daemon=True)
        thread.start()
        return True, snapshot

    def _run_subprocess(self, job_id: str, mode: str) -> None:
        cmd = ALLOWED_MODES[mode]
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            last_nonempty = ""
            if proc.stdout is not None:
                for line in proc.stdout:
                    cleaned = line.strip()
                    if cleaned:
                        last_nonempty = cleaned
                        with self._lock:
                            if self._state["job_id"] == job_id:
                                self._state["last_line"] = cleaned

            rc = proc.wait()
            with self._lock:
                if self._state["job_id"] == job_id:
                    self._state["exit_code"] = rc
                    self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                    if rc == 0:
                        self._state["status"] = "completed"
                        self._state["last_line"] = last_nonempty or "數據提取完成"
                    else:
                        self._state["status"] = "failed"
                        self._state["error"] = last_nonempty or f"爬蟲異常結束（exit code {rc}）"
        except Exception as exc:
            with self._lock:
                if self._state["job_id"] == job_id:
                    self._state["status"] = "failed"
                    self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                    self._state["error"] = str(exc)


JOB_MANAGER = FetchJobManager()


class HKJCDashboardHandler(SimpleHTTPRequestHandler):
    """同時提供靜態檔案與本地 /api/fetch 端點。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(PROJECT_ROOT), **kwargs)

    def end_headers(self) -> None:
        # 避免 data/*.json 被瀏覽器舊快取卡住
        if self.path.startswith("/data/") or self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/api/fetch/status":
            self._send_json(HTTPStatus.OK, JOB_MANAGER.get_status())
            return
        super().do_GET()

    def do_POST(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path != "/api/fetch":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到端點"})
            return

        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "請求 JSON 格式不正確"})
            return

        mode = str(body.get("mode") or "odds-only").strip()
        if mode not in ALLOWED_MODES:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"不支援的模式 '{mode}'，僅支援 odds-only / results-only / full"},
            )
            return

        started, status_obj = JOB_MANAGER.start_job(mode)
        if not started:
            self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有提取任務執行中，請稍候完成。", **status_obj},
            )
            return

        self._send_json(HTTPStatus.ACCEPTED, {"ok": True, **status_obj})


def run_server(host: str = "0.0.0.0", port: int = 8000) -> None:
    httpd = ThreadingHTTPServer((host, port), HKJCDashboardHandler)
    print(f"HKJC 數據儀表板伺服器已啟動：http://localhost:{port}/web/")
    print("支援本地端 POST /api/fetch（odds-only / results-only / full）與 GET /api/fetch/status")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n伺服器已停止。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HKJC 本地儀表板與數據提取伺服器")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="監聽位址（預設 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8000, help="監聽埠號（預設 8000）")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)
