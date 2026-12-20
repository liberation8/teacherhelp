from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.core.config import ConfigManager
from app.core.logging_setup import setup_logging
from app.core.paths import StoragePaths, app_dir as core_app_dir
from app.ui.about_view import AboutView
from app.ui.home_view import HomeView
from app.ui.settings_view import SettingsView
from app.ui.theme import generate_qss


class MainWindow(QMainWindow):
    def __init__(
        self,
        manager: ConfigManager,
        paths: StoragePaths,
        app_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.paths = paths
        self.app_dir = Path(app_dir) if app_dir is not None else core_app_dir()
        self.version = str(__version__)

        self._class_mode = False
        self._page_index = 0
        self._normal_geometry: Any = None

        self.setWindowTitle("老师授课 AI 助手")
        self.resize(1440, 900)
        self.setMinimumSize(1024, 720)

        central = QWidget(self)
        central.setObjectName("mainCentral")
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        self.topNav = QFrame(central)
        self.topNav.setObjectName("topNav")
        nav_layout = QHBoxLayout(self.topNav)
        nav_layout.setContentsMargins(14, 4, 14, 4)
        nav_layout.setSpacing(8)
        self.topNavTitle = QLabel("老师授课 AI 助手", self.topNav)
        self.topNavTitle.setObjectName("topNavTitle")
        nav_layout.addWidget(self.topNavTitle, 0)
        version_label = QLabel(f"v{self.version}", self.topNav)
        version_label.setObjectName("topNavVersion")
        nav_layout.addWidget(version_label, 0)
        nav_layout.addStretch(1)

        self.navSettingsButton = self._nav_button("navSettingsButton", "设置")
        self.navAboutButton = self._nav_button("navAboutButton", "关于与诊断")
        self.navClassModeButton = self._nav_button("navClassModeButton", "上课模式")
        self.navSettingsButton.clicked.connect(self.show_settings)
        self.navAboutButton.clicked.connect(self.show_about)
        self.navClassModeButton.clicked.connect(self.toggle_class_mode)
        nav_layout.addWidget(self.navSettingsButton, 0)
        nav_layout.addWidget(self.navAboutButton, 0)
        nav_layout.addWidget(self.navClassModeButton, 0)
        central_layout.addWidget(self.topNav, 0)

        self.stack = QStackedWidget(central)
        self.stack.setObjectName("mainStack")
        self.home_view = HomeView(manager, paths, self.stack)
        self.settings_view = SettingsView(manager, paths, self.app_dir, self.stack)
        self.about_view = AboutView(manager, paths, self.app_dir, self.version, self.stack)
        self.stack.addWidget(self.home_view)
        self.stack.addWidget(self.settings_view)
        self.stack.addWidget(self.about_view)
        central_layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.home_view.settingsRequested.connect(self.show_settings)
        self.home_view.classModeToggleRequested.connect(self.toggle_class_mode)
        self.settings_view.backRequested.connect(self.show_home)
        self.settings_view.configSaved.connect(self._on_config_saved)
        self.settings_view.storageChanged.connect(self._on_storage_changed)
        self.home_view.workbuddyAccountLoggedIn.connect(
            self.settings_view.sync_workbuddy_account
        )
        self.home_view.loginDialogOpened.connect(
            self.settings_view.close_wb_login_dialog
        )
        self.settings_view.loginDialogOpened.connect(
            self.home_view.close_wb_login_dialog
        )
        self.about_view.backRequested.connect(self.show_home)

        self._f11 = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        self._f11.setContext(Qt.ShortcutContext.WindowShortcut)
        self._f11.activated.connect(self.toggle_class_mode)
        self._esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc.setContext(Qt.ShortcutContext.WindowShortcut)
        self._esc.activated.connect(self._on_escape)

        self._set_page(0)
        self.apply_theme()

    def _nav_button(self, object_name: str, text: str) -> QPushButton:
        button = QPushButton(text, self.topNav)
        button.setObjectName(object_name)
        button.setProperty("nav", True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        return button

    # ------------------------------------------------------------- helpers
    def _close_active_login_dialogs(self) -> None:
        for view in (self.home_view, self.settings_view):
            closer = getattr(view, "close_wb_login_dialog", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass

    def _set_page(self, index: int) -> None:
        self._close_active_login_dialogs()
        self._page_index = int(index)
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
        self.topNav.setVisible(index == 0 and not self._class_mode)

    def is_class_mode(self) -> bool:
        return self._class_mode

    def apply_theme(self) -> None:
        scale = float(self.manager.config.ui.font_scale)
        mode = "class" if self._class_mode else "normal"
        qss = generate_qss(mode, scale)
        self.setStyleSheet(qss)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(qss)
        self.home_view.apply_theme(self._class_mode, scale)

    # ---------------------------------------------------------- navigation
    def show_home(self) -> None:
        self._set_page(0)
        if not self._class_mode:
            self.home_view.questionEdit.setFocus()

    def show_settings(self) -> None:
        if self._class_mode:
            self.exit_class_mode()
        self.settings_view.refresh_paths()
        self._set_page(1)

    def show_about(self) -> None:
        if self._class_mode:
            self.exit_class_mode()
        self.about_view.refresh_info()
        self._set_page(2)

    # --------------------------------------------------------- class mode
    def enter_class_mode(self, full_screen: bool = True) -> None:
        if not self._class_mode:
            self._normal_geometry = self.saveGeometry()
            self._class_mode = True
        self._set_page(0)
        self.topNav.setVisible(False)
        self.apply_theme()
        if full_screen:
            self.showFullScreen()
        elif self.isFullScreen():
            self.showNormal()

    def exit_class_mode(self) -> None:
        if not self._class_mode:
            return
        self._class_mode = False
        self.apply_theme()
        if self.isFullScreen():
            self.showNormal()
        if self._normal_geometry is not None:
            try:
                self.restoreGeometry(self._normal_geometry)
            except Exception:
                pass
            self._normal_geometry = None
        self.topNav.setVisible(self._page_index == 0)
        self.home_view.questionEdit.setFocus()

    def toggle_class_mode(self) -> None:
        if self._class_mode:
            self.exit_class_mode()
        else:
            self.enter_class_mode(full_screen=True)

    def _on_escape(self) -> None:
        if self._class_mode:
            self.exit_class_mode()
        elif self._page_index != 0:
            self.show_home()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_F11:
            self.toggle_class_mode()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._on_escape()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------- signals
    def _on_config_saved(self, _config: Any = None) -> None:
        self.apply_theme()
        self.home_view.on_config_changed()
        self.about_view.set_context(self.manager, self.paths)

    def _on_storage_changed(self, new_paths: StoragePaths, new_manager: ConfigManager) -> None:
        self.paths = new_paths
        self.manager = new_manager
        try:
            setup_logging(new_paths.logs_dir)
        except Exception:
            pass
        self.home_view.set_context(new_manager, new_paths)
        self.about_view.set_context(new_manager, new_paths)
        self.settings_view.refresh_paths()
        self.apply_theme()
        self.statusBar().showMessage(f"数据目录已切换到：{new_paths.root}", 4000)

    # ------------------------------------------------------------- closing
    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        started = time.monotonic()
        try:
            self.home_view.shutdown(timeout=0.6)
        except Exception:
            pass
        remaining = max(0.0, 0.95 - (time.monotonic() - started))
        try:
            self.about_view.shutdown(timeout=remaining)
        except Exception:
            pass
        try:
            self.settings_view.shutdown(timeout=0.0)
        except Exception:
            pass
        super().closeEvent(event)
