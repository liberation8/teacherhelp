#!/usr/bin/env python3
"""WorkBuddy 原生通道验收用 loopback mock 服务（仅 127.0.0.1，不访问公网）。

模拟：
- GET  /v3/config                                    （CN 目录探测，返回空 data）
- GET  /v2/enterprises/personal/models               （模型目录）
- POST /v2/billing/meter/get-user-resource           （积分只读查询）
- POST /v2/chat/completions                          （SSE 流式对话 / 错误场景）
- POST /agenttool/v1/search                          （联网搜索 / 错误场景）
- POST /v2/plugin/auth/token/refresh                 （登录令牌刷新）
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FAKE_ACCESS_TOKEN = "acceptance-fake-wb-access-token-not-real"
FAKE_REFRESH_TOKEN = "acceptance-fake-wb-refresh-token-not-real"
FAKE_ACCOUNT_ID = "acceptancecnaccount001"
FAKE_ACCOUNT_UID = "acceptance-wb-uid-001"
FAKE_NICKNAME = "验收假账号"
FAKE_DOMAIN = "copilot.tencent.com"
REFRESH_ERROR_MARKER = "UPSTREAM_REFRESH_DETAIL_MARKER_42"

MODEL_PRO_ID = "wb-mock-pro"
MODEL_PRO_NAME = "Mock WorkBuddy Pro"
MODEL_FAST_ID = "wb-mock-fast"
MODEL_FAST_NAME = "Mock WorkBuddy Fast"
MODEL_FREE_ID = "wb-mock-free"
MODEL_FREE_NAME = "Mock WorkBuddy Free"

DEFAULT_CHUNKS = [
    "WorkBuddy 原生回答：",
    "光合作用把光能转化为化学能，",
    "并释放氧气。",
]


def write_fake_vault(vault_dir: str | Path) -> Path:
    """在临时 vault 写入一个纯测试自造的 CN 假账号 JSON，返回文件路径。"""
    root = Path(vault_dir)
    cn_dir = root / "cn"
    cn_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    payload = {
        "version": 1,
        "accountId": FAKE_ACCOUNT_ID,
        "refreshedAtMs": now * 1000,
        "auth": {
            "accessToken": FAKE_ACCESS_TOKEN,
            "refreshToken": FAKE_REFRESH_TOKEN,
            "expiresAt": now + 30 * 24 * 3600,
            "refreshExpiresAt": now + 60 * 24 * 3600,
            "lastRefreshTime": now,
            "domain": FAKE_DOMAIN,
        },
        "account": {"uid": FAKE_ACCOUNT_UID, "nickname": FAKE_NICKNAME},
    }
    path = cn_dir / f"{FAKE_ACCOUNT_ID}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class MockWorkBuddyServer:
    """Threaded 127.0.0.1 mock for the WorkBuddy proxy protocol."""

    def __init__(
        self,
        *,
        catalog_mode: str = "ok",
        credits_mode: str = "ok",
        chat_mode: str = "ok",
        chunks: list[str] | None = None,
        credit_usage: float = 1.5,
        first_token_delay: float = 0.05,
        chunk_delay: float = 0.02,
        model_name: str = MODEL_PRO_NAME,
        search_mode: str = "ok",
        search_results: list[dict[str, Any]] | None = None,
        refresh_mode: str = "ok",
    ) -> None:
        self.catalog_mode = catalog_mode
        self.credits_mode = credits_mode
        self.chat_mode = chat_mode
        self.chunk_list = list(chunks if chunks is not None else DEFAULT_CHUNKS)
        self.credit_usage = float(credit_usage)
        self.first_token_delay = float(first_token_delay)
        self.chunk_delay = float(chunk_delay)
        self.model_name = model_name
        self.search_mode = search_mode
        self.search_results: list[dict[str, Any]] = list(search_results or [])
        self.refresh_mode = refresh_mode

        self.chat_script: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.chat_requests: list[dict[str, Any]] = []
        self.catalog_requests: list[dict[str, Any]] = []
        self.credits_requests: list[dict[str, Any]] = []
        self.chat_modes_used: list[str] = []
        self.search_script: list[str] = []
        self.search_requests: list[dict[str, Any]] = []
        self.search_modes_used: list[str] = []
        self.refresh_script: list[str] = []
        self.refresh_requests: list[dict[str, Any]] = []
        self.refresh_modes_used: list[str] = []
        self.refresh_count = 0
        self.last_refreshed_access_token = ""
        self._lock = threading.Lock()

        server_self = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                try:
                    self._handle("GET")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            def do_POST(self) -> None:  # noqa: N802
                try:
                    self._handle("POST")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            def _read_body(self) -> bytes:
                length_text = self.headers.get("Content-Length", "0")
                try:
                    length = max(0, int(length_text))
                except (TypeError, ValueError):
                    length = 0
                return self.rfile.read(length) if length else b""

            def _handle(self, method: str) -> None:
                parsed = urlsplit(self.path)
                path = parsed.path.rstrip("/") or "/"
                raw_body = self._read_body() if method == "POST" else b""
                headers = {str(k).lower(): str(v) for k, v in self.headers.items()}
                body: Any = None
                if raw_body:
                    try:
                        body = json.loads(raw_body.decode("utf-8", errors="replace"))
                    except Exception:
                        body = None
                record = {
                    "method": method,
                    "path": path,
                    "headers": headers,
                    "body": body,
                    "raw_body": raw_body,
                }
                with server_self._lock:
                    server_self.requests.append(record)
                if path == "/v2/chat/completions":
                    with server_self._lock:
                        server_self.chat_requests.append(record)
                    server_self._handle_chat(self, record)
                elif path == "/agenttool/v1/search":
                    with server_self._lock:
                        server_self.search_requests.append(record)
                    server_self._handle_search(self, record)
                elif path == "/v2/plugin/auth/token/refresh":
                    with server_self._lock:
                        server_self.refresh_requests.append(record)
                    server_self._handle_refresh(self)
                elif path == "/v2/billing/meter/get-user-resource":
                    with server_self._lock:
                        server_self.credits_requests.append(record)
                    server_self._handle_credits(self)
                elif path in ("/v3/config", "/v2/enterprises/personal/models"):
                    with server_self._lock:
                        server_self.catalog_requests.append(record)
                    server_self._handle_catalog(self, path)
                else:
                    self._write_json(404, {"code": 404, "msg": "mock: not found"})

            def _send_json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(raw)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                self.close_connection = True

            def _write_json(self, status: int, payload: Any) -> None:
                self._send_json(status, payload)

            def _start_sse(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def _send_sse_data(self, payload: Any) -> None:
                if isinstance(payload, str):
                    data = payload
                else:
                    data = json.dumps(payload, ensure_ascii=False)
                self.wfile.write(("data: " + data + "\n\n").encode("utf-8"))
                self.wfile.flush()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._httpd.mock_server = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def _catalog_payload(self) -> dict[str, Any]:
        if self.catalog_mode == "empty":
            return {"code": 0, "data": {"models": [], "agents": [{"name": "cli", "models": []}]}}
        return {
            "code": 0,
            "data": {
                "models": [
                    {
                        "id": MODEL_PRO_ID,
                        "name": self.model_name,
                        "description": "验收用高倍率模型",
                        "creditMultiplier": 1.5,
                    },
                    {
                        "id": MODEL_FAST_ID,
                        "name": MODEL_FAST_NAME,
                        "description": "验收用低倍率模型",
                        "credits": "x0.50",
                    },
                    {
                        "id": MODEL_FREE_ID,
                        "name": MODEL_FREE_NAME,
                        "description": "验收用免费模型",
                        "creditMultiplier": 0,
                    },
                ],
                "agents": [
                    {"name": "cli", "models": [MODEL_PRO_ID, MODEL_FAST_ID, MODEL_FREE_ID]}
                ],
            },
        }

    def _handle_catalog(self, handler: Any, path: str) -> None:
        if self.catalog_mode == "error":
            handler._write_json(500, {"error": {"message": "mock catalog unavailable"}})
            return
        if path == "/v3/config":
            handler._write_json(200, {"code": 0, "data": {}})
            return
        handler._write_json(200, self._catalog_payload())

    def _credit_accounts(self) -> list[dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        day_ms = 24 * 3600 * 1000
        if self.credits_mode == "soon":
            return [
                {
                    "PackageName": "月度积分包",
                    "CapacityUnit": "credits",
                    "CapacityType": 4,
                    "CycleCapacityRemain": 500,
                    "CycleCapacitySize": 1000,
                    "CycleEndTime": now_ms + day_ms,
                },
                {
                    "PackageName": "活动赠送积分",
                    "CapacityUnit": "credits",
                    "CapacityType": 1,
                    "CapacityRemain": 300,
                    "CapacitySize": 300,
                    "ExpiredTime": now_ms + 2 * day_ms,
                },
            ]
        if self.credits_mode == "empty":
            return []
        return [
            {
                "PackageName": "月度积分包",
                "CapacityUnit": "credits",
                "CapacityType": 4,
                "CycleCapacityRemain": 1000,
                "CycleCapacitySize": 1500,
                "CycleEndTime": now_ms + 10 * day_ms,
            },
            {
                "PackageName": "活动赠送积分",
                "CapacityUnit": "credits",
                "CapacityType": 1,
                "CapacityRemain": 734.5,
                "CapacitySize": 734.5,
                "ExpiredTime": now_ms + 20 * day_ms,
            },
        ]

    def _handle_credits(self, handler: Any) -> None:
        payload = {
            "code": 0,
            "data": {"Response": {"Data": {"Accounts": self._credit_accounts()}}},
        }
        handler._write_json(200, payload)

    def _next_chat_mode(self) -> str:
        with self._lock:
            if self.chat_script:
                return self.chat_script.pop(0)
            return self.chat_mode

    def _handle_chat(self, handler: Any, record: dict[str, Any]) -> None:
        mode = self._next_chat_mode()
        with self._lock:
            self.chat_modes_used.append(mode)
        if mode == "14018":
            handler._write_json(200, {"code": 14018, "msg": "积分额度不足（mock）"})
            return
        if mode == "402":
            handler._write_json(402, {"code": 14018, "msg": "积分额度不足（mock）"})
            return
        if mode == "429":
            handler._write_json(429, {"error": {"message": "mock rate limit"}})
            return
        if mode == "503":
            handler._write_json(503, {"error": {"message": "mock service unavailable"}})
            return
        if mode != "ok":
            handler._write_json(500, {"error": {"message": f"mock unknown chat mode: {mode}"}})
            return

        if self.first_token_delay:
            time.sleep(self.first_token_delay)
        handler._start_sse()
        for index, chunk in enumerate(self.chunk_list):
            if index and self.chunk_delay:
                time.sleep(self.chunk_delay)
            handler._send_sse_data(
                {
                    "choices": [{"delta": {"content": chunk}, "finish_reason": None}],
                }
            )
        if self.chunk_delay:
            time.sleep(self.chunk_delay)
        handler._send_sse_data(
            {
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"credit": self.credit_usage},
            }
        )
        handler._send_sse_data("[DONE]")

    def _next_search_mode(self) -> str:
        with self._lock:
            if self.search_script:
                mode = str(self.search_script.pop(0))
            else:
                mode = str(self.search_mode)
            self.search_modes_used.append(mode)
            return mode

    def _handle_search(self, handler: Any, record: dict[str, Any]) -> None:
        mode = self._next_search_mode()
        if mode == "ok":
            handler._write_json(200, {"code": 0, "data": {"results": list(self.search_results)}})
            return
        if mode == "empty":
            handler._write_json(200, {"code": 0, "data": {"results": []}})
            return
        if mode == "401":
            handler._write_json(401, {"code": 401, "msg": "unauthorized"})
            return
        if mode == "403":
            handler._write_json(403, {"code": 403, "msg": "forbidden"})
            return
        if mode == "12153":
            handler._write_json(200, {"code": 12153, "msg": "mock session invalid"})
            return
        if mode == "offline":
            handler._write_json(200, {"code": 12153, "msg": "Offline user session not found"})
            return
        if mode == "429":
            handler._write_json(429, {"error": {"message": "mock rate limit"}})
            return
        if mode == "14018":
            handler._write_json(200, {"code": 14018, "msg": "积分额度不足（mock）"})
            return
        if mode == "402":
            handler._write_json(402, {"code": 14018, "msg": "积分额度不足（mock）"})
            return
        if mode == "500":
            handler._write_json(500, {"error": {"message": "mock search unavailable"}})
            return
        handler._write_json(500, {"error": {"message": f"mock unknown search mode: {mode}"}})

    def _next_refresh_mode(self) -> str:
        with self._lock:
            if self.refresh_script:
                mode = str(self.refresh_script.pop(0))
            else:
                mode = str(self.refresh_mode)
            self.refresh_modes_used.append(mode)
            return mode

    def _handle_refresh(self, handler: Any) -> None:
        mode = self._next_refresh_mode()
        if mode == "ok":
            with self._lock:
                self.refresh_count += 1
                token = f"acceptance-fake-wb-access-token-refreshed-{self.refresh_count}"
                self.last_refreshed_access_token = token
            handler._write_json(
                200,
                {
                    "code": 0,
                    "data": {
                        "accessToken": token,
                        "expiresIn": 3600,
                        "refreshExpiresIn": 86400,
                    },
                },
            )
            return
        if mode == "401":
            handler._write_json(401, {"code": 401, "msg": "mock refresh unauthorized"})
            return
        if mode == "envelope_error":
            handler._write_json(
                200,
                {"code": 54321, "msg": f"mock refresh failed: {REFRESH_ERROR_MARKER}"},
            )
            return
        handler._write_json(500, {"error": {"message": f"mock unknown refresh mode: {mode}"}})

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        try:
            self._thread.join(2.0)
        except Exception:
            pass

    def __enter__(self) -> "MockWorkBuddyServer":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
