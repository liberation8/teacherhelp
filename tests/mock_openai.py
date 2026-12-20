"""本地 127.0.0.1 mock：OpenAI 兼容 chat/audio 服务，仅用于单元测试，不访问公网。"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

_STATUS_MODES = {"400", "401", "403", "404", "429", "500", "502", "503"}


def _chunk_payload(content: str | None, finish_reason: str | None = None) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def _sse_event(payload: Any, *, crlf: bool = False) -> bytes:
    eol = b"\r\n" if crlf else b"\n"
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return b"data: " + raw + eol + eol


def _utf8_split_point(raw: bytes) -> int:
    """返回一个落在多字节 UTF-8 字符中间的切分点。"""
    for i, byte in enumerate(raw):
        if byte >= 0xE0:
            return i + 1
    return max(1, len(raw) // 2)


class MockOpenAIServer:
    """可配置的本地 mock 服务。

    chat 模式：
      normal / slow-first-token / stall / partial-then-stall /
      partial-then-disconnect / disconnect / non-stream-json /
      length / chinese-split / sse-tricky / reasoning / error-stream / 数字 HTTP 状态码
    audio 模式（audio_mode）：
      ok / empty / bad-json / 401-then-ok / 500-then-ok / 数字状态码
    """

    def __init__(
        self,
        mode: str = "normal",
        *,
        chunks: list[str] | None = None,
        finish_reason: str = "stop",
        first_token_delay: float = 0.8,
        slow_always: bool = False,
        chunk_delay: float = 0.0,
        stall_seconds: float = 30.0,
        error_message: str = "mock error message",
        echo_auth_in_error: bool = False,
        non_stream_text: str = "非流式 JSON 回答",
        audio_mode: str = "ok",
        audio_text: str = " 光合 作用 ",
        audio_error_message: str = "mock audio error",
        audio_delay: float = 30.0,
        model: str = "mock-model",
        search_mode: str = "ok",
        search_delay: float = 30.0,
        search_error_message: str = "mock search error",
        tavily_results: list[dict[str, Any]] | None = None,
        bocha_results: list[dict[str, Any]] | None = None,
        searx_results: list[dict[str, Any]] | None = None,
        wikipedia_results: list[dict[str, Any]] | None = None,
    ) -> None:
        self.mode = mode
        self.chunks = chunks
        self.finish_reason = finish_reason
        self.first_token_delay = first_token_delay
        self.slow_always = slow_always
        self.chunk_delay = chunk_delay
        self.stall_seconds = stall_seconds
        self.error_message = error_message
        self.echo_auth_in_error = echo_auth_in_error
        self.non_stream_text = non_stream_text
        self.audio_mode = audio_mode
        self.audio_text = audio_text
        self.audio_error_message = audio_error_message
        self.audio_delay = audio_delay
        self.model = model
        self.search_mode = search_mode
        self.search_delay = search_delay
        self.search_error_message = search_error_message
        self.tavily_results = (
            list(tavily_results)
            if tavily_results is not None
            else [
                {
                    "title": "光合作用 - 百度百科",
                    "url": "https://baike.baidu.com/item/光合作用",
                    "content": "<b>光合作用</b> 是绿色植物利用光能的过程。",
                },
                {
                    "title": "光合作用 - 维基百科",
                    "url": "https://zh.wikipedia.org/wiki/光合作用",
                    "content": "光合作用（Photosynthesis）是生物界最基本的物质代谢和能量代谢。",
                },
            ]
        )
        self.bocha_results = (
            list(bocha_results)
            if bocha_results is not None
            else [
                {
                    "name": "光合作用 - 维基百科",
                    "url": "https://zh.wikipedia.org/wiki/光合作用",
                    "summary": "<em>光合作用</em>是绿色植物利用光能的过程。",
                    "siteName": "维基百科",
                },
                {
                    "name": "光合作用科普",
                    "url": "https://www.gov.cn/kepu/guanghe.htm",
                    "summary": "政府科普：光合作用为生物圈提供能量与氧气。",
                    "siteName": "中国政府网",
                },
            ]
        )
        self.searx_results = (
            list(searx_results)
            if searx_results is not None
            else [
                {
                    "title": "光合作用 - 百度百科",
                    "url": "https://baike.baidu.com/item/光合作用",
                    "content": "光合作用相关介绍。",
                }
            ]
        )
        self.wikipedia_results = (
            list(wikipedia_results)
            if wikipedia_results is not None
            else [
                {
                    "title": "光合作用",
                    "snippet": "<span class=\"searchmatch\">光合作用</span>是绿色植物利用光能的过程。",
                },
                {"title": "叶绿体", "snippet": "叶绿体是进行光合作用的细胞器。"},
            ]
        )

        self.lock = threading.Lock()
        self.chat_requests: list[dict[str, Any]] = []
        self.audio_requests: list[dict[str, Any]] = []
        self.search_requests: list[dict[str, Any]] = []
        self.chat_request_count = 0
        self._stop = threading.Event()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self._httpd.daemon_threads = True
        self._httpd.mock_server = self  # type: ignore[attr-defined]
        self.port = int(self._httpd.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="mock-openai-server",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "MockOpenAIServer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


class _MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockOpenAI/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        return

    @property
    def srv(self) -> MockOpenAIServer:
        return self.server.mock_server  # type: ignore[attr-defined]

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._do_request("POST")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._do_request("GET")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    # ---- helpers -------------------------------------------------------
    def _headers_dict(self) -> dict[str, str]:
        return {str(k).lower(): str(v) for k, v in self.headers.items()}

    def _write_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)
        self.wfile.flush()

    def _write_raw(self, status: int, content_type: str, raw: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)
        self.wfile.flush()

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.flush()

    def _do_request(self, method: str) -> None:
        srv = self.srv
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if (method == "POST" and length > 0) else b""
        split = urlsplit(self.path)
        path = split.path.rstrip("/") or "/"
        query = {k: v[-1] for k, v in parse_qs(split.query, keep_blank_values=True).items()}
        if method == "POST" and path.endswith("/chat/completions"):
            self._handle_chat(srv, body)
        elif method == "POST" and path.endswith("/audio/transcriptions"):
            self._handle_audio(srv, body)
        elif path.endswith("/w/api.php"):
            self._handle_search(srv, method, path, query, body, "wikipedia")
        elif path.endswith("/web-search"):
            self._handle_search(srv, method, path, query, body, "bocha")
        elif path.endswith("/search"):
            kind = "searxng" if method == "GET" else "tavily"
            self._handle_search(srv, method, path, query, body, kind)
        else:
            self._write_json(404, {"error": {"message": "mock: unknown path"}})

    # ---- search providers ---------------------------------------------
    def _handle_search(
        self,
        srv: MockOpenAIServer,
        method: str,
        path: str,
        query: dict[str, str],
        body: bytes,
        kind: str,
    ) -> None:
        parsed: Any = None
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = None
        record = {
            "method": method,
            "path": path,
            "query": query,
            "headers": self._headers_dict(),
            "body": parsed,
            "kind": kind,
        }
        with srv.lock:
            index = len(srv.search_requests)
            srv.search_requests.append(record)

        mode = srv.search_mode
        if mode == "slow":
            srv._stop.wait(srv.search_delay)
            return
        status = 200
        if mode in _STATUS_MODES:
            status = int(mode)
        elif mode in ("500", "502", "503"):
            status = int(mode)
        elif mode == "500-then-ok":
            status = 500 if index == 0 else 200
        elif mode == "ok-then-500":
            status = 500 if index > 0 else 200
        elif mode in ("ok", "empty", "bad-json"):
            status = 200
        elif mode.isdigit():
            status = int(mode)
        if status != 200:
            self._write_json(status, {"error": {"message": srv.search_error_message}})
            return
        if mode == "bad-json":
            self._write_raw(200, "application/json; charset=utf-8", b"not-json")
            return
        if mode == "empty":
            if kind == "tavily" or kind == "searxng":
                self._write_json(200, {"results": []})
            elif kind == "bocha":
                self._write_json(200, {"code": 200, "data": {"webPages": {"value": []}}})
            else:
                self._write_json(200, {"query": {"search": []}})
            return
        if kind == "tavily":
            self._write_json(200, {"results": srv.tavily_results})
        elif kind == "bocha":
            self._write_json(
                200, {"code": 200, "data": {"webPages": {"value": srv.bocha_results}}}
            )
        elif kind == "searxng":
            self._write_json(200, {"results": srv.searx_results})
        else:
            self._write_json(200, {"query": {"search": srv.wikipedia_results}})

    # ---- chat ----------------------------------------------------------
    def _handle_chat(self, srv: MockOpenAIServer, body: bytes) -> None:
        parsed: Any = None
        try:
            parsed = json.loads(body.decode("utf-8")) if body else None
        except Exception:
            parsed = None
        record = {
            "path": self.path,
            "headers": self._headers_dict(),
            "body": parsed,
            "raw_body": body,
        }
        with srv.lock:
            index = srv.chat_request_count
            srv.chat_request_count += 1
            srv.chat_requests.append(record)

        mode = srv.mode
        if mode in _STATUS_MODES:
            message = srv.error_message
            auth = self.headers.get("Authorization") or ""
            if srv.echo_auth_in_error and auth:
                message = f"{message}（Authorization: {auth}）"
            self._write_json(
                int(mode),
                {"error": {"message": message, "type": "mock_error", "code": f"mock_{mode}"}},
            )
            return
        if mode == "non-stream-json":
            payload = {
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "created": 0,
                "model": srv.model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": srv.non_stream_text},
                        "finish_reason": srv.finish_reason,
                    }
                ],
            }
            self._write_json(200, payload)
            return
        if mode == "error-stream":
            self._start_sse()
            message = srv.error_message
            auth = self.headers.get("Authorization") or ""
            if srv.echo_auth_in_error and auth:
                message = f"{message}（Authorization: {auth}）"
            self.wfile.write(_sse_event({"error": {"message": message}}))
            self.wfile.flush()
            return
        if mode not in {
            "normal",
            "slow-first-token",
            "stall",
            "partial-then-stall",
            "partial-then-disconnect",
            "disconnect",
            "length",
            "chinese-split",
            "sse-tricky",
            "reasoning",
        }:
            self._write_json(500, {"error": {"message": f"mock: unknown mode {mode}"}})
            return

        self._start_sse()
        if mode == "stall":
            srv._stop.wait(srv.stall_seconds)
            return
        if mode == "disconnect":
            return

        if srv.chunks is not None:
            chunks = list(srv.chunks)
        elif mode in {"partial-then-stall"}:
            chunks = ["部分", "内容"]
        elif mode in {"partial-then-disconnect"}:
            chunks = ["断线前的部分"]
        elif mode in {"chinese-split", "sse-tricky"}:
            chunks = ["中文", "分块测试"]
        elif mode == "length":
            chunks = ["长度限制的回答"]
        elif mode == "reasoning":
            chunks = ["最终答案"]
        else:
            chunks = ["你好，", "世界！"]
        finish_reason = "length" if mode == "length" else srv.finish_reason

        if mode == "reasoning":
            ev = _chunk_payload(None)
            ev["choices"][0]["delta"]["reasoning_content"] = "这是思考过程，不应显示"
            self.wfile.write(_sse_event(ev))
            self.wfile.flush()

        if mode == "sse-tricky":
            self.wfile.write(b": keep-alive comment\r\n\r\n")
            self.wfile.flush()

        for i, chunk in enumerate(chunks):
            if i == 0:
                delay = 0.0
                if mode == "slow-first-token":
                    if srv.slow_always or index == 0:
                        delay = srv.first_token_delay
                if delay > 0 and srv._stop.wait(delay):
                    return
            elif srv.chunk_delay > 0 and srv._stop.wait(srv.chunk_delay):
                return
            crlf = mode == "sse-tricky"
            event = _sse_event(_chunk_payload(chunk), crlf=crlf)
            if mode in {"chinese-split", "sse-tricky"}:
                point = _utf8_split_point(event)
                self.wfile.write(event[:point])
                self.wfile.flush()
                if srv._stop.wait(0.03):
                    return
                self.wfile.write(event[point:])
                self.wfile.flush()
            else:
                self.wfile.write(event)
                self.wfile.flush()

        if mode in {"partial-then-stall", "partial-then-disconnect"}:
            if mode == "partial-then-stall":
                srv._stop.wait(srv.stall_seconds)
            return

        self.wfile.write(_sse_event(_chunk_payload(None, finish_reason)))
        self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    # ---- audio transcriptions -----------------------------------------
    def _handle_audio(self, srv: MockOpenAIServer, body: bytes) -> None:
        record = {
            "path": self.path,
            "headers": self._headers_dict(),
            "body": body,
            "content_type": self.headers.get("Content-Type") or "",
        }
        with srv.lock:
            index = len(srv.audio_requests)
            srv.audio_requests.append(record)

        mode = srv.audio_mode
        if mode == "slow":
            srv._stop.wait(srv.audio_delay)
            return
        status = 200
        if mode == "401-then-ok":
            status = 401 if index == 0 else 200
        elif mode == "500-then-500":
            status = 500
        elif mode == "500-then-ok":
            status = 500 if index == 0 else 200
        elif mode == "401-then-ok-2":
            status = 401 if index < 2 else 200
        elif mode.isdigit():
            status = int(mode)
        elif mode in {"ok", "empty", "bad-json"}:
            status = 200
        else:
            status = 200

        if status != 200:
            self._write_json(status, {"error": {"message": srv.audio_error_message}})
            return
        if mode == "bad-json":
            self._write_raw(200, "application/json; charset=utf-8", b"not-json")
            return
        if mode == "empty":
            self._write_json(200, {"text": "   "})
            return
        self._write_json(200, {"text": srv.audio_text})
