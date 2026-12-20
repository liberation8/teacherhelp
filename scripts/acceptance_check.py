#!/usr/bin/env python3
"""老师授课 AI 助手 —— 14 条验收用例的自动化自测脚本。

只访问本机 127.0.0.1 mock 服务与本地 Vosk 模型，不访问公网。
运行（PowerShell 7，仓库根目录）：
  $env:PYTHONIOENCODING="utf-8"; $env:QT_QPA_FONTDIR="C:/Windows/Fonts"
  .\.venv\Scripts\python.exe scripts\acceptance_check.py
仅运行指定用例（默认仍为全量）：
  .\.venv\Scripts\python.exe scripts\acceptance_check.py --cases 11,12
  或先设置 $env:TEACHERHELPER_ACCEPTANCE_CASES="11,12" 再运行脚本

说明：
- Qt 使用 offscreen 平台：驱动真实 MainWindow / HomeView / SettingsView / AboutView，
  但不显示物理窗口、不依赖物理触摸屏。
- 语音：录音器注入 Windows SAPI 合成的 16 kHz 单声道 WAV 的 PCM，由真实 Vosk 模型与
  ASRWorker 解码。真实麦克风设备打开在案例 2/6 中以真实 sounddevice 调用验证。
- 案例 4 使用真实 D:\TeacherAgent（运行前必须不存在；脚本结束时清理）。
- 案例 7-8 使用 127.0.0.1 loopback WorkBuddy mock（scripts/mock_workbuddy.py），
  不访问公网、不读取真实 vault 或真实 Token。
- 案例 9 使用临时工作区与自造 txt/docx 附件；案例 10 验证 OpenAI 兼容回退通道。
- 案例 11-12 使用 127.0.0.1 loopback OAuth mock（scripts/mock_workbuddy_oauth.py）
  驱动真实 MainWindow/SettingsView 与 WorkBuddyLoginDialog，验收 CN 扫码登录；
  使用独立临时数据根，不读取真实 vault，也不输出登录链接或令牌。
- 案例 13-14 使用 127.0.0.1 loopback mock 验收 WorkBuddy 联网搜索（设置/独立于模型/来源渲染/
  错误映射/令牌刷新，以及刷新错误脱敏/失效字样/URL 过滤/预刷新失败回归），使用临时数据根与
  空 vault，不访问真实账号、vault 或公网。
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import shutil
import socket
import sys
import time
import traceback
import wave
import zipfile
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from PySide6.QtCore import Qt, QUrl  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)

from app import __version__  # noqa: E402
from app.core.config import ConfigManager  # noqa: E402
from app.core.logging_setup import setup_logging  # noqa: E402
from app.core.paths import StoragePaths, bootstrap_storage  # noqa: E402
from app.core.search import baike_search_url, extract_keyword, search_sources  # noqa: E402
from tests.mock_openai import MockOpenAIServer  # noqa: E402
import app.core.llm as llm_module  # noqa: E402
import app.core.workbuddy as workbuddy_module  # noqa: E402
from app.core.workspaces import WorkspaceStore, build_context_block, extract_attachment  # noqa: E402
from mock_workbuddy import (  # noqa: E402
    FAKE_ACCESS_TOKEN,
    FAKE_ACCOUNT_ID,
    FAKE_ACCOUNT_UID,
    FAKE_DOMAIN,
    FAKE_NICKNAME,
    FAKE_REFRESH_TOKEN,
    MODEL_FAST_ID,
    MODEL_FAST_NAME,
    MODEL_FREE_ID,
    MODEL_FREE_NAME,
    MODEL_PRO_ID,
    MODEL_PRO_NAME,
    REFRESH_ERROR_MARKER,
    MockWorkBuddyServer,
    write_fake_vault,
)
from mock_workbuddy_oauth import (  # noqa: E402
    OAUTH_ACCESS_TOKEN,
    OAUTH_REFRESH_TOKEN,
    MockWorkBuddyOAuthServer,
    oauth_profile,
    oauth_token_success,
    status_action,
)
import app.ui.about_view as about_view_module  # noqa: E402
import app.ui.home_view as home_view_module  # noqa: E402
import app.ui.oauth_dialog as oauth_dialog_module  # noqa: E402
import app.ui.main_window as main_window_module  # noqa: E402
import app.ui.settings_view as settings_view_module  # noqa: E402

MainWindow = main_window_module.MainWindow

MODEL_PATH = ROOT / ".test-assets" / "vosk-model-small-cn-0.22"
WAV_PHOTOSYNTHESIS = ROOT / ".test-assets" / "question_photosynthesis.wav"
REAL_ROOT = Path("D:/TeacherAgent")
LOCALAPPDATA_POINTER = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "TeacherHelper" / "storage_path.txt"
)

LLM_SECRET = "sk-acceptance-llm-7f3a91"
SEARCH_SECRET = "tvly-acceptance-search-5b2c8d"
WRONG_KEY = "sk-wrong-acceptance-key-000"
EXPORT_PASSPHRASE = "Photo-Pass-2026"
MOCK_MODEL = "mock-model"

app = QApplication.instance() or QApplication(sys.argv[:1])


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def pump(ms: int) -> None:
    end = time.monotonic() + ms / 1000.0
    while True:
        app.processEvents()
        if time.monotonic() >= end:
            break
        time.sleep(0.01)


def wait_until(predicate, timeout_s: float, desc: str = "", interval: float = 0.02):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(interval)
    app.processEvents()
    if predicate():
        return True
    raise AssertionError(f"等待超时（{timeout_s}s）：{desc}")


def read_wav_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    assert channels == 1 and width == 2 and rate == 16000, (
        f"WAV 必须是 16kHz 单声道 16bit：{path} ({rate}Hz, {channels}ch, {width * 8}bit)"
    )
    return frames


def anchors_from_html(raw: str) -> list[str]:
    return [html.unescape(item) for item in re.findall(r'href="([^"]+)"', raw)]


def new_session(run_dir: Path, name: str):
    base = run_dir / name
    paths = StoragePaths.from_root(base / "TeacherAgent")
    paths.ensure()
    manager = ConfigManager(paths)
    manager.load()
    app_dir = base / "appdir"
    app_dir.mkdir(parents=True, exist_ok=True)
    return manager, paths, app_dir


def configure(
    manager: ConfigManager,
    base_url: str,
    *,
    provider: str = "searxng",
    llm_key: str = LLM_SECRET,
    search_key: str = SEARCH_SECRET,
    search_base_url: str | None = None,
    asr_mode: str = "offline",
    offline_path: Path | None = None,
    first_timeout: float = 8.0,
    total_timeout: float = 40.0,
    max_results: int = 4,
    search_timeout: float = 2.0,
    max_tokens: int = 256,
    temperature: float = 0.2,
    font_scale: float = 1.0,
    silence_seconds: float = 0.6,
    max_record_seconds: float = 8.0,
    workbuddy_provider: str = "openai",
    workbuddy_vault_dir: str | Path | None = None,
    workbuddy_region: str = "cn",
    workbuddy_account_id: str = "",
    workbuddy_model: str = "",
) -> None:
    cfg = manager.config
    cfg.llm.base_url = str(base_url)
    cfg.llm.model = MOCK_MODEL
    cfg.llm.temperature = float(temperature)
    cfg.llm.max_tokens = int(max_tokens)
    cfg.llm.first_token_timeout = float(first_timeout)
    cfg.llm.total_timeout = float(total_timeout)
    cfg.search.provider = provider
    cfg.search.base_url = (
        str(search_base_url if search_base_url is not None else base_url)
        if provider in ("searxng", "tavily", "bocha", "wikipedia")
        else ""
    )
    cfg.search.timeout = float(search_timeout)
    cfg.search.max_results = int(max_results)
    cfg.asr.mode = asr_mode
    cfg.asr.offline_model_path = str(offline_path or MODEL_PATH)
    cfg.asr.online_base_url = str(base_url)
    cfg.asr.online_model = "mock-whisper"
    cfg.asr.silence_seconds = float(silence_seconds)
    cfg.asr.max_record_seconds = float(max_record_seconds)
    cfg.asr.recognize_timeout = 5.0
    cfg.ui.font_scale = float(font_scale)
    wb = cfg.workbuddy
    wb.provider = str(workbuddy_provider)
    wb.region = str(workbuddy_region)
    wb.vault_dir = str(
        workbuddy_vault_dir
        if workbuddy_vault_dir is not None
        else (manager.config_path.parent / "__no_workbuddy_vault__")
    )
    wb.account_id = str(workbuddy_account_id or "")
    wb.model = str(workbuddy_model or "")
    wb.reasoning_effort = ""
    manager.save(cfg)
    manager.set_llm_api_key(llm_key or "")
    manager.set_search_api_key(search_key or "")
    manager.set_asr_online_api_key("")
    manager.save()
    # sanitize() 会钳制时限；验收需要在几秒内模拟 40s 行为，故在运行时覆盖。
    manager.config.llm.first_token_timeout = float(first_timeout)
    manager.config.llm.total_timeout = float(total_timeout)
    manager.config.search.timeout = float(search_timeout)


@contextmanager
def mock_server(**kwargs):
    srv = MockOpenAIServer(**kwargs)
    try:
        yield srv
    finally:
        try:
            srv.stop()
        except Exception:
            pass


def _window_has_live_workers(win) -> bool:
    try:
        return bool(win.home_view.has_live_workers()) or bool(
            win.about_view.has_live_workers()
        )
    except Exception:
        return False


@contextmanager
def open_window(manager, paths, app_dir):
    app_dir = Path(app_dir)
    app_dir.mkdir(parents=True, exist_ok=True)
    win = MainWindow(manager, paths, app_dir=app_dir)
    win.resize(1440, 900)
    win.show()
    pump(40)
    try:
        yield win
    finally:
        try:
            if win.is_class_mode():
                win.exit_class_mode()
        except Exception:
            pass
        try:
            win.close()
        except Exception:
            pass
        try:
            wait_until(lambda: not _window_has_live_workers(win), 4.0)
        except Exception:
            pass
        for attr in ("home_view", "about_view"):
            view = getattr(win, attr, None)
            if view is not None:
                try:
                    view.shutdown(0.8)
                except Exception:
                    pass
        try:
            win.deleteLater()
        except Exception:
            pass
        pump(50)


def wait_request_done(home, expected: str = "ready", timeout_s: float = 10.0) -> None:
    wait_until(
        lambda: (not home._request_active) and home._request_state == expected,
        timeout_s,
        desc=(
            f"请求状态 -> {expected}（当前 {home._request_state}，"
            f"status={home.statusLabel.text()!r}，active={home._request_active}）"
        ),
    )


def trace_request(home, timeout_s: float) -> dict:
    t0 = time.monotonic()
    state_log: list[tuple[str, float]] = []
    length_log: list[tuple[float, int]] = []
    first_generating = None
    deadline = t0 + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        state = home._request_state
        now = round(time.monotonic() - t0, 3)
        if not state_log or state_log[-1][0] != state:
            state_log.append((state, now))
        text = getattr(home, "_current_text", "") or ""
        if not length_log or length_log[-1][1] != len(text):
            length_log.append((now, len(text)))
        if state == "generating" and first_generating is None:
            first_generating = now
        if (not home._request_active) and state in ("ready", "error", "timed_out", "stopped"):
            break
        time.sleep(0.02)
    app.processEvents()
    return {
        "elapsed_s": round(time.monotonic() - t0, 3),
        "first_generating_s": first_generating,
        "state_log": state_log,
        "length_log": length_log,
        "final_state": home._request_state,
        "active": home._request_active,
    }


@contextmanager
def fake_settings_dialogs(
    *,
    save_path: str = "",
    open_path: str = "",
    question_result=None,
    inputs=(),
):
    calls: list[tuple] = []
    input_calls: list[dict] = []
    pending = deque(inputs)

    class FakeFileDialog:
        @staticmethod
        def getSaveFileName(*args, **kwargs):
            return str(save_path), "JSON 配置 (*.json)"

        @staticmethod
        def getOpenFileName(*args, **kwargs):
            return str(open_path), "JSON 配置 (*.json)"

        @staticmethod
        def getExistingDirectory(*args, **kwargs):
            return ""

    class FakeInputDialog:
        @staticmethod
        def getText(parent, title="", label="", echo=None, text="", *args, **kwargs):
            input_calls.append({"title": title, "label": label, "echo": echo})
            if pending:
                return pending.popleft()
            return "", False

    class FakeMessageBox:
        StandardButton = QMessageBox.StandardButton

        @classmethod
        def question(cls, *args, **kwargs):
            calls.append(("question", args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else ""))
            if question_result is not None:
                return question_result
            return cls.StandardButton.Yes

        @classmethod
        def information(cls, *args, **kwargs):
            calls.append(("information", args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else ""))
            return cls.StandardButton.Ok

        @classmethod
        def warning(cls, *args, **kwargs):
            calls.append(("warning", args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else ""))
            return cls.StandardButton.Ok

        @classmethod
        def critical(cls, *args, **kwargs):
            calls.append(("critical", args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else ""))
            return cls.StandardButton.Ok

    with mock.patch.object(settings_view_module, "QFileDialog", FakeFileDialog), mock.patch.object(
        settings_view_module, "QInputDialog", FakeInputDialog
    ), mock.patch.object(settings_view_module, "QMessageBox", FakeMessageBox):
        yield SimpleNamespace(
            calls=calls,
            input_calls=input_calls,
            files=FakeFileDialog,
            inputs=FakeInputDialog,
        )


def send_and_wait(home, text: str, expected: str = "ready", timeout_s: float = 10.0):
    home.questionEdit.setPlainText(text)
    home.sendButton.click()
    wait_request_done(home, expected, timeout_s)
    wait_until(lambda: not home.has_live_workers(), timeout_s, desc="后台 worker 收尾")


def fake_link_recorder():
    opened: list[str] = []

    def _open(url, *args, **kwargs):
        opened.append(str(url))
        return True

    return opened, _open


@contextmanager
def wb_mock_bases(url: str):
    with mock.patch.object(workbuddy_module, "CN_CHAT_BASE", url), mock.patch.object(
        workbuddy_module, "CN_BILLING_BASE", url
    ), mock.patch.object(workbuddy_module, "GLOBAL_BASE", url):
        yield


def _wait_wb_idle(home, timeout_s: float = 8.0, desc: str = "WorkBuddy 刷新收尾") -> None:
    wait_until(
        lambda: not getattr(home, "_catalog_loading", False)
        and not getattr(home, "_credits_loading", False)
        and not home.has_live_workers(),
        timeout_s,
        desc=(
            f"{desc}（catalog_loading={getattr(home, '_catalog_loading', None)}，"
            f"credits_loading={getattr(home, '_credits_loading', None)}，"
            f"live_workers={home.has_live_workers()}）"
        ),
    )


def _assert_wb_read_only_requests(requests: list[dict]) -> None:
    allowed = {
        "/v3/config",
        "/v2/enterprises/personal/models",
        "/v2/billing/meter/get-user-resource",
        "/v2/chat/completions",
    }
    assert requests, "mock WorkBuddy 未收到任何请求"
    unexpected = [str(item.get("path")) for item in requests if item.get("path") not in allowed]
    assert not unexpected, f"出现未预期的 WorkBuddy 端点请求：{unexpected}"
    forbidden = ("refresh", "checkin", "checkout", "claim", "recharge", "signin", "pay")
    for item in requests:
        path = str(item.get("path") or "").lower()
        assert not any(word in path for word in forbidden), (
            f"检测到 WorkBuddy 写请求：{item.get('method')} {path}"
        )
        if item.get("path") in ("/v3/config", "/v2/enterprises/personal/models"):
            assert item.get("method") == "GET", item
        if item.get("path") in ("/v2/billing/meter/get-user-resource", "/v2/chat/completions"):
            assert item.get("method") == "POST", item
    for item in requests:
        if item.get("path") == "/v2/billing/meter/get-user-resource":
            assert str((item.get("body") or {}).get("ProductCode")) == "p_tcaca", item.get("body")


def make_minimal_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{html.escape(text)}</w:t></w:r></w:p>'
        for text in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)


# ---------------------------------------------------------------------------
# 验收安全护栏：绝不读取真实 D:/dsh/workbuddy-vault
# ---------------------------------------------------------------------------

REAL_WORKBUDDY_VAULT = Path("D:/dsh/workbuddy-vault")
_VAULT_GUARD_INSTALLED = False


def _is_forbidden_workbuddy_vault(raw) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    normalized = text.replace("\\", "/").rstrip("/").lower()
    if normalized == "d:/dsh/workbuddy-vault" or normalized.startswith("d:/dsh/workbuddy-vault/"):
        return True
    try:
        candidate = Path(text).expanduser().resolve()
        real = REAL_WORKBUDDY_VAULT.resolve()
        return candidate == real or real in candidate.parents
    except Exception:
        return False


def _install_real_vault_guard() -> None:
    """默认配置的 vault_dir 指向真实目录；旧用例 4 的默认配置窗口不能读它。"""
    global _VAULT_GUARD_INSTALLED
    if _VAULT_GUARD_INSTALLED:
        return
    orig_list = workbuddy_module.list_accounts
    orig_import_vault = workbuddy_module.import_vault_accounts
    orig_import_file = workbuddy_module.import_account_file
    orig_scan = workbuddy_module._scan_vault_accounts

    def guarded_list(storage_root, vault_dir="", *, auto_import=True):
        if _is_forbidden_workbuddy_vault(vault_dir):
            return orig_list(storage_root, "", auto_import=False)
        return orig_list(storage_root, vault_dir, auto_import=auto_import)

    def guarded_import_vault(storage_root, vault_dir):
        if _is_forbidden_workbuddy_vault(vault_dir):
            return 0
        return orig_import_vault(storage_root, vault_dir)

    def guarded_import_file(storage_root, file_path):
        if _is_forbidden_workbuddy_vault(file_path):
            raise RuntimeError("验收护栏：拒绝读取真实 WorkBuddy vault 文件")
        return orig_import_file(storage_root, file_path)

    def guarded_scan(vault_dir):
        if _is_forbidden_workbuddy_vault(vault_dir):
            return []
        return orig_scan(vault_dir)

    workbuddy_module.list_accounts = guarded_list
    workbuddy_module.import_vault_accounts = guarded_import_vault
    workbuddy_module.import_account_file = guarded_import_file
    workbuddy_module._scan_vault_accounts = guarded_scan
    _VAULT_GUARD_INSTALLED = True


_install_real_vault_guard()


# ---------------------------------------------------------------------------
# 案例 1：语音「光合作用」→ 可编辑 → 流式回答 + 可点击来源（<= 40s）
# ---------------------------------------------------------------------------


def case1(run_dir: Path) -> list[str]:
    ev: list[str] = []
    pcm = read_wav_pcm(WAV_PHOTOSYNTHESIS)
    chunks = [
        "**光合作用**是绿色植物利用光能，",
        "把二氧化碳和水合成有机物并释放氧气的过程。",
        "\\n\\n要点：\\n1. 场所：叶绿体\\n2. 条件：光照\\n3. 原料：二氧化碳和水",
    ]
    searx_results = [
        {
            "title": "光合作用 - 维基百科",
            "url": "https://zh.wikipedia.org/wiki/%E5%85%89%E5%90%88%E4%BD%9C%E7%94%A8",
            "content": "光合作用是绿色植物利用光能合成有机物的过程。",
        },
        {
            "title": "光合作用与农业生产 - 中国政府网",
            "url": "https://www.gov.cn/xinwen/2024-01/01/content_123456.htm",
            "content": "介绍光合作用在农业生产中的应用。",
            "source_name": "中国政府网",
        },
        {
            "title": "光合作用 - 百度百科",
            "url": "https://baike.baidu.com/item/%E5%85%89%E5%90%88%E4%BD%9C%E7%94%A8",
            "content": "光合作用是指绿色植物利用光能，把二氧化碳和水合成有机物并释放氧气的过程。",
        },
    ]
    with mock_server(
        mode="normal",
        chunks=chunks,
        first_token_delay=0.2,
        chunk_delay=0.12,
        searx_results=searx_results,
    ) as srv:
        manager, paths, app_dir = new_session(run_dir, "case1")
        configure(
            manager,
            srv.url,
            provider="searxng",
            search_base_url=srv.url,
            asr_mode="offline",
            offline_path=MODEL_PATH,
            first_timeout=8.0,
            total_timeout=40.0,
            max_tokens=256,
            silence_seconds=0.6,
            max_record_seconds=8.0,
        )

        class FileRecorder:
            instances: list = []
            pcm = b""

            def __init__(self, silence_seconds=1.5, max_seconds=15.0, **kwargs):
                self.silence_seconds = silence_seconds
                self.max_seconds = max_seconds
                self.elapsed = 0.0
                self.finished = False
                self.is_recording = False
                self.stop_reason = ""
                self.speech_detected = True
                self.started = False
                self.stopped = False
                self.cancelled = False
                FileRecorder.instances.append(self)

            def start(self):
                self.started = True
                self.is_recording = True

            def stop(self):
                self.stopped = True
                self.is_recording = False
                return FileRecorder.pcm

            def cancel(self):
                self.cancelled = True
                self.is_recording = False

        FileRecorder.pcm = pcm
        with mock.patch.object(home_view_module, "AudioRecorder", FileRecorder):
            with open_window(manager, paths, app_dir) as win:
                home = win.home_view
                assert home._request_active is False
                home.talkButton.click()
                wait_until(lambda: home._recording, 2.0, desc="开始录音")
                rec = FileRecorder.instances[-1]
                assert rec.started and rec.is_recording
                talk_active_text = home.talkButton.text()
                assert ("点击结束" in talk_active_text) or ("松开结束" in talk_active_text), talk_active_text
                t_talk = time.monotonic()
                pump(220)
                rec.elapsed = 0.6
                rec.finished = True
                wait_until(
                    lambda: home._recognizing
                    or (not home._recording and home.questionEdit.toPlainText().strip()),
                    3.0,
                    desc="静音/手动结束录音并进入识别",
                )
                t_recognizing = time.monotonic()
                wait_until(
                    lambda: (not home._recognizing) and home.questionEdit.toPlainText().strip(),
                    15.0,
                    desc=f"真实 Vosk 识别完成（status={home.statusLabel.text()!r}）",
                )
                asr_elapsed = time.monotonic() - t_recognizing
                recognized = home.questionEdit.toPlainText().strip()
                wait_until(lambda: home.talkButton.isEnabled(), 2.0, desc="识别后恢复语音按钮")
                assert "点击说话" in home.talkButton.text(), home.talkButton.text()
                assert "光合作用" in recognized.replace(" ", ""), recognized
                assert rec.stopped
                assert home._request_active is False, "识别完成后不得自动发送"
                assert srv.chat_request_count == 0, "识别完成后不得自动发送"
                ev.append(
                    f"真实 Vosk 识别（合成 WAV 注入 PCM）：{recognized!r}；"
                    f"识别段 {asr_elapsed:.2f}s（目标 ≤5s），未自动发送，输入框保留供编辑"
                )
                assert asr_elapsed <= 5.0, f"识别段 {asr_elapsed:.2f}s 超过 5 秒预算"

                edited = "请解释光合作用，适合初中课堂。"
                home.questionEdit.setPlainText(edited)
                assert home.questionEdit.toPlainText() == edited
                home.sendButton.click()
                assert home._request_active
                trace = trace_request(home, 45.0)
                assert trace["final_state"] == "ready", (
                    f"最终状态 {trace['final_state']}，status={home.statusLabel.text()!r}"
                )
                total_llm = trace["elapsed_s"]
                assert total_llm <= 40.0, f"LLM 阶段 {total_llm:.2f}s 超过 40 秒硬预算"
                assert trace["first_generating_s"] is not None, "未观察到「正在生成」状态"
                assert trace["first_generating_s"] <= 8.0, (
                    f"首 token 观察点 {trace['first_generating_s']}s 超过 8 秒"
                )
                positive_lengths = [entry for entry in trace["length_log"] if entry[1] > 0]
                assert len(positive_lengths) >= 2, f"未观察到分段流式输出：{trace['length_log']}"

                wait_until(
                    lambda: home._sources_state == "done" and not home.has_live_workers(),
                    6.0,
                    desc=f"来源检索完成（state={home._sources_state}）",
                )
                plain = home.answerBrowser.toPlainText()
                assert "光合作用" in plain and "叶绿体" in plain and "**" not in plain
                assert home.statusLabel.text().startswith("就绪")
                assert re.search(r"真实耗时\s+\d+\.\d+s", home.elapsedLabel.text())
                assert home.continueBar.isHidden() and home.errorBar.isHidden()

                sources = list(home._sources)
                assert len(sources) == 3, [s.title for s in sources]
                assert [s.source_name for s in sources] == ["百度百科", "维基百科", "www.gov.cn"], [
                    s.source_name for s in sources
                ]
                assert all(s.verified and not s.is_search_entry for s in sources)
                assert all(s.snippet for s in sources)
                assert "未核实" not in home._source_notice
                assert home.sourcesStatusLabel.text() == "3 条"
                hrefs = anchors_from_html(home.answerBrowser.toHtml())
                assert hrefs == [s.url for s in sources], hrefs
                source_text = home.answerBrowser.toPlainText()
                assert "参考资料" in source_text and "3 条" in source_text
                for item in sources:
                    assert item.title in source_text
                    assert item.source_name in source_text

                opened, _open = fake_link_recorder()
                with mock.patch.object(home_view_module.webbrowser, "open", side_effect=_open):
                    home.answerBrowser.anchorClicked.emit(QUrl(sources[0].url))
                    pump(40)
                    home.answerBrowser.anchorClicked.emit(QUrl("file:///C:/Windows/win.ini"))
                    home.answerBrowser.anchorClicked.emit(QUrl("javascript:alert(1)"))
                    pump(40)
                assert [unquote(x) for x in opened] == [unquote(sources[0].url)], opened

                req = srv.chat_requests[-1]
                assert req["headers"].get("authorization") == f"Bearer {LLM_SECRET}"
                assert req["body"]["model"] == MOCK_MODEL
                assert req["body"].get("max_tokens") == 256
                messages = req["body"]["messages"]
                assert messages[0]["role"] == "system" and "课堂" in messages[0]["content"]
                assert messages[-1] == {"role": "user", "content": edited}

                ev.append(
                    "请求轨迹："
                    + " → ".join(f"{state}@{t}s" for state, t in trace["state_log"])
                )
                ev.append(
                    f"流式输出采样：{len(positive_lengths)} 个非零长度点，"
                    f"长度序列 {[n for _, n in trace['length_log']][:8]}"
                )
                ev.append(
                    f"首 token 观察点 {trace['first_generating_s']}s（≤8s）；"
                    f"LLM 阶段 {total_llm:.2f}s；识别+LLM 合计 {asr_elapsed + total_llm:.2f}s（≤40s）；"
                    f"状态栏「{home.statusLabel.text()}」，耗时标签「{home.elapsedLabel.text()}」"
                )
                ev.append(
                    "参考资料 3 条（排序：百度百科→维基百科→www.gov.cn（searx 结果未带来源名时取宿主名），均 verified=True，均有摘要）："
                    + "；".join(f"{s.title} <{s.url}>" for s in sources)
                )
                ev.append(
                    "点击来源 #1 调用系统浏览器打开 "
                    f"{opened[0]}；file:// 与 javascript: 被拒绝"
                )
                ev.append(
                    f"请求：model={req['body']['model']}，max_tokens={req['body'].get('max_tokens')}，"
                    f"系统提示词含课堂要求，最后一条 user 为编辑后的文本；Authorization 使用本地加密 Key"
                )
    return ev


# ---------------------------------------------------------------------------
# 案例 2：拔掉麦克风 → 明确降级提示 → 纯键盘完成同样流程
# ---------------------------------------------------------------------------


def case2(run_dir: Path) -> list[str]:
    ev: list[str] = []
    with mock_server(mode="normal", chunks=["牛顿第二定律：", "物体的加速度与合外力成正比，与质量成反比。"], first_token_delay=0.05) as srv:
        srv.searx_results = [
            {
                "title": "牛顿第二定律 - 百度百科",
                "url": "https://baike.baidu.com/item/%E7%89%9B%E9%A1%BF%E7%AC%AC%E4%BA%8C%E5%AE%9A%E5%BE%8B",
                "content": "牛顿第二定律说明加速度与合外力、质量的关系。",
            }
        ]
        manager, paths, app_dir = new_session(run_dir, "case2")
        configure(
            manager,
            srv.url,
            provider="searxng",
            search_base_url=srv.url,
            asr_mode="offline",
            offline_path=MODEL_PATH,
            first_timeout=8.0,
            total_timeout=40.0,
        )

        class MissingMicrophone:
            def __init__(self, *args, **kwargs):
                raise OSError("模拟：麦克风已拔出（PortAudio 设备不可用）")

        with mock.patch("sounddevice.RawInputStream", MissingMicrophone):
            with open_window(manager, paths, app_dir) as win:
                home = win.home_view
                home.talkButton.click()
                wait_until(
                    lambda: home.statusLabel.text().startswith("无法开始录音："),
                    3.0,
                    desc="录音失败提示",
                )
                status = home.statusLabel.text()
                hint = home.talkHintLabel.text()
                assert "麦克风" in status
                assert "已降级为键盘输入" in hint
                assert home._recording is False and home._recognizing is False
                assert home.questionEdit.isEnabled()
                assert home.talkButton.isEnabled()
                assert home._request_active is False and srv.chat_request_count == 0
                ev.append(f"拔麦（RawInputStream 抛错）后状态栏：{status}")
                ev.append(f"降级提示：{hint}；输入框可用、未崩溃、未自动发送")

                question = "牛顿第二定律是什么？"
                send_and_wait(home, question, "ready", 10.0)
                wait_until(
                    lambda: home._sources_state == "done" and not home.has_live_workers(),
                    6.0,
                    desc="降级后来源检索完成",
                )
                plain = home.answerBrowser.toPlainText()
                assert "牛顿第二定律" in plain and "加速度" in plain and "合外力" in plain
                assert home.statusLabel.text().startswith("就绪")
                assert srv.chat_request_count == 1
                assert srv.chat_requests[-1]["body"]["messages"][-1] == {
                    "role": "user",
                    "content": question,
                }
                assert len(home._sources) == 1 and home._sources[0].verified
                assert home.sourcesStatusLabel.text() == "1 条"
                assert "参考资料" in plain and home._sources[0].title in plain
                ev.append(
                    f"纯键盘提问「{question}」→ 流式回答「{plain.strip()[:60]}…」，"
                    f"来源 1 条（{home._sources[0].source_name}，已验证），未崩溃"
                )
    return ev


# ---------------------------------------------------------------------------
# 案例 3：错误 Key / 断网 / 无响应超时 / 部分超时 → 明确提示、不闪退、可恢复
# ---------------------------------------------------------------------------


def case3(run_dir: Path) -> list[str]:
    ev: list[str] = []

    # 3a 错误 Key（HTTP 401）
    with mock_server(mode="401") as srv:
        srv.error_message = "mock unauthorized"
        manager, paths, app_dir = new_session(run_dir, "case3a")
        configure(
            manager,
            srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            llm_key=WRONG_KEY,
            first_timeout=0.6,
            total_timeout=2.5,
        )
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            home.questionEdit.setPlainText("请解释光合作用")
            home.sendButton.click()
            wait_request_done(home, "error", 8.0)
            assert win.isVisible()
            assert not home.errorBar.isHidden()
            banner = home.errorBar.message_text()
            assert "API Key 无效或已过期" in banner and "已重试 0 次" in banner, banner
            assert home.statusLabel.text() == "错误"
            assert home.errorBar.button("retry").isVisible()
            assert home.errorBar.button("settings").isVisible()
            assert srv.chat_request_count == 1
            assert srv.chat_requests[-1]["headers"].get("authorization") == f"Bearer {WRONG_KEY}"
            ev.append(f"错误 Key（HTTP 401）：错误条「{banner}」，状态「{home.statusLabel.text()}」，"
                      "显示「打开设置」「重试」按钮，窗口存活")

            srv.mode = "normal"
            srv.chunks = ["重试成功：光合作用把光能转化为化学能。"]
            srv.first_token_delay = 0.05
            home.errorBar.button("retry").click()
            wait_request_done(home, "ready", 8.0)
            wait_until(lambda: not home.has_live_workers(), 5.0, desc="重试后 worker 收尾")
            assert srv.chat_request_count == 2
            assert home.errorBar.isHidden()
            assert "重试成功" in home.answerBrowser.toPlainText()
            ev.append("点击「重试」并改为可用服务后恢复为 ready，错误条隐藏，未重复用户气泡")

    # 3b 断网（指向已关闭的本地端口）
    closed = MockOpenAIServer(mode="normal")
    closed_url = closed.url
    closed.stop()
    manager, paths, app_dir = new_session(run_dir, "case3b")
    configure(
        manager,
        closed_url,
        provider="none",
        search_key="",
        asr_mode="disabled",
        llm_key=LLM_SECRET,
        first_timeout=0.8,
        total_timeout=3.0,
    )
    with open_window(manager, paths, app_dir) as win:
        home = win.home_view
        home.questionEdit.setPlainText("请解释光合作用")
        t0 = time.monotonic()
        home.sendButton.click()
        wait_request_done(home, "error", 12.0)
        elapsed = time.monotonic() - t0
        assert win.isVisible()
        assert not home.errorBar.isHidden()
        banner = home.errorBar.message_text()
        # Windows 上连接被拒绝的 SYN 重试可能晚于首 token 时限，此时给出的是首 token 超时可读提示。
        assert ("无法连接模型服务" in banner or "等待模型首个内容超时" in banner), banner
        assert "请检查" in banner and "已重试 1 次" in banner, banner
        assert home.statusLabel.text() == "错误"
        assert home.errorBar.button("retry").isVisible()
        assert home.errorBar.button("settings").isHidden()
        assert home.continueBar.isHidden()
        assert home._display[-1]["role"] == "assistant" and home._display[-1]["text"] == "", home._display
        ev.append(f"断网（{closed_url} 已关闭）：{elapsed:.2f}s 后错误条「{banner}」，"
                  "状态「错误」，重试按钮可见，窗口存活")

    # 3b2 断网（DNS 解析失败，确定性触发连接错误路径）
    manager, paths, app_dir = new_session(run_dir, "case3b2")
    configure(
        manager,
        "http://llm.invalid.acceptance:8080/v1",
        provider="none",
        search_key="",
        asr_mode="disabled",
        llm_key=LLM_SECRET,
        first_timeout=1.0,
        total_timeout=3.0,
    )
    with mock.patch.object(
        llm_module.socket,
        "getaddrinfo",
        side_effect=socket.gaierror(socket.EAI_NONAME, "mock dns failure"),
    ):
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            home.questionEdit.setPlainText("请解释光合作用")
            t0 = time.monotonic()
            home.sendButton.click()
            wait_request_done(home, "error", 8.0)
            elapsed = time.monotonic() - t0
            banner = home.errorBar.message_text()
            assert win.isVisible()
            assert not home.errorBar.isHidden()
            assert "无法解析模型服务地址" in banner, banner
            assert "请检查 Base URL 或网络连接" in banner, banner
            assert "已重试 1 次" in banner, banner
            assert home.statusLabel.text() == "错误"
            assert home.errorBar.button("retry").isVisible()
            assert home.errorBar.button("settings").isHidden()
            assert home._display[-1]["role"] == "assistant" and home._display[-1]["text"] == "", home._display
            ev.append(f"断网（DNS 解析失败）：{elapsed:.2f}s 后错误条「{banner}」，自动重试 1 次，"
                      "状态「错误」，重试按钮可见，窗口存活")

    # 3c 完全无响应（stall）→ 首 token 超时自动重试 1 次 → 可读错误 + 重试恢复
    with mock_server(mode="stall") as srv:
        srv.stall_seconds = 6.0
        srv.first_token_delay = 0.05
        manager, paths, app_dir = new_session(run_dir, "case3c")
        configure(
            manager,
            srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=1.0,
            total_timeout=2.5,
        )
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            home.questionEdit.setPlainText("请解释光合作用")
            t0 = time.monotonic()
            home.sendButton.click()
            wait_request_done(home, "error", 12.0)
            elapsed = time.monotonic() - t0
            banner = home.errorBar.message_text()
            assert win.isVisible()
            assert not home.errorBar.isHidden()
            assert "等待模型首个内容超时" in banner, banner
            assert "已重试 1 次" in banner, banner
            assert "请检查网络或稍后重试" in banner
            assert home.statusLabel.text() == "错误"
            assert home.errorBar.button("retry").isVisible()
            assert srv.chat_request_count == 2, srv.chat_request_count
            assert home._display[-1]["role"] == "assistant" and home._display[-1]["text"] == "", home._display
            ev.append(f"无响应（stall）：{elapsed:.2f}s 内自动重试 1 次（服务端收到 2 次请求），"
                      f"错误条「{banner}」，无假进度条，界面可操作")

            srv.mode = "normal"
            srv.chunks = ["超时后重试成功：光合作用需要光能。"]
            srv.stall_seconds = 0.05
            srv.first_token_delay = 0.05
            home.errorBar.button("retry").click()
            wait_request_done(home, "ready", 8.0)
            wait_until(lambda: not home.has_live_workers(), 5.0, desc="重试成功收尾")
            assert "超时后重试成功" in home.answerBrowser.toPlainText()
            assert srv.chat_request_count == 3
            assert home.errorBar.isHidden()
            ev.append("点击「重试」后恢复正常流式回答（第 3 次请求），错误条隐藏")

    # 3d 已输出部分内容后超时 → 保留部分回答、提示已超时、可点击「继续」
    with mock_server(mode="partial-then-stall") as srv:
        srv.chunks = ["部分回答：光合作用需要光能。"]
        srv.stall_seconds = 6.0
        srv.first_token_delay = 0.05
        manager, paths, app_dir = new_session(run_dir, "case3d")
        configure(
            manager,
            srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=0.5,
            total_timeout=2.0,
        )
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            home.questionEdit.setPlainText("请解释光合作用")
            t0 = time.monotonic()
            home.sendButton.click()
            wait_request_done(home, "timed_out", 10.0)
            elapsed = time.monotonic() - t0
            partial = home._display[-1]["text"]
            assert partial == "部分回答：光合作用需要光能。", partial
            assert partial in home.answerBrowser.toPlainText()
            assert not home.continueBar.isHidden()
            assert home.continueBar.message_text() == "已超时，以上为部分回答"
            assert home.continueBar.button("continue").isVisible()
            assert home.statusLabel.text().startswith("已超时"), home.statusLabel.text()
            assert home.errorBar.isHidden()
            assert win.isVisible()
            assert home._request_state == "timed_out"
            ev.append(f"部分输出后超时（运行时总时限 2.0s 模拟 40s）：{elapsed:.2f}s 时保留 "
                      f"「{partial}」，继续条「{home.continueBar.message_text()}」，"
                      f"状态栏「{home.statusLabel.text()}」")

            srv.mode = "normal"
            srv.chunks = ["\\n补充：光合作用释放氧气。"]
            srv.stall_seconds = 0.05
            srv.chunk_delay = 0.0
            home.continueBar.button("continue").click()
            wait_request_done(home, "ready", 8.0)
            wait_until(lambda: not home.has_live_workers(), 5.0, desc="继续生成收尾")
            plain = home.answerBrowser.toPlainText()
            assert "部分回答：光合作用需要光能。" in plain
            assert "补充：光合作用释放氧气。" in plain
            assert home.continueBar.isHidden() and home.errorBar.isHidden()
            assert srv.chat_request_count == 2
            messages = srv.chat_requests[-1]["body"]["messages"]
            assert messages[-2]["role"] == "assistant" and messages[-2]["content"] == partial
            assert messages[-1]["role"] == "user"
            ev.append("点击「继续」：新请求携带部分回答作为 assistant 上下文，"
                      "前后两段均保留在回答区，继续条隐藏，状态回到 ready")
    return ev


# ---------------------------------------------------------------------------
# 案例 4：模拟重启还原 → 自动发现 / 导入加密配置 → 1 分钟内恢复并可用
# ---------------------------------------------------------------------------


def case4(run_dir: Path) -> list[str]:
    ev: list[str] = []
    if REAL_ROOT.exists():
        raise AssertionError(
            f"{REAL_ROOT} 已存在，脚本不会覆盖用户数据；请先备份并移走后重新运行。"
        )
    case_dir = run_dir / "case4"
    case_dir.mkdir(parents=True, exist_ok=True)
    backup = case_dir / "teacher-export.json"
    srv = MockOpenAIServer(
        mode="normal",
        chunks=["导入配置后正常回答：", "光合作用利用光能合成有机物。"],
        first_token_delay=0.05,
        chunk_delay=0.03,
    )
    we_created_real = False
    try:
        # 1) 应用首次启动：默认落到 D:\TeacherAgent，配置并导出加密备份
        appdir1 = case_dir / "appdir1"
        appdir1.mkdir()
        paths1 = bootstrap_storage(appdir1, env={})
        assert paths1.root.resolve() == REAL_ROOT.resolve(), paths1.root
        we_created_real = True
        manager1 = ConfigManager(paths1)
        manager1.load()
        configure(
            manager1,
            srv.url,
            provider="none",
            search_key=SEARCH_SECRET,
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            max_tokens=128,
            font_scale=1.1,
        )
        assert paths1.config_file.resolve().is_relative_to(REAL_ROOT.resolve())
        assert paths1.config_file.is_file()

        with open_window(manager1, paths1, appdir1) as win1:
            win1.show_settings()
            pump(40)
            settings = win1.settings_view
            assert settings.configPathLabel.text() == str(manager1.config_path)
            with fake_settings_dialogs(
                save_path=str(backup),
                question_result=QMessageBox.StandardButton.Yes,
                inputs=[(EXPORT_PASSPHRASE, True), (EXPORT_PASSPHRASE, True)],
            ) as dlg:
                settings.exportConfigButton.click()
                pump(40)
                assert backup.is_file(), "导出文件未生成"
                assert settings.saveStatusLabel.text() == f"配置已导出：{backup}", (
                    settings.saveStatusLabel.text()
                )
                assert any(call[0] == "information" and call[1] == "导出成功" for call in dlg.calls), dlg.calls
                assert [entry["title"] for entry in dlg.input_calls] == [
                    "设置导出密码",
                    "确认导出密码",
                ], dlg.input_calls
            raw_backup = backup.read_text(encoding="utf-8")
            assert LLM_SECRET not in raw_backup and SEARCH_SECRET not in raw_backup
            assert "api_key_enc" not in raw_backup
            assert manager1.export_has_secrets(backup) is True
            raw_config = paths1.config_file.read_text(encoding="utf-8")
            assert LLM_SECRET not in raw_config and SEARCH_SECRET not in raw_config
            ev.append(
                f"首次启动默认存储根：{paths1.root}；配置文件：{paths1.config_file}（存在，不含明文 Key）"
            )
            ev.append(
                f"UI 导出加密配置：{backup.name}（{backup.stat().st_size} 字节，口令 {EXPORT_PASSPHRASE}，"
                "AES-256-GCM；备份文件不含明文 Key 与 api_key_enc 字段）"
            )

        # 2) 系统盘被还原：删除 C: 侧 appdir；D 盘数据仍在 → 自动发现并可直接使用
        shutil.rmtree(appdir1)
        assert not appdir1.exists()
        appdir_reboot = case_dir / "appdir_reboot"
        paths_rb = bootstrap_storage(appdir_reboot, env={})
        assert paths_rb.root.resolve() == REAL_ROOT.resolve(), paths_rb.root
        assert paths_rb.config_file.is_file()
        manager_rb = ConfigManager(paths_rb)
        manager_rb.load()
        assert manager_rb.get_llm_api_key() == LLM_SECRET
        assert manager_rb.get_search_api_key() == SEARCH_SECRET
        assert manager_rb.config.llm.base_url == srv.url
        assert manager_rb.config.llm.model == MOCK_MODEL
        ev.append(
            "模拟 C 盘还原（删除 appdir）后：新 appdir 启动自动发现 "
            f"{paths_rb.config_file}，无需导入；DPAPI Key 解密成功、模型配置一致"
        )

        # 3) 最坏情况：D 盘数据也丢失 → 全新配置（无 Key、默认 Base URL）
        shutil.rmtree(REAL_ROOT)
        assert not REAL_ROOT.exists()
        appdir2 = case_dir / "appdir2"
        appdir2.mkdir()
        paths2 = bootstrap_storage(appdir2, env={})
        assert paths2.root.resolve() == REAL_ROOT.resolve(), paths2.root
        manager2 = ConfigManager(paths2)
        manager2.load()
        assert manager2.get_llm_api_key() == ""
        assert manager2.get_search_api_key() == ""
        assert manager2.config.llm.base_url != srv.url
        assert paths2.config_file.is_file()
        ev.append(
            f"最坏情况（D 盘数据也清空）：新启动生成默认配置 {paths2.config_file}，"
            f"无 Key、Base URL 为默认值（{manager2.config.llm.base_url}）"
        )

        # 4) 通过设置页导入备份：先错口令（失败且不破坏现场），再正确口令
        with open_window(manager2, paths2, appdir2) as win2:
            win2.show_settings()
            pump(40)
            settings2 = win2.settings_view
            with fake_settings_dialogs(
                open_path=str(backup),
                inputs=[("wrong-pass-123", True)],
            ) as dlg:
                settings2.importConfigButton.click()
                pump(40)
                wrong_status = settings2.saveStatusLabel.text()
                assert wrong_status.startswith("导入失败："), wrong_status
                assert any(call[0] == "critical" and call[1] == "导入失败" for call in dlg.calls), dlg.calls
                assert dlg.input_calls and dlg.input_calls[0]["title"] == "导入配置"
                assert manager2.get_llm_api_key() == ""
                assert manager2.config.llm.base_url != srv.url
                assert win2.isVisible()
                ev.append(f"导入配置 UI：错误口令被拒绝 → 「{wrong_status}」，本机 Key/Base URL 保持不变")

            with fake_settings_dialogs(
                open_path=str(backup),
                inputs=[(EXPORT_PASSPHRASE, True)],
            ) as dlg:
                settings2.importConfigButton.click()
                pump(40)
                assert settings2.saveStatusLabel.text() == "已导入并生效", settings2.saveStatusLabel.text()
                assert any(call[0] == "information" and call[1] == "导入成功" for call in dlg.calls), dlg.calls
                assert settings2.configPathLabel.text() == str(manager2.config_path)
            assert manager2.get_llm_api_key() == LLM_SECRET
            assert manager2.get_search_api_key() == SEARCH_SECRET
            assert manager2.config.llm.base_url == srv.url
            assert manager2.config.llm.model == MOCK_MODEL
            assert abs(manager2.config.ui.font_scale - 1.1) < 1e-6
            raw_after = manager2.config_path.read_text(encoding="utf-8")
            assert LLM_SECRET not in raw_after and SEARCH_SECRET not in raw_after
            ev.append(
                "正确口令导入：状态「已导入并生效」，模型 Base URL/模型、字体缩放、LLM+搜索 Key 全部恢复"
                "（Key 重新经 DPAPI 加密写入本机配置，明文未落盘）"
            )

            win2.show_home()
            pump(40)
            home = win2.home_view
            before = srv.chat_request_count
            send_and_wait(home, "光合作用是什么？", "ready", 10.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                6.0,
                desc="导入后发送流程收尾",
            )
            plain = home.answerBrowser.toPlainText()
            assert "导入配置后正常回答" in plain and "光合作用利用光能合成有机物" in plain
            assert srv.chat_request_count == before + 1
            last_req = srv.chat_requests[-1]
            assert last_req["headers"].get("authorization") == f"Bearer {LLM_SECRET}"
            assert len(home._sources) == 1 and home._sources[0].verified is False
            assert home._sources[0].is_search_entry is True
            assert home._sources[0].url == baike_search_url("光合作用")
            expected_entry = baike_search_url("光合作用")
            assert anchors_from_html(home.answerBrowser.toHtml()) == [expected_entry]
            assert "未核实" in plain and "搜索入口" in plain and "百度百科" in plain
            ev.append(
                f"C 盘再次被还原后的新会话经 UI 导入配置→直接提问：流式回答「{plain.strip()[:48]}…」；"
                "请求使用导入的 LLM Key（Authorization 正确）；provider=none 显示未核实百科入口"
            )
    finally:
        try:
            srv.stop()
        except Exception:
            pass
        if we_created_real:
            for _ in range(15):
                if not REAL_ROOT.exists():
                    break
                try:
                    shutil.rmtree(REAL_ROOT)
                    break
                except OSError:
                    pump(120)
            if REAL_ROOT.exists():
                # 清理失败必须显式报告，避免残留误导后续验收
                try:
                    shutil.rmtree(REAL_ROOT)
                except Exception as exc:  # noqa: BLE001
                    ev.append(f"警告：{REAL_ROOT} 清理失败：{exc}")
    assert not REAL_ROOT.exists(), f"{REAL_ROOT} 未被清理"
    assert not LOCALAPPDATA_POINTER.exists(), f"验收不应写入指针：{LOCALAPPDATA_POINTER}"
    # 日志文件随 D:\TeacherAgent 被清理，重新指向验收目录，避免后续用例产生 logging 噪声
    setup_logging(run_dir / "case4" / "post-cleanup-logs")
    ev.append(
        f"清理完成：{REAL_ROOT} 已删除；%LOCALAPPDATA%/TeacherHelper/storage_path.txt 未被创建"
    )
    return ev


# ---------------------------------------------------------------------------
# 案例 5：无搜索 API / 搜索失败 → 仅 1 条标注「未核实」的百度百科搜索入口
# ---------------------------------------------------------------------------


def _assert_single_unverified_entry(home, keyword: str, label: str) -> tuple[list[str], str]:
    sources = list(home._sources)
    assert len(sources) == 1, f"{label}: 来源条数 {len(sources)}：{[s.url for s in sources]}"
    item = sources[0]
    expected_url = baike_search_url(keyword)
    assert item.url == expected_url, f"{label}: {item.url} != {expected_url}"
    assert item.verified is False and item.is_search_entry is True
    assert item.source_name == "百度百科"
    assert "未核实" in item.snippet and "搜索入口" in item.snippet
    assert "未核实" in item.title or "搜索入口" in item.title
    assert "未核实" in home._source_notice, home._source_notice
    hrefs = anchors_from_html(home.answerBrowser.toHtml())
    assert hrefs == [expected_url], f"{label}: 页面链接 {hrefs}"
    plain = home.answerBrowser.toPlainText()
    assert "未核实" in plain and "搜索入口" in plain and "百度百科" in plain
    opened, _open = fake_link_recorder()
    with mock.patch.object(home_view_module.webbrowser, "open", side_effect=_open):
        home.answerBrowser.anchorClicked.emit(QUrl(item.url))
        pump(30)
    assert [unquote(x) for x in opened] == [unquote(expected_url)], (
        f"{label}: 点击未调用系统浏览器 {opened}"
    )
    return hrefs, home._source_notice


def case5(run_dir: Path) -> list[str]:
    ev: list[str] = []

    # 5a provider = none（未配置任何联网搜索 API）
    with mock_server(mode="normal", chunks=["光合作用是绿色植物利用光能合成有机物的过程。"], first_token_delay=0.05) as srv:
        manager, paths, app_dir = new_session(run_dir, "case5a")
        configure(
            manager,
            srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
        )
        assert manager.config.search.provider == "none"
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            send_and_wait(home, "光合作用是什么？", "ready", 10.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                6.0,
                desc="provider=none 来源回退",
            )
            hrefs, notice = _assert_single_unverified_entry(home, "光合作用", "provider=none")
            assert home.sourcesStatusLabel.text() == "1 条"
            ev.append(
                f"provider=none（问题「光合作用是什么？」）：参考区仅 1 条链接 {hrefs[0]}，"
                "verified=False、is_search_entry=True，标记「未核实」/「搜索入口」；"
                f"提示「{notice}」；点击调用系统浏览器"
            )

    # 5b provider = searxng 但服务不可达（端口关闭）→ 失败回退同样只给未核实入口
    closed = MockOpenAIServer(mode="normal")
    closed_url = closed.url
    closed.stop()
    with mock_server(mode="normal", chunks=["牛顿第二定律：加速度与合外力成正比。"], first_token_delay=0.05) as srv:
        manager, paths, app_dir = new_session(run_dir, "case5b")
        configure(
            manager,
            srv.url,
            provider="searxng",
            search_base_url=closed_url,
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            search_timeout=0.6,
        )
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            send_and_wait(home, "牛顿第二定律是什么？", "ready", 10.0)
            wait_until(
                lambda: home._sources_state in ("done", "failed") and not home.has_live_workers(),
                8.0,
                desc=f"搜索失败回退完成（state={home._sources_state}）",
            )
            hrefs, notice = _assert_single_unverified_entry(home, "牛顿第二定律", "搜索服务不可达")
            assert home._sources_state == "done", home._sources_state
            assert home.sourcesStatusLabel.text() == "1 条", home.sourcesStatusLabel.text()
            assert "联网搜索不可用或没有结果" in notice and "未核实" in notice, notice
            ev.append(
                f"SearXNG 不可达（{closed_url}）：检索失败后回退，参考区 {home.sourcesStatusLabel.text()}；"
                f"仅 1 条链接 {hrefs[0]}，标记「未核实」；提示「{notice}」"
            )
    return ev


# ---------------------------------------------------------------------------
# 案例 6（补充）：关于页一键自检 + 复制
# ---------------------------------------------------------------------------


def case6(run_dir: Path) -> list[str]:
    ev: list[str] = []
    with mock_server(mode="normal", chunks=["自检示例回答。"], first_token_delay=0.05) as srv:
        manager, paths, app_dir = new_session(run_dir, "case6")
        configure(
            manager,
            srv.url,
            provider="searxng",
            search_base_url=srv.url,
            asr_mode="offline",
            offline_path=MODEL_PATH,
            first_timeout=2.0,
            total_timeout=6.0,
            search_timeout=3.0,
        )
        with open_window(manager, paths, app_dir) as win:
            win.show_about()
            pump(40)
            about = win.about_view
            assert about.diagnoseButton.isEnabled()
            about.diagnoseButton.click()
            wait_until(
                lambda: about.diagnoseButton.isEnabled()
                and "自检报告" in about.diagnoseOutput.toPlainText()
                and not about.has_live_workers(),
                25.0,
                desc="一键自检完成",
            )
            report = about.diagnoseOutput.toPlainText()
            assert "老师授课 AI 助手 自检报告" in report
            assert __version__ in report
            assert str(manager.config_path) in report
            assert str(paths.root) in report
            lines = report.splitlines()
            parsed = []
            for line in lines:
                m = re.match(r"^\[(通过|警告|失败|跳过)\] (.+?)（(\d+)ms）$", line.strip())
                if m:
                    parsed.append((m.group(2), m.group(1), int(m.group(3))))
            names = [name for name, _, _ in parsed]
            assert names == ["存储路径", "麦克风", "语音识别", "模型 API", "WorkBuddy 反代", "搜索服务"], parsed
            status_by_name = {name: status for name, status, _ in parsed}
            assert all(status != "失败" for status in status_by_name.values()), parsed
            assert status_by_name["存储路径"] == "通过", parsed
            assert status_by_name["语音识别"] == "通过", parsed
            assert status_by_name["模型 API"] == "通过", parsed
            assert status_by_name["搜索服务"] == "通过", parsed
            assert status_by_name["WorkBuddy 反代"] == "警告", parsed
            assert "模型 API 可用" in report and "首 token" in report
            assert "返回 1 条真实结果" in report
            assert "模型目录完整" in report
            assert "当前使用 OpenAI 兼容回退通道" in report
            ev.append("一键自检 6 项（顺序/状态/耗时）：" + "；".join(
                f"{name}={status}({ms}ms)" for name, status, ms in parsed
            ))
            ev.append("WorkBuddy 反代为回退通道时给出清晰警告：当前使用 OpenAI 兼容回退通道")
            for key in ("模型 API 可用", "返回 1 条真实结果", "模型目录完整"):
                for line in lines:
                    if key in line:
                        ev.append(f"自检详情：{line.strip()}")
                        break

            about.copyReportButton.click()
            pump(40)
            clip = QApplication.clipboard().text()
            assert clip.strip() == report.strip(), (
                f"剪贴板与报告不一致：clip={len(clip)} chars, report={len(report)} chars"
            )
            ev.append(f"「复制自检结果」写入剪贴板 {len(clip)} 字符，与显示报告一致")
    return ev



# ---------------------------------------------------------------------------
# 案例 7：WorkBuddy 原生完整链路（设置/provider/vault/模型/积分/SSE/诊断）
# ---------------------------------------------------------------------------


def case7(run_dir: Path) -> list[str]:
    ev: list[str] = []
    case_dir = run_dir / "case7"
    case_dir.mkdir(parents=True, exist_ok=True)
    vault = case_dir / "fake-vault"
    write_fake_vault(vault)
    with (
        MockWorkBuddyServer(credits_mode="ok", first_token_delay=0.08, chunk_delay=0.08) as srv,
        mock_server(mode="normal", chunks=["诊断用回答。"], first_token_delay=0.05) as llm_srv,
        wb_mock_bases(srv.url),
    ):
        manager, paths, app_dir = new_session(run_dir, "case7")
        configure(
            manager,
            llm_srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
        )
        assert workbuddy_module.list_accounts(paths.root, str(vault), auto_import=False) == []
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            assert home.workbuddyFallbackBadge.isVisible()
            assert home.riskBanner.isHidden()
            assert home.creditsCapsuleButton.isHidden()
            assert not home.modelCombo.isEnabled()
            assert home.modelCombo.currentText() == f"OpenAI 兼容：{MOCK_MODEL}（回退）"
            ev.append("初态默认 OpenAI 回退：fallback badge 可见、风险横幅与积分胶囊隐藏、模型下拉禁用并显示回退文案")

            win.show_settings()
            pump(80)
            settings = win.settings_view
            group = settings.findChild(QWidget, "workbuddyGroup")
            assert group is not None and group.isVisible(), "WorkBuddy 设置分组缺失或不可见"
            for attr in (
                "wbProviderCombo",
                "wbRegionCombo",
                "wbVaultDirEdit",
                "wbVaultBrowseButton",
                "wbAccountCombo",
                "wbRefreshAccountsButton",
                "wbImportVaultButton",
                "wbImportAccountJsonButton",
                "wbReasoningEffortCombo",
                "wbCreditsRefreshSpin",
                "wbCatalogRefreshSpin",
                "wbImportStatusLabel",
            ):
                assert getattr(settings, attr, None) is not None, f"缺少 WorkBuddy 设置控件 {attr}"
            risk_label = settings.findChild(QLabel, "wbRiskLabel")
            export_hint = settings.findChild(QLabel, "wbExportHintLabel")
            assert risk_label is not None and "非官方接入" in risk_label.text(), risk_label.text() if risk_label else None
            assert export_hint is not None and "WorkBuddy 账号" in export_hint.text(), export_hint.text() if export_hint else None
            assert settings.wbProviderCombo.findData("workbuddy") >= 0
            assert settings.wbRegionCombo.findData("cn") >= 0
            settings.wbProviderCombo.setCurrentIndex(settings.wbProviderCombo.findData("workbuddy"))
            settings.wbRegionCombo.setCurrentIndex(settings.wbRegionCombo.findData("cn"))
            settings.wbVaultDirEdit.setText(str(vault))
            settings.wbImportVaultButton.click()
            pump(80)
            import_status = settings.wbImportStatusLabel.text()
            assert "已导入/更新 1 个账号" in import_status, import_status
            account_index = settings.wbAccountCombo.findData(FAKE_ACCOUNT_ID)
            assert account_index > 0, [settings.wbAccountCombo.itemData(i) for i in range(settings.wbAccountCombo.count())]
            settings.wbAccountCombo.setCurrentIndex(account_index)
            settings.saveButton.click()
            pump(120)
            assert settings.saveStatusLabel.text().startswith("已保存并生效"), settings.saveStatusLabel.text()
            wb = manager.config.workbuddy
            assert wb.provider == "workbuddy" and wb.region == "cn", (wb.provider, wb.region)
            assert wb.vault_dir == str(vault), wb.vault_dir
            assert wb.account_id == FAKE_ACCOUNT_ID, wb.account_id
            ev.append(
                f"设置页 WorkBuddy 分组控件齐全（风险/导出提示可见）：导入假 vault「{import_status}」；"
                f"保存后 provider={wb.provider}、region={wb.region}、vault_dir=假 vault、account_id={wb.account_id}"
            )

            win.show_home()
            pump(80)
            wait_until(
                lambda: len(getattr(home, "_models", [])) == 3,
                10.0,
                desc=f"WorkBuddy 模型目录加载（当前 {len(getattr(home, '_models', []))}）",
            )
            _wait_wb_idle(home, 10.0, "WorkBuddy 目录与积分刷新")
            wait_until(
                lambda: "1,734.5" in home.creditsCapsuleButton.text(),
                8.0,
                desc=f"积分胶囊显示余额（当前 {home.creditsCapsuleButton.text()}）",
            )
            expected_models = [
                f"{MODEL_PRO_NAME} · x1.50",
                f"{MODEL_FAST_NAME} · x0.50",
                f"{MODEL_FREE_NAME} · x0.00 · 免费",
            ]
            combo_items = [home.modelCombo.itemText(i) for i in range(home.modelCombo.count())]
            assert combo_items == expected_models, combo_items
            assert home.modelCombo.isEnabled()
            assert home.modelCombo.currentData() == MODEL_PRO_ID, home.modelCombo.currentData()
            assert home.modelInfoLabel.text() == "倍率 x1.50", home.modelInfoLabel.text()
            assert manager.config.workbuddy.model == MODEL_PRO_ID, manager.config.workbuddy.model
            assert home.riskBanner.isVisible() and "非官方接入" in home.riskNoticeLabel.text()
            assert home.workbuddyFallbackBadge.isHidden()
            assert home.creditsCapsuleButton.text() == "WB CN · 1,734.5", home.creditsCapsuleButton.text()
            assert "积分只读提示" in home.creditsCapsuleButton.toolTip(), home.creditsCapsuleButton.toolTip()
            ev.append(
                f"模型下拉：{combo_items}；默认选中 {MODEL_PRO_ID}，信息「{home.modelInfoLabel.text()}」；"
                f"积分胶囊「{home.creditsCapsuleButton.text()}」含「积分只读提示」"
            )
            home.modelCombo.setCurrentIndex(home.modelCombo.findData(MODEL_FREE_ID))
            pump(150)
            assert "x0.00" in home.modelInfoLabel.text() and "免费" in home.modelInfoLabel.text(), home.modelInfoLabel.text()
            assert manager.config.workbuddy.model == MODEL_FREE_ID, manager.config.workbuddy.model
            home.modelCombo.setCurrentIndex(home.modelCombo.findData(MODEL_PRO_ID))
            pump(150)
            assert home.modelInfoLabel.text() == "倍率 x1.50", home.modelInfoLabel.text()
            assert manager.config.workbuddy.model == MODEL_PRO_ID, manager.config.workbuddy.model
            ev.append("切换免费模型显示「倍率 x0.00 · 免费」并持久化到配置；切回 Pro 显示「倍率 x1.50」")

            home.creditsCapsuleButton.click()
            pump(100)
            pop = getattr(home, "_credits_popover", None)
            assert pop is not None and pop.isVisible(), "积分弹窗未打开"
            assert pop.windowTitle() == "WorkBuddy 积分", pop.windowTitle()
            title_label = pop.findChild(QLabel, "creditsTitleLabel")
            risk_label = pop.findChild(QLabel, "creditsRiskLabel")
            assert title_label is not None and title_label.text() == "WorkBuddy 积分", title_label.text() if title_label else None
            risk_text = risk_label.text() if risk_label is not None else ""
            for word in ("非官方接入", "上游收紧", "封禁", "只读展示", "不提供签到、自动领取或自动切换账号"):
                assert word in risk_text, f"积分弹窗风险提示缺少 {word!r}: {risk_text}"
            rows = pop.findChildren(QWidget, "accountRow")
            assert len(rows) == 1, len(rows)
            row = rows[0]
            assert str(row.property("current")).lower() == "true", row.property("current")
            name_label = row.findChild(QLabel, "accountNameLabel")
            badge = row.findChild(QLabel, "accountCurrentBadge")
            balance_label = row.findChild(QLabel, "accountBalanceLabel")
            assert name_label is not None and FAKE_NICKNAME in name_label.text(), name_label.text() if name_label else None
            assert badge is not None and badge.text() == "当前选用", badge.text() if badge else None
            assert balance_label is not None and balance_label.text() == "1,734.5", balance_label.text() if balance_label else None
            pkg_text = pop.packagesLabel.text()
            for word in ("月度积分包", "1,000 / 1,500", "活动赠送积分", "734.5 / 734.5", "月度", "到期：", "重置："):
                assert word in pkg_text, f"积分弹窗缺少 {word!r}: {pkg_text}"
            pop.close()
            pump(60)
            ev.append(
                f"CreditsPopover：1 个账号「{FAKE_NICKNAME}」为当前选用、余额 1,734.5；风险提示 5 关键词齐全；"
                "套餐「月度积分包 1,000 / 1,500」（月度徽标）与「活动赠送积分 734.5 / 734.5」及到期/重置信息可见"
            )

            question = "请用初中课堂语言解释光合作用。"
            before_chat = len(srv.chat_requests)
            home.questionEdit.setPlainText(question)
            home.sendButton.click()
            trace = trace_request(home, 20.0)
            assert trace["final_state"] == "ready" and not trace["active"], trace
            assert 0 < trace["elapsed_s"] <= 40.0, trace
            assert trace["first_generating_s"] is not None and trace["first_generating_s"] <= 8.0, trace
            positive_points = sum(1 for _, length in trace["length_log"] if length > 0)
            assert positive_points >= 2, trace["length_log"]
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                8.0,
                desc="WorkBuddy 回答后来源回退与后台收尾",
            )
            _wait_wb_idle(home, 8.0)
            plain = home.answerBrowser.toPlainText()
            for word in ("WorkBuddy 原生回答：", "光合作用把光能转化为化学能，", "并释放氧气。", "本次消耗 1.5 积分", "参考资料"):
                assert word in plain, f"回答区缺少 {word!r}: {plain[:500]}"
            assert home.statusLabel.text().startswith("就绪"), home.statusLabel.text()
            assert len(srv.chat_requests) == before_chat + 1, len(srv.chat_requests)
            req = srv.chat_requests[-1]
            assert req["method"] == "POST" and req["path"] == "/v2/chat/completions", (req["method"], req["path"])
            headers = req["headers"]
            assert headers.get("authorization") == f"Bearer {FAKE_ACCESS_TOKEN}", headers.get("authorization")
            assert headers.get("x-user-id") == FAKE_ACCOUNT_UID, headers.get("x-user-id")
            assert headers.get("x-domain") == FAKE_DOMAIN, headers.get("x-domain")
            body = req["body"]
            assert body.get("model") == MODEL_PRO_ID, body.get("model")
            assert body.get("stream") is True, body.get("stream")
            assert body.get("messages")[-1] == {"role": "user", "content": question}, body.get("messages")[-1]
            assert srv.chat_modes_used and srv.chat_modes_used[-1] == "ok", srv.chat_modes_used
            assert llm_srv.chat_request_count == 0, llm_srv.chat_request_count
            assert all(item.get("method") == "GET" for item in srv.catalog_requests), srv.catalog_requests
            _assert_wb_read_only_requests(srv.requests)
            ev.append(
                f"WorkBuddy 原生 SSE：首 token {trace['first_generating_s']}s、总耗时 {trace['elapsed_s']}s、"
                f"{positive_points} 个增长点；回答含三段落与「本次消耗 1.5 积分」；"
                f"POST /v2/chat/completions 带 Bearer 假 Token/X-User-Id={FAKE_ACCOUNT_UID}/X-Domain={FAKE_DOMAIN}，"
                f"model={MODEL_PRO_ID}、stream=true；OpenAI mock 请求 0 次；全部 WorkBuddy 请求仅只读目录/积分与对话，无 refresh/checkin/checkout"
            )

            win.show_about()
            pump(60)
            about = win.about_view
            assert about.diagnoseButton.isEnabled()
            about.diagnoseButton.click()
            wait_until(
                lambda: about.diagnoseButton.isEnabled()
                and "自检报告" in about.diagnoseOutput.toPlainText()
                and not about.has_live_workers(),
                25.0,
                desc="WorkBuddy 场景一键自检完成",
            )
            report = about.diagnoseOutput.toPlainText()
            parsed = []
            for line in report.splitlines():
                m = re.match(r"^\[(通过|警告|失败|跳过)\] (.+?)（(\d+)ms）$", line.strip())
                if m:
                    parsed.append((m.group(2), m.group(1), int(m.group(3))))
            status_by_name = {name: status for name, status, _ in parsed}
            assert len(parsed) == 6, parsed
            assert all(status != "失败" for status in status_by_name.values()), parsed
            assert status_by_name.get("WorkBuddy 反代") == "通过", parsed
            assert "WorkBuddy 可用" in report and "3 个模型" in report and "1734.5" in report, report
            assert FAKE_NICKNAME in report, "诊断未显示当前假账号"
            ev.append(
                "关于页一键自检 6 项均无失败，WorkBuddy 反代=[通过]；报告含「WorkBuddy 可用：3 个模型，"
                f"积分余额 1734.5」及当前账号「{FAKE_NICKNAME}」"
            )

        # 7b：vault 缺失时不崩溃
        manager2, paths2, app_dir2 = new_session(run_dir, "case7_missing_vault")
        missing = manager2.config_path.parent / "definitely-missing-vault"
        assert not missing.exists()
        configure(
            manager2,
            llm_srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            workbuddy_provider="workbuddy",
            workbuddy_vault_dir=str(missing),
            workbuddy_account_id="",
            workbuddy_model="",
        )
        with open_window(manager2, paths2, app_dir2) as win2:
            home2 = win2.home_view
            _wait_wb_idle(home2, 10.0, "缺失 vault 主页刷新")
            assert getattr(home2, "_models", None) == [], getattr(home2, "_models", None)
            assert not home2.modelCombo.isEnabled()
            assert home2.modelCombo.currentText() == "暂无可用模型", home2.modelCombo.currentText()
            assert home2.creditsCapsuleButton.text() == "WB CN · 积分 --", home2.creditsCapsuleButton.text()
            assert home2.riskBanner.isVisible()
            assert win2.isVisible()
            win2.show_settings()
            pump(100)
            settings2 = win2.settings_view
            assert settings2.wbVaultDirEdit.text() == str(missing), settings2.wbVaultDirEdit.text()
            assert settings2.wbAccountCombo.count() == 1, settings2.wbAccountCombo.count()
            settings2.wbImportVaultButton.click()
            pump(80)
            assert "已导入/更新 0 个账号" in settings2.wbImportStatusLabel.text(), settings2.wbImportStatusLabel.text()
            settings2.wbRefreshAccountsButton.click()
            pump(80)
            assert settings2.wbAccountCombo.count() == 1, settings2.wbAccountCombo.count()
            win2.show_home()
            pump(60)
            assert win2.isVisible()
            ev.append(
                "缺失 vault 子场景：主页显示「暂无可用模型」且下拉禁用、积分胶囊「WB CN · 积分 --」；"
                "设置页导入返回「已导入/更新 0 个账号」、刷新后仍仅自动选择项，窗口存活不崩溃"
            )
    return ev


# ---------------------------------------------------------------------------
# 案例 8：WorkBuddy 错误映射、重试策略与积分到期/重置提示
# ---------------------------------------------------------------------------


def case8(run_dir: Path) -> list[str]:
    ev: list[str] = []
    case_dir = run_dir / "case8"
    case_dir.mkdir(parents=True, exist_ok=True)
    vault = case_dir / "fake-vault"
    write_fake_vault(vault)

    def open_wb_session(name: str):
        manager, paths, app_dir = new_session(run_dir, name)
        configure(
            manager,
            llm_srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            workbuddy_provider="workbuddy",
            workbuddy_vault_dir=str(vault),
            workbuddy_account_id=FAKE_ACCOUNT_ID,
            workbuddy_model=MODEL_PRO_ID,
        )
        count = int(workbuddy_module.import_vault_accounts(paths.root, str(vault)) or 0)
        assert count == 1, count
        return manager, paths, app_dir

    with (
        mock.patch.object(llm_module, "_BACKOFF_SECONDS", 0.05),
        MockWorkBuddyServer(credits_mode="soon") as srv,
        mock_server(mode="normal", chunks=["自检示例回答。"], first_token_delay=0.05) as llm_srv,
        wb_mock_bases(srv.url),
    ):
        # 8a：14018（HTTP 200，业务码）不重试 + soon 积分警告
        srv.chat_mode = "14018"
        srv.chat_script.clear()
        manager, paths, app_dir = open_wb_session("case8_14018")
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            _wait_wb_idle(home, 10.0)
            wait_until(
                lambda: home.creditsCapsuleButton.text() == "WB CN · 800",
                8.0,
                desc=f"soon 积分胶囊（当前 {home.creditsCapsuleButton.text()}）",
            )
            credits = (getattr(home, "_credits_by_id", {}) or {}).get(FAKE_ACCOUNT_ID)
            assert credits is not None, getattr(home, "_credits_by_id", {})
            assert getattr(credits, "total", None) == 800, getattr(credits, "total", None)
            home.creditsCapsuleButton.click()
            pump(100)
            pop = getattr(home, "_credits_popover", None)
            assert pop is not None and pop.isVisible(), "积分弹窗未打开"
            pkg_text = pop.packagesLabel.text()
            for word in (
                "即将到期：300 积分",
                "即将重置：500 积分",
                "月度积分包",
                "500 / 1,000",
                "活动赠送积分",
                "300 / 300",
                "月度",
                "到期：",
                "重置：",
            ):
                assert word in pkg_text, f"积分弹窗缺少 {word!r}: {pkg_text}"
            rows = pop.findChildren(QWidget, "accountRow")
            assert len(rows) == 1, len(rows)
            balance_label = rows[0].findChild(QLabel, "accountBalanceLabel")
            assert balance_label is not None and balance_label.text() == "800", balance_label.text() if balance_label else None
            pop.close()
            pump(60)
            ev.append(
                "soon 积分：胶囊「WB CN · 800」；弹窗含「即将到期：300 积分（最近 …）」「即将重置：500 积分（最近 …）」"
                "及套餐「月度积分包 500 / 1,000」「活动赠送积分 300 / 300」、月度徽标、到期/重置信息"
            )

            q14018 = "积分不足时会怎样提示？"
            before_chat = len(srv.chat_requests)
            before_modes = len(srv.chat_modes_used)
            home.questionEdit.setPlainText(q14018)
            home.sendButton.click()
            wait_request_done(home, "error", 8.0)
            wait_until(lambda: not home.has_live_workers(), 8.0, desc="14018 请求收尾")
            banner = home.errorBar.message_text()
            assert "WorkBuddy 积分额度不足" in banner, banner
            assert "请充值或等待积分重置后重试" in banner, banner
            assert "已重试 0 次" in banner, banner
            assert not home.errorBar.isHidden()
            retry_button = home.errorBar.button("retry")
            settings_button = home.errorBar.button("settings")
            assert retry_button is not None and retry_button.isVisible(), "14018 错误未显示重试按钮"
            assert settings_button is not None and settings_button.isVisible(), "14018 错误未显示设置按钮"
            assert home.statusLabel.text() == "错误", home.statusLabel.text()
            assert len(srv.chat_requests) == before_chat + 1, len(srv.chat_requests)
            assert srv.chat_modes_used[before_modes:] == ["14018"], srv.chat_modes_used[before_modes:]
            last_entry = home._display[-1]
            assert last_entry.get("role") == "assistant" and last_entry.get("text") == "", last_entry
            assert home._request_state == "error", home._request_state
            modes_14018 = list(srv.chat_modes_used[before_modes:])
            ev.append(
                f"14018：错误栏「{banner}」；重试 0 次、仅 1 次请求（modes={modes_14018}）；"
                "retry/settings 按钮可见，无部分回答"
            )

        # 8b：HTTP 402 同样映射为积分额度不足且不重试
        srv.chat_mode = "402"
        srv.chat_script.clear()
        manager, paths, app_dir = open_wb_session("case8_402")
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            _wait_wb_idle(home, 10.0)
            before_chat = len(srv.chat_requests)
            before_modes = len(srv.chat_modes_used)
            home.questionEdit.setPlainText("HTTP 402 积分不足测试")
            home.sendButton.click()
            wait_request_done(home, "error", 8.0)
            wait_until(lambda: not home.has_live_workers(), 8.0, desc="402 请求收尾")
            banner = home.errorBar.message_text()
            assert "WorkBuddy 积分额度不足" in banner and "已重试 0 次" in banner, banner
            assert home.statusLabel.text() == "错误"
            retry_button = home.errorBar.button("retry")
            settings_button = home.errorBar.button("settings")
            assert retry_button is not None and retry_button.isVisible()
            assert settings_button is not None and settings_button.isVisible()
            assert len(srv.chat_requests) == before_chat + 1, len(srv.chat_requests)
            assert srv.chat_modes_used[before_modes:] == ["402"], srv.chat_modes_used[before_modes:]
            ev.append(
                f"HTTP 402：错误栏「{banner}」；仅 1 次请求、重试 0 次，映射为积分额度不足且不自动重试"
            )

        # 8c：429 / 503 自动重试一次后成功
        srv.chat_mode = "ok"
        srv.chat_script.clear()
        manager, paths, app_dir = open_wb_session("case8_retry")
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            _wait_wb_idle(home, 10.0)
            srv.chat_script[:] = ["429"]
            before_chat = len(srv.chat_requests)
            before_modes = len(srv.chat_modes_used)
            q429 = "遇到 429 时自动重试的问题。"
            send_and_wait(home, q429, "ready", 15.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                8.0,
                desc="429 重试后收尾",
            )
            _wait_wb_idle(home, 8.0)
            plain = home.answerBrowser.toPlainText()
            assert "WorkBuddy 原生回答：" in plain and "本次消耗 1.5 积分" in plain, plain[:500]
            assert q429 in plain
            assert home.errorBar.isHidden(), home.errorBar.message_text()
            assert home.statusLabel.text().startswith("就绪"), home.statusLabel.text()
            assert len(srv.chat_requests) == before_chat + 2, len(srv.chat_requests) - before_chat
            assert srv.chat_modes_used[before_modes:] == ["429", "ok"], srv.chat_modes_used[before_modes:]
            ev.append(
                "429：自动重试 1 次后成功（2 次请求，modes=[429, ok]）；错误栏隐藏、状态就绪、回答与「本次消耗 1.5 积分」正常"
            )

            srv.chat_script[:] = ["503"]
            before_chat = len(srv.chat_requests)
            before_modes = len(srv.chat_modes_used)
            q503 = "遇到 503 时自动重试的问题。"
            send_and_wait(home, q503, "ready", 15.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                8.0,
                desc="503 重试后收尾",
            )
            _wait_wb_idle(home, 8.0)
            plain2 = home.answerBrowser.toPlainText()
            assert q429 in plain2 and q503 in plain2, "两轮问题均应保留在会话中"
            assert plain2.count("WorkBuddy 原生回答：") >= 2, plain2[:600]
            assert "本次消耗 1.5 积分" in plain2
            assert home.errorBar.isHidden()
            assert home.statusLabel.text().startswith("就绪"), home.statusLabel.text()
            assert len(srv.chat_requests) - before_chat == 2, len(srv.chat_requests) - before_chat
            assert srv.chat_modes_used[before_modes:] == ["503", "ok"], srv.chat_modes_used[before_modes:]
            assert llm_srv.chat_request_count == 0, llm_srv.chat_request_count
            _assert_wb_read_only_requests(srv.requests)
            ev.append(
                "503：自动重试 1 次后成功（2 次请求，modes=[503, ok]）；两轮问答保留在同一会话；"
                "OpenAI mock 0 次请求；所有 WorkBuddy 请求仅为目录 GET/积分 POST/对话 POST，无 refresh/checkin/checkout 等写请求"
            )
    return ev


# ---------------------------------------------------------------------------
# 案例 9：工作区/会话/附件上下文、持久化恢复、无工作区/缺失文件夹仍可聊天
# ---------------------------------------------------------------------------


def case9(run_dir: Path) -> list[str]:
    ev: list[str] = []
    case_dir = run_dir / "case9"
    case_dir.mkdir(parents=True, exist_ok=True)
    vault = (case_dir / "fake-vault").resolve()
    write_fake_vault(vault)
    ws_folder = (case_dir / "workspace-files").resolve()
    ws_folder.mkdir(parents=True, exist_ok=True)
    (ws_folder / "notes.txt").write_text(
        "光合作用实验记录：叶绿体在光照下产生氧气。TXTMARKER_9F3A\n", encoding="utf-8"
    )
    make_minimal_docx(
        ws_folder / "lesson.docx",
        ["DOCX 教案：牛顿第二定律实验。", "DOCX 唯一标记 9B7C：加速度与合外力成正比。"],
    )

    with (
        MockWorkBuddyServer(credits_mode="ok", first_token_delay=0.05, chunk_delay=0.03) as srv,
        mock_server(mode="normal", chunks=["自检示例回答。"], first_token_delay=0.05) as llm_srv,
        wb_mock_bases(srv.url),
    ):
        manager, paths, app_dir = new_session(run_dir, "case9")
        configure(
            manager,
            llm_srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            workbuddy_provider="workbuddy",
            workbuddy_vault_dir=str(vault),
            workbuddy_account_id=FAKE_ACCOUNT_ID,
            workbuddy_model=MODEL_PRO_ID,
        )
        assert int(workbuddy_module.import_vault_accounts(paths.root, str(vault)) or 0) == 1
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            _wait_wb_idle(home, 10.0)
            assert home._workspace is None and home._conversation is None
            assert "新建或选择工作区后" in home.filesHintLabel.text(), home.filesHintLabel.text()
            with mock.patch.object(
                home_view_module,
                "QFileDialog",
                SimpleNamespace(getExistingDirectory=lambda *a, **k: str(ws_folder)),
            ):
                home.newWorkspaceButton.click()
                wait_until(
                    lambda: home._workspace is not None and home.filesList.count() == 2,
                    8.0,
                    desc="UI 新建工作区并列出 2 个可读文件",
                )
                pump(80)
            _wait_wb_idle(home, 8.0)
            workspace = home._workspace
            workspace_id = str(workspace.id)
            assert str(workspace.folder_path) == str(ws_folder), workspace.folder_path
            assert home.headerWorkspaceLabel.text() == ws_folder.name, home.headerWorkspaceLabel.text()
            assert home.workspacePathLabel.text() == str(ws_folder), home.workspacePathLabel.text()
            assert "只读" in home.filesHintLabel.text() and "勾选" in home.filesHintLabel.text(), home.filesHintLabel.text()
            registry_path = paths.root / "workspaces.json"
            assert registry_path.is_file(), registry_path
            registry_raw = registry_path.read_text(encoding="utf-8")
            registry_data = json.loads(registry_raw)
            registry_items = registry_data.get("workspaces") if isinstance(registry_data, dict) else []
            registry_match = [item for item in (registry_items or []) if str(item.get("id")) == workspace_id]
            assert registry_match and str(registry_match[0].get("folder_path")) == str(ws_folder), registry_data
            rels = []
            for i in range(home.filesList.count()):
                item = home.filesList.item(i)
                rel = str(item.data(Qt.ItemDataRole.UserRole))
                rels.append(rel)
                assert item.flags() & Qt.ItemFlag.ItemIsUserCheckable, item.flags()
                assert item.flags() & Qt.ItemFlag.ItemIsEnabled, item.flags()
            assert set(rels) == {"notes.txt", "lesson.docx"}, rels
            for i in range(home.filesList.count()):
                home.filesList.item(i).setCheckState(Qt.CheckState.Checked)
                pump(40)
            wait_until(
                lambda: set(getattr(home, "_attachment_paths", [])) == {"notes.txt", "lesson.docx"},
                5.0,
                desc=f"附件勾选（当前 {getattr(home, '_attachment_paths', None)}）",
            )
            attachments, context_block = home._selected_attachments()
            assert len(attachments) == 2, [getattr(a, "name", None) for a in attachments]
            expected_block = build_context_block(attachments, total_limit=16000)
            assert context_block == expected_block
            for marker in ("【工作区附件资料", "TXTMARKER_9F3A", "DOCX 唯一标记 9B7C", "notes.txt", "lesson.docx"):
                assert marker in context_block, f"附件上下文缺少 {marker!r}"
            question = "请结合附件资料解释光合作用。"
            expected_content = question + "\n\n" + context_block
            before_chat = len(srv.chat_requests)
            send_and_wait(home, question, "ready", 15.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                8.0,
                desc="附件提问回答与来源收尾",
            )
            _wait_wb_idle(home, 8.0)
            assert len(srv.chat_requests) == before_chat + 1, len(srv.chat_requests)
            req = srv.chat_requests[-1]
            assert req["path"] == "/v2/chat/completions", req["path"]
            req_messages = req["body"].get("messages") or []
            assert req_messages[-1].get("role") == "user", req_messages[-1]
            assert req_messages[-1].get("content") == expected_content, (
                "发送到 WorkBuddy 的最后一条 user 内容不是问题 + build_context_block 附件上下文"
            )
            plain = home.answerBrowser.toPlainText()
            for word in ("WorkBuddy 原生回答：", "本次消耗 1.5 积分", "参考资料", "未核实", "notes.txt", "lesson.docx", question):
                assert word in plain, f"界面缺少 {word!r}: {plain[:500]}"
            assert len(home._sources) == 1, home._sources
            source = home._sources[0]
            assert source.verified is False and source.is_search_entry is True, source
            expected_source_url = baike_search_url(extract_keyword(question))
            assert source.url == expected_source_url, (source.url, expected_source_url)
            conversation = home._conversation
            assert conversation is not None
            conversation_id = str(conversation.id)
            conv_path = paths.root / "conversations" / workspace_id / f"{conversation_id}.json"
            assert conv_path.is_file(), conv_path
            payload = json.loads(conv_path.read_text(encoding="utf-8"))
            assert payload.get("workspace_id") == workspace_id, payload.get("workspace_id")
            saved_messages = payload.get("messages") or []
            saved_users = [m for m in saved_messages if m.get("role") == "user"]
            saved_assistants = [m for m in saved_messages if m.get("role") == "assistant"]
            assert saved_users and saved_assistants, saved_messages
            saved_user = saved_users[-1]
            assert saved_user.get("content") == question, saved_user.get("content")
            assert "TXTMARKER_9F3A" in str(saved_user.get("api_content") or "")
            assert "DOCX 唯一标记 9B7C" in str(saved_user.get("api_content") or "")
            assert set(saved_user.get("attachments") or []) == {"notes.txt", "lesson.docx"}, saved_user.get("attachments")
            saved_assistant = saved_assistants[-1]
            assert "WorkBuddy 原生回答" in str(saved_assistant.get("content") or "")
            saved_sources = saved_assistant.get("sources") or []
            assert saved_sources and saved_sources[0].get("url") == expected_source_url, saved_sources
            assert manager.config.workspace.active_workspace_id == workspace_id, manager.config.workspace.active_workspace_id
            assert manager.config.workspace.last_conversation_id == conversation_id, manager.config.workspace.last_conversation_id
            ev.append(
                f"UI 新建工作区 {workspace_id}（{ws_folder}），filesList 2 项可勾选；勾选 notes.txt + lesson.docx 后"
                "WorkBuddy 请求最后一条 user content == 问题 + build_context_block（含 TXTMARKER_9F3A / DOCX 唯一标记 9B7C）"
            )
            ev.append(
                f"回答界面含 WorkBuddy 文本、usage「本次消耗 1.5 积分」与未核实来源 {expected_source_url}；"
                f"持久化文件 {conv_path.relative_to(paths.root)} 含 user api_content/附件名、assistant 回答/sources/usage；"
                "workspaces.json 含工作区 id 与路径；config.workspace 指向该工作区/会话"
            )

        with open_window(manager, paths, app_dir) as win2:
            home2 = win2.home_view
            wait_until(
                lambda: home2._workspace is not None
                and home2._conversation is not None
                and bool(getattr(home2._conversation, "id", "")),
                8.0,
                desc="重开 MainWindow 恢复工作区与会话",
            )
            _wait_wb_idle(home2, 10.0)
            assert str(home2._workspace.id) == workspace_id, home2._workspace.id
            assert str(home2._conversation.id) == conversation_id, home2._conversation.id
            assert home2.workspacePathLabel.text() == str(ws_folder)
            assert home2.headerWorkspaceLabel.text() == ws_folder.name
            assert home2.filesList.count() == 2, home2.filesList.count()
            assert home2.conversationList.count() == 1, home2.conversationList.count()
            plain2 = home2.answerBrowser.toPlainText()
            for word in (
                question,
                "WorkBuddy 原生回答：",
                "光合作用把光能转化为化学能，",
                "本次消耗 1.5 积分",
                "参考资料",
                "未核实",
                "notes.txt",
                "lesson.docx",
            ):
                assert word in plain2, f"重载界面缺少 {word!r}: {plain2[:600]}"
            hrefs2 = anchors_from_html(home2.answerBrowser.toHtml())
            assert hrefs2 == [expected_source_url], hrefs2
            assert len(home2._sources) == 1 and home2._sources[0].url == expected_source_url, home2._sources
            ev.append(
                f"关闭并新建 MainWindow 后自动恢复工作区 {workspace_id} 与会话 {conversation_id}："
                f"文件列表 2 项、会话列表 1 项；界面恢复问题/回答/「本次消耗 1.5 积分」/「参考资料」/「未核实」与附件名；"
                f"链接恢复为 [{expected_source_url}]"
            )

        # 9b：无工作区 / 文件夹缺失时仍可聊天
        vault2 = case_dir / "fake-vault-standalone"
        write_fake_vault(vault2)
        manager3, paths3, app_dir3 = new_session(run_dir, "case9_standalone")
        configure(
            manager3,
            llm_srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            workbuddy_provider="workbuddy",
            workbuddy_vault_dir=str(vault2),
            workbuddy_account_id=FAKE_ACCOUNT_ID,
            workbuddy_model=MODEL_PRO_ID,
        )
        assert int(workbuddy_module.import_vault_accounts(paths3.root, str(vault2)) or 0) == 1
        with open_window(manager3, paths3, app_dir3) as win3:
            home3 = win3.home_view
            _wait_wb_idle(home3, 10.0)
            assert home3._workspace is None and home3._conversation is None
            assert "新建或选择工作区后" in home3.filesHintLabel.text(), home3.filesHintLabel.text()
            q_no_ws = "没有工作区也能聊天吗？"
            send_and_wait(home3, q_no_ws, "ready", 15.0)
            wait_until(
                lambda: home3._sources_state == "done" and not home3.has_live_workers(),
                8.0,
                desc="无工作区回答与来源收尾",
            )
            _wait_wb_idle(home3, 8.0)
            plain3 = home3.answerBrowser.toPlainText()
            assert "WorkBuddy 原生回答：" in plain3 and q_no_ws in plain3, plain3[:500]
            assert home3._workspace is None and home3._conversation is None, "无工作区时不应创建会话对象"
            assert WorkspaceStore(paths3.root).list_workspaces() == [], "无工作区聊天不应写工作区注册表"
            ev.append(
                "无工作区：filesHintLabel 提示「新建或选择工作区后…」；仍可打字完成 WorkBuddy 回答；"
                "_conversation 保持 None、WorkspaceStore.list_workspaces() 为空"
            )

            missing_folder = case_dir / "workspace-to-delete"
            missing_folder.mkdir(parents=True, exist_ok=True)
            (missing_folder / "readme.txt").write_text("临时工作区说明。", encoding="utf-8")
            with mock.patch.object(
                home_view_module,
                "QFileDialog",
                SimpleNamespace(getExistingDirectory=lambda *a, **k: str(missing_folder)),
            ):
                home3.newWorkspaceButton.click()
                wait_until(
                    lambda: home3._workspace is not None and home3.filesList.count() == 1,
                    8.0,
                    desc="为缺失场景新建工作区",
                )
                pump(80)
            shutil.rmtree(missing_folder)
            home3.filesRefreshButton.click()
            pump(100)
            wait_until(
                lambda: "工作区文件夹不存在" in home3.filesHintLabel.text() and not home3.filesList.isEnabled(),
                8.0,
                desc="工作区文件夹缺失提示",
            )
            assert "聊天仍可使用" in home3.filesHintLabel.text(), home3.filesHintLabel.text()
            assert home3.filesList.count() == 0, home3.filesList.count()
            q_broken_ws = "文件夹缺失时还能聊天吗？"
            send_and_wait(home3, q_broken_ws, "ready", 15.0)
            wait_until(
                lambda: home3._sources_state == "done" and not home3.has_live_workers(),
                8.0,
                desc="文件夹缺失回答与来源收尾",
            )
            _wait_wb_idle(home3, 8.0)
            plain4 = home3.answerBrowser.toPlainText()
            assert "WorkBuddy 原生回答：" in plain4 and q_broken_ws in plain4, plain4[:500]
            assert home3.statusLabel.text().startswith("就绪"), home3.statusLabel.text()
            assert llm_srv.chat_request_count == 0, llm_srv.chat_request_count
            _assert_wb_read_only_requests(srv.requests)
            ev.append(
                "工作区文件夹缺失：filesHintLabel 显示「工作区文件夹不存在，无法列出文件。聊天仍可使用。」、filesList 禁用且清空；"
                "仍可打字完成 WorkBuddy 回答并返回就绪；OpenAI mock 0 次请求，WorkBuddy 仅允许端点请求"
            )
    return ev


# ---------------------------------------------------------------------------
# 案例 10：OpenAI 兼容回退通道仍可完成流式回答
# ---------------------------------------------------------------------------


def case10(run_dir: Path) -> list[str]:
    ev: list[str] = []
    with mock_server(
        mode="normal",
        chunks=["回退通道回答：", "光合作用把光能转化为化学能。"],
        first_token_delay=0.05,
        chunk_delay=0.03,
    ) as srv:
        manager, paths, app_dir = new_session(run_dir, "case10")
        configure(
            manager,
            srv.url,
            provider="none",
            search_key="",
            asr_mode="disabled",
            first_timeout=8.0,
            total_timeout=40.0,
            workbuddy_provider="openai",
        )
        assert manager.config.workbuddy.provider == "openai"
        with open_window(manager, paths, app_dir) as win:
            home = win.home_view
            _wait_wb_idle(home, 8.0)
            assert home.workbuddyFallbackBadge.isVisible(), "未显示回退模式徽标"
            assert "OpenAI 兼容回退模式" in home.workbuddyFallbackBadge.text(), home.workbuddyFallbackBadge.text()
            assert home.riskBanner.isHidden()
            assert home.creditsCapsuleButton.isHidden()
            assert not home.modelCombo.isEnabled(), "回退模式模型下拉应禁用"
            assert home.modelCombo.currentText() == f"OpenAI 兼容：{MOCK_MODEL}（回退）", home.modelCombo.currentText()
            assert home.modelInfoLabel.text() == "回退模式", home.modelInfoLabel.text()
            ev.append(
                f"provider=openai：回退徽标可见「{home.workbuddyFallbackBadge.text()}」，风险横幅与积分胶囊隐藏；"
                f"模型下拉禁用并显示「{home.modelCombo.currentText()}」，信息「{home.modelInfoLabel.text()}」"
            )
            question = "OpenAI 回退通道能正常回答吗？"
            before_chat = len(srv.chat_requests)
            send_and_wait(home, question, "ready", 10.0)
            wait_until(
                lambda: home._sources_state == "done" and not home.has_live_workers(),
                8.0,
                desc="回退通道来源回退收尾",
            )
            plain = home.answerBrowser.toPlainText()
            assert "回退通道回答：" in plain and "光合作用把光能转化为化学能。" in plain, plain[:500]
            assert "参考资料" in plain and "未核实" in plain, plain[:500]
            assert home.statusLabel.text().startswith("就绪"), home.statusLabel.text()
            assert len(srv.chat_requests) == before_chat + 1, len(srv.chat_requests)
            req = srv.chat_requests[-1]
            assert str(req.get("path", "")).endswith("/chat/completions"), req.get("path")
            assert "/v2/" not in str(req.get("path", "")), req.get("path")
            headers = req.get("headers") or {}
            assert headers.get("authorization") == f"Bearer {LLM_SECRET}", headers.get("authorization")
            body = req.get("body") or {}
            assert body.get("model") == MOCK_MODEL, body.get("model")
            assert body.get("messages")[-1] == {"role": "user", "content": question}, body.get("messages")[-1]
            ev.append(
                f"OpenAI 兼容流式完成：POST {req.get('path')}（非 /v2/），Bearer LLM_SECRET，model={MOCK_MODEL}；"
                "回答与「参考资料/未核实」来源显示正常，状态就绪；未走 WorkBuddy 端点"
            )
    return ev


# ---------------------------------------------------------------------------
# 案例 11：WorkBuddy CN 扫码登录（OAuth）全链路（主页入口 + 设置入口）
# ---------------------------------------------------------------------------


def _wb_oauth_expected_account_id(stable: str) -> str:
    return hashlib.sha256(("workbuddy\0" + stable).encode("utf-8")).hexdigest()[:24]


def _wb_login_qr_and_link(dialog):
    qr = dialog.findChild(QLabel, "wbLoginQrLabel")
    link = dialog.findChild(QLineEdit, "wbLoginLinkEdit")
    assert qr is not None, "wbLoginDialog 缺少 wbLoginQrLabel"
    assert link is not None, "wbLoginDialog 缺少 wbLoginLinkEdit"
    return qr, link


def _wait_wb_login_qr(dialog, timeout_s: float = 8.0):
    qr, link = _wb_login_qr_and_link(dialog)
    wait_until(
        lambda: (not qr.pixmap().isNull()) and bool(link.text().strip()),
        timeout_s,
        desc="扫码登录二维码与登录链接就绪",
    )
    return qr, link


def _wait_wb_dialog_closed(owner, dialog, timeout_s: float = 15.0) -> None:
    wait_until(
        lambda: (not dialog.isVisible()) and getattr(owner, "_wb_login_dialog", None) is None,
        timeout_s,
        desc="扫码登录对话框关闭并清空引用",
    )


def _shutdown_wb_dialog(owner) -> None:
    dialog = getattr(owner, "_wb_login_dialog", None)
    if dialog is None:
        return
    try:
        dialog.shutdown()
    except Exception:
        pass


def case11(run_dir: Path) -> list[str]:
    ev: list[str] = []
    case_dir = (run_dir / "case11").resolve()
    if case_dir.exists():
        shutil.rmtree(case_dir, ignore_errors=True)
    case_dir.mkdir(parents=True, exist_ok=True)
    try:
        # ---- A. 主页积分弹层入口：完整扫码成功流程 ----
        home_profile = oauth_profile("oauth-uid-11", "扫码验收用户", uin=30001)
        home_expected_id = _wb_oauth_expected_account_id("30001")
        with MockWorkBuddyOAuthServer(
            token_actions=[
                {"kind": "pending"},
                {"kind": "pending"},
                oauth_token_success(),
            ],
            account_actions=[home_profile],
        ) as srv:
            empty_vault = case_dir / "home" / "empty-vault"
            empty_vault.mkdir(parents=True, exist_ok=True)
            manager, paths, app_dir = new_session(case_dir, "home")
            configure(
                manager,
                "http://127.0.0.1:9",
                provider="none",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=40.0,
                workbuddy_provider="workbuddy",
                workbuddy_vault_dir=str(empty_vault),
                workbuddy_region="cn",
                workbuddy_account_id="",
                workbuddy_model="",
            )
            assert not workbuddy_module.WorkBuddyAccountStore(paths.root).load()
            with wb_mock_bases(srv.url):
                with open_window(manager, paths, app_dir) as win:
                    home = win.home_view
                    _wait_wb_idle(home, 10.0, "扫码前 WorkBuddy 刷新")
                    assert home.creditsCapsuleButton.isVisible(), "积分胶囊不可见"
                    home.creditsCapsuleButton.click()
                    pump(120)
                    pop = getattr(home, "_credits_popover", None)
                    assert pop is not None and pop.isVisible(), "积分弹层未打开"
                    login_btn = pop.findChild(QPushButton, "creditsLoginButton")
                    assert login_btn is not None and login_btn.isEnabled(), "CreditsPopover 缺少可用的 creditsLoginButton"
                    assert "扫码登录" in login_btn.text(), login_btn.text()
                    login_btn.click()
                    pump(120)
                    dialog = getattr(home, "_wb_login_dialog", None)
                    assert dialog is not None and dialog.isVisible(), "主页扫码登录未打开 wbLoginDialog"
                    assert dialog.objectName() == "wbLoginDialog", dialog.objectName()
                    assert not pop.isVisible(), "点击扫码登录后积分弹层应交由对话框并收起"
                    ev.append(
                        "主页入口：creditsCapsuleButton 打开 CreditsPopover，creditsLoginButton 可见可用；"
                        "点击后弹层收起并打开 wbLoginDialog"
                    )
                    try:
                        qr, link = _wait_wb_login_qr(dialog, 8.0)
                        states = srv.issued()
                        assert len(states) == 1, f"state 发放次数异常：{len(states)}"
                        state = states[0]
                        auth_url = srv.auth_url_for(state)
                        assert link.text() == auth_url, "登录链接与 mock authUrl 不一致"
                        assert link.isReadOnly(), "wbLoginLinkEdit 应为只读"
                        pixmap = qr.pixmap()
                        assert (
                            not pixmap.isNull() and pixmap.width() > 200 and pixmap.height() > 200
                        ), f"二维码尺寸异常：{pixmap.width()}x{pixmap.height()}"
                        status = dialog.findChild(QLabel, "wbLoginStatusLabel")
                        assert status is not None, "wbLoginDialog 缺少 wbLoginStatusLabel"
                        wait_until(lambda: "已等待" in status.text(), 3.0, desc="扫码等待状态文案")
                        assert "过期" in status.text(), f"扫码状态缺少过期提示：{status.text()}"
                        ev.append(
                            "二维码 pixmap 就绪且宽高 > 200，只读登录链接与 mock authUrl 一致，"
                            "状态文案含「已等待」与二维码过期提示"
                        )
                        clipboard = QGuiApplication.clipboard()
                        assert clipboard is not None, "剪贴板不可用"
                        clipboard.clear()
                        copy_btn = dialog.findChild(QPushButton, "wbLoginCopyButton")
                        assert copy_btn is not None and copy_btn.isEnabled(), "复制链接按钮不可用"
                        copy_btn.click()
                        pump(80)
                        assert clipboard.text() == auth_url, "复制链接后剪贴板内容与 authUrl 不一致"
                        opened: list[str] = []

                        def _record_open_url(url, *args, **kwargs):
                            text = url.toString() if hasattr(url, "toString") else str(url)
                            opened.append(str(text))
                            return True

                        with mock.patch.object(
                            oauth_dialog_module,
                            "QDesktopServices",
                            SimpleNamespace(openUrl=_record_open_url),
                        ):
                            open_btn = dialog.findChild(QPushButton, "wbLoginOpenButton")
                            assert open_btn is not None and open_btn.isEnabled(), "在浏览器打开按钮不可用"
                            open_btn.click()
                            pump(80)
                        assert opened == [auth_url], "QDesktopServices.openUrl 应仅收到同一 authUrl 一次"
                        assert opened[0].startswith(("http://", "https://")), "打开的链接不是 http/https"
                        ev.append(
                            "点击复制链接后剪贴板等于 authUrl；monkeypatch QDesktopServices.openUrl "
                            "仅记录到同一 http(s) authUrl 一次"
                        )
                        _wait_wb_dialog_closed(home, dialog, 15.0)
                        wait_until(
                            lambda: len(getattr(home, "_models", [])) == 3,
                            12.0,
                            desc="扫码成功后主页刷新模型目录（3 个）",
                        )
                        wait_until(
                            lambda: "1,734.5" in home.creditsCapsuleButton.text(),
                            12.0,
                            desc="扫码成功后主页刷新积分胶囊",
                        )
                        _wait_wb_idle(home, 10.0, "扫码成功后目录/积分刷新")
                        notice = home.statusLabel.text()
                        assert "已扫码添加" in notice and "扫码验收用户" in notice, f"主页 notice 未提示扫码添加：{notice}"
                        wb_cfg = manager.config.workbuddy
                        assert wb_cfg.provider == "workbuddy", wb_cfg.provider
                        assert wb_cfg.region == "cn", wb_cfg.region
                        assert wb_cfg.account_id == home_expected_id, "config workbuddy.account_id 与 uin 派生值不一致"
                        raw_text = manager.config_path.read_text(encoding="utf-8")
                        raw_cfg = json.loads(raw_text)
                        assert raw_cfg["workbuddy"]["account_id"] == home_expected_id
                        assert raw_cfg["workbuddy"]["region"] == "cn"
                        assert raw_cfg["workbuddy"]["provider"] == "workbuddy"
                        for secret in (OAUTH_ACCESS_TOKEN, OAUTH_REFRESH_TOKEN):
                            assert secret not in raw_text, "config.json 出现明文令牌"
                        records = workbuddy_module.WorkBuddyAccountStore(paths.root).load()
                        assert len(records) == 1, f"账号记录数异常：{len(records)}"
                        record = records[0]
                        assert record.account_id == home_expected_id
                        assert record.region == "cn" and record.source == "oauth" and record.vault_path == ""
                        assert record.nickname == "扫码验收用户" and record.uid == "oauth-uid-11"
                        store_text = (paths.root / "workbuddy_accounts.json").read_text(encoding="utf-8")
                        for secret in (OAUTH_ACCESS_TOKEN, OAUTH_REFRESH_TOKEN):
                            assert secret not in store_text, "workbuddy_accounts.json 出现明文令牌"
                        assert list(empty_vault.iterdir()) == [], "扫码登录不应向 vault 目录写入任何文件"
                        ev.append(
                            "主页入口成功：对话框自动关闭，账号以 DPAPI 保存（source=oauth、vault_path 空、"
                            "account_id=sha256(workbuddy\\0+uin)[:24]）；config.json 更新且无明文 token，"
                            "provider 仍为 workbuddy；主页模型目录 3 个、积分胶囊 1,734.5、notice 含昵称"
                        )
                        reqs = srv.snapshot_requests()
                        state_reqs = [
                            r for r in reqs if r["method"] == "POST" and r["path"] == "/v2/plugin/auth/state"
                        ]
                        assert len(state_reqs) == 1, f"state POST 次数应为 1，实际 {len(state_reqs)}"
                        assert state_reqs[0]["query"].get("platform") == ["workbuddy"]
                        assert state_reqs[0]["body"] == {}
                        token_reqs = [
                            r for r in reqs if r["method"] == "GET" and r["path"] == "/v2/plugin/auth/token"
                        ]
                        assert len(token_reqs) >= 2, f"token GET 次数不足：{len(token_reqs)}"
                        assert all(r["query"].get("state") == [state] for r in token_reqs), "token 轮询 state 不一致"
                        profile_reqs = [
                            r for r in reqs if r["method"] == "GET" and r["path"] == "/v2/plugin/account"
                        ]
                        assert len(profile_reqs) >= 1, "未请求账号资料端点"
                        assert not [r for r in reqs if r["path"] == "/v2/plugin/login/account"], (
                            "已有 uid 时不应请求 legacy 资料端点"
                        )
                        for r in reqs:
                            low = str(r["path"]).lower()
                            for word in ("refresh", "checkin", "checkout", "claim", "recharge"):
                                assert word not in low, f"出现未预期写请求：{r['method']} {r['path']}"
                        paths_seen = [str(r["path"]) for r in reqs]
                        assert "/v3/config" in paths_seen, paths_seen
                        assert "/v2/enterprises/personal/models" in paths_seen, paths_seen
                        assert "/v2/billing/meter/get-user-resource" in paths_seen, paths_seen
                        assert "/v2/chat/completions" not in paths_seen
                        ev.append(
                            f"主页 mock 请求审计：state POST=1（platform=workbuddy，body={{}}），"
                            f"token GET={len(token_reqs)}（2 次 pending 后成功），profile GET={len(profile_reqs)}，"
                            "无 refresh/checkin/checkout 请求；登录后 /v3/config、模型目录与积分只读端点均被请求"
                        )
                    finally:
                        _shutdown_wb_dialog(home)

        # ---- B. 设置入口：完整成功流程 ----
        settings_profile = oauth_profile("oauth-uid-12", "扫码设置用户")
        settings_expected_id = _wb_oauth_expected_account_id("oauth-uid-12")
        with MockWorkBuddyOAuthServer(
            token_actions=[oauth_token_success()],
            account_actions=[settings_profile],
        ) as srv:
            empty_vault = case_dir / "settings" / "empty-vault"
            empty_vault.mkdir(parents=True, exist_ok=True)
            manager2, paths2, app_dir2 = new_session(case_dir, "settings")
            configure(
                manager2,
                "http://127.0.0.1:9",
                provider="none",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=40.0,
                workbuddy_provider="workbuddy",
                workbuddy_vault_dir=str(empty_vault),
                workbuddy_region="cn",
                workbuddy_account_id="",
                workbuddy_model="",
            )
            with wb_mock_bases(srv.url):
                with open_window(manager2, paths2, app_dir2) as win2:
                    home2 = win2.home_view
                    _wait_wb_idle(home2, 10.0, "设置入口扫码前刷新")
                    win2.show_settings()
                    pump(150)
                    settings = win2.settings_view
                    assert settings.wbRegionCombo.currentData() == "cn", settings.wbRegionCombo.currentData()
                    login_btn = settings.findChild(QPushButton, "wbLoginButton")
                    assert login_btn is not None and login_btn.isEnabled(), "设置页缺少可用的 wbLoginButton"
                    login_btn.click()
                    pump(150)
                    dialog = getattr(settings, "_wb_login_dialog", None)
                    assert dialog is not None and dialog.isVisible(), "设置入口未打开 wbLoginDialog"
                    try:
                        qr, link = _wait_wb_login_qr(dialog, 8.0)
                        wait_until(lambda: not dialog.isVisible(), 12.0, desc="设置入口扫码成功自动关闭")
                        wait_until(
                            lambda: getattr(settings, "_wb_login_dialog", None) is None,
                            3.0,
                            desc="设置页清空对话框引用",
                        )
                        wait_until(
                            lambda: settings.wbAccountCombo.currentData() == settings_expected_id,
                            5.0,
                            desc="设置页账号下拉选中新扫码账号",
                        )
                        assert settings.wbAccountCombo.findData(settings_expected_id) > 0
                        status_text = settings.wbImportStatusLabel.text()
                        assert "扫码设置用户" in status_text, f"设置页状态未含新账号昵称：{status_text}"
                        for secret in (OAUTH_ACCESS_TOKEN, OAUTH_REFRESH_TOKEN):
                            assert secret not in status_text, "设置页状态出现令牌"
                        wb_cfg = manager2.config.workbuddy
                        assert wb_cfg.provider == "workbuddy", wb_cfg.provider
                        assert wb_cfg.region == "cn" and wb_cfg.account_id == settings_expected_id
                        raw_text = manager2.config_path.read_text(encoding="utf-8")
                        raw_cfg = json.loads(raw_text)
                        assert raw_cfg["workbuddy"]["account_id"] == settings_expected_id
                        assert raw_cfg["workbuddy"]["provider"] == "workbuddy"
                        for secret in (OAUTH_ACCESS_TOKEN, OAUTH_REFRESH_TOKEN):
                            assert secret not in raw_text
                        records = workbuddy_module.WorkBuddyAccountStore(paths2.root).load()
                        assert len(records) == 1 and records[0].source == "oauth" and records[0].vault_path == ""
                        assert srv.count("POST", "/v2/plugin/auth/state") == 1
                        token_reqs = [
                            r
                            for r in srv.snapshot_requests()
                            if r["method"] == "GET" and r["path"] == "/v2/plugin/auth/token"
                        ]
                        assert len(token_reqs) == 1, f"设置入口应一次 token 轮询即成功，实际 {len(token_reqs)} 次"
                        assert srv.count("GET", "/v2/plugin/account") >= 1
                        ev.append(
                            "设置入口：region=cn 时点击 wbLoginButton 打开新会话 wbLoginDialog，mock 快速成功；"
                            "自动关闭后 wbAccountCombo 选中新账号，config.json account_id 更新、provider 仍为 workbuddy，"
                            "wbImportStatusLabel 含昵称且不含 token，账号 source=oauth"
                        )
                    finally:
                        _shutdown_wb_dialog(settings)
                    _wait_wb_idle(home2, 8.0, "设置入口扫码后 WorkBuddy 刷新")
        ev.append("清理：两处对话框已关闭、loopback mock 已停止、case11 临时根已删除")
        return ev
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 案例 12：WorkBuddy CN 扫码登录——区域守卫、失败/重试、取消、资料失败、瞬态恢复
# ---------------------------------------------------------------------------


def case12(run_dir: Path) -> list[str]:
    ev: list[str] = []
    case_dir = (run_dir / "case12").resolve()
    if case_dir.exists():
        shutil.rmtree(case_dir, ignore_errors=True)
    case_dir.mkdir(parents=True, exist_ok=True)
    try:
        # ---- A. global 区域守卫：设置页与主页积分弹层均不弹窗 ----
        with MockWorkBuddyOAuthServer() as srv:
            empty_vault = case_dir / "guard" / "empty-vault"
            empty_vault.mkdir(parents=True, exist_ok=True)
            manager, paths, app_dir = new_session(case_dir, "guard")
            configure(
                manager,
                "http://127.0.0.1:9",
                provider="none",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=40.0,
                workbuddy_provider="workbuddy",
                workbuddy_vault_dir=str(empty_vault),
                workbuddy_region="cn",
                workbuddy_account_id="",
                workbuddy_model="",
            )
            with wb_mock_bases(srv.url):
                with open_window(manager, paths, app_dir) as win:
                    home = win.home_view
                    _wait_wb_idle(home, 10.0, "区域守卫初始刷新")
                    win.show_settings()
                    pump(150)
                    settings = win.settings_view
                    assert settings.wbRegionCombo.currentData() == "cn", settings.wbRegionCombo.currentData()
                    idx = settings.wbRegionCombo.findData("global")
                    assert idx >= 0, "设置页区域下拉缺少 global"
                    if settings.wbRegionCombo.currentIndex() != idx:
                        settings.wbRegionCombo.setCurrentIndex(idx)
                        pump(80)
                    assert settings.wbRegionCombo.currentData() == "global"
                    login_btn = settings.findChild(QPushButton, "wbLoginButton")
                    assert login_btn is not None and login_btn.isEnabled(), "设置页缺少可用的 wbLoginButton"
                    login_btn.click()
                    pump(180)
                    assert getattr(settings, "_wb_login_dialog", None) is None, "global 区域仍打开扫码登录对话框"
                    assert not [d for d in settings.findChildren(QDialog, "wbLoginDialog") if d.isVisible()]
                    guard_status = settings.wbImportStatusLabel.text()
                    assert "仅支持国内 CN 账号" in guard_status, f"设置页守卫提示缺失：{guard_status}"
                    ev.append(
                        "设置页把区域下拉从 cn 切到 global 后点击 wbLoginButton：不弹窗，"
                        "wbImportStatusLabel 提示「仅支持国内 CN 账号」"
                    )
                    win.show_home()
                    pump(120)
                    assert home._wb_provider() == "workbuddy" and home._wb_region() == "cn"
                    home.creditsCapsuleButton.click()
                    pump(150)
                    pop = getattr(home, "_credits_popover", None)
                    assert pop is not None and pop.isVisible(), "积分弹层未打开"
                    assert pop.regionCombo.currentData() == "cn", pop.regionCombo.currentData()
                    global_idx = pop.regionCombo.findData("global")
                    assert global_idx >= 0, "积分弹层区域下拉缺少 global"
                    pop.regionCombo.setCurrentIndex(global_idx)
                    pump(220)
                    assert home._wb_region() == "global", f"积分弹层切换 global 未生效：{home._wb_region()}"
                    assert pop.isVisible(), "切换区域后积分弹层应保持打开"
                    assert pop.loginButton.isEnabled()
                    pop.loginButton.click()
                    pump(180)
                    assert getattr(home, "_wb_login_dialog", None) is None, "主页 global 区域仍打开扫码登录对话框"
                    assert not [d for d in home.findChildren(QDialog, "wbLoginDialog") if d.isVisible()]
                    notice = home.statusLabel.text()
                    assert "仅支持国内 CN 账号" in notice, f"主页守卫提示缺失：{notice}"
                    pop.close()
                    oauth_hits = [
                        r for r in srv.snapshot_requests() if str(r["path"]).startswith("/v2/plugin/auth/")
                    ]
                    assert not oauth_hits, "区域守卫场景不应发起任何 OAuth 请求"
                    ev.append(
                        "主页积分弹层把区域从 cn 切到 global 后触发 loginRequested：不弹窗，statusLabel 提示"
                        "「仅支持国内 CN 账号」；两处守卫均未发起 OAuth 请求"
                    )

        # ---- B. CN：state 500 重试 → 取消/新会话 → 资料无 uid 失败 → 503 瞬态恢复 ----
        access_bad = "acceptance-oauth-bad-access-not-real"
        access_good = "acceptance-oauth-good-access-not-real"
        expected_id = _wb_oauth_expected_account_id("oauth-uid-13")
        with MockWorkBuddyOAuthServer(
            state_actions=[
                status_action(500, {"code": 500, "message": "mock auth state down"}),
                {"kind": "auto"},
            ],
            token_actions=[
                {"kind": "pending"},
                {"kind": "pending"},
                {"kind": "pending"},
                oauth_token_success(access_token=access_bad),
                status_action(503, {"code": 503, "message": "mock token service unavailable"}),
                oauth_token_success(access_token=access_good),
            ],
            account_actions=[
                oauth_profile("", "无法识别用户"),
                oauth_profile("oauth-uid-13", "瞬态恢复用户"),
            ],
        ) as srv:
            empty_vault = case_dir / "errors" / "empty-vault"
            empty_vault.mkdir(parents=True, exist_ok=True)
            manager3, paths3, app_dir3 = new_session(case_dir, "errors")
            configure(
                manager3,
                "http://127.0.0.1:9",
                provider="none",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=40.0,
                workbuddy_provider="workbuddy",
                workbuddy_vault_dir=str(empty_vault),
                workbuddy_region="cn",
                workbuddy_account_id="",
                workbuddy_model="",
            )
            with wb_mock_bases(srv.url):
                with open_window(manager3, paths3, app_dir3) as win3:
                    home3 = win3.home_view
                    _wait_wb_idle(home3, 10.0, "错误场景初始刷新")
                    win3.show_settings()
                    pump(150)
                    settings = win3.settings_view
                    assert settings.wbRegionCombo.currentData() == "cn"
                    login_btn = settings.findChild(QPushButton, "wbLoginButton")
                    assert login_btn is not None and login_btn.isEnabled(), "设置页缺少可用的 wbLoginButton"
                    try:
                        # 1) state 首次 HTTP 500 → 可读错误 + 重试可用 + 清空二维码/链接
                        login_btn.click()
                        pump(150)
                        dialog = getattr(settings, "_wb_login_dialog", None)
                        assert dialog is not None and dialog.isVisible(), "设置页未打开 wbLoginDialog"
                        status = dialog.findChild(QLabel, "wbLoginStatusLabel")
                        retry_btn = dialog.findChild(QPushButton, "wbLoginRetryButton")
                        qr, link = _wb_login_qr_and_link(dialog)
                        assert status is not None and retry_btn is not None
                        wait_until(
                            lambda: retry_btn.isEnabled()
                            and "HTTP 500" in status.text()
                            and link.text() == ""
                            and qr.pixmap().isNull(),
                            8.0,
                            desc="state 500 后显示可读错误、清空二维码/链接并启用重试",
                        )
                        assert dialog.isVisible(), "state 失败后对话框应保持打开"
                        ev.append(
                            "state 上游首次 HTTP 500：对话框保持打开，状态显示可读错误（含 HTTP 500），"
                            "二维码与链接清空，重新生成二维码按钮可用"
                        )

                        # 2) 点击重试 → 新二维码；取消 → 关闭且后续 2.6s 无该 state 轮询
                        retry_btn.click()
                        pump(150)
                        qr, link = _wait_wb_login_qr(dialog, 8.0)
                        states = srv.issued()
                        assert len(states) == 1, f"重试后 state 发放次数异常：{len(states)}"
                        state_a = states[0]
                        assert link.text() == srv.auth_url_for(state_a), "重试后登录链接与 mock authUrl 不一致"
                        login_id_a = str(getattr(dialog, "_login_id", "") or "")
                        assert login_id_a.startswith("wbo_"), "登录会话缺少 wbo_ 前缀 login_id"
                        wait_until(
                            lambda: srv.count_token_requests(state_a) >= 1,
                            4.0,
                            desc="重试后首次 token 轮询",
                        )
                        cancel_btn = dialog.findChild(QPushButton, "wbLoginCancelButton")
                        assert cancel_btn is not None and cancel_btn.isEnabled()
                        cancel_btn.click()
                        pump(150)
                        _wait_wb_dialog_closed(settings, dialog, 4.0)
                        assert not workbuddy_module.WorkBuddyAccountStore(paths3.root).load(), "取消后不应保存账号"
                        baseline = srv.count_token_requests(state_a)
                        pump(2600)
                        assert srv.count_token_requests(state_a) == baseline, (
                            "取消后 2.6s 内 mock 仍收到该 state 的 token 轮询"
                        )
                        ev.append(
                            "重试生成新二维码并进入轮询；点击取消后对话框关闭，后续 2.6s 内未再收到该 state 的"
                            " token 请求，且无账号保存"
                        )

                        # 3) 再次打开 → 新 state / login_id
                        login_btn.click()
                        pump(150)
                        dialog2 = getattr(settings, "_wb_login_dialog", None)
                        assert dialog2 is not None and dialog2.isVisible(), "取消后无法再次打开扫码登录"
                        qr2, link2 = _wait_wb_login_qr(dialog2, 8.0)
                        states = srv.issued()
                        assert len(states) >= 2, f"再次打开未发放新 state：{len(states)}"
                        state_b = states[-1]
                        assert state_b != state_a, "再次打开复用了旧 state"
                        assert link2.text() != srv.auth_url_for(state_a), "再次打开复用了旧登录链接"
                        login_id_b = str(getattr(dialog2, "_login_id", "") or "")
                        assert login_id_b.startswith("wbo_") and login_id_b != login_id_a, "再次打开未生成新 login_id"
                        wait_until(
                            lambda: srv.count_token_requests(state_b) >= 1,
                            4.0,
                            desc="第二次登录首次 token 轮询",
                        )
                        cancel_btn2 = dialog2.findChild(QPushButton, "wbLoginCancelButton")
                        assert cancel_btn2 is not None
                        cancel_btn2.click()
                        pump(150)
                        _wait_wb_dialog_closed(settings, dialog2, 4.0)
                        ev.append(
                            "取消后再次点击扫码登录：生成新的 state 与 login_id，二维码和登录链接均与前次不同"
                        )

                        # 4) token 成功但资料无 uid（legacy 404、非 JWT）→ 可读失败、清空、重试可用、不保存
                        login_btn.click()
                        pump(150)
                        dialog3 = getattr(settings, "_wb_login_dialog", None)
                        assert dialog3 is not None and dialog3.isVisible(), "资料失败场景未打开对话框"
                        qr3, link3 = _wait_wb_login_qr(dialog3, 8.0)
                        status3 = dialog3.findChild(QLabel, "wbLoginStatusLabel")
                        retry3 = dialog3.findChild(QPushButton, "wbLoginRetryButton")
                        assert status3 is not None and retry3 is not None
                        wait_until(
                            lambda: retry3.isEnabled()
                            and "无法识别这个账号" in status3.text()
                            and link3.text() == ""
                            and qr3.pixmap().isNull(),
                            10.0,
                            desc="资料无 uid 时失败、清空二维码/链接并启用重试",
                        )
                        assert dialog3.isVisible(), "资料失败后对话框应保持打开"
                        assert srv.count("GET", "/v2/plugin/login/account") >= 1, (
                            "资料缺少 uid 时应回退 legacy 资料端点"
                        )
                        assert not workbuddy_module.WorkBuddyAccountStore(paths3.root).load(), (
                            "资料失败不应保存账号"
                        )
                        ev.append(
                            "token 成功但资料无 uid（legacy 404、非 JWT）：对话框显示「无法识别这个账号」可读错误，"
                            "二维码与链接清空，重新生成按钮可用，未保存账号"
                        )
                        cancel3 = dialog3.findChild(QPushButton, "wbLoginCancelButton")
                        assert cancel3 is not None
                        cancel3.click()
                        pump(120)
                        _wait_wb_dialog_closed(settings, dialog3, 4.0)

                        # 5) token 首次 503 瞬态错误 → 状态提示且保持打开 → 下次轮询成功
                        login_btn.click()
                        pump(150)
                        dialog4 = getattr(settings, "_wb_login_dialog", None)
                        assert dialog4 is not None and dialog4.isVisible(), "瞬态恢复场景未打开对话框"
                        qr4, link4 = _wait_wb_login_qr(dialog4, 8.0)
                        status4 = dialog4.findChild(QLabel, "wbLoginStatusLabel")
                        assert status4 is not None
                        wait_until(
                            lambda: "网络异常，正在重试…" in status4.text() and "503" in status4.text(),
                            8.0,
                            desc="token 503 后状态提示网络异常正在重试",
                        )
                        assert dialog4.isVisible(), "瞬态错误后对话框应保持打开"
                        assert not qr4.pixmap().isNull() and link4.text() != "", (
                            "瞬态错误不应清空二维码与登录链接"
                        )
                        state_d = srv.issued()[-1]
                        wait_until(lambda: not dialog4.isVisible(), 12.0, desc="503 后下一次轮询成功并自动关闭")
                        _wait_wb_dialog_closed(settings, dialog4, 4.0)
                        wait_until(
                            lambda: settings.wbAccountCombo.currentData() == expected_id,
                            6.0,
                            desc="瞬态恢复后设置页选中新账号",
                        )
                        assert manager3.config.workbuddy.account_id == expected_id
                        assert manager3.config.workbuddy.provider == "workbuddy"
                        assert manager3.config.workbuddy.region == "cn"
                        status_text = settings.wbImportStatusLabel.text()
                        assert "瞬态恢复用户" in status_text, f"设置页状态未含新账号昵称：{status_text}"
                        assert srv.count_token_requests(state_d) >= 2, "瞬态恢复应至少经历两次 token 轮询"
                        records = workbuddy_module.WorkBuddyAccountStore(paths3.root).load()
                        assert len(records) == 1 and records[0].account_id == expected_id
                        assert records[0].source == "oauth" and records[0].vault_path == ""
                        raw_text = manager3.config_path.read_text(encoding="utf-8")
                        store_text = (paths3.root / "workbuddy_accounts.json").read_text(encoding="utf-8")
                        for secret in (
                            OAUTH_ACCESS_TOKEN,
                            OAUTH_REFRESH_TOKEN,
                            access_bad,
                            access_good,
                        ):
                            assert secret not in raw_text, "config.json 出现明文 token"
                            assert secret not in store_text, "workbuddy_accounts.json 出现明文 token"
                        for item in srv.snapshot_requests():
                            low = str(item["path"]).lower()
                            for word in ("refresh", "checkin", "checkout"):
                                assert word not in low, f"出现未预期写请求：{item['method']} {item['path']}"
                        ev.append(
                            "token 端首次 HTTP 503：状态提示「网络异常，正在重试…（…503…）」且对话框与二维码保持；"
                            "轮询间隔后成功 → 对话框自动关闭、账号保存（source=oauth）、设置页选中账号且 config 更新，"
                            "config 与账号存储均无明文 token；全程无 refresh/checkin/checkout 请求"
                        )
                    finally:
                        _shutdown_wb_dialog(settings)
                    _wait_wb_idle(home3, 8.0, "错误场景扫码后 WorkBuddy 刷新")
        ev.append("清理：全部对话框已关闭、loopback mock 已停止、case12 临时根已删除")
        return ev
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)



# ---------------------------------------------------------------------------
# 案例 13-14：WorkBuddy 联网搜索（127.0.0.1 loopback mock）
# ---------------------------------------------------------------------------

WB_SEARCH_RESULTS = [
    {
        "title": "光合作用 - 百度百科",
        "url": "https://baike.baidu.com/item/%E5%85%89%E5%90%88%E4%BD%9C%E7%94%A8/121882",
        "snippet": "光合作用是绿色植物利用光能，把二氧化碳和水转化成储存能量的有机物并释放氧气的过程。",
        "date": "2024-01-01",
    },
    {
        "title": "光合作用 - 维基百科，自由的百科全书",
        "url": "https://zh.wikipedia.org/wiki/%E5%85%89%E5%90%88%E4%BD%9C%E7%94%A8",
        "snippet": "光合作用（Photosynthesis）是植物、藻类和蓝细菌利用光能合成有机物的过程。",
    },
    {
        "title": "光合作用的意义 - 中国政府网",
        "url": "https://www.gov.cn/xinwen/2024-01/01/content_0000001.htm",
        "snippet": "光合作用维持大气中氧气和二氧化碳的平衡，是生物圈能量流动的基础。",
    },
]


def _seed_fake_wb_account(storage_root: Path) -> None:
    now = int(time.time())
    payload = {
        "version": 1,
        "accounts": [
            {
                "region": "cn",
                "account_id": FAKE_ACCOUNT_ID,
                "uid": FAKE_ACCOUNT_UID,
                "nickname": FAKE_NICKNAME,
                "domain": FAKE_DOMAIN,
                "auth": {
                    "accessToken": FAKE_ACCESS_TOKEN,
                    "refreshToken": FAKE_REFRESH_TOKEN,
                    "expiresAt": now + 24 * 3600,
                    "refreshExpiresAt": now + 30 * 24 * 3600,
                    "lastRefreshTime": now,
                    "domain": FAKE_DOMAIN,
                },
            }
        ],
    }
    imported = workbuddy_module.import_accounts_payload(storage_root, payload)
    assert imported == 1, f"seed fake WorkBuddy account imported={imported}"
    records = workbuddy_module.WorkBuddyAccountStore(storage_root).load()
    assert len(records) == 1 and records[0].region == "cn", [r.region for r in records]
    assert records[0].account_id == FAKE_ACCOUNT_ID and records[0].refresh_token


def _wb_device_state(storage_root: Path) -> tuple[bool, int | None, str]:
    path = Path(storage_root) / "workbuddy_device.json"
    if not path.is_file():
        return False, None, ""
    raw = path.read_bytes()
    return True, path.stat().st_mtime_ns, hashlib.sha256(raw).hexdigest()


def _wb_endpoint_counts(srv: MockWorkBuddyServer) -> dict[str, int]:
    return {
        "search": len(srv.search_requests),
        "refresh": len(srv.refresh_requests),
        "billing": len(srv.credits_requests),
        "catalog": len(srv.catalog_requests),
        "chat": len(srv.chat_requests),
    }


def _wb_counts_delta(before: dict[str, int], srv: MockWorkBuddyServer) -> dict[str, int]:
    after = _wb_endpoint_counts(srv)
    return {key: after[key] - before[key] for key in before}


def _ask_and_wait_search(home, question: str, answer_marker: str, timeout_s: float = 12.0) -> dict:
    before_len = len(home._display)
    home.questionEdit.setPlainText(question)
    home.sendButton.click()
    wait_request_done(home, "ready", timeout_s)
    wait_until(
        lambda: len(home._display) >= before_len + 2
        and home._display[-1].get("role") == "assistant"
        and home._display[-1].get("sources_state") in ("done", "failed")
        and home._sources_state == home._display[-1].get("sources_state")
        and not home.has_live_workers(),
        timeout_s,
        desc=f"问答与来源渲染收尾（{question[:14]}）",
    )
    entry = home._display[-1]
    assert entry.get("role") == "assistant", entry
    plain = home.answerBrowser.toPlainText()
    assert answer_marker in plain, f"答案未渲染到界面：{answer_marker!r}"
    return entry


def _assert_verified_wb_sources(home, label: str) -> None:
    sources = list(home._sources)
    assert len(sources) == len(WB_SEARCH_RESULTS), f"{label}: 来源条数 {len(sources)}"
    assert home._source_notice == "", f"{label}: 成功场景不应有 notice：{home._source_notice!r}"
    assert home._sources_state == "done", f"{label}: sources_state={home._sources_state}"
    for item, expected in zip(sources, WB_SEARCH_RESULTS):
        assert item.verified is True and item.is_search_entry is False, f"{label}: {item.url} 未标记已核实"
        assert item.url == expected["url"], f"{label}: 来源顺序/URL 不一致 {item.url}"
        assert item.title == expected["title"], f"{label}: 标题不一致 {item.title!r}"
    entry = home._display[-1]
    entry_sources = list(entry.get("sources") or [])
    assert entry.get("sources_state") == "done" and entry.get("source_notice") == ""
    assert len(entry_sources) == len(WB_SEARCH_RESULTS), f"{label}: entry 来源条数 {len(entry_sources)}"
    assert all(item.get("verified") is True and item.get("is_search_entry") is False for item in entry_sources)
    hrefs = anchors_from_html(home.answerBrowser.toHtml())
    expected_hrefs = [unquote(item["url"]) for item in WB_SEARCH_RESULTS]
    actual_hrefs = [unquote(h) for h in hrefs]
    assert actual_hrefs[-len(expected_hrefs):] == expected_hrefs, (
        f"{label}: 页面来源链接不一致 {hrefs}"
    )
    plain = home.answerBrowser.toPlainText()
    assert "未核实" not in plain and "搜索入口" not in plain, f"{label}: 成功场景出现未核实/搜索入口文案"
    fallback_url = baike_search_url(extract_keyword(home._last_question))
    assert fallback_url not in hrefs, f"{label}: 成功场景混入未核实百度百科搜索入口"


def _assert_fallback_turn(home, question: str, hrefs_before: int, label: str) -> None:
    """多轮对话版未核实入口断言：旧轮来源仍在记录中，只校验本轮新增的唯一链接。"""
    keyword = extract_keyword(question)
    expected_url = baike_search_url(keyword)
    assert len(home._sources) == 1, f"{label}: 来源应仅 1 条未核实入口，实际 {len(home._sources)}"
    item = home._sources[0]
    assert item.url == expected_url, f"{label}: URL 不是未核实百度百科入口 {item.url}"
    assert item.verified is False and item.is_search_entry is True, f"{label}: 入口未标记未核实"
    assert item.source_name == "百度百科", f"{label}: source_name={item.source_name}"
    assert "未核实" in item.snippet or "搜索入口" in item.snippet, f"{label}: snippet={item.snippet!r}"
    assert "未核实" in item.title or "搜索入口" in item.title, f"{label}: title={item.title!r}"
    assert "未核实" in home._source_notice, f"{label}: notice 缺少未核实说明 {home._source_notice!r}"
    entry = home._display[-1]
    entry_sources = list(entry.get("sources") or [])
    assert len(entry_sources) == 1 and entry.get("sources_state") == "done", (
        f"{label}: entry 来源状态异常 {entry_sources} / {entry.get('sources_state')}"
    )
    hrefs = anchors_from_html(home.answerBrowser.toHtml())
    assert len(hrefs) == hrefs_before + 1, (
        f"{label}: 本轮应仅新增 1 条搜索入口链接，实际新增 {len(hrefs) - hrefs_before}：{hrefs[hrefs_before:]}"
    )
    assert hrefs[-1] == expected_url, f"{label}: 最新页面链接不是未核实入口 {hrefs[-3:]}"
    plain = home.answerBrowser.toPlainText()
    assert "未核实" in plain or "搜索入口" in plain, f"{label}: 页面未渲染未核实说明"
    opened, _open = fake_link_recorder()
    with mock.patch.object(home_view_module.webbrowser, "open", side_effect=_open):
        home.answerBrowser.anchorClicked.emit(QUrl(item.url))
        pump(30)
    assert [unquote(x) for x in opened] == [unquote(expected_url)], f"{label}: 点击未核实入口未交给浏览器"


@contextmanager
def _capture_root_logs():
    """临时收集 root logger 的格式化日志（含异常堆栈），用于断言上游细节不泄露。"""
    captured: list[str] = []

    class _Collector(logging.Handler):
        def emit(self, record):
            try:
                captured.append(self.format(record))
            except Exception:
                captured.append(str(record.getMessage()))

    handler = _Collector(level=logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield captured
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


def _assert_marker_absent(home, marker: str, label: str) -> None:
    html_text = home.answerBrowser.toHtml()
    surfaces = {
        "source_notice": str(home._source_notice),
        "home._sources": repr(list(home._sources)),
        "display entry": repr(home._display[-1]),
        "answerBrowser html": html_text,
        "answerBrowser plain": home.answerBrowser.toPlainText(),
        "anchors": repr(anchors_from_html(html_text)),
    }
    leaked = [name for name, text in surfaces.items() if marker in text]
    assert not leaked, f"{label}: 上游错误细节泄露到 {leaked}"


def _assert_verified_sources(
    home,
    expected_items: list[dict],
    label: str,
    hrefs_before: int | None = None,
) -> None:
    """通用已核实来源断言：expected_items 已按最终渲染顺序（host_rank 稳定排序）给出。

    多轮对话中历史来源仍在页面里：传入 hrefs_before 时只校验本轮新增链接（恰等于预期来源）。
    """
    sources = list(home._sources)
    assert len(sources) == len(expected_items), (
        f"{label}: 来源条数 {len(sources)} != {len(expected_items)}"
    )
    assert home._source_notice == "", f"{label}: 成功场景不应有 notice：{home._source_notice!r}"
    assert home._sources_state == "done", f"{label}: sources_state={home._sources_state}"
    for item, expected in zip(sources, expected_items):
        assert item.verified is True and item.is_search_entry is False, f"{label}: {item.url} 未标记已核实"
        assert item.url == expected["url"], f"{label}: 来源顺序/URL 不一致 {item.url}"
        assert item.title == expected["title"], f"{label}: 标题不一致 {item.title!r}"
        if "snippet" in expected:
            assert item.snippet == expected["snippet"], f"{label}: 摘要不一致 {item.snippet!r}"
    entry = home._display[-1]
    entry_sources = list(entry.get("sources") or [])
    assert entry.get("sources_state") == "done" and entry.get("source_notice") == "", (
        f"{label}: entry 来源状态异常"
    )
    assert len(entry_sources) == len(expected_items), f"{label}: entry 来源条数 {len(entry_sources)}"
    assert all(item.get("verified") is True and item.get("is_search_entry") is False for item in entry_sources)
    hrefs = anchors_from_html(home.answerBrowser.toHtml())
    expected_hrefs = [unquote(item["url"]) for item in expected_items]
    if hrefs_before is None:
        scoped_hrefs = hrefs
    else:
        assert len(hrefs) == hrefs_before + len(expected_hrefs), (
            f"{label}: 本轮应仅新增 {len(expected_hrefs)} 条来源链接，"
            f"实际 {len(hrefs) - hrefs_before}：{hrefs[hrefs_before:]}"
        )
        scoped_hrefs = hrefs[hrefs_before:]
    actual_hrefs = [unquote(h) for h in scoped_hrefs]
    assert actual_hrefs == expected_hrefs, f"{label}: 本轮页面来源链接不一致 {scoped_hrefs}"
    plain = home.answerBrowser.toPlainText()
    for expected in expected_items:
        assert expected["title"] in plain, f"{label}: 页面未渲染来源标题 {expected['title']!r}"
    if hrefs_before is None:
        assert "未核实" not in plain and "搜索入口" not in plain, f"{label}: 成功场景出现未核实/搜索入口文案"
    else:
        entry_text = str(entry.get("text") or "")
        assert "未核实" not in entry_text and "搜索入口" not in entry_text, (
            f"{label}: 本轮答案文本出现未核实/搜索入口文案"
        )
    fallback_url = unquote(baike_search_url(extract_keyword(home._last_question)))
    assert fallback_url not in actual_hrefs, f"{label}: 成功场景混入未核实百度百科搜索入口"


def case13(run_dir: Path) -> list[str]:
    """WorkBuddy 联网搜索成功全链路（设置/独立于模型/来源渲染/无额外积分请求）。"""
    ev: list[str] = []
    case_dir = run_dir / "case13"
    case_dir.mkdir(parents=True, exist_ok=True)
    empty_vault = case_dir / "empty-vault"
    empty_vault.mkdir(parents=True, exist_ok=True)
    question = "光合作用是什么？"
    answer_chunks = ["光合作用是绿色植物利用光能合成有机物的过程，", "同时释放氧气。"]
    try:
        with (
            MockWorkBuddyServer(
                search_results=WB_SEARCH_RESULTS,
                first_token_delay=0.03,
                chunk_delay=0.01,
            ) as wb_srv,
            mock_server(mode="normal", chunks=answer_chunks, first_token_delay=0.03, chunk_delay=0.0) as llm_srv,
            wb_mock_bases(wb_srv.url),
        ):
            manager, paths, app_dir = new_session(case_dir, "flow")
            configure(
                manager,
                llm_srv.url,
                provider="none",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=40.0,
                search_timeout=2.0,
                max_results=4,
                workbuddy_provider="openai",
                workbuddy_vault_dir=empty_vault,
                workbuddy_region="cn",
                workbuddy_account_id="",
            )
            _seed_fake_wb_account(paths.root)
            assert manager.config.search.provider == "none"
            assert manager.get_search_api_key() == ""
            with open_window(manager, paths, app_dir) as win:
                home = win.home_view
                win.show_settings()
                pump(80)
                settings = win.settings_view
                wb_index = settings.searchProviderCombo.findData("workbuddy")
                assert wb_index >= 0, [
                    settings.searchProviderCombo.itemData(i)
                    for i in range(settings.searchProviderCombo.count())
                ]
                settings.searchProviderCombo.setCurrentIndex(wb_index)
                pump(40)
                assert settings.searchProviderCombo.currentData() == "workbuddy"
                assert settings.searchWorkBuddyHintLabel.isVisible(), "WorkBuddy 搜索提示应可见"
                hint_text = settings.searchWorkBuddyHintLabel.text()
                assert "WorkBuddy" in hint_text and "无需 API Key" in hint_text, hint_text
                assert not settings.searchApiKeyEdit.isEnabled(), "WorkBuddy 搜索不应允许编辑 API Key"
                assert not settings.searchBaseUrlRow.isVisible(), "WorkBuddy 搜索应隐藏 Base URL 行"
                cn_index = settings.wbRegionCombo.findData("cn")
                assert cn_index >= 0
                settings.wbRegionCombo.setCurrentIndex(cn_index)
                pump(30)
                auto_index = settings.wbAccountCombo.findData("")
                assert auto_index >= 0, [
                    settings.wbAccountCombo.itemData(i)
                    for i in range(settings.wbAccountCombo.count())
                ]
                settings.wbAccountCombo.setCurrentIndex(auto_index)
                settings.saveButton.click()
                pump(140)
                assert settings.saveStatusLabel.text().startswith("已保存并生效"), settings.saveStatusLabel.text()

                cfg = manager.config
                assert cfg.search.provider == "workbuddy" and cfg.search.base_url == "", (
                    cfg.search.provider,
                    cfg.search.base_url,
                )
                assert manager.get_search_api_key() == "", "WorkBuddy 搜索不应需要或保存搜索 Key"
                assert cfg.workbuddy.region == "cn" and cfg.workbuddy.account_id == "", (
                    cfg.workbuddy.region,
                    cfg.workbuddy.account_id,
                )
                assert cfg.workbuddy.provider == "openai" and cfg.workbuddy.vault_dir == str(empty_vault)
                cfg_json = json.loads(Path(manager.config_path).read_text(encoding="utf-8"))
                search_json = cfg_json.get("search") or {}
                assert search_json.get("provider") == "workbuddy", search_json.get("provider")
                assert (search_json.get("base_url") or "") == "", search_json.get("base_url")
                assert not search_json.get("api_key_enc") and not search_json.get("api_key"), (
                    "config.json 不应包含搜索 Key"
                )
                ev.append(
                    "设置页选择 WorkBuddy 搜索：hint 可见、API Key 编辑禁用、Base 行隐藏；保存后 config.json "
                    "search.provider=workbuddy、base_url=''、未保存搜索 Key，workbuddy.region=cn、account_id=''（自动选首个）"
                )

                win.show_settings()
                pump(80)
                assert settings.searchProviderCombo.currentData() == "workbuddy"
                assert settings.searchWorkBuddyHintLabel.isVisible()
                assert not settings.searchApiKeyEdit.isEnabled()
                assert not settings.searchBaseUrlRow.isVisible()
                assert settings.wbRegionCombo.currentData() == "cn"
                assert settings.wbAccountCombo.currentData() == ""
                reloaded = ConfigManager(paths)
                reloaded.load()
                assert reloaded.config.search.provider == "workbuddy"
                assert reloaded.config.search.base_url == ""
                assert reloaded.config.search.max_results == 4
                ev.append(
                    "重新打开设置并重新 load config.json：搜索 provider/可见性保持 WorkBuddy，region=cn、account_id 自动为空"
                )

                win.show_home()
                pump(80)
                _wait_wb_idle(home, 6.0, "case13 HomeView 首屏空闲")
                before_counts = _wb_endpoint_counts(wb_srv)
                before_llm = llm_srv.chat_request_count
                before_device = _wb_device_state(paths.root)
                assert before_counts == {
                    "search": 0,
                    "refresh": 0,
                    "billing": 0,
                    "catalog": 0,
                    "chat": 0,
                }, before_counts

                _ask_and_wait_search(home, question, "同时释放氧气", 12.0)
                delta = _wb_counts_delta(before_counts, wb_srv)
                assert delta["search"] == 1, delta
                assert delta["refresh"] == 0 and delta["billing"] == 0 and delta["catalog"] == 0 and delta["chat"] == 0, delta
                assert llm_srv.chat_request_count == before_llm + 1, (before_llm, llm_srv.chat_request_count)
                assert _wb_device_state(paths.root) == before_device, "搜索过程中改写了 workbuddy_device.json"

                assert len(wb_srv.search_requests) == 1, len(wb_srv.search_requests)
                rec = wb_srv.search_requests[0]
                assert rec["method"] == "POST" and rec["path"] == "/agenttool/v1/search", (rec["method"], rec["path"])
                headers = rec["headers"]
                assert headers.get("authorization") == "Bearer " + FAKE_ACCESS_TOKEN, "Authorization 未使用假账号 Bearer 令牌"
                assert "application/json" in headers.get("accept", "").lower(), headers.get("accept")
                assert "application/json" in headers.get("content-type", "").lower(), headers.get("content-type")
                allowed = {
                    "host",
                    "content-length",
                    "accept-encoding",
                    "user-agent",
                    "connection",
                    "accept",
                    "content-type",
                    "authorization",
                }
                unexpected = sorted(name for name in headers if name not in allowed or name.startswith("x-"))
                assert not unexpected, f"搜索请求携带额外业务头：{unexpected}"
                assert rec["body"] == {"query": question, "max_results": 4}, rec["body"]
                ev.append(
                    "Home 提问后 mock 收到 1 次 POST /agenttool/v1/search：仅 Accept/Content-Type/Authorization(Bearer 假令牌) "
                    "与 http.client 自动头，无 X-Device-Id 等业务头；body query 与问题一致、max_results=4"
                )

                _assert_verified_wb_sources(home, "case13 UI")
                assert len(anchors_from_html(home.answerBrowser.toHtml())) == 3, "case13 首轮应仅渲染 3 条来源链接"
                opened, _open = fake_link_recorder()
                with mock.patch.object(home_view_module.webbrowser, "open", side_effect=_open):
                    home.answerBrowser.anchorClicked.emit(QUrl(WB_SEARCH_RESULTS[1]["url"]))
                    pump(30)
                assert [unquote(x) for x in opened] == [unquote(WB_SEARCH_RESULTS[1]["url"])], (
                    "点击已核实来源未交给系统浏览器（已用假记录器拦截）"
                )
                ev.append(
                    "HomeView 内联来源渲染 3 条已核实 WorkBuddy 结果（百度百科/维基百科/中国政府网，顺序与标题/href 与 mock 一致），"
                    "无未核实回退条目与 notice；点击来源由假记录器捕获"
                )

                direct = search_sources(
                    manager.config.search,
                    manager.get_search_api_key(),
                    question,
                    workbuddy_config=manager.config.workbuddy,
                    storage_root=paths.root,
                )
                assert direct.used_fallback is False, "search_sources 成功结果却标记 used_fallback"
                assert direct.provider == "workbuddy", direct.provider
                assert direct.notice == "", direct.notice
                assert len(direct.sources) == 3 and all(s.verified and not s.is_search_entry for s in direct.sources)
                assert len(wb_srv.search_requests) == 2, "UI 1 次 + 直接调用 1 次应共 2 次搜索"
                assert wb_srv.refresh_count == 0 and len(wb_srv.refresh_requests) == 0
                delta2 = _wb_counts_delta(before_counts, wb_srv)
                assert delta2 == {"search": 2, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta2
                assert len(wb_srv.credits_requests) == 0 and len(wb_srv.catalog_requests) == 0 and len(wb_srv.chat_requests) == 0
                assert _wb_device_state(paths.root) == before_device, "直接调用搜索后 workbuddy_device.json 发生变化"
                ev.append(
                    "search_sources 直接调用：used_fallback=False、provider=workbuddy、notice=''、3 条均 verified；"
                    "刷新/积分/目录/对话 mock 计数始终为 0"
                )

                win.show_about()
                pump(100)
                about_label = win.about_view.aboutWorkBuddyLabel.text()
                assert "联网搜索：WorkBuddy（复用上述账号）" in about_label, about_label
                assert "OpenAI 兼容回退" in about_label, about_label
                assert "WorkBuddy 账号：CN 1 个" in about_label, about_label
                assert str(empty_vault) in about_label, about_label
                ev.append("About 摘要含「联网搜索：WorkBuddy（复用上述账号）」，模型来源 OpenAI 兼容回退、CN 账号 1 个")
                ev.append(
                    f"基线→搜索后端点增量：{delta2}；搜索前后 workbuddy_device.json 状态一致（exists={before_device[0]}）；"
                    f"LLM 请求 +1（OpenAI 兼容 mock）"
                )
        return ev
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


def case14(run_dir: Path) -> list[str]:
    """WorkBuddy 搜索失败回退、错误映射与令牌刷新（只重试一次），含刷新错误脱敏/失效字样/URL 过滤/预刷新失败回归。"""
    ev: list[str] = []
    case_dir = run_dir / "case14"
    case_dir.mkdir(parents=True, exist_ok=True)
    empty_vault = case_dir / "empty-vault"
    empty_vault.mkdir(parents=True, exist_ok=True)
    answer_chunks = ["光合作用需要光能、二氧化碳和水，", "同时释放氧气并储存能量。"]
    answer_marker = "同时释放氧气"
    try:
        with (
            MockWorkBuddyServer(
                search_results=WB_SEARCH_RESULTS,
                first_token_delay=0.02,
                chunk_delay=0.0,
            ) as wb_srv,
            mock_server(mode="normal", chunks=answer_chunks, first_token_delay=0.02, chunk_delay=0.0) as llm_srv,
            wb_mock_bases(wb_srv.url),
        ):
            manager, paths, app_dir = new_session(case_dir, "flow")
            configure(
                manager,
                llm_srv.url,
                provider="workbuddy",
                search_key="",
                asr_mode="disabled",
                first_timeout=8.0,
                total_timeout=30.0,
                search_timeout=6.0,
                max_results=4,
                workbuddy_provider="openai",
                workbuddy_vault_dir=empty_vault,
                workbuddy_region="cn",
                workbuddy_account_id="",
            )
            _seed_fake_wb_account(paths.root)
            with open_window(manager, paths, app_dir) as win:
                home = win.home_view
                pump(60)
                _wait_wb_idle(home, 5.0, "case14 初始空闲")
                assert len(wb_srv.search_requests) == 0 and len(wb_srv.refresh_requests) == 0, (
                    "首屏不应自动发搜索/刷新请求"
                )

                def ask(question: str) -> tuple[dict[str, int], int]:
                    before = _wb_endpoint_counts(wb_srv)
                    before_llm = llm_srv.chat_request_count
                    hrefs_before = len(anchors_from_html(home.answerBrowser.toHtml()))
                    _ask_and_wait_search(home, question, answer_marker, 12.0)
                    assert llm_srv.chat_request_count == before_llm + 1, "每次提问应恰有 1 次 LLM mock 请求"
                    return _wb_counts_delta(before, wb_srv), hrefs_before

                # A) 401 → 刷新一次 → 重试成功
                q_a = "光合作用需要哪些条件？"
                wb_srv.search_script[:] = ["401", "ok"]
                wb_srv.refresh_script[:] = ["ok"]
                rc_before = wb_srv.refresh_count
                delta_a, _ = ask(q_a)
                assert delta_a == {"search": 2, "refresh": 1, "billing": 0, "catalog": 0, "chat": 0}, delta_a
                assert wb_srv.refresh_count == rc_before + 1
                assert wb_srv.search_requests[-2]["headers"].get("authorization") == "Bearer " + FAKE_ACCESS_TOKEN, (
                    "A: 第 1 次搜索未使用初始假令牌"
                )
                token_a = wb_srv.last_refreshed_access_token
                assert token_a and token_a != FAKE_ACCESS_TOKEN
                assert wb_srv.search_requests[-1]["headers"].get("authorization") == "Bearer " + token_a, (
                    "A: 重试搜索未使用刷新后的新令牌"
                )
                refresh_a = wb_srv.refresh_requests[-1]
                assert refresh_a["method"] == "POST" and refresh_a["path"] == "/v2/plugin/auth/token/refresh", (
                    refresh_a["method"],
                    refresh_a["path"],
                )
                assert refresh_a["headers"].get("x-refresh-token") == FAKE_REFRESH_TOKEN, "A: 刷新请求未携带假 refreshToken"
                assert refresh_a["headers"].get("x-auth-refresh-source") == "workbuddy", (
                    refresh_a["headers"].get("x-auth-refresh-source")
                )
                _assert_verified_wb_sources(home, "case14-A")
                records = workbuddy_module.WorkBuddyAccountStore(paths.root).load()
                assert len(records) == 1 and records[0].access_token == token_a
                assert records[0].refresh_token == FAKE_REFRESH_TOKEN
                ev.append(
                    "A 401：search 2 次（先旧假令牌 401，刷新 1 次后新假令牌成功）、refresh 1 次；刷新后 store 更新令牌且 "
                    "refreshToken 未轮换；UI 3 条已核实来源、无 notice、答案正常"
                )

                # B) 12153 → 刷新一次 → 重试成功
                q_b = "光合作用释放什么气体？"
                prev_token_b = wb_srv.last_refreshed_access_token
                rc_before = wb_srv.refresh_count
                wb_srv.search_script[:] = ["12153", "ok"]
                wb_srv.refresh_script[:] = ["ok"]
                delta_b, _ = ask(q_b)
                assert delta_b == {"search": 2, "refresh": 1, "billing": 0, "catalog": 0, "chat": 0}, delta_b
                assert wb_srv.refresh_count == rc_before + 1
                assert wb_srv.search_requests[-2]["headers"].get("authorization") == "Bearer " + prev_token_b, (
                    "B: 第 1 次搜索未使用 A 刷新后的假令牌"
                )
                token_b = wb_srv.last_refreshed_access_token
                assert token_b and token_b != prev_token_b
                assert wb_srv.search_requests[-1]["headers"].get("authorization") == "Bearer " + token_b, (
                    "B: 重试搜索未使用新令牌"
                )
                _assert_verified_wb_sources(home, "case14-B")
                ev.append(
                    "B 12153：200 信封 code=12153 → 刷新 1 次并重试成功（search 2 次、refresh 1 次）；UI 3 条已核实来源、无 notice、答案正常"
                )

                # C) 429 两次：仅重试一次，无 refresh，回退未核实入口
                q_c = "光合作用发生在哪里？"
                wb_srv.search_script[:] = ["429", "429"]
                wb_srv.refresh_script[:] = []
                delta_c, hrefs_c0 = ask(q_c)
                assert delta_c == {"search": 2, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_c
                _assert_fallback_turn(home, q_c, hrefs_c0, "case14-C")
                assert "WorkBuddy 搜索请求过于频繁" in home._source_notice, home._source_notice
                assert home._display[-1].get("sources_state") == "done", home._display[-1].get("sources_state")
                ev.append(
                    "C 429×2：search 恰 2 次、refresh 0 次；UI 仅 1 条未核实百度百科搜索入口，notice 含「WorkBuddy 搜索请求过于频繁」，答案仍正常显示"
                )

                # E) 14018 积分不足：仅 1 次请求，非重试、无 refresh
                q_e = "光合作用的意义是什么？"
                wb_srv.search_script[:] = ["14018"]
                wb_srv.refresh_script[:] = []
                delta_e, hrefs_e0 = ask(q_e)
                assert delta_e == {"search": 1, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_e
                _assert_fallback_turn(home, q_e, hrefs_e0, "case14-E")
                assert "WorkBuddy 积分不足" in home._source_notice, home._source_notice
                assert home._display[-1].get("sources_state") == "done"
                ev.append(
                    "E 14018：search 仅 1 次（非重试、无 refresh）；UI 仅 1 条未核实入口，notice 含「WorkBuddy 积分不足」，答案正常"
                )

                # F) 网络失败：127.0.0.1 已关闭端口 → search_sources 重试一次，共 2 次尝试
                q_f = "光反应和暗反应有什么区别？"
                probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe.bind(("127.0.0.1", 0))
                dead_port = int(probe.getsockname()[1])
                probe.close()
                dead_url = f"http://127.0.0.1:{dead_port}"
                attempts: list[int] = []
                real_search_once = workbuddy_module._search_http_once

                def _counting_search_once(*args, **kwargs):
                    attempts.append(1)
                    return real_search_once(*args, **kwargs)

                wb_srv.search_script[:] = []
                wb_srv.refresh_script[:] = []
                with (
                    wb_mock_bases(dead_url),
                    mock.patch.object(workbuddy_module, "_search_http_once", side_effect=_counting_search_once),
                ):
                    delta_f, hrefs_f0 = ask(q_f)
                assert delta_f == {"search": 0, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_f
                assert len(attempts) == 2, f"F: 网络失败应重试一次（_search_http_once 调用 {len(attempts)} 次）"
                _assert_fallback_turn(home, q_f, hrefs_f0, "case14-F")
                assert "WorkBuddy 搜索请求失败" in home._source_notice, home._source_notice
                assert home._display[-1].get("sources_state") == "done"
                ev.append(
                    "F 网络失败（127.0.0.1 已关闭端口）：_search_http_once 调 2 次（search_sources 重试 1 次）、"
                    "mock search/refresh 0 次；UI 1 条未核实入口，notice 含「WorkBuddy 搜索请求失败」，答案正常"
                )

                # D) 无账号：store 为空 + vault 为空目录 → 不发 search/refresh
                workbuddy_module.WorkBuddyAccountStore(paths.root).save([])
                assert workbuddy_module.WorkBuddyAccountStore(paths.root).load() == []
                assert not any(empty_vault.iterdir()), "空 vault 目录应保持为空"
                q_d = "光合作用需要什么原料？"
                wb_srv.search_script[:] = []
                wb_srv.refresh_script[:] = []
                delta_d, hrefs_d0 = ask(q_d)
                assert delta_d == {"search": 0, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_d
                _assert_fallback_turn(home, q_d, hrefs_d0, "case14-D")
                assert "未找到可用的 WorkBuddy 账号" in home._source_notice, home._source_notice
                assert home._display[-1].get("sources_state") == "done"
                ev.append(
                    "D 无账号（store 为空 + vault 为空）：不发 search/refresh 请求（mock 增量 0）；UI 1 条未核实入口，"
                    "notice 含「未找到可用的 WorkBuddy 账号」，答案正常"
                )
                ev.append(
                    f"A-F 子场景合计 mock 统计：search={len(wb_srv.search_requests)}、refresh={len(wb_srv.refresh_requests)}、"
                    f"billing={len(wb_srv.credits_requests)}、catalog={len(wb_srv.catalog_requests)}、chat={len(wb_srv.chat_requests)}"
                )

                # --- 第二波 H 修复回归子场景 G/H/I/J ---
                _seed_fake_wb_account(paths.root)
                store = workbuddy_module.WorkBuddyAccountStore(paths.root)
                records_initial = store.load()
                assert len(records_initial) == 1 and records_initial[0].account_id == FAKE_ACCOUNT_ID
                assert records_initial[0].access_token == FAKE_ACCESS_TOKEN
                assert records_initial[0].refresh_token == FAKE_REFRESH_TOKEN

                # G) 刷新错误脱敏：401 → refresh 200 信封 code=54321（msg 含上游 marker）→ 回退且只请求一次
                q_g = "光合作用需要什么？"
                prev_token_g = records_initial[0].access_token
                wb_srv.search_results[:] = WB_SEARCH_RESULTS
                wb_srv.search_script[:] = ["401"]
                wb_srv.refresh_script[:] = ["envelope_error"]
                refresh_count_g = wb_srv.refresh_count
                with _capture_root_logs() as logs_g:
                    delta_g, hrefs_g0 = ask(q_g)
                assert delta_g == {"search": 1, "refresh": 1, "billing": 0, "catalog": 0, "chat": 0}, delta_g
                assert wb_srv.refresh_count == refresh_count_g, "刷新失败不应计为成功刷新"
                assert wb_srv.search_modes_used[-1] == "401" and wb_srv.refresh_modes_used[-1] == "envelope_error"
                _assert_fallback_turn(home, q_g, hrefs_g0, "case14-G")
                assert "WorkBuddy 搜索请求失败" in home._source_notice, home._source_notice
                _assert_marker_absent(home, REFRESH_ERROR_MARKER, "case14-G")
                assert not [line for line in logs_g if REFRESH_ERROR_MARKER in line], "G: 上游刷新错误细节泄露到日志"
                after_g = store.load()
                assert len(after_g) == 1
                assert after_g[0].access_token == prev_token_g, "G: 刷新失败后 store access_token 不应变化"
                assert after_g[0].refresh_token == FAKE_REFRESH_TOKEN
                req_refresh_g = wb_srv.refresh_requests[-1]
                assert req_refresh_g["path"] == "/v2/plugin/auth/token/refresh", req_refresh_g["path"]
                assert req_refresh_g["headers"].get("x-refresh-token") == FAKE_REFRESH_TOKEN
                assert req_refresh_g["headers"].get("x-auth-refresh-source") == "workbuddy"
                assert wb_srv.search_requests[-1]["headers"].get("authorization") == f"Bearer {prev_token_g}"
                ev.append(
                    "G 刷新错误脱敏：search 401 → refresh 200 信封 code=54321（msg 含唯一上游 marker）；"
                    "mock 增量 search=1、refresh=1（无二次 search、无成功刷新计数）；UI 回退 1 条未核实百科入口，"
                    "notice 含「WorkBuddy 搜索请求失败」，_sources/entry/answerBrowser HTML+文本/日志均不含 marker；"
                    "store 令牌未变；答案正常"
                )

                # H) 2xx 正常结果 title/snippet 含失效字样：不得触发刷新/回退
                q_h = "光合作用会释放什么气体？"
                h_title = "Offline user session not found in notes"
                h_url = WB_SEARCH_RESULTS[0]["url"]
                wb_srv.search_results[:] = [{"title": h_title, "snippet": "12153", "url": h_url}]
                wb_srv.search_script[:] = []
                wb_srv.refresh_script[:] = []
                delta_h, hrefs_h0 = ask(q_h)
                assert delta_h == {"search": 1, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_h
                _assert_verified_sources(
                    home,
                    [{"title": h_title, "url": h_url, "snippet": "12153"}],
                    "case14-H",
                    hrefs_before=hrefs_h0,
                )
                wb_srv.search_results[:] = WB_SEARCH_RESULTS
                ev.append(
                    "H 2xx 失效字样：code=0 结果 title 含 Offline user session not found、snippet=12153；"
                    "mock 增量 search=1、refresh=0；UI 仅 1 条已核实来源（标题/摘要原样保留），无未核实 notice，答案正常"
                )

                # I) URL 过滤：userinfo/@/控制字符/空格/非法端口均拒绝，合法中文路径与百科保留
                q_i = "光合作用的意义是什么？"
                i_bad_urls = [
                    "https://user:pass@example.com/secret",
                    "https://@example.com/",
                    "https://example.com/bad\x7fpath",
                    "https://example.com/bad\x85path",
                    "https://example.com/bad path",
                    "https://example.com:99999/path",
                    "https://example.com:abc/path",
                ]
                i_good_example = {
                    "title": "示例：中文路径",
                    "url": "https://example.com/中文路径",
                    "snippet": "合法中文路径",
                }
                i_good_baike = {
                    "title": "光合作用 - 百度百科",
                    "url": WB_SEARCH_RESULTS[0]["url"],
                    "snippet": "已核实百科条目",
                }
                wb_srv.search_results[:] = (
                    [
                        {"title": f"不安全来源 {idx}", "snippet": "不应展示", "url": bad}
                        for idx, bad in enumerate(i_bad_urls)
                    ]
                    + [i_good_example, i_good_baike]
                )
                wb_srv.search_script[:] = []
                wb_srv.refresh_script[:] = []
                delta_i, hrefs_i0 = ask(q_i)
                assert delta_i == {"search": 1, "refresh": 0, "billing": 0, "catalog": 0, "chat": 0}, delta_i
                expected_i = [i_good_baike, i_good_example]  # host_rank: baike 0 < example 3
                _assert_verified_sources(home, expected_i, "case14-I", hrefs_before=hrefs_i0)
                assert len(home._sources) == 2, f"case14-I: 合法来源数 {len(home._sources)}"
                html_i = home.answerBrowser.toHtml()
                plain_i = home.answerBrowser.toPlainText()
                entry_i_sources = list(home._display[-1].get("sources") or [])
                for bad in i_bad_urls:
                    assert bad not in html_i and bad not in plain_i, f"case14-I: 不安全 URL 出现在页面：{bad!r}"
                    assert all(bad != s.url for s in home._sources), f"case14-I: 不安全 URL 出现在来源：{bad!r}"
                    assert all(bad != item.get("url") for item in entry_i_sources), (
                        f"case14-I: 不安全 URL 出现在 entry 来源：{bad!r}"
                    )
                for fragment in (
                    "user:pass@",
                    "https://@example.com/",
                    ":99999",
                    ":abc",
                    "bad\x7fpath",
                    "bad\x85path",
                    "bad path",
                ):
                    assert fragment not in html_i and fragment not in plain_i, (
                        f"case14-I: 不安全片段出现在页面：{fragment!r}"
                    )
                opened_i, open_i = fake_link_recorder()
                with mock.patch.object(home_view_module.webbrowser, "open", side_effect=open_i):
                    for item in home._sources:
                        home.answerBrowser.anchorClicked.emit(QUrl(item.url))
                        pump(20)
                assert [unquote(x) for x in opened_i] == [unquote(item["url"]) for item in expected_i], opened_i
                wb_srv.search_results[:] = WB_SEARCH_RESULTS
                ev.append(
                    "I URL 过滤：7 条不安全 URL（userinfo、裸 @、DEL/C1/空格、端口 99999 与非数字端口）全部未渲染；"
                    "仅渲染合法来源 2 条并排序为 [百度百科, https://example.com/中文路径]；"
                    "mock 增量 search=1、refresh=0；点击仅打开 2 条合法链接，答案正常"
                )

                # J) 预刷新失败（过期假账号）：search=0、refresh=1，notice 脱敏无 marker
                expired_at = int(time.time()) - 3600
                records_j = store.load()
                assert len(records_j) == 1 and records_j[0].account_id == FAKE_ACCOUNT_ID
                records_j[0].auth["expiresAt"] = expired_at
                store.save(records_j)
                saved_j = store.load()
                assert len(saved_j) == 1 and int(saved_j[0].auth.get("expiresAt") or 0) == expired_at
                q_j = "光合作用发生在哪里？"
                wb_srv.search_script[:] = []
                wb_srv.refresh_script[:] = ["envelope_error"]
                with _capture_root_logs() as logs_j:
                    delta_j, hrefs_j0 = ask(q_j)
                assert delta_j == {"search": 0, "refresh": 1, "billing": 0, "catalog": 0, "chat": 0}, delta_j
                assert wb_srv.refresh_modes_used[-1] == "envelope_error"
                _assert_fallback_turn(home, q_j, hrefs_j0, "case14-J")
                assert "WorkBuddy 搜索请求失败" in home._source_notice, home._source_notice
                _assert_marker_absent(home, REFRESH_ERROR_MARKER, "case14-J")
                assert not [line for line in logs_j if REFRESH_ERROR_MARKER in line], "J: 上游刷新错误细节泄露到日志"
                after_j = store.load()
                assert len(after_j) == 1
                assert after_j[0].access_token == FAKE_ACCESS_TOKEN and after_j[0].refresh_token == FAKE_REFRESH_TOKEN
                assert int(after_j[0].auth.get("expiresAt") or 0) == expired_at, "J: 刷新失败不应改写 store"
                req_refresh_j = wb_srv.refresh_requests[-1]
                assert req_refresh_j["path"] == "/v2/plugin/auth/token/refresh", req_refresh_j["path"]
                assert req_refresh_j["headers"].get("x-refresh-token") == FAKE_REFRESH_TOKEN
                assert req_refresh_j["headers"].get("x-auth-refresh-source") == "workbuddy"
                ev.append(
                    "J 预刷新失败（假账号 expiresAt 已过期）：mock 增量 search=0、refresh=1；"
                    "UI 回退 1 条未核实百科入口，notice 含「WorkBuddy 搜索请求失败」且不含上游 marker；"
                    "store 令牌与过期时间未变；日志/HTML/来源均无 marker；答案正常"
                )

                assert len(wb_srv.search_requests) == 10, f"A-J search 请求合计 {len(wb_srv.search_requests)}"
                assert len(wb_srv.refresh_requests) == 4, f"A-J refresh 请求合计 {len(wb_srv.refresh_requests)}"
                assert len(wb_srv.credits_requests) == 0 and len(wb_srv.catalog_requests) == 0 and len(wb_srv.chat_requests) == 0
                ev.append(
                    f"子场景合计 mock 统计（A-J）：search={len(wb_srv.search_requests)}、refresh={len(wb_srv.refresh_requests)}、"
                    f"billing={len(wb_srv.credits_requests)}、catalog={len(wb_srv.catalog_requests)}、chat={len(wb_srv.chat_requests)}"
                )
        return ev
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


CASES = [
    ("案例1", "语音提问「光合作用」40 秒内流式回答与来源", case1),
    ("案例2", "拔掉麦克风可打字完成同样流程", case2),
    ("案例3", "错误 Key / 断网 / 超时提示明确、不闪退且可恢复", case3),
    ("案例4", "模拟重启还原后导入配置即可使用", case4),
    ("案例5", "无搜索 API 只输出未核实百科搜索入口，不虚构链接", case5),
    ("补充6", "关于页一键自检 6 项与复制结果", case6),
    ("案例7", "WorkBuddy 原生完整链路：设置/vault/模型倍率/积分弹窗/SSE/诊断", case7),
    ("案例8", "WorkBuddy 错误与积分提示：14018/402 不重试，429/503 重试一次，积分到期/重置标记", case8),
    ("案例9", "工作区/会话/附件上下文、持久化恢复，以及无工作区/缺失文件夹仍可聊天", case9),
    ("案例10", "OpenAI 兼容回退通道仍可完成流式回答", case10),
    ("案例11", "WorkBuddy CN 扫码登录全链路：主页入口 + 设置入口", case11),
    ("案例12", "WorkBuddy CN 扫码登录：区域守卫/失败重试/取消/资料失败/瞬态恢复", case12),
    ("案例13", "WorkBuddy 联网搜索成功全链路（设置/独立于模型/来源渲染/无额外积分请求）", case13),
    ("案例14", "WorkBuddy 搜索失败回退、错误映射与令牌刷新（只重试一次；含刷新错误脱敏/失效字样/URL 过滤/预刷新失败回归）", case14),
]


def _case_number(label: str) -> int | None:
    matched = re.search(r"\d+", str(label or ""))
    return int(matched.group()) if matched else None


def _parse_case_filter(argv: list[str]) -> set[int]:
    """解析 --cases 11,12 / --cases=11,12 或 TEACHERHELPER_ACCEPTANCE_CASES。"""
    tokens: list[str] = []
    index = 0
    while index < len(argv):
        arg = str(argv[index])
        if arg == "--cases" and index + 1 < len(argv):
            tokens.extend(str(argv[index + 1]).split(","))
            index += 2
            continue
        if arg.startswith("--cases="):
            tokens.extend(arg.split("=", 1)[1].split(","))
        index += 1
    if not tokens:
        env_value = os.environ.get("TEACHERHELPER_ACCEPTANCE_CASES", "").strip()
        if env_value:
            tokens.extend(env_value.split(","))
    wanted: set[int] = set()
    for token in tokens:
        matched = re.search(r"\d+", token.strip())
        if matched:
            wanted.add(int(matched.group()))
    return wanted


def main() -> int:
    wanted = _parse_case_filter(sys.argv[1:])
    known = {_case_number(number) for number, _name, _func in CASES}
    unknown = sorted(number for number in wanted if number not in known)
    if unknown:
        print(f"[FATAL] 未知用例编号：{unknown}")
        return 2
    selected = [item for item in CASES if not wanted or _case_number(item[0]) in wanted]
    needs_media_assets = any((_case_number(item[0]) or 0) <= 10 for item in selected)
    if needs_media_assets:
        for required in (MODEL_PATH, WAV_PHOTOSYNTHESIS):
            if not required.exists():
                print(f"[FATAL] 缺少验收资产：{required}")
                print("请先运行 scripts/download_models.ps1 并准备 .test-assets/question_photosynthesis.wav")
                return 2
    if wanted:
        print(f"选择性运行用例：{', '.join(item[0] for item in selected)}")
    override_run_dir = os.environ.get("TEACHERHELPER_ACCEPTANCE_RUN_DIR", "").strip()
    if override_run_dir:
        run_dir = Path(override_run_dir).resolve()
    else:
        run_dir = ROOT / ".test-assets" / "acceptance" / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"验收运行目录：{run_dir}")
    print(f"Python {sys.version.split()[0]}；应用版本 {__version__}；平台 offscreen")
    results = []
    started_all = time.monotonic()
    for number, name, func in selected:
        print(f"\n=== {number} · {name} ===")
        t0 = time.monotonic()
        ok = True
        evidence: list[str] = []
        error = ""
        try:
            evidence = func(run_dir)
            for line in evidence:
                print(f"  · {line}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = f"{type(exc).__name__}: {exc}"
            print(f"  [FAIL] {error}")
            traceback.print_exc()
        duration = round(time.monotonic() - t0, 2)
        print(f"  -> {'PASS' if ok else 'FAIL'}（{duration}s）")
        results.append(
            {
                "id": number,
                "name": name,
                "passed": ok,
                "duration_s": duration,
                "evidence": evidence,
                "error": error,
            }
        )
    total = round(time.monotonic() - started_all, 2)
    passed = sum(1 for item in results if item["passed"])
    summary = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "app_version": __version__,
        "python": sys.version.split()[0],
        "duration_s": total,
        "passed": passed,
        "total": len(results),
        "results": results,
    }
    (ROOT / ".test-assets" / "acceptance_results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n========== 汇总：{passed}/{len(results)} 通过，用时 {total}s ==========")
    for item in results:
        print(f"  [{'PASS' if item['passed'] else 'FAIL'}] {item['id']} {item['name']}（{item['duration_s']}s）")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
