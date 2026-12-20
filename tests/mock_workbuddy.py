"""本地 127.0.0.1 mock：WorkBuddy 上游协议，仅用于单元测试，不访问公网。"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


DEFAULT_CATALOG = {
    "code": 0,
    "data": {
        "models": [
            {
                "id": "auto",
                "name": "Auto",
                "description": "自动选择",
                "credits": "x0",
                "maxInputTokens": 128000,
                "maxOutputTokens": 8192,
            },
            {
                "id": "glm-4.5",
                "name": "GLM 4.5",
                "description": "通用模型",
                "credits": "x1.5",
                "maxInputTokens": 128000,
                "maxOutputTokens": 8192,
            },
        ]
    },
}


def credit_account(
    name: str,
    remain: Any,
    *,
    unit: str = "credits",
    capacity_type: int = 1,
    expire_ms: int | None = None,
    cycle_end_ms: int | None = None,
    size: Any = 0,
    precise: bool = False,
    sub_product: str = "",
) -> dict[str, Any]:
    prefix = "Cycle" if precise else ""
    item: dict[str, Any] = {
        "PackageName": name,
        "CapacityUnit": unit,
        "CapacityType": capacity_type,
        "CapacityRemain": 0 if precise else remain,
        "CapacitySize": 0 if precise else size,
    }
    if precise:
        item["CycleCapacityRemainPrecise"] = remain
        item["CycleCapacityRemain"] = 0
        item["CycleCapacitySizePrecise"] = size
        item["CycleCapacitySize"] = 0
    if expire_ms is not None:
        item["ExpiredTime"] = expire_ms
    if cycle_end_ms is not None:
        item["CycleEndTime"] = cycle_end_ms
    if sub_product:
        item["SubProductCode"] = sub_product
    return item


def billing_payload(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"code": 0, "data": {"Response": {"Data": {"Accounts": accounts}}}}


def sse_event(obj: Any, *, crlf: bool = False) -> bytes:
    eol = b"\r\n" if crlf else b"\n"
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return b"data: " + raw + eol + eol


def chunk_event(
    content: str | None = None,
    *,
    reasoning: str | None = None,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    obj: dict[str, Any] = {
        "id": "chatcmpl-wb-mock",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        obj["usage"] = usage
    return obj


class MockWorkBuddyServer:
    """可编排的 WorkBuddy 上游 mock。

    chat_actions 按请求顺序消耗（最后一项重复）：
      {"kind": "sse", "chunks": [...], "reasoning_chunks": [...],
       "finish_reason": "stop", "usage": {...}, "stall_after": 0.0,
       "chunk_delay": 0.0, "crlf": False, "done": True}
      {"kind": "status", "status": 503, "payload": {...}} / {"raw": b"..."}
      {"kind": "disconnect"}   # 不回任何字节直接断开
      {"kind": "nonstream", "content": "...", "finish_reason": "stop", "usage": {...}}
    catalog_config_actions / catalog_fallback_actions 同理，默认单个 JSON 响应。
    refresh / billing 可通过 refresh_actions / billing_actions 覆盖。
    """

    def __init__(self, *, host: str = "127.0.0.1") -> None:
        self.host = host
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.requests: list[dict[str, Any]] = []
        self.chat_actions: list[dict[str, Any]] = [
            {
                "kind": "sse",
                "chunks": ["你好，", "世界！"],
                "finish_reason": "stop",
            }
        ]
        self.catalog_config_actions: list[dict[str, Any]] = [
            {"kind": "json", "payload": json.loads(json.dumps(DEFAULT_CATALOG))}
        ]
        self.catalog_fallback_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": json.loads(json.dumps(DEFAULT_CATALOG)),
            }
        ]
        self.refresh_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": {
                    "code": 0,
                    "data": {
                        "accessToken": "tok-access-2",
                        "refreshToken": "tok-refresh-2",
                        "expiresIn": 3600,
                        "refreshExpiresIn": 86400,
                    },
                },
            }
        ]
        self.billing_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": billing_payload(
                    [
                        credit_account(
                            "月度积分",
                            "100",
                            capacity_type=4,
                            cycle_end_ms=int(time.time() * 1000) + 20 * 86400 * 1000,
                            size="1000",
                            precise=True,
                        )
                    ]
                ),
            }
        ]
        self.search_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": {
                    "code": 0,
                    "data": {
                        "results": [
                            {
                                "title": "WorkBuddy 搜索结果",
                                "url": "https://example.com/workbuddy-search",
                                "snippet": "来自 WorkBuddy 联网搜索的结果",
                            }
                        ]
                    },
                },
            }
        ]
        self.refresh_expected_tokens: set[str] | None = None
        self.valid_access_tokens: set[str] | None = None
        self.refresh_status: int | None = None
        self.add_refreshed_token = True
        # WorkBuddy CN OAuth 扫码登录（仅 tests 使用）
        self.oauth_state_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": {
                    "code": 0,
                    "data": {
                        "state": "mock-oauth-state",
                        "authUrl": "https://www.codebuddy.cn/login?state=mock-oauth-state",
                    },
                },
            }
        ]
        self.oauth_token_actions: list[dict[str, Any]] = [
            {"kind": "json", "payload": {"code": 11217, "msg": "login ing..."}}
        ]
        self.oauth_account_actions: list[dict[str, Any]] = [
            {
                "kind": "json",
                "payload": {
                    "code": 0,
                    "data": {"account": {"uid": "mock-oauth-uid", "nickname": "Mock OAuth"}},
                },
            }
        ]
        self.oauth_legacy_account_actions: list[dict[str, Any]] = [
            {"kind": "json", "payload": {"code": 0, "data": {}}}
        ]
        self._httpd = ThreadingHTTPServer((host, 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.mock = self  # type: ignore[attr-defined]
        self.port = int(self._httpd.server_address[1])
        self.url = f"http://{host}:{self.port}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.03},
            name="mock-workbuddy-server",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "MockWorkBuddyServer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def reset_requests(self) -> None:
        with self.lock:
            self.requests.clear()

    def next_action(self, field: str) -> dict[str, Any]:
        with self.lock:
            actions = getattr(self, field)
            if len(actions) > 1:
                return actions.pop(0)
            return actions[0]

    def record(self, record: dict[str, Any]) -> None:
        with self.lock:
            self.requests.append(record)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockWorkBuddy/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        return

    @property
    def mock(self) -> MockWorkBuddyServer:
        return self.server.mock  # type: ignore[attr-defined]

    # ---- dispatch ------------------------------------------------------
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
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def _handle(self, method: str) -> None:
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        body = self._read_body()
        split = urlsplit(self.path)
        path = split.path.rstrip("/") or "/"
        parsed: Any = None
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = None
        record = {
            "method": method,
            "path": split.path,
            "headers": {str(k).lower(): str(v) for k, v in self.headers.items()},
            "body": parsed,
            "raw_body": body,
        }
        self.mock.record(record)
        if method == "POST" and path == "/v2/chat/completions":
            self._chat()
        elif method == "GET" and path == "/v3/config":
            self._serve_action(self.mock.next_action("catalog_config_actions"))
        elif method == "GET" and path == "/v2/enterprises/personal/models":
            self._serve_action(self.mock.next_action("catalog_fallback_actions"))
        elif method == "POST" and path == "/agenttool/v1/search":
            self._serve_action(self.mock.next_action("search_actions"))
        elif method == "POST" and path == "/v2/plugin/auth/token/refresh":
            self._refresh()
        elif method == "POST" and path == "/v2/billing/meter/get-user-resource":
            self._serve_action(self.mock.next_action("billing_actions"))
        elif method == "POST" and path == "/v2/plugin/auth/state":
            self._serve_action(self.mock.next_action("oauth_state_actions"))
        elif method == "GET" and path == "/v2/plugin/auth/token":
            self._serve_action(self.mock.next_action("oauth_token_actions"))
        elif method == "GET" and path == "/v2/plugin/account":
            self._serve_action(self.mock.next_action("oauth_account_actions"))
        elif method == "GET" and path == "/v2/plugin/login/account":
            self._serve_action(self.mock.next_action("oauth_legacy_account_actions"))
        else:
            self._send_json(404, {"code": 404, "message": "mock: unknown path"})

    # ---- response primitives ------------------------------------------
    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)
        self.wfile.flush()

    def _serve_action(self, action: dict[str, Any]) -> None:
        kind = action.get("kind", "json")
        if kind == "disconnect":
            self.close_connection = True
            return
        if kind == "status":
            self._send_json(int(action.get("status", 500)), action.get("payload", {"code": 500, "message": "mock error"}))
            return
        if kind == "raw":
            raw = action.get("raw", b"")
            self.send_response(int(action.get("status", 200)))
            self.send_header("Content-Type", action.get("content_type", "application/json"))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(raw)
            self.wfile.flush()
            return
        if kind == "stall":
            self.mock.stop_event.wait(float(action.get("seconds", 10.0)))
            return
        self._send_json(int(action.get("status", 200)), action.get("payload", DEFAULT_CATALOG))

    # ---- chat ----------------------------------------------------------
    def _chat(self) -> None:
        action = self.mock.next_action("chat_actions")
        valid = self.mock.valid_access_tokens
        if valid is not None:
            auth = self.headers.get("Authorization") or ""
            token = auth[7:] if auth.lower().startswith("bearer ") else ""
            if token not in valid:
                self._send_json(401, {"code": 401, "message": "mock token expired"})
                return
        kind = action.get("kind", "sse")
        if kind == "disconnect":
            self.close_connection = True
            return
        if kind == "status":
            self._send_json(int(action.get("status", 500)), action.get("payload", {"code": 500, "message": "mock chat error"}))
            return
        if kind == "raw":
            self._serve_action(action)
            return
        if kind == "stall":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.flush()
            self.mock.stop_event.wait(float(action.get("seconds", 10.0)))
            return
        if kind == "nonstream":
            payload: dict[str, Any] = {
                "id": "chatcmpl-wb-mock",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": action.get("content", "非流式回答")},
                        "finish_reason": action.get("finish_reason", "stop"),
                    }
                ],
            }
            if action.get("usage") is not None:
                payload["usage"] = action["usage"]
            self._send_json(200, payload)
            return

        # default: SSE
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.flush()
        crlf = bool(action.get("crlf"))
        delay = float(action.get("chunk_delay", 0.0))
        if action.get("comment"):
            self.wfile.write(b": keep-alive" + (b"\r\n" if crlf else b"\n") + (b"\r\n" if crlf else b"\n"))
            self.wfile.flush()
        for piece in action.get("reasoning_chunks", []) or []:
            self.wfile.write(sse_event(chunk_event(reasoning=piece), crlf=crlf))
            self.wfile.flush()
            if delay > 0 and self.mock.stop_event.wait(delay):
                return
        events = action.get("events")
        if events is not None:
            for event in events:
                self.wfile.write(sse_event(event, crlf=crlf))
                self.wfile.flush()
                if delay > 0 and self.mock.stop_event.wait(delay):
                    return
        else:
            chunks = action.get("chunks", ["你好，", "世界！"])
            for piece in chunks:
                self.wfile.write(sse_event(chunk_event(piece), crlf=crlf))
                self.wfile.flush()
                if delay > 0 and self.mock.stop_event.wait(delay):
                    return
        stall_after = float(action.get("stall_after", 0.0))
        if stall_after > 0:
            # Keep the stream open with only comments/whitespace until stopped or timeout.
            deadline = time.monotonic() + stall_after
            while time.monotonic() < deadline and not self.mock.stop_event.is_set():
                self.mock.stop_event.wait(min(0.1, max(0.0, deadline - time.monotonic())))
                try:
                    self.wfile.write(b": still-open\n\n")
                    self.wfile.flush()
                except OSError:
                    return
            return
        usage = action.get("usage")
        finish = action.get("finish_reason", "stop")
        if finish is not None or usage is not None:
            self.wfile.write(sse_event(chunk_event(None, finish_reason=finish, usage=usage), crlf=crlf))
            self.wfile.flush()
        if action.get("done", True):
            self.wfile.write(b"data: [DONE]" + (b"\r\n\r\n" if crlf else b"\n\n"))
            self.wfile.flush()

    # ---- refresh -------------------------------------------------------
    def _refresh(self) -> None:
        mock = self.mock
        token = self.headers.get("X-Refresh-Token") or ""
        action = mock.next_action("refresh_actions")
        if mock.refresh_expected_tokens is not None and token not in mock.refresh_expected_tokens:
            self._send_json(401, {"code": 401, "message": "mock refresh token rejected"})
            return
        if mock.refresh_status is not None:
            self._send_json(int(mock.refresh_status), {"code": mock.refresh_status, "message": "mock refresh failure"})
            return
        if action.get("kind", "json") != "json":
            self._serve_action(action)
            return
        payload = action.get("payload", {})
        new_access = (payload.get("data") or {}).get("accessToken") if isinstance(payload, dict) else None
        if mock.add_refreshed_token and isinstance(new_access, str) and mock.valid_access_tokens is not None:
            mock.valid_access_tokens.add(new_access)
        self._send_json(int(action.get("status", 200)), payload)
