from __future__ import annotations

import importlib
import json
import os
import re
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScroller,
    QWidget,
)

from app import __version__
from app.core import workbuddy as wb
from app.core.config import ConfigManager
from app.core.paths import StoragePaths, load_pointer

about_view_module = importlib.import_module("app.ui.about_view")
home_view_module = importlib.import_module("app.ui.home_view")
main_window_module = importlib.import_module("app.ui.main_window")
settings_view_module = importlib.import_module("app.ui.settings_view")
theme_module = importlib.import_module("app.ui.theme")
workers_module = importlib.import_module("app.ui.workers")

MainWindow = main_window_module.MainWindow
QuestionEdit = home_view_module.QuestionEdit
CONTINUATION_PROMPT = home_view_module.CONTINUATION_PROMPT

LLM_SECRET = "sk-ui-secret-llm-9f3a4b"
SEARCH_SECRET = "tvly-ui-secret-search-2c4d"
ASR_SECRET = "asr-ui-secret-online-7b1e"
NEW_LLM_SECRET = "sk-ui-new-llm-secret-71aa"
MOCK_MODEL = "mock-model"


def _configure(
    manager,
    base_url,
    *,
    provider="searxng",
    llm_key=LLM_SECRET,
    search_key=SEARCH_SECRET,
    asr_key="",
    search_base_url=None,
    asr_mode="disabled",
    offline_path="",
    first_timeout=8.0,
    total_timeout=40.0,
    max_history=12,
    font_scale=None,
    max_results=3,
    search_timeout=2.0,
    temperature=0.2,
    max_tokens=128,
):
    cfg = manager.config
    cfg.llm.base_url = str(base_url)
    cfg.llm.model = MOCK_MODEL
    cfg.llm.temperature = float(temperature)
    cfg.llm.max_tokens = int(max_tokens)
    cfg.llm.first_token_timeout = float(first_timeout)
    cfg.llm.total_timeout = float(total_timeout)
    cfg.llm.max_history_messages = int(max_history)
    cfg.search.provider = provider
    cfg.search.base_url = (
        str(search_base_url if search_base_url is not None else base_url)
        if provider in ("searxng", "tavily", "bocha", "wikipedia")
        else ""
    )
    cfg.search.timeout = float(search_timeout)
    cfg.search.max_results = int(max_results)
    cfg.asr.mode = asr_mode
    cfg.asr.offline_model_path = str(offline_path)
    cfg.asr.online_base_url = str(base_url)
    cfg.asr.online_model = "mock-whisper"
    # 旧流程测试走 OpenAI 兼容回退通道（LLMWorker）；WorkBuddy 原生通道由 test_ui_agent.py 覆盖。
    cfg.workbuddy.provider = "openai"
    cfg.workbuddy.vault_dir = str(Path(manager._paths.root) / "no-such-vault")
    if font_scale is not None:
        cfg.ui.font_scale = float(font_scale)
    manager.save(cfg)
    manager.set_llm_api_key(llm_key or "")
    manager.set_search_api_key(search_key or "")
    manager.set_asr_online_api_key(asr_key or "")
    manager.save()
    # Runtime-only values: ConfigManager.sanitize() clamps timeouts to 1.0/5.0.
    manager.config.llm.first_token_timeout = float(first_timeout)
    manager.config.llm.total_timeout = float(total_timeout)
    return manager.config


def _window_has_live_workers(win):
    try:
        return bool(win.home_view.has_live_workers()) or bool(
            win.about_view.has_live_workers()
        )
    except Exception:
        return False


@contextmanager
def _open_window(qtbot, manager, paths, app_dir=None):
    if app_dir is None:
        app_dir = Path(paths.root).parent / "appdir"
    app_dir = Path(app_dir)
    app_dir.mkdir(parents=True, exist_ok=True)
    win = MainWindow(manager, paths, app_dir=app_dir)
    qtbot.addWidget(win)
    win.resize(1440, 900)
    win.show()
    qtbot.wait(25)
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
            qtbot.waitUntil(lambda: not _window_has_live_workers(win), timeout=6000)
        except Exception:
            pass
        for attr in ("home_view", "about_view"):
            view = getattr(win, attr, None)
            if view is not None:
                try:
                    view.shutdown(0.6)
                except Exception:
                    pass


def _wait_request_done(qtbot, home, expected_state="ready", timeout=8000):
    qtbot.waitUntil(
        lambda: (not home._request_active) and home._request_state == expected_state,
        timeout=timeout,
    )


def _wait_search_and_workers(qtbot, home, timeout=6000):
    qtbot.waitUntil(lambda: home._sources_state in ("done", "failed", "idle"), timeout=timeout)
    qtbot.waitUntil(lambda: not home.has_live_workers(), timeout=timeout)


def _send_and_wait(qtbot, home, text, expected_state="ready", timeout=8000):
    home.questionEdit.setPlainText(text)
    home.sendButton.click()
    _wait_request_done(qtbot, home, expected_state, timeout)
    _wait_search_and_workers(qtbot, home, timeout)


def _css_rule(qss, selector):
    for chunk in qss.split("}"):
        if "{" not in chunk:
            continue
        head, body = chunk.split("{", 1)
        if head.strip() == selector:
            return body
    return ""


def _font_sizes(css):
    return [int(v) for v in re.findall(r"font-size\s*:\s*(\d+)px", css)]


def _roles(home):
    return [item.get("role") for item in home._display]


class FakeFileDialog:
    save_path = ""
    open_path = ""
    dir_path = ""

    @classmethod
    def getSaveFileName(cls, *args, **kwargs):
        return (cls.save_path, "JSON 文件 (*.json)")

    @classmethod
    def getOpenFileName(cls, *args, **kwargs):
        return (cls.open_path, "JSON 文件 (*.json)")

    @classmethod
    def getExistingDirectory(cls, *args, **kwargs):
        return cls.dir_path


class FakeMessageBox:
    StandardButton = QMessageBox.StandardButton
    question_result = QMessageBox.StandardButton.Yes
    question_args = None
    calls = []

    @classmethod
    def reset(cls):
        cls.calls = []
        cls.question_result = QMessageBox.StandardButton.Yes
        cls.question_args = None

    @classmethod
    def question(cls, parent, title, text, buttons=None, default=None):
        cls.calls.append(("question", title, text))
        cls.question_args = (buttons, default)
        return cls.question_result

    @classmethod
    def warning(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("warning", title, text))
        return QMessageBox.StandardButton.Ok

    @classmethod
    def information(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("information", title, text))
        return QMessageBox.StandardButton.Ok

    @classmethod
    def critical(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("critical", title, text))
        return QMessageBox.StandardButton.Ok


class FakeInputDialog:
    responses = deque()
    calls = []

    @classmethod
    def reset(cls, responses):
        cls.calls = []
        cls.responses = deque(responses)

    @classmethod
    def getText(cls, parent, title, label, echo=QLineEdit.EchoMode.Normal, text="", *args, **kwargs):
        cls.calls.append({"title": title, "label": label, "echo": echo})
        if not cls.responses:
            return ("", False)
        return cls.responses.popleft()


# ---------------------------------------------------------------------------
# Structure, navigation, browser links and the Enter / Shift+Enter editor
# ---------------------------------------------------------------------------


def test_structure_navigation_links_and_enter_key(qtbot, manager, paths, monkeypatch):
    _configure(manager, "http://127.0.0.1:1/v1", provider="none", search_key="")

    edit = QuestionEdit()
    qtbot.addWidget(edit)
    edit.resize(420, 180)
    edit.show()
    fired = []
    edit.sendRequested.connect(lambda: fired.append(True))
    edit.setPlainText("第一行")
    QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert "\n" in edit.toPlainText()
    assert fired == []
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert len(fired) == 1

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        settings = win.settings_view
        about = win.about_view

        assert win.windowTitle() == "老师授课 AI 助手"
        assert win.stack.count() == 3
        assert win.stack.currentWidget().objectName() == "homeView"
        assert win.topNav.isVisible()
        assert home.questionEdit.isVisible()

        required_names = [
            "homeView", "settingsView", "aboutView", "questionEdit", "sendButton",
            "talkButton", "stopButton", "newChatButton", "copyButton",
            "classModeButton", "statusLabel", "elapsedLabel", "answerBrowser",
            "sourcesBrowser", "continueBar", "errorBar", "continueButton",
            "retryButton", "errorSettingsButton", "navSettingsButton",
            "navAboutButton", "navClassModeButton", "settingsBackButton",
            "aboutBackButton", "settingsSaveButton", "configPathLabel",
            "diagnoseButton", "diagnoseOutput", "llmApiKeyEdit",
            "searchProviderCombo", "storageRootLabel", "changeStorageButton",
            "exportConfigButton", "importConfigButton", "fontScaleSlider",
            "saveStatusLabel",
        ]
        for name in required_names:
            assert win.findChild(QWidget, name) is not None, name

        answer = home.answerBrowser
        sources = home.sourcesBrowser
        assert answer.isReadOnly()
        assert answer.openLinks() is False
        assert answer.openExternalLinks() is False
        assert answer.acceptDrops() is False
        assert sources.openLinks() is False
        assert sources.openExternalLinks() is False
        assert QScroller.grabbedGesture(answer.viewport()) != 0
        assert QScroller.grabbedGesture(sources.viewport()) != 0

        opened = []
        monkeypatch.setattr(
            home_view_module,
            "webbrowser",
            SimpleNamespace(open=lambda url: opened.append(str(url)) or True),
        )
        answer.anchorClicked.emit(QUrl("https://example.com/a?b=1"))
        answer.anchorClicked.emit(QUrl("file:///C:/Windows/win.ini"))
        # 来源已内联进 answerBrowser；隐藏保留的 sourcesBrowser 不再承担外链打开职责。
        assert sources.isHidden()
        assert opened == ["https://example.com/a?b=1"]

        qss = win.styleSheet()
        assert qss == theme_module.generate_qss("normal", 1.0)
        assert "font-size: 18px" in _css_rule(qss, "QWidget")
        heights = [int(v) for v in re.findall(r"min-height\s*:\s*(\d+)px", _css_rule(qss, "QPushButton"))]
        assert heights and min(heights) >= 52
        assert "font-size: 20px" in _css_rule(qss, "QTextBrowser#answerBrowser")
        assert answer.document().defaultStyleSheet() == theme_module.answer_document_css("normal", 1.0)

        win.navSettingsButton.click()
        qtbot.wait(10)
        assert win.stack.currentWidget() is settings
        assert settings.objectName() == "settingsView"
        assert win.topNav.isHidden()
        settings.backButton.click()
        qtbot.wait(10)
        assert win.stack.currentWidget() is home
        assert win.topNav.isVisible()

        win.navAboutButton.click()
        qtbot.wait(10)
        assert win.stack.currentWidget() is about
        assert about.objectName() == "aboutView"
        assert win.topNav.isHidden()
        license_label = about.findChild(QLabel, "licenseLabel")
        assert license_label is not None
        assert "Vosk" in license_label.text()
        assert "LGPL" in license_label.text()
        about.backButton.click()
        qtbot.wait(10)
        assert win.stack.currentWidget() is home
        assert win.topNav.isVisible()


# ---------------------------------------------------------------------------
# Streaming answer, search sources, real elapsed time and copying raw markdown
# ---------------------------------------------------------------------------


def test_streaming_answer_sources_and_copy(qtbot, manager, paths, mock_server, monkeypatch):
    mock_server.chunks = ["**重点**：", "光合作用。"]
    mock_server.chunk_delay = 0.15
    _configure(manager, mock_server.url, provider="searxng", first_timeout=0.5, total_timeout=4.0)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        home.questionEdit.setPlainText("请解释光合作用")
        home.sendButton.click()
        assert home._request_active
        assert home.statusLabel.text().startswith("思考中")
        qtbot.waitUntil(lambda: home._request_state == "generating", timeout=3000)
        qtbot.waitUntil(lambda: "正在生成" in home.statusLabel.text(), timeout=3000)
        _wait_request_done(qtbot, home, "ready", timeout=6000)
        _wait_search_and_workers(qtbot, home)

        plain = home.answerBrowser.toPlainText()
        assert "重点：光合作用。" in plain
        assert "**重点**" not in plain
        assert home._request_state == "ready"
        assert home.statusLabel.text().startswith("就绪")
        assert re.search(r"真实耗时\s+\d+\.\d+s", home.elapsedLabel.text())
        assert home.continueBar.isHidden()
        assert home.errorBar.isHidden()

        raw_answer = "**重点**：光合作用。"
        assert home._display[-1]["role"] == "assistant"
        assert home._display[-1]["text"] == raw_answer

        assert mock_server.chat_request_count == 1
        request = mock_server.chat_requests[-1]
        assert request["body"]["model"] == MOCK_MODEL
        assert request["headers"].get("authorization") == "Bearer " + LLM_SECRET
        messages = request["body"]["messages"]
        assert messages[0]["role"] == "system"
        assert messages[-1] == {"role": "user", "content": "请解释光合作用"}

        assert home._sources_state == "done"
        assert home._sources
        source_text = home.sourcesBrowser.toPlainText()
        assert "光合作用" in source_text
        assert "来源：" in source_text
        assert "百度百科" in source_text
        # Verified provider results are not marked unverified; only fallback entries are.
        source_html = home.sourcesBrowser.toHtml()
        assert "baike.baidu.com" in source_html

        home.copyButton.click()
        assert QApplication.clipboard().text() == raw_answer
        assert home.copyButton.text() == "已复制"
        qtbot.waitUntil(lambda: home.copyButton.text() == "复制回答", timeout=2500)


# ---------------------------------------------------------------------------
# 401 error banner + retry without duplicating the user bubble
# ---------------------------------------------------------------------------


def test_error_key_banner_and_retry(qtbot, manager, paths, mock_server):
    mock_server.mode = "401"
    mock_server.error_message = "mock unauthorized"
    _configure(manager, mock_server.url, provider="searxng", first_timeout=0.5, total_timeout=1.5)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _send_and_wait(qtbot, home, "请解释光合作用", expected_state="error", timeout=7000)

        assert not home.errorBar.isHidden()
        banner = home.errorBar.message_text()
        assert "API Key 无效或已过期" in banner
        assert "已重试 0 次" in banner
        assert home.continueBar.isHidden()
        assert home.statusLabel.text() == "错误"
        assert not home.errorBar.button("settings").isHidden()
        assert not home.errorBar.button("retry").isHidden()
        assert home.errorBar.button("retry").isVisible()
        assert _roles(home) == ["user", "assistant"]
        assert mock_server.chat_request_count == 1
        first_messages = mock_server.chat_requests[0]["body"]["messages"]
        assert first_messages[-1]["content"] == "请解释光合作用"
        assert len(first_messages) == 2

        mock_server.mode = "normal"
        mock_server.chunks = ["重试成功"]
        home.errorBar.button("retry").click()
        _wait_request_done(qtbot, home, "ready", timeout=6000)
        _wait_search_and_workers(qtbot, home)

        assert mock_server.chat_request_count == 2
        second_messages = mock_server.chat_requests[1]["body"]["messages"]
        assert second_messages == first_messages
        assert _roles(home) == ["user", "assistant"]
        assert len(home._display) == 2
        assert home._display[1]["text"] == "重试成功"
        assert "重试成功" in home.answerBrowser.toPlainText()
        assert home.errorBar.isHidden()
        assert home.continueBar.isHidden()
        assert home._request_state == "ready"


# ---------------------------------------------------------------------------
# Timeout: keep the partial answer, continue with a fresh assistant bubble
# ---------------------------------------------------------------------------


def test_timeout_keeps_partial_and_continue(qtbot, manager, paths, mock_server):
    mock_server.mode = "partial-then-stall"
    mock_server.stall_seconds = 5.0
    _configure(manager, mock_server.url, provider="searxng", first_timeout=0.5, total_timeout=1.2)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        # 打开窗口时 HomeView 会保存配置并把超时钳到合法下限（first>=1.0, total>=5.0），
        # 因此测试所需的短超时必须在窗口初始化之后再写入运行时配置。
        manager.config.llm.first_token_timeout = 0.5
        manager.config.llm.total_timeout = 1.2
        _send_and_wait(qtbot, home, "请解释光合作用", expected_state="timed_out", timeout=7000)

        assert home._last_partial == "部分内容"
        assert _roles(home) == ["user", "assistant"]
        assert home._display[-1]["text"] == "部分内容"
        assert "部分内容" in home.answerBrowser.toPlainText()
        assert not home.continueBar.isHidden()
        assert home.continueBar.message_text() == "已超时，以上为部分回答"
        assert home.errorBar.isHidden()
        assert home.statusLabel.text().startswith("已超时")
        assert mock_server.chat_request_count == 1

        mock_server.mode = "normal"
        mock_server.chunks = ["，后续内容"]
        mock_server.chunk_delay = 0.0
        home.continueBar.button("continue").click()
        _wait_request_done(qtbot, home, "ready", timeout=6000)
        _wait_search_and_workers(qtbot, home)

        assert mock_server.chat_request_count == 2
        messages = mock_server.chat_requests[1]["body"]["messages"]
        assert messages[-1]["role"] == "user"
        assert messages[-1]["content"] == CONTINUATION_PROMPT
        assert messages[-2]["role"] == "assistant"
        assert messages[-2]["content"] == "部分内容"

        # 继续生成会插入一条 continuation 提示气泡，再接新的 assistant 回答。
        assert _roles(home) == ["user", "assistant", "user", "assistant"]
        assert len(home._display) == 4
        assert home._display[1]["text"] == "部分内容"
        assert home._display[2].get("kind") == "continuation"
        assert home._display[3]["text"] == "，后续内容"
        assert "继续生成" in home.answerBrowser.toPlainText()
        plain = home.answerBrowser.toPlainText()
        assert "部分内容" in plain
        assert "后续内容" in plain
        assert home.continueBar.isHidden()
        assert home.errorBar.isHidden()
        assert home._request_state == "ready"


# ---------------------------------------------------------------------------
# Stop keeps the streamed fragment and leaves the UI usable
# ---------------------------------------------------------------------------


def test_stop_keeps_partial_and_ui_recovers(qtbot, manager, paths, mock_server):
    mock_server.mode = "normal"
    mock_server.chunks = ["第一段", "第二段", "第三段", "第四段", "第五段"]
    mock_server.chunk_delay = 0.3
    _configure(manager, mock_server.url, provider="searxng", first_timeout=2.0, total_timeout=10.0)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        home.questionEdit.setPlainText("请解释光合作用")
        home.sendButton.click()
        qtbot.waitUntil(lambda: "第一段" in home._current_text, timeout=3000)
        home.stopButton.click()
        # 停止是异步收尾：worker 发出取消结果或兜底计时器触发后请求才结束。
        qtbot.waitUntil(lambda: not home._request_active, timeout=3000)

        assert home._request_state == "stopped"
        assert home.statusLabel.text() == "已停止"
        assert home.errorBar.isHidden()
        assert home.continueBar.isHidden()
        partial = home._display[-1]["text"]
        assert "第一段" in partial
        assert "第五段" not in partial
        assert partial in home.answerBrowser.toPlainText()

        qtbot.waitUntil(lambda: not home.has_live_workers(), timeout=6000)
        qtbot.wait(400)
        assert home._request_state == "stopped"
        assert home._display[-1]["text"] == partial
        assert "第五段" not in home.answerBrowser.toPlainText()
        assert home.errorBar.isHidden()
        assert mock_server.chat_request_count == 1

        mock_server.chunk_delay = 0.0
        mock_server.chunks = ["新的回答"]
        _send_and_wait(qtbot, home, "新问题", expected_state="ready", timeout=6000)
        assert mock_server.chat_request_count == 2
        assert "新的回答" in home.answerBrowser.toPlainText()
        assert "新问题" in home.answerBrowser.toPlainText()


# ---------------------------------------------------------------------------
# History cap, new conversation, fresh history and stale search isolation
# ---------------------------------------------------------------------------


def test_history_cap_new_conversation_and_stale_search(qtbot, manager, paths, mock_servers):
    srv = mock_servers(mode="normal", chunks=["回答"], chunk_delay=0.0)
    _configure(manager, srv.url, provider="searxng", first_timeout=0.5, total_timeout=2.0, max_history=2)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        for round_number, text in enumerate(("问题一", "问题二", "问题三"), start=1):
            _send_and_wait(qtbot, home, text, expected_state="ready", timeout=6000)
            assert home.questionEdit.toPlainText() == ""
            assert home.answerBrowser.toPlainText().count("回答") == round_number

        assert srv.chat_request_count == 3
        messages = srv.chat_requests[-1]["body"]["messages"]
        assert len(messages) == 4
        assert messages[0]["role"] == "system"
        assert messages[1] == {"role": "user", "content": "问题二"}
        assert messages[2] == {"role": "assistant", "content": "回答"}
        assert messages[3] == {"role": "user", "content": "问题三"}
        assert all("问题一" not in str(m.get("content", "")) for m in messages)
        assert _roles(home) == ["user", "assistant", "user", "assistant", "user", "assistant"]

        home.newChatButton.click()
        qtbot.wait(15)
        assert home._display == []
        assert home._history == []
        assert home.questionEdit.toPlainText() == ""
        assert not home._request_active
        assert home.errorBar.isHidden()
        assert home.continueBar.isHidden()
        assert home._sources == []
        assert home._sources_state == "idle"
        plain = home.answerBrowser.toPlainText()
        assert "问题一" not in plain
        assert "问题二" not in plain
        assert home.statusLabel.text() == "就绪"

        _send_and_wait(qtbot, home, "新问题", expected_state="ready", timeout=6000)
        assert srv.chat_request_count == 4
        messages = srv.chat_requests[-1]["body"]["messages"]
        assert len(messages) == 2
        assert messages[1] == {"role": "user", "content": "新问题"}

    slow = mock_servers(mode="normal", chunks=["旧回答"], search_mode="slow", search_delay=0.45)
    _configure(manager, slow.url, provider="searxng", first_timeout=1.0, total_timeout=4.0)
    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        home.questionEdit.setPlainText("旧问题")
        home.sendButton.click()
        # 新流程在回答完成后才发起检索。
        qtbot.waitUntil(lambda: home._sources_state == "loading", timeout=4000)
        home.newChatButton.click()
        qtbot.wait(10)
        assert home._sources_state == "idle"
        assert home._sources == []
        qtbot.waitUntil(lambda: not home.has_live_workers(), timeout=5000)
        qtbot.wait(100)
        assert home._sources_state == "idle"
        assert home._sources == []
        assert home._source_notice == ""
        text = home.sourcesBrowser.toPlainText()
        assert "百度百科" not in text
        assert "未核实" in text


# ---------------------------------------------------------------------------
# Settings: validation, font scale, key encryption, key lifecycle, provider UI
# ---------------------------------------------------------------------------


def test_settings_validation_font_scale_and_key_lifecycle(qtbot, manager, paths, monkeypatch):
    base = "http://127.0.0.1:1"
    _configure(manager, base + "/v1", provider="searxng", search_base_url=base, font_scale=1.0)

    FakeMessageBox.reset()
    monkeypatch.setattr(settings_view_module, "QMessageBox", FakeMessageBox)
    fake_model = str(paths.root / "fake-vosk-model")
    FakeFileDialog.dir_path = fake_model
    monkeypatch.setattr(settings_view_module, "QFileDialog", FakeFileDialog)

    with _open_window(qtbot, manager, paths) as win:
        win.navSettingsButton.click()
        qtbot.wait(10)
        settings = win.settings_view
        llm_key_toggle = settings.findChild(QPushButton, "llmKeyToggleButton")
        search_clear = settings.findChild(QPushButton, "searchClearKeyButton")
        assert llm_key_toggle is not None
        assert search_clear is not None

        assert settings.configPathLabel.text() == str(manager.config_path)
        assert str(manager.config_path) in settings.configPathLabel.text()
        assert settings.storageRootLabel.text() == str(paths.root)
        assert settings.llmApiKeyEdit.echoMode() == QLineEdit.EchoMode.Password
        assert settings.llmApiKeyEdit.text() == ""
        assert settings.llmKeyStatusLabel.text() == "已保存 Key（留空保持不变）"
        assert settings.searchKeyStatusLabel.text() == "已保存 Key（留空保持不变）"

        assert settings.searchProviderCombo.currentData() == "searxng"
        assert not settings.searchBaseUrlRow.isHidden()
        tavily_idx = settings.searchProviderCombo.findData("tavily")
        settings.searchProviderCombo.setCurrentIndex(tavily_idx)
        qtbot.wait(5)
        assert settings.searchBaseUrlRow.isHidden()
        searx_idx = settings.searchProviderCombo.findData("searxng")
        settings.searchProviderCombo.setCurrentIndex(searx_idx)
        qtbot.wait(5)
        assert not settings.searchBaseUrlRow.isHidden()
        settings.searchBaseUrlEdit.setText(base)

        settings.llmBaseUrlEdit.setText("not-a-url")
        settings.saveButton.click()
        assert settings.saveStatusLabel.text().startswith("保存失败：")
        assert "模型 API Base URL 必须以 http:// 或 https:// 开头" in settings.saveStatusLabel.text()
        assert manager.config.llm.base_url == base + "/v1"
        settings.llmBaseUrlEdit.setText(base + "/v1")

        llm_key_toggle.click()
        assert llm_key_toggle.isChecked()
        assert settings.llmApiKeyEdit.echoMode() == QLineEdit.EchoMode.Normal
        assert llm_key_toggle.text() == "隐藏"
        llm_key_toggle.click()
        assert not llm_key_toggle.isChecked()
        assert settings.llmApiKeyEdit.echoMode() == QLineEdit.EchoMode.Password
        assert llm_key_toggle.text() == "显示"

        asr_offline_idx = settings.asrModeCombo.findData("offline")
        settings.asrModeCombo.setCurrentIndex(asr_offline_idx)
        settings.asrModelBrowseButton.click()
        assert settings.asrModelPathEdit.text() == fake_model
        settings.fontScaleSlider.setValue(120)
        assert "120" in settings.fontScaleValueLabel.text()

        settings.saveButton.click()
        qtbot.wait(15)
        assert settings.saveStatusLabel.text().startswith("已保存并生效 · ")
        assert manager.config.ui.font_scale == 1.2
        assert manager.config.asr.mode == "offline"
        assert manager.config.asr.offline_model_path == fake_model
        assert manager.get_llm_api_key() == LLM_SECRET
        assert manager.get_search_api_key() == SEARCH_SECRET
        assert settings.llmApiKeyEdit.text() == ""
        assert settings.llmKeyStatusLabel.text() == "已保存 Key（留空保持不变）"
        assert settings.configPathLabel.text() == str(manager.config_path)

        assert win.styleSheet() == theme_module.generate_qss("normal", 1.2)
        assert "font-size: 22px" in _css_rule(win.styleSheet(), "QWidget")
        assert "font-size: 24px" in _css_rule(win.styleSheet(), "QTextBrowser#answerBrowser")
        assert win.home_view.answerBrowser.document().defaultStyleSheet() == theme_module.answer_document_css("normal", 1.2)

        raw = manager.config_path.read_text(encoding="utf-8")
        assert LLM_SECRET not in raw
        assert SEARCH_SECRET not in raw
        assert LLM_SECRET not in win.windowTitle()
        labels_text = "\n".join(label.text() for label in settings.findChildren(QLabel))
        assert LLM_SECRET not in labels_text
        assert SEARCH_SECRET not in labels_text

        settings.llmApiKeyEdit.clear()
        QTest.keyClicks(settings.llmApiKeyEdit, NEW_LLM_SECRET)
        qtbot.wait(5)
        assert settings.llmKeyStatusLabel.text().startswith("输入了新 Key")
        assert NEW_LLM_SECRET not in settings.llmKeyStatusLabel.text()
        settings.saveButton.click()
        qtbot.wait(15)
        assert manager.get_llm_api_key() == NEW_LLM_SECRET
        assert settings.llmApiKeyEdit.text() == ""
        assert settings.llmApiKeyEdit.echoMode() == QLineEdit.EchoMode.Password
        assert settings.llmKeyStatusLabel.text() == "已保存 Key（留空保持不变）"
        raw = manager.config_path.read_text(encoding="utf-8")
        assert NEW_LLM_SECRET not in raw
        assert LLM_SECRET not in raw
        assert NEW_LLM_SECRET not in "\n".join(
            label.text() for label in settings.findChildren(QLabel)
        )

        search_clear.click()
        assert settings.searchKeyStatusLabel.text() == "保存后将清除已保存的 Key"
        settings.saveButton.click()
        qtbot.wait(15)
        assert manager.get_search_api_key() == ""
        assert settings.searchKeyStatusLabel.text() == "未设置 Key"
        assert settings.searchKeyStatusLabel.text() == "未设置 Key"
        assert manager.get_llm_api_key() == NEW_LLM_SECRET
        raw = manager.config_path.read_text(encoding="utf-8")
        assert SEARCH_SECRET not in raw
        assert NEW_LLM_SECRET not in raw
        assert FakeMessageBox.calls == []


def test_settings_workbuddy_logout_button_confirm_cancel_and_no_revival(
    qtbot, manager, paths, tmp_path, monkeypatch
):
    _configure(manager, "http://127.0.0.1:9/v1", provider="none", search_key="")
    vault = tmp_path / "logout-vault"
    (vault / "cn").mkdir(parents=True)
    account_id = "acct-ui-logout-1"
    access = "acct-ui-logout-secret-access"
    refresh = "acct-ui-logout-secret-refresh"
    vault_doc = {
        "version": 1,
        "accountId": account_id,
        "account": {"uid": "uid-ui-logout", "nickname": "退出测试用户", "displayName": "UI 用户"},
        "auth": {"accessToken": access, "refreshToken": refresh},
    }
    (vault / "cn" / f"{account_id}.json").write_text(
        json.dumps(vault_doc, ensure_ascii=False), encoding="utf-8"
    )
    cfg = manager.config
    cfg.workbuddy.vault_dir = str(vault)
    cfg.workbuddy.region = "cn"
    cfg.workbuddy.account_id = account_id
    manager.save(cfg)
    wb.import_vault_accounts(paths.root, vault)

    FakeMessageBox.reset()
    monkeypatch.setattr(settings_view_module, "QMessageBox", FakeMessageBox)

    with _open_window(qtbot, manager, paths) as win:
        settings = win.settings_view
        win.show_settings()
        qtbot.waitUntil(
            lambda: settings.wbAccountCombo.findData(account_id) >= 0, timeout=3000
        )
        button = settings.findChild(QPushButton, "wbLogoutAccountButton")
        assert button is settings.wbLogoutAccountButton
        assert button.text() == "退出账号"
        assert button.cursor().shape() == Qt.CursorShape.PointingHandCursor
        assert settings.wbAccountCombo.currentData() == account_id
        assert button.isEnabled()

        # 未选中具体账号（自动选择）时禁用，直接触发也只提示不删除。
        settings.wbAccountCombo.setCurrentIndex(0)
        qtbot.wait(5)
        assert settings.wbAccountCombo.currentData() in ("", None)
        assert not button.isEnabled()
        settings._on_wb_logout_account()
        assert settings.wbImportStatusLabel.text() == "请先在下拉里选择一个账号"
        assert wb.is_account_logged_out(paths.root, "cn", account_id) is False

        idx = settings.wbAccountCombo.findData(account_id)
        assert idx > 0
        settings.wbAccountCombo.setCurrentIndex(idx)
        assert button.isEnabled()

        # 取消确认：不删除账号、不改配置。
        FakeMessageBox.question_result = QMessageBox.StandardButton.Cancel
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        question_calls = [call for call in FakeMessageBox.calls if call[0] == "question"]
        assert question_calls
        assert question_calls[-1][1] == "退出账号"
        assert "不再自动从 vault 导入" in question_calls[-1][2]
        assert "重新恢复" in question_calls[-1][2]
        assert FakeMessageBox.question_args is not None
        assert FakeMessageBox.question_args[1] == QMessageBox.StandardButton.Cancel
        assert wb.is_account_logged_out(paths.root, "cn", account_id) is False
        assert settings.wbAccountCombo.findData(account_id) >= 0
        assert [
            info.account_id
            for info in wb.list_accounts(paths.root, str(vault), auto_import=False)
        ] == [account_id]
        assert manager.config.workbuddy.account_id == account_id

        # 确认退出：账号从下拉消失、配置清空、下拉回自动选择。
        FakeMessageBox.reset()
        FakeMessageBox.question_result = QMessageBox.StandardButton.Yes
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        assert settings.wbImportStatusLabel.text() == f"已退出账号 {account_id}"
        assert settings.wbAccountCombo.currentIndex() == 0
        assert settings.wbAccountCombo.findData(account_id) < 0
        assert not button.isEnabled()
        assert manager.config.workbuddy.account_id == ""
        persisted = json.loads(manager.config_path.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["account_id"] == ""
        assert wb.is_account_logged_out(paths.root, "cn", account_id) is True
        assert wb.WorkBuddyAccountStore(paths.root).load() == []

        # auto_import=True 的刷新不会把账号从 vault 复活。
        assert wb.list_accounts(paths.root, str(vault), auto_import=True) == []
        settings._on_wb_refresh_accounts()
        assert settings.wbAccountCombo.findData(account_id) < 0
        assert settings.wbAccountCombo.currentIndex() == 0
        logout_raw = (paths.root / "workbuddy_logout.json").read_text(encoding="utf-8")
        assert account_id in logout_raw
        assert access not in logout_raw
        assert refresh not in logout_raw


# ---------------------------------------------------------------------------
# Storage root switch from the settings page
# ---------------------------------------------------------------------------


def test_settings_storage_switch_updates_manager_paths_and_logging(
    qtbot, manager, paths, tmp_path, monkeypatch
):
    _configure(manager, "http://127.0.0.1:1/v1", provider="none", search_key="")
    app_dir = tmp_path / "appdir"
    app_dir.mkdir()
    new_root = tmp_path / "NewTeacherData"
    pointer_home = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(pointer_home))
    FakeFileDialog.dir_path = str(new_root)
    monkeypatch.setattr(settings_view_module, "QFileDialog", FakeFileDialog)
    FakeMessageBox.reset()
    monkeypatch.setattr(settings_view_module, "QMessageBox", FakeMessageBox)

    log_calls = []
    real_setup = settings_view_module.setup_logging
    monkeypatch.setattr(
        settings_view_module,
        "setup_logging",
        lambda logs_dir, *a, **k: (log_calls.append(Path(logs_dir)), real_setup(logs_dir))[1],
    )

    with _open_window(qtbot, manager, paths, app_dir=app_dir) as win:
        win.navSettingsButton.click()
        qtbot.wait(10)
        settings = win.settings_view
        settings.changeStorageButton.click()
        qtbot.wait(25)

        assert win.paths.root == new_root
        assert win.manager.config_path == StoragePaths.from_root(new_root).config_file
        assert settings.manager is win.manager
        assert settings.paths.root == new_root
        assert win.home_view.paths.root == new_root
        assert win.about_view.paths.root == new_root
        assert settings.configPathLabel.text() == str(win.manager.config_path)
        assert settings.storageRootLabel.text() == str(new_root)
        assert settings.saveStatusLabel.text() == f"数据目录已切换并生效 · {new_root}"
        assert load_pointer(app_dir) == new_root.resolve()
        assert (new_root / "logs").is_dir()
        assert log_calls and log_calls[-1] == new_root / "logs"
        assert win.manager.get_llm_api_key() == LLM_SECRET
        assert FakeMessageBox.calls == []
        assert win.statusBar().currentMessage().startswith("数据目录已切换到：")


# ---------------------------------------------------------------------------
# Export / import through the settings page dialogs (fakes)
# ---------------------------------------------------------------------------


def test_settings_export_import_dialogs(qtbot, manager, paths, tmp_path, monkeypatch):
    _configure(manager, "http://127.0.0.1:1/v1", provider="searxng", search_key=SEARCH_SECRET)

    FakeMessageBox.reset()
    FakeInputDialog.reset([])
    monkeypatch.setattr(settings_view_module, "QMessageBox", FakeMessageBox)
    monkeypatch.setattr(settings_view_module, "QInputDialog", FakeInputDialog)
    monkeypatch.setattr(settings_view_module, "QFileDialog", FakeFileDialog)
    FakeFileDialog.save_path = ""

    with _open_window(qtbot, manager, paths) as win:
        win.navSettingsButton.click()
        qtbot.wait(10)
        settings = win.settings_view

        exported = tmp_path / "export-with-key.json"
        FakeFileDialog.save_path = str(exported)
        FakeMessageBox.question_result = QMessageBox.StandardButton.Yes
        FakeInputDialog.reset([("123", True), ("123", True)])
        settings.exportConfigButton.click()
        assert not exported.exists()
        assert settings.saveStatusLabel.text() == "导出失败：导出密码至少 6 位"
        assert any(call[0] == "warning" and call[1] == "导出密码不符合要求" for call in FakeMessageBox.calls)

        FakeMessageBox.reset()
        FakeMessageBox.question_result = QMessageBox.StandardButton.Yes
        FakeInputDialog.reset([("secret-1", True), ("secret-2", True)])
        settings.exportConfigButton.click()
        assert not exported.exists()
        assert settings.saveStatusLabel.text() == "导出失败：两次输入的导出密码不一致"
        assert any(call[0] == "warning" and call[1] == "导出密码不一致" for call in FakeMessageBox.calls)

        FakeMessageBox.reset()
        FakeMessageBox.question_result = QMessageBox.StandardButton.Yes
        FakeInputDialog.reset([("secret-pass", True), ("secret-pass", True)])
        settings.exportConfigButton.click()
        assert exported.is_file()
        raw = exported.read_text(encoding="utf-8")
        assert LLM_SECRET not in raw
        assert SEARCH_SECRET not in raw
        assert manager.export_has_secrets(exported) is True
        assert FakeInputDialog.calls[0]["title"] == "设置导出密码"
        assert FakeInputDialog.calls[1]["title"] == "确认导出密码"
        assert FakeInputDialog.calls[0]["echo"] == QLineEdit.EchoMode.Password
        assert settings.saveStatusLabel.text() == f"配置已导出：{exported}"
        assert any(call[0] == "information" and call[1] == "导出成功" for call in FakeMessageBox.calls)

        exported_plain = tmp_path / "export-no-key.json"
        FakeFileDialog.save_path = str(exported_plain)
        FakeMessageBox.reset()
        FakeMessageBox.question_result = QMessageBox.StandardButton.No
        FakeInputDialog.reset([])
        settings.exportConfigButton.click()
        assert exported_plain.is_file()
        assert manager.export_has_secrets(exported_plain) is False
        assert FakeInputDialog.calls == []
        raw_plain = exported_plain.read_text(encoding="utf-8")
        assert LLM_SECRET not in raw_plain
        assert SEARCH_SECRET not in raw_plain
        assert settings.saveStatusLabel.text() == f"配置已导出：{exported_plain}"

        # Import: wrong password is an error and leaves the current key intact.
        manager.set_llm_api_key("temp-secret-key")
        manager.save()
        FakeFileDialog.open_path = str(exported)
        FakeMessageBox.reset()
        FakeInputDialog.reset([("wrong-password", True)])
        settings.importConfigButton.click()
        assert manager.get_llm_api_key() == "temp-secret-key"
        assert settings.saveStatusLabel.text().startswith("导入失败：")
        assert any(call[0] == "critical" and call[1] == "导入失败" for call in FakeMessageBox.calls)
        assert FakeInputDialog.calls and FakeInputDialog.calls[0]["title"] == "导入配置"
        assert FakeInputDialog.calls[0]["echo"] == QLineEdit.EchoMode.Password

        # Import: correct password restores both secrets.
        FakeMessageBox.reset()
        FakeInputDialog.reset([("secret-pass", True)])
        settings.importConfigButton.click()
        assert manager.get_llm_api_key() == LLM_SECRET
        assert manager.get_search_api_key() == SEARCH_SECRET
        assert settings.saveStatusLabel.text() == "已导入并生效"
        assert settings.llmApiKeyEdit.text() == ""
        assert settings.llmKeyStatusLabel.text() == "已保存 Key（留空保持不变）"
        assert any(call[0] == "information" and call[1] == "导入成功" for call in FakeMessageBox.calls)
        assert LLM_SECRET not in "\n".join(
            label.text() for label in settings.findChildren(QLabel)
        )

        # Import without secrets must not ask for a passphrase.
        FakeFileDialog.open_path = str(exported_plain)
        FakeMessageBox.reset()
        FakeInputDialog.reset([])
        settings.importConfigButton.click()
        assert FakeInputDialog.calls == []
        assert settings.saveStatusLabel.text() == "已导入并生效"
        assert any(call[0] == "information" and call[1] == "导入成功" for call in FakeMessageBox.calls)


# ---------------------------------------------------------------------------
# Class mode: full screen, dark high contrast, minimum sizes, hidden controls
# ---------------------------------------------------------------------------


def test_class_mode_layout_and_exit_keys(qtbot, manager, paths, mock_server):
    mock_server.chunks = ["课堂回答：光合作用把光能转化为化学能。"]
    mock_server.chunk_delay = 0.0
    _configure(manager, mock_server.url, provider="searxng", first_timeout=1.0, total_timeout=5.0, font_scale=1.0)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _send_and_wait(qtbot, home, "什么是光合作用？", expected_state="ready", timeout=6000)

        home.classModeButton.click()
        qtbot.waitUntil(lambda: win.is_class_mode(), timeout=2000)
        qtbot.waitUntil(lambda: win.isFullScreen(), timeout=2000)
        qtbot.wait(30)

        assert win.topNav.isHidden()
        assert home.copyButton.isVisible()
        # 新布局：侧栏隐藏，actionBar 上的快捷按钮保留可见。
        assert home.sidebar.isHidden()
        assert home.newChatButton.isVisible()
        assert home.talkHintLabel.isVisible()
        assert home.questionEdit.isVisible()
        assert home.sendButton.isVisible()
        assert home.talkButton.isVisible()
        assert home.stopButton.isVisible()
        # 来源内联在 answerBrowser 中；旧 sourcesBrowser 仅隐藏保留做兼容。
        assert home.answerBrowser.isVisible()
        assert home.sourcesBrowser.isHidden()
        assert home.classModeButton.isVisible()
        assert "退出" in home.classModeButton.text()
        assert "光合作用" in home.answerBrowser.toPlainText()
        assert "来源：" in home.answerBrowser.toPlainText()

        qss = win.styleSheet()
        assert qss == theme_module.generate_qss("class", 1.0)
        assert "#0B1020" in qss
        assert "#F8FAFC" in qss
        assert "#FDE047" in qss
        sizes = _font_sizes(qss)
        assert sizes and min(sizes) >= 24
        assert "font-size: 24px" in _css_rule(qss, "QWidget")
        assert "min-height: 64px" in _css_rule(qss, "QPushButton")
        question_rule = _css_rule(qss, "QPlainTextEdit#questionEdit")
        assert "min-height: 132px" in question_rule
        assert "font-size: 28px" in _css_rule(qss, "QPlainTextEdit, QTextEdit")
        answer_rule_sizes = _font_sizes(_css_rule(qss, "QTextBrowser#answerBrowser"))
        assert answer_rule_sizes and min(answer_rule_sizes) >= 28
        nav_sizes = _font_sizes(_css_rule(qss, "QPushButton[nav=\"true\"]"))
        assert nav_sizes and min(nav_sizes) >= 24

        for browser in (home.answerBrowser, home.sourcesBrowser):
            doc_css = browser.document().defaultStyleSheet()
            doc_sizes = _font_sizes(doc_css)
            assert doc_sizes, doc_css
            assert min(doc_sizes) >= 24, doc_css
        assert "font-size: 28px" in home.answerBrowser.document().defaultStyleSheet()

        # Esc exits class mode and restores the normal theme and controls.
        QTest.keyClick(win, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: not win.is_class_mode(), timeout=2000)
        qtbot.wait(20)
        assert not win.isFullScreen()
        assert win.styleSheet() == theme_module.generate_qss("normal", 1.0)
        assert win.topNav.isVisible()
        assert home.copyButton.isVisible()
        assert not home.newChatButton.isHidden()
        assert home.classModeButton.text() == "上课模式"

        # F11 enters and F11 leaves again.
        QTest.keyClick(win, Qt.Key.Key_F11)
        qtbot.waitUntil(lambda: win.is_class_mode(), timeout=2000)
        QTest.keyClick(win, Qt.Key.Key_F11)
        qtbot.waitUntil(lambda: not win.is_class_mode(), timeout=2000)
        qtbot.wait(20)
        assert win.styleSheet() == theme_module.generate_qss("normal", 1.0)
        assert win.topNav.isVisible()


# ---------------------------------------------------------------------------
# About / diagnostics: background run_self_check, live progress, copy, data dir
# ---------------------------------------------------------------------------


def test_about_diagnostics_result_and_copy(qtbot, manager, paths, mock_server, monkeypatch):
    mock_server.mode = "normal"
    mock_server.chunks = ["你好"]
    _configure(
        manager,
        mock_server.url,
        provider="searxng",
        llm_key=LLM_SECRET,
        search_key=SEARCH_SECRET,
        asr_key=ASR_SECRET,
        asr_mode="disabled",
        first_timeout=3.0,
        total_timeout=5.0,
    )
    diag_module = importlib.import_module("app.core.diagnostics")
    real_run = diag_module.run_self_check
    captured = []

    def spy_run_self_check(**kwargs):
        captured.append(dict(kwargs))
        return real_run(**kwargs)

    # DiagnosticWorker imports the function locally at run time from this module.
    monkeypatch.setattr(diag_module, "run_self_check", spy_run_self_check)

    opened_urls = []
    monkeypatch.setattr(
        about_view_module,
        "QDesktopServices",
        SimpleNamespace(openUrl=lambda url: opened_urls.append(url) or True),
    )

    with _open_window(qtbot, manager, paths) as win:
        win.navAboutButton.click()
        qtbot.wait(10)
        about = win.about_view
        progress_texts = []

        assert about.copyReportButton.isEnabled() is False
        assert about.diagnoseButton.isEnabled() is True
        assert about.diagnoseOutput.toPlainText() == ""
        assert "1.0.0" in about.aboutAppLabel.text() or __version__ in about.aboutAppLabel.text()
        assert str(manager.config_path) in about.aboutConfigPathLabel.text()

        about.diagnoseButton.click()
        assert about.diagnoseButton.isEnabled() is False
        assert about.copyReportButton.isEnabled() is False

        progress_texts.append(about.diagnoseProgressLabel.text())

        def poll_diagnostics():
            text = about.diagnoseProgressLabel.text()
            if text and (not progress_texts or progress_texts[-1] != text):
                progress_texts.append(text)
            return about.diagnoseButton.isEnabled() and (
                "老师授课 AI 助手 自检报告" in about.diagnoseOutput.toPlainText()
            )

        qtbot.waitUntil(poll_diagnostics, timeout=15000)
        qtbot.waitUntil(lambda: not about.has_live_workers(), timeout=5000)
        report = about.diagnoseOutput.toPlainText()

        assert "版本：" + __version__ in report
        assert "配置路径：" + str(manager.config_path) in report
        assert "数据目录：" + str(paths.root) in report
        assert "[通过] 模型 API" in report
        assert "[通过] 搜索服务" in report
        assert "[跳过] 语音识别" in report
        assert "[通过] 存储路径" in report or "[警告] 存储路径" in report
        assert LLM_SECRET not in report
        assert SEARCH_SECRET not in report
        assert ASR_SECRET not in report
        assert about.diagnoseProgressLabel.text().startswith("自检完成 · ")
        assert any("正在检查" in text for text in progress_texts)
        assert about.copyReportButton.isEnabled() is True
        assert about.diagnoseButton.isEnabled() is True

        assert captured, "run_self_check was not called"
        kwargs = captured[0]
        assert kwargs.get("llm_api_key") == LLM_SECRET
        assert kwargs.get("search_api_key") == SEARCH_SECRET
        assert kwargs.get("asr_online_api_key") == ASR_SECRET
        assert kwargs.get("app_version") == __version__
        assert callable(kwargs.get("on_progress"))
        assert Path(kwargs.get("paths").root) == paths.root
        assert kwargs.get("config").llm.max_tokens == manager.config.llm.max_tokens
        assert mock_server.chat_request_count >= 1

        about.copyReportButton.click()
        assert QApplication.clipboard().text() == report
        assert about.copyReportButton.text() == "已复制"
        qtbot.waitUntil(lambda: about.copyReportButton.text() == "复制自检结果", timeout=2500)

        about.openDataDirButton.click()
        assert len(opened_urls) == 1
        assert opened_urls[0].isLocalFile()
        assert Path(opened_urls[0].toLocalFile()) == paths.root

        about.backButton.click()
        qtbot.wait(10)
        assert win.stack.currentWidget() is win.home_view
        assert win.topNav.isVisible()


# ---------------------------------------------------------------------------
# Voice: fake recorder + fake ASR worker (generation isolation, fallbacks)
# ---------------------------------------------------------------------------


def test_voice_flow_generation_isolation_errors_and_long_press(
    qtbot, manager, paths, mock_server, monkeypatch
):
    srv = mock_server
    offline_dir = paths.root / "models" / "fake-vosk"
    _configure(
        manager,
        srv.url,
        provider="none",
        search_key="",
        asr_mode="offline",
        offline_path=str(offline_dir),
        first_timeout=1.0,
        total_timeout=4.0,
    )

    class FakeRecorder:
        instances = []
        next_pcm = b"RIFF-fake-pcm"

        def __init__(self, silence_seconds=1.5, max_seconds=15.0):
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
            FakeRecorder.instances.append(self)

        def start(self):
            self.started = True
            self.is_recording = True

        def stop(self):
            self.stopped = True
            self.is_recording = False
            return FakeRecorder.next_pcm

        def cancel(self):
            self.cancelled = True
            self.is_recording = False

    class FakeWarmupWorker(QObject):
        done = Signal()
        instances = []

        def __init__(self, model_path):
            super().__init__()
            self.model_path = model_path
            self.started = False
            FakeWarmupWorker.instances.append(self)

        def start(self):
            self.started = True
            self.done.emit()

        def is_alive(self):
            return False

        def join(self, timeout=None):
            return None

    class FakeASRWorker(QObject):
        result_ready = Signal(int, str)
        error_ready = Signal(int, str)
        instances = []

        def __init__(self, generation, pcm, cfg, storage_root, online_api_key):
            super().__init__()
            self.generation = generation
            self.pcm = pcm
            self.cfg = cfg
            self.storage_root = storage_root
            self.online_api_key = online_api_key
            self.started = False
            FakeASRWorker.instances.append(self)

        def start(self):
            self.started = True

        def is_alive(self):
            return False

        def join(self, timeout=None):
            return None

    monkeypatch.setattr(home_view_module, "AudioRecorder", FakeRecorder)
    monkeypatch.setattr(home_view_module, "WarmupWorker", FakeWarmupWorker)
    monkeypatch.setattr(home_view_module, "ASRWorker", FakeASRWorker)
    monkeypatch.setattr(
        home_view_module,
        "resolve_model_path",
        lambda cfg, root: str(Path(root) / "models" / "fake-vosk"),
    )

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        question = home.questionEdit

        # 1) Start, auto-finish by silence/recorder.finished, result only fills input.
        home.talkButton.click()
        qtbot.wait(10)
        assert home._recording is True
        assert len(FakeRecorder.instances) == 1
        recorder1 = FakeRecorder.instances[0]
        assert recorder1.started and not recorder1.stopped
        assert home.statusLabel.text().startswith("录音中")
        talk_text = home.talkButton.text()
        assert "松开结束" in talk_text or "点击结束" in talk_text
        assert FakeWarmupWorker.instances and FakeWarmupWorker.instances[-1].started
        assert FakeWarmupWorker.instances[-1].model_path == str(offline_dir)
        # 录音计时改用真实时钟（time.monotonic），不再读取 recorder.elapsed。
        qtbot.wait(140)
        btn_match = re.search(r"（(\d+\.\d)s）", home.talkButton.text())
        status_match = re.search(r"录音中 · (\d+\.\d)s", home.statusLabel.text())
        assert btn_match and status_match, (home.talkButton.text(), home.statusLabel.text())
        assert float(btn_match.group(1)) > 0.0
        assert btn_match.group(1) == status_match.group(1)
        recorder1.finished = True
        qtbot.waitUntil(lambda: len(FakeASRWorker.instances) == 1, timeout=1500)
        qtbot.wait(10)
        assert recorder1.stopped
        assert home._recognizing is True
        assert "识别中" in home.statusLabel.text()
        assert "识别中" in home.talkButton.text()
        assert not home.talkButton.isEnabled()
        worker1 = FakeASRWorker.instances[0]
        assert worker1.pcm == FakeRecorder.next_pcm

        worker1.result_ready.emit(worker1.generation, " 光合作用是什么 ")
        qtbot.waitUntil(lambda: "光合作用是什么" in question.toPlainText(), timeout=2000)
        qtbot.waitUntil(lambda: not home._recognizing, timeout=2000)
        qtbot.wait(20)
        assert question.toPlainText() == "光合作用是什么"
        assert home._request_active is False
        assert srv.chat_request_count == 0
        assert home.statusLabel.text() == "就绪"
        assert home.talkButton.isEnabled()
        assert home.talkHintLabel.text().startswith("识别完成")

        # 2) Old ASR result is ignored; only the current generation lands.
        home.newChatButton.click()
        qtbot.wait(10)
        assert question.toPlainText() == ""
        home.talkButton.click()
        qtbot.wait(10)
        assert len(FakeRecorder.instances) == 2
        # A second click (not a long press) ends recording.
        home.talkButton.click()
        qtbot.waitUntil(lambda: len(FakeASRWorker.instances) == 2, timeout=1500)
        worker2 = FakeASRWorker.instances[1]
        worker1.result_ready.emit(worker1.generation, " 串台的旧结果 ")
        qtbot.wait(60)
        assert "串台" not in question.toPlainText()
        assert home._recognizing is True
        worker2.result_ready.emit(worker2.generation, " 新结果 ")
        qtbot.waitUntil(lambda: "新结果" in question.toPlainText(), timeout=2000)
        qtbot.waitUntil(lambda: not home._recognizing, timeout=2000)
        assert question.toPlainText() == "新结果"

        # 3) ASR error falls back to the keyboard with a Chinese hint.
        home.newChatButton.click()
        qtbot.wait(10)
        home.talkButton.click()
        qtbot.wait(10)
        home.talkButton.click()
        qtbot.waitUntil(lambda: len(FakeASRWorker.instances) == 3, timeout=1500)
        worker3 = FakeASRWorker.instances[2]
        worker3.error_ready.emit(worker3.generation, "在线语音识别 HTTP 401")
        qtbot.waitUntil(lambda: not home._recognizing, timeout=2000)
        qtbot.wait(15)
        status = home.statusLabel.text()
        assert "识别失败" in status
        assert "在线语音识别 HTTP 401" in status
        assert "键盘输入" in status
        assert home.talkHintLabel.text() == "语音识别不可用，已降级为键盘输入。"
        assert home.talkButton.isEnabled()
        assert home.talkButton.text() == "🎤 点击说话"
        assert question.isEnabled()

        # 4) Press-and-hold >= 400 ms and release ends the recording once.
        home.newChatButton.click()
        qtbot.wait(10)
        home.talkButton.click()
        qtbot.wait(10)
        assert len(FakeRecorder.instances) == 4
        before_workers = len(FakeASRWorker.instances)
        center = home.talkButton.rect().center()
        QTest.mousePress(
            home.talkButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, center,
        )
        qtbot.wait(460)
        QTest.mouseRelease(
            home.talkButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, center,
        )
        qtbot.waitUntil(lambda: len(FakeASRWorker.instances) == before_workers + 1, timeout=1500)
        worker4 = FakeASRWorker.instances[-1]
        qtbot.wait(60)
        assert len(FakeASRWorker.instances) == before_workers + 1
        assert home._recognizing is True
        worker4.result_ready.emit(worker4.generation, " 长按结果 ")
        qtbot.waitUntil(lambda: "长按结果" in question.toPlainText(), timeout=2000)
        qtbot.waitUntil(lambda: not home._recognizing, timeout=2000)
        assert question.toPlainText() == "长按结果"
        assert srv.chat_request_count == 0

        # 5) Press-and-hold directly from idle starts on press and ends on release.
        home.newChatButton.click()
        qtbot.wait(10)
        assert home._recording is False and home._recognizing is False
        before_recorders = len(FakeRecorder.instances)
        before_workers = len(FakeASRWorker.instances)
        center = home.talkButton.rect().center()
        QTest.mousePress(
            home.talkButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, center,
        )
        qtbot.waitUntil(
            lambda: len(FakeRecorder.instances) == before_recorders + 1 and home._recording,
            timeout=1000,
        )
        recorder5 = FakeRecorder.instances[-1]
        assert recorder5.started
        qtbot.wait(450)
        QTest.mouseRelease(
            home.talkButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, center,
        )
        qtbot.waitUntil(
            lambda: len(FakeASRWorker.instances) == before_workers + 1, timeout=1500
        )
        qtbot.wait(60)
        assert len(FakeRecorder.instances) == before_recorders + 1
        assert recorder5.stopped
        assert home._recognizing is True
        worker5 = FakeASRWorker.instances[-1]
        worker5.result_ready.emit(worker5.generation, " 直接长按结果 ")
        qtbot.waitUntil(lambda: "直接长按结果" in question.toPlainText(), timeout=2000)
        qtbot.waitUntil(lambda: not home._recognizing, timeout=2000)
        assert question.toPlainText() == "直接长按结果"
        assert srv.chat_request_count == 0


def test_voice_disabled_and_recorder_failure_fallbacks(qtbot, manager, paths, monkeypatch):
    _configure(manager, "http://127.0.0.1:1/v1", provider="none", search_key="", asr_mode="disabled")

    class FailRecorder:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("没有可用的麦克风")

        def stop(self):
            return b""

        def cancel(self):
            pass

    monkeypatch.setattr(home_view_module, "AudioRecorder", FailRecorder)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        home.talkButton.click()
        qtbot.wait(10)
        assert home._recording is False
        assert "语音识别已关闭" in home.statusLabel.text()
        assert "键盘输入" in home.talkHintLabel.text()
        assert home.questionEdit.isEnabled()

        cfg = manager.config
        cfg.asr.mode = "offline"
        cfg.asr.offline_model_path = str(paths.root / "models" / "missing")
        manager.save()
        home.talkButton.click()
        qtbot.wait(10)
        assert home._recording is False
        assert home.statusLabel.text().startswith("无法开始录音：")
        assert "没有可用的麦克风" in home.statusLabel.text()
        assert "已降级为键盘输入" in home.talkHintLabel.text()
        assert home.questionEdit.isEnabled()
        assert home.talkButton.isEnabled()
        assert home.questionEdit.hasFocus() or QApplication.focusWidget() is home.questionEdit


# ---------------------------------------------------------------------------
# Optional documentation screenshots (set TEACHERHELPER_WRITE_SCREENSHOTS=1)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("TEACHERHELPER_WRITE_SCREENSHOTS"),
    reason="设置 TEACHERHELPER_WRITE_SCREENSHOTS=1 后生成 docs/screenshots",
)
def test_capture_documentation_screenshots(qtbot, manager, paths, mock_server):
    from PySide6.QtGui import QFontDatabase

    assert QFontDatabase.families(), (
        "离屏截图需要可用字体：请设置 QT_QPA_FONTDIR=C:/Windows/Fonts，"
        "并用 QT_QPA_PLATFORM=offscreen 启动 pytest"
    )
    out_dir = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)

    mock_server.searx_results = [
        {
            "title": "光合作用 - 百度百科",
            "url": "https://baike.baidu.com/item/光合作用",
            "content": "光合作用是绿色植物利用光能，把二氧化碳和水合成有机物并释放氧气的过程。",
        },
        {
            "title": "光反应与暗反应 - 中国科普博览",
            "url": "https://www.kepu.net.cn/gb/lives/botany/photo/",
            "content": "光反应在类囊体薄膜上进行，暗反应（卡尔文循环）在叶绿体基质中完成。",
        },
        {
            "title": "光合作用 - 维基百科",
            "url": "https://zh.wikipedia.org/wiki/光合作用",
            "content": "光合作用把光能转化为化学能，是生物圈能量流动的基础。",
        },
    ]
    answer = """# 光合作用：把光能变成化学能

光合作用是绿色植物利用光能，将二氧化碳和水合成有机物并释放氧气的过程。它既是生物圈能量流动的起点，也是大气中氧气的主要来源。

## 两个阶段

1. **光反应**（类囊体薄膜）：分解水、释放氧气，把光能转化为 ATP 和 NADPH 中的化学能。
2. **暗反应 / 卡尔文循环**（叶绿体基质）：固定二氧化碳，利用 ATP 和 NADPH 合成葡萄糖。

> 课堂记忆口诀：光反应“抓光、拆水、造能量”，暗反应“固碳、耗能、造糖”。

$$6CO_2 + 6H_2O \\to C_6H_{12}O_6 + 6O_2 \\quad (光能)$$

| 阶段 | 进行场所 | 能量变化 | 产物 |
| --- | --- | --- | --- |
| 光反应 | 类囊体薄膜 | 光能 → 化学能 | ATP、NADPH、O₂ |
| 暗反应 | 叶绿体基质 | 消耗 ATP、NADPH | 葡萄糖 |

```python
def photosynthesis_rate(light: float, co2: float) -> float:
    # 教学用简化模型：光照与 CO₂ 共同限制光合速率。
    return min(light, 1.0) * min(co2, 1.0) * 10.0
```

**课堂追问**：为什么夜间植物通常不释放氧气？请结合光反应的条件说明。"""
    mock_server.chunks = [answer[i:i + 180] for i in range(0, len(answer), 180)]
    mock_server.chunk_delay = 0.12
    _configure(
        manager,
        mock_server.url + "/v1",
        provider="searxng",
        search_base_url=mock_server.url,
        first_timeout=4.0,
        total_timeout=20.0,
        max_results=3,
        max_tokens=512,
        font_scale=1.0,
    )

    def save_shot(widget, name):
        qtbot.wait(60)
        pix = widget.grab()
        assert (pix.width(), pix.height()) == (1440, 900), (name, pix.width(), pix.height())
        target = out_dir / name
        assert pix.save(str(target), "PNG")
        assert target.stat().st_size > 10000, target

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _send_and_wait(
            qtbot, home, "请为初二生物课讲解光合作用，并对比光反应和暗反应。", timeout=15000
        )
        assert "光合作用" in home.answerBrowser.toPlainText()
        assert "来源：" in home.answerBrowser.toPlainText()
        home.questionEdit.setPlainText("用一个生活例子解释光反应和暗反应的区别")
        home.answerBrowser.verticalScrollBar().setValue(0)
        qtbot.wait(80)
        home.answerBrowser.verticalScrollBar().setValue(0)
        save_shot(win, "home.png")

        win.navSettingsButton.click()
        qtbot.wait(80)
        save_shot(win, "settings.png")

        win.navAboutButton.click()
        qtbot.wait(60)
        about = win.about_view
        about.diagnoseButton.click()
        qtbot.waitUntil(
            lambda: about.diagnoseButton.isEnabled()
            and "老师授课 AI 助手 自检报告" in about.diagnoseOutput.toPlainText(),
            timeout=20000,
        )
        qtbot.waitUntil(lambda: not about.has_live_workers(), timeout=5000)
        about.scroll.verticalScrollBar().setValue(
            about.scroll.verticalScrollBar().maximum()
        )
        save_shot(win, "about.png")

        win.show_home()
        qtbot.wait(40)
        win.enter_class_mode(full_screen=True)
        qtbot.wait(80)
        win.showNormal()
        win.resize(1440, 900)
        qtbot.wait(120)
        home.answerBrowser.verticalScrollBar().setValue(0)
        qtbot.wait(80)
        home.answerBrowser.verticalScrollBar().setValue(0)
        save_shot(win, "class_mode.png")
        win.exit_class_mode()
