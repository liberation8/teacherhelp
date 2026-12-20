"""WorkBuddy CN 扫码登录（OAuth）UI / worker 测试：全部离屏、离线、可复现。"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QMessageBox, QPushButton

from app.core import workbuddy as wb
from app.core.errors import LLMError
from app.core.workbuddy import WorkBuddyAccountInfo, WorkBuddyOAuthPoll, WorkBuddyOAuthStart
from app.ui import oauth_dialog as oauth_dialog_module
from app.ui import settings_view as settings_view_module
from app.ui.main_window import MainWindow
from app.ui.oauth_dialog import WorkBuddyLoginDialog
from app.ui.workers import WorkBuddyOAuthPollWorker, WorkBuddyOAuthStartWorker
from tests.mock_workbuddy import MockWorkBuddyServer

START_URL = "https://www.codebuddy.cn/login?state=ui-state-1&x=1"


def _start(login_id: str = "wbo_ui_1", auth_url: str = START_URL, *, ttl_ms: int = 600_000) -> WorkBuddyOAuthStart:
    return WorkBuddyOAuthStart(
        login_id=login_id,
        auth_url=auth_url,
        expires_at_ms=int(time.time() * 1000) + ttl_ms,
        expires_in=max(1, ttl_ms // 1000),
        region="cn",
    )


def _account(
    account_id: str = "acct-ui-oauth-1",
    nickname: str = "扫码用户",
    uid: str = "uid-ui-oauth-1",
) -> WorkBuddyAccountInfo:
    return WorkBuddyAccountInfo(
        region="cn",
        account_id=account_id,
        uid=uid,
        nickname=nickname,
        display_name="OAuth Tester",
        source="oauth",
        vault_path="",
    )


def _poll_result(account: WorkBuddyAccountInfo | None = None) -> WorkBuddyOAuthPoll:
    account = account or _account()
    return WorkBuddyOAuthPoll(
        done=True,
        account_id=account.account_id,
        account_name=account.nickname,
        account=account,
    )


def _seed_oauth_account(
    root: Path,
    account_id: str,
    nickname: str,
    *,
    access: str,
    refresh: str,
    uid: str,
) -> WorkBuddyAccountInfo:
    wb._oauth_save_account(
        root,
        wb._Account(
            region="cn",
            account_id=account_id,
            uid=uid,
            nickname=nickname,
            display_name="OAuth Tester",
            auth={
                "accessToken": access,
                "refreshToken": refresh,
                "expiresAt": int(time.time()) + 3600,
                "refreshExpiresAt": int(time.time()) + 86400,
            },
            source="oauth",
            vault_path="",
        ),
    )
    return WorkBuddyAccountInfo(
        region="cn",
        account_id=account_id,
        uid=uid,
        nickname=nickname,
        display_name="OAuth Tester",
        source="oauth",
        vault_path="",
    )


def _wait_qr(qtbot, dialog: WorkBuddyLoginDialog, timeout: int = 4000) -> None:
    qtbot.waitUntil(
        lambda: bool(dialog.linkEdit.text())
        and dialog.qrLabel.pixmap() is not None
        and not dialog.qrLabel.pixmap().isNull(),
        timeout=timeout,
    )


class _FakeOAuth:
    """Thread-safe fake for app.core.workbuddy oauth_* used by UI tests."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.start_calls = 0
        self.poll_calls = 0
        self.cancel_calls: list[str] = []
        self.cancel_event = threading.Event()
        self.start_fn = None
        self.poll_fn = None

    def start(self, *, timeout: float = 30.0) -> WorkBuddyOAuthStart:
        with self.lock:
            self.start_calls += 1
            n = self.start_calls
        if self.start_fn is not None:
            return self.start_fn(n)
        return _start(f"wbo_ui_{n}", f"{START_URL}&n={n}")

    def poll(self, storage_root, login_id: str, *, timeout: float = 15.0) -> WorkBuddyOAuthPoll:
        with self.lock:
            self.poll_calls += 1
            n = self.poll_calls
        if self.poll_fn is not None:
            return self.poll_fn(n, self)
        self.cancel_event.wait(0.02)
        return WorkBuddyOAuthPoll(done=False)

    def cancel(self, login_id: str) -> bool:
        with self.lock:
            self.cancel_calls.append(login_id)
        self.cancel_event.set()
        return True


@pytest.fixture
def fake_oauth(monkeypatch):
    fake = _FakeOAuth()
    monkeypatch.setattr(wb, "oauth_start", fake.start)
    monkeypatch.setattr(wb, "oauth_poll", fake.poll)
    monkeypatch.setattr(wb, "oauth_cancel", fake.cancel)
    return fake


@pytest.fixture
def dialog_factory(qtbot, tmp_path):
    root = tmp_path / "TeacherAgent"
    created: list[WorkBuddyLoginDialog] = []

    def make(*, poll_interval: float = 0.05, parent=None) -> WorkBuddyLoginDialog:
        dialog = WorkBuddyLoginDialog(root, parent, poll_interval=poll_interval)
        qtbot.addWidget(dialog)
        created.append(dialog)
        return dialog

    yield make

    for dialog in created:
        try:
            dialog.shutdown()
        except Exception:
            pass
    for dialog in created:
        workers = [getattr(dialog, "_start_worker", None), getattr(dialog, "_poll_worker", None)]
        workers += list(getattr(dialog, "_retired_workers", []))
        for worker in workers:
            try:
                if worker is not None:
                    worker.join(0.6)
            except Exception:
                pass


def _configure(
    manager,
    paths,
    *,
    provider: str = "workbuddy",
    region: str = "cn",
    vault_dir: Path | None = None,
) -> None:
    cfg = manager.config
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.model = "mock-model"
    cfg.llm.temperature = 0.2
    cfg.llm.max_tokens = 128
    cfg.llm.first_token_timeout = 8.0
    cfg.llm.total_timeout = 40.0
    cfg.llm.max_history_messages = 12
    cfg.search.provider = "none"
    cfg.search.base_url = ""
    cfg.search.timeout = 1.0
    cfg.search.max_results = 3
    cfg.asr.mode = "disabled"
    cfg.asr.offline_model_path = str(Path(paths.root).parent / "no-such-model")
    cfg.workbuddy.provider = provider
    cfg.workbuddy.vault_dir = str(vault_dir if vault_dir is not None else Path(paths.root) / "no-such-vault")
    cfg.workbuddy.region = region
    cfg.workbuddy.account_id = ""
    cfg.workbuddy.model = ""
    cfg.workbuddy.reasoning_effort = ""
    cfg.workbuddy.credits_refresh_minutes = 5
    cfg.workbuddy.catalog_refresh_hours = 6.0
    manager.save(cfg)
    manager.set_llm_api_key("test-openai-key")
    manager.set_search_api_key("")
    manager.set_asr_online_api_key("")
    manager.save()


@contextmanager
def _open_window(qtbot, manager, paths):
    app_dir = Path(paths.root).parent / "appdir"
    app_dir.mkdir(parents=True, exist_ok=True)
    win = MainWindow(manager, paths, app_dir=app_dir)
    qtbot.addWidget(win)
    win.resize(1440, 900)
    win.show()
    qtbot.wait(25)
    try:
        yield win
    finally:
        for view in (win.home_view, win.settings_view):
            dialog = getattr(view, "_wb_login_dialog", None)
            if dialog is not None:
                try:
                    dialog.shutdown()
                except Exception:
                    pass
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
            qtbot.waitUntil(lambda: not win.home_view.has_live_workers(), timeout=4000)
        except Exception:
            pass
        for view in (win.home_view, win.settings_view):
            try:
                view.shutdown(0.5)
            except Exception:
                pass


@pytest.fixture
def wb_server(monkeypatch):
    server = MockWorkBuddyServer()
    monkeypatch.setattr(wb, "CN_CHAT_BASE", server.url)
    monkeypatch.setattr(wb, "CN_BILLING_BASE", server.url)
    monkeypatch.setattr(wb, "GLOBAL_BASE", server.url)
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def message_box_calls(monkeypatch):
    calls: list[tuple[str, tuple]] = []

    class FakeMessageBox:
        StandardButton = QMessageBox.StandardButton

        @classmethod
        def _record(cls, kind: str, *args, **kwargs):
            calls.append((kind, args))
            return QMessageBox.StandardButton.No

        @classmethod
        def warning(cls, *args, **kwargs):
            return cls._record("warning", *args, **kwargs)

        @classmethod
        def information(cls, *args, **kwargs):
            return cls._record("information", *args, **kwargs)

        @classmethod
        def critical(cls, *args, **kwargs):
            return cls._record("critical", *args, **kwargs)

        @classmethod
        def question(cls, *args, **kwargs):
            return cls._record("question", *args, **kwargs)

    monkeypatch.setattr(settings_view_module, "QMessageBox", FakeMessageBox)
    return calls


def _visible_login_dialogs() -> list[WorkBuddyLoginDialog]:
    return [
        w
        for w in QApplication.topLevelWidgets()
        if isinstance(w, WorkBuddyLoginDialog) and w.isVisible()
    ]


def _wait_login_dialog(qtbot, view) -> WorkBuddyLoginDialog:
    def ready() -> bool:
        dialog = getattr(view, "_wb_login_dialog", None)
        return (
            dialog is not None
            and dialog.isVisible()
            and bool(dialog._login_id)
            and dialog._poll_worker is not None
        )

    qtbot.waitUntil(ready, timeout=5000)
    return view._wb_login_dialog


def _open_home_login(qtbot, home) -> WorkBuddyLoginDialog:
    qtbot.mouseClick(home.creditsCapsuleButton, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
        timeout=3000,
    )
    qtbot.mouseClick(home._credits_popover.loginButton, Qt.MouseButton.LeftButton)
    return _wait_login_dialog(qtbot, home)


def _open_settings_login(qtbot, settings) -> WorkBuddyLoginDialog:
    qtbot.mouseClick(settings.wbLoginButton, Qt.MouseButton.LeftButton)
    return _wait_login_dialog(qtbot, settings)


# ---------------------------------------------------------------------------
# 对话框
# ---------------------------------------------------------------------------


def test_dialog_start_renders_qr_link_waiting_and_copy_open(qtbot, dialog_factory, fake_oauth, monkeypatch):
    dialog = dialog_factory()
    assert dialog.objectName() == "wbLoginDialog"
    assert not dialog.isModal()

    for cls, name in (
        (QLabel, "wbLoginQrLabel"),
        (QLineEdit, "wbLoginLinkEdit"),
        (QPushButton, "wbLoginCopyButton"),
        (QPushButton, "wbLoginOpenButton"),
        (QPushButton, "wbLoginRetryButton"),
        (QPushButton, "wbLoginCancelButton"),
        (QLabel, "wbLoginStatusLabel"),
        (QLabel, "wbLoginTitleLabel"),
        (QLabel, "wbLoginGuideLabel"),
        (QLabel, "wbLoginRiskLabel"),
    ):
        assert dialog.findChild(cls, name) is not None, name

    clipboard = QGuiApplication.clipboard()
    clipboard.setText("sentinel-clipboard")
    dialog.show()
    _wait_qr(qtbot, dialog)

    assert fake_oauth.start_calls == 1
    expected_url = dialog.linkEdit.text()
    assert expected_url.startswith(START_URL) and expected_url.endswith("n=1")
    assert dialog.linkEdit.isReadOnly()
    assert dialog.qrLabel.width() == 280 and dialog.qrLabel.height() == 280
    pix = dialog.qrLabel.pixmap()
    assert pix is not None and not pix.isNull()
    assert pix.width() > 200 and pix.height() > 200
    assert clipboard.text() == "sentinel-clipboard"

    qtbot.waitUntil(
        lambda: "已等待" in dialog.statusLabel.text() and "分钟后过期" in dialog.statusLabel.text(),
        timeout=3000,
    )

    qtbot.mouseClick(dialog.copyButton, Qt.MouseButton.LeftButton)
    assert clipboard.text() == expected_url
    assert "已复制" in dialog.statusLabel.text()

    opened: list[QUrl] = []
    fake_qds = SimpleNamespace(openUrl=lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(oauth_dialog_module, "QDesktopServices", fake_qds)
    qtbot.mouseClick(dialog.openButton, Qt.MouseButton.LeftButton)
    assert len(opened) == 1
    assert isinstance(opened[0], QUrl)
    assert opened[0].toString() == expected_url
    assert opened[0].scheme() in ("http", "https")
    assert opened[0].host() == "www.codebuddy.cn"

    login_id = dialog._login_id
    poll_worker = dialog._poll_worker
    assert poll_worker is not None
    dialog.shutdown()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=1500)
    qtbot.waitUntil(lambda: not poll_worker.is_alive(), timeout=1500)
    assert login_id in fake_oauth.cancel_calls


def test_dialog_non_http_auth_url_disables_copy_and_open(qtbot, dialog_factory, fake_oauth, monkeypatch):
    fake_oauth.start_fn = lambda n: _start("wbo_bad_url", "javascript:alert(1)")
    opened: list[QUrl] = []
    fake_qds = SimpleNamespace(openUrl=lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(oauth_dialog_module, "QDesktopServices", fake_qds)
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("sentinel-clipboard")

    dialog = dialog_factory()
    dialog.show()
    qtbot.waitUntil(lambda: dialog.linkEdit.text() == "javascript:alert(1)", timeout=2000)
    assert not dialog.copyButton.isEnabled()
    assert not dialog.openButton.isEnabled()
    qtbot.mouseClick(dialog.copyButton, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(dialog.openButton, Qt.MouseButton.LeftButton)
    assert clipboard.text() == "sentinel-clipboard"
    assert opened == []
    dialog.shutdown()


def test_dialog_transient_error_continues_then_success_emits_and_auto_closes(qtbot, dialog_factory, fake_oauth):
    account = _account()
    allow_success = threading.Event()
    state = {"transient": 0}

    def poll_fn(n, fake):
        if n == 1:
            state["transient"] += 1
            raise LLMError("扫码登录网络请求失败：连接被拒绝。", code="network", retryable=True)
        while not allow_success.is_set():
            if fake.cancel_event.wait(0.05):
                return WorkBuddyOAuthPoll(done=False)
        return _poll_result(account)

    fake_oauth.poll_fn = poll_fn
    dialog = dialog_factory(poll_interval=0.05)
    emitted: list = []
    dialog.accountAdded.connect(lambda acc: emitted.append(acc))
    dialog.show()
    _wait_qr(qtbot, dialog)

    qtbot.waitUntil(
        lambda: "网络异常，正在重试…" in dialog.statusLabel.text() and "已等待" in dialog.statusLabel.text(),
        timeout=3000,
    )
    assert state["transient"] == 1
    poll_worker = dialog._poll_worker
    assert poll_worker is not None

    allow_success.set()
    qtbot.waitUntil(lambda: len(emitted) == 1, timeout=3000)
    assert emitted[0] is account
    assert dialog.statusLabel.text().startswith("登录成功")
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=3000)
    qtbot.waitUntil(lambda: not poll_worker.is_alive(), timeout=1500)
    assert fake_oauth.cancel_calls == []
    assert fake_oauth.poll_calls >= 2
    assert dialog._login_id == ""
    assert dialog._poll_worker is None


def test_dialog_poll_failure_clears_qr_enables_retry_and_new_qr(qtbot, dialog_factory, fake_oauth):
    fail_now = threading.Event()
    hold_retry = threading.Event()
    calls = {"n": 0}

    def poll_fn(n, fake):
        calls["n"] += 1
        if calls["n"] == 1:
            while not fail_now.is_set():
                if fake.cancel_event.wait(0.02):
                    return WorkBuddyOAuthPoll(done=False)
            raise LLMError("扫码登录失败：二维码会话不存在", code="oauth_error", retryable=False)
        hold_retry.wait(0.02)
        return WorkBuddyOAuthPoll(done=False)

    fake_oauth.poll_fn = poll_fn
    dialog = dialog_factory(poll_interval=0.05)
    dialog.show()
    _wait_qr(qtbot, dialog)
    assert dialog.linkEdit.text().endswith("n=1")

    fail_now.set()
    qtbot.waitUntil(lambda: "二维码会话不存在" in dialog.statusLabel.text(), timeout=3000)
    assert dialog.linkEdit.text() == ""
    assert dialog.qrLabel.pixmap().isNull()
    assert dialog.retryButton.isEnabled()
    assert dialog.cancelButton.isEnabled()
    assert not dialog.copyButton.isEnabled()
    assert not dialog.openButton.isEnabled()

    qtbot.mouseClick(dialog.retryButton, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: fake_oauth.start_calls == 2, timeout=2000)
    qtbot.waitUntil(lambda: dialog.linkEdit.text().endswith("n=2"), timeout=3000)
    _wait_qr(qtbot, dialog)
    assert dialog.linkEdit.text() != ""
    assert dialog.copyButton.isEnabled()
    assert "已等待" in dialog.statusLabel.text()

    second_worker = dialog._poll_worker
    assert second_worker is not None
    dialog.shutdown()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=1500)
    qtbot.waitUntil(lambda: not second_worker.is_alive(), timeout=1500)
    assert "wbo_ui_2" in fake_oauth.cancel_calls


def test_dialog_start_failure_shows_error_and_retry_recovers(qtbot, dialog_factory, fake_oauth):
    def start_fn(n):
        if n == 1:
            raise LLMError("发起 WorkBuddy 扫码登录失败：连接被拒绝。", code="network", retryable=True)
        return _start(f"wbo_ui_{n}", f"https://www.codebuddy.cn/login?state=retry-{n}")

    fake_oauth.start_fn = start_fn
    dialog = dialog_factory()
    dialog.show()
    qtbot.waitUntil(lambda: "连接被拒绝" in dialog.statusLabel.text(), timeout=3000)
    assert dialog.linkEdit.text() == ""
    assert dialog.qrLabel.pixmap().isNull()
    assert dialog.retryButton.isEnabled()
    assert not dialog.copyButton.isEnabled()
    assert not dialog.openButton.isEnabled()
    assert fake_oauth.start_calls == 1

    qtbot.mouseClick(dialog.retryButton, Qt.MouseButton.LeftButton)
    _wait_qr(qtbot, dialog)
    assert fake_oauth.start_calls == 2
    assert dialog.linkEdit.text() == "https://www.codebuddy.cn/login?state=retry-2"
    assert "已等待" in dialog.statusLabel.text()

    worker = dialog._poll_worker
    assert worker is not None
    dialog.shutdown()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
    assert "wbo_ui_2" in fake_oauth.cancel_calls


@pytest.mark.parametrize("mode", ["cancel_button", "escape", "close", "shutdown"])
def test_dialog_cancel_paths_stop_worker_and_cancel_remote(qtbot, dialog_factory, fake_oauth, mode, capsys):
    dialog = dialog_factory(poll_interval=0.05)
    dialog.show()
    _wait_qr(qtbot, dialog)
    worker = dialog._poll_worker
    login_id = dialog._login_id
    assert worker is not None and login_id

    if mode == "cancel_button":
        qtbot.mouseClick(dialog.cancelButton, Qt.MouseButton.LeftButton)
    elif mode == "escape":
        qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    elif mode == "close":
        dialog.close()
    else:
        dialog.shutdown()

    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=2000)
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
    qtbot.waitUntil(lambda: login_id in fake_oauth.cancel_calls, timeout=1500)
    assert set(fake_oauth.cancel_calls) == {login_id}
    err = capsys.readouterr().err
    assert "QThread: Destroyed while thread is still running" not in err


def test_dialog_local_expiry_fails_and_never_emits_success(qtbot, dialog_factory, fake_oauth):
    fake_oauth.start_fn = lambda n: _start(f"wbo_exp_{n}", START_URL, ttl_ms=400)

    def poll_fn(n, fake):
        fake.cancel_event.wait(0.01)
        return WorkBuddyOAuthPoll(done=False)

    fake_oauth.poll_fn = poll_fn
    dialog = dialog_factory(poll_interval=0.05)
    emitted: list = []
    dialog.accountAdded.connect(lambda acc: emitted.append(acc))
    dialog.show()
    _wait_qr(qtbot, dialog)
    worker = dialog._poll_worker
    assert worker is not None

    qtbot.waitUntil(lambda: "登录二维码已过期，请重新开始。" in dialog.statusLabel.text(), timeout=3000)
    assert emitted == []
    assert dialog.linkEdit.text() == ""
    assert dialog.qrLabel.pixmap().isNull()
    assert dialog.retryButton.isEnabled()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
    assert dialog._poll_worker is None


def test_dialog_reopen_after_close_and_cancel_starts_again(qtbot, dialog_factory, fake_oauth):
    dialog = dialog_factory(poll_interval=0.05)
    dialog.show()
    _wait_qr(qtbot, dialog)
    assert fake_oauth.start_calls == 1

    dialog.close()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=1500)
    qtbot.waitUntil(lambda: dialog._poll_worker is None and dialog._start_worker is None, timeout=1500)
    dialog.show()
    qtbot.waitUntil(lambda: fake_oauth.start_calls == 2, timeout=2000)
    qtbot.waitUntil(lambda: dialog.linkEdit.text().endswith("n=2"), timeout=2000)
    _wait_qr(qtbot, dialog)

    qtbot.mouseClick(dialog.cancelButton, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=1500)
    qtbot.waitUntil(lambda: dialog._poll_worker is None and dialog._start_worker is None, timeout=1500)
    dialog.show()
    qtbot.waitUntil(lambda: fake_oauth.start_calls == 3, timeout=2000)
    qtbot.waitUntil(lambda: dialog.linkEdit.text().endswith("n=3"), timeout=2000)
    _wait_qr(qtbot, dialog)

    worker = dialog._poll_worker
    assert worker is not None
    dialog.shutdown()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
    dialog.show()
    qtbot.wait(50)
    assert fake_oauth.start_calls == 3

    dialog2 = dialog_factory()
    dialog2.show()
    _wait_qr(qtbot, dialog2)
    assert fake_oauth.start_calls == 4


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------


def test_start_worker_emits_started_ready(qtbot, monkeypatch):
    expected = _start()
    calls: list[float] = []

    def fake_start(*, timeout: float = 30.0):
        calls.append(timeout)
        return expected

    monkeypatch.setattr(wb, "oauth_start", fake_start)
    worker = WorkBuddyOAuthStartWorker(timeout=7.0)
    with qtbot.waitSignal(worker.started_ready, timeout=2000) as blocker:
        worker.start()
    worker.join(1.0)
    assert blocker.args == [expected]
    assert calls == [7.0]
    assert not worker.is_alive()


def test_start_worker_emits_error_ready(qtbot, monkeypatch):
    error = LLMError("发起 WorkBuddy 扫码登录失败：连接被拒绝。", code="network", retryable=True)

    def fake_start(*, timeout: float = 30.0):
        raise error

    monkeypatch.setattr(wb, "oauth_start", fake_start)
    worker = WorkBuddyOAuthStartWorker()
    with qtbot.waitSignal(worker.error_ready, timeout=2000) as blocker:
        worker.start()
    worker.join(1.0)
    assert blocker.args[0] is error
    assert getattr(blocker.args[0], "code", "") == "network"
    assert not worker.is_alive()

    def fake_boom(*, timeout: float = 30.0):
        raise ValueError("boom")

    monkeypatch.setattr(wb, "oauth_start", fake_boom)
    worker2 = WorkBuddyOAuthStartWorker()
    with qtbot.waitSignal(worker2.error_ready, timeout=2000) as blocker:
        worker2.start()
    worker2.join(1.0)
    wrapped = blocker.args[0]
    assert getattr(wrapped, "code", "") == "oauth_start_failed"
    assert "ValueError" in getattr(wrapped, "message", "")


def test_poll_worker_pending_transient_then_completed(qtbot, monkeypatch, tmp_path):
    result = _poll_result()
    sequence = [
        WorkBuddyOAuthPoll(done=False),
        LLMError("扫码登录网络请求失败：连接被拒绝。", code="network", retryable=True),
        WorkBuddyOAuthPoll(done=False),
        result,
    ]
    calls: list[tuple] = []
    cancels: list[str] = []
    lock = threading.Lock()

    def fake_poll(root, login_id, *, timeout: float = 15.0):
        with lock:
            calls.append((root, login_id, timeout))
            item = sequence.pop(0) if len(sequence) > 1 else sequence[0]
        if isinstance(item, BaseException):
            raise item
        time.sleep(0.01)
        return item

    def fake_cancel(login_id: str) -> bool:
        cancels.append(login_id)
        return True

    monkeypatch.setattr(wb, "oauth_poll", fake_poll)
    monkeypatch.setattr(wb, "oauth_cancel", fake_cancel)
    worker = WorkBuddyOAuthPollWorker(
        tmp_path,
        "wbo_poll_1",
        expires_at_ms=int(time.time() * 1000) + 30_000,
        poll_interval=0.01,
        request_timeout=2.0,
    )
    waiting = QSignalSpy(worker.waiting)
    transient = QSignalSpy(worker.transient_error)
    completed = QSignalSpy(worker.completed)
    failed = QSignalSpy(worker.failed)
    with qtbot.waitSignal(worker.completed, timeout=3000) as blocker:
        worker.start()
    worker.join(1.0)
    assert blocker.args == [result]
    assert not worker.is_alive()
    assert waiting.count() >= 1
    assert transient.count() == 1
    assert "连接被拒绝" in transient.at(0)[0]
    assert completed.count() == 1
    assert failed.count() == 0
    assert cancels == []
    assert len(calls) >= 2
    assert all(call[1] == "wbo_poll_1" for call in calls)


def test_poll_worker_non_retryable_fails_and_cancels_once(qtbot, monkeypatch, tmp_path):
    error = LLMError("扫码登录失败：二维码会话不存在", code="oauth_error", retryable=False)
    calls: list[str] = []
    cancels: list[str] = []

    def fake_poll(root, login_id, *, timeout: float = 15.0):
        calls.append(login_id)
        raise error

    def fake_cancel(login_id: str) -> bool:
        cancels.append(login_id)
        return True

    monkeypatch.setattr(wb, "oauth_poll", fake_poll)
    monkeypatch.setattr(wb, "oauth_cancel", fake_cancel)
    worker = WorkBuddyOAuthPollWorker(
        tmp_path,
        "wbo_fail_1",
        expires_at_ms=int(time.time() * 1000) + 30_000,
        poll_interval=0.01,
    )
    with qtbot.waitSignal(worker.failed, timeout=2000) as blocker:
        worker.start()
    worker.join(1.0)
    assert blocker.args == [error.message]
    assert calls == ["wbo_fail_1"]
    assert cancels == ["wbo_fail_1"]
    assert not worker.is_alive()


def test_poll_worker_local_expiry_never_calls_upstream(qtbot, monkeypatch, tmp_path):
    calls: list = []
    cancels: list[str] = []

    def fake_poll(*args, **kwargs):
        calls.append(args)
        return WorkBuddyOAuthPoll(done=False)

    def fake_cancel(login_id: str) -> bool:
        cancels.append(login_id)
        return True

    monkeypatch.setattr(wb, "oauth_poll", fake_poll)
    monkeypatch.setattr(wb, "oauth_cancel", fake_cancel)
    worker = WorkBuddyOAuthPollWorker(
        tmp_path,
        "wbo_expired",
        expires_at_ms=int(time.time() * 1000) - 10,
        poll_interval=0.01,
    )
    failed = QSignalSpy(worker.failed)
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=2000)
    worker.join(1.0)
    assert failed.count() == 1
    assert failed.at(0)[0] == "登录二维码已过期，请重新开始。"
    assert completed.count() == 0
    assert calls == []
    assert cancels == ["wbo_expired"]


@pytest.mark.parametrize("poll_interval", [0.05, 2.0])
def test_poll_worker_cancel_exits_quickly(qtbot, monkeypatch, tmp_path, poll_interval):
    calls: list[str] = []
    cancels: list[str] = []

    def fake_poll(root, login_id, *, timeout: float = 15.0):
        calls.append(login_id)
        time.sleep(0.02)
        return WorkBuddyOAuthPoll(done=False)

    def fake_cancel(login_id: str) -> bool:
        cancels.append(login_id)
        return True

    monkeypatch.setattr(wb, "oauth_poll", fake_poll)
    monkeypatch.setattr(wb, "oauth_cancel", fake_cancel)
    worker = WorkBuddyOAuthPollWorker(
        tmp_path,
        "wbo_cancel",
        expires_at_ms=int(time.time() * 1000) + 30_000,
        poll_interval=poll_interval,
    )
    waiting = QSignalSpy(worker.waiting)
    worker.start()
    qtbot.waitUntil(lambda: waiting.count() >= 1, timeout=2000)
    started = time.monotonic()
    worker.cancel()
    worker.join(1.0)
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    assert not worker.is_alive()
    assert cancels == ["wbo_cancel"]


# ---------------------------------------------------------------------------
# SettingsView / HomeView / 端到端
# ---------------------------------------------------------------------------


def test_settings_wb_login_guard_reuse_and_account_added_persistence(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "empty-settings-vault"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="global", vault_dir=vault_dir)
    account_id = "acct-oauth-settings-1"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "设置扫码用户",
        access="settings-access-secret",
        refresh="settings-refresh-secret",
        uid="uid-oauth-settings-1",
    )

    with _open_window(qtbot, manager, paths) as win:
        sv = win.settings_view
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        sv.wbVaultDirEdit.setText(str(vault_dir))
        sv._reload_wb_accounts()
        sentinel = "http://127.0.0.1:9/unsaved-v1"
        sv.llmBaseUrlEdit.setText(sentinel)
        saved_events: list = []
        sv.configSaved.connect(lambda cfg: saved_events.append(cfg))

        # global -> 只提示，不创建对话框
        sv.wbRegionCombo.setCurrentIndex(sv.wbRegionCombo.findData("global"))
        assert sv._current_wb_region() == "global"
        qtbot.mouseClick(sv.wbLoginButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: "仅支持国内 CN" in sv.wbImportStatusLabel.text(), timeout=1500)
        assert sv._wb_login_dialog is None
        visible_dialogs = [
            w for w in QApplication.topLevelWidgets() if isinstance(w, WorkBuddyLoginDialog) and w.isVisible()
        ]
        assert visible_dialogs == []

        # cn -> 打开，重复点击复用
        sv.wbRegionCombo.setCurrentIndex(sv.wbRegionCombo.findData("cn"))
        qtbot.mouseClick(sv.wbLoginButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: sv._wb_login_dialog is not None and sv._wb_login_dialog.isVisible(),
            timeout=3000,
        )
        dialog = sv._wb_login_dialog
        qtbot.waitUntil(lambda: bool(dialog._login_id), timeout=3000)
        qtbot.mouseClick(sv.wbLoginButton, Qt.MouseButton.LeftButton)
        qtbot.wait(30)
        assert sv._wb_login_dialog is dialog
        assert fake_oauth.start_calls == 1

        provider_before = manager.config.workbuddy.provider
        dialog.accountAdded.emit(account)
        qtbot.waitUntil(lambda: manager.config.workbuddy.account_id == account_id, timeout=3000)
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.provider == provider_before
        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == account_id
        assert persisted["workbuddy"]["provider"] == provider_before
        assert sv.wbAccountCombo.currentData() == account_id
        assert saved_events
        assert saved_events[-1].workbuddy.account_id == account_id
        assert saved_events[-1].workbuddy.region == "cn"
        status = sv.wbImportStatusLabel.text()
        assert "设置扫码用户" in status
        assert "oauth" in status
        assert "settings-access-secret" not in status
        assert "settings-refresh-secret" not in status
        assert sv.llmBaseUrlEdit.text() == sentinel

        worker = dialog._poll_worker
        login_id = dialog._login_id
        assert worker is not None
        sv.shutdown()
        qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=2000)
        assert sv._wb_login_dialog is None
        qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
        assert login_id in fake_oauth.cancel_calls


def test_home_popover_login_guard_dialog_and_account_added(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "empty-home-vault"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="global", vault_dir=vault_dir)
    account_id = "acct-oauth-home-1"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "首页扫码用户",
        access="home-access-secret",
        refresh="home-refresh-secret",
        uid="uid-oauth-home-1",
    )

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        qtbot.mouseClick(home.creditsCapsuleButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
            timeout=3000,
        )
        pop = home._credits_popover
        login_button = pop.findChild(QPushButton, "creditsLoginButton")
        assert login_button is pop.loginButton
        assert login_button.text() == "扫码登录"
        assert pop.findChild(QPushButton, "creditsRefreshButton") is pop.refreshButton
        assert pop.findChild(QPushButton, "creditsManageButton") is pop.manageButton
        assert pop.findChild(QPushButton, "creditsGoSettingsButton") is pop.goSettingsButton
        login_spy = QSignalSpy(pop.loginRequested)

        # global -> 仅提示，不弹窗
        qtbot.mouseClick(login_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: "仅支持国内 CN 账号" in home.statusLabel.text(), timeout=2000)
        assert login_spy.count() == 1
        assert home._wb_login_dialog is None
        visible_dialogs = [
            w for w in QApplication.topLevelWidgets() if isinstance(w, WorkBuddyLoginDialog) and w.isVisible()
        ]
        assert visible_dialogs == []
        assert pop.isVisible()

        # 切换到 cn -> 关闭 popover 并打开对话框
        pop.regionCombo.setCurrentIndex(pop.regionCombo.findData("cn"))
        qtbot.waitUntil(lambda: home._wb_region() == "cn", timeout=3000)
        qtbot.mouseClick(login_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is not None and home._wb_login_dialog.isVisible(),
            timeout=3000,
        )
        dialog = home._wb_login_dialog
        assert not pop.isVisible()
        qtbot.waitUntil(lambda: bool(dialog._login_id), timeout=3000)
        assert login_spy.count() == 2

        calls = {"after": 0, "catalog": 0, "credits": 0}
        orig_after = home._after_account_or_region_changed
        orig_catalog = home._refresh_catalog
        orig_credits = home._refresh_credits

        def after_wrapper(*a, **k):
            calls["after"] += 1
            return orig_after(*a, **k)

        def catalog_wrapper(*a, **k):
            calls["catalog"] += 1
            return orig_catalog(*a, **k)

        def credits_wrapper(*a, **k):
            calls["credits"] += 1
            return orig_credits(*a, **k)

        home._after_account_or_region_changed = after_wrapper
        home._refresh_catalog = catalog_wrapper
        home._refresh_credits = credits_wrapper

        provider_before = manager.config.workbuddy.provider
        dialog.accountAdded.emit(account)
        qtbot.waitUntil(lambda: manager.config.workbuddy.account_id == account_id, timeout=3000)
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.provider == provider_before
        assert calls["after"] >= 1
        assert calls["catalog"] >= 1
        assert calls["credits"] >= 1
        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == account_id
        assert persisted["workbuddy"]["provider"] == provider_before
        infos = wb.list_accounts(paths.root, "", auto_import=False)
        matched = [i for i in infos if i.account_id == account_id]
        assert len(matched) == 1
        assert matched[0].source == "oauth"
        assert matched[0].nickname == "首页扫码用户"
        qtbot.waitUntil(lambda: "已扫码添加并选中账号" in home.statusLabel.text(), timeout=2000)
        assert "首页扫码用户" in home.statusLabel.text()
        assert "home-access-secret" not in home.statusLabel.text()

        # set_context 关闭对话框
        qtbot.waitUntil(lambda: home._wb_login_dialog is dialog, timeout=1000)
        home.set_context(manager, paths)
        qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=2000)
        assert home._wb_login_dialog is None

        # 重新打开一个对话框，再由 shutdown 关闭
        qtbot.mouseClick(home.creditsCapsuleButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
            timeout=3000,
        )
        pop2 = home._credits_popover
        qtbot.mouseClick(pop2.loginButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is not None and home._wb_login_dialog.isVisible(),
            timeout=3000,
        )
        dialog2 = home._wb_login_dialog
        qtbot.waitUntil(lambda: bool(dialog2._login_id), timeout=3000)
        worker2 = dialog2._poll_worker
        assert worker2 is not None
        home.shutdown()
        qtbot.waitUntil(lambda: not dialog2.isVisible(), timeout=2000)
        assert home._wb_login_dialog is None
        qtbot.waitUntil(lambda: not worker2.is_alive(), timeout=1500)


def test_e2e_oauth_real_core_loopback_login_from_home(
    qtbot, manager, paths, tmp_path, wb_server, monkeypatch
):
    vault_dir = tmp_path / "empty-e2e-vault"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)

    now = time.time()
    state = "e2e-state-77"
    access = "e2e-access-token-secret"
    refresh = "e2e-refresh-token-secret"
    wb_server.oauth_state_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "state": state,
                    "authUrl": f"https://www.codebuddy.cn/login?state={state}",
                },
            },
        }
    ]
    pending = {"kind": "json", "payload": {"code": 11217, "msg": "login ing..."}}
    success = {
        "kind": "json",
        "payload": {
            "code": 0,
            "data": {
                "accessToken": access,
                "refreshToken": refresh,
                "expiresAt": int((now + 3600) * 1000),
                "refreshExpiresAt": int((now + 86400) * 1000),
                "domain": "codebuddy.cn",
                "enterpriseId": "ent-e2e",
            },
        },
    }
    wb_server.oauth_token_actions = [pending, pending, success]
    wb_server.oauth_account_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "account": {
                        "uid": "uid-e2e",
                        "nickname": "端到端用户",
                        "uin": 556677,
                        "enterpriseId": "ent-e2e",
                    }
                },
            },
        }
    ]

    real_http = wb._http_request_raw
    hosts: list[str] = []

    def guarded_http(method, url, headers, body, timeout):
        host = urlsplit(url).hostname or ""
        hosts.append(host)
        assert host in ("127.0.0.1", "localhost"), f"unexpected host: {host}"
        return real_http(method, url, headers, body, timeout)

    monkeypatch.setattr(wb, "_http_request_raw", guarded_http)

    expected_id = hashlib.sha256(("workbuddy\0" + "556677").encode("utf-8")).hexdigest()[:24]

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        qtbot.mouseClick(home.creditsCapsuleButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
            timeout=3000,
        )
        pop = home._credits_popover
        qtbot.mouseClick(pop.loginButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is not None and home._wb_login_dialog.isVisible(),
            timeout=3000,
        )
        dialog = home._wb_login_dialog
        qtbot.waitUntil(
            lambda: dialog.linkEdit.text().startswith("https://www.codebuddy.cn/login?state="),
            timeout=5000,
        )
        qtbot.waitUntil(
            lambda: manager.config.workbuddy.account_id == expected_id and not dialog.isVisible(),
            timeout=15000,
        )
        qtbot.waitUntil(lambda: "已扫码添加并选中账号" in home.statusLabel.text(), timeout=4000)
        assert "端到端用户" in home.statusLabel.text()

        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["provider"] == "workbuddy"
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == expected_id

        records = wb.WorkBuddyAccountStore(paths.root).load()
        assert len(records) == 1
        record = records[0]
        assert record.region == "cn"
        assert record.account_id == expected_id
        assert record.uid == "uid-e2e"
        assert record.nickname == "端到端用户"
        assert record.source == "oauth"
        assert record.vault_path == ""
        assert record.access_token == access
        assert record.refresh_token == refresh
        infos = wb.list_accounts(paths.root, "", auto_import=False)
        assert [(i.account_id, i.source) for i in infos] == [(expected_id, "oauth")]

        def count(method: str, path: str) -> int:
            return len(
                [r for r in wb_server.requests if r["method"] == method and r["path"] == path]
            )

        assert count("POST", wb.OAUTH_AUTH_STATE_PATH) == 1
        assert count("GET", wb.OAUTH_AUTH_TOKEN_PATH) >= 3
        assert count("GET", wb.OAUTH_ACCOUNT_PATH) == 1
        assert count("GET", wb.OAUTH_LEGACY_ACCOUNT_PATH) == 0
        paths_seen = [r["path"] for r in wb_server.requests]
        assert wb.REFRESH_PATH not in paths_seen
        assert not any("checkin" in p.lower() or "sign" in p.lower() for p in paths_seen)
        assert all(h in ("127.0.0.1", "localhost") for h in hosts)
        allowed = {
            wb.OAUTH_AUTH_STATE_PATH,
            wb.OAUTH_AUTH_TOKEN_PATH,
            wb.OAUTH_ACCOUNT_PATH,
            wb.OAUTH_LEGACY_ACCOUNT_PATH,
            "/v3/config",
            wb.MODELS_CATALOG_PATH,
            wb.BILLING_PATH,
        }
        assert set(paths_seen) <= allowed


# ---------------------------------------------------------------------------
# 返工补充：URL 策略 / 陈旧信号 / 空 vault / 跨入口同步 / 导航与关闭
# ---------------------------------------------------------------------------


def test_dialog_http_non_loopback_disabled_and_loopback_allowed(
    qtbot, dialog_factory, fake_oauth, monkeypatch
):
    urls = {
        1: "http://example.com/login?state=nonloopback",
        2: "http://127.0.0.1:43210/login?state=loopback",
    }
    fake_oauth.start_fn = lambda n: _start(f"wbo_url_{n}", urls[n])
    opened: list[QUrl] = []
    fake_qds = SimpleNamespace(openUrl=lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(oauth_dialog_module, "QDesktopServices", fake_qds)
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("sentinel-clipboard")

    non_loopback = dialog_factory()
    non_loopback.show()
    qtbot.waitUntil(lambda: non_loopback.linkEdit.text() == urls[1], timeout=2000)
    assert not non_loopback.copyButton.isEnabled()
    assert not non_loopback.openButton.isEnabled()
    qtbot.mouseClick(non_loopback.copyButton, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(non_loopback.openButton, Qt.MouseButton.LeftButton)
    assert clipboard.text() == "sentinel-clipboard"
    assert opened == []
    non_loopback.shutdown()
    qtbot.waitUntil(lambda: not non_loopback.isVisible(), timeout=1500)

    loopback = dialog_factory()
    loopback.show()
    qtbot.waitUntil(lambda: loopback.linkEdit.text() == urls[2], timeout=2000)
    assert loopback.copyButton.isEnabled()
    assert loopback.openButton.isEnabled()
    qtbot.mouseClick(loopback.copyButton, Qt.MouseButton.LeftButton)
    assert clipboard.text() == urls[2]
    qtbot.mouseClick(loopback.openButton, Qt.MouseButton.LeftButton)
    assert len(opened) == 1
    assert isinstance(opened[0], QUrl)
    assert opened[0].toString() == urls[2]
    assert opened[0].scheme() == "http"
    assert opened[0].host() == "127.0.0.1"
    loopback.shutdown()
    qtbot.waitUntil(lambda: not loopback.isVisible(), timeout=1500)


def test_dialog_start_failure_keeps_clipboard_and_does_not_open(
    qtbot, dialog_factory, fake_oauth, monkeypatch
):
    def fail_start(n):
        raise LLMError("发起 WorkBuddy 扫码登录失败：连接被拒绝。", code="network", retryable=True)

    fake_oauth.start_fn = fail_start
    opened: list[QUrl] = []
    fake_qds = SimpleNamespace(openUrl=lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(oauth_dialog_module, "QDesktopServices", fake_qds)
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("sentinel-clipboard")

    dialog = dialog_factory()
    dialog.show()
    qtbot.waitUntil(lambda: "连接被拒绝" in dialog.statusLabel.text(), timeout=3000)
    assert dialog.linkEdit.text() == ""
    assert not dialog.copyButton.isEnabled()
    assert not dialog.openButton.isEnabled()
    assert dialog.retryButton.isEnabled()

    qtbot.mouseClick(dialog.copyButton, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(dialog.openButton, Qt.MouseButton.LeftButton)
    assert clipboard.text() == "sentinel-clipboard"
    assert opened == []
    dialog.shutdown()


def test_dialog_ignores_senderless_stale_slot_calls(qtbot, dialog_factory, fake_oauth):
    dialog = dialog_factory()
    dialog.show()
    _wait_qr(qtbot, dialog)
    qtbot.waitUntil(
        lambda: bool(dialog._login_id) and dialog._poll_worker is not None,
        timeout=2000,
    )
    account_spy = QSignalSpy(dialog.accountAdded)
    link_before = dialog.linkEdit.text()
    login_before = dialog._login_id
    worker_before = dialog._poll_worker

    # 直接调用（sender=None）模拟已退役 worker 的迟到信号。
    dialog._on_poll_waiting(999)
    dialog._on_poll_transient_error("STALE-TRANSIENT")
    dialog._on_poll_failed("STALE-FAIL")
    dialog._on_poll_completed(_poll_result())
    dialog._on_start_ready(
        _start("stale-login", "https://www.codebuddy.cn/login?state=stale")
    )
    dialog._on_start_error(
        LLMError("STALE-START-ERROR", code="network", retryable=True)
    )
    qtbot.wait(30)

    assert dialog.isVisible()
    assert dialog._login_id == login_before
    assert dialog._poll_worker is worker_before
    assert dialog.linkEdit.text() == link_before
    assert dialog.copyButton.isEnabled()
    assert dialog.openButton.isEnabled()
    assert dialog._success is False
    assert account_spy.count() == 0
    status = dialog.statusLabel.text()
    for marker in ("999", "STALE-TRANSIENT", "STALE-FAIL", "STALE-START-ERROR"):
        assert marker not in status
    dialog.shutdown()


def test_settings_empty_vault_lists_oauth_account_and_saves(
    qtbot, manager, paths, tmp_path, wb_server, message_box_calls
):
    vault_dir = tmp_path / "empty-vault-settings-save"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    manager.config.workbuddy.vault_dir = ""
    manager.save()
    account_id = "acct-empty-vault-save"
    _seed_oauth_account(
        paths.root,
        account_id,
        "空Vault选中用户",
        access="empty-vault-access-secret",
        refresh="empty-vault-refresh-secret",
        uid="uid-empty-vault-save",
    )

    with _open_window(qtbot, manager, paths) as win:
        sv = win.settings_view
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        assert sv.wbVaultDirEdit.text() == ""
        assert "请填写 WorkBuddy vault 目录以读取账号。" not in sv.wbImportStatusLabel.text()
        idx = sv.wbAccountCombo.findData(account_id)
        assert idx >= 0

        sv.wbAccountCombo.setCurrentIndex(idx)
        assert sv.wbAccountCombo.currentData() == account_id
        qtbot.mouseClick(sv.saveButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: sv.saveStatusLabel.text().startswith("已保存并生效 · "),
            timeout=3000,
        )

        assert manager.config.workbuddy.vault_dir == ""
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.account_id == account_id
        assert manager.config.workbuddy.provider == "workbuddy"
        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["vault_dir"] == ""
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == account_id
        assert sv.wbAccountCombo.currentData() == account_id
        assert message_box_calls == []


def test_settings_empty_vault_scan_account_added_saves_without_vault(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth, message_box_calls
):
    vault_dir = tmp_path / "empty-vault-settings-scan"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    manager.config.workbuddy.vault_dir = ""
    manager.save()
    account_id = "acct-empty-vault-scan"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "空Vault扫码用户",
        access="scan-access-secret-9",
        refresh="scan-refresh-secret-9",
        uid="uid-empty-vault-scan",
    )

    with _open_window(qtbot, manager, paths) as win:
        sv = win.settings_view
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        assert sv.wbVaultDirEdit.text() == ""
        saved_events: list = []
        sv.configSaved.connect(lambda cfg: saved_events.append(cfg))

        dialog = _open_settings_login(qtbot, sv)
        worker = dialog._poll_worker
        login_id = dialog._login_id
        assert worker is not None and login_id

        dialog.accountAdded.emit(account)
        qtbot.waitUntil(
            lambda: manager.config.workbuddy.account_id == account_id,
            timeout=3000,
        )
        assert manager.config.workbuddy.vault_dir == ""
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.provider == "workbuddy"
        assert saved_events
        assert saved_events[-1].workbuddy.account_id == account_id
        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["vault_dir"] == ""
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == account_id
        assert sv.wbAccountCombo.currentData() == account_id
        status = sv.wbImportStatusLabel.text()
        assert "空Vault扫码用户" in status
        assert "scan-access-secret-9" not in status
        assert "scan-refresh-secret-9" not in status

        qtbot.mouseClick(sv.saveButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: sv.saveStatusLabel.text().startswith("已保存并生效 · "),
            timeout=3000,
        )
        assert manager.config.workbuddy.vault_dir == ""
        assert manager.config.workbuddy.account_id == account_id
        persisted_after = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted_after["workbuddy"]["vault_dir"] == ""
        assert persisted_after["workbuddy"]["account_id"] == account_id

        sv.shutdown()
        qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=2000)
        assert sv._wb_login_dialog is None
        qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
        assert login_id in fake_oauth.cancel_calls
        assert message_box_calls == []


def test_home_scan_syncs_settings_and_preserves_draft(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth, message_box_calls
):
    vault_dir = tmp_path / "vault-home-sync-draft"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    account_id = "acct-home-sync-draft"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "草稿同步用户",
        access="draft-access-secret",
        refresh="draft-refresh-secret",
        uid="uid-home-sync-draft",
    )
    draft = "http://127.0.0.1:9/draft-keep/v1"

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        sv = win.settings_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)

        # 未保存草稿：切到 global，并改动 LLM Base URL。
        sv.wbRegionCombo.setCurrentIndex(sv.wbRegionCombo.findData("global"))
        assert sv.wbRegionCombo.currentData() == "global"
        sv.llmBaseUrlEdit.setText(draft)
        logged_in = QSignalSpy(home.workbuddyAccountLoggedIn)
        provider_before = manager.config.workbuddy.provider

        dialog = _open_home_login(qtbot, home)
        dialog.accountAdded.emit(account)
        qtbot.waitUntil(
            lambda: manager.config.workbuddy.account_id == account_id
            and sv.wbRegionCombo.currentData() == "cn"
            and sv.wbAccountCombo.currentData() == account_id,
            timeout=3000,
        )
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.provider == provider_before
        assert logged_in.count() == 1
        assert sv.llmBaseUrlEdit.text() == draft
        persisted = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted["workbuddy"]["region"] == "cn"
        assert persisted["workbuddy"]["account_id"] == account_id
        assert persisted["workbuddy"]["provider"] == provider_before
        qtbot.waitUntil(
            lambda: "已扫码添加并选中账号" in home.statusLabel.text(),
            timeout=2000,
        )

        # 切页不覆盖草稿，并关闭 Home 的活动对话框。
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        qtbot.waitUntil(
            lambda: not dialog.isVisible() and home._wb_login_dialog is None,
            timeout=3000,
        )
        assert sv.llmBaseUrlEdit.text() == draft
        assert sv.wbRegionCombo.currentData() == "cn"
        assert sv.wbAccountCombo.currentData() == account_id

        qtbot.mouseClick(sv.saveButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: sv.saveStatusLabel.text().startswith("已保存并生效 · "),
            timeout=3000,
        )
        assert manager.config.workbuddy.region == "cn"
        assert manager.config.workbuddy.account_id == account_id
        assert manager.config.workbuddy.provider == provider_before
        assert manager.config.llm.base_url == draft
        persisted_after = json.loads(paths.config_file.read_text(encoding="utf-8"))
        assert persisted_after["workbuddy"]["region"] == "cn"
        assert persisted_after["workbuddy"]["account_id"] == account_id
        assert persisted_after["llm"]["base_url"] == draft
        assert message_box_calls == []


def test_home_scan_save_failure_does_not_sync_settings(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth, monkeypatch
):
    vault_dir = tmp_path / "vault-home-save-failure"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    account_id = "acct-home-save-failure"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "保存失败用户",
        access="failure-access-secret",
        refresh="failure-refresh-secret",
        uid="uid-home-save-failure",
    )
    draft = "http://127.0.0.1:9/draft-failure-keep/v1"

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        sv = win.settings_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)

        sv.wbRegionCombo.setCurrentIndex(sv.wbRegionCombo.findData("global"))
        assert sv.wbRegionCombo.currentData() == "global"
        sv.llmBaseUrlEdit.setText(draft)

        dialog = _open_home_login(qtbot, home)
        before_text = paths.config_file.read_text(encoding="utf-8")
        before_doc = json.loads(before_text)
        assert before_doc["workbuddy"]["account_id"] == ""

        fail = {"on": True}
        real_save = manager.save

        def failing_save(config=None):
            if fail["on"]:
                raise RuntimeError("模拟磁盘已满")
            return real_save(config)

        monkeypatch.setattr(manager, "save", failing_save)
        try:
            logged_in = QSignalSpy(home.workbuddyAccountLoggedIn)
            dialog.accountAdded.emit(account)
            qtbot.waitUntil(
                lambda: "保存配置失败" in home.statusLabel.text(),
                timeout=3000,
            )
            qtbot.wait(30)

            assert logged_in.count() == 0
            assert sv.wbRegionCombo.currentData() == "global"
            assert sv.wbAccountCombo.currentData() in ("", None)
            assert sv.llmBaseUrlEdit.text() == draft
            assert paths.config_file.read_text(encoding="utf-8") == before_text
            raw_after = json.loads(paths.config_file.read_text(encoding="utf-8"))
            assert raw_after["workbuddy"]["account_id"] == ""
        finally:
            fail["on"] = False


def test_navigation_about_and_class_mode_close_active_login_dialogs(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "vault-navigation-close"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        sv = win.settings_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)

        # Home 对话框 → show_settings
        d1 = _open_home_login(qtbot, home)
        w1 = d1._poll_worker
        id1 = d1._login_id
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is None and not d1.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not w1.is_alive(), timeout=1500)
        assert id1 in fake_oauth.cancel_calls

        # Settings 对话框 → show_home
        fake_oauth.cancel_event.clear()
        d2 = _open_settings_login(qtbot, sv)
        w2 = d2._poll_worker
        id2 = d2._login_id
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        qtbot.waitUntil(
            lambda: sv._wb_login_dialog is None and not d2.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not w2.is_alive(), timeout=1500)
        assert id2 in fake_oauth.cancel_calls

        # Home 对话框 → show_about
        fake_oauth.cancel_event.clear()
        d3 = _open_home_login(qtbot, home)
        w3 = d3._poll_worker
        id3 = d3._login_id
        win.show_about()
        qtbot.waitUntil(
            lambda: win.stack.currentIndex() == 2 and win.about_view.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is None and not d3.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not w3.is_alive(), timeout=1500)
        assert id3 in fake_oauth.cancel_calls

        # Home 对话框 → enter_class_mode
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        fake_oauth.cancel_event.clear()
        d4 = _open_home_login(qtbot, home)
        w4 = d4._poll_worker
        id4 = d4._login_id
        win.enter_class_mode(full_screen=False)
        assert win.is_class_mode() is True
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is None and not d4.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not w4.is_alive(), timeout=1500)
        assert id4 in fake_oauth.cancel_calls
        win.exit_class_mode()


def test_dual_login_entries_keep_single_active_dialog_and_drop_late_signals(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "vault-dual-entry"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    account_id = "acct-dual-entry"
    account = _seed_oauth_account(
        paths.root,
        account_id,
        "双入口用户",
        access="dual-access-secret",
        refresh="dual-refresh-secret",
        uid="uid-dual-entry",
    )

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        sv = win.settings_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        before_text = paths.config_file.read_text(encoding="utf-8")
        before_doc = json.loads(before_text)
        assert before_doc["workbuddy"]["account_id"] == ""
        logged_in = QSignalSpy(home.workbuddyAccountLoggedIn)

        # 先开 Home 对话框，再触发 Settings 入口：只保留 Settings 对话框。
        home._open_wb_login_dialog()
        home_dialog = _wait_login_dialog(qtbot, home)
        home_worker = home_dialog._poll_worker
        home_id = home_dialog._login_id

        sv._on_wb_login()
        settings_dialog = _wait_login_dialog(qtbot, sv)
        settings_worker = settings_dialog._poll_worker
        settings_id = settings_dialog._login_id
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is None and not home_dialog.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not home_worker.is_alive(), timeout=1500)
        assert home_id in fake_oauth.cancel_calls
        assert _visible_login_dialogs() == [settings_dialog]

        # 已关闭 Home 对话框的迟到 accountAdded 不得改配置或发通知。
        home_dialog.accountAdded.emit(account)
        qtbot.wait(30)
        assert paths.config_file.read_text(encoding="utf-8") == before_text
        assert manager.config.workbuddy.account_id == ""
        assert logged_in.count() == 0
        assert settings_dialog.isVisible()

        # 反向：Settings 对话框活动时触发 Home 入口，只保留 Home 对话框。
        fake_oauth.cancel_event.clear()
        home._on_popover_login_requested()
        new_home_dialog = _wait_login_dialog(qtbot, home)
        new_home_worker = new_home_dialog._poll_worker
        new_home_id = new_home_dialog._login_id
        qtbot.waitUntil(
            lambda: sv._wb_login_dialog is None and not settings_dialog.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not settings_worker.is_alive(), timeout=1500)
        assert settings_id in fake_oauth.cancel_calls
        assert _visible_login_dialogs() == [new_home_dialog]

        settings_dialog.accountAdded.emit(account)
        qtbot.wait(30)
        assert paths.config_file.read_text(encoding="utf-8") == before_text
        assert manager.config.workbuddy.account_id == ""
        assert logged_in.count() == 0
        assert new_home_dialog.isVisible()

        home.close_wb_login_dialog()
        qtbot.waitUntil(lambda: not new_home_dialog.isVisible(), timeout=3000)
        qtbot.waitUntil(lambda: not new_home_worker.is_alive(), timeout=1500)
        assert new_home_id in fake_oauth.cancel_calls


def test_window_close_stops_active_login_dialog(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "vault-window-close"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        dialog = _open_home_login(qtbot, home)
        worker = dialog._poll_worker
        login_id = dialog._login_id
        assert worker is not None and login_id

        win.close()
        qtbot.waitUntil(
            lambda: home._wb_login_dialog is None and not dialog.isVisible(),
            timeout=3000,
        )
        qtbot.waitUntil(lambda: not worker.is_alive(), timeout=1500)
        assert login_id in fake_oauth.cancel_calls
        assert _visible_login_dialogs() == []


def test_credits_popover_empty_state_mentions_scan_login_and_keeps_old_buttons(
    qtbot, manager, paths, tmp_path, wb_server
):
    vault_dir = tmp_path / "vault-popover-empty"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)
    assert wb.list_accounts(paths.root, "", auto_import=False) == []

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        win.show_home()
        qtbot.waitUntil(lambda: home.isVisible(), timeout=3000)
        qtbot.mouseClick(home.creditsCapsuleButton, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
            timeout=3000,
        )
        pop = home._credits_popover
        qtbot.waitUntil(
            lambda: "扫码登录" in pop.guideLabel.text()
            and "OpenAI 兼容回退" in pop.guideLabel.text(),
            timeout=3000,
        )
        guide = pop.guideLabel.text()
        assert "未找到 WorkBuddy 账号" in guide
        assert pop.guideLabel.isVisible()
        assert pop.loginButton.isVisible()
        assert pop.goSettingsButton.isVisible()
        assert pop.loginButton.text() == "扫码登录"
        assert pop.findChild(QPushButton, "creditsLoginButton") is pop.loginButton
        assert pop.findChild(QPushButton, "creditsRefreshButton") is pop.refreshButton
        assert pop.findChild(QPushButton, "creditsManageButton") is pop.manageButton
        assert pop.findChild(QPushButton, "creditsGoSettingsButton") is pop.goSettingsButton


def test_login_dialog_uses_wb_qss_after_theme_applied(
    qtbot, manager, paths, tmp_path, wb_server, fake_oauth
):
    vault_dir = tmp_path / "vault-dialog-qss"
    vault_dir.mkdir()
    _configure(manager, paths, provider="workbuddy", region="cn", vault_dir=vault_dir)

    with _open_window(qtbot, manager, paths) as win:
        sv = win.settings_view
        win.show_settings()
        qtbot.waitUntil(lambda: sv.isVisible(), timeout=3000)
        dialog = _open_settings_login(qtbot, sv)
        assert dialog.objectName() == "wbLoginDialog"
        win.apply_theme()
        assert "wbLoginDialog" in win.styleSheet()
        assert dialog.isVisible()
