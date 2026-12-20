"""diagnostics.py 契约测试：各项检查、全部异常兜底、mock 集成的自检与报告格式。"""

from __future__ import annotations

import copy
import inspect
import re
import sys
import time
import types
from pathlib import Path

import pytest

import app.core.diagnostics as diag
from app.core.config import AppConfig
from app.core.diagnostics import CheckResult, format_report, run_self_check
from app.core.errors import LLMError
from app.core.llm import LLMResult
from app.core.search import SearchOutcome, SourceItem

LLM_SECRET = "sk-llm-secret-123"
SEARCH_SECRET = "sk-search-secret-456"
ASR_SECRET = "sk-asr-secret-789"


@pytest.fixture
def config(manager) -> AppConfig:
    return copy.deepcopy(manager.config)


class _FakeStream:
    def __init__(self, *, fail_start: bool = False, **kwargs):
        self.kwargs = kwargs
        self.fail_start = fail_start
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        if self.fail_start:
            raise RuntimeError("stream start denied")
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class _FakeSD:
    def __init__(self, devices=None, *, fail_query=False, fail_stream=False, fail_start=False):
        self.devices = devices if devices is not None else []
        self.fail_query = fail_query
        self.fail_stream = fail_stream
        self.fail_start = fail_start
        self.streams: list[_FakeStream] = []

    def query_devices(self):
        if self.fail_query:
            raise RuntimeError("query devices denied")
        return self.devices

    def RawInputStream(self, **kwargs):
        if self.fail_stream:
            raise RuntimeError("open stream denied")
        stream = _FakeStream(fail_start=self.fail_start, **kwargs)
        self.streams.append(stream)
        return stream


def _devices(count: int = 2):
    rows = []
    for i in range(count):
        rows.append(
            {
                "name": f"麦克风{i + 1}",
                "max_input_channels": 1,
                "default_samplerate": 16000.0,
            }
        )
    rows.append({"name": "扬声器", "max_input_channels": 0, "default_samplerate": 44100.0})
    return rows


# ---------------------------------------------------------------------------
# _check_storage
# ---------------------------------------------------------------------------


def test_check_storage_ok(paths, monkeypatch):
    monkeypatch.setattr(diag, "is_on_system_drive", lambda _p: False)
    status, detail = diag._check_storage(paths)
    assert status == "ok"
    assert str(paths.root) in detail
    assert str(paths.config_file) in detail
    assert str(paths.logs_dir) in detail
    assert str(paths.models_dir) in detail
    assert "目录可写，且不在系统盘" in detail


def test_check_storage_warns_on_system_drive(paths, monkeypatch):
    monkeypatch.setattr(diag, "is_on_system_drive", lambda _p: True)
    monkeypatch.setattr(diag, "system_drive", lambda: "C:")
    status, detail = diag._check_storage(paths)
    assert status == "warn"
    assert "位于系统盘（C:）" in detail
    assert "建议在设置中将数据目录迁移到非系统盘" in detail


def test_check_storage_ensure_failure(paths, monkeypatch):
    def boom(_self):
        raise OSError("disk unavailable")

    monkeypatch.setattr(type(paths), "ensure", boom)
    status, detail = diag._check_storage(paths)
    assert status == "fail"
    assert "无法创建数据目录" in detail
    assert "请检查磁盘空间与目录写入权限" in detail


def test_check_storage_write_probe_failure(paths, monkeypatch):
    monkeypatch.setattr(diag, "probe_writable", lambda _p: (False, "没有写入权限"))
    status, detail = diag._check_storage(paths)
    assert status == "fail"
    assert "数据目录写入测试失败：没有写入权限" in detail


def test_check_storage_logs_dir_failure(paths, monkeypatch):
    def probe(path):
        if Path(path) == paths.logs_dir:
            return (False, "拒绝访问")
        return (True, "")

    monkeypatch.setattr(diag, "probe_writable", probe)
    status, detail = diag._check_storage(paths)
    assert status == "fail"
    assert "日志目录不可写：拒绝访问" in detail


# ---------------------------------------------------------------------------
# _check_microphone
# ---------------------------------------------------------------------------


def test_check_microphone_ok_opens_stream_for_0_2s(monkeypatch):
    fake = _FakeSD(_devices(2))
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    slept: list[float] = []
    monkeypatch.setattr(diag.time, "sleep", lambda seconds: slept.append(seconds))

    status, detail = diag._check_microphone()
    assert status == "ok"
    assert "输入设备 2 个（麦克风1、麦克风2）" in detail
    assert "已成功打开 0.2 秒输入流" in detail
    assert slept == [0.2]
    assert not hasattr(fake, "InputStream")
    assert len(fake.streams) == 1
    stream = fake.streams[0]
    assert stream.kwargs == {
        "samplerate": 16000,
        "channels": 1,
        "dtype": "int16",
        "blocksize": 1600,
    }
    assert stream.started is True
    assert stream.stopped is True
    assert stream.closed is True


def test_check_microphone_uses_raw_input_stream_only():
    assert not hasattr(_FakeSD(), "InputStream")
    source = inspect.getsource(diag._check_microphone)
    assert "sd.RawInputStream(" in source
    assert re.search(r"(?<!Raw)InputStream\b", source) is None


def test_check_microphone_ok_with_more_than_three_devices(monkeypatch):
    fake = _FakeSD(_devices(4))
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(diag.time, "sleep", lambda seconds: None)
    status, detail = diag._check_microphone()
    assert status == "ok"
    assert "输入设备 4 个（麦克风1、麦克风2、麦克风3 等）" in detail


def test_check_microphone_import_failure(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    status, detail = diag._check_microphone()
    assert status == "fail"
    assert "无法加载录音组件" in detail
    assert "设置 > 隐私和安全性 > 麦克风" in detail


def test_check_microphone_query_failure(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSD(_devices(1), fail_query=True))
    status, detail = diag._check_microphone()
    assert status == "fail"
    assert "无法查询录音设备" in detail
    assert "设置 > 隐私和安全性 > 麦克风" in detail


def test_check_microphone_no_input_devices(monkeypatch):
    fake = _FakeSD([{"name": "扬声器", "max_input_channels": 0, "default_samplerate": 44100.0}])
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    status, detail = diag._check_microphone()
    assert status == "fail"
    assert "未检测到可用麦克风" in detail
    assert "设置 > 隐私和安全性 > 麦克风" in detail
    assert fake.streams == []


def test_check_microphone_open_stream_failure(monkeypatch):
    fake = _FakeSD(_devices(1), fail_stream=True)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    status, detail = diag._check_microphone()
    assert status == "fail"
    assert "无法打开麦克风输入流" in detail
    assert "设置 > 隐私和安全性 > 麦克风" in detail


def test_check_microphone_stream_start_failure_still_closes(monkeypatch):
    fake = _FakeSD(_devices(1), fail_start=True)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    status, detail = diag._check_microphone()
    assert status == "fail"
    assert "无法打开麦克风输入流" in detail
    assert len(fake.streams) == 1
    assert fake.streams[0].closed is True


# ---------------------------------------------------------------------------
# _check_asr
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_vosk(monkeypatch):
    module = types.ModuleType("vosk")
    monkeypatch.setitem(sys.modules, "vosk", module)
    return module


def test_check_asr_disabled(config, paths):
    config.asr.mode = "disabled"
    status, detail = diag._check_asr(config, paths, "")
    assert status == "skip"
    assert detail == "语音识别已关闭，将使用键盘输入。"


def _make_model(paths, name: str = "test-vosk"):
    model = paths.root / "models" / name
    (model / "am").mkdir(parents=True, exist_ok=True)
    (model / "am" / "final.mdl").write_bytes(b"x")
    return model


def test_check_asr_offline_ok(config, paths, fake_vosk):
    model = _make_model(paths)
    config.asr.mode = "offline"
    config.asr.offline_model_path = "models/test-vosk"
    status, detail = diag._check_asr(config, paths, "")
    assert status == "ok"
    assert "离线模式：Vosk 可导入，模型目录完整" in detail
    assert str(model) in detail


def test_check_asr_offline_missing_model(config, paths, fake_vosk):
    config.asr.mode = "offline"
    config.asr.offline_model_path = "models/nope"
    status, detail = diag._check_asr(config, paths, "")
    assert status == "fail"
    assert "未找到可用的 Vosk 模型目录" in detail
    assert "models\\nope" in detail or "models/nope" in detail
    assert "未安装或无法加载" not in detail
    assert "请解压模型到模型目录，或在设置中改用在线识别" in detail


def test_check_asr_offline_missing_vosk_and_model(config, paths, monkeypatch):
    monkeypatch.setitem(sys.modules, "vosk", None)
    config.asr.mode = "offline"
    config.asr.offline_model_path = "models/nope"
    status, detail = diag._check_asr(config, paths, "")
    assert status == "fail"
    assert "未安装或无法加载 Vosk 离线语音识别组件" in detail
    assert "未找到可用的 Vosk 模型目录" in detail
    assert "；" in detail


def test_check_asr_online_incomplete_lists_all_missing(config, paths):
    config.asr.mode = "online"
    config.asr.online_base_url = ""
    config.asr.online_model = ""
    status, detail = diag._check_asr(config, paths, "")
    assert status == "fail"
    assert "在线语音识别配置不完整：缺少 " in detail
    assert "在线识别服务地址（需以 http:// 或 https:// 开头）" in detail
    assert "在线识别模型名称" in detail
    assert "在线识别 API Key" in detail


def test_check_asr_online_bad_url_counts_missing(config, paths):
    config.asr.mode = "online"
    config.asr.online_base_url = "ftp://bad.example"
    config.asr.online_model = "whisper-1"
    status, detail = diag._check_asr(config, paths, ASR_SECRET)
    assert status == "fail"
    assert "在线识别服务地址" in detail
    assert "在线识别模型名称" not in detail
    assert "在线识别 API Key" not in detail


def test_check_asr_online_ok_no_key_leak(config, paths):
    config.asr.mode = "online"
    config.asr.online_base_url = "http://127.0.0.1:9999/v1"
    config.asr.online_model = "whisper-1"
    status, detail = diag._check_asr(config, paths, ASR_SECRET)
    assert status == "ok"
    assert "在线模式：服务地址 http://127.0.0.1:9999/v1，模型 whisper-1，API Key 已配置。" == detail
    assert ASR_SECRET not in detail


def test_check_asr_unknown_mode_warns(config, paths):
    config.asr.mode = "weird"
    status, detail = diag._check_asr(config, paths, "")
    assert status == "warn"
    assert "未知的语音识别模式：weird。请在设置中重新选择。" in detail


def test_check_asr_exception_is_caught(paths):
    class Boom:
        @property
        def asr(self):
            raise RuntimeError("broken config")

    status, detail = diag._check_asr(Boom(), paths, "")
    assert status == "fail"
    assert "语音识别检查时发生异常" in detail


# ---------------------------------------------------------------------------
# _check_search
# ---------------------------------------------------------------------------


def test_check_search_none_provider_skip_and_does_not_call(config, monkeypatch):
    config.search.provider = "none"

    def fail_if_called(*args, **kwargs):
        raise AssertionError("provider none must not invoke search_sources")

    monkeypatch.setattr(diag, "search_sources", fail_if_called)
    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "skip"
    assert "未配置联网搜索" in detail
    assert "百度百科搜索入口（未核实条目）" in detail
    assert "不会显示其它链接" in detail


def test_check_search_uses_real_search_sources_with_local_mock(config, mock_servers):
    mock = mock_servers("normal", search_mode="ok")
    config.search.provider = "tavily"
    config.search.base_url = mock.url
    config.search.timeout = 2.0
    config.search.max_results = 4

    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "ok"
    assert "联网搜索可用（tavily）：返回 2 条真实结果" in detail
    assert "耗时" in detail
    assert SEARCH_SECRET not in detail
    assert len(mock.search_requests) == 1
    req = mock.search_requests[0]
    assert req["kind"] == "tavily"
    assert req["method"] == "POST"
    assert req["body"]["query"] == "光合作用"
    assert req["body"]["api_key"] == SEARCH_SECRET
    assert req["body"]["max_results"] == 4


def test_check_search_without_baike_appends_notice_but_ok(config, mock_servers):
    results = [
        {"title": "光合作用 - 维基百科", "url": "https://zh.wikipedia.org/wiki/光合作用", "content": "说明"},
        {"title": "科普", "url": "https://www.gov.cn/kepu/guanghe.htm", "content": "说明"},
    ]
    mock = mock_servers("normal", search_mode="ok", tavily_results=results)
    config.search.provider = "tavily"
    config.search.base_url = mock.url
    config.search.timeout = 2.0

    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "ok"
    assert "返回 2 条真实结果" in detail
    assert "未找到百度百科条目，附百度百科搜索入口（未核实）。" in detail


def test_check_search_fallback_failure_warns(config, mock_servers):
    mock = mock_servers("normal", search_mode="500")
    config.search.provider = "tavily"
    config.search.base_url = mock.url
    config.search.timeout = 2.0

    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "warn"
    assert "联网搜索不可用或没有结果" in detail
    assert "搜索服务暂时不可用（HTTP 500）" in detail
    assert "以下为搜索入口，未核实条目。" in detail
    assert "耗时" in detail
    assert SEARCH_SECRET not in detail
    assert len(mock.search_requests) == 2


def test_check_search_missing_key_warns_without_request(config, mock_servers):
    mock = mock_servers("normal", search_mode="ok")
    config.search.provider = "tavily"
    config.search.base_url = mock.url
    config.search.timeout = 2.0

    status, detail = diag._check_search(config, "")
    assert status == "warn"
    assert "未填写搜索 API Key" in detail
    assert mock.search_requests == []


def test_check_search_unknown_provider_warns(config):
    config.search.provider = "bogus"
    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "warn"
    assert "不支持的搜索服务" in detail
    assert SEARCH_SECRET not in detail


def test_check_search_searxng_without_base_url_warns(config):
    config.search.provider = "searxng"
    config.search.base_url = ""
    status, detail = diag._check_search(config, "")
    assert status == "warn"
    assert "SearXNG 未配置服务地址" in detail


def test_check_search_only_fallback_sources_warns(config, monkeypatch):
    fallback = SourceItem(
        title="百度百科：光合作用（搜索入口）",
        url="https://baike.baidu.com/item/光合作用",
        source_name="百度百科",
        snippet="搜索入口，未核实条目",
        verified=False,
        is_search_entry=True,
    )
    config.search.provider = "tavily"
    outcome = SearchOutcome(sources=[fallback], used_fallback=False, notice="", provider="tavily")
    monkeypatch.setattr(diag, "search_sources", lambda *a, **k: outcome)
    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "warn"
    assert "联网搜索未返回真实结果，已回退百科搜索入口" in detail


def test_check_search_exception_is_caught(config, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("search exploded")

    monkeypatch.setattr(diag, "search_sources", boom)
    config.search.provider = "tavily"
    status, detail = diag._check_search(config, SEARCH_SECRET)
    assert status == "fail"
    assert "搜索服务检查时发生异常，请检查搜索配置或查看日志。" == detail


# ---------------------------------------------------------------------------
# _check_llm
# ---------------------------------------------------------------------------


def test_check_llm_missing_configuration(config, paths):
    config.llm.base_url = ""
    config.llm.model = ""
    status, detail = diag._check_llm(config, "", None)
    assert status == "fail"
    assert "模型 API 配置不完整：缺少 接口地址、模型名称、API Key。请在设置中补全。" == detail

    config.llm.base_url = "not-a-url"
    config.llm.model = "mock-model"
    status2, detail2 = diag._check_llm(config, "", None)
    assert status2 == "fail"
    assert "缺少 接口地址、API Key" in detail2


def test_check_llm_success_against_local_mock(config, mock_servers):
    mock = mock_servers("normal")
    config.llm.base_url = f"{mock.url}/v1"
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 2.0
    config.llm.total_timeout = 5.0

    status, detail = diag._check_llm(config, LLM_SECRET, None)
    assert status == "ok"
    assert "模型 API 可用：模型 mock-model，首 token " in detail
    assert "耗时" in detail
    assert LLM_SECRET not in detail
    assert len(mock.chat_requests) == 1
    req = mock.chat_requests[0]
    assert req["path"].endswith("/v1/chat/completions")
    assert req["headers"]["authorization"] == f"Bearer {LLM_SECRET}"
    body = req["body"]
    assert body["model"] == "mock-model"
    assert body["max_tokens"] == 8
    assert body["temperature"] == 0.0
    assert body["stream"] is True
    assert body["messages"] == [{"role": "user", "content": "请只回复：你好"}]


def test_check_llm_401_fails_without_retry_and_redacts_key(config, mock_servers):
    mock = mock_servers("401", error_message="invalid key", echo_auth_in_error=True)
    config.llm.base_url = mock.url
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 2.0
    config.llm.total_timeout = 5.0

    status, detail = diag._check_llm(config, LLM_SECRET, None)
    assert status == "fail"
    assert "API Key 无效或已过期" in detail
    assert "尝试 1 次" in detail
    assert LLM_SECRET not in detail
    assert "***" in detail
    assert len(mock.chat_requests) == 1


def test_check_llm_500_retries_once_and_reports_attempts(config, mock_servers):
    mock = mock_servers("500", error_message="server boom")
    config.llm.base_url = mock.url
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 2.0
    config.llm.total_timeout = 5.0
    started = time.monotonic()

    status, detail = diag._check_llm(config, LLM_SECRET, None)
    elapsed = time.monotonic() - started
    assert status == "fail"
    assert "模型服务暂时不可用" in detail
    assert "尝试 2 次" in detail
    assert LLM_SECRET not in detail
    assert len(mock.chat_requests) == 2
    assert elapsed < 2.5


def test_check_llm_stall_deadline_override(config, mock_servers):
    mock = mock_servers("stall", stall_seconds=10.0)
    config.llm.base_url = mock.url
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 5.0
    config.llm.total_timeout = 10.0
    started = time.monotonic()

    status, detail = diag._check_llm(config, LLM_SECRET, 0.3)
    elapsed = time.monotonic() - started
    assert status == "fail"
    assert "模型服务响应超时（总时限 0.3 秒内未收到任何内容）" in detail
    assert "尝试 1 次" in detail
    assert elapsed < 1.5
    assert LLM_SECRET not in detail


def test_check_llm_first_token_timeout_reports_fail(config, mock_servers):
    mock = mock_servers("stall", stall_seconds=10.0)
    config.llm.base_url = mock.url
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 0.25
    config.llm.total_timeout = 0.5
    started = time.monotonic()

    status, detail = diag._check_llm(config, LLM_SECRET, None)
    elapsed = time.monotonic() - started
    assert status == "fail"
    assert "等待模型首个内容超时（首 token 时限 0.25 秒）" in detail
    assert "尝试 1 次" in detail
    assert elapsed < 1.2


def test_check_llm_partial_then_stall_warns(config, mock_servers):
    mock = mock_servers("partial-then-stall", stall_seconds=10.0)
    config.llm.base_url = mock.url
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 0.3
    config.llm.total_timeout = 0.75
    started = time.monotonic()

    status, detail = diag._check_llm(config, LLM_SECRET, None)
    elapsed = time.monotonic() - started
    assert status == "warn"
    assert "模型 API 已返回首 token" in detail
    assert "已返回部分内容" in detail
    assert "未在 0.75s 内完成" in detail
    assert elapsed < 1.5
    assert LLM_SECRET not in detail


def test_check_llm_stubbed_timeout_clamp_and_messages(config, monkeypatch):
    config.llm.base_url = "https://api.example.test/v1"
    config.llm.model = "stub-model"
    config.llm.first_token_timeout = 30.0
    config.llm.total_timeout = 90.0
    captured = {}

    def fake_stream(cfg, key, messages, **kwargs):
        captured.update(cfg=cfg, key=key, messages=messages, kwargs=kwargs)
        return LLMResult(
            text="你好", finish_reason="stop", first_token_seconds=0.12, elapsed_seconds=0.2, attempts=1
        )

    monkeypatch.setattr(diag._llm, "stream_chat", fake_stream)
    status, detail = diag._check_llm(config, LLM_SECRET, None)
    assert status == "ok"
    assert "模型 API 可用：模型 stub-model，首 token 0.12s，耗时" in detail
    check_cfg = captured["cfg"]
    assert check_cfg.max_tokens == 8
    assert check_cfg.temperature == 0.0
    assert check_cfg.first_token_timeout == 15.0
    assert check_cfg.total_timeout == 20.0
    assert captured["kwargs"]["deadline_seconds"] == 20.0
    assert captured["messages"] == [{"role": "user", "content": "请只回复：你好"}]
    assert captured["key"] == LLM_SECRET

    captured.clear()
    status2, _ = diag._check_llm(config, LLM_SECRET, 12.0)
    assert status2 == "ok"
    assert captured["cfg"].total_timeout == 12.0
    assert captured["cfg"].first_token_timeout == 12.0
    assert captured["kwargs"]["deadline_seconds"] == 12.0

    captured.clear()
    status3, _ = diag._check_llm(config, LLM_SECRET, -5.0)
    assert status3 == "ok"
    assert captured["cfg"].total_timeout == 20.0
    assert captured["cfg"].first_token_timeout == 15.0


@pytest.mark.parametrize(
    ("result", "expected_status", "fragment"),
    [
        (LLMResult(text="", finish_reason="stop"), "fail", "模型 API 返回空内容"),
        (
            LLMResult(text="", finish_reason="timeout", timed_out=True, first_token_seconds=None),
            "fail",
            "模型 API 响应超时",
        ),
        (
            LLMResult(text="部分", finish_reason="timeout", timed_out=True, first_token_seconds=0.1),
            "warn",
            "模型 API 已返回首 token（0.10s）",
        ),
        (LLMResult(text="x", finish_reason="cancelled", cancelled=True), "fail", "模型 API 检查被取消。"),
    ],
)
def test_check_llm_result_status_mapping(config, monkeypatch, result, expected_status, fragment):
    config.llm.base_url = "https://api.example.test/v1"
    config.llm.model = "stub-model"
    monkeypatch.setattr(diag._llm, "stream_chat", lambda *a, **k: result)
    status, detail = diag._check_llm(config, LLM_SECRET, None)
    assert status == expected_status
    assert fragment in detail
    assert LLM_SECRET not in detail


def test_check_llm_llm_error_and_unexpected_exception(config, monkeypatch):
    config.llm.base_url = "https://api.example.test/v1"
    config.llm.model = "stub-model"

    def raise_llm_error(*args, **kwargs):
        raise LLMError("首 token 超时", code="first_token_timeout", retryable=True, attempts=2)

    monkeypatch.setattr(diag._llm, "stream_chat", raise_llm_error)
    status, detail = diag._check_llm(config, LLM_SECRET, None)
    assert status == "fail"
    assert "首 token 超时" in detail
    assert "尝试 2 次" in detail

    def raise_runtime(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(diag._llm, "stream_chat", raise_runtime)
    status2, detail2 = diag._check_llm(config, LLM_SECRET, None)
    assert status2 == "fail"
    assert detail2 == "模型 API 检查时发生异常，请检查配置或查看日志。"


# ---------------------------------------------------------------------------
# run_self_check 与 format_report
# ---------------------------------------------------------------------------


def test_run_self_check_fixed_order_progress_and_deadline(config, paths, monkeypatch):
    calls: list[str] = []
    seen_deadline = {}

    monkeypatch.setattr(diag, "_check_storage", lambda p: (calls.append("存储路径") or ("ok", "存储OK")))
    monkeypatch.setattr(diag, "_check_microphone", lambda: (calls.append("麦克风") or ("warn", "麦克风警告")))
    monkeypatch.setattr(
        diag, "_check_asr", lambda c, p, k: (calls.append("语音识别") or ("skip", "跳过识别"))
    )

    def fake_llm(c, k, deadline):
        calls.append("模型 API")
        seen_deadline["value"] = deadline
        return ("fail", "模型失败")

    monkeypatch.setattr(diag, "_check_llm", fake_llm)
    monkeypatch.setattr(
        diag, "_check_workbuddy", lambda c, p: (calls.append("WorkBuddy 反代") or ("warn", "WorkBuddy 未导入账号"))
    )
    seen_search_paths = {}

    def fake_search(c, k, p):
        seen_search_paths["value"] = p
        calls.append("搜索服务")
        return ("ok", "搜索OK")

    monkeypatch.setattr(diag, "_check_search", fake_search)

    progress: list[str] = []

    def on_progress(item):
        progress.append(item.name)
        if item.name == "麦克风":
            raise RuntimeError("UI already closed")

    results = run_self_check(
        config=config,
        paths=paths,
        app_version="1.2.3",
        llm_api_key=LLM_SECRET,
        search_api_key=SEARCH_SECRET,
        asr_online_api_key=ASR_SECRET,
        on_progress=on_progress,
        deadline_seconds=0.75,
    )
    assert calls == ["存储路径", "麦克风", "语音识别", "模型 API", "WorkBuddy 反代", "搜索服务"]
    assert [r.name for r in results] == ["存储路径", "麦克风", "语音识别", "模型 API", "WorkBuddy 反代", "搜索服务"]
    assert [r.status for r in results] == ["ok", "warn", "skip", "fail", "warn", "ok"]
    assert [r.detail for r in results] == ["存储OK", "麦克风警告", "跳过识别", "模型失败", "WorkBuddy 未导入账号", "搜索OK"]
    assert progress == calls
    assert seen_deadline["value"] == 0.75
    assert seen_search_paths["value"] is paths
    assert all(isinstance(r.elapsed_ms, int) and r.elapsed_ms >= 0 for r in results)
    for r in results:
        assert LLM_SECRET not in r.detail and SEARCH_SECRET not in r.detail and ASR_SECRET not in r.detail


def test_run_self_check_catches_each_check_exception(config, paths, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("exploded")

    monkeypatch.setattr(diag, "_check_storage", boom)
    monkeypatch.setattr(diag, "_check_microphone", lambda: ("ok", "麦克风正常"))
    monkeypatch.setattr(diag, "_check_asr", boom)
    monkeypatch.setattr(diag, "_check_llm", boom)
    monkeypatch.setattr(diag, "_check_workbuddy", boom)
    captured_paths = {}

    def fake_search(c, k, p):
        captured_paths["value"] = p
        return ("skip", "未配置")

    monkeypatch.setattr(diag, "_check_search", fake_search)

    results = run_self_check(config=config, paths=paths, app_version="x")
    assert [r.name for r in results] == ["存储路径", "麦克风", "语音识别", "模型 API", "WorkBuddy 反代", "搜索服务"]
    assert [r.status for r in results] == ["fail", "ok", "fail", "fail", "fail", "skip"]
    assert results[1].detail == "麦克风正常"
    assert results[5].detail == "未配置"
    assert captured_paths["value"] is paths
    for index in (0, 2, 3, 4):
        assert results[index].detail == "检查过程中发生未预期错误，请查看日志后重试。"


def test_run_self_check_integration_with_local_mock_and_fake_microphone(config, paths, mock_servers, monkeypatch):
    mock = mock_servers("normal", search_mode="ok")
    config.llm.base_url = f"{mock.url}/v1"
    config.llm.model = "mock-model"
    config.llm.first_token_timeout = 2.0
    config.llm.total_timeout = 5.0
    config.asr.mode = "disabled"
    config.search.provider = "tavily"
    config.search.base_url = mock.url
    config.search.timeout = 2.0
    config.search.max_results = 4
    # 隔离真实 vault 目录：集成测试只用 tmp_path，且显式走 OpenAI 回退通道（warn，不联网）
    config.workbuddy.provider = "openai"
    config.workbuddy.vault_dir = str(paths.root / "no-such-vault")

    monkeypatch.setattr(diag, "is_on_system_drive", lambda _p: False)
    fake_sd = _FakeSD(_devices(1))
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    monkeypatch.setattr(diag.time, "sleep", lambda seconds: None)

    results = run_self_check(
        config=config,
        paths=paths,
        app_version="9.9.9",
        llm_api_key=LLM_SECRET,
        search_api_key=SEARCH_SECRET,
        asr_online_api_key=ASR_SECRET,
    )
    assert [r.name for r in results] == ["存储路径", "麦克风", "语音识别", "模型 API", "WorkBuddy 反代", "搜索服务"]
    assert [r.status for r in results] == ["ok", "ok", "skip", "ok", "warn", "ok"]
    assert all(r.elapsed_ms >= 0 for r in results)
    for r in results:
        combined = r.name + r.detail
        assert LLM_SECRET not in combined and SEARCH_SECRET not in combined and ASR_SECRET not in combined
    assert len(mock.chat_requests) == 1
    assert len(mock.search_requests) == 1
    assert mock.chat_requests[0]["body"]["max_tokens"] == 8
    assert results[2].detail == "语音识别已关闭，将使用键盘输入。"
    assert "模型 API 可用" in results[3].detail
    assert "当前使用 OpenAI 兼容回退通道" in results[4].detail
    assert "账号：国内 0 个，国际 0 个" in results[4].detail
    assert "联网搜索可用（tavily）：返回 2 条真实结果" in results[5].detail


def test_check_workbuddy_maps_quick_check_status_and_errors(config, paths, monkeypatch):
    from app.core import workbuddy as wb

    captured = {}

    def fake_quick_check(root, wb_config, llm_config):
        captured["root"] = root
        captured["wb_config"] = wb_config
        captured["llm_config"] = llm_config
        return {"ok": True, "status": "ok", "summary": "WorkBuddy 可用", "detail": "账号：国内 1 个，国际 0 个"}

    monkeypatch.setattr(wb, "quick_check", fake_quick_check)
    status, detail = diag._check_workbuddy(config, paths)
    assert (status, detail) == ("ok", "WorkBuddy 可用\n账号：国内 1 个，国际 0 个")
    assert captured["root"] == paths.root
    assert captured["wb_config"] is config.workbuddy
    assert captured["llm_config"] is config.llm

    monkeypatch.setattr(
        wb, "quick_check", lambda *a, **k: {"ok": False, "status": "warn", "summary": "未找到 WorkBuddy 账号", "detail": ""}
    )
    assert diag._check_workbuddy(config, paths) == ("warn", "未找到 WorkBuddy 账号")

    monkeypatch.setattr(wb, "quick_check", lambda *a, **k: {"ok": False, "status": "fail", "summary": "", "detail": ""})
    assert diag._check_workbuddy(config, paths) == ("fail", "WorkBuddy 检查未返回详情。")

    # 未知 status 归一化为 fail
    monkeypatch.setattr(wb, "quick_check", lambda *a, **k: {"status": "weird", "summary": "x"})
    assert diag._check_workbuddy(config, paths) == ("fail", "x")

    # 非 dict 结果
    monkeypatch.setattr(wb, "quick_check", lambda *a, **k: "not-a-dict")
    assert diag._check_workbuddy(config, paths) == ("fail", "WorkBuddy 检查返回格式无效，请查看日志。")

    # quick_check 抛异常：隔离且不泄漏 secret
    def explode(*a, **k):
        raise RuntimeError("boom " + LLM_SECRET)

    monkeypatch.setattr(wb, "quick_check", explode)
    status, detail = diag._check_workbuddy(config, paths)
    assert status == "fail"
    assert detail == "WorkBuddy 检查时发生异常，请查看日志。"
    assert LLM_SECRET not in detail

    # 未配置 workbuddy 配置对象
    class _NoWB:
        pass

    monkeypatch.delattr(_NoWB, "workbuddy", raising=False)
    assert diag._check_workbuddy(_NoWB(), paths) == ("warn", "未配置 WorkBuddy 设置。")


def test_format_report_layout_and_multiline_detail(paths):
    results = [
        CheckResult(name="存储路径", status="ok", detail="数据目录：D:/TeacherAgent", elapsed_ms=12),
        CheckResult(name="麦克风", status="warn", detail="第一行\n第二行", elapsed_ms=0),
        CheckResult(name="模型 API", status="fail", detail="失败详情", elapsed_ms=345),
        CheckResult(name="搜索服务", status="skip", detail="未配置", elapsed_ms=5),
    ]
    report = format_report(
        results,
        app_version="1.2.3",
        paths=paths,
        config_path=paths.config_file,
    )
    lines = report.split("\n")
    assert lines[0] == "老师授课 AI 助手 自检报告"
    assert lines[1].startswith("时间：")
    time_text = lines[1][len("时间：") :]
    assert len(time_text) == 19 and time_text[4] == "-" and time_text[10] == " " and time_text[13] == ":"
    assert lines[2] == "版本：1.2.3"
    assert lines[3] == f"配置路径：{paths.config_file}"
    assert lines[4] == f"数据目录：{paths.root}"
    assert lines[5] == "-" * 48
    assert "[通过] 存储路径（12ms）" == lines[6]
    assert lines[7] == "  数据目录：D:/TeacherAgent"
    assert lines[8] == "[警告] 麦克风（0ms）"
    assert lines[9] == "  第一行"
    assert lines[10] == "  第二行"
    assert lines[11] == "[失败] 模型 API（345ms）"
    assert lines[12] == "  失败详情"
    assert lines[13] == "[跳过] 搜索服务（5ms）"
    assert lines[14] == "  未配置"
    assert len(lines) == 15


def test_format_report_empty_results_and_unknown_status(paths):
    report = format_report([], app_version="0.0.1", paths=paths, config_path=Path("C:/x/config.json"))
    assert report.startswith("老师授课 AI 助手 自检报告\n时间：")
    assert "版本：0.0.1" in report
    assert "配置路径：C:\\x\\config.json" in report or "配置路径：C:/x/config.json" in report
    assert report.rstrip().endswith("-" * 48)

    single = format_report(
        [CheckResult(name="实验项", status="odd", detail="", elapsed_ms=7)],
        app_version="1",
        paths=paths,
        config_path=paths.config_file,
    )
    assert "[odd] 实验项（7ms）" in single
    assert single.split("\n")[-1] == "[odd] 实验项（7ms）"


# ---------------------------------------------------------------------------
# WorkBuddy 联网搜索检查：参数透传与 ok / warn / fail 状态
# ---------------------------------------------------------------------------


def _workbuddy_search_config(config, paths, monkeypatch):
    config.search.provider = "workbuddy"
    config.search.base_url = ""
    config.workbuddy.vault_dir = str(paths.root / "no-such-vault")
    captured = {}

    def fake_search_sources(cfg, key, question, **kwargs):
        captured["cfg"] = cfg
        captured["key"] = key
        captured["question"] = question
        captured["kwargs"] = kwargs
        return captured["outcome"]

    monkeypatch.setattr(diag, "search_sources", fake_search_sources)
    return captured


def test_check_search_workbuddy_passes_config_and_paths_and_reports_ok(config, paths, monkeypatch):
    captured = _workbuddy_search_config(config, paths, monkeypatch)
    captured["outcome"] = SearchOutcome(
        sources=[
            SourceItem(
                title="光合作用",
                url="https://www.baike.baidu.com/item/abc",
                source_name="百度百科",
                snippet="百度百科条目",
                verified=True,
                is_search_entry=False,
            )
        ],
        used_fallback=False,
        notice="",
        provider="workbuddy",
        elapsed_seconds=0.1,
    )
    status, detail = diag._check_search(config, SEARCH_SECRET, paths)
    assert status == "ok"
    assert "联网搜索可用（workbuddy）" in detail
    assert "返回 1 条真实结果" in detail
    assert captured["cfg"] is config.search
    assert captured["key"] == SEARCH_SECRET
    assert captured["question"] == "光合作用"
    assert captured["kwargs"]["workbuddy_config"] is config.workbuddy
    assert captured["kwargs"]["storage_root"] == str(paths.root)


def test_check_search_workbuddy_warn_on_fallback_with_notice(config, paths, monkeypatch):
    captured = _workbuddy_search_config(config, paths, monkeypatch)
    captured["outcome"] = SearchOutcome(
        sources=[
            SourceItem(
                title="百度百科搜索：光合作用",
                url="https://www.baike.baidu.com/search?word=...",
                source_name="百度百科",
                verified=False,
                is_search_entry=True,
            )
        ],
        used_fallback=True,
        notice="WorkBuddy 登录会话已失效，请重新登录或导入账号",
        provider="workbuddy",
        elapsed_seconds=0.05,
    )
    status, detail = diag._check_search(config, SEARCH_SECRET, paths)
    assert status == "warn"
    assert detail.startswith("WorkBuddy 登录会话已失效，请重新登录或导入账号")
    assert "（耗时 " in detail


def test_check_search_workbuddy_warn_when_no_real_results(config, paths, monkeypatch):
    captured = _workbuddy_search_config(config, paths, monkeypatch)
    captured["outcome"] = SearchOutcome(
        sources=[
            SourceItem(
                title="百度百科搜索：光合作用",
                url="https://www.baike.baidu.com/search?word=...",
                source_name="百度百科",
                verified=False,
                is_search_entry=True,
            )
        ],
        used_fallback=False,
        notice="",
        provider="workbuddy",
        elapsed_seconds=0.05,
    )
    status, detail = diag._check_search(config, SEARCH_SECRET, paths)
    assert status == "warn"
    assert "联网搜索未返回真实结果" in detail


def test_check_search_workbuddy_fail_on_unexpected_exception(config, paths, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("exploded")

    config.search.provider = "workbuddy"
    monkeypatch.setattr(diag, "search_sources", boom)
    status, detail = diag._check_search(config, SEARCH_SECRET, paths)
    assert status == "fail"
    assert detail == "搜索服务检查时发生异常，请检查搜索配置或查看日志。"


def test_check_search_other_provider_does_not_pass_workbuddy_kwargs(config, paths, monkeypatch):
    config.search.provider = "tavily"
    captured = {}

    def fake_search_sources(cfg, key, question, **kwargs):
        captured["cfg"] = cfg
        captured["kwargs"] = kwargs
        return SearchOutcome(
            sources=[
                SourceItem(
                    title="百度百科",
                    url="https://baike.baidu.com/item/x",
                    source_name="百度百科",
                )
            ],
            used_fallback=False,
            notice="",
            provider="tavily",
            elapsed_seconds=0.05,
        )

    monkeypatch.setattr(diag, "search_sources", fake_search_sources)
    status, detail = diag._check_search(config, SEARCH_SECRET, paths)
    assert status == "ok"
    assert captured["kwargs"] == {}
    assert "联网搜索可用（tavily）" in detail
