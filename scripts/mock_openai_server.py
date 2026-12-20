#!/usr/bin/env python3
"""TeacherHelper local mock OpenAI-compatible server (Python standard library only).

Endpoints
---------
GET  /health                                  -> "ok"
POST /v1/chat/completions                     -> SSE stream (or JSON when "stream": false)
POST /v1/audio/transcriptions                 -> {"text": "光合作用是什么"}
Any of the two POST endpoints can be prefixed with /mode/<mode> to force a
behaviour for that single request, e.g. /mode/401/v1/chat/completions.

Modes: normal | slow | stall | partial | 401 | 500 | disconnect

No real API key is ever required or hard-coded. Any non-empty Bearer token is
accepted; with --require-key, requests without a Bearer token get HTTP 401.
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

MODES = ("normal", "slow", "stall", "partial", "401", "500", "disconnect")
DEFAULT_PORT = 8000

ANSWER_MARKDOWN = r"""光合作用是绿色植物利用光能，把二氧化碳和水合成有机物并释放氧气的过程，是生态系统能量的主要来源。

**一、总反应式**

$$6CO_2 + 6H_2O \xrightarrow{光能} C_6H_{12}O_6 + 6O_2$$

**二、主要过程**

1. **光反应**：在叶绿体的类囊体薄膜上进行，叶绿素吸收光能，把水分解为氧气和 [H]，同时将光能转化为 ATP 中的活跃化学能。
2. **暗反应（碳反应）**：在叶绿体基质中进行，CO₂ 被固定为 C₃，再利用光反应提供的 ATP 和 [H] 还原成糖类。

**三、光合作用的意义**

- 制造有机物，为植物自身和其他生物提供食物和能量来源；
- 释放氧气，维持大气中氧气和二氧化碳的相对平衡；
- 推动碳、氧等元素在生物圈中的循环。

**四、示例：计算平均光合速率**

```python
def photosynthesis_rate(co2_used, time_s):
    '''返回平均光合速率（单位：μmol/s）'''
    if time_s <= 0:
        raise ValueError("时间必须大于 0")
    return co2_used / time_s

print(photosynthesis_rate(120, 60))  # 2.0
```

一句话总结：光合作用把光能储存进有机物，是绿色植物最重要的生命活动之一。"""

TRANSCRIPTION_TEXT = "光合作用是什么"


def chunk_text(text: str, size: int = 4) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)]


def log(msg: str) -> None:
    sys.stderr.write("[mock] " + msg + "\n")
    sys.stderr.flush()


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    mode: str = "normal"
    require_key: bool = False
    delay: float = 0.02
    slow_delay: float = 0.2
    stall_seconds: float = 300.0
    partial_chunks: int = 8
    quiet: bool = False
    stop_event: threading.Event


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TeacherHelperMock/1.0"
    server: MockServer  # type: ignore[assignment]

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - stdlib name
        if not self.server.quiet:
            log("%s %s" % (self.address_string(), fmt % args))

    def finish(self) -> None:
        try:
            super().finish()
        except (OSError, ValueError):
            pass

    def _send_json(self, status: int, payload: dict, *, content_type: str = "application/json; charset=utf-8") -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            pass
        finally:
            self.close_connection = True

    def _send_text(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            pass
        finally:
            self.close_connection = True

    def _send_error_json(self, status: int, message: str, *, err_type: str, code: str) -> None:
        self._send_json(status, {"error": {"message": message, "type": err_type, "param": None, "code": code}})

    def _send_auth_error(self) -> None:
        self._send_error_json(
            401,
            "Incorrect API key provided (mock 401). 任意非空 Bearer 即可通过，--require-key 模式下必须携带。",
            err_type="invalid_request_error",
            code="invalid_api_key",
        )

    def _send_server_error(self) -> None:
        self._send_error_json(
            500,
            "The mock server encountered an internal error (mock 500).",
            err_type="server_error",
            code="internal_error",
        )

    def _start_sse(self) -> bool:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            return False
        self.close_connection = True
        return True

    def _write_raw(self, text: str) -> bool:
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            return False

    @staticmethod
    def _chunk_payload(delta_content: str | None, finish_reason: str | None = None) -> dict:
        delta: dict = {}
        if delta_content is not None:
            delta["content"] = delta_content
        return {
            "id": "chatcmpl-teacherhelper-mock",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "mock-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }

    def _write_sse_json(self, payload: dict) -> bool:
        return self._write_raw("data: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n\n")

    def _abort_connection(self) -> None:
        """Drop the TCP connection without any (further) response bytes."""
        self.close_connection = True
        try:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()
        except OSError:
            pass

    def _stall(self) -> None:
        """Send SSE headers, then keep the connection open without any data."""
        if not self._start_sse():
            return
        deadline = time.monotonic() + max(0.1, self.server.stall_seconds)
        while not self.server.stop_event.is_set() and time.monotonic() < deadline:
            time.sleep(0.1)

    def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep unless the server is shutting down. Returns False when stopping."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.server.stop_event.is_set():
                return False
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        return True

    def _check_auth(self) -> bool:
        if not self.server.require_key:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer ") and header[7:].strip():
            return True
        self._send_auth_error()
        return False

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        try:
            return self.rfile.read(length)
        except OSError:
            return b""

    @staticmethod
    def _parse_json(body: bytes) -> dict:
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ routing
    def _route(self) -> tuple[str, str | None, bool]:
        """Returns (normalized path, mode override or None, mode_is_valid)."""
        raw_path = urlsplit(self.path).path or "/"
        path = raw_path.rstrip("/") or "/"
        override: str | None = None
        m = re.match(r"^/mode/([A-Za-z0-9_]+)(/.*)?$", path)
        if m:
            override = m.group(1).lower()
            path = (m.group(2) or "/").rstrip("/") or "/"
            if override not in MODES:
                return path, override, False
        return path, override, True

    def _resolve_mode(self, override: str | None, valid: bool) -> str | None:
        if not valid:
            self._send_error_json(
                404,
                "Unknown mock mode: %r. Valid modes: %s" % (override, ", ".join(MODES)),
                err_type="invalid_request_error",
                code="unknown_mode",
            )
            return None
        mode = override or self.server.mode
        if mode not in MODES:
            self._send_error_json(
                500, "Mock server configured with unknown mode: %r" % mode,
                err_type="server_error", code="bad_mode",
            )
            return None
        return mode

    # ------------------------------------------------------------------ handlers
    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        path, _override, _valid = self._route()
        if path == "/health":
            self._send_text(200, "ok")
            return
        self._send_error_json(
            404, "Unknown endpoint: GET %s" % path,
            err_type="invalid_request_error", code="not_found",
        )

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        path, override, valid = self._route()
        mode = self._resolve_mode(override, valid)
        if mode is None:
            return

        if not self._check_auth():
            return

        if path == "/v1/chat/completions":
            body = self._read_body()
            self._handle_chat(mode, self._parse_json(body))
            return
        if path == "/v1/audio/transcriptions":
            self._read_body()
            self._handle_transcription(mode)
            return

        self._read_body()
        self._send_error_json(
            404, "Unknown endpoint: POST %s" % path,
            err_type="invalid_request_error", code="not_found",
        )

    def _handle_chat(self, mode: str, request: dict) -> None:
        if mode == "401":
            self._send_error_json(
                401,
                "Incorrect API key provided (mock 401).",
                err_type="invalid_request_error",
                code="invalid_api_key",
            )
            return
        if mode == "500":
            self._send_server_error()
            return
        if mode == "disconnect":
            self._abort_connection()
            return

        stream_requested = request.get("stream", True) is not False

        if not stream_requested and mode not in ("stall", "partial"):
            if mode == "slow":
                time.sleep(min(2.0, self.server.slow_delay * 8))
            payload = {
                "id": "chatcmpl-teacherhelper-mock",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": "mock-model",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": ANSWER_MARKDOWN},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
            self._send_json(200, payload)
            return

        if mode == "stall":
            self._stall()
            return

        if not self._start_sse():
            return

        pieces = chunk_text(ANSWER_MARKDOWN, 4)
        delay = self.server.delay if mode == "normal" else self.server.slow_delay

        if mode == "partial":
            for piece in pieces[: max(1, self.server.partial_chunks)]:
                if not self._write_sse_json(self._chunk_payload(piece)):
                    return
                time.sleep(min(0.05, max(0.0, delay)))
            # Abruptly drop the connection without finish chunk / [DONE].
            self._abort_connection()
            return

        for piece in pieces:
            if not self._write_sse_json(self._chunk_payload(piece)):
                return
            if delay > 0 and not self._sleep_interruptible(delay):
                return

        if not self._write_sse_json(self._chunk_payload(None, "stop")):
            return
        self._write_raw("data: [DONE]\n\n")

    def _handle_transcription(self, mode: str) -> None:
        if mode == "401":
            self._send_error_json(
                401, "Incorrect API key provided (mock 401).",
                err_type="invalid_request_error", code="invalid_api_key",
            )
            return
        if mode == "500":
            self._send_server_error()
            return
        if mode == "disconnect":
            self._abort_connection()
            return
        if mode == "slow":
            time.sleep(min(2.0, self.server.slow_delay * 8))
        self._send_json(200, {"text": TRANSCRIPTION_TEXT})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local OpenAI-compatible mock server for TeacherHelper acceptance tests.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="listen address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="listen port (default: %d)" % DEFAULT_PORT)
    parser.add_argument("--mode", default="normal", choices=MODES, help="default behaviour (default: normal)")
    parser.add_argument(
        "--require-key", action="store_true",
        help="reject requests without a non-empty 'Authorization: Bearer <token>' header (HTTP 401)",
    )
    parser.add_argument("--delay", type=float, default=0.02, help="normal mode delay between SSE chunks in seconds")
    parser.add_argument("--slow-delay", type=float, default=0.2, help="slow mode delay between SSE chunks in seconds")
    parser.add_argument("--stall-seconds", type=float, default=300.0, help="maximum stall duration in seconds")
    parser.add_argument("--quiet", action="store_true", help="suppress per-request log lines")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    server = MockServer((args.host, args.port), MockHandler)
    server.mode = args.mode
    server.require_key = bool(args.require_key)
    server.delay = max(0.0, args.delay)
    server.slow_delay = max(0.0, args.slow_delay)
    server.stall_seconds = max(0.1, args.stall_seconds)
    server.quiet = bool(args.quiet)
    server.stop_event = threading.Event()
    host, port = server.server_address[:2]
    print("TeacherHelper mock OpenAI server")
    print("  base URL : http://%s:%d/v1" % (host, port))
    print("  chat     : POST /v1/chat/completions  (or /mode/<mode>/v1/chat/completions)")
    print("  audio    : POST /v1/audio/transcriptions")
    print("  health   : GET  /health")
    print("  mode     : %s" % args.mode)
    print("  modes    : %s" % ", ".join(MODES))
    print("  auth     : %s" % ("Bearer token required (--require-key)" if args.require_key else "any/missing token accepted"))
    sys.stdout.flush()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop_event.set()
        server.server_close()
        print("mock server stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
