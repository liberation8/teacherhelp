from __future__ import annotations

import io
import math
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.workers import WorkBuddyOAuthPollWorker, WorkBuddyOAuthStartWorker

QR_LABEL_SIZE = 280
DEFAULT_POLL_INTERVAL = 2.0
SUCCESS_CLOSE_DELAY_MS = 800
COPY_HINT_SECONDS = 2.5

_GUIDE_TEXT = (
    "用手机微信/QQ 扫码打开登录页并完成授权，或点击「在浏览器打开」在电脑上扫码；"
    "本应用会自动检测登录结果。"
)
_RISK_TEXT = (
    "WorkBuddy 为非官方接入，上游收紧可能导致不可用或账号封禁，仅供个人学习。"
)


def _error_text(error: Any, default: str = "操作失败") -> str:
    message = getattr(error, "message", None)
    if isinstance(message, str) and message.strip():
        return message.strip()
    try:
        text = str(error or "").strip()
    except Exception:
        text = ""
    return text or default


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_http_url(url: str) -> bool:
    value = str(url or "").strip()
    if not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").strip().lower()
        if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
            return False
        _ = parsed.port
    except ValueError:
        return False
    if scheme not in ("http", "https") or not host:
        return False
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        return False
    return True


def _account_display_name(account: Any, fallback_name: str = "", fallback_id: str = "") -> str:
    if account is not None:
        for attr in ("nickname", "display_name", "uid"):
            value = getattr(account, attr, "")
            if value:
                return str(value)
        label = getattr(account, "label", "")
        if callable(label):
            try:
                label = label()
            except Exception:
                label = ""
        if isinstance(label, str) and label.strip():
            return label.strip()
        account_id = str(getattr(account, "account_id", "") or "").strip()
        if account_id:
            return account_id
    name = str(fallback_name or "").strip()
    if name:
        return name
    aid = str(fallback_id or "").strip()
    return aid or "WorkBuddy 账号"


def _best_effort_cancel(login_id: str) -> None:
    if not login_id:
        return
    try:
        from app.core import workbuddy

        cancel = getattr(workbuddy, "oauth_cancel", None)
        if callable(cancel):
            cancel(login_id)
    except Exception:
        pass


def _worker_alive(worker: Any) -> bool:
    try:
        return bool(worker.is_alive())
    except Exception:
        return False


class WorkBuddyLoginDialog(QDialog):
    """QR-code login dialog for WorkBuddy (CN region)."""

    accountAdded = Signal(object)

    def __init__(
        self,
        storage_root: str | Path,
        parent: QWidget | None = None,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("wbLoginDialog")
        self.setWindowTitle("扫码登录 WorkBuddy")
        self.setModal(False)
        self.resize(560, 640)
        self.setMinimumWidth(520)

        self._storage_root = Path(storage_root)
        try:
            self._poll_interval = max(0.05, float(poll_interval))
        except (TypeError, ValueError):
            self._poll_interval = DEFAULT_POLL_INTERVAL

        self._start_worker: WorkBuddyOAuthStartWorker | None = None
        self._poll_worker: WorkBuddyOAuthPollWorker | None = None
        self._retired_workers: list[Any] = []
        self._login_id = ""
        self._auth_url = ""
        self._expires_at_ms = 0
        self._session_started_at = 0.0
        self._waiting = False
        self._transient_message = ""
        self._success = False
        self._shutdown = False
        self._account: Any = None
        self._copy_hint_until = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timer_tick)

        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        title = QLabel("扫码登录 WorkBuddy", self)
        title.setObjectName("wbLoginTitleLabel")
        root.addWidget(title)

        guide = QLabel(_GUIDE_TEXT, self)
        guide.setObjectName("wbLoginGuideLabel")
        guide.setWordWrap(True)
        root.addWidget(guide)

        self.qrLabel = QLabel("正在获取登录二维码…", self)
        self.qrLabel.setObjectName("wbLoginQrLabel")
        self.qrLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qrLabel.setFixedSize(QR_LABEL_SIZE, QR_LABEL_SIZE)
        self.qrLabel.setWordWrap(True)
        root.addWidget(self.qrLabel, 0, Qt.AlignmentFlag.AlignHCenter)

        self.linkEdit = QLineEdit(self)
        self.linkEdit.setObjectName("wbLoginLinkEdit")
        self.linkEdit.setReadOnly(True)
        self.linkEdit.setPlaceholderText("登录链接将在此显示")
        self.linkEdit.setMinimumHeight(40)
        self.linkEdit.setCursorPosition(0)
        root.addWidget(self.linkEdit)

        link_row = QHBoxLayout()
        link_row.setSpacing(8)
        self.copyButton = self._make_button("复制链接", "wbLoginCopyButton")
        self.copyButton.clicked.connect(self._on_copy_clicked)
        link_row.addWidget(self.copyButton, 1)
        self.openButton = self._make_button("在浏览器打开", "wbLoginOpenButton")
        self.openButton.clicked.connect(self._on_open_clicked)
        link_row.addWidget(self.openButton, 1)
        root.addLayout(link_row)

        self.statusLabel = QLabel("准备开始扫码登录…", self)
        self.statusLabel.setObjectName("wbLoginStatusLabel")
        self.statusLabel.setWordWrap(True)
        self.statusLabel.setMinimumHeight(48)
        self.statusLabel.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        root.addWidget(self.statusLabel)

        risk = QLabel(_RISK_TEXT, self)
        risk.setObjectName("wbLoginRiskLabel")
        risk.setWordWrap(True)
        root.addWidget(risk)

        root.addStretch(1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.retryButton = self._make_button("重新生成二维码", "wbLoginRetryButton")
        self.retryButton.clicked.connect(self._start_login)
        footer.addWidget(self.retryButton, 0)
        self.cancelButton = self._make_button("取消", "wbLoginCancelButton")
        self.cancelButton.clicked.connect(self._on_cancel_clicked)
        footer.addWidget(self.cancelButton, 0)
        root.addLayout(footer)

        self._reset_controls()
        self.retryButton.setEnabled(False)
        self.cancelButton.setEnabled(True)

    def _make_button(self, text: str, object_name: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumHeight(44)
        button.setAutoDefault(False)
        return button

    def _reset_controls(self) -> None:
        self.copyButton.setEnabled(False)
        self.openButton.setEnabled(False)
        self.retryButton.setEnabled(False)
        self.cancelButton.setEnabled(True)
        self.qrLabel.setEnabled(True)

    # ------------------------------------------------------------- lifecycle
    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if self._shutdown or self._success:
            return
        if self._start_worker is None and self._poll_worker is None:
            self._start_login()

    def reject(self) -> None:
        self._cancel_active(cancel_remote=not self._success)
        super().reject()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._cancel_active(cancel_remote=not self._success)
        try:
            super().closeEvent(event)
        except Exception:
            try:
                event.accept()
            except Exception:
                pass

    def shutdown(self) -> None:
        """Stop polling, cancel the pending login session and close the dialog."""
        self._shutdown = True
        self._cancel_active(cancel_remote=not self._success)
        try:
            if self.isVisible():
                self.close()
        except Exception:
            pass
        self._prune_retired_workers()
        self._retired_workers.clear()

    def _is_current_worker(self, expected: Any) -> bool:
        if expected is None:
            return False
        try:
            sender = self.sender()
        except Exception:
            return False
        return sender is expected

    def _prune_retired_workers(self) -> None:
        self._retired_workers = [
            worker for worker in self._retired_workers if _worker_alive(worker)
        ]

    def _cancel_active(self, *, cancel_remote: bool = True) -> None:
        self._timer.stop()
        start_worker = self._start_worker
        poll_worker = self._poll_worker
        self._start_worker = None
        self._poll_worker = None
        login_id = self._login_id
        self._login_id = ""
        self._waiting = False
        self._transient_message = ""
        self._session_started_at = 0.0
        for worker in (start_worker, poll_worker):
            if worker is None:
                continue
            try:
                worker.cancel()
            except Exception:
                pass
        if cancel_remote and login_id:
            _best_effort_cancel(login_id)
        for worker in (start_worker, poll_worker):
            if worker is None:
                continue
            try:
                worker.join(0.25)
            except Exception:
                pass
            if _worker_alive(worker):
                self._retired_workers.append(worker)

    def _on_cancel_clicked(self) -> None:
        self.reject()

    # --------------------------------------------------------------- login
    def _start_login(self) -> None:
        if self._shutdown:
            return
        self._cancel_active(cancel_remote=True)
        self._prune_retired_workers()
        self._success = False
        self._account = None
        self._auth_url = ""
        self._expires_at_ms = 0
        self._waiting = False
        self._transient_message = ""
        self._session_started_at = 0.0
        self._copy_hint_until = 0.0
        self._reset_controls()
        self.linkEdit.clear()
        self._set_qr_placeholder("正在获取登录二维码…")
        self.statusLabel.setText("正在获取登录二维码…")

        worker = WorkBuddyOAuthStartWorker(timeout=30.0)
        worker.started_ready.connect(
            self._on_start_ready, Qt.ConnectionType.QueuedConnection
        )
        worker.error_ready.connect(
            self._on_start_error, Qt.ConnectionType.QueuedConnection
        )
        self._start_worker = worker
        try:
            worker.start()
        except Exception as exc:
            self._start_worker = None
            self._show_start_failure(f"启动扫码登录失败：{_error_text(exc)}")

    def _on_start_ready(self, start: Any) -> None:
        if not self._is_current_worker(self._start_worker):
            return
        self._start_worker = None
        auth_url = str(getattr(start, "auth_url", "") or "").strip()
        login_id = str(getattr(start, "login_id", "") or "").strip()
        if not auth_url or not login_id:
            self._show_start_failure("登录服务未返回有效二维码链接，请重试。")
            return
        try:
            expires_at_ms = int(getattr(start, "expires_at_ms", 0) or 0)
        except (TypeError, ValueError):
            expires_at_ms = 0
        self._login_id = login_id
        self._auth_url = auth_url
        self._expires_at_ms = expires_at_ms
        self.linkEdit.setText(auth_url)
        self.linkEdit.setCursorPosition(0)
        url_ok = _is_http_url(auth_url)
        self.copyButton.setEnabled(url_ok)
        self.openButton.setEnabled(url_ok)
        self.retryButton.setEnabled(False)
        self.cancelButton.setEnabled(True)
        self.qrLabel.setEnabled(True)
        self._render_qr(auth_url)

        self._session_started_at = time.monotonic()
        self._waiting = True
        self._transient_message = ""
        self._copy_hint_until = 0.0
        self._update_waiting_status(0)
        self._timer.start()

        worker = WorkBuddyOAuthPollWorker(
            self._storage_root,
            login_id,
            expires_at_ms,
            poll_interval=self._poll_interval,
        )
        worker.completed.connect(
            self._on_poll_completed, Qt.ConnectionType.QueuedConnection
        )
        worker.waiting.connect(
            self._on_poll_waiting, Qt.ConnectionType.QueuedConnection
        )
        worker.transient_error.connect(
            self._on_poll_transient_error, Qt.ConnectionType.QueuedConnection
        )
        worker.failed.connect(
            self._on_poll_failed, Qt.ConnectionType.QueuedConnection
        )
        self._poll_worker = worker
        try:
            worker.start()
        except Exception as exc:
            self._poll_worker = None
            self._show_poll_failure(f"启动登录轮询失败：{_error_text(exc)}")

    def _show_start_failure(self, message: str) -> None:
        self._timer.stop()
        self._success = False
        self._waiting = False
        self._transient_message = ""
        self._session_started_at = 0.0
        self._copy_hint_until = 0.0
        self._login_id = ""
        self._auth_url = ""
        self.linkEdit.clear()
        self._set_qr_placeholder("二维码获取失败，请点击「重新生成二维码」")
        self.copyButton.setEnabled(False)
        self.openButton.setEnabled(False)
        self.retryButton.setEnabled(True)
        self.cancelButton.setEnabled(True)
        self.qrLabel.setEnabled(True)
        self.statusLabel.setText(str(message or "获取登录二维码失败，请重试。"))

    def _on_start_error(self, error: Any) -> None:
        if not self._is_current_worker(self._start_worker):
            return
        self._start_worker = None
        self._show_start_failure(_error_text(error, "获取登录二维码失败，请重试。"))

    def _show_poll_failure(self, message: str) -> None:
        self._timer.stop()
        self._waiting = False
        self._transient_message = ""
        self._session_started_at = 0.0
        self._copy_hint_until = 0.0
        self._login_id = ""
        self._auth_url = ""
        self.linkEdit.clear()
        self._set_qr_placeholder("二维码已失效，请点击「重新生成二维码」")
        self.copyButton.setEnabled(False)
        self.openButton.setEnabled(False)
        self.retryButton.setEnabled(True)
        self.cancelButton.setEnabled(True)
        self.qrLabel.setEnabled(True)
        self.statusLabel.setText(str(message or "登录失败，请重新生成二维码。"))

    def _on_poll_waiting(self, elapsed: Any = 0) -> None:
        if not self._is_current_worker(self._poll_worker):
            return
        if self._success:
            return
        self._waiting = True
        self._transient_message = ""
        self._update_waiting_status(elapsed)

    def _on_poll_transient_error(self, message: str) -> None:
        if not self._is_current_worker(self._poll_worker):
            return
        if self._success:
            return
        self._waiting = True
        self._transient_message = str(message or "网络异常")
        self._copy_hint_until = 0.0
        self._update_waiting_status()

    def _on_poll_failed(self, message: str) -> None:
        if not self._is_current_worker(self._poll_worker):
            return
        if self._success:
            return
        worker = self._poll_worker
        self._poll_worker = None
        if worker is not None:
            try:
                worker.cancel()
                worker.join(0.25)
            except Exception:
                pass
            if _worker_alive(worker):
                self._retired_workers.append(worker)
        self._show_poll_failure(str(message or "登录失败，请重新生成二维码。"))

    def _on_poll_completed(self, result: Any) -> None:
        if not self._is_current_worker(self._poll_worker):
            return
        if self._success:
            return
        self._timer.stop()
        self._waiting = False
        self._transient_message = ""
        self._session_started_at = 0.0
        self._copy_hint_until = 0.0
        self._success = True
        worker = self._poll_worker
        self._poll_worker = None
        self._start_worker = None
        self._login_id = ""
        if worker is not None:
            try:
                worker.join(0.2)
            except Exception:
                pass
            if _worker_alive(worker):
                self._retired_workers.append(worker)

        account = getattr(result, "account", None)
        self._account = account
        fallback_name = str(getattr(result, "account_name", "") or "")
        fallback_id = str(getattr(result, "account_id", "") or "")
        name = _account_display_name(account, fallback_name, fallback_id)
        self.statusLabel.setText(f"登录成功，已添加并选中账号「{name}」")
        self.copyButton.setEnabled(False)
        self.openButton.setEnabled(False)
        self.retryButton.setEnabled(False)
        self.cancelButton.setEnabled(False)
        self.qrLabel.setEnabled(False)
        self.accountAdded.emit(account)
        QTimer.singleShot(SUCCESS_CLOSE_DELAY_MS, self._finish_after_success)

    def _finish_after_success(self) -> None:
        if not self._success or self._shutdown:
            return
        try:
            if self.isVisible():
                self.accept()
        except Exception:
            pass

    # -------------------------------------------------------------- status
    def _session_elapsed(self, fallback: Any = None) -> int:
        if self._session_started_at:
            return max(0, int(time.monotonic() - self._session_started_at))
        try:
            return max(0, int(float(fallback or 0)))
        except (TypeError, ValueError):
            return 0

    def _expiry_text(self) -> str:
        if self._expires_at_ms <= 0:
            return ""
        remaining_ms = float(self._expires_at_ms) - time.time() * 1000.0
        if remaining_ms <= 0:
            return "二维码即将过期"
        minutes = max(1, int(math.ceil(remaining_ms / 60000.0)))
        return f"二维码约 {minutes} 分钟后过期"

    def _update_waiting_status(self, elapsed: Any = None) -> None:
        if time.monotonic() < self._copy_hint_until:
            return
        seconds = self._session_elapsed(elapsed)
        if self._transient_message:
            text = (
                f"网络异常，正在重试…（{self._transient_message}）"
                f"· 已等待 {seconds} 秒"
            )
        else:
            text = f"请在手机或浏览器中完成登录…已等待 {seconds} 秒"
            expiry = self._expiry_text()
            if expiry:
                text += f" · {expiry}"
        self.statusLabel.setText(text)

    def _on_timer_tick(self) -> None:
        if self._success or not self._waiting:
            return
        self._update_waiting_status()

    # ----------------------------------------------------------- QR / link
    def _set_qr_placeholder(self, text: str) -> None:
        try:
            self.qrLabel.setPixmap(QPixmap())
            self.qrLabel.setText(text)
        except Exception:
            pass

    def _render_qr(self, url: str) -> None:
        try:
            import segno
        except ImportError:
            self._set_qr_placeholder("未安装二维码组件，请使用下方链接或「在浏览器打开」")
            return
        try:
            qr = segno.make(url, error="m")
            cols, rows = qr.symbol_size(scale=1, border=2)
            modules = max(int(cols), int(rows), 1)
            scale = 6
            if modules * scale < 240:
                scale = max(6, 264 // modules)
            elif modules * scale > 276:
                scale = max(2, 268 // modules)
            buffer = io.BytesIO()
            qr.save(buffer, kind="png", scale=scale, border=2)
            pixmap = QPixmap()
            if not pixmap.loadFromData(buffer.getvalue(), "PNG") or pixmap.isNull():
                raise ValueError("二维码图像加载失败")
            self.qrLabel.setPixmap(pixmap)
            self.qrLabel.setText("")
        except Exception:
            self._set_qr_placeholder("二维码生成失败，请使用下方链接或「在浏览器打开」")

    def _on_copy_clicked(self) -> None:
        if not _is_http_url(self._auth_url):
            return
        try:
            clipboard = QGuiApplication.clipboard()
            if clipboard is None:
                raise RuntimeError("剪贴板不可用")
            clipboard.setText(self._auth_url)
            self._copy_hint_until = time.monotonic() + COPY_HINT_SECONDS
            self.statusLabel.setText("已复制登录链接")
        except Exception as exc:
            self.statusLabel.setText(f"复制失败：{_error_text(exc)}")

    def _on_open_clicked(self) -> None:
        if not _is_http_url(self._auth_url):
            return
        try:
            opened = QDesktopServices.openUrl(QUrl(self._auth_url))
            if not opened:
                self.statusLabel.setText("无法调用系统浏览器，请手动复制链接打开。")
        except Exception as exc:
            self.statusLabel.setText(f"无法打开浏览器：{_error_text(exc)}")
