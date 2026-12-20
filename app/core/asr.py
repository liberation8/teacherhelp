"""离线/在线语音识别与麦克风录音。sounddevice/vosk 延迟导入以加快应用启动。"""

from __future__ import annotations

import array
import io
import json
import logging
import math
import os
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any, Mapping

from .errors import ASRError

logger = logging.getLogger("teacherhelper.asr")

SAMPLE_RATE = 16000

_MODEL_CACHE: dict[str, Any] = {}
_MODEL_LOADING: dict[str, threading.Event] = {}
_MODEL_ERRORS: dict[str, BaseException] = {}
_MODEL_LOCK = threading.RLock()


def normalize_asr_text(text: str) -> str:
    value = str(text or "")
    value = value.replace("\u3000", " ")
    value = re.sub(r"[ \t]+", " ", value).strip()
    # 去掉汉字之间被识别结果拆开的空格，保留英文/数字之间及中英之间的空格
    value = re.sub(r"(?<=[\u3400-\u4dbf\u4e00-\u9fff])\s+(?=[\u3400-\u4dbf\u4e00-\u9fff])", "", value)
    return value.strip()


def pcm_to_wav(pcm: bytes, samplerate: int = SAMPLE_RATE) -> bytes:
    data = bytes(pcm or b"")
    if len(data) % 2:
        data = data[:-1]
    try:
        rate_value = float(samplerate)
    except (TypeError, ValueError):
        rate_value = float(SAMPLE_RATE)
    rate = int(rate_value) if math.isfinite(rate_value) and rate_value > 0 else SAMPLE_RATE
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(data)
    return buffer.getvalue()


def resolve_model_path(cfg, storage_root: Path) -> Path:
    raw = str(getattr(cfg, "offline_model_path", "") or "").strip()
    if not raw:
        raw = "models/vosk-model-small-cn-0.22"
    path = Path(raw)
    if path.is_absolute():
        return path
    return Path(storage_root) / path


def list_input_devices() -> list[dict]:
    try:
        import sounddevice as sd
    except Exception:  # noqa: BLE001
        return []
    try:
        devices = sd.query_devices()
    except Exception:  # noqa: BLE001
        return []
    result: list[dict] = []
    try:
        for index, device in enumerate(devices):
            try:
                channels = int(device.get("max_input_channels", 0) or 0)
            except (TypeError, ValueError):
                channels = 0
            if channels <= 0:
                continue
            try:
                samplerate = float(device.get("default_samplerate", 0.0) or 0.0)
            except (TypeError, ValueError):
                samplerate = 0.0
            result.append(
                {
                    "index": index,
                    "name": str(device.get("name", "") or ""),
                    "max_input_channels": channels,
                    "default_samplerate": samplerate,
                }
            )
    except Exception:  # noqa: BLE001
        return []
    return result


def _model_ready(model_path: Path) -> bool:
    if not model_path.is_dir():
        return False
    candidates = (
        model_path / "am" / "final.mdl",
        model_path / "conf" / "model.conf",
        model_path / "final.mdl",
    )
    return any(item.is_file() for item in candidates)


def _ensure_model_dir_ready(model_path: Path) -> None:
    if not _model_ready(model_path):
        raise ASRError(
            f"未找到可用的 Vosk 离线语音模型（{model_path}）。请检查模型目录设置，或重新下载并解压模型。",
            code="model_missing",
        )


def _get_vosk_model(vesk_module: Any, model_path: Path) -> Any:
    key = os.path.abspath(os.fspath(model_path))
    loader = False
    event: threading.Event | None = None
    with _MODEL_LOCK:
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        event = _MODEL_LOADING.get(key)
        if event is None:
            event = threading.Event()
            _MODEL_LOADING[key] = event
            _MODEL_ERRORS.pop(key, None)
            loader = True
    if not loader:
        event.wait()
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(key)
            if cached is not None:
                return cached
            error = _MODEL_ERRORS.get(key)
        raise ASRError(
            "加载离线语音模型失败，请检查模型文件是否完整。" if error is not None else "离线语音模型未就绪，请重试。",
            code="model_load_failed",
        )
    try:
        model = vesk_module.Model(key)
        with _MODEL_LOCK:
            _MODEL_CACHE[key] = model
        return model
    except Exception as exc:  # noqa: BLE001
        with _MODEL_LOCK:
            _MODEL_ERRORS[key] = exc
        logger.warning("加载 Vosk 模型失败：%s", type(exc).__name__)
        raise ASRError("加载离线语音模型失败，请确认模型文件完整且与 Vosk 版本匹配。", code="model_load_failed") from None
    finally:
        with _MODEL_LOCK:
            _MODEL_LOADING.pop(key, None)
        event.set()


def warm_up_offline_model(model_path: str | Path) -> None:
    try:
        path = Path(model_path)
        if not _model_ready(path):
            return
        try:
            import vosk  # type: ignore
        except Exception as exc:  # noqa: BLE001
            logger.info("离线语音模型预热跳过：Vosk 不可用（%s）", type(exc).__name__)
            return
        _get_vosk_model(vosk, path)
    except Exception as exc:  # noqa: BLE001
        logger.info("离线语音模型预热失败：%s", type(exc).__name__)


def _vosk_transcribe(pcm: bytes, model_path: str | Path) -> str:
    try:
        import vosk  # type: ignore
    except Exception:  # noqa: BLE001
        raise ASRError(
            "未安装或无法加载 Vosk 离线语音识别组件，请重新安装完整版本，或在设置中改用在线识别。",
            code="vosk_unavailable",
        ) from None
    path = Path(model_path)
    _ensure_model_dir_ready(path)
    model = _get_vosk_model(vosk, path)
    try:
        recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE)
        texts: list[str] = []
        chunk = 4000 * 2
        total = len(pcm)
        for start in range(0, total, chunk):
            piece = pcm[start : start + chunk]
            if not piece:
                continue
            if recognizer.AcceptWaveform(piece):
                try:
                    part = json.loads(recognizer.Result()).get("text", "")
                except Exception:  # noqa: BLE001
                    part = ""
                if part:
                    texts.append(str(part))
        try:
            final = json.loads(recognizer.FinalResult()).get("text", "")
        except Exception:  # noqa: BLE001
            final = ""
        if final:
            texts.append(str(final))
    except ASRError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("离线语音识别失败")
        raise ASRError("离线语音识别失败，请检查模型文件或重新录音。", code="asr_failed") from None
    text = normalize_asr_text(" ".join(texts))
    if not text:
        raise ASRError("没有识别到语音内容，请靠近麦克风重试。", code="no_speech")
    return text


def transcribe_offline(pcm: bytes, model_path: str | Path, *, timeout: float = 5.0) -> str:
    data = bytes(pcm or b"")
    if not data:
        raise ASRError("没有可识别的音频数据，请重新录音。", code="empty_audio")
    path = Path(model_path)
    _ensure_model_dir_ready(path)
    try:
        limit = float(timeout)
    except (TypeError, ValueError):
        limit = 5.0
    if not math.isfinite(limit) or limit <= 0:
        raise ASRError("离线语音识别超时，请重试或缩短录音。", code="asr_timeout")

    holder: dict[str, Any] = {}
    done = threading.Event()

    def worker() -> None:
        try:
            holder["text"] = _vosk_transcribe(data, path)
        except BaseException as exc:  # noqa: BLE001
            holder["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=worker, name="vosk-transcribe", daemon=True)
    thread.start()
    finished = done.wait(limit)
    if not finished:
        logger.warning("离线语音识别超时（%.2fs）", limit)
        raise ASRError(f"离线语音识别超时（超过 {limit:.1f} 秒），请重试或缩短录音。", code="asr_timeout")
    error = holder.get("error")
    if error is not None:
        if isinstance(error, ASRError):
            raise error
        logger.error("离线语音识别线程异常：%s", type(error).__name__)
        raise ASRError("离线语音识别失败，请检查模型文件或重新录音。", code="asr_failed") from None
    text = str(holder.get("text") or "")
    if not text:
        raise ASRError("没有识别到语音内容，请靠近麦克风重试。", code="no_speech")
    return text


def _transcriptions_url(base_url: str) -> str:
    base = str(base_url or "").strip()
    if not base:
        raise ASRError("在线语音识别未配置服务地址，请在设置中填写。", code="online_not_configured")
    if not re.match(r"^https?://", base, re.IGNORECASE):
        raise ASRError("在线语音识别服务地址无效，请填写以 http:// 或 https:// 开头的地址。", code="online_not_configured")
    if base.endswith("/audio/transcriptions"):
        return base
    return base.rstrip("/") + "/audio/transcriptions"


def _online_http_error(status: int) -> tuple[str, bool, str]:
    if status == 401:
        return ("在线语音识别鉴权失败（HTTP 401），请检查 API Key 和模型配置。", True, "auth_failed")
    if status == 403:
        return ("在线语音识别无权限（HTTP 403），请检查账号权限或模型配置。", False, "auth_failed")
    if status == 404:
        return ("在线语音识别接口或模型不存在（HTTP 404），请检查服务地址和模型名称。", False, "not_found")
    if status == 429:
        return ("在线语音识别请求过于频繁或额度不足（HTTP 429），请稍后重试。", False, "rate_limited")
    if 500 <= status <= 599:
        return (f"在线语音识别服务暂时不可用（HTTP {status}），请稍后重试。", True, "server_error")
    return (f"在线语音识别失败（HTTP {status}），请稍后重试。", False, "http_error")


def _post_transcription(
    url: str,
    wav: bytes,
    *,
    model: str,
    api_key: str,
    timeout: float,
) -> tuple[int, bytes]:
    try:
        import httpx
    except Exception:  # noqa: BLE001
        raise ASRError("缺少网络请求组件 httpx，无法使用在线语音识别。", code="asr_failed") from None
    headers = {"Accept": "application/json", "User-Agent": "TeacherHelper/1.0"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    data = {"model": model or "whisper-1", "language": "zh", "response_format": "json"}
    files = {"file": ("audio.wav", wav, "audio/wav")}
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(url).hostname or "").lower()
        trust_env = host not in ("127.0.0.1", "localhost", "::1")
        with httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0), read=timeout, write=min(timeout, 3.0), pool=timeout),
            follow_redirects=False,
            trust_env=trust_env,
        ) as client:
            response = client.post(url, headers=headers, data=data, files=files)
            return int(response.status_code), bytes(response.content)
    except httpx.TimeoutException:
        raise ASRError("在线语音识别请求超时，请检查网络后重试。", code="asr_timeout") from None
    except httpx.RequestError as exc:
        logger.info("在线语音识别网络请求失败：%s", type(exc).__name__)
        raise ASRError("在线语音识别网络请求失败，请检查网络连接后重试。", code="network_error") from None


def transcribe_online(pcm: bytes, cfg, api_key: str, *, timeout: float | None = None) -> str:
    data = bytes(pcm or b"")
    if not data:
        raise ASRError("没有可识别的音频数据，请重新录音。", code="empty_audio")
    url = _transcriptions_url(str(getattr(cfg, "online_base_url", "") or ""))
    model = str(getattr(cfg, "online_model", "") or "whisper-1").strip() or "whisper-1"
    key = "" if api_key is None else str(api_key).strip()
    raw_timeout = timeout if timeout is not None else getattr(cfg, "recognize_timeout", 5.0)
    try:
        total_timeout = float(raw_timeout)
    except (TypeError, ValueError):
        total_timeout = 5.0
    if not math.isfinite(total_timeout) or total_timeout <= 0:
        total_timeout = 5.0
    total_timeout = max(0.05, total_timeout)
    wav = pcm_to_wav(data, SAMPLE_RATE)
    deadline = time.monotonic() + total_timeout

    last_message = "在线语音识别失败，请稍后重试。"
    last_code = "asr_failed"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0.01:
            raise ASRError("在线语音识别请求超时，请检查网络后重试。", code="asr_timeout")
        retryable = False
        try:
            status, content = _post_transcription(url, wav, model=model, api_key=key, timeout=remaining)
        except ASRError as exc:
            last_message = exc.message
            last_code = exc.code
            retryable = exc.code in ("asr_timeout", "network_error")
        else:
            if 200 <= status < 300:
                try:
                    payload = json.loads(content.decode("utf-8-sig"))
                except Exception:  # noqa: BLE001
                    raise ASRError("在线语音识别返回数据格式异常，请稍后重试。", code="asr_failed") from None
                if not isinstance(payload, Mapping):
                    raise ASRError("在线语音识别返回数据格式异常，请稍后重试。", code="asr_failed")
                raw_text = payload.get("text")
                if raw_text is None:
                    raise ASRError("在线语音识别返回数据缺少文本内容，请稍后重试。", code="asr_failed")
                text = normalize_asr_text(str(raw_text))
                if not text:
                    raise ASRError("没有识别到语音内容，请靠近麦克风重试。", code="no_speech")
                return text
            last_message, retryable, last_code = _online_http_error(status)
        if retryable and attempt == 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                break
            time.sleep(min(0.15, max(0.0, remaining - 0.02)))
            continue
        break
    raise ASRError(last_message, code=last_code)


def recognize(pcm: bytes, cfg, storage_root: Path, *, online_api_key: str = "") -> str:
    mode = str(getattr(cfg, "mode", "offline") or "").strip().lower()
    if mode == "disabled":
        raise ASRError("语音识别已关闭，请使用键盘输入。", code="asr_disabled")
    if mode == "offline":
        model_path = resolve_model_path(cfg, storage_root)
        raw_timeout = getattr(cfg, "recognize_timeout", 5.0)
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError):
            timeout = 5.0
        return transcribe_offline(pcm, model_path, timeout=timeout)
    if mode == "online":
        return transcribe_online(pcm, cfg, online_api_key)
    raise ASRError("语音识别模式配置无效，请检查设置。", code="invalid_mode")


class AudioRecorder:
    def __init__(
        self,
        *,
        samplerate: int = 16000,
        silence_seconds: float = 1.5,
        max_seconds: float = 15.0,
        speech_rms: int = 500,
        silence_rms: int = 400,
        device: int | None = None,
    ) -> None:
        self._samplerate = int(samplerate) if int(samplerate) > 0 else SAMPLE_RATE
        self._silence_seconds = max(0.0, float(silence_seconds))
        self._max_seconds = max(0.0, float(max_seconds))
        self._speech_rms = float(speech_rms)
        self._silence_rms = float(silence_rms)
        self._device = device
        self._lock = threading.RLock()
        self._stream: Any = None
        self._monitor: threading.Thread | None = None
        self._monitor_stop = threading.Event()
        self._recording = False
        self._finished = False
        self._session_started = False
        self._collected = False
        self._cancelled = False
        self._stop_reason = ""
        self._pcm = bytearray()
        self._speech_detected = False
        self._started_at: float | None = None
        self._stopped_at: float | None = None
        self._last_voice_at: float | None = None

    @property
    def elapsed(self) -> float:
        with self._lock:
            if self._started_at is None:
                return 0.0
            end = self._stopped_at if self._stopped_at is not None else time.monotonic()
            return max(0.0, end - self._started_at)

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._finished

    @property
    def stop_reason(self) -> str:
        with self._lock:
            return self._stop_reason

    @property
    def speech_detected(self) -> bool:
        with self._lock:
            return self._speech_detected

    def _finish_locked(self, reason: str, now: float | None = None) -> None:
        if not self._recording:
            return
        moment = time.monotonic() if now is None else now
        self._recording = False
        self._finished = True
        self._stop_reason = reason
        self._stopped_at = moment

    def _join_monitor(self, timeout: float = 1.0) -> None:
        thread = self._monitor
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def _monitor_loop(self, stream: Any) -> None:
        while not self._monitor_stop.wait(0.02):
            with self._lock:
                if not self._recording:
                    break
                if (
                    self._max_seconds > 0
                    and self._started_at is not None
                    and self._last_voice_at is None  # 由回调或下面统一判断超时
                    and time.monotonic() - self._started_at >= self._max_seconds
                ):
                    self._finish_locked("max_duration")
                    break
                if self._started_at is not None and time.monotonic() - self._started_at >= self._max_seconds:
                    self._finish_locked("max_duration")
                    break
        try:
            stream.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            if self._stream is stream:
                self._stream = None

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        try:
            raw = bytes(indata)
        except Exception:  # noqa: BLE001
            return
        try:
            with self._lock:
                if not self._recording:
                    return
                self._pcm.extend(raw)
                usable = len(raw) - (len(raw) % 2)
                rms = 0.0
                if usable > 0:
                    samples = array.array("h")
                    samples.frombytes(raw[:usable])
                    if samples:
                        total = 0
                        for value in samples:
                            total += value * value
                        rms = math.sqrt(total / len(samples))
                now = time.monotonic()
                if rms >= self._speech_rms:
                    self._speech_detected = True
                    self._last_voice_at = now
                elif self._speech_detected and rms >= self._silence_rms:
                    self._last_voice_at = now
                if self._speech_detected and self._silence_seconds > 0:
                    if (
                        self._last_voice_at is not None
                        and rms < self._silence_rms
                        and now - self._last_voice_at >= self._silence_seconds
                    ):
                        self._finish_locked("silence", now)
                        return
                if self._max_seconds > 0 and self._started_at is not None:
                    if now - self._started_at >= self._max_seconds:
                        self._finish_locked("max_duration", now)
        except Exception:  # noqa: BLE001
            logger.exception("录音回调处理失败")

    def start(self) -> None:
        with self._lock:
            if self._recording:
                raise ASRError("录音已在进行中，请先结束当前录音。", code="already_recording")
        self._join_monitor()
        with self._lock:
            self._recording = False
            self._finished = False
            self._session_started = False
            self._collected = False
            self._cancelled = False
            self._stop_reason = ""
            self._pcm = bytearray()
            self._speech_detected = False
            self._started_at = None
            self._stopped_at = None
            self._last_voice_at = None
            self._monitor_stop = threading.Event()
            self._monitor = None
            self._stream = None
        try:
            import sounddevice as sd  # type: ignore
        except Exception as exc:  # noqa: BLE001
            logger.info("无法导入 sounddevice：%s", type(exc).__name__)
            raise ASRError(
                "无法开始录音：录音组件不可用。请确认已安装 sounddevice 并连接麦克风，"
                "同时在 Windows“设置 > 隐私和安全性 > 麦克风”中允许桌面应用访问麦克风。",
                code="no_microphone",
            ) from None
        stream = None
        try:
            stream = sd.RawInputStream(
                samplerate=self._samplerate,
                channels=1,
                dtype="int16",
                device=self._device,
                blocksize=1600,
                callback=self._callback,
            )
            stream.start()
        except Exception as exc:  # noqa: BLE001
            logger.info("打开麦克风失败：%s", type(exc).__name__)
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._recording = False
                self._finished = False
                self._session_started = False
                self._stop_reason = ""
                self._started_at = None
                self._stream = None
            raise ASRError(
                "无法使用麦克风：未检测到可用输入设备，或权限被拒绝。请检查麦克风连接，"
                "并在 Windows“设置 > 隐私和安全性 > 麦克风”中允许桌面应用访问麦克风。",
                code="no_microphone",
            ) from None
        with self._lock:
            now = time.monotonic()
            self._started_at = now
            self._recording = True
            self._finished = False
            self._session_started = True
            self._stream = stream
            monitor = threading.Thread(
                target=self._monitor_loop, args=(stream,), name="audio-recorder-monitor", daemon=True
            )
            self._monitor = monitor
        monitor.start()

    def stop(self) -> bytes:
        thread: threading.Thread | None = None
        data = b""
        with self._lock:
            if not self._session_started or self._cancelled or self._collected:
                return b""
            if self._recording:
                self._finish_locked("manual")
            self._collected = True
            data = bytes(self._pcm)
            thread = self._monitor
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        return data

    def cancel(self) -> None:
        thread: threading.Thread | None = None
        with self._lock:
            if not self._session_started and not self._recording:
                return
            now = time.monotonic()
            self._recording = False
            self._finished = True
            self._stop_reason = "cancelled"
            self._stopped_at = now
            self._pcm = bytearray()
            self._collected = True
            self._cancelled = True
            thread = self._monitor
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
