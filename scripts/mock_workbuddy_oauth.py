#!/usr/bin/env python3
"""WorkBuddy CN 扫码登录（OAuth）验收用 loopback mock（仅 127.0.0.1）。

模拟：
- POST /v2/plugin/auth/state
- GET  /v2/plugin/auth/token
- GET  /v2/plugin/account 与 /v2/plugin/login/account（回退）
- GET  /v3/config、GET /v2/enterprises/personal/models（模型目录）
- POST /v2/billing/meter/get-user-resource（积分只读）

动作按请求顺序消耗，最后一项重复。每个动作是 dict：
- {"kind": "pending"} -> 登录尚未完成（code 11217）
- {"kind": "status", "status": 503, "payload": {...}} -> 指定 HTTP 状态
- {"kind": "success", "data": {...}} -> token 成功信封
- {"kind": "auto"} -> 生成新的 state 与 authUrl（state 端点）
- {"kind": "json", "status": 200, "payload": {...}}

本模块不访问公网，也不打印任何令牌或登录链接。
"""
from __future__ import annotations

import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

OAUTH_ACCESS_TOKEN = "acceptance-oauth-access-not-real"
OAUTH_REFRESH_TOKEN = "acceptance-oauth-refresh-not-real"
OAUTH_DOMAIN = "codebuddy.cn"

MODEL_PRO_ID = "wb-oauth-pro"
MODEL_PRO_NAME = "Mock OAuth Pro"
MODEL_FAST_ID = "wb-oauth-fast"
MODEL_FAST_NAME = "Mock OAuth Fast"
MODEL_FREE_ID = "wb-oauth-free"
MODEL_FREE_NAME = "Mock OAuth Free"

STATE_PATH = "/v2/plugin/auth/state"
TOKEN_PATH = "/v2/plugin/auth/token"
ACCOUNT_PATH = "/v2/plugin/account"
LEGACY_ACCOUNT_PATH = "/v2/plugin/login/account"
CONFIG_PATH = "/v3/config"
MODELS_PATH = "/v2/enterprises/personal/models"
BILLING_PATH = "/v2/billing/meter/get-user-resource"


def catalog_payload() -> dict[str, Any]:
    return {
        "code": 0,
        "data": {
            "models": [
                {
                    "id": MODEL_PRO_ID,
                    "name": MODEL_PRO_NAME,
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


def credit_accounts() -> list[dict[str, Any]]:
    now_ms = int(time.time() * 1000)
    day_ms = 24 * 3600 * 1000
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


def billing_payload() -> dict[str, Any]:
    return {"code": 0, "data": {"Response": {"Data": {"Accounts": credit_accounts()}}}}


def oauth_profile(uid: str, nickname: str, uin: Any = None) -> dict[str, Any]:
    data: dict[str, Any] = {"uid": uid, "nickname": nickname}
    if uin is not None:
        data["uin"] = uin
    return {"kind": "json", "status": 200, "payload": {"code": 0, "data": data}}


def oauth_token_success(
    *,
    access_token: str = OAUTH_ACCESS_TOKEN,
    refresh_token: str = OAUTH_REFRESH_TOKEN,
    expires_in: int = 86400,
    refresh_expires_in: int = 864000,
    domain: str = OAUTH_DOMAIN,
) -> dict[str, Any]:
    return {
        "kind": "success",
        "data": {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "expiresIn": int(expires_in),
            "refreshExpiresIn": int(refresh_expires_in),
            "domain": domain,
        },
    }


def status_action(
    status: int = 500,
    payload: Any = None,
    message: str = "mock upstream error",
) -> dict[str, Any]:
    if payload is None:
        payload = {"code": status, "message": message}
    return {"kind": "status", "status": int(status), "payload": payload}


class MockWorkBuddyOAuthServer:
    """Threaded 127.0.0.1 mock for OAuth + catalog + billing."""

    def __init__(
        self,
        *,
        state_actions: list[dict[str, Any]] | None = None,
        token_actions: list[dict[str, Any]] | None = None,
        account_actions: list[dict[str, Any]] | None = None,
        legacy_actions: list[dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.issued_states: list[str] = []
        self._state_seq = 0
        self.state_actions = copy.deepcopy(state_actions) if state_actions is not None else [{"kind": "auto"}]
        self.token_actions = (
            copy.deepcopy(token_actions) if token_actions is not None else [{"kind": "pending"}]
        )
        self.account_actions = (
            copy.deepcopy(account_actions)
            if account_actions is not None
            else [oauth_profile("oauth-uid-default", "扫码验收用户", uin=99001)]
        )
        self.legacy_actions = (
            copy.deepcopy(legacy_actions)
            if legacy_actions is not None
            else [status_action(404, {"code": 404, "message": "not found"})]
        )

        server_self = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                try:
                    server_self._handle(self, "GET")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            def do_POST(self) -> None:  # noqa: N802
                try:
                    server_self._handle(self, "POST")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            def _read_body(self) -> bytes:
                try:
                    length = max(0, int(self.headers.get("Content-Length") or 0))
                except (TypeError, ValueError):
                    length = 0
                return self.rfile.read(length) if length else b""

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._httpd.oauth_mock = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.03},
            name="mock-workbuddy-oauth",
            daemon=True,
        )
        self._thread.start()

    # ------------------------------------------------------------ lifecycle
    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{int(port)}"

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "MockWorkBuddyOAuthServer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    # ------------------------------------------------------- state / queues
    def _next_action(self, name: str) -> dict[str, Any]:
        with self._lock:
            actions = getattr(self, name)
            if len(actions) > 1:
                return actions.pop(0)
            return actions[0] if actions else {"kind": "status", "status": 404, "payload": {}}

    def _next_state(self) -> str:
        with self._lock:
            self._state_seq += 1
            state = f"oauth-state-{self._state_seq}"
            self.issued_states.append(state)
            return state

    def issued(self) -> list[str]:
        with self._lock:
            return list(self.issued_states)

    def auth_url_for(self, state: str) -> str:
        return f"{self.url}/login?state={state}"

    # --------------------------------------------------------- introspection
    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.requests)

    def count(self, method: str | None = None, path: str | None = None) -> int:
        total = 0
        for item in self.snapshot_requests():
            if method is not None and item.get("method") != method:
                continue
            if path is not None and item.get("path") != path:
                continue
            total += 1
        return total

    def count_token_requests(self, state: str) -> int:
        total = 0
        for item in self.snapshot_requests():
            if item.get("method") != "GET" or item.get("path") != TOKEN_PATH:
                continue
            values = item.get("query", {}).get("state", [])
            if state in values:
                total += 1
        return total

    # ---------------------------------------------------------- HTTP handling
    def _handle(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        split = urlsplit(handler.path)
        path = split.path.rstrip("/") or "/"
        query = parse_qs(split.query)
        raw_body = handler._read_body() if method == "POST" else b""  # type: ignore[attr-defined]
        body: Any = None
        if raw_body:
            try:
                body = json.loads(raw_body.decode("utf-8", errors="replace"))
            except Exception:
                body = None
        record = {
            "method": method,
            "path": path,
            "query": query,
            "headers": {str(k).lower(): str(v) for k, v in handler.headers.items()},
            "body": body,
            "raw_body": raw_body,
            "at": time.monotonic(),
        }
        with self._lock:
            self.requests.append(record)

        if method == "POST" and path == STATE_PATH:
            self._handle_state(handler)
        elif method == "GET" and path == TOKEN_PATH:
            self._handle_token(handler)
        elif method == "GET" and path == ACCOUNT_PATH:
            self._serve_action(handler, self._next_action("account_actions"))
        elif method == "GET" and path == LEGACY_ACCOUNT_PATH:
            self._serve_action(handler, self._next_action("legacy_actions"))
        elif method == "GET" and path == CONFIG_PATH:
            self._send_json(handler, 200, {"code": 0, "data": {}})
        elif method == "GET" and path == MODELS_PATH:
            self._send_json(handler, 200, catalog_payload())
        elif method == "POST" and path == BILLING_PATH:
            self._send_json(handler, 200, billing_payload())
        else:
            self._send_json(handler, 404, {"code": 404, "message": "mock: not found"})

    def _serve_action(self, handler: BaseHTTPRequestHandler, action: dict[str, Any]) -> None:
        kind = str(action.get("kind") or "json")
        if kind == "status":
            self._send_json(handler, int(action.get("status", 500)), action.get("payload"))
            return
        if kind == "json":
            self._send_json(handler, int(action.get("status", 200)), action.get("payload"))
            return
        self._send_json(handler, 404, {"code": 404, "message": "mock: unknown action"})

    def _handle_state(self, handler: BaseHTTPRequestHandler) -> None:
        action = self._next_action("state_actions")
        kind = str(action.get("kind") or "auto")
        if kind == "status":
            self._send_json(handler, int(action.get("status", 500)), action.get("payload"))
            return
        if kind == "json":
            self._send_json(handler, int(action.get("status", 200)), action.get("payload"))
            return
        if kind == "state":
            state = str(action.get("state") or "")
            with self._lock:
                self.issued_states.append(state)
        else:
            state = self._next_state()
        auth_url = str(action.get("authUrl") or self.auth_url_for(state))
        self._send_json(handler, 200, {"code": 0, "data": {"state": state, "authUrl": auth_url}})

    def _handle_token(self, handler: BaseHTTPRequestHandler) -> None:
        action = self._next_action("token_actions")
        kind = str(action.get("kind") or "pending")
        if kind == "pending":
            self._send_json(handler, 200, {"code": 11217, "msg": "login waiting"})
            return
        if kind == "success":
            self._send_json(handler, 200, {"code": 0, "data": copy.deepcopy(action.get("data") or {})})
            return
        if kind == "status":
            self._send_json(handler, int(action.get("status", 503)), action.get("payload"))
            return
        if kind == "json":
            self._send_json(handler, int(action.get("status", 200)), action.get("payload"))
            return
        self._send_json(handler, 500, {"code": 500, "message": "mock: unknown token action"})

    @staticmethod
    def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler.send_response(int(status))
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        try:
            handler.wfile.write(raw)
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
