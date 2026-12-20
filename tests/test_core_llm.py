"""LLM 流式调用测试：全部连接本地 127.0.0.1 mock，无公网依赖。"""

from __future__ import annotations

import logging
import threading
import time

import pytest

from app.core.config import LLMConfig
from app.core.errors import LLMError
from app.core.llm import (
    LLMResult,
    LLMStreamHandle,
    build_chat_url,
    build_messages,
    stream_chat,
)

SIMPLE_MESSAGES = [{"role": "user", "content": "你好"}]


def _chat_url(server) -> str:
    return f"{server.url}/v1"


def _normal_cfg(make_llm_config, server, **overrides):
    return make_llm_config(_chat_url(server), **overrides)


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------


def test_build_chat_url_variants():
    assert build_chat_url("https://x/v1") == "https://x/v1/chat/completions"
    assert build_chat_url("https://x/v1/") == "https://x/v1/chat/completions"
    assert build_chat_url("https://x/v1///") == "https://x/v1/chat/completions"
    assert build_chat_url("  https://x/v1  ") == "https://x/v1/chat/completions"
    assert (
        build_chat_url("https://x/v1/chat/completions")
        == "https://x/v1/chat/completions"
    )
    assert (
        build_chat_url("https://x/v1/chat/completions/")
        == "https://x/v1/chat/completions"
    )
    assert build_chat_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1/chat/completions"


def test_build_messages_filters_and_orders():
    history = [
        {"role": "system", "content": "不应保留的历史系统消息"},
        {"role": "user", "content": "历史问题"},
        {"role": "assistant", "content": "历史回答"},
        {"role": "tool", "content": "工具结果"},
        {"role": "assistant", "content": None},
        {"role": "user", "content": 123},
        {"role": "other", "content": "忽略"},
        "not-a-mapping",
    ]
    messages = build_messages("你是老师助手", history, "当前问题")
    assert messages[0] == {"role": "system", "content": "你是老师助手"}
    assert messages[-1] == {"role": "user", "content": "当前问题"}
    assert [m["role"] for m in messages] == [
        "system",
        "user",
        "assistant",
        "assistant",
        "user",
        "user",
    ]
    assert messages[1] == {"role": "user", "content": "历史问题"}
    assert messages[2] == {"role": "assistant", "content": "历史回答"}
    assert messages[3] == {"role": "assistant", "content": ""}
    assert messages[4] == {"role": "user", "content": "123"}
    # system_prompt 为空也保留空 system；空 history 仅 system + user
    assert build_messages("", [], "只问一句") == [
        {"role": "system", "content": ""},
        {"role": "user", "content": "只问一句"},
    ]


# ---------------------------------------------------------------------------
# 请求校验
# ---------------------------------------------------------------------------


def test_invalid_config_and_url_raise_before_network(mock_server, make_llm_config):
    base = _chat_url(mock_server)

    with pytest.raises(LLMError) as excinfo:
        stream_chat(LLMConfig(base_url="", model="mock-model"), "k", SIMPLE_MESSAGES)
    assert excinfo.value.code == "invalid_config"
    assert excinfo.value.attempts == 0
    assert excinfo.value.retryable is False
    assert "Base URL" in str(excinfo.value)

    with pytest.raises(LLMError) as excinfo2:
        stream_chat(LLMConfig(base_url=base, model=""), "k", SIMPLE_MESSAGES)
    assert excinfo2.value.code == "invalid_config"
    assert excinfo2.value.attempts == 0

    for bad in ("ftp://127.0.0.1/v1", "not-a-url", "http://"):
        with pytest.raises(LLMError) as excinfo3:
            stream_chat(
                make_llm_config(bad), "k", SIMPLE_MESSAGES, deadline_seconds=1.0
            )
        assert excinfo3.value.code == "invalid_url"
        assert excinfo3.value.attempts == 0
        assert excinfo3.value.retryable is False

    assert mock_server.chat_requests == []


# ---------------------------------------------------------------------------
# 正常流式 / 非流式 / 特殊 SSE
# ---------------------------------------------------------------------------


def test_stream_normal_sse_callbacks_request_and_result(
    mock_server, make_llm_config
):
    cfg = _normal_cfg(make_llm_config, mock_server)
    deltas: list[str] = []
    first_calls: list[float] = []

    def on_first():
        first_calls.append(time.monotonic())

    result = stream_chat(
        cfg,
        "sk-normal-test-key",
        SIMPLE_MESSAGES,
        on_first_token=on_first,
        on_delta=deltas.append,
    )

    assert isinstance(result, LLMResult)
    assert result.text == "你好，世界！"
    assert result.finish_reason == "stop"
    assert result.timed_out is False
    assert result.cancelled is False
    assert result.attempts == 1
    assert result.first_token_seconds is not None
    assert 0.0 <= result.first_token_seconds <= result.elapsed_seconds
    assert result.elapsed_seconds < 1.2
    assert deltas == ["你好，", "世界！"]
    assert len(first_calls) == 1

    assert mock_server.chat_request_count == 1
    req = mock_server.chat_requests[0]
    assert req["path"].endswith("/v1/chat/completions")
    headers = req["headers"]
    assert headers["authorization"] == "Bearer sk-normal-test-key"
    assert headers["content-type"].startswith("application/json")
    assert "text/event-stream" in headers["accept"]
    assert headers["user-agent"].startswith("TeacherHelper/")
    body = req["body"]
    assert body["model"] == "mock-model"
    assert body["stream"] is True
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 64
    assert body["messages"] == SIMPLE_MESSAGES


def test_stream_without_api_key_omits_authorization_header(
    mock_server, make_llm_config
):
    cfg = _normal_cfg(make_llm_config, mock_server)
    result = stream_chat(cfg, "", SIMPLE_MESSAGES)
    assert result.text == "你好，世界！"
    assert "authorization" not in mock_server.chat_requests[0]["headers"]


def test_stream_non_stream_json_fallback(mock_server, make_llm_config):
    server = mock_server
    server.mode = "non-stream-json"
    server.non_stream_text = "非流式 JSON 回答（测试）"
    cfg = _normal_cfg(make_llm_config, server)
    deltas: list[str] = []
    first_calls: list[int] = []

    result = stream_chat(
        cfg,
        "sk-json-key",
        SIMPLE_MESSAGES,
        on_first_token=lambda: first_calls.append(1),
        on_delta=deltas.append,
    )
    assert result.text == "非流式 JSON 回答（测试）"
    assert result.finish_reason == "stop"
    assert result.timed_out is False
    assert result.cancelled is False
    assert result.attempts == 1
    assert result.first_token_seconds is not None
    assert deltas == ["非流式 JSON 回答（测试）"]
    assert len(first_calls) == 1
    assert server.chat_request_count == 1
    # 请求仍然声明 stream=true，由服务端决定忽略
    assert server.chat_requests[0]["body"]["stream"] is True


def test_stream_finish_reason_length_is_passed_through(mock_server, make_llm_config):
    server = mock_server
    server.mode = "length"
    cfg = _normal_cfg(make_llm_config, server)
    result = stream_chat(cfg, "sk-len", SIMPLE_MESSAGES)
    assert result.text == "长度限制的回答"
    assert result.finish_reason == "length"
    assert result.timed_out is False
    assert result.cancelled is False
    assert result.attempts == 1
    assert server.chat_request_count == 1


def test_stream_ignores_reasoning_content(mock_server, make_llm_config):
    server = mock_server
    server.mode = "reasoning"
    cfg = _normal_cfg(make_llm_config, server)
    deltas: list[str] = []
    first_calls: list[int] = []
    result = stream_chat(
        cfg,
        "sk-reason",
        SIMPLE_MESSAGES,
        on_first_token=lambda: first_calls.append(1),
        on_delta=deltas.append,
    )
    assert result.text == "最终答案"
    assert "思考过程" not in result.text
    assert deltas == ["最终答案"]
    assert len(first_calls) == 1
    assert result.finish_reason == "stop"


@pytest.mark.parametrize("mode", ["chinese-split", "sse-tricky"])
def test_stream_handles_split_multibyte_utf8_and_crlf_comments(
    mock_servers, make_llm_config, mode
):
    server = mock_servers(mode)
    cfg = _normal_cfg(make_llm_config, server)
    deltas: list[str] = []
    result = stream_chat(cfg, "sk-split", SIMPLE_MESSAGES, on_delta=deltas.append)
    assert result.text == "中文分块测试"
    assert deltas == ["中文", "分块测试"]
    assert result.finish_reason == "stop"
    assert result.attempts == 1
    assert server.chat_request_count == 1


def test_callback_exceptions_do_not_break_stream(mock_server, make_llm_config):
    cfg = _normal_cfg(make_llm_config, mock_server)

    def bad_first():
        raise RuntimeError("on_first_token 回调失败测试")

    def bad_delta(_chunk):
        raise ValueError("on_delta 回调失败测试")

    result = stream_chat(
        cfg,
        "sk-callback",
        SIMPLE_MESSAGES,
        on_first_token=bad_first,
        on_delta=bad_delta,
    )
    assert result.text == "你好，世界！"
    assert result.finish_reason == "stop"
    assert result.attempts == 1


# ---------------------------------------------------------------------------
# HTTP 错误：文案、重试与脱敏
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, expected_message, retryable, expected_code, expected_requests",
    [
        ("401", "API Key 无效或已过期", False, "http_401", 1),
        ("403", "没有访问权限", False, "http_403", 1),
        ("404", "接口地址或模型不存在", False, "http_404", 1),
        ("400", "请求参数有误", False, "http_400", 1),
        ("429", "请求过于频繁或额度不足", True, "http_429", 2),
        ("500", "模型服务暂时不可用", True, "http_5xx", 2),
        ("503", "模型服务暂时不可用", True, "http_5xx", 2),
    ],
)
def test_http_error_messages_and_retry_policy(
    mock_servers,
    make_llm_config,
    status,
    expected_message,
    retryable,
    expected_code,
    expected_requests,
):
    server = mock_servers(status, error_message="mock 服务端错误详情")
    cfg = _normal_cfg(make_llm_config, server)

    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-status-key", SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == expected_code
    assert err.retryable is retryable
    assert err.attempts == expected_requests
    assert err.partial_text == ""
    assert expected_message in str(err)
    assert "mock 服务端错误详情" in str(err)
    assert server.chat_request_count == expected_requests


def test_http_error_redacts_api_key_in_message_and_logs(
    mock_servers, make_llm_config, caplog
):
    secret = "sk-super-secret-401-abcdef"
    server = mock_servers(
        "401", error_message="认证失败", echo_auth_in_error=True
    )
    cfg = _normal_cfg(make_llm_config, server)
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.llm"):
        with pytest.raises(LLMError) as excinfo:
            stream_chat(cfg, secret, SIMPLE_MESSAGES)

    message = str(excinfo.value)
    assert "认证失败" in message
    assert "***" in message
    assert secret not in message
    assert secret not in caplog.text
    # 发往服务端的请求本身仍带 Bearer 头
    assert server.chat_requests[0]["headers"]["authorization"] == f"Bearer {secret}"
    # 401 不重试
    assert server.chat_request_count == 1
    assert excinfo.value.attempts == 1


def test_sse_error_event_is_non_retryable_and_redacted(
    mock_servers, make_llm_config, caplog
):
    secret = "sk-stream-error-secret-xyz"
    server = mock_servers(
        "error-stream", error_message="流内错误", echo_auth_in_error=True
    )
    cfg = _normal_cfg(make_llm_config, server)
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.llm"):
        with pytest.raises(LLMError) as excinfo:
            stream_chat(cfg, secret, SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == "api_error"
    assert err.retryable is False
    assert err.attempts == 1
    assert err.partial_text == ""
    text = str(err)
    assert "模型服务返回错误" in text
    assert "流内错误" in text
    assert "***" in text
    assert secret not in text
    assert secret not in caplog.text
    assert server.chat_request_count == 1


# ---------------------------------------------------------------------------
# 首 token 超时 / 重试
# ---------------------------------------------------------------------------


def test_first_token_timeout_retries_once_then_succeeds(
    mock_servers, make_llm_config
):
    server = mock_servers("slow-first-token", first_token_delay=0.8, slow_always=False)
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=1.5
    )
    result = stream_chat(cfg, "sk-first-retry", SIMPLE_MESSAGES)

    assert result.text == "你好，世界！"
    assert result.finish_reason == "stop"
    assert result.attempts == 2
    assert result.first_token_seconds is not None
    # 第一次 0.4s 超时 + 0.4s 退避，第二次立刻返回
    assert 0.7 <= result.first_token_seconds <= 1.35
    assert result.elapsed_seconds >= result.first_token_seconds
    assert server.chat_request_count == 2


def test_first_token_timeout_after_retry_raises(mock_servers, make_llm_config):
    server = mock_servers(
        "slow-first-token", first_token_delay=0.8, slow_always=True
    )
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=2.0
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-first-fail", SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == "first_token_timeout"
    assert err.retryable is True
    assert err.attempts == 2
    assert err.partial_text == ""
    assert err.first_token_seconds is None
    assert "首" in str(err) and "超时" in str(err)
    assert 0.7 <= err.elapsed_seconds < 1.9
    assert server.chat_request_count == 2


def test_first_token_timeout_without_remaining_budget_does_not_retry(
    mock_servers, make_llm_config
):
    server = mock_servers(
        "slow-first-token", first_token_delay=0.8, slow_always=True
    )
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=0.7
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-first-nobudget", SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == "first_token_timeout"
    assert err.retryable is True
    assert err.attempts == 1
    assert err.elapsed_seconds < 0.7
    assert server.chat_request_count == 1


# ---------------------------------------------------------------------------
# 总超时 / 部分内容
# ---------------------------------------------------------------------------


def test_total_timeout_returns_partial_result(mock_servers, make_llm_config):
    server = mock_servers("partial-then-stall", stall_seconds=5.0)
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=1.0
    )
    result = stream_chat(cfg, "sk-partial-timeout", SIMPLE_MESSAGES)

    assert result.text == "部分内容"
    assert result.finish_reason == "timeout"
    assert result.timed_out is True
    assert result.cancelled is False
    assert result.attempts == 1
    assert result.first_token_seconds is not None
    assert result.first_token_seconds < 0.6
    assert 0.9 <= result.elapsed_seconds < 2.2
    assert server.chat_request_count == 1


def test_total_timeout_without_content_raises_timeout_no_content(
    mock_servers, make_llm_config
):
    server = mock_servers("stall", stall_seconds=5.0)
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=1.0, total_timeout=0.6
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-no-content", SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == "timeout_no_content"
    assert err.retryable is True
    assert err.attempts == 1
    assert err.partial_text == ""
    assert err.first_token_seconds is None
    assert "超时" in str(err)
    assert 0.5 <= err.elapsed_seconds < 1.5
    assert server.chat_request_count == 1


def test_deadline_seconds_overrides_config_total_timeout(
    mock_servers, make_llm_config
):
    server = mock_servers("stall", stall_seconds=5.0)
    # 配置本身 total_timeout 很大，只靠 deadline_seconds 限制
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=8.0, total_timeout=30.0
    )
    started = time.monotonic()
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-deadline", SIMPLE_MESSAGES, deadline_seconds=0.6)
    wall = time.monotonic() - started
    assert excinfo.value.code == "timeout_no_content"
    assert excinfo.value.attempts == 1
    assert 0.5 <= wall < 1.5
    assert server.chat_request_count == 1


# ---------------------------------------------------------------------------
# 取消
# ---------------------------------------------------------------------------


def test_cancel_during_stream_returns_partial_within_300ms(
    mock_servers, make_llm_config
):
    server = mock_servers("partial-then-stall", stall_seconds=5.0)
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=1.0, total_timeout=5.0
    )
    handle = LLMStreamHandle()
    got_first = threading.Event()
    box: dict[str, object] = {}

    def on_delta(_chunk):
        got_first.set()

    def worker():
        try:
            box["result"] = stream_chat(
                cfg, "sk-cancel", SIMPLE_MESSAGES, handle=handle, on_delta=on_delta
            )
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=worker, name="llm-cancel-test", daemon=True)
    thread.start()
    assert got_first.wait(timeout=1.5)
    # 等两段内容都到达
    time.sleep(0.05)
    cancel_at = time.monotonic()
    handle.cancel()
    thread.join(timeout=1.0)
    returned_after = time.monotonic() - cancel_at

    assert not thread.is_alive()
    assert "error" not in box, box.get("error")
    result = box["result"]
    assert isinstance(result, LLMResult)
    assert result.cancelled is True
    assert result.finish_reason == "cancelled"
    assert result.timed_out is False
    assert result.text == "部分内容"
    assert result.attempts == 1
    assert result.first_token_seconds is not None
    assert returned_after < 0.3
    assert handle.cancelled is True
    assert server.chat_request_count == 1


def test_pre_cancelled_handle_makes_no_request(mock_server, make_llm_config):
    cfg = _normal_cfg(make_llm_config, mock_server)
    handle = LLMStreamHandle()
    assert handle.cancelled is False
    handle.cancel()
    assert handle.cancelled is True

    result = stream_chat(cfg, "sk-precancel", SIMPLE_MESSAGES, handle=handle)
    assert result.cancelled is True
    assert result.finish_reason == "cancelled"
    assert result.text == ""
    assert result.timed_out is False
    assert result.attempts == 0
    assert mock_server.chat_requests == []


def test_cancel_during_retry_backoff_returns_cancelled(
    mock_servers, make_llm_config
):
    server = mock_servers("500", error_message="暂时失败")
    cfg = _normal_cfg(make_llm_config, server)
    handle = LLMStreamHandle()
    sleeps: list[float] = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        handle.cancel()

    result = stream_chat(
        cfg,
        "sk-backoff-cancel",
        SIMPLE_MESSAGES,
        handle=handle,
        sleep=fake_sleep,
    )
    assert result.cancelled is True
    assert result.finish_reason == "cancelled"
    assert result.text == ""
    assert result.attempts == 1
    assert server.chat_request_count == 1
    assert sleeps and sleeps[0] == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# 流中途断网
# ---------------------------------------------------------------------------


def test_partial_then_disconnect_raises_network_with_partial(
    mock_servers, make_llm_config
):
    server = mock_servers("partial-then-disconnect")
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=1.5
    )
    deltas: list[str] = []
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-partial-disc", SIMPLE_MESSAGES, on_delta=deltas.append)

    err = excinfo.value
    assert err.code == "network"
    assert err.retryable is True
    assert err.attempts == 1
    assert err.partial_text == "断线前的部分"
    assert err.first_token_seconds is not None
    assert str(err) == "模型响应中断，已保留部分内容，请重试。"
    assert deltas == ["断线前的部分"]
    # 已有部分内容，不重试
    assert server.chat_request_count == 1


def test_disconnect_without_content_retries_once_then_raises_network(
    mock_servers, make_llm_config
):
    server = mock_servers("disconnect")
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=1.5
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-disconnect", SIMPLE_MESSAGES)

    err = excinfo.value
    assert err.code == "network"
    assert err.retryable is True
    assert err.attempts == 2
    assert err.partial_text == ""
    assert err.first_token_seconds is None
    assert "断开" in str(err) or "中断" in str(err)
    assert server.chat_request_count == 2


def test_disconnect_without_enough_remaining_budget_does_not_retry(
    mock_servers, make_llm_config
):
    server = mock_servers("disconnect")
    cfg = _normal_cfg(
        make_llm_config, server, first_token_timeout=0.4, total_timeout=0.8
    )
    with pytest.raises(LLMError) as excinfo:
        stream_chat(cfg, "sk-disconnect-short", SIMPLE_MESSAGES)
    assert excinfo.value.code == "network"
    assert excinfo.value.attempts == 1
    assert server.chat_request_count == 1


def test_connection_dropped_before_response_retries_then_network_error(
    make_llm_config,
):
    # 本地 127.0.0.1 的临时 TCP 服务：接受连接后立即关闭（不返回任何 HTTP 响应）
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    srv.settimeout(0.2)
    port = srv.getsockname()[1]
    stop = threading.Event()
    accepted: list[int] = []

    def serve():
        while not stop.is_set():
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            accepted.append(1)
            try:
                conn.close()
            except OSError:
                pass

    thread = threading.Thread(target=serve, name="drop-server", daemon=True)
    thread.start()
    try:
        cfg = make_llm_config(
            f"http://127.0.0.1:{port}/v1",
            first_token_timeout=0.4,
            total_timeout=1.5,
        )
        with pytest.raises(LLMError) as excinfo:
            stream_chat(cfg, "sk-dropped", SIMPLE_MESSAGES)
    finally:
        stop.set()
        try:
            srv.close()
        except OSError:
            pass
        thread.join(timeout=1.0)

    err = excinfo.value
    assert err.code == "network"
    assert err.retryable is True
    assert err.attempts == 2
    assert err.partial_text == ""
    assert len(accepted) >= 2
    assert err.elapsed_seconds < 1.4
