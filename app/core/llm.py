"""大模型 HTTP/SSE 流式调用（仅标准库，可取消、硬超时、有限重试）。"""

from __future__ import annotations

import errno
import http.client
import io
import json
import logging
import math
import select
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence
from urllib.parse import urlsplit

from .errors import LLMError

logger = logging.getLogger("teacherhelper.llm")

_POLL_SECONDS = 0.2
_BACKOFF_SECONDS = 0.4
_RETRY_MIN_REMAINING = 1.0
_MAX_ERROR_BODY = 4096
_MAX_JSON_BODY = 8 * 1024 * 1024


@dataclass
class LLMResult:
    text: str
    finish_reason: str
    timed_out: bool = False
    first_token_seconds: float | None = None
    elapsed_seconds: float = 0.0
    attempts: int = 1
    cancelled: bool = False


class LLMStreamHandle:
    """线程安全的取消句柄。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


def build_chat_url(base_url: str) -> str:
    url = str(base_url or "").strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"


def build_messages(
    system_prompt: str,
    history: Sequence[Mapping[str, str]],
    user_text: str,
) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": str(system_prompt or "")}]
    for item in history or []:
        if not isinstance(item, Mapping):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        content = item.get("content", "")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = str(content)
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": str(user_text)})
    return messages


class _Cancelled(Exception):
    pass


class _TotalTimeout(Exception):
    pass


class _FirstTokenTimeout(Exception):
    pass


class _NetworkError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _HttpStatusError(Exception):
    def __init__(self, status: int, server_message: str = ""):
        super().__init__(str(status))
        self.status = status
        self.server_message = server_message


@dataclass
class _AttemptState:
    parts: list[str]
    first_token_time: float | None = None
    finish_reason: str = ""
    saw_done: bool = False


class _AttemptContext:
    def __init__(
        self,
        handle: LLMStreamHandle | None,
        start_time: float,
        total_deadline: float,
        first_deadline: float,
        state: _AttemptState,
    ) -> None:
        self.handle = handle
        self.start_time = start_time
        self.total_deadline = total_deadline
        self.first_deadline = first_deadline
        self.state = state

    def check(self) -> None:
        if self.handle is not None and self.handle.cancelled:
            raise _Cancelled()
        now = time.monotonic()
        if now >= self.total_deadline:
            raise _TotalTimeout()
        if self.state.first_token_time is None and now >= self.first_deadline:
            raise _FirstTokenTimeout()


def _redact(text: str, api_key: str) -> str:
    value = str(text or "")
    key = "" if api_key is None else str(api_key)
    if key:
        value = value.replace(key, "***")
    return value


def _squash(text: str) -> str:
    return " ".join(str(text or "").split())


def _parse_error_message(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        obj = json.loads(text)
    except Exception:  # noqa: BLE001
        return _squash(text)[:300]
    if isinstance(obj, Mapping):
        err = obj.get("error")
        if isinstance(err, Mapping):
            msg = err.get("message")
            if isinstance(msg, str) and msg.strip():
                return _squash(msg)[:300]
        if isinstance(err, str) and err.strip():
            return _squash(err)[:300]
        for name in ("message", "detail", "msg"):
            msg = obj.get(name)
            if isinstance(msg, str) and msg.strip():
                return _squash(msg)[:300]
    return ""


def _http_error_message(status: int, server_message: str, api_key: str) -> str:
    if 500 <= status <= 599:
        base = "模型服务暂时不可用，请稍后重试"
    elif status == 401:
        base = "API Key 无效或已过期，请到设置中检查"
    elif status == 403:
        base = "没有访问权限，请检查 API Key 权限或账户状态"
    elif status == 404:
        base = "接口地址或模型不存在，请检查 Base URL 和模型名称"
    elif status == 429:
        base = "请求过于频繁或额度不足，请稍后重试"
    elif status == 400:
        base = "请求参数有误，请检查模型名称、最大输出长度或请求内容"
    else:
        base = f"模型服务返回错误（HTTP {status}），请检查服务配置或稍后重试"
    detail = _redact(_squash(server_message), api_key)[:200]
    if detail:
        return f"{base}（{detail}）"
    return base + "。"


def _http_code_and_retryable(status: int) -> tuple[str, bool]:
    if 500 <= status <= 599:
        return "http_5xx", True
    if status == 429:
        return "http_429", True
    if status in (400, 401, 403, 404):
        return f"http_{status}", False
    return f"http_{status}", False


class _SocketReader(io.RawIOBase):
    """把 socket 包装为可中断的 RawIO，供 http.client.HTTPResponse 增量解析。"""

    def __init__(self, sock: socket.socket, check: Callable[[], None]) -> None:
        super().__init__()
        self._sock = sock
        self._check = check

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:  # type: ignore[override]
        self._check()
        view = memoryview(b)
        if view.format != "B":
            view = view.cast("B")
        size = len(view)
        if size == 0:
            return 0
        while True:
            self._check()
            try:
                data = self._sock.recv(size)
            except (socket.timeout, TimeoutError, BlockingIOError):
                continue
            except ssl.SSLWantReadError:
                continue
            except ssl.SSLWantWriteError:
                continue
            except OSError as exc:
                raise _NetworkError(f"读取模型响应时网络连接异常（{exc.__class__.__name__}）。") from exc
            if not data:
                return 0
            n = len(data)
            view[:n] = data
            return n

    def close(self) -> None:
        # 底层 socket 由调用方负责关闭，避免 HTTPResponse 提前关闭。
        super().close()


class _ReaderAdapter:
    def __init__(self, raw: _SocketReader) -> None:
        self._raw = raw

    def makefile(self, mode: str = "rb", *args, **kwargs):
        return io.BufferedReader(self._raw)


def _connect_socket(
    host: str,
    port: int,
    use_tls: bool,
    ctx: _AttemptContext,
) -> socket.socket:
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise _NetworkError("无法解析模型服务地址，请检查 Base URL 或网络连接。") from exc
    last_reason = "连接失败"
    for family, socktype, proto, _canon, sockaddr in infos:
        ctx.check()
        sock = socket.socket(family, socktype, proto)
        try:
            sock.setblocking(False)
            error = sock.connect_ex(sockaddr)
            connected = False
            if error in (0, errno.EISCONN):
                connected = True
            elif error in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY):
                while True:
                    ctx.check()
                    try:
                        _r, writable, exceptional = select.select([], [sock], [sock], 0.05)
                    except (OSError, ValueError) as exc:
                        raise _NetworkError("连接模型服务时网络异常。") from exc
                    if exceptional:
                        last_reason = "连接被拒绝或不可达"
                        break
                    if writable:
                        so_error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        if so_error == 0:
                            connected = True
                            break
                        last_reason = "连接被拒绝或不可达"
                        break
                if not connected:
                    sock.close()
                    continue
            else:
                last_reason = "连接被拒绝或不可达"
                sock.close()
                continue

            if use_tls:
                try:
                    ssl_ctx = ssl.create_default_context()
                    tls_sock = ssl_ctx.wrap_socket(
                        sock, server_hostname=host, do_handshake_on_connect=False
                    )
                except Exception as exc:  # noqa: BLE001
                    sock.close()
                    raise _NetworkError("初始化模型服务 HTTPS 安全连接失败。") from exc
                sock = tls_sock
                while True:
                    ctx.check()
                    try:
                        sock.do_handshake()
                        break
                    except ssl.SSLWantReadError:
                        try:
                            select.select([sock], [], [], 0.05)
                        except (OSError, ValueError):
                            pass
                    except ssl.SSLWantWriteError:
                        try:
                            select.select([], [sock], [], 0.05)
                        except (OSError, ValueError):
                            pass
                    except ssl.SSLCertVerificationError as exc:
                        sock.close()
                        raise _NetworkError("模型服务 HTTPS 证书校验失败，请检查系统时间或服务地址。") from exc
                    except ssl.SSLError as exc:
                        sock.close()
                        raise _NetworkError("模型服务 HTTPS 安全连接失败。") from exc
            sock.setblocking(True)
            sock.settimeout(_POLL_SECONDS)
            return sock
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
            try:
                sock.close()
            except OSError:
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                sock.close()
            except OSError:
                pass
            last_reason = "连接异常"
    raise _NetworkError(f"无法连接模型服务（{last_reason}）。")


def _validate_chat_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise LLMError(
            "模型 API 地址格式无效，请在设置中填写正确的 Base URL。",
            code="invalid_url",
            retryable=False,
            attempts=0,
        ) from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise LLMError(
            "模型 API 地址无效，请填写以 http:// 或 https:// 开头的 Base URL。",
            code="invalid_url",
            retryable=False,
            attempts=0,
        )


def _send_request(
    config,
    api_key: str,
    messages: Sequence[Mapping[str, str]],
    url: str,
    ctx: _AttemptContext,
) -> socket.socket:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    ctx.check()
    sock = _connect_socket(host, port, scheme == "https", ctx)

    payload = json.dumps(
        {
            "model": str(getattr(config, "model", "") or ""),
            "messages": list(messages),
            "temperature": float(getattr(config, "temperature", 0.3)),
            "max_tokens": int(getattr(config, "max_tokens", 1024)),
            "stream": True,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "TeacherHelper/1.0",
    }
    key = "" if api_key is None else str(api_key)
    if key:
        headers["Authorization"] = "Bearer " + key

    if scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=_POLL_SECONDS)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=_POLL_SECONDS)
    conn.sock = sock
    try:
        ctx.check()
        sock.settimeout(0.5)
        conn.request("POST", path, body=payload, headers=headers)
    except (_Cancelled, _TotalTimeout, _FirstTokenTimeout):
        raise
    except (socket.timeout, TimeoutError) as exc:
        raise _NetworkError("发送模型请求超时。") from exc
    except (http.client.HTTPException, ValueError, UnicodeError) as exc:
        raise LLMError(
            "模型 API 地址或请求格式无效，请检查 Base URL。",
            code="invalid_url",
            retryable=False,
        ) from exc
    except OSError as exc:
        raise _NetworkError(f"发送模型请求失败（{exc.__class__.__name__}）。") from exc
    finally:
        try:
            sock.settimeout(_POLL_SECONDS)
        except OSError:
            pass
    return sock


def _read_error_body(resp: http.client.HTTPResponse, ctx: _AttemptContext) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total < _MAX_ERROR_BODY:
        ctx.check()
        try:
            piece = resp.read1(min(1024, _MAX_ERROR_BODY - total))
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout):
            raise
        except http.client.HTTPException:
            break
        except OSError:
            break
        if not piece:
            break
        chunks.append(piece)
        total += len(piece)
    return b"".join(chunks)


def _read_sse(
    resp: http.client.HTTPResponse,
    ctx: _AttemptContext,
    state: _AttemptState,
    emit: Callable[[str], None],
    initial: bytes = b"",
) -> None:
    buffer = bytearray(initial)
    data_lines: list[str] = []

    def dispatch() -> bool:
        if not data_lines:
            return False
        payload = "\n".join(data_lines)
        data_lines.clear()
        if payload.strip() == "[DONE]":
            state.saw_done = True
            return True
        try:
            obj = json.loads(payload)
        except Exception as exc:  # noqa: BLE001
            raise _NetworkError("模型流式响应格式异常。") from exc
        if isinstance(obj, Mapping):
            err = obj.get("error")
            if err:
                if isinstance(err, Mapping):
                    message = err.get("message") or str(err)
                else:
                    message = str(err)
                message = _squash(message)[:200]
                raise LLMError(
                    f"模型服务返回错误：{message}" if message else "模型服务返回错误。",
                    code="api_error",
                    retryable=False,
                )
            choices = obj.get("choices")
            if isinstance(choices, list) and choices:
                choice = choices[0]
                if isinstance(choice, Mapping):
                    delta = choice.get("delta")
                    if isinstance(delta, Mapping):
                        content = delta.get("content")
                        if isinstance(content, str) and content:
                            emit(content)
                    finish = choice.get("finish_reason")
                    if isinstance(finish, str) and finish:
                        state.finish_reason = finish
        return False

    def process_line(raw_line: bytes) -> bool:
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _NetworkError("模型流式响应编码异常。") from exc
        if line == "":
            return dispatch()
        if line.startswith(":"):
            return False
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
        return False

    while True:
        if state.finish_reason or state.saw_done:
            return
        try:
            piece = resp.read1(4096)
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
            raise
        except http.client.IncompleteRead as exc:
            raise _NetworkError("模型响应中途断开，连接不完整。") from exc
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"读取模型响应失败（{exc.__class__.__name__}）。") from exc
        if not piece:
            if buffer:
                raw_line = bytes(buffer)
                buffer.clear()
                if raw_line.endswith(b"\r"):
                    raw_line = raw_line[:-1]
                if process_line(raw_line):
                    return
            if dispatch():
                return
            if state.finish_reason or state.saw_done:
                return
            raise _NetworkError("模型响应中途断开，连接不完整。")
        buffer.extend(piece)
        while True:
            newline = buffer.find(b"\n")
            if newline == -1:
                break
            raw_line = bytes(buffer[:newline])
            del buffer[:newline + 1]
            if raw_line.endswith(b"\r"):
                raw_line = raw_line[:-1]
            if process_line(raw_line):
                return
            if state.finish_reason:
                return


def _read_json_body(
    resp: http.client.HTTPResponse,
    ctx: _AttemptContext,
    state: _AttemptState,
    emit: Callable[[str], None],
    initial: bytes = b"",
) -> None:
    chunks: list[bytes] = []
    total = 0
    if initial:
        chunks.append(initial)
        total += len(initial)
    while True:
        ctx.check()
        try:
            piece = resp.read1(65536)
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
            raise
        except http.client.IncompleteRead as exc:
            raise _NetworkError("模型响应中途断开，连接不完整。") from exc
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"读取模型响应失败（{exc.__class__.__name__}）。") from exc
        if not piece:
            break
        total += len(piece)
        if total > _MAX_JSON_BODY:
            raise _NetworkError("模型服务返回的内容过大。")
        chunks.append(piece)
    raw = b"".join(chunks)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise _NetworkError("模型服务返回的数据格式无效。") from exc
    if not isinstance(obj, Mapping):
        raise _NetworkError("模型服务返回的数据格式无效。")
    err = obj.get("error")
    if err:
        message = err.get("message") if isinstance(err, Mapping) else str(err)
        message = _squash(message or "")[:200]
        raise LLMError(
            f"模型服务返回错误：{message}" if message else "模型服务返回错误。",
            code="api_error",
            retryable=False,
        )
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise _NetworkError("模型服务返回的数据缺少 choices。")
    choice = choices[0]
    message_obj = choice.get("message")
    content = message_obj.get("content") if isinstance(message_obj, Mapping) else None
    if isinstance(content, str) and content:
        emit(content)
    finish = choice.get("finish_reason")
    if isinstance(finish, str) and finish:
        state.finish_reason = finish


def _stream_once(
    config,
    api_key: str,
    messages: Sequence[Mapping[str, str]],
    url: str,
    ctx: _AttemptContext,
    state: _AttemptState,
    emit: Callable[[str], None],
) -> None:
    sock: socket.socket | None = None
    resp: http.client.HTTPResponse | None = None
    try:
        sock = _send_request(config, api_key, messages, url, ctx)
        raw = _SocketReader(sock, ctx.check)
        adapter = _ReaderAdapter(raw)
        resp = http.client.HTTPResponse(adapter, method="POST")
        try:
            resp.begin()
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout):
            raise
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"模型服务响应异常（{exc.__class__.__name__}）。") from exc
        status = int(resp.status)
        if not (200 <= status < 300):
            body = _read_error_body(resp, ctx)
            message = _parse_error_message(body)
            raise _HttpStatusError(status, message)
        content_type = (resp.getheader("Content-Type") or "").lower()
        if "text/event-stream" in content_type:
            _read_sse(resp, ctx, state, emit)
        elif "json" in content_type:
            _read_json_body(resp, ctx, state, emit)
        else:
            try:
                initial = resp.read1(4096)
            except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
                raise
            except http.client.IncompleteRead as exc:
                raise _NetworkError("模型响应中途断开，连接不完整。") from exc
            except (http.client.HTTPException, OSError, ValueError) as exc:
                raise _NetworkError(f"读取模型响应失败（{exc.__class__.__name__}）。") from exc
            if not initial:
                return
            if initial.lstrip().startswith(b"{"):
                _read_json_body(resp, ctx, state, emit, initial=initial)
            else:
                _read_sse(resp, ctx, state, emit, initial=initial)
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _wait_backoff(
    handle: LLMStreamHandle | None,
    sleep: Callable[[float], None],
    total_deadline: float,
    seconds: float,
) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 1e-9:
        if handle is not None and handle.cancelled:
            raise _Cancelled()
        if time.monotonic() >= total_deadline:
            raise _TotalTimeout()
        step = min(0.1, remaining)
        sleep(step)
        remaining -= step
    if handle is not None and handle.cancelled:
        raise _Cancelled()
    if time.monotonic() >= total_deadline:
        raise _TotalTimeout()


def stream_chat(
    config,
    api_key: str,
    messages: Sequence[Mapping[str, str]],
    *,
    on_first_token: Callable[[], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
    handle: LLMStreamHandle | None = None,
    sleep: Callable[[float], None] = time.sleep,
    deadline_seconds: float | None = None,
) -> LLMResult:
    start = time.monotonic()

    def elapsed() -> float:
        return time.monotonic() - start

    if deadline_seconds is not None:
        try:
            total_limit = float(deadline_seconds)
        except (TypeError, ValueError):
            total_limit = 40.0
    else:
        try:
            total_limit = float(getattr(config, "total_timeout", 40.0))
        except (TypeError, ValueError):
            total_limit = 40.0
    if not math.isfinite(total_limit):
        total_limit = 40.0
    total_limit = max(0.0, total_limit)
    total_deadline = start + total_limit

    try:
        first_limit = float(getattr(config, "first_token_timeout", 8.0))
    except (TypeError, ValueError):
        first_limit = 8.0
    if not math.isfinite(first_limit) or first_limit <= 0:
        first_limit = 0.01

    def cancelled_result(state: _AttemptState, attempts: int) -> LLMResult:
        return LLMResult(
            text="".join(state.parts),
            finish_reason="cancelled",
            timed_out=False,
            first_token_seconds=state.first_token_time,
            elapsed_seconds=elapsed(),
            attempts=attempts,
            cancelled=True,
        )

    def timeout_result(state: _AttemptState, attempts: int) -> LLMResult:
        return LLMResult(
            text="".join(state.parts),
            finish_reason="timeout",
            timed_out=True,
            first_token_seconds=state.first_token_time,
            elapsed_seconds=elapsed(),
            attempts=attempts,
            cancelled=False,
        )

    def timeout_no_content(attempts: int) -> LLMError:
        return LLMError(
            f"模型服务响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
            code="timeout_no_content",
            retryable=True,
            first_token_seconds=None,
            elapsed_seconds=elapsed(),
            attempts=attempts,
        )

    base_url = str(getattr(config, "base_url", "") or "").strip()
    model = str(getattr(config, "model", "") or "").strip()
    if not base_url:
        raise LLMError(
            "模型 API 地址未配置，请到设置中填写 Base URL。",
            code="invalid_config",
            retryable=False,
            elapsed_seconds=elapsed(),
            attempts=0,
        )
    if not model:
        raise LLMError(
            "模型名称未配置，请到设置中填写模型名称。",
            code="invalid_config",
            retryable=False,
            elapsed_seconds=elapsed(),
            attempts=0,
        )
    url = build_chat_url(base_url)
    _validate_chat_url(url)

    parts: list[str] = []
    total_attempts = 0
    backoff_seconds = _BACKOFF_SECONDS

    while True:
        state = _AttemptState(parts=parts)
        if handle is not None and handle.cancelled:
            return cancelled_result(state, total_attempts)
        now = time.monotonic()
        if now >= total_deadline:
            if parts:
                return timeout_result(state, total_attempts)
            raise timeout_no_content(total_attempts)
        if total_attempts >= 2:
            raise timeout_no_content(total_attempts)

        total_attempts += 1
        attempt_start = now
        first_deadline = min(total_deadline, attempt_start + first_limit)
        ctx = _AttemptContext(handle, start, total_deadline, first_deadline, state)

        def emit(content: str) -> None:
            if state.first_token_time is None:
                state.first_token_time = elapsed()
                if on_first_token is not None:
                    try:
                        on_first_token()
                    except Exception:  # noqa: BLE001
                        logger.exception("on_first_token 回调发生异常")
            state.parts.append(content)
            if on_delta is not None:
                try:
                    on_delta(content)
                except Exception:  # noqa: BLE001
                    logger.exception("on_delta 回调发生异常")

        failure_message: str | None = None
        failure_code = "network"
        failure_retryable = True
        failure_kind = "network"
        try:
            _stream_once(config, api_key, messages, url, ctx, state, emit)
            if not state.parts:
                failure_message = "模型服务未返回任何内容。"
                failure_code = "network"
                failure_retryable = True
                failure_kind = "network"
            else:
                finish_reason = "length" if state.finish_reason == "length" else "stop"
                result = LLMResult(
                    text="".join(state.parts),
                    finish_reason=finish_reason,
                    timed_out=False,
                    first_token_seconds=state.first_token_time,
                    elapsed_seconds=elapsed(),
                    attempts=total_attempts,
                    cancelled=False,
                )
                logger.debug(
                    "LLM 完成：finish_reason=%s attempts=%d elapsed=%.2fs",
                    result.finish_reason,
                    result.attempts,
                    result.elapsed_seconds,
                )
                return result
        except _Cancelled:
            return cancelled_result(state, total_attempts)
        except _TotalTimeout:
            if state.parts:
                return timeout_result(state, total_attempts)
            raise timeout_no_content(total_attempts) from None
        except _FirstTokenTimeout:
            if state.parts:
                return timeout_result(state, total_attempts)
            now = time.monotonic()
            if total_attempts < 2 and (total_deadline - now) > _RETRY_MIN_REMAINING:
                try:
                    _wait_backoff(handle, sleep, total_deadline, backoff_seconds)
                except _Cancelled:
                    return cancelled_result(state, total_attempts)
                except _TotalTimeout:
                    raise timeout_no_content(total_attempts) from None
                continue
            message = (
                f"等待模型首个内容超时（首 token 时限 {first_limit:g} 秒），"
                "请检查网络或稍后重试。"
            )
            logger.info(
                "LLM 首 token 超时：attempts=%d elapsed=%.2fs",
                total_attempts,
                elapsed(),
            )
            raise LLMError(
                message,
                code="first_token_timeout",
                retryable=True,
                first_token_seconds=None,
                elapsed_seconds=elapsed(),
                attempts=total_attempts,
            ) from None
        except _HttpStatusError as exc:
            failure_message = _http_error_message(exc.status, exc.server_message, api_key)
            failure_code, failure_retryable = _http_code_and_retryable(exc.status)
            failure_kind = "http"
        except _NetworkError as exc:
            failure_message = exc.message
            failure_code = "network"
            failure_retryable = True
            failure_kind = "network"
        except LLMError as exc:
            text = "".join(state.parts)
            raise LLMError(
                _redact(exc.message, api_key),
                code=exc.code,
                retryable=exc.retryable,
                partial_text=text,
                first_token_seconds=state.first_token_time,
                elapsed_seconds=elapsed(),
                attempts=total_attempts,
            ) from None

        # 无内容失败：按契约决定是否重试。
        text = "".join(state.parts)
        now = time.monotonic()
        can_retry = (
            failure_message is not None
            and failure_retryable
            and not text
            and total_attempts < 2
            and (total_deadline - now) > _RETRY_MIN_REMAINING
        )
        if can_retry:
            try:
                _wait_backoff(handle, sleep, total_deadline, backoff_seconds)
            except _Cancelled:
                return cancelled_result(state, total_attempts)
            except _TotalTimeout:
                raise timeout_no_content(total_attempts) from None
            continue

        if failure_kind == "network" and text:
            message = "模型响应中断，已保留部分内容，请重试。"
        else:
            message = failure_message or "模型服务调用失败。"
        logger.info(
            "LLM 失败：code=%s attempts=%d elapsed=%.2fs",
            failure_code,
            total_attempts,
            elapsed(),
        )
        raise LLMError(
            message,
            code=failure_code,
            retryable=failure_retryable,
            partial_text=text,
            first_token_seconds=state.first_token_time,
            elapsed_seconds=elapsed(),
            attempts=total_attempts,
        ) from None
