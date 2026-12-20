from __future__ import annotations

from typing import Callable
from urllib.parse import urlparse

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScroller,
    QSizePolicy,
    QTextBrowser,
    QWidget,
)


class MessageBar(QFrame):
    """A compact inline banner with an optional action button.

    The banner is hidden until a message is set; it never blocks the UI.
    """

    action_requested = Signal(str)

    def __init__(
        self,
        object_name: str,
        label_object_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        self._label = QLabel("", self)
        self._label.setObjectName(label_object_name)
        self._label.setWordWrap(True)
        self._label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._label, 1)
        self._buttons: dict[str, QPushButton] = {}
        self._layout = layout
        self.setVisible(False)

    def set_message(self, text: str) -> None:
        self._label.setText(text)
        self.setVisible(bool(text))

    def message_text(self) -> str:
        return self._label.text()

    def add_button(self, key: str, text: str, object_name: str = "") -> QPushButton:
        button = QPushButton(text, self)
        if object_name:
            button.setObjectName(object_name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda checked=False, k=key: self.action_requested.emit(k))
        self._layout.addWidget(button, 0)
        self._buttons[key] = button
        return button

    def button(self, key: str) -> QPushButton | None:
        return self._buttons.get(key)

    def set_button_visible(self, key: str, visible: bool) -> None:
        button = self._buttons.get(key)
        if button is not None:
            button.setVisible(visible)

    def clear_message(self) -> None:
        self._label.setText("")
        self.setVisible(False)


def enable_touch_scroll(browser: QTextBrowser) -> None:
    """Enable kinetic touch scrolling without changing mouse selection behaviour."""
    try:
        QScroller.grabGesture(
            browser.viewport(), QScroller.ScrollerGestureType.TouchGesture
        )
        QScroller.grabGesture(
            browser.viewport(), QScroller.ScrollerGestureType.LeftMouseButtonGesture
        )
    except Exception:
        # Scrolling gestures are an enhancement and never required for startup.
        pass


def configure_external_browser(browser: QTextBrowser) -> None:
    """Configure a read-only browser that opens links only through the system browser."""
    browser.setReadOnly(True)
    browser.setOpenLinks(False)
    browser.setOpenExternalLinks(False)
    browser.setAcceptDrops(False)
    browser.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextBrowserInteraction
        | Qt.TextInteractionFlag.TextSelectableByMouse
        | Qt.TextInteractionFlag.LinksAccessibleByMouse
        | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    )
    enable_touch_scroll(browser)


def short_url(url: str, limit: int = 72) -> str:
    try:
        parsed = urlparse(url)
        host = parsed.netloc
        path = parsed.path or ""
        query = ("?" + parsed.query) if parsed.query else ""
        display = f"{host}{path}{query}" if host else url
    except Exception:
        display = url
    if len(display) > limit:
        return display[: max(1, limit - 1)] + "…"
    return display


def set_text_selectable(label: QLabel) -> None:
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
        | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    label.setCursor(Qt.CursorShape.IBeamCursor)
