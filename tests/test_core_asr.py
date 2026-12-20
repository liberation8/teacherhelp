"""asr.py 契约测试：文本归一化/WAV/模型路径、Vosk 离线识别（假模块与本地模型可选）、在线 ASR mock、录音器。"""

from __future__ import annotations

import array
import copy
import inspect
import io
import json
import math
import re
import socket
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import app.core.asr as asr_mod
from app.core.asr import (
    SAMPLE_RATE,
    AudioRecorder,
    list_input_devices,
    normalize_asr_text,
    pcm_to_wav,
    recognize,
    resolve_model_path,
    transcribe_offline,
    transcribe_online,
    warm_up_offline_model,
)
from app.core.config import ASRConfig
from app.core.errors import ASRError

ROOT = Path(__file__).resolve().parents[1]
VOSK_ASSET = ROOT / ".test-assets" / "vosk-model-small-cn-0.22"


def _cfg(mode: str = "online", **overrides) -> ASRConfig:
    values = dict(
        mode=mode,
        offline_model_path="models/vosk-model-small-cn-0.22",
        online_base_url="https://api.openai.com/v1",
        online_model="whisper-1",
        online_api_key_enc="",
        silence_seconds=1.5,
        max_record_seconds=15.0,
        recognize_timeout=5.0,
    )
    values.update(overrides)
    return ASRConfig(**values)


@pytest.fixture(autouse=True)
def _clear_model_cache():
    def clear():
        asr_mod._MODEL_CACHE.clear()
        asr_mod._MODEL_LOADING.clear()
        asr_mod._MODEL_ERRORS.clear()

    clear()
    yield
    clear()


@pytest.fixture
def model_dir(tmp_path: Path) -> Path:
    path = tmp_path / "fake-vosk-model"
    (path / "am").mkdir(parents=True)
    (path / "am" / "final.mdl").write_bytes(b"fake")
    return path


class _FakeRecognizer:
    def __init__(self, owner: "_FakeVosk"):
        self.owner = owner

    def AcceptWaveform(self, chunk: bytes) -> bool:
        self.owner.accepted.append(len(chunk))
        if self.owner.sleep_accept > 0:
            time.sleep(self.owner.sleep_accept)
        return self.owner.accept

    def Result(self) -> str:
        return json.dumps({"text": self.owner.result_text}, ensure_ascii=False)

    def FinalResult(self) -> str:
        return json.dumps({"text": self.owner.final_text}, ensure_ascii=False)


class _FakeVosk:
    def __init__(
        self,
        *,
        result_text: str = "你 好",
        final_text: str = "",
        accept: bool = True,
        sleep_accept: float = 0.0,
        model_fail: bool = False,
        model_load_delay: float = 0.0,
    ):
        self.result_text = result_text
        self.final_text = final_text
        self.accept = accept
        self.sleep_accept = sleep_accept
        self.model_fail = model_fail
        self.model_load_delay = model_load_delay
        self.model_paths: list[str] = []
        self.accepted: list[int] = []
        self.recognizer_count = 0
        self.lock = threading.Lock()

    def Model(self, path: str):
        with self.lock:
            self.model_paths.append(path)
        if self.model_load_delay > 0:
            time.sleep(self.model_load_delay)
        if self.model_fail:
            raise RuntimeError("model load failed")
        return {"path": path}

    def KaldiRecognizer(self, model, rate: int):
        with self.lock:
            self.recognizer_count += 1
        assert rate == SAMPLE_RATE
        return _FakeRecognizer(self)


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  光合   作用  ", "光合作用"),
        ("\u3000光\u3000合\u3000", "光合"),
        ("我 爱 Python 编程", "我爱 Python 编程"),
        ("hello   world", "hello world"),
        ("第 1 章", "第 1 章"),
        ("", ""),
    ],
)
def test_normalize_asr_text(raw, expected):
    assert normalize_asr_text(raw) == expected


def test_normalize_asr_text_handles_none():
    assert normalize_asr_text(None) == ""


def test_pcm_to_wav_format_and_odd_length():
    pcm = b"\x00\x00" * 160 + b"\x01"  # 161 字节，末尾奇数字节应被丢弃
    wav = pcm_to_wav(pcm)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    with wave.open(io.BytesIO(wav), "rb") as reader:
        assert reader.getnchannels() == 1
        assert reader.getsampwidth() == 2
        assert reader.getframerate() == SAMPLE_RATE == 16000
        assert reader.getnframes() == 160
        frames = reader.readframes(reader.getnframes())
    assert frames == pcm[:320]


def test_pcm_to_wav_custom_and_invalid_samplerate():
    with wave.open(io.BytesIO(pcm_to_wav(b"\x00\x00" * 8, 8000)), "rb") as reader:
        assert reader.getframerate() == 8000
        assert reader.getnframes() == 8
    for bad in (0, -1, float("nan"), float("inf")):
        with wave.open(io.BytesIO(pcm_to_wav(b"\x00\x00" * 4, bad)), "rb") as reader:
            assert reader.getframerate() == 16000


def test_pcm_to_wav_empty_pcm():
    with wave.open(io.BytesIO(pcm_to_wav(b"")), "rb") as reader:
        assert reader.getnframes() == 0


def test_resolve_model_path_relative_and_absolute(tmp_path: Path):
    cfg = _cfg("offline")
    assert resolve_model_path(cfg, tmp_path) == tmp_path / "models" / "vosk-model-small-cn-0.22"
    abs_dir = tmp_path / "abs-model"
    cfg2 = _cfg("offline", offline_model_path=str(abs_dir))
    assert resolve_model_path(cfg2, tmp_path) == abs_dir
    cfg3 = _cfg("offline", offline_model_path="  ")
    assert resolve_model_path(cfg3, tmp_path) == tmp_path / "models" / "vosk-model-small-cn-0.22"


def test_model_ready_checks(tmp_path: Path):
    assert asr_mod._model_ready(tmp_path / "missing") is False
    empty = tmp_path / "empty"
    empty.mkdir()
    assert asr_mod._model_ready(empty) is False
    a = tmp_path / "a"
    (a / "am").mkdir(parents=True)
    (a / "am" / "final.mdl").write_bytes(b"x")
    assert asr_mod._model_ready(a) is True
    b = tmp_path / "b"
    (b / "conf").mkdir(parents=True)
    (b / "conf" / "model.conf").write_bytes(b"x")
    assert asr_mod._model_ready(b) is True
    c = tmp_path / "c"
    c.mkdir()
    (c / "final.mdl").write_bytes(b"x")
    assert asr_mod._model_ready(c) is True
    f = tmp_path / "plain.txt"
    f.write_bytes(b"x")
    assert asr_mod._model_ready(f) is False


# ---------------------------------------------------------------------------
# 设备列表（假 sounddevice）
# ---------------------------------------------------------------------------


class _FakeCffiBuffer:
    """模拟 RawInputStream 回调的 CFFI buffer：只保证 bytes(buffer) 可取 s16le 字节，不依赖 numpy。"""

    def __init__(self, raw: bytes):
        self._raw = raw

    def __bytes__(self) -> bytes:
        return self._raw


class _FakeStream:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.callback = kwargs.get("callback")
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True

    def feed(self, samples):
        raw = array.array("h", samples).tobytes()
        self.callback(_FakeCffiBuffer(raw), len(samples), None, None)


class _FakeSD:
    def __init__(self, *, devices=None, fail_query=False, fail_stream=False):
        self.devices = devices if devices is not None else []
        self.fail_query = fail_query
        self.fail_stream = fail_stream
        self.streams: list[_FakeStream] = []

    def query_devices(self):
        if self.fail_query:
            raise RuntimeError("query failed")
        return self.devices

    def RawInputStream(self, **kwargs):
        if self.fail_stream:
            raise RuntimeError("no microphone")
        stream = _FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


def test_recorder_uses_raw_input_stream_and_no_numpy_dependency():
    fake = _FakeSD()
    assert not hasattr(fake, "InputStream")
    source = inspect.getsource(asr_mod.AudioRecorder.start)
    assert "sd.RawInputStream(" in source
    assert re.search(r"(?<!Raw)InputStream\b", source) is None
    callback_source = inspect.getsource(asr_mod.AudioRecorder._callback)
    assert "bytes(indata)" in callback_source
    assert "numpy" not in callback_source and "np." not in callback_source


def test_list_input_devices_filters_outputs_and_keeps_index(monkeypatch):
    fake = _FakeSD(
        devices=[
            {"name": "麦克风 A", "max_input_channels": 2, "default_samplerate": 48000.0},
            {"name": "扬声器", "max_input_channels": 0, "default_samplerate": 44100.0},
            {"name": "麦克风 B", "max_input_channels": 1, "default_samplerate": 16000.0},
        ]
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    assert list_input_devices() == [
        {"index": 0, "name": "麦克风 A", "max_input_channels": 2, "default_samplerate": 48000.0},
        {"index": 2, "name": "麦克风 B", "max_input_channels": 1, "default_samplerate": 16000.0},
    ]


def test_list_input_devices_failures_return_empty(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSD(fail_query=True))
    assert list_input_devices() == []
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    assert list_input_devices() == []


# ---------------------------------------------------------------------------
# AudioRecorder
# ---------------------------------------------------------------------------


def test_recorder_start_without_sounddevice_raises_chinese_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    rec = AudioRecorder()
    with pytest.raises(ASRError) as excinfo:
        rec.start()
    err = excinfo.value
    assert err.code == "no_microphone"
    assert "设置 > 隐私和安全性 > 麦克风" in str(err)
    assert rec.is_recording is False
    assert rec.finished is False
    assert rec.stop_reason == ""
    assert rec.stop() == b""


def test_recorder_start_stream_failure_raises_no_microphone(monkeypatch):
    fake = _FakeSD(fail_stream=True)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder()
    with pytest.raises(ASRError) as excinfo:
        rec.start()
    assert excinfo.value.code == "no_microphone"
    assert "麦克风" in str(excinfo.value)
    assert rec.is_recording is False
    assert rec.stop() == b""


def test_recorder_manual_stop_returns_pcm_and_second_stop_empty(monkeypatch):
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder(silence_seconds=0.0, max_seconds=5.0, speech_rms=500, silence_rms=400)
    assert rec.elapsed == 0.0
    rec.start()
    assert rec.is_recording is True
    assert rec.finished is False
    assert rec.stop_reason == ""
    stream = fake.streams[0]
    assert stream.started is True
    assert stream.kwargs["samplerate"] == 16000
    assert stream.kwargs["channels"] == 1
    assert stream.kwargs["dtype"] == "int16"
    assert stream.kwargs["blocksize"] == 1600

    stream.feed([10] * 160)
    assert rec.speech_detected is False
    stream.feed([1000] * 160)
    assert rec.speech_detected is True
    assert rec.elapsed >= 0.0

    data = rec.stop()
    assert rec.stop_reason == "manual"
    assert rec.finished is True
    assert rec.is_recording is False
    assert len(data) == 640
    expected = array.array("h", [10] * 160 + [1000] * 160).tobytes()
    assert data == expected
    assert rec.stop() == b""
    deadline = time.monotonic() + 1.0
    while not stream.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stream.stopped is True and stream.closed is True


def test_recorder_auto_stops_after_silence(monkeypatch):
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder(silence_seconds=0.06, max_seconds=5.0, speech_rms=500, silence_rms=400)
    rec.start()
    stream = fake.streams[0]
    stream.feed([1200] * 160)
    assert rec.speech_detected is True
    time.sleep(0.09)
    stream.feed([0] * 160)
    assert rec.finished is True
    assert rec.is_recording is False
    assert rec.stop_reason == "silence"
    data = rec.stop()
    assert len(data) == 640
    assert rec.stop_reason == "silence"
    assert rec.stop() == b""
    deadline = time.monotonic() + 1.0
    while not stream.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stream.stopped is True and stream.closed is True


def test_recorder_auto_stops_at_max_duration_without_speech(monkeypatch):
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder(silence_seconds=1.5, max_seconds=0.15, speech_rms=500, silence_rms=400)
    rec.start()
    stream = fake.streams[0]
    stream.feed([0] * 160)
    deadline = time.monotonic() + 1.5
    while not rec.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rec.finished is True
    assert rec.is_recording is False
    assert rec.stop_reason == "max_duration"
    assert rec.speech_detected is False
    assert rec.stop() == b"\x00" * 320
    assert rec.stop() == b""
    deadline = time.monotonic() + 1.0
    while not stream.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stream.closed is True


def test_recorder_cancel_discards_data_and_allows_restart(monkeypatch):
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder(silence_seconds=0.0, max_seconds=5.0)
    rec.start()
    stream = fake.streams[0]
    stream.feed([1000] * 160)
    rec.cancel()
    assert rec.is_recording is False
    assert rec.finished is True
    assert rec.stop_reason == "cancelled"
    assert rec.stop() == b""
    deadline = time.monotonic() + 1.0
    while not stream.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stream.closed is True

    rec.start()
    assert rec.is_recording is True
    assert rec.stop_reason == ""
    assert rec.speech_detected is False
    second = fake.streams[1]
    assert second is not stream
    second.feed([3] * 10)
    assert rec.stop() == array.array("h", [3] * 10).tobytes()
    assert rec.stop_reason == "manual"


def test_recorder_double_start_raises_already_recording(monkeypatch):
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = AudioRecorder(silence_seconds=0.0, max_seconds=5.0)
    rec.start()
    try:
        with pytest.raises(ASRError) as excinfo:
            rec.start()
        assert excinfo.value.code == "already_recording"
        assert "录音已在进行中" in str(excinfo.value)
    finally:
        rec.cancel()


# ---------------------------------------------------------------------------
# 离线 Vosk（假模块，不依赖真实模型）
# ---------------------------------------------------------------------------


def test_transcribe_offline_rejects_empty_audio(model_dir):
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"", model_dir)
    assert excinfo.value.code == "empty_audio"
    assert "没有可识别的音频数据" in str(excinfo.value)


def test_transcribe_offline_missing_model(tmp_path: Path):
    missing = tmp_path / "no-model"
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00", missing)
    err = excinfo.value
    assert err.code == "model_missing"
    assert "未找到可用的 Vosk 离线语音模型" in str(err)
    assert str(missing) in str(err)


def test_transcribe_offline_vosk_unavailable(monkeypatch, model_dir):
    monkeypatch.setitem(sys.modules, "vosk", None)
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00" * 100, model_dir)
    assert excinfo.value.code == "vosk_unavailable"
    assert "Vosk" in str(excinfo.value)


def test_transcribe_offline_success_normalizes_and_uses_chunks(monkeypatch, model_dir):
    fake = _FakeVosk(result_text="你 好", final_text="世 界", accept=True)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    pcm = b"\x00\x00" * 4000  # 8000 字节，正好一个分块
    text = transcribe_offline(pcm, model_dir, timeout=2.0)
    assert text == "你好世界"
    assert fake.accepted == [8000]
    assert fake.model_paths == [str(model_dir.resolve())] or fake.model_paths == [str(model_dir)]


def test_transcribe_offline_no_speech(monkeypatch, model_dir):
    fake = _FakeVosk(result_text="", final_text="", accept=True)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00" * 100, model_dir, timeout=2.0)
    assert excinfo.value.code == "no_speech"
    assert "没有识别到语音内容" in str(excinfo.value)


def test_transcribe_offline_model_load_failure(monkeypatch, model_dir):
    fake = _FakeVosk(model_fail=True)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00" * 100, model_dir, timeout=2.0)
    err = excinfo.value
    assert err.code == "model_load_failed"
    assert "加载离线语音模型失败" in str(err)


def test_transcribe_offline_timeout(monkeypatch, model_dir):
    fake = _FakeVosk(sleep_accept=0.6, accept=True)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    started = time.monotonic()
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00" * 100, model_dir, timeout=0.08)
    elapsed = time.monotonic() - started
    err = excinfo.value
    assert err.code == "asr_timeout"
    assert "离线语音识别超时（超过 0.1 秒）" in str(err)
    assert elapsed < 0.4


def test_transcribe_offline_invalid_timeout(monkeypatch, model_dir):
    monkeypatch.setitem(sys.modules, "vosk", _FakeVosk())
    with pytest.raises(ASRError) as excinfo:
        transcribe_offline(b"\x00\x00" * 10, model_dir, timeout=0)
    assert excinfo.value.code == "asr_timeout"
    assert "离线语音识别超时" in str(excinfo.value)


def test_warm_up_offline_model_is_silent_on_failure_and_caches(monkeypatch, model_dir, tmp_path: Path):
    # 缺目录静默返回
    warm_up_offline_model(tmp_path / "missing-model")

    fake = _FakeVosk(model_load_delay=0.03)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    warm_up_offline_model(model_dir)
    warm_up_offline_model(model_dir)
    assert len(fake.model_paths) == 1

    failing = _FakeVosk(model_fail=True)
    monkeypatch.setitem(sys.modules, "vosk", failing)
    other = tmp_path / "other-model"
    (other / "am").mkdir(parents=True)
    (other / "am" / "final.mdl").write_bytes(b"x")
    warm_up_offline_model(other)  # 不抛异常
    assert len(failing.model_paths) == 1


def test_model_cache_is_locked_under_concurrency(monkeypatch, model_dir):
    fake = _FakeVosk(result_text="光 合 作 用", final_text="", accept=True, model_load_delay=0.08)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    pcm = b"\x00\x00" * 100
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(transcribe_offline, pcm, model_dir, timeout=3.0) for _ in range(2)]
        results = [future.result(timeout=3.0) for future in futures]
    assert results == ["光合作用", "光合作用"]
    assert len(fake.model_paths) == 1
    assert fake.recognizer_count == 2


# ---------------------------------------------------------------------------
# 在线 ASR（本地 mock）
# ---------------------------------------------------------------------------


def test_transcribe_online_success_multipart_and_auth(mock_server):
    cfg = _cfg("online", online_base_url=f"{mock_server.url}/v1", online_model="whisper-1")
    cfg.recognize_timeout = 2.0
    pcm = b"\x00\x00" * 800
    text = transcribe_online(pcm, cfg, "sk-asr-secret")

    assert text == "光合作用"
    assert len(mock_server.audio_requests) == 1
    req = mock_server.audio_requests[0]
    assert req["path"].endswith("/v1/audio/transcriptions")
    assert req["headers"]["authorization"] == "Bearer sk-asr-secret"
    assert req["content_type"].startswith("multipart/form-data; boundary=")
    body = req["body"]
    assert b'name="file"; filename="audio.wav"' in body
    assert b"Content-Type: audio/wav" in body
    assert b"RIFF" in body and b"WAVE" in body
    assert b'name="model"' in body and b"whisper-1" in body
    assert b'name="language"' in body and b"\r\n\r\nzh\r\n" in body
    assert b'name="response_format"' in body and b"json" in body


def test_transcribe_online_without_key_omits_authorization(mock_server):
    cfg = _cfg("online", online_base_url=mock_server.url)
    cfg.recognize_timeout = 2.0
    assert transcribe_online(b"\x00\x00" * 100, cfg, "") == "光合作用"
    assert "authorization" not in mock_server.audio_requests[0]["headers"]


def test_transcribe_online_accepts_full_endpoint_url(mock_server):
    cfg = _cfg("online", online_base_url=f"{mock_server.url}/v1/audio/transcriptions")
    cfg.recognize_timeout = 2.0
    assert transcribe_online(b"\x00\x00" * 100, cfg, "key") == "光合作用"
    assert mock_server.audio_requests[0]["path"] == "/v1/audio/transcriptions"


def test_transcribe_online_not_configured():
    cfg = _cfg("online", online_base_url="")
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "key")
    assert excinfo.value.code == "online_not_configured"
    assert "未配置服务地址" in str(excinfo.value)
    cfg2 = _cfg("online", online_base_url="ftp://bad")
    with pytest.raises(ASRError) as excinfo2:
        transcribe_online(b"\x00\x00" * 100, cfg2, "key")
    assert excinfo2.value.code == "online_not_configured"
    assert "http://" in str(excinfo2.value)


def test_transcribe_online_empty_pcm_no_request(mock_server):
    cfg = _cfg("online", online_base_url=mock_server.url)
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"", cfg, "key")
    assert excinfo.value.code == "empty_audio"
    assert mock_server.audio_requests == []


def test_transcribe_online_401_retries_once_then_succeeds(mock_servers):
    mock = mock_servers("normal", audio_mode="401-then-ok")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    assert transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret") == "光合作用"
    assert len(mock.audio_requests) == 2


def test_transcribe_online_500_retries_once_then_succeeds(mock_servers):
    mock = mock_servers("normal", audio_mode="500-then-ok")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    assert transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret") == "光合作用"
    assert len(mock.audio_requests) == 2


def test_transcribe_online_500_twice_raises_server_error(mock_servers):
    mock = mock_servers("normal", audio_mode="500-then-500", audio_error_message="backend down")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret")
    err = excinfo.value
    assert err.code == "server_error"
    assert "在线语音识别服务暂时不可用（HTTP 500）" in str(err)
    assert "sk-secret" not in str(err)
    assert len(mock.audio_requests) == 2


def test_transcribe_online_401_twice_raises_auth_failed(mock_servers):
    mock = mock_servers("normal", audio_mode="401-then-ok-2")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret")
    err = excinfo.value
    assert err.code == "auth_failed"
    assert "在线语音识别鉴权失败（HTTP 401）" in str(err)
    assert "sk-secret" not in str(err)
    assert len(mock.audio_requests) == 2


@pytest.mark.parametrize(
    ("mode", "code", "fragment"),
    [
        ("403", "auth_failed", "在线语音识别无权限（HTTP 403）"),
        ("404", "not_found", "在线语音识别接口或模型不存在（HTTP 404）"),
        ("429", "rate_limited", "在线语音识别请求过于频繁或额度不足（HTTP 429）"),
    ],
)
def test_transcribe_online_non_retryable_http_errors(mock_servers, mode, code, fragment):
    mock = mock_servers("normal", audio_mode=mode)
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret")
    err = excinfo.value
    assert err.code == code
    assert fragment in str(err)
    assert "sk-secret" not in str(err)
    assert len(mock.audio_requests) == 1


def test_transcribe_online_empty_text_raises_no_speech(mock_servers):
    mock = mock_servers("normal", audio_mode="empty")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "key")
    assert excinfo.value.code == "no_speech"
    assert "没有识别到语音内容" in str(excinfo.value)
    assert len(mock.audio_requests) == 1


def test_transcribe_online_bad_json_raises_asr_failed_no_retry(mock_servers):
    mock = mock_servers("normal", audio_mode="bad-json")
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 2.0
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "key")
    assert excinfo.value.code == "asr_failed"
    assert "返回数据格式异常" in str(excinfo.value)
    assert len(mock.audio_requests) == 1


def test_transcribe_online_timeout(mock_servers):
    mock = mock_servers("normal", audio_mode="slow", audio_delay=5.0)
    cfg = _cfg("online", online_base_url=mock.url)
    cfg.recognize_timeout = 0.25
    started = time.monotonic()
    with pytest.raises(ASRError) as excinfo:
        transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret")
    elapsed = time.monotonic() - started
    err = excinfo.value
    assert err.code == "asr_timeout"
    assert "在线语音识别请求超时" in str(err)
    assert "sk-secret" not in str(err)
    assert elapsed < 1.2
    assert 1 <= len(mock.audio_requests) <= 2


def test_transcribe_online_network_drop_retries_then_network_error():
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

    thread = threading.Thread(target=serve, name="drop-asr-server", daemon=True)
    thread.start()
    cfg = _cfg("online", online_base_url=f"http://127.0.0.1:{port}/v1")
    cfg.recognize_timeout = 1.5
    started = time.monotonic()
    try:
        with pytest.raises(ASRError) as excinfo:
            transcribe_online(b"\x00\x00" * 100, cfg, "sk-secret")
    finally:
        stop.set()
        try:
            srv.close()
        except OSError:
            pass
        thread.join(timeout=1.0)
    err = excinfo.value
    assert err.code == "network_error"
    assert "在线语音识别网络请求失败" in str(err)
    assert "sk-secret" not in str(err)
    assert len(accepted) >= 2
    assert time.monotonic() - started < 1.3


# ---------------------------------------------------------------------------
# recognize 分派
# ---------------------------------------------------------------------------


def test_recognize_disabled():
    with pytest.raises(ASRError) as excinfo:
        recognize(b"\x00\x00" * 10, _cfg("disabled"), Path("."))
    err = excinfo.value
    assert err.code == "asr_disabled"
    assert str(err) == "语音识别已关闭，请使用键盘输入。"


def test_recognize_invalid_mode():
    with pytest.raises(ASRError) as excinfo:
        recognize(b"\x00\x00" * 10, _cfg("mystery"), Path("."))
    assert excinfo.value.code == "invalid_mode"
    assert "模式配置无效" in str(excinfo.value)


def test_recognize_offline_dispatch(monkeypatch, model_dir, tmp_path: Path):
    fake = _FakeVosk(result_text="", final_text="你 好", accept=False)
    monkeypatch.setitem(sys.modules, "vosk", fake)
    cfg = _cfg("offline", offline_model_path=str(model_dir))
    assert recognize(b"\x00\x00" * 10, cfg, tmp_path) == "你好"


def test_recognize_online_dispatch(mock_server, tmp_path: Path):
    cfg = _cfg("online", online_base_url=f"{mock_server.url}/v1")
    cfg.recognize_timeout = 2.0
    assert recognize(b"\x00\x00" * 100, cfg, tmp_path, online_api_key="sk-recognize") == "光合作用"
    assert mock_server.audio_requests[0]["headers"]["authorization"] == "Bearer sk-recognize"


# ---------------------------------------------------------------------------
# 真实 Vosk 小模型可选集成测试（模型未就绪则跳过）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not asr_mod._model_ready(VOSK_ASSET), reason="本地 Vosk 小模型尚未解压完成")
def test_real_vosk_model_with_synthetic_tone_or_no_speech():
    samples = [int(8000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(16000)]
    pcm = array.array("h", samples).tobytes()
    try:
        result = transcribe_offline(pcm, VOSK_ASSET, timeout=20.0)
    except ASRError as exc:
        assert exc.code == "no_speech", f"真实 Vosk 识别出现非预期错误：{exc}（{exc.code}）"
    else:
        assert isinstance(result, str)
        assert result == normalize_asr_text(result)
        # 结果必须是可读文本，而不是 JSON 或带空格的原样输出
        assert not result.startswith("{")
