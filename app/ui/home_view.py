from __future__ import annotations

import copy
import html
import importlib
import os
import time
import webbrowser
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.core.asr import AudioRecorder, normalize_asr_text, resolve_model_path
from app.core.config import ConfigManager
from app.core.errors import ASRError
from app.core.llm import build_messages
from app.core.markdown_render import render_markdown
from app.core.paths import StoragePaths
from app.core.search import fallback_sources
from app.ui.agent_widgets import (
    CreditsPopover,
    account_id_of,
    account_label,
    format_credit,
    format_epoch_ms,
    mask_account_id,
    model_display_text,
    model_id,
    model_info_text,
    normalize_region,
    region_short,
)
from app.ui.oauth_dialog import WorkBuddyLoginDialog
from app.ui.theme import answer_document_css
from app.ui.widgets import MessageBar, configure_external_browser, short_url
from app.ui.workers import (
    ASRWorker,
    LLMWorker,
    SearchWorker,
    WarmupWorker,
    WorkBuddyCatalogWorker,
    WorkBuddyChatWorker,
    WorkBuddyCreditsWorker,
)

CONTINUATION_PROMPT = "请接着上面未完成的回答继续输出，不要重复已经给出的内容。"
RISK_BANNER_TEXT = (
    "WorkBuddy 为非官方接入，存在上游收紧/账号封禁风险；仅供个人学习。积分为只读提示。"
)
FALLBACK_BADGE_TEXT = "OpenAI 兼容回退模式（设置中可切换 WorkBuddy 接入）"
MAX_ATTACHMENTS = 4
ATTACHMENT_TOTAL_LIMIT = 16000


class _DefaultWorkBuddyConfig:
    provider = "workbuddy"
    vault_dir = ""
    region = "cn"
    account_id = ""
    model = ""
    reasoning_effort = ""
    credits_refresh_minutes = 5
    catalog_refresh_hours = 6


_DEFAULT_WORKBUDDY = _DefaultWorkBuddyConfig()


class QuestionEdit(QPlainTextEdit):
    """Multi-line editor where Enter sends and Shift+Enter inserts a newline."""

    sendRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("请输入要讲解的问题……（Enter 发送，Shift+Enter 换行）")
        self.setTabChangesFocus(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            modifiers = event.modifiers()
            if not (modifiers & Qt.KeyboardModifier.ShiftModifier):
                if not self.isReadOnly():
                    self.sendRequested.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class HomeView(QWidget):
    settingsRequested = Signal()
    classModeToggleRequested = Signal()
    loginDialogOpened = Signal()
    workbuddyAccountLoggedIn = Signal(str, str)

    def __init__(
        self,
        manager: ConfigManager,
        paths: StoragePaths,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("homeView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.manager = manager
        self.paths = paths

        self.state = "ready"

        self._history: list[dict[str, str]] = []
        self._display: list[dict[str, Any]] = []
        self._current_text = ""
        self._current_assistant_index = -1
        self._last_question = ""
        self._last_partial = ""
        self._last_messages: list[dict[str, str]] = []
        self._failed_context: dict[str, Any] | None = None

        self._conversation_generation = 0
        self._request_generation = 0
        self._active_request_generation = -1
        self._search_generation = 0
        self._search_question = ""
        self._search_target_index = -1
        self._talk_generation = 0
        self._request_active = False
        self._request_state = "idle"
        self._request_started = 0.0
        self._stop_requested = False
        self._last_render_time = 0.0

        self._sources_state = "idle"
        self._sources: list[Any] = []
        self._source_notice = ""

        self._recording = False
        self._recognizing = False
        self._recorder: Any = None
        self._record_started = 0.0
        self._recognize_started = 0.0
        self._press_started: float | None = None
        self._suppress_next_click = False
        self._press_began_idle = False
        self._press_gesture_handled = False

        self._class_mode = False
        self._llm_worker: Any = None
        self._search_worker: Any = None
        self._asr_worker: Any = None
        self._catalog_worker: Any = None
        self._credits_worker: Any = None
        self._workers: set[Any] = set()

        # workspace / conversation state
        self._store_obj: Any = None
        self._workspace: Any = None
        self._workspace_id = ""
        self._conversation: Any = None
        self._workspace_files: dict[str, Any] = {}
        self._attachment_paths: list[str] = []
        self._folder_ok = False
        self._populating_workspaces = False
        self._populating_convs = False
        self._populating_files = False
        self._save_error = ""

        # model catalog state
        self._models: list[Any] = []
        self._model_generation = 0
        self._catalog_loading = False
        self._catalog_error = ""
        self._populating_models = False

        # credits state
        self._credit_accounts: list[Any] = []
        self._credits_by_id: dict[str, Any] = {}
        self._credits_generation = 0
        self._credits_loading = False
        self._credits_error = ""
        self._credits_fetched_at_ms: int | None = None
        self._credits_last_attempt = 0.0
        self._credits_popover: CreditsPopover | None = None
        self._wb_login_dialog: WorkBuddyLoginDialog | None = None

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(100)
        self._tick_timer.timeout.connect(self._on_tick)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._flush_render)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(self._reset_copy_button)
        self._stop_fallback_timer = QTimer(self)
        self._stop_fallback_timer.setSingleShot(True)
        self._stop_fallback_timer.timeout.connect(self._on_stop_fallback)
        self._credits_timer = QTimer(self)
        self._credits_timer.setSingleShot(True)
        self._credits_timer.timeout.connect(self._on_credits_timer)

        self._build_ui()
        try:
            self.apply_theme(False, float(getattr(self.manager.config.ui, "font_scale", 1.0) or 1.0))
        except Exception:
            self.apply_theme(False, 1.0)
        self._reset_to_ready()
        self._update_talk_hint()
        self._apply_provider_ui()
        self._reload_workspaces(restore_last=True)
        self._refresh_catalog()
        self._refresh_credits()
        self._render_transcript()
        self._render_sources()
        self._sync_action_states()
        self._update_tick_timer()

        try:
            asr_cfg = self.manager.config.asr
            if str(getattr(asr_cfg, "mode", "offline")) == "offline":
                self._start_warmup(asr_cfg)
        except Exception:
            pass

    # ------------------------------------------------------------------ UI
    def _make_button(self, object_name: str, text: str, parent: QWidget | None = None) -> QPushButton:
        button = QPushButton(text, parent or self)
        button.setObjectName(object_name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setMinimumHeight(44)
        return button

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._build_sidebar()
        root.addWidget(self.sidebar, 0)
        self._build_main_area()
        root.addWidget(self.mainArea, 1)

    def _build_sidebar(self) -> None:
        self.sidebar = QFrame(self)
        self.sidebar.setObjectName("homeSidebar")
        self.sidebar.setFixedWidth(264)
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col = QVBoxLayout(self.sidebar)
        col.setContentsMargins(10, 10, 10, 10)
        col.setSpacing(8)

        ws_row = QHBoxLayout()
        ws_row.setSpacing(6)
        ws_title = QLabel("工作区", self.sidebar)
        ws_title.setObjectName("sidebarTitle")
        ws_row.addWidget(ws_title, 1)
        self.newWorkspaceButton = self._make_button("newWorkspaceButton", "新建工作区", self.sidebar)
        self.newWorkspaceButton.clicked.connect(self._on_new_workspace)
        ws_row.addWidget(self.newWorkspaceButton, 0)
        col.addLayout(ws_row)

        self.workspaceList = QListWidget(self.sidebar)
        self.workspaceList.setObjectName("workspaceList")
        self.workspaceList.setMinimumHeight(64)
        self.workspaceList.setMaximumHeight(150)
        self.workspaceList.currentItemChanged.connect(self._on_workspace_selected)
        col.addWidget(self.workspaceList)

        self.workspacePathLabel = QLabel("", self.sidebar)
        self.workspacePathLabel.setObjectName("workspacePathLabel")
        self.workspacePathLabel.setWordWrap(True)
        col.addWidget(self.workspacePathLabel)

        self.sidebarHintLabel = QLabel("", self.sidebar)
        self.sidebarHintLabel.setObjectName("sidebarHintLabel")
        self.sidebarHintLabel.setWordWrap(True)
        self.sidebarHintLabel.setVisible(False)
        col.addWidget(self.sidebarHintLabel)

        conv_row = QHBoxLayout()
        conv_row.setSpacing(6)
        conv_title = QLabel("会话", self.sidebar)
        conv_title.setObjectName("sidebarTitle")
        conv_row.addWidget(conv_title, 1)
        self.sidebarNewChatButton = self._make_button("sidebarNewChatButton", "新对话", self.sidebar)
        self.sidebarNewChatButton.setToolTip("在当前工作区开始新对话")
        self.sidebarNewChatButton.clicked.connect(self.new_conversation)
        conv_row.addWidget(self.sidebarNewChatButton, 0)
        col.addLayout(conv_row)

        self.conversationList = QListWidget(self.sidebar)
        self.conversationList.setObjectName("conversationList")
        self.conversationList.setMinimumHeight(96)
        self.conversationList.currentItemChanged.connect(self._on_conversation_selected)
        col.addWidget(self.conversationList, 1)

        files_row = QHBoxLayout()
        files_row.setSpacing(6)
        files_title = QLabel("工作区文件", self.sidebar)
        files_title.setObjectName("sidebarTitle")
        files_row.addWidget(files_title, 1)
        self.filesRefreshButton = self._make_button("filesRefreshButton", "刷新", self.sidebar)
        self.filesRefreshButton.setToolTip("重新扫描工作区文件夹")
        self.filesRefreshButton.clicked.connect(lambda checked=False: self._reload_workspace_files(keep_attachments=True))
        files_row.addWidget(self.filesRefreshButton, 0)
        col.addLayout(files_row)

        self.filesHintLabel = QLabel("", self.sidebar)
        self.filesHintLabel.setObjectName("filesHintLabel")
        self.filesHintLabel.setWordWrap(True)
        self.filesHintLabel.setVisible(False)
        col.addWidget(self.filesHintLabel)

        self.filesList = QListWidget(self.sidebar)
        self.filesList.setObjectName("workspaceFilesList")
        self.filesList.setMinimumHeight(110)
        self.filesList.itemChanged.connect(self._on_file_check_changed)
        col.addWidget(self.filesList, 1)

    def _build_main_area(self) -> None:
        self.mainArea = QWidget(self)
        self.mainArea.setObjectName("homeMain")
        col = QVBoxLayout(self.mainArea)
        col.setContentsMargins(16, 10, 16, 10)
        col.setSpacing(8)

        self.riskBanner = QFrame(self.mainArea)
        self.riskBanner.setObjectName("riskBanner")
        self.riskBanner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        risk_layout = QHBoxLayout(self.riskBanner)
        risk_layout.setContentsMargins(10, 4, 10, 4)
        risk_layout.setSpacing(8)
        self.riskNoticeLabel = QLabel(RISK_BANNER_TEXT, self.riskBanner)
        self.riskNoticeLabel.setObjectName("riskNoticeLabel")
        self.riskNoticeLabel.setWordWrap(True)
        risk_layout.addWidget(self.riskNoticeLabel, 1)
        col.addWidget(self.riskBanner)

        self.workbuddyFallbackBadge = QLabel(FALLBACK_BADGE_TEXT, self.mainArea)
        self.workbuddyFallbackBadge.setObjectName("workbuddyFallbackBadge")
        self.workbuddyFallbackBadge.setWordWrap(True)
        self.workbuddyFallbackBadge.setVisible(False)
        col.addWidget(self.workbuddyFallbackBadge)

        self.header = QFrame(self.mainArea)
        self.header.setObjectName("homeHeader")
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(10, 6, 10, 6)
        header_layout.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(0)
        self.conversationTitleLabel = QLabel("新对话", self.header)
        self.conversationTitleLabel.setObjectName("conversationTitleLabel")
        self.conversationTitleLabel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        title_col.addWidget(self.conversationTitleLabel)
        self.headerWorkspaceLabel = QLabel("未选择工作区", self.header)
        self.headerWorkspaceLabel.setObjectName("workspacePathLabel")
        title_col.addWidget(self.headerWorkspaceLabel)
        header_layout.addLayout(title_col, 1)

        self.modelLabel = QLabel("模型", self.header)
        self.modelLabel.setObjectName("modelLabel")
        header_layout.addWidget(self.modelLabel, 0)

        self.modelCombo = QComboBox(self.header)
        self.modelCombo.setObjectName("workbuddyModelCombo")
        self.modelCombo.setMinimumWidth(240)
        self.modelCombo.setMaximumWidth(400)
        self.modelCombo.setMaxVisibleItems(18)
        self.modelCombo.setEnabled(False)
        self.modelCombo.currentIndexChanged.connect(self._on_model_changed)
        header_layout.addWidget(self.modelCombo, 0)

        self.refreshModelsButton = self._make_button("refreshModelsButton", "刷新模型", self.header)
        self.refreshModelsButton.setToolTip("刷新 WorkBuddy 模型列表")
        self.refreshModelsButton.clicked.connect(lambda checked=False: self._refresh_catalog(force=True))
        header_layout.addWidget(self.refreshModelsButton, 0)

        self.modelInfoLabel = QLabel("", self.header)
        self.modelInfoLabel.setObjectName("modelInfoLabel")
        header_layout.addWidget(self.modelInfoLabel, 0)

        self.creditsCapsuleButton = QPushButton("WB CN · 积分 --", self.header)
        self.creditsCapsuleButton.setObjectName("creditsCapsuleButton")
        self.creditsCapsuleButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.creditsCapsuleButton.setMinimumHeight(44)
        self.creditsCapsuleButton.setAutoDefault(False)
        self.creditsCapsuleButton.clicked.connect(self._open_credits_popover)
        header_layout.addWidget(self.creditsCapsuleButton, 0)

        col.addWidget(self.header)

        self.answerBrowser = QTextBrowser(self.mainArea)
        self.answerBrowser.setObjectName("answerBrowser")
        self.answerBrowser.setOpenExternalLinks(False)
        self.answerBrowser.setOpenLinks(False)
        configure_external_browser(self.answerBrowser)
        self.answerBrowser.anchorClicked.connect(self._open_external_link)
        self.answerBrowser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        col.addWidget(self.answerBrowser, 1)

        # Legacy compatibility mirror: hidden browser kept for old acceptance
        # scripts that inspect sourcesBrowser.anchorClicked; visible sources are
        # rendered inline under each assistant answer in answerBrowser.
        self.sourcesBrowser = QTextBrowser(self)
        self.sourcesBrowser.setObjectName("sourcesBrowser")
        self.sourcesBrowser.setOpenExternalLinks(False)
        self.sourcesBrowser.setOpenLinks(False)
        configure_external_browser(self.sourcesBrowser)
        self.sourcesBrowser.setVisible(False)

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self.statusLabel = QLabel("就绪", self.mainArea)
        self.statusLabel.setObjectName("statusLabel")
        status_row.addWidget(self.statusLabel, 0)
        self.elapsedLabel = QLabel("真实耗时 —", self.mainArea)
        self.elapsedLabel.setObjectName("elapsedLabel")
        status_row.addWidget(self.elapsedLabel, 0)
        status_row.addStretch(1)
        self.sourcesStatusLabel = QLabel("", self.mainArea)
        self.sourcesStatusLabel.setObjectName("sourcesStatusLabel")
        status_row.addWidget(self.sourcesStatusLabel, 0)
        col.addLayout(status_row)

        self.continueBar = MessageBar("continueBar", "continueBarLabel", self.mainArea)
        self.continueBar.action_requested.connect(self._on_bar_action)
        self.continueBar.add_button("continue", "继续", "continueButton")
        self.continueButton = self.continueBar.button("continue")
        if self.continueButton is not None:
            self.continueButton.setMinimumHeight(44)
        col.addWidget(self.continueBar)

        self.errorBar = MessageBar("errorBar", "errorBarLabel", self.mainArea)
        self.errorBar.action_requested.connect(self._on_bar_action)
        self.errorBar.add_button("retry", "重试", "retryButton")
        self.errorBar.add_button("settings", "打开设置", "errorSettingsButton")
        self.retryButton = self.errorBar.button("retry")
        self.errorSettingsButton = self.errorBar.button("settings")
        for button in (self.retryButton, self.errorSettingsButton):
            if button is not None:
                button.setMinimumHeight(44)
        col.addWidget(self.errorBar)

        self._build_composer()
        col.addWidget(self.composer, 0)

    def _build_composer(self) -> None:
        self.composer = QFrame(self.mainArea)
        self.composer.setObjectName("composer")
        self.composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(self.composer)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)

        self.attachmentBar = QWidget(self.composer)
        self.attachmentBar.setObjectName("attachmentBar")
        attach_lay = QVBoxLayout(self.attachmentBar)
        attach_lay.setContentsMargins(0, 0, 0, 0)
        attach_lay.setSpacing(4)
        self.attachHintLabel = QLabel("", self.attachmentBar)
        self.attachHintLabel.setObjectName("attachHintLabel")
        self.attachHintLabel.setWordWrap(True)
        attach_lay.addWidget(self.attachHintLabel)
        self.chipsRow = QWidget(self.attachmentBar)
        self.chipsLayout = QHBoxLayout(self.chipsRow)
        self.chipsLayout.setContentsMargins(0, 0, 0, 0)
        self.chipsLayout.setSpacing(6)
        self.chipsRow.setVisible(False)
        attach_lay.addWidget(self.chipsRow)
        lay.addWidget(self.attachmentBar)

        self.attachNoticeLabel = QLabel("", self.composer)
        self.attachNoticeLabel.setObjectName("attachNoticeLabel")
        self.attachNoticeLabel.setWordWrap(True)
        self.attachNoticeLabel.setVisible(False)
        lay.addWidget(self.attachNoticeLabel)

        self.questionEdit = QuestionEdit(self.composer)
        self.questionEdit.setObjectName("questionEdit")
        self.questionEdit.setMinimumHeight(64)
        self.questionEdit.setMaximumHeight(160)
        self.questionEdit.sendRequested.connect(self._send)
        lay.addWidget(self.questionEdit)

        self.actionBar = QWidget(self.composer)
        self.actionBar.setObjectName("actionBar")
        bar = QHBoxLayout(self.actionBar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)

        self.talkButton = self._make_button("talkButton", "🎤 点击说话", self.actionBar)
        self.talkButton.pressed.connect(self._on_talk_pressed)
        self.talkButton.released.connect(self._on_talk_released)
        self.talkButton.clicked.connect(self._on_talk_clicked)
        bar.addWidget(self.talkButton, 0)

        self.sendButton = self._make_button("sendButton", "发送", self.actionBar)
        self.sendButton.clicked.connect(self._send)
        bar.addWidget(self.sendButton, 0)

        self.stopButton = self._make_button("stopButton", "停止", self.actionBar)
        self.stopButton.clicked.connect(self.stop_generation)
        self.stopButton.setEnabled(False)
        bar.addWidget(self.stopButton, 0)

        self.copyButton = self._make_button("copyButton", "复制回答", self.actionBar)
        self.copyButton.clicked.connect(self.copy_answer)
        bar.addWidget(self.copyButton, 0)

        self.newChatButton = self._make_button("newChatButton", "新对话", self.actionBar)
        self.newChatButton.clicked.connect(self.new_conversation)
        bar.addWidget(self.newChatButton, 0)

        bar.addStretch(1)

        self.classModeButton = self._make_button("classModeButton", "上课模式", self.actionBar)
        self.classModeButton.clicked.connect(self.classModeToggleRequested.emit)
        bar.addWidget(self.classModeButton, 0)

        lay.addWidget(self.actionBar)

        self.talkHintLabel = QLabel("", self.composer)
        self.talkHintLabel.setObjectName("talkHintLabel")
        self.talkHintLabel.setWordWrap(True)
        lay.addWidget(self.talkHintLabel)

    # ------------------------------------------------- config / persistence
    def _storage_root(self) -> Path:
        try:
            return Path(self.paths.root)
        except Exception:
            return Path(".")

    def _vault_dir_arg(self) -> Any:
        raw = str(getattr(self._wb_config(), "vault_dir", "") or "").strip()
        return raw or ""

    def _wb_config(self) -> Any:
        try:
            wb = getattr(self.manager.config, "workbuddy", None)
        except Exception:
            wb = None
        return wb if wb is not None else _DEFAULT_WORKBUDDY

    def _wb_provider(self) -> str:
        value = str(getattr(self._wb_config(), "provider", "workbuddy") or "workbuddy").strip().lower()
        return "openai" if value == "openai" else "workbuddy"

    def _wb_region(self) -> str:
        return normalize_region(getattr(self._wb_config(), "region", "cn"))

    def _wb_account_id(self) -> str:
        return str(getattr(self._wb_config(), "account_id", "") or "")

    def _wb_model_id(self) -> str:
        return str(getattr(self._wb_config(), "model", "") or "")

    def _set_wb_attr(self, name: str, value: Any) -> None:
        wb = getattr(self.manager.config, "workbuddy", None)
        if wb is None:
            wb = _DefaultWorkBuddyConfig()
            try:
                setattr(self.manager.config, "workbuddy", wb)
            except Exception:
                return
        try:
            setattr(wb, name, value)
        except Exception:
            pass

    def _save_config(self) -> bool:
        try:
            self.manager.save()
            self._save_error = ""
            return True
        except Exception as exc:
            self._save_error = f"保存配置失败：{_error_message(exc, type(exc).__name__)}"
            return False

    def _ws_config_value(self, name: str) -> str:
        try:
            ws = getattr(self.manager.config, "workspace", None)
        except Exception:
            ws = None
        if ws is None:
            return ""
        return str(getattr(ws, name, "") or "")

    def _set_ws_config_value(self, name: str, value: str) -> None:
        try:
            ws = getattr(self.manager.config, "workspace", None)
        except Exception:
            ws = None
        if ws is None:
            import types

            ws = types.SimpleNamespace(active_workspace_id="", last_conversation_id="")
            try:
                setattr(self.manager.config, "workspace", ws)
            except Exception:
                return
        try:
            setattr(ws, name, str(value or ""))
        except Exception:
            pass

    def _persist_workspace_selection(self, *, force: bool = False) -> None:
        cid = str(getattr(self._conversation, "id", "") or "") if self._conversation is not None else ""
        state = (self._workspace_id, cid)
        if not force and getattr(self, "_last_persisted_selection", None) == state:
            return
        self._set_ws_config_value("active_workspace_id", self._workspace_id)
        self._set_ws_config_value("last_conversation_id", cid)
        if self._save_config():
            self._last_persisted_selection = state

    def _config_key(self) -> tuple[str, ...]:
        wb = self._wb_config()
        llm = self.manager.config.llm
        return (
            self._wb_provider(),
            self._wb_region(),
            self._wb_account_id(),
            str(getattr(wb, "vault_dir", "") or ""),
            str(getattr(wb, "model", "") or ""),
            str(getattr(llm, "model", "") or ""),
            str(getattr(wb, "reasoning_effort", "") or ""),
        )

    # ----------------------------------------------------- workspace sidebar
    def _store(self) -> Any:
        if self._store_obj is not None:
            return self._store_obj
        backend = _workspaces_backend()
        if backend is None:
            return None
        try:
            self._store_obj = backend.WorkspaceStore(self._storage_root())
        except Exception as exc:
            self._store_obj = None
            self._save_error = f"工作区存储不可用：{_error_message(exc, type(exc).__name__)}"
        return self._store_obj

    def _workspace_folder(self) -> Path | None:
        ws = self._workspace
        if ws is None:
            return None
        raw = str(getattr(ws, "folder_path", "") or "").strip()
        if not raw:
            return None
        try:
            return Path(raw)
        except Exception:
            return None

    def _set_hint(self, label: QLabel, text: str, visible: bool) -> None:
        label.setText(str(text or ""))
        label.setVisible(bool(visible))

    def _set_sidebar_hint(self, text: str) -> None:
        self._set_hint(self.sidebarHintLabel, text, bool(str(text or "").strip()))

    def _reload_workspaces(self, restore_last: bool = False) -> None:
        store = self._store()
        desired = ""
        if restore_last:
            desired = self._ws_config_value("active_workspace_id")
        if not desired:
            desired = self._workspace_id
        items: list[Any] = []
        self._populating_workspaces = True
        try:
            self.workspaceList.clear()
            if store is not None:
                try:
                    items = list(store.list_workspaces())
                except Exception as exc:
                    items = []
                    self._set_sidebar_hint(f"读取工作区失败：{_error_message(exc, type(exc).__name__)}")
            for ws in items:
                wid = str(getattr(ws, "id", "") or "")
                item = QListWidgetItem(str(getattr(ws, "name", "") or "未命名工作区"))
                item.setData(Qt.ItemDataRole.UserRole, wid)
                item.setToolTip(str(getattr(ws, "folder_path", "") or ""))
                self.workspaceList.addItem(item)
            self.workspaceList.setEnabled(store is not None)
            target_row = -1
            if items:
                for index, ws in enumerate(items):
                    if str(getattr(ws, "id", "") or "") == desired:
                        target_row = index
                        break
                if target_row < 0:
                    target_row = 0
                self.workspaceList.setCurrentRow(target_row)
        finally:
            self._populating_workspaces = False
        if store is None:
            self._set_sidebar_hint("工作区后端模块暂不可用；聊天仍可使用，但无法保存工作区与会话。")
            self._activate_workspace(None, restore_last=False)
            return
        if not items:
            self._set_sidebar_hint("还没有工作区。点击「新建工作区」选择一个本地教学文件夹，用于分组会话和附加文件。")
            self._activate_workspace(None, restore_last=False)
            return
        self._activate_workspace(items[target_row], restore_last=restore_last)

    def _on_workspace_selected(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if self._populating_workspaces:
            return
        wid = str(current.data(Qt.ItemDataRole.UserRole) or "") if current is not None else ""
        if not wid or wid == self._workspace_id:
            return
        if self._request_active or self._recording or self._recognizing:
            self._set_notice_status("正在生成回答或录音，请等待完成或先停止后再切换工作区。")
            self._select_workspace_row(self._workspace_id)
            return
        store = self._store()
        ws = None
        if store is not None:
            try:
                ws = store.get_workspace(wid)
            except Exception:
                ws = None
            if ws is None:
                try:
                    for candidate in store.list_workspaces():
                        if str(getattr(candidate, "id", "") or "") == wid:
                            ws = candidate
                            break
                except Exception:
                    ws = None
        if ws is None:
            self._set_notice_status("工作区不存在或已被删除。")
            self._reload_workspaces(restore_last=False)
            return
        self._activate_workspace(ws, restore_last=True)

    def _select_workspace_row(self, wid: str) -> None:
        self._populating_workspaces = True
        try:
            row = -1
            for index in range(self.workspaceList.count()):
                item = self.workspaceList.item(index)
                if str(item.data(Qt.ItemDataRole.UserRole) or "") == str(wid or ""):
                    row = index
                    break
            self.workspaceList.setCurrentRow(row)
            if row < 0:
                self.workspaceList.clearSelection()
        finally:
            self._populating_workspaces = False

    def _on_new_workspace(self, *_args: Any) -> None:
        if self._request_active:
            self._set_notice_status("正在生成回答，请稍后再新建工作区。")
            return
        try:
            start_dir = str(Path.home())
            folder = QFileDialog.getExistingDirectory(self, "选择教学工作区文件夹", start_dir)
        except Exception as exc:
            self._set_notice_status(f"无法打开文件夹选择框：{_error_message(exc, type(exc).__name__)}")
            return
        if not folder:
            return
        store = self._store()
        if store is None:
            self._set_notice_status("工作区后端模块暂不可用，无法新建工作区。")
            return
        folder_path = Path(str(folder))
        name = folder_path.name or str(folder_path)
        try:
            ws = store.create_workspace(name=name, folder_path=str(folder_path))
        except Exception as exc:
            self._set_notice_status(f"新建工作区失败：{_error_message(exc, type(exc).__name__)}")
            return
        self._workspace_id = str(getattr(ws, "id", "") or "")
        self._persist_workspace_selection(force=True)
        self._reload_workspaces(restore_last=True)

    def _activate_workspace(self, ws: Any, *, restore_last: bool = True) -> None:
        self._workspace = ws
        self._workspace_id = str(getattr(ws, "id", "") or "") if ws is not None else ""
        folder = self._workspace_folder()
        self._folder_ok = bool(folder is not None and folder.is_dir())
        self._attachment_paths = []
        self._clear_attach_notice()
        if ws is None:
            self.workspacePathLabel.setText("")
            self.headerWorkspaceLabel.setText("未选择工作区")
        else:
            name = str(getattr(ws, "name", "") or "未命名工作区")
            path_text = str(getattr(ws, "folder_path", "") or "")
            self.workspacePathLabel.setText(path_text)
            self.headerWorkspaceLabel.setText(name)
            if not self._folder_ok:
                self._set_sidebar_hint(f"工作区文件夹不存在：{path_text}。聊天仍可使用，但无法列出或附加文件。")
        if ws is not None and self._folder_ok:
            if self._store() is None:
                self._set_sidebar_hint("工作区后端模块暂不可用；聊天仍可使用，但无法保存工作区与会话。")
            else:
                self._set_sidebar_hint("")
        self._reload_conversations(restore_last=restore_last)
        self._reload_workspace_files(keep_attachments=False)
        self._update_attachment_ui()
        self._persist_workspace_selection()

    def _reload_conversations(self, *, restore_last: bool = True) -> None:
        summaries: list[Any] = []
        store = self._store()
        self._populating_convs = True
        try:
            self.conversationList.clear()
            if store is not None and self._workspace_id:
                try:
                    summaries = list(store.list_conversations(self._workspace_id))
                except Exception as exc:
                    summaries = []
                    self._set_sidebar_hint(f"读取会话失败：{_error_message(exc, type(exc).__name__)}")
            if self._workspace_id:
                for summary in summaries:
                    sid = str(getattr(summary, "id", "") or "")
                    title = str(getattr(summary, "title", "") or "新对话")
                    count = int(getattr(summary, "message_count", 0) or 0)
                    item = QListWidgetItem(f"{title} · {count}" if count else title)
                    item.setData(Qt.ItemDataRole.UserRole, sid)
                    item.setToolTip(str(getattr(summary, "preview", "") or ""))
                    self.conversationList.addItem(item)
        finally:
            self._populating_convs = False
        target = ""
        if restore_last:
            last = self._ws_config_value("last_conversation_id")
            if last and any(str(getattr(s, "id", "") or "") == last for s in summaries):
                target = last
        if target:
            conv = None
            if store is not None:
                try:
                    conv = store.load_conversation(self._workspace_id, target)
                except Exception:
                    conv = None
            if conv is not None:
                self._select_conversation_row(target)
                self._apply_loaded_conversation(conv)
                return
        self._clear_conversation_view(clear_editor=False)

    def _select_conversation_row(self, cid: str) -> None:
        self._populating_convs = True
        try:
            row = -1
            for index in range(self.conversationList.count()):
                item = self.conversationList.item(index)
                if str(item.data(Qt.ItemDataRole.UserRole) or "") == str(cid or ""):
                    row = index
                    break
            self.conversationList.setCurrentRow(row)
            if row < 0:
                self.conversationList.clearSelection()
        finally:
            self._populating_convs = False

    def _on_conversation_selected(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if self._populating_convs:
            return
        cid = str(current.data(Qt.ItemDataRole.UserRole) or "") if current is not None else ""
        if not cid:
            return
        if cid == str(getattr(self._conversation, "id", "") or ""):
            return
        if self._request_active or self._recording or self._recognizing:
            self._set_notice_status("正在生成回答或录音，请等待完成或先停止后再切换会话。")
            self._select_conversation_row(str(getattr(self._conversation, "id", "") or ""))
            return
        self._open_conversation(cid)

    def _open_conversation(self, cid: str) -> None:
        store = self._store()
        conv = None
        if store is not None and self._workspace_id:
            try:
                conv = store.load_conversation(self._workspace_id, cid)
            except Exception:
                conv = None
        if conv is None:
            self._set_notice_status("读取会话失败：会话可能已被删除或文件损坏。")
            self._populating_convs = True
            try:
                self.conversationList.setCurrentRow(-1)
                self.conversationList.clearSelection()
            finally:
                self._populating_convs = False
            self._reload_conversations(restore_last=False)
            return
        self._select_conversation_row(cid)
        self._apply_loaded_conversation(conv)
        self._persist_workspace_selection()

    def _reset_conversation_data(self) -> None:
        self._history = []
        self._display = []
        self._current_text = ""
        self._current_assistant_index = -1
        self._last_question = ""
        self._last_partial = ""
        self._last_messages = []
        self._failed_context = None
        self._sources = []
        self._source_notice = ""
        self._sources_state = "idle"
        self._search_question = ""
        self._search_target_index = -1

    def _apply_loaded_conversation(self, conv: Any) -> None:
        self._conversation = conv
        self._reset_conversation_data()
        messages = list(getattr(conv, "messages", None) or [])
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role", "") or "")
            content = msg.get("content", "")
            if not isinstance(content, str):
                content = str(content or "")
            if role == "user":
                raw_attachments = msg.get("attachments") or []
                names = [str(item) for item in raw_attachments if str(item)]
                raw_api = msg.get("api_content")
                api_content = raw_api if isinstance(raw_api, str) and raw_api.strip() else ""
                entry: dict[str, Any] = {
                    "role": "user",
                    "text": content,
                    "attachments": names,
                    "kind": str(msg.get("kind", "") or ""),
                }
                if api_content:
                    entry["api_content"] = api_content
                self._display.append(entry)
                history_text = api_content or content
                if history_text:
                    self._history.append({"role": "user", "content": history_text})
                if content or names:
                    self._last_question = content
            elif role == "assistant":
                sources = [_source_dict(item) for item in (msg.get("sources") or [])]
                usage_raw = msg.get("usage_credit")
                usage: float | None
                try:
                    usage = float(usage_raw) if usage_raw is not None else None
                except (TypeError, ValueError):
                    usage = None
                self._display.append(
                    {
                        "role": "assistant",
                        "text": content,
                        "sources": sources,
                        "source_notice": str(msg.get("source_notice", "") or ""),
                        "usage_credit": usage,
                        "model": str(msg.get("model", "") or ""),
                        "status": str(msg.get("status", "") or ""),
                        "note": str(msg.get("note", "") or ""),
                    }
                )
                if content:
                    self._history.append({"role": "assistant", "content": content})
        self._current_assistant_index = -1
        self._current_text = ""
        self._render_timer.stop()
        self._stop_fallback_timer.stop()
        self._hide_banners()
        self._request_active = False
        self._request_state = "idle"
        self._active_request_generation = -1
        self._conversation_generation += 1
        self._search_generation = self._conversation_generation
        self._reset_to_ready()
        self.conversationTitleLabel.setText(str(getattr(conv, "title", "") or "新对话"))
        self._sync_legacy_sources_from_display()
        self._render_transcript()
        self._render_sources()
        self._sync_action_states()
        self._update_tick_timer()

    def _clear_conversation_view(self, *, clear_editor: bool = False) -> None:
        self._conversation = None
        self._reset_conversation_data()
        self._select_conversation_row("")
        self._render_timer.stop()
        self._stop_fallback_timer.stop()
        self._hide_banners()
        self._request_active = False
        self._request_state = "idle"
        self._active_request_generation = -1
        self._conversation_generation += 1
        self._search_generation = self._conversation_generation
        self._reset_to_ready()
        self.conversationTitleLabel.setText("新对话")
        if clear_editor:
            self.questionEdit.clear()
        self._sync_legacy_sources_from_display()
        self._render_transcript()
        self._render_sources()
        self._sync_action_states()
        self._update_tick_timer()

    def _sync_legacy_sources_from_display(self) -> None:
        import types

        for entry in reversed(self._display):
            if entry.get("role") != "assistant":
                continue
            sources = list(entry.get("sources") or [])
            self._sources = [
                types.SimpleNamespace(**_source_dict(item)) for item in sources
            ]
            self._source_notice = str(entry.get("source_notice", "") or "")
            self._sources_state = "done" if self._sources else "idle"
            return
        self._sources = []
        self._source_notice = ""
        self._sources_state = "idle"

    # --------------------------------------------------------- workspace files
    def _reload_workspace_files(self, keep_attachments: bool = True) -> None:
        prev = list(self._attachment_paths) if keep_attachments else []
        self._workspace_files = {}
        self._attachment_paths = []
        ws = self._workspace
        folder = self._workspace_folder()
        self._folder_ok = bool(ws is not None and folder is not None and folder.is_dir())
        backend = _workspaces_backend()
        files: list[Any] = []
        hint = ""
        enabled = False
        if ws is None:
            hint = "新建或选择工作区后，可在此勾选文件附加到提问。"
        elif not self._folder_ok:
            hint = "工作区文件夹不存在，无法列出文件。聊天仍可使用。"
        elif backend is None:
            hint = "工作区后端模块暂不可用，无法列出文件。"
        else:
            enabled = True
            try:
                files = list(backend.list_workspace_files(folder, limit=200))
            except Exception as exc:
                files = []
                hint = f"读取工作区文件失败：{_error_message(exc, type(exc).__name__)}"
        self._populating_files = True
        try:
            self.filesList.clear()
            for info in files:
                rel = str(getattr(info, "rel_path", "") or "")
                if not rel:
                    continue
                self._workspace_files[rel] = info
                name = str(getattr(info, "name", "") or Path(rel).name)
                readable = bool(getattr(info, "readable", True))
                reason = str(getattr(info, "reason", "") or "")
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, rel)
                if readable:
                    size = int(getattr(info, "size", 0) or 0)
                    item.setToolTip(f"{rel} · {size} 字节")
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                    item.setCheckState(
                        Qt.CheckState.Checked if rel in prev else Qt.CheckState.Unchecked
                    )
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                    item.setToolTip(f"不可读取：{reason or '不支持的类型'}")
                self.filesList.addItem(item)
            readable_rels = {
                rel
                for rel, info in self._workspace_files.items()
                if bool(getattr(info, "readable", True))
            }
            self._attachment_paths = [rel for rel in prev if rel in readable_rels]
        finally:
            self._populating_files = False
        if enabled:
            if files:
                hint = "只读：勾选文件附加到当前提问，不会修改文件。"
                if len(self._attachment_paths) != len(prev):
                    hint += "（部分已选文件已不可用，已移除）"
            else:
                hint = "文件夹内暂无可附加的文件（支持文本、docx、pptx、xlsx；不支持 PDF）。"
        self.filesRefreshButton.setEnabled(enabled)
        self.filesList.setEnabled(enabled)
        self._set_hint(self.filesHintLabel, hint, bool(hint))
        self._update_attachment_ui()

    def _sync_attachment_checks(self) -> None:
        self._populating_files = True
        try:
            for index in range(self.filesList.count()):
                item = self.filesList.item(index)
                rel = str(item.data(Qt.ItemDataRole.UserRole) or "")
                info = self._workspace_files.get(rel)
                if info is None or not bool(getattr(info, "readable", True)):
                    continue
                item.setCheckState(
                    Qt.CheckState.Checked if rel in self._attachment_paths else Qt.CheckState.Unchecked
                )
        finally:
            self._populating_files = False

    def _on_file_check_changed(self, item: QListWidgetItem) -> None:
        if self._populating_files or item is None:
            return
        rel = str(item.data(Qt.ItemDataRole.UserRole) or "")
        info = self._workspace_files.get(rel)
        if not rel or info is None:
            return
        checked = item.checkState() == Qt.CheckState.Checked
        readable = bool(getattr(info, "readable", True))
        if checked:
            reject = ""
            if not readable:
                reject = f"无法附加「{Path(rel).name}」：{getattr(info, 'reason', '') or '文件不可读取'}"
            elif rel in self._attachment_paths:
                return
            elif len(self._attachment_paths) >= MAX_ATTACHMENTS:
                reject = f"最多附加 {MAX_ATTACHMENTS} 个文件，请先移除其他文件。"
            if reject:
                self._populating_files = True
                try:
                    item.setCheckState(Qt.CheckState.Unchecked)
                finally:
                    self._populating_files = False
                self._show_attach_notice(reject)
                return
            self._attachment_paths.append(rel)
            self._clear_attach_notice()
        else:
            if rel in self._attachment_paths:
                self._attachment_paths.remove(rel)
            self._clear_attach_notice()
        self._update_attachment_ui()

    def _remove_attachment(self, rel: str) -> None:
        if rel in self._attachment_paths:
            self._attachment_paths.remove(rel)
        self._clear_attach_notice()
        self._sync_attachment_checks()
        self._update_attachment_ui()

    def _clear_chips(self) -> None:
        while self.chipsLayout.count():
            layout_item = self.chipsLayout.takeAt(0)
            widget = layout_item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _update_attachment_ui(self) -> None:
        self._clear_chips()
        for rel in self._attachment_paths:
            chip = QFrame(self.chipsRow)
            chip.setObjectName("attachmentChip")
            chip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            row = QHBoxLayout(chip)
            row.setContentsMargins(8, 2, 2, 2)
            row.setSpacing(4)
            label = QLabel(Path(rel).name, chip)
            label.setObjectName("attachmentChipLabel")
            label.setToolTip(rel)
            row.addWidget(label, 0)
            button = self._make_button("attachmentRemoveButton", "✕", chip)
            button.setFixedSize(44, 44)
            button.setToolTip(f"移除附件：{rel}")
            button.clicked.connect(lambda checked=False, path=rel: self._remove_attachment(path))
            row.addWidget(button, 0)
            self.chipsLayout.addWidget(chip)
        if self._attachment_paths:
            self.chipsLayout.addStretch(1)
        self.chipsRow.setVisible(bool(self._attachment_paths))
        if self._workspace is None:
            hint = "未选择工作区，无法附加文件。"
        elif not self._folder_ok:
            hint = "工作区文件夹不存在，无法附加文件。"
        else:
            hint = (
                f"附加工作区文件（最多 {MAX_ATTACHMENTS} 个，合计约 {ATTACHMENT_TOTAL_LIMIT} 字）："
                f"在左侧「工作区文件」勾选，仅用于当前提问。已选 {len(self._attachment_paths)}/{MAX_ATTACHMENTS}"
            )
        self.attachHintLabel.setText(hint)

    def _show_attach_notice(self, text: str) -> None:
        self.attachNoticeLabel.setText(str(text or ""))
        self.attachNoticeLabel.setVisible(bool(text) and not self._class_mode)

    def _clear_attach_notice(self) -> None:
        self.attachNoticeLabel.setText("")
        self.attachNoticeLabel.setVisible(False)

    def _selected_attachments(self) -> tuple[list[Any], str]:
        if not self._attachment_paths:
            return [], ""
        backend = _workspaces_backend()
        if backend is None:
            raise RuntimeError("工作区后端模块暂不可用，无法读取附加文件。")
        folder = self._workspace_folder()
        if folder is None or not folder.is_dir():
            raise RuntimeError("工作区文件夹不存在，无法读取附加文件。")
        attachments: list[Any] = []
        for rel in list(self._attachment_paths):
            info = self._workspace_files.get(rel)
            if info is not None and not bool(getattr(info, "readable", True)):
                reason = str(getattr(info, "reason", "") or "不支持的类型")
                raise RuntimeError(f"无法读取「{Path(rel).name}」：{reason}")
            try:
                attachment = backend.extract_attachment(folder, rel, max_chars=8000)
            except Exception as exc:
                raise RuntimeError(
                    f"读取附加文件「{Path(rel).name}」失败："
                    f"{_error_message(exc, type(exc).__name__)}"
                )
            attachments.append(attachment)
        try:
            block = str(backend.build_context_block(attachments, total_limit=ATTACHMENT_TOTAL_LIMIT) or "")
        except Exception as exc:
            raise RuntimeError(
                f"整理附加文件内容失败：{_error_message(exc, type(exc).__name__)}"
            )
        return attachments, block

    # ------------------------------------------------- provider / theme / models
    def _apply_provider_ui(self) -> None:
        if self._wb_provider() != "workbuddy":
            self._apply_fallback_combo()
        self._apply_class_mode_visibility()
        self._update_credits_capsule()
        self._sync_credits_popover()

    def _apply_class_mode_visibility(self) -> None:
        class_mode = bool(self._class_mode)
        is_wb = self._wb_provider() == "workbuddy"
        self.sidebar.setVisible(not class_mode)
        self.riskBanner.setVisible(is_wb and not class_mode)
        self.workbuddyFallbackBadge.setVisible((not is_wb) and (not class_mode))
        self.creditsCapsuleButton.setVisible(is_wb and not class_mode)
        self.modelCombo.setVisible(not class_mode)
        self.modelLabel.setVisible(not class_mode)
        self.modelInfoLabel.setVisible(not class_mode)
        self.refreshModelsButton.setVisible(is_wb and not class_mode)
        self.headerWorkspaceLabel.setVisible(not class_mode)
        self.attachNoticeLabel.setVisible(bool(self.attachNoticeLabel.text()) and not class_mode)

    def apply_theme(self, class_mode: bool, scale: float) -> None:
        self._class_mode = bool(class_mode)
        try:
            numeric_scale = float(scale)
        except (TypeError, ValueError):
            numeric_scale = 1.0
        mode = "class" if self._class_mode else "normal"
        css = answer_document_css(mode, numeric_scale)
        self.answerBrowser.document().setDefaultStyleSheet(css)
        self.sourcesBrowser.document().setDefaultStyleSheet(css)
        self.classModeButton.setText("退出上课模式" if self._class_mode else "上课模式")
        if self._class_mode:
            size_px = max(24, int(round(24 * max(1.0, numeric_scale))))
            self.questionEdit.setStyleSheet(
                f"QPlainTextEdit#questionEdit {{ font-size: {size_px}px; }}"
            )
        else:
            self.questionEdit.setStyleSheet("")
        self._apply_class_mode_visibility()
        self._render_transcript()
        self._render_sources()

    def _apply_fallback_combo(self) -> None:
        model_text = str(getattr(self.manager.config.llm, "model", "") or "未配置")
        self._populating_models = True
        try:
            self.modelCombo.clear()
            self.modelCombo.addItem(f"OpenAI 兼容：{model_text}（回退）", "openai")
            self.modelCombo.setEnabled(False)
            self.modelCombo.setCurrentIndex(0)
        finally:
            self._populating_models = False
        self._update_model_info()

    def _render_model_combo(self, remember_default: bool = True) -> None:
        if self._wb_provider() != "workbuddy":
            self._apply_fallback_combo()
            return
        combo = self.modelCombo
        desired = self._wb_model_id()
        chosen = ""
        self._populating_models = True
        try:
            combo.clear()
            if not self._models:
                combo.addItem("加载模型…" if self._catalog_loading else "暂无可用模型", "")
                combo.setEnabled(False)
                combo.setCurrentIndex(0)
            else:
                for model in self._models:
                    mid = model_id(model)
                    if not mid:
                        continue
                    combo.addItem(model_display_text(model), mid)
                if combo.count() == 0:
                    combo.addItem("暂无可用模型", "")
                    combo.setEnabled(False)
                else:
                    combo.setEnabled(True)
                    index = combo.findData(desired) if desired else -1
                    if index < 0:
                        index = combo.findData("auto")
                    if index < 0:
                        index = 0
                    combo.setCurrentIndex(index)
                    chosen = str(combo.itemData(index) or "")
        finally:
            self._populating_models = False
        if chosen and remember_default and chosen != desired:
            self._set_wb_model_silent(chosen)
        self._update_model_info()

    def _current_model_obj(self) -> Any:
        if not self._models:
            return None
        current = str(self.modelCombo.currentData() or "")
        if not current:
            return None
        for model in self._models:
            if model_id(model) == current:
                return model
        return None

    def _update_model_info(self) -> None:
        if self._wb_provider() != "workbuddy":
            self.modelInfoLabel.setText("回退模式")
            self.modelInfoLabel.setToolTip(FALLBACK_BADGE_TEXT)
            return
        if not self._models:
            if self._catalog_loading:
                self.modelInfoLabel.setText("正在加载模型…")
                self.modelInfoLabel.setToolTip("")
            elif self._catalog_error:
                self.modelInfoLabel.setText("模型列表读取失败")
                self.modelInfoLabel.setToolTip(self._catalog_error)
            else:
                self.modelInfoLabel.setText("暂无可用模型")
                self.modelInfoLabel.setToolTip(self._catalog_error or "")
            return
        model = self._current_model_obj()
        info = model_info_text(model)
        if not info:
            info = "自动选择最优模型" if model_id(model) == "auto" else "积分倍率未提供"
        tip = model_display_text(model) if model is not None else ""
        if self._catalog_error:
            info += " · 刷新失败"
            tip = (tip + "\n" if tip else "") + self._catalog_error
        self.modelInfoLabel.setText(info)
        self.modelInfoLabel.setToolTip(tip)

    def _set_wb_model_silent(self, model_value: str) -> None:
        value = str(model_value or "")
        if self._wb_model_id() == value:
            return
        self._set_wb_attr("model", value)
        self._save_config()
        if getattr(self, "_config_key_cache", None) is not None:
            self._config_key_cache = self._config_key()

    def _on_model_changed(self, index: int) -> None:
        if self._populating_models or self._wb_provider() != "workbuddy":
            return
        mid = str(self.modelCombo.itemData(index) or "")
        if not mid:
            return
        if mid != self._wb_model_id():
            self._set_wb_model_silent(mid)
        self._update_model_info()

    def _refresh_catalog(self, force: bool = False) -> None:
        if self._wb_provider() != "workbuddy":
            self._model_generation += 1
            self._catalog_loading = False
            self._catalog_error = ""
            self._models = []
            self._apply_fallback_combo()
            return
        self._model_generation += 1
        gen = self._model_generation
        self._catalog_loading = True
        self._catalog_error = ""
        self._render_model_combo(remember_default=False)
        wb_copy = copy.deepcopy(self._wb_config())
        llm_copy = copy.deepcopy(self.manager.config.llm)
        worker = WorkBuddyCatalogWorker(
            gen,
            self._storage_root(),
            wb_copy,
            llm_copy,
            region=self._wb_region(),
            account_id=self._wb_account_id(),
            force=bool(force),
        )
        worker.result_ready.connect(self._on_catalog_result, Qt.ConnectionType.QueuedConnection)
        worker.error_ready.connect(self._on_catalog_error, Qt.ConnectionType.QueuedConnection)
        self._catalog_worker = worker
        self._track_worker(worker, [worker.result_ready, worker.error_ready])
        try:
            worker.start()
        except Exception as exc:
            self._on_catalog_error(gen, exc)

    def _on_catalog_result(self, gen: int, models: Any) -> None:
        if gen != self._model_generation or self._wb_provider() != "workbuddy":
            return
        self._catalog_loading = False
        self._catalog_error = ""
        try:
            self._models = [item for item in list(models or []) if model_id(item)]
        except Exception:
            self._models = []
        self._render_model_combo(remember_default=True)

    def _on_catalog_error(self, gen: int, error: Any) -> None:
        if gen != self._model_generation or self._wb_provider() != "workbuddy":
            return
        self._catalog_loading = False
        self._catalog_error = _error_message(error, "获取 WorkBuddy 模型列表失败，请稍后重试。")
        self._render_model_combo(remember_default=not bool(self._models))

    # ---------------------------------------------------------------- credits
    def _effective_account_id(self) -> str:
        aid = self._wb_account_id()
        ids = [account_id_of(acc) for acc in self._credit_accounts if account_id_of(acc)]
        if aid and aid in ids:
            return aid
        if ids:
            return ids[0]
        return aid

    def _update_credits_capsule(self) -> None:
        is_wb = self._wb_provider() == "workbuddy"
        self.creditsCapsuleButton.setVisible(is_wb and not self._class_mode)
        if not is_wb:
            return
        region = self._wb_region()
        prefix = f"WB {region_short(region)}"
        if self._credits_loading:
            text = f"{prefix} · 刷新中…"
            tip = "正在读取 WorkBuddy 积分（只读）"
        elif not self._credit_accounts:
            text = f"{prefix} · 积分 --"
            tip = self._credits_error or "未找到 WorkBuddy 账号；点击查看导入方式。"
        else:
            aid = self._effective_account_id()
            entry = self._credits_by_id.get(aid)
            if isinstance(entry, dict):
                err = str(entry.get("error", "") or "读取失败")
                text = f"{prefix} · 读取失败"
                tip = f"账号 {mask_account_id(aid)}：{err}"
            elif entry is not None and getattr(entry, "total", None) is not None:
                text = f"{prefix} · {format_credit(getattr(entry, 'total'))}"
                tip = f"账号 {mask_account_id(aid)} · 积分只读提示；点击查看明细"
                if self._credits_error:
                    tip += f"（{self._credits_error}）"
            elif self._credits_error:
                text = f"{prefix} · 读取失败"
                tip = self._credits_error
            else:
                text = f"{prefix} · 积分 --"
                tip = f"账号 {mask_account_id(aid)} 暂无积分数据"
        self.creditsCapsuleButton.setText(text)
        self.creditsCapsuleButton.setToolTip(tip)

    def _sync_credits_popover(self) -> None:
        pop = self._credits_popover
        if pop is None:
            return
        try:
            pop.set_region(self._wb_region())
            pop.set_accounts(list(self._credit_accounts))
            pop.set_credits(dict(self._credits_by_id))
            pop.set_selected_account(self._effective_account_id())
            pop.set_loading(bool(self._credits_loading))
            pop.set_error(str(self._credits_error or ""))
            pop.set_updated(self._credits_fetched_at_ms)
        except Exception:
            pass

    def _open_credits_popover(self) -> None:
        if self._wb_provider() != "workbuddy":
            self.settingsRequested.emit()
            return
        pop = self._credits_popover
        if pop is None:
            try:
                pop = CreditsPopover(self)
            except Exception as exc:
                self._set_notice_status(f"无法打开积分面板：{_error_message(exc, type(exc).__name__)}")
                return
            pop.accountSelected.connect(self._on_popover_account_selected)
            pop.regionRequested.connect(self._on_popover_region_requested)
            pop.refreshRequested.connect(self._on_popover_refresh_requested)
            pop.manageRequested.connect(self._on_popover_manage_requested)
            pop.loginRequested.connect(self._on_popover_login_requested)
            self._credits_popover = pop
        self._sync_credits_popover()
        try:
            pop.show()
            pop.raise_()
            pop.activateWindow()
        except Exception:
            pass

    def _on_popover_account_selected(self, region: str, account_id: str) -> None:
        if self._wb_provider() != "workbuddy":
            return
        new_region = normalize_region(region or self._wb_region())
        new_account = str(account_id or "")
        if new_region == self._wb_region() and new_account == self._wb_account_id():
            return
        self._set_wb_attr("region", new_region)
        self._set_wb_attr("account_id", new_account)
        self._save_config()
        self._after_account_or_region_changed()

    def _on_popover_region_requested(self, region: str) -> None:
        if self._wb_provider() != "workbuddy":
            return
        new_region = normalize_region(region)
        if new_region == self._wb_region():
            return
        self._set_wb_attr("region", new_region)
        self._set_wb_attr("account_id", "")
        self._save_config()
        self._after_account_or_region_changed()

    def _on_popover_refresh_requested(self) -> None:
        if self._wb_provider() != "workbuddy":
            return
        self._refresh_credits()

    def _on_popover_manage_requested(self) -> None:
        pop = self._credits_popover
        if pop is not None:
            try:
                pop.close()
            except Exception:
                pass
        self.settingsRequested.emit()

    def _on_popover_login_requested(self) -> None:
        if self._wb_provider() != "workbuddy":
            return
        if self._wb_region() != "cn":
            self._set_notice_status(
                "扫码登录目前仅支持国内 CN 账号；请先在积分面板切换到 CN，或到设置中使用 vault/JSON 导入。"
            )
            return
        pop = self._credits_popover
        if pop is not None:
            try:
                pop.close()
            except Exception:
                pass
        self._open_wb_login_dialog()

    def _open_wb_login_dialog(self) -> None:
        dialog = self._wb_login_dialog
        if dialog is not None:
            try:
                if dialog.isVisible():
                    dialog.raise_()
                    dialog.activateWindow()
                    self.loginDialogOpened.emit()
                    return
            except Exception:
                pass
            try:
                dialog.shutdown()
            except Exception:
                pass
            self._wb_login_dialog = None
        try:
            dialog = WorkBuddyLoginDialog(self._storage_root(), self, poll_interval=2.0)
        except Exception as exc:
            self._set_notice_status(
                f"无法打开扫码登录：{_error_message(exc, type(exc).__name__)}"
            )
            return
        dialog.accountAdded.connect(self._on_wb_login_account_added)
        dialog.finished.connect(
            lambda _result, d=dialog: self._on_wb_login_dialog_finished(d)
        )
        self._wb_login_dialog = dialog
        try:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
        except Exception as exc:
            self._wb_login_dialog = None
            self._set_notice_status(
                f"无法打开扫码登录：{_error_message(exc, type(exc).__name__)}"
            )
            return
        self.loginDialogOpened.emit()

    def _on_wb_login_dialog_finished(self, dialog: Any) -> None:
        if self._wb_login_dialog is dialog:
            self._wb_login_dialog = None
            try:
                dialog.accountAdded.disconnect(self._on_wb_login_account_added)
            except Exception:
                pass

    def close_wb_login_dialog(self) -> None:
        dialog = self._wb_login_dialog
        self._wb_login_dialog = None
        if dialog is None:
            return
        try:
            dialog.accountAdded.disconnect(self._on_wb_login_account_added)
        except Exception:
            pass
        try:
            dialog.shutdown()
        except Exception:
            pass

    def _on_wb_login_account_added(self, account: Any) -> None:
        if self._wb_login_dialog is None:
            return
        sender = self.sender()
        if sender is not None and sender is not self._wb_login_dialog:
            return
        account_id = str(getattr(account, "account_id", "") or "").strip()
        name = str(account_label(account) if account is not None else "").strip()
        name = name or account_id or "WorkBuddy 账号"
        self._set_wb_attr("region", "cn")
        if account_id:
            self._set_wb_attr("account_id", account_id)
        saved = self._save_config()
        self._after_account_or_region_changed()
        if saved:
            self.workbuddyAccountLoggedIn.emit("cn", account_id)
            self._set_notice_status(f"已扫码添加并选中账号「{name}」")
        else:
            self._set_notice_status(
                self._save_error or "保存账号选择失败，请检查数据目录权限后重试。"
            )

    def _after_account_or_region_changed(self) -> None:
        self._config_key_cache = self._config_key()
        self._apply_provider_ui()
        if self._wb_provider() == "workbuddy":
            self._refresh_catalog(force=False)
            self._refresh_credits()

    def _refresh_credits(self) -> None:
        self._credits_timer.stop()
        if self._wb_provider() != "workbuddy":
            self._credits_generation += 1
            self._credits_loading = False
            self._credits_error = ""
            self._credit_accounts = []
            self._credits_by_id = {}
            self._credits_fetched_at_ms = None
            self._update_credits_capsule()
            self._sync_credits_popover()
            return
        self._credits_generation += 1
        gen = self._credits_generation
        region = self._wb_region()
        self._credits_loading = True
        self._credits_error = ""
        self._credits_by_id = {}
        self._credits_last_attempt = time.monotonic()
        accounts: list[Any] = []
        backend = _workbuddy_backend()
        if backend is None:
            self._credits_error = "WorkBuddy 模块暂不可用"
        else:
            try:
                raw_accounts = backend.list_accounts(
                    self._storage_root(), self._vault_dir_arg(), auto_import=True
                )
            except Exception as exc:
                self._credits_error = (
                    "读取 WorkBuddy 账号失败："
                    + _error_message(exc, type(exc).__name__)
                )
                raw_accounts = []
            for account in raw_accounts or []:
                try:
                    account_region = normalize_region(getattr(account, "region", "cn") or "cn")
                except Exception:
                    account_region = "cn"
                if account_region == region:
                    accounts.append(account)
        self._credit_accounts = accounts
        account_ids = [account_id_of(acc) for acc in accounts if account_id_of(acc)]
        if self._credits_error or not account_ids:
            self._credits_loading = False
            self._update_credits_capsule()
            self._sync_credits_popover()
            self._reschedule_credits()
            return
        worker = WorkBuddyCreditsWorker(
            gen,
            self._storage_root(),
            copy.deepcopy(self._wb_config()),
            copy.deepcopy(self.manager.config.llm),
            region=region,
            account_ids=account_ids,
        )
        worker.result_ready.connect(self._on_credits_result, Qt.ConnectionType.QueuedConnection)
        worker.error_ready.connect(self._on_credits_error, Qt.ConnectionType.QueuedConnection)
        self._credits_worker = worker
        self._track_worker(worker, [worker.result_ready, worker.error_ready])
        self._update_credits_capsule()
        self._sync_credits_popover()
        try:
            worker.start()
        except Exception as exc:
            self._on_credits_error(gen, exc)

    def _on_credits_result(self, gen: int, results: Any) -> None:
        if gen != self._credits_generation:
            return
        self._credits_loading = False
        self._credits_error = ""
        try:
            data = dict(results or {})
        except Exception:
            data = {}
        self._credits_by_id = {}
        latest_ms = 0
        for account in self._credit_accounts:
            aid = account_id_of(account)
            if not aid:
                continue
            entry = data.get(aid)
            if entry is None:
                entry = {"error": "未返回积分数据"}
            self._credits_by_id[aid] = entry
            fetched = getattr(entry, "fetched_at_ms", None)
            if isinstance(fetched, (int, float)) and not isinstance(fetched, bool) and fetched > 0:
                value = int(fetched)
                if value < 100000000000:
                    value *= 1000
                latest_ms = max(latest_ms, value)
        if latest_ms:
            self._credits_fetched_at_ms = latest_ms
        self._update_credits_capsule()
        self._sync_credits_popover()
        self._reschedule_credits()

    def _on_credits_error(self, gen: int, error: Any) -> None:
        if gen != self._credits_generation:
            return
        self._credits_loading = False
        self._credits_error = _error_message(error, "读取 WorkBuddy 积分失败，请稍后重试。")
        self._credits_by_id = {}
        self._update_credits_capsule()
        self._sync_credits_popover()
        self._reschedule_credits()

    def _reschedule_credits(self) -> None:
        if self._wb_provider() != "workbuddy":
            return
        try:
            minutes = float(getattr(self._wb_config(), "credits_refresh_minutes", 5) or 5)
        except (TypeError, ValueError):
            minutes = 5.0
        if minutes <= 0:
            minutes = 5.0
        interval_ms = int(max(0.005, minutes) * 60000)
        self._credits_timer.start(interval_ms)

    def _on_credits_timer(self) -> None:
        if self._wb_provider() != "workbuddy":
            return
        self._refresh_credits()

    # ----------------------------------------------------- config / context hooks
    def on_config_changed(self) -> None:
        old = getattr(self, "_config_key_cache", None)
        new = self._config_key()
        self._apply_provider_ui()
        self._update_talk_hint()
        if new[0] != "workbuddy":
            self._model_generation += 1
            self._catalog_loading = False
            self._catalog_error = ""
            self._models = []
            self._credits_timer.stop()
            self._apply_fallback_combo()
            self._refresh_credits()
            self._config_key_cache = new
            self._apply_provider_ui()
            self._update_talk_hint()
            self._sync_action_states()
            return
        catalog_affected = (
            old is None
            or old[0] != "workbuddy"
            or old[1] != new[1]
            or old[2] != new[2]
            or old[3] != new[3]
        )
        if catalog_affected:
            self._refresh_catalog(force=False)
        elif old[4] != new[4]:
            if self._models:
                self._render_model_combo(remember_default=True)
            else:
                self._refresh_catalog(force=False)
        else:
            if self._models:
                self._render_model_combo(remember_default=False)
            elif not self._catalog_loading:
                self._refresh_catalog(force=False)
        self._refresh_credits()
        self._config_key_cache = new
        self._apply_provider_ui()
        self._update_talk_hint()
        self._sync_action_states()

    def _stop_active_for_context_change(self) -> None:
        self._conversation_generation += 1
        self._request_generation += 1
        self._active_request_generation = -1
        self._model_generation += 1
        self._credits_generation += 1
        self._talk_generation += 1
        self._request_active = False
        self._request_state = "idle"
        self.state = "ready"
        self._stop_requested = False
        self._request_started = 0.0
        self._current_text = ""
        self._last_render_time = 0.0
        self._credits_loading = False
        for timer in (
            self._tick_timer,
            self._render_timer,
            self._copy_timer,
            self._stop_fallback_timer,
            self._credits_timer,
        ):
            try:
                timer.stop()
            except Exception:
                pass
        for name in ("_llm_worker", "_search_worker", "_catalog_worker", "_credits_worker"):
            worker = getattr(self, name, None)
            if worker is None:
                continue
            setattr(self, name, None)
            try:
                worker.cancel()
            except Exception:
                pass
        self._stop_asr_and_recording()
        self._hide_banners()

    def set_context(self, manager: ConfigManager, paths: StoragePaths) -> None:
        self._stop_active_for_context_change()
        self.close_wb_login_dialog()
        pop = self._credits_popover
        self._credits_popover = None
        if pop is not None:
            try:
                pop.close()
                pop.deleteLater()
            except Exception:
                pass
        self.manager = manager
        self.paths = paths
        self._store_obj = None
        self._workspace = None
        self._workspace_id = ""
        self._conversation = None
        self._attachment_paths = []
        self._workspace_files = {}
        self._folder_ok = False
        self._populating_workspaces = False
        self._populating_convs = False
        self._populating_files = False
        self._models = []
        self._catalog_loading = False
        self._catalog_error = ""
        self._populating_models = False
        self._credit_accounts = []
        self._credits_by_id = {}
        self._credits_loading = False
        self._credits_error = ""
        self._credits_fetched_at_ms = None
        self._credits_last_attempt = 0.0
        self._config_key_cache = None
        self._last_persisted_selection = None
        self._save_error = ""
        self._reset_conversation_data()
        self._reset_to_ready()
        self._apply_provider_ui()
        self._reload_workspaces(restore_last=True)
        if self._wb_provider() == "workbuddy":
            self._refresh_catalog(force=False)
            self._refresh_credits()
        else:
            self._apply_fallback_combo()
            self._update_credits_capsule()
        self._update_talk_hint()
        self._update_attachment_ui()
        self._render_transcript()
        self._render_sources()
        self._sync_action_states()
        self._update_tick_timer()
        self._config_key_cache = self._config_key()

    # -------------------------------------------------------- state / counters
    def _set_state(self, value: str) -> None:
        self.state = str(value or "ready")

    def _reset_to_ready(self) -> None:
        self.statusLabel.setText("就绪")
        self.elapsedLabel.setText("真实耗时 —")
        self._request_active = False
        self._request_state = "idle"
        self._set_state("ready")

    def _set_notice_status(self, text: str) -> None:
        self.statusLabel.setText(str(text or ""))
        self.elapsedLabel.setText("真实耗时 —")

    def _hide_banners(self) -> None:
        self.continueBar.clear_message()
        self.errorBar.clear_message()

    def _has_assistant_text(self) -> bool:
        for entry in reversed(self._display):
            if entry.get("role") == "assistant" and str(entry.get("text", "") or "").strip():
                return True
        return bool(str(self._current_text or "").strip()) and bool(self._request_active)

    def _sync_action_states(self) -> None:
        busy = bool(self._request_active)
        rec = bool(self._recording)
        recognizing = bool(self._recognizing)
        self.sendButton.setEnabled((not busy) and (not rec) and (not recognizing))
        self.talkButton.setEnabled((not busy) and (not recognizing))
        self.stopButton.setEnabled(busy)
        self.copyButton.setEnabled(self._has_assistant_text())
        self.newChatButton.setEnabled(True)
        self.sidebarNewChatButton.setEnabled(True)
        try:
            self.questionEdit.setReadOnly(busy)
        except Exception:
            pass

    def _update_tick_timer(self) -> None:
        active = (
            bool(self._recording)
            or bool(self._recognizing)
            or (bool(self._request_active) and self._request_state in ("thinking", "generating", "stopping"))
            or self.state == "stopping"
        )
        if active:
            if not self._tick_timer.isActive():
                self._tick_timer.start(100)
        else:
            self._tick_timer.stop()

    def _on_bar_action(self, action: str) -> None:
        if action == "continue":
            self.continue_generation()
        elif action == "retry":
            self.retry_last_error()
        elif action == "settings":
            self.settingsRequested.emit()

    # ----------------------------------------------------------- chat sending
    def _append_display(self, role: str, text: str = "", **extra: Any) -> int:
        entry: dict[str, Any] = {"role": str(role), "text": str(text or "")}
        entry.update(extra)
        self._display.append(entry)
        return len(self._display) - 1

    def _append_history_assistant(self, text: str) -> None:
        content = str(text or "")
        if not content.strip():
            return
        if (
            self._history
            and self._history[-1].get("role") == "assistant"
            and self._history[-1].get("content") == content
        ):
            return
        self._history.append({"role": "assistant", "content": content})

    def _history_tail(self, max_history: int) -> list[dict[str, str]]:
        if max_history <= 0:
            return []
        tail: list[dict[str, str]] = []
        for item in self._history[-max_history:]:
            role = str(item.get("role", "") or "")
            if role in ("user", "assistant"):
                tail.append({"role": role, "content": str(item.get("content", "") or "")})
        return tail

    def _build_messages(self, history_slice: list[dict[str, str]], user_text: str) -> list[dict[str, str]]:
        cfg = self.manager.config.llm
        try:
            return build_messages(cfg.system_prompt, history_slice, user_text)
        except Exception:
            messages: list[dict[str, str]] = [
                {"role": "system", "content": str(getattr(cfg, "system_prompt", "") or "")}
            ]
            for item in history_slice:
                messages.append({"role": str(item.get("role", "user")), "content": str(item.get("content", "") or "")})
            messages.append({"role": "user", "content": str(user_text or "")})
            return messages

    def _display_to_message(self, entry: dict[str, Any]) -> dict[str, Any]:
        role = str(entry.get("role", "") or "")
        if role == "user":
            message: dict[str, Any] = {"role": "user", "content": str(entry.get("text", "") or "")}
            api_content = entry.get("api_content")
            if isinstance(api_content, str):
                message["api_content"] = api_content
            names = [str(name) for name in (entry.get("attachments") or []) if str(name)]
            if names:
                message["attachments"] = names
            kind = str(entry.get("kind", "") or "")
            if kind:
                message["kind"] = kind
            return message
        message = {"role": "assistant", "content": str(entry.get("text", "") or "")}
        message["sources"] = [_source_dict(item) for item in (entry.get("sources") or [])]
        message["source_notice"] = str(entry.get("source_notice", "") or "")
        usage = _coerce_credit(entry.get("usage_credit"))
        message["usage_credit"] = usage
        message["model"] = str(entry.get("model", "") or "")
        message["status"] = str(entry.get("status", "") or "")
        message["note"] = str(entry.get("note", "") or "")
        return message

    def _ensure_conversation_for_send(self, question: str) -> bool:
        if self._conversation is not None:
            return False
        store = self._store()
        if store is None or not self._workspace_id:
            return False
        title = (str(question or "").strip()[:24] or "新对话")
        conv = None
        try:
            conv = store.new_conversation(self._workspace_id, title=title)
        except Exception:
            try:
                backend = _workspaces_backend()
                conv = backend.Conversation(
                    id="",
                    workspace_id=self._workspace_id,
                    title=title,
                    messages=[],
                )
            except Exception:
                conv = None
        if conv is None:
            return False
        self._conversation = conv
        self.conversationTitleLabel.setText(str(getattr(conv, "title", "") or title))
        return True

    def _refresh_conversation_list_only(self) -> None:
        store = self._store()
        if store is None or not self._workspace_id:
            return
        try:
            summaries = list(store.list_conversations(self._workspace_id))
        except Exception:
            return
        current_id = str(getattr(self._conversation, "id", "") or "")
        self._populating_convs = True
        try:
            self.conversationList.clear()
            target_row = -1
            for index, summary in enumerate(summaries):
                sid = str(getattr(summary, "id", "") or "")
                title = str(getattr(summary, "title", "") or "新对话")
                count = int(getattr(summary, "message_count", 0) or 0)
                item = QListWidgetItem(f"{title} · {count}" if count else title)
                item.setData(Qt.ItemDataRole.UserRole, sid)
                item.setToolTip(str(getattr(summary, "preview", "") or ""))
                self.conversationList.addItem(item)
                if sid and sid == current_id:
                    target_row = index
            if target_row >= 0:
                self.conversationList.setCurrentRow(target_row)
            else:
                self.conversationList.clearSelection()
        finally:
            self._populating_convs = False

    def _save_conversation(self) -> None:
        conv = self._conversation
        store = self._store()
        if conv is None or store is None:
            return
        try:
            conv.messages = [
                self._display_to_message(entry)
                for entry in self._display
                if entry.get("role") in ("user", "assistant")
            ]
        except Exception:
            pass
        try:
            store.save_conversation(conv)
        except Exception as exc:
            self._save_error = f"保存会话失败：{_error_message(exc, type(exc).__name__)}"
            return
        self._refresh_conversation_list_only()
        self._persist_workspace_selection()

    def _result_model_label(self) -> str:
        provider = str(getattr(self, "_active_provider", "") or self._wb_provider())
        if provider == "openai":
            return str(getattr(self.manager.config.llm, "model", "") or "")
        desired = self._wb_model_id()
        for model in self._models:
            if desired and model_id(model) == desired:
                try:
                    return str(getattr(model, "name", "") or "") or desired
                except Exception:
                    return desired
        obj = self._current_model_obj()
        if obj is not None:
            try:
                return str(getattr(obj, "name", "") or "") or model_id(obj)
            except Exception:
                return model_id(obj)
        return desired or "auto"

    def _write_assistant_entry(
        self,
        index: int,
        text: str,
        *,
        status: str = "ok",
        note: str = "",
        usage_credit: float | None = None,
        model_used: str = "",
    ) -> int:
        if (
            isinstance(index, int)
            and 0 <= index < len(self._display)
            and self._display[index].get("role") == "assistant"
        ):
            entry = self._display[index]
            entry["text"] = str(text or "")
            entry["status"] = status
            entry["note"] = note
            entry["usage_credit"] = usage_credit
            entry["model"] = model_used
            entry.setdefault("sources", [])
            entry.setdefault("source_notice", "")
            return index
        return self._append_display(
            "assistant",
            str(text or ""),
            status=status,
            note=note,
            usage_credit=usage_credit,
            model=model_used,
            sources=[],
            source_notice="",
        )

    def _send(self) -> None:
        if self._request_active or self._recognizing or self._recording:
            return
        text = self.questionEdit.toPlainText().strip()
        if not text:
            self._set_notice_status("请输入问题后再发送。")
            self.questionEdit.setFocus()
            return
        attachments: list[Any] = []
        context_block = ""
        self._clear_attach_notice()
        if self._attachment_paths:
            try:
                attachments, context_block = self._selected_attachments()
            except Exception as exc:
                message = _error_message(exc, "读取附加文件失败，请检查文件后重试。")
                self._show_attach_notice(message)
                self._set_notice_status(message)
                self.questionEdit.setFocus()
                return
        cfg = self.manager.config
        try:
            max_history = max(0, int(getattr(cfg.llm, "max_history_messages", 12) or 0))
        except (TypeError, ValueError):
            max_history = 12
        history_slice = self._history_tail(max_history)
        self._conversation_generation += 1
        self._search_generation = self._conversation_generation
        self._search_question = text
        self._search_target_index = -1
        self._last_question = text
        self._failed_context = None
        self._hide_banners()
        self.questionEdit.clear()
        attachment_names = [
            str(getattr(item, "name", "") or getattr(item, "rel_path", "") or "")
            for item in attachments
        ]
        attachment_names = [name for name in attachment_names if name]
        self._append_display("user", text, attachments=attachment_names)
        api_content = text
        if context_block:
            api_content = text + "\n\n" + context_block
        self._display[-1]["api_content"] = api_content
        messages = self._build_messages(history_slice, api_content)
        self._history.append({"role": "user", "content": api_content})
        self._last_messages = copy.deepcopy(messages)
        self._ensure_conversation_for_send(text)
        self._save_conversation()
        self._append_display("assistant", "")
        self._current_assistant_index = len(self._display) - 1
        self._current_text = ""
        self._request_generation += 1
        self.state = "thinking"
        self._launch_request(self._request_generation, self._wb_provider())

    def _launch_request(self, gen: int, provider: str) -> None:
        self._active_provider = provider
        self._active_request_generation = gen
        self._request_active = True
        self._request_state = "thinking"
        self._set_state("thinking")
        self._request_started = time.monotonic()
        self._stop_requested = False
        self._last_render_time = 0.0
        self._hide_banners()
        self._status_thinking()
        self._render_transcript()
        self._sync_action_states()
        self._update_tick_timer()
        try:
            if provider == "workbuddy":
                worker = WorkBuddyChatWorker(
                    gen,
                    self._storage_root(),
                    copy.deepcopy(self._wb_config()),
                    copy.deepcopy(self.manager.config.llm),
                    copy.deepcopy(self._last_messages),
                    region=self._wb_region(),
                    account_id=self._wb_account_id(),
                    model=self._wb_model_id(),
                )
            else:
                api_key = self.manager.get_llm_api_key()
                worker = LLMWorker(
                    gen,
                    copy.deepcopy(self.manager.config.llm),
                    api_key,
                    copy.deepcopy(self._last_messages),
                )
            worker.first_token.connect(self._on_first_token, Qt.ConnectionType.QueuedConnection)
            worker.delta.connect(self._on_delta, Qt.ConnectionType.QueuedConnection)
            worker.result_ready.connect(self._on_llm_result, Qt.ConnectionType.QueuedConnection)
            worker.error_ready.connect(self._on_llm_error, Qt.ConnectionType.QueuedConnection)
            self._llm_worker = worker
            self._track_worker(worker, [worker.result_ready, worker.error_ready])
            worker.start()
        except Exception as exc:
            self._on_llm_error(gen, exc)

    def _status_thinking(self) -> None:
        self.statusLabel.setText("思考中 · 0.0s")
        self.elapsedLabel.setText("真实耗时 0.0s")

    def _status_generating(self) -> None:
        elapsed = max(0.0, time.monotonic() - self._request_started)
        self.statusLabel.setText(f"正在生成 · {elapsed:.1f}s")
        self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")

    def _status_stopping(self) -> None:
        elapsed = max(0.0, time.monotonic() - self._request_started)
        self.statusLabel.setText(f"正在停止 · {elapsed:.1f}s")
        self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")

    def _on_first_token(self, gen: int) -> None:
        if gen != self._active_request_generation or not self._request_active:
            return
        if self.state == "stopping" or self._stop_requested:
            return
        if self._request_state == "thinking":
            self._request_state = "generating"
            self._set_state("generating")
        self._status_generating()
        self._schedule_render()
        self._sync_action_states()
        self._update_tick_timer()

    def _on_delta(self, gen: int, chunk: str) -> None:
        if gen != self._active_request_generation or not self._request_active:
            return
        if self.state == "stopping" or self._stop_requested:
            return
        if self._request_state == "thinking":
            self._request_state = "generating"
            self._set_state("generating")
            self._status_generating()
        text_chunk = str(chunk or "")
        if not text_chunk:
            return
        self._current_text += text_chunk
        self._schedule_render()

    def _flush_render(self) -> None:
        self._render_timer.stop()
        self._last_render_time = time.monotonic()
        if self._conversation is None and not self._display:
            return
        if (
            isinstance(self._current_assistant_index, int)
            and 0 <= self._current_assistant_index < len(self._display)
            and self._display[self._current_assistant_index].get("role") == "assistant"
        ):
            self._display[self._current_assistant_index]["text"] = self._current_text
        self._render_transcript()

    def _schedule_render(self) -> None:
        elapsed = time.monotonic() - self._last_render_time
        if elapsed >= 0.05:
            self._flush_render()
            return
        self._render_timer.start(max(1, int((0.05 - elapsed) * 1000)))

    def _on_llm_result(self, gen: int, result: Any) -> None:
        if gen != self._active_request_generation or not self._request_active:
            return
        final_text = str(getattr(result, "text", "") or "")
        finish_reason = str(getattr(result, "finish_reason", "") or "stop")
        timed_out = bool(getattr(result, "timed_out", False)) or finish_reason == "timeout"
        cancelled = bool(getattr(result, "cancelled", False)) or finish_reason == "cancelled"
        elapsed = float(getattr(result, "elapsed_seconds", 0) or 0)
        if elapsed <= 0:
            elapsed = max(0.0, time.monotonic() - self._request_started)
        text = final_text or self._current_text
        self._current_text = text
        self._render_timer.stop()
        self._stop_fallback_timer.stop()
        self._last_render_time = time.monotonic()
        usage_credit = _coerce_credit(getattr(result, "usage_credit", None))
        stop_requested = bool(self._stop_requested) or self.state == "stopping"
        if cancelled or stop_requested:
            self._finish_stopped(text, elapsed, usage_credit=usage_credit)
            return
        model_used = str(getattr(result, "model", "") or "") or self._result_model_label()
        idx = self._current_assistant_index
        self._request_active = False
        self._active_request_generation = -1
        self._stop_requested = False
        if timed_out:
            self._request_state = "timed_out"
            self._set_state("ready")
            self._last_partial = text
            self._failed_context = None
            note = "已超时，以上为部分回答" if text.strip() else "已超时，未收到回答内容"
            idx = self._write_assistant_entry(
                idx, text, status="timeout", note=note, usage_credit=usage_credit, model_used=model_used
            )
            self._append_history_assistant(text)
            self.statusLabel.setText(f"已超时 · 用时 {elapsed:.1f}s")
            self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
            self.errorBar.clear_message()
            self.errorBar.set_button_visible("settings", False)
            if text.strip():
                self.continueBar.set_message("已超时，以上为部分回答")
            else:
                self.continueBar.set_message("已超时，未收到回答内容，可点击继续重试。")
        else:
            self._request_state = "ready"
            self._set_state("ready")
            self._failed_context = None
            is_length = finish_reason == "length"
            status = "partial" if is_length else "ok"
            note = "回答达到长度上限，可继续生成。" if is_length else ""
            idx = self._write_assistant_entry(
                idx, text, status=status, note=note, usage_credit=usage_credit, model_used=model_used
            )
            self._append_history_assistant(text)
            self.statusLabel.setText(f"就绪 · 用时 {elapsed:.1f}s")
            self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
            self.errorBar.clear_message()
            self.errorBar.set_button_visible("settings", False)
            if is_length:
                self.continueBar.set_message("回答达到长度上限，可点击继续生成。")
            else:
                self._hide_banners()
        self._sync_action_states()
        self._update_tick_timer()
        self._render_transcript()
        self._render_sources()
        self._save_conversation()
        self._start_search_for(idx, self._last_question)
        if self._wb_provider() == "workbuddy":
            self._refresh_credits()

    def _on_llm_error(self, gen: int, error: Any) -> None:
        if gen != self._active_request_generation or not self._request_active:
            return
        message = _error_message(error, "模型请求失败，请稍后重试。")
        code = str(getattr(error, "code", "") or "")
        try:
            attempts = int(getattr(error, "attempts", 1) or 1)
        except (TypeError, ValueError):
            attempts = 1
        partial = str(getattr(error, "partial_text", "") or "") or self._current_text
        elapsed = float(getattr(error, "elapsed_seconds", 0) or 0)
        if elapsed <= 0:
            elapsed = max(0.0, time.monotonic() - self._request_started)
        self._render_timer.stop()
        self._stop_fallback_timer.stop()
        self._last_render_time = time.monotonic()
        if self._stop_requested or self.state == "stopping" or code.strip().lower() in ("cancelled", "canceled"):
            self._finish_stopped(partial, elapsed)
            return
        idx = self._current_assistant_index
        if not (isinstance(idx, int) and 0 <= idx < len(self._display) and self._display[idx].get("role") == "assistant"):
            idx = self._append_display("assistant", "")
            self._current_assistant_index = idx
        entry = self._display[idx]
        entry["text"] = partial
        entry["status"] = "error"
        entry["note"] = message
        self._current_text = partial
        self._append_history_assistant(partial)
        self._request_active = False
        self._active_request_generation = -1
        self._stop_requested = False
        self._request_state = "error"
        self._set_state("ready")
        self._failed_context = {
            "question": self._last_question,
            "messages": copy.deepcopy(self._last_messages),
            "had_partial": bool(partial.strip()),
            "assistant_index": idx,
            "partial": partial,
            "code": code,
        }
        retried = max(0, attempts - 1)
        self.errorBar.set_message(f"{message}（已重试 {retried} 次）")
        lowered = (code + " " + message).lower()
        show_settings = any(
            token in lowered
            for token in (
                "auth",
                "key",
                "401",
                "403",
                "forbidden",
                "unauthorized",
                "no_account",
                "exhausted",
                "配置",
            )
        )
        try:
            self.errorBar.set_button_visible("retry", True)
            self.errorBar.set_button_visible("settings", show_settings)
        except Exception:
            pass
        self.continueBar.clear_message()
        self.statusLabel.setText("错误")
        self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
        self._sync_action_states()
        self._update_tick_timer()
        self._render_transcript()
        self._render_sources()
        self._save_conversation()
        self._start_search_for(idx, self._last_question)

    # --------------------------------------------------- stop / continue / retry
    def _finish_stopped(self, text: str, elapsed: float, usage_credit: float | None = None) -> None:
        if not self._request_active:
            return
        final_text = str(text or "")
        self._current_text = final_text
        self._render_timer.stop()
        self._stop_fallback_timer.stop()
        self._last_render_time = time.monotonic()
        self._request_active = False
        self._active_request_generation = -1
        self._stop_requested = False
        self._request_state = "stopped"
        self._set_state("ready")
        self._last_partial = final_text
        self._failed_context = None
        idx = self._current_assistant_index
        if usage_credit is None and isinstance(idx, int) and 0 <= idx < len(self._display):
            usage_credit = _coerce_credit(self._display[idx].get("usage_credit"))
        note = "已停止生成，以上为部分回答" if final_text.strip() else "已停止生成"
        idx = self._write_assistant_entry(
            idx, final_text, status="stopped", note=note, usage_credit=usage_credit, model_used=self._result_model_label()
        )
        self._append_history_assistant(final_text)
        self._hide_banners()
        self.statusLabel.setText("已停止")
        self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
        self._sync_action_states()
        self._update_tick_timer()
        self._render_transcript()
        self._render_sources()
        self._save_conversation()
        self._start_search_for(idx, self._last_question)

    def stop_generation(self) -> None:
        if not self._request_active or self.state == "stopping":
            return
        self._stop_requested = True
        self._set_state("stopping")
        self._status_stopping()
        worker = self._llm_worker
        if worker is not None:
            try:
                worker.cancel()
            except Exception:
                pass
        self._stop_fallback_timer.start(1500)
        self._sync_action_states()
        self._update_tick_timer()
        self._schedule_render()

    def _on_stop_fallback(self) -> None:
        if not self._request_active or not self._stop_requested:
            return
        elapsed = max(0.0, time.monotonic() - self._request_started)
        self._finish_stopped(self._current_text, elapsed)

    def continue_generation(self) -> None:
        if self._request_active or self._recognizing or self._recording:
            return
        try:
            max_history = max(0, int(getattr(self.manager.config.llm, "max_history_messages", 12) or 0))
        except (TypeError, ValueError):
            max_history = 12
        history_slice = self._history_tail(max_history)
        partial = str(self._last_partial or "")
        if not history_slice or history_slice[-1].get("role") != "assistant":
            if partial:
                history_slice = [
                    {"role": "user", "content": str(self._last_question or "")},
                    {"role": "assistant", "content": partial},
                ]
                last = self._history[-1] if self._history else None
                if not last or last.get("role") != "assistant" or last.get("content") != partial:
                    self._append_history_assistant(partial)
        messages = self._build_messages(history_slice, CONTINUATION_PROMPT)
        self._history.append({"role": "user", "content": CONTINUATION_PROMPT})
        self._append_display("user", CONTINUATION_PROMPT, kind="continuation")
        self._append_display("assistant", "")
        self._current_assistant_index = len(self._display) - 1
        self._current_text = ""
        self._failed_context = None
        self._last_messages = copy.deepcopy(messages)
        self._hide_banners()
        self._request_generation += 1
        self._ensure_conversation_for_send(self._last_question or "继续生成")
        self._save_conversation()
        self._launch_request(self._request_generation, self._wb_provider())

    def retry_last_error(self) -> None:
        if self._request_active or self._recognizing or self._recording:
            return
        context = self._failed_context
        if not isinstance(context, dict):
            return
        question = str(context.get("question") or self._last_question or "")
        had_partial = bool(context.get("had_partial"))
        try:
            max_history = max(0, int(getattr(self.manager.config.llm, "max_history_messages", 12) or 0))
        except (TypeError, ValueError):
            max_history = 12
        if had_partial:
            partial = str(context.get("partial") or "")
            old_index = context.get("assistant_index", -1)
            if (
                not partial
                and isinstance(old_index, int)
                and 0 <= old_index < len(self._display)
                and self._display[old_index].get("role") == "assistant"
            ):
                partial = str(self._display[old_index].get("text", "") or "")
            if partial:
                last = self._history[-1] if self._history else None
                if not last or last.get("role") != "assistant" or last.get("content") != partial:
                    self._append_history_assistant(partial)
            history_slice = self._history_tail(max_history)
            if max_history <= 0 and partial:
                history_slice = [{"role": "assistant", "content": partial}]
            messages = self._build_messages(history_slice, question)
            self._history.append({"role": "user", "content": question})
            self._append_display("user", question)
            self._append_display("assistant", "")
            self._current_assistant_index = len(self._display) - 1
        else:
            messages = copy.deepcopy(context.get("messages") or [])
            index = context.get("assistant_index", -1)
            if not (
                isinstance(index, int)
                and 0 <= index < len(self._display)
                and self._display[index].get("role") == "assistant"
            ):
                self._append_display("assistant", "")
                index = len(self._display) - 1
            entry = self._display[index]
            entry["text"] = ""
            entry["status"] = ""
            entry["note"] = ""
            entry["sources"] = []
            entry["source_notice"] = ""
            entry["sources_state"] = ""
            entry["usage_credit"] = None
            entry["model"] = ""
            self._current_assistant_index = index
        self._current_text = ""
        self._last_question = question
        self._failed_context = None
        self._last_messages = copy.deepcopy(messages)
        self._hide_banners()
        self._request_generation += 1
        self._launch_request(self._request_generation, self._wb_provider())

    # --------------------------------------------------------------- search flow
    def _start_search_for(self, target_index: int, question: str) -> None:
        query = str(question or "").strip()
        if not query:
            return
        if not isinstance(target_index, int) or not (0 <= target_index < len(self._display)):
            return
        if self._display[target_index].get("role") != "assistant":
            return
        token = int(getattr(self, "_search_token", 0)) + 1
        self._search_token = token
        self._search_generation = token
        self._search_conversation_generation = self._conversation_generation
        self._search_question = query
        self._search_target_index = target_index
        entry = self._display[target_index]
        entry["sources"] = []
        entry["source_notice"] = ""
        entry["sources_state"] = "loading"
        self._sources = []
        self._source_notice = ""
        self._sources_state = "loading"
        self._render_transcript()
        self._render_sources()
        try:
            cfg = copy.deepcopy(self.manager.config.search)
            api_key = self.manager.get_search_api_key()
            workbuddy_config = copy.deepcopy(
                getattr(self.manager.config, "workbuddy", None)
            )
            storage_root = self._storage_root()
        except Exception as exc:
            self._on_search_failed(token, f"读取搜索配置失败：{_error_message(exc, type(exc).__name__)}")
            return
        try:
            worker = SearchWorker(
                token,
                cfg,
                api_key,
                query,
                workbuddy_config=workbuddy_config,
                storage_root=storage_root,
            )
            worker.outcome_ready.connect(self._on_search_outcome, Qt.ConnectionType.QueuedConnection)
            worker.failed.connect(self._on_search_failed, Qt.ConnectionType.QueuedConnection)
            self._search_worker = worker
            self._track_worker(worker, [worker.outcome_ready, worker.failed])
            worker.start()
        except Exception as exc:
            self._on_search_failed(token, _error_message(exc, type(exc).__name__))

    def _search_still_current(self, token: int) -> bool:
        if int(token) != int(getattr(self, "_search_token", 0)):
            return False
        if int(getattr(self, "_search_conversation_generation", -1)) != self._conversation_generation:
            return False
        index = getattr(self, "_search_target_index", -1)
        if not isinstance(index, int) or not (0 <= index < len(self._display)):
            return False
        return self._display[index].get("role") == "assistant"

    def _apply_search_result_to_entry(self, index: int, sources: list[dict[str, Any]], notice: str, state: str) -> None:
        entry = self._display[index]
        entry["sources"] = sources
        entry["source_notice"] = notice
        entry["sources_state"] = state
        self._sources = _source_objects(sources)
        self._source_notice = notice
        self._sources_state = state
        self._render_transcript()
        self._render_sources()
        self._save_conversation()

    def _on_search_outcome(self, token: int, outcome: Any) -> None:
        if not self._search_still_current(token):
            return
        index = self._search_target_index
        try:
            sources = [_source_dict(item) for item in list(getattr(outcome, "sources", None) or [])]
        except Exception:
            sources = []
        notice = str(getattr(outcome, "notice", "") or "")
        if not sources:
            sources = [_source_dict(item) for item in _fallback_sources(self._search_question)]
            if not notice:
                notice = "联网搜索不可用或没有结果，以下为搜索入口，未核实条目。"
        self._apply_search_result_to_entry(index, sources, notice, "done")

    def _on_search_failed(self, token: int, message: str) -> None:
        if not self._search_still_current(token):
            return
        index = self._search_target_index
        sources = [_source_dict(item) for item in _fallback_sources(self._search_question)]
        text = str(message or "").strip()
        notice = f"{text}；以下为搜索入口，未核实条目。" if text else "联网搜索失败；以下为搜索入口，未核实条目。"
        self._apply_search_result_to_entry(index, sources, notice, "failed")

    # --------------------------------------------------------------- rendering
    def _safe_render_markdown(self, text: str) -> str:
        try:
            return render_markdown(text)
        except Exception:
            return "<pre>" + html.escape(str(text or "")) + "</pre>"

    def _welcome_html(self) -> str:
        if self._workspace is None:
            start_hint = "先在左侧新建或选择一个教学工作区，再在下方输入课堂问题并发送"
        else:
            start_hint = "在下方输入课堂问题并发送，或点击、按住「说话」用语音输入"
        return (
            '<div class="assistant-bubble"><div class="role">助手</div>'
            '<p class="welcome-title">老师授课 AI 助手</p>'
            f'<p class="welcome-text">欢迎使用教学工作区：{start_hint}。</p>'
            '<p class="placeholder">提示：Enter 发送，Shift+Enter 换行；语音识别结果会先填入输入框，请你确认后再发送。</p>'
            '<p class="welcome-text">可在左侧勾选「工作区文件」作为本次提问的参考资料（最多 4 个，合计约 16000 字）；回答末尾会列出参考资料，未核实的搜索入口会醒目标注「未核实」。</p>'
            "</div>"
        )

    def _assistant_sources_html(self, entry: dict[str, Any]) -> str:
        state = str(entry.get("sources_state", "") or "")
        sources = list(entry.get("sources") or [])
        notice = str(entry.get("source_notice", "") or "")
        if not sources and state not in ("loading", "failed") and not notice:
            return ""
        parts = ['<div class="sources-block">', '<div class="sources-title">参考资料</div>']
        if state == "loading":
            parts.append('<div class="sources-status">正在检索参考资料…</div>')
            parts.append("</div>")
            return "".join(parts)
        if state == "failed":
            parts.append('<div class="sources-status">检索失败，显示未核实入口</div>')
        elif sources:
            parts.append(f'<div class="sources-status">{len(sources)} 条</div>')
        if notice:
            parts.append(f'<div class="source-notice">{html.escape(notice)}</div>')
        if sources:
            parts.extend(self._source_card_html(item) for item in sources)
        else:
            parts.append('<p class="sources-empty">暂无可展示的参考资料，请检查联网搜索配置。</p>')
        parts.append("</div>")
        return "".join(parts)

    def _assistant_entry_html(self, index: int, entry: dict[str, Any]) -> str:
        text = str(entry.get("text", "") or "")
        is_current = bool(self._request_active) and index == self._current_assistant_index
        if text:
            content = self._safe_render_markdown(text)
        elif is_current:
            if self._request_state == "generating" or self.state == "stopping":
                content = '<p class="placeholder">正在生成…</p>'
            else:
                content = '<p class="placeholder">正在思考…</p>'
        else:
            content = '<p class="placeholder">（暂无回答内容）</p>'
        meta_items: list[str] = []
        model = str(entry.get("model", "") or "")
        if model:
            meta_items.append(f'<span class="model-badge">{html.escape(model)}</span>')
        usage = _coerce_credit(entry.get("usage_credit"))
        if usage is not None:
            meta_items.append(f'<span class="usage-badge">本次消耗 {_format_usage(usage)} 积分</span>')
        meta_html = f'<div class="answer-meta">{"".join(meta_items)}</div>' if meta_items else ""
        note = str(entry.get("note", "") or "")
        note_html = f'<div class="status-note">{html.escape(note)}</div>' if note else ""
        sources_html = self._assistant_sources_html(entry)
        return (
            '<div class="assistant-bubble"><div class="role">助手</div>'
            f"{content}{meta_html}{note_html}{sources_html}</div>"
        )

    def _render_transcript(self) -> None:
        bar = None
        old_value = 0
        at_bottom = True
        try:
            bar = self.answerBrowser.verticalScrollBar()
            old_value = int(bar.value())
            at_bottom = old_value >= int(bar.maximum()) - 8
        except Exception:
            bar = None
        if not self._display:
            body = self._welcome_html()
        else:
            chunks: list[str] = []
            for index, entry in enumerate(self._display):
                role = str(entry.get("role", "") or "")
                if role == "user":
                    if str(entry.get("kind", "") or "") == "continuation":
                        chunks.append('<div class="user-bubble"><div class="role">继续</div><div>继续生成…</div></div>')
                        continue
                    text = str(entry.get("text", "") or "")
                    body_text = html.escape(text).replace("\n", "<br>")
                    names = [str(name) for name in (entry.get("attachments") or []) if str(name)]
                    attach_html = (
                        f'<div class="attachment-line">附件：{html.escape("、".join(names))}</div>' if names else ""
                    )
                    chunks.append(
                        f'<div class="user-bubble"><div class="role">你</div><div>{body_text}</div>{attach_html}</div>'
                    )
                elif role == "assistant":
                    chunks.append(self._assistant_entry_html(index, entry))
            body = "\n".join(chunks)
        try:
            self.answerBrowser.setHtml(body)
        except Exception:
            pass
        if bar is not None:
            try:
                if at_bottom or self._request_active:
                    bar.setValue(int(bar.maximum()))
                else:
                    bar.setValue(min(old_value, int(bar.maximum())))
            except Exception:
                pass

    def _scroll_transcript_to_bottom(self) -> None:
        try:
            bar = self.answerBrowser.verticalScrollBar()
            bar.setValue(int(bar.maximum()))
        except Exception:
            pass

    def _source_card_html(self, source: Any) -> str:
        title = str(_source_get(source, "title", "") or "未命名来源")
        url = str(_source_get(source, "url", "") or "").strip()
        source_name = str(_source_get(source, "source_name", "") or "")
        snippet = str(_source_get(source, "snippet", "") or "")
        verified = bool(_source_get(source, "verified", True))
        is_entry = bool(_source_get(source, "is_search_entry", False))
        unverified = (not verified) or is_entry
        title_escaped = html.escape(title)
        if url.lower().startswith("http://") or url.lower().startswith("https://"):
            title_html = f'<a href="{html.escape(url, quote=True)}">{title_escaped}</a>'
        else:
            title_html = title_escaped
        badges = f'<span style="font-weight:700;">来源：{html.escape(source_name)}</span>'
        if unverified:
            badges += ' <span style="background-color:#DC2626; color:#FFFFFF; font-weight:700;">&nbsp;未核实&nbsp;</span>'
        meta = badges
        if url:
            meta += " &nbsp;·&nbsp; " + html.escape(short_url(url))
        snippet_html = f'<div class="source-snippet">{html.escape(snippet)}</div>' if snippet else ""
        return (
            '<div class="source-card">'
            f'<div class="source-title">{title_html}</div>'
            f'<div class="source-meta">{meta}</div>'
            f"{snippet_html}"
            "</div>"
        )

    def _render_sources(self) -> None:
        state = str(self._sources_state or "idle")
        if state == "idle":
            body = '<p class="sources-empty">提问后将在此显示参考资料；未核实的搜索入口会醒目标注「未核实」。</p>'
            status = ""
        elif state == "loading":
            body = '<p class="sources-empty">正在检索参考资料…</p>'
            status = "正在检索…"
        else:
            notice_html = (
                f'<div class="source-notice">{html.escape(self._source_notice)}</div>' if self._source_notice else ""
            )
            cards = "".join(self._source_card_html(item) for item in (self._sources or []))
            if not cards:
                cards = '<p class="sources-empty">暂无可展示的参考资料，请检查联网搜索配置。</p>'
            body = notice_html + cards
            if state == "failed":
                status = "检索失败，显示未核实入口"
            else:
                status = f"{len(self._sources or [])} 条"
        self.sourcesStatusLabel.setText(status)
        try:
            self.sourcesBrowser.setHtml(body)
            bar = self.sourcesBrowser.verticalScrollBar()
            bar.setValue(0)
        except Exception:
            pass

    def _open_external_link(self, url: Any) -> None:
        text = url.toString() if isinstance(url, QUrl) else str(url or "")
        qurl = url if isinstance(url, QUrl) else QUrl(text)
        if qurl.scheme().lower() not in ("http", "https"):
            return
        target = qurl.toString()
        if not target:
            return
        try:
            webbrowser.open(target)
        except Exception:
            pass

    # --------------------------------------------------------- copy / new chat
    def copy_answer(self) -> None:
        if self._render_timer.isActive():
            self._flush_render()
        text = ""
        for entry in reversed(self._display):
            if entry.get("role") == "assistant" and str(entry.get("text", "") or "").strip():
                text = str(entry.get("text", "") or "")
                break
        if not text:
            return
        try:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
        except Exception:
            return
        self.copyButton.setText("已复制")
        self._copy_timer.start(1200)

    def _reset_copy_button(self) -> None:
        self.copyButton.setText("复制回答")

    def new_conversation(self) -> None:
        worker = self._llm_worker
        if worker is not None:
            try:
                worker.cancel()
            except Exception:
                pass
        self._request_generation += 1
        self._active_request_generation = -1
        self._active_provider = ""
        self._stop_requested = False
        self._stop_fallback_timer.stop()
        self._render_timer.stop()
        self._talk_generation += 1
        self._stop_asr_and_recording()
        self._search_token = int(getattr(self, "_search_token", 0)) + 1
        self._search_target_index = -1
        self._clear_conversation_view(clear_editor=True)
        self._persist_workspace_selection(force=True)
        self._update_talk_hint()
        self._sync_action_states()
        self._update_tick_timer()
        self.questionEdit.setFocus()

    # ------------------------------------------------------------------- voice
    def _on_talk_pressed(self) -> None:
        self._press_started = time.monotonic()
        self._press_began_idle = False
        self._press_gesture_handled = False
        if self._recognizing or self._request_active or self._recording:
            return
        self._start_recording()
        if self._recording:
            self._press_began_idle = True
        else:
            self._press_gesture_handled = True

    def _on_talk_released(self) -> None:
        if self._press_started is None:
            return
        held = time.monotonic() - self._press_started
        self._press_started = None
        if self._press_gesture_handled:
            self._suppress_next_click = True
            QTimer.singleShot(0, self._clear_suppress_click)
            return
        if self._recording and held >= 0.4:
            self._suppress_next_click = True
            QTimer.singleShot(0, self._clear_suppress_click)
            self._finish_recording(auto=False)
            return
        if self._press_began_idle:
            self._suppress_next_click = True
            QTimer.singleShot(0, self._clear_suppress_click)

    def _clear_suppress_click(self) -> None:
        self._suppress_next_click = False

    def _on_talk_clicked(self) -> None:
        if self._suppress_next_click:
            self._suppress_next_click = False
            return
        if self._recognizing or self._request_active:
            return
        if self._recording:
            self._finish_recording(auto=False)
        else:
            self._start_recording()

    def _start_recording(self) -> None:
        if self._recording or self._recognizing or self._request_active:
            return
        try:
            cfg = self.manager.config.asr
        except Exception as exc:
            self._set_notice_status(f"无法读取语音识别配置：{_error_message(exc, type(exc).__name__)}")
            return
        mode = str(getattr(cfg, "mode", "offline") or "offline").strip().lower()
        if mode == "disabled":
            self._set_notice_status("语音识别已关闭，请使用键盘输入。")
            self.talkHintLabel.setText("语音识别已关闭，可直接用键盘输入后点击「发送」。")
            self.questionEdit.setFocus()
            return
        try:
            silence = float(getattr(cfg, "silence_seconds", 1.5) or 1.5)
            max_seconds = float(getattr(cfg, "max_record_seconds", 15.0) or 15.0)
            recorder = AudioRecorder(silence_seconds=silence, max_seconds=max_seconds)
            recorder.start()
        except ASRError as exc:
            message = _error_message(exc, "无法访问麦克风")
            self._set_notice_status(f"无法开始录音：{message}")
            self.talkHintLabel.setText("已降级为键盘输入，请检查麦克风权限后重试。")
            self.questionEdit.setFocus()
            return
        except Exception as exc:
            self._set_notice_status(f"无法开始录音：{exc}（请检查麦克风权限或改用键盘输入）")
            self.talkHintLabel.setText("已降级为键盘输入，请检查麦克风权限后重试。")
            self.questionEdit.setFocus()
            return
        self._talk_generation += 1
        self._recorder = recorder
        self._recording = True
        self._recognizing = False
        self._record_started = time.monotonic()
        self._set_state("recording")
        self._hide_banners()
        held = self._press_started is not None
        self.talkButton.setText("🎤 松开结束（0.0s）" if held else "🎤 点击结束（0.0s）")
        self.statusLabel.setText("录音中 · 0.0s")
        self.elapsedLabel.setText("真实耗时 0.0s")
        self.talkHintLabel.setText(
            f"正在录音：静音 {silence:g} 秒或达到 {max_seconds:g} 秒会自动结束；再次点击或按住 ≥0.4 秒松手可结束。"
        )
        self._sync_action_states()
        self._update_tick_timer()
        if mode == "offline":
            self._start_warmup(cfg)

    def _start_warmup(self, asr_cfg: Any = None) -> None:
        try:
            cfg = asr_cfg if asr_cfg is not None else self.manager.config.asr
            if str(getattr(cfg, "mode", "") or "").strip().lower() != "offline":
                return
            model_path = resolve_model_path(cfg, self.paths.root)
            if not model_path:
                return
            worker = WarmupWorker(str(model_path))
            worker.done.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)
            self._track_worker(worker, [worker.done])
            worker.start()
        except Exception:
            return

    def _finish_recording(self, auto: bool = False) -> None:
        if not self._recording:
            return
        recorder = self._recorder
        self._recording = False
        self._recorder = None
        self._talk_generation += 1
        gen = self._talk_generation
        pcm = b""
        if recorder is not None:
            try:
                pcm = recorder.stop()
            except Exception:
                pcm = b""
        if not pcm:
            self._restore_talk_button()
            self._update_talk_hint()
            self._set_state("ready")
            self._set_notice_status("没有录到声音，请重试或使用键盘输入。")
            self._sync_action_states()
            self._update_tick_timer()
            self.questionEdit.setFocus()
            return
        self._recognizing = True
        self._recognize_started = time.monotonic()
        self._set_state("recognizing")
        self.talkButton.setText("⏳ 识别中…")
        self.talkButton.setEnabled(False)
        self.statusLabel.setText("识别中 0.0s")
        self.elapsedLabel.setText("真实耗时 0.0s")
        self._sync_action_states()
        self._update_tick_timer()
        try:
            asr_cfg = copy.deepcopy(self.manager.config.asr)
            mode = str(getattr(asr_cfg, "mode", "offline") or "offline").strip().lower()
            online_key = self.manager.get_asr_online_api_key() if mode == "online" else ""
        except Exception as exc:
            self._on_asr_error(gen, f"读取语音识别配置失败：{_error_message(exc, type(exc).__name__)}")
            return
        try:
            worker = ASRWorker(gen, pcm, asr_cfg, self.paths.root, online_key)
            worker.result_ready.connect(self._on_asr_result, Qt.ConnectionType.QueuedConnection)
            worker.error_ready.connect(self._on_asr_error, Qt.ConnectionType.QueuedConnection)
            self._asr_worker = worker
            self._track_worker(worker, [worker.result_ready, worker.error_ready])
            worker.start()
        except Exception as exc:
            self._on_asr_error(gen, _error_message(exc, "语音识别启动失败"))

    def _on_asr_result(self, gen: int, text: str) -> None:
        if gen != self._talk_generation or not self._recognizing:
            return
        self._recognizing = False
        elapsed = max(0.0, time.monotonic() - self._recognize_started)
        try:
            clean = normalize_asr_text(str(text or "").strip())
        except Exception:
            clean = str(text or "").strip()
        self._restore_talk_button()
        self._update_talk_hint()
        self._set_state("ready")
        if not clean:
            self.talkHintLabel.setText("没有识别到有效语音，已切换为键盘输入。")
            self._set_notice_status("识别失败：没有识别到有效语音，请重试或使用键盘输入。")
            self._sync_action_states()
            self._update_tick_timer()
            self.questionEdit.setFocus()
            return
        existing = self.questionEdit.toPlainText().strip()
        merged = (existing + " " + clean).strip() if existing else clean
        self.questionEdit.setPlainText(merged)
        cursor = self.questionEdit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.questionEdit.setTextCursor(cursor)
        self.questionEdit.setFocus()
        self.statusLabel.setText("就绪")
        self.elapsedLabel.setText(f"识别用时 {elapsed:.1f}s")
        self.talkHintLabel.setText("识别完成，内容已填入输入框，请确认后点击「发送」。")
        self._sync_action_states()
        self._update_tick_timer()

    def _on_asr_error(self, gen: int, message: str) -> None:
        if gen != self._talk_generation or not self._recognizing:
            return
        self._recognizing = False
        self._set_state("ready")
        self._restore_talk_button()
        reason = str(message or "语音识别失败")
        self._set_notice_status(f"识别失败：{reason}（请改用键盘输入）")
        self.talkHintLabel.setText("语音识别不可用，已降级为键盘输入。")
        self._sync_action_states()
        self._update_tick_timer()
        self.questionEdit.setFocus()

    def _restore_talk_button(self) -> None:
        self.talkButton.setText("🎤 点击说话")
        busy = bool(self._request_active)
        self.talkButton.setEnabled((not busy) and (not self._recognizing))

    def _update_talk_hint(self) -> None:
        try:
            silence = float(getattr(self.manager.config.asr, "silence_seconds", 1.5) or 1.5)
        except Exception:
            silence = 1.5
        self.talkHintLabel.setText(
            f"点击「说话」开始/结束；录音时按住至少 0.4 秒后松手也可结束；静音 {silence:g} 秒自动结束。"
        )

    def _stop_asr_and_recording(self) -> None:
        self._talk_generation += 1
        recorder = self._recorder
        if recorder is not None:
            try:
                recorder.cancel()
            except Exception:
                pass
        self._recorder = None
        self._recording = False
        self._recognizing = False
        self._press_started = None
        self._press_began_idle = False
        self._press_gesture_handled = False
        self._suppress_next_click = False
        try:
            self.talkButton.setText("🎤 点击说话")
        except Exception:
            pass

    # ------------------------------------------------------------- tick / workers
    def _on_tick(self) -> None:
        now = time.monotonic()
        if self._recording:
            recorder = self._recorder
            elapsed = max(0.0, now - self._record_started)
            if recorder is not None and bool(getattr(recorder, "finished", False)):
                self._finish_recording(auto=True)
                return
            if self._press_started is not None:
                self.talkButton.setText(f"🎤 松开结束（{elapsed:.1f}s）")
            else:
                self.talkButton.setText(f"🎤 点击结束（{elapsed:.1f}s）")
            self.statusLabel.setText(f"录音中 · {elapsed:.1f}s")
            self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
            return
        if self._recognizing:
            elapsed = max(0.0, now - self._recognize_started)
            self.statusLabel.setText(f"识别中 {elapsed:.1f}s")
            self.elapsedLabel.setText("真实耗时 0.0s")
            return
        if self._request_active and self._request_state in ("thinking", "generating", "stopping"):
            elapsed = max(0.0, now - self._request_started)
            if self.state == "stopping":
                self.statusLabel.setText(f"正在停止 · {elapsed:.1f}s")
            elif self._request_state == "generating":
                self.statusLabel.setText(f"正在生成 · {elapsed:.1f}s")
            else:
                self.statusLabel.setText(f"思考中 · {elapsed:.1f}s")
            self.elapsedLabel.setText(f"真实耗时 {elapsed:.1f}s")
            return
        if not self._request_active and not self._recording and not self._recognizing:
            self._tick_timer.stop()

    def _track_worker(self, worker: Any, terminal_signals: list[Any]) -> None:
        try:
            self._workers.add(worker)
        except Exception:
            pass
        for signal in terminal_signals:
            try:
                signal.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)
            except Exception:
                pass

    def _on_worker_finished(self, *_args: Any) -> None:
        worker = self.sender()
        try:
            self._workers.discard(worker)
        except Exception:
            pass
        for name in ("_llm_worker", "_search_worker", "_asr_worker", "_catalog_worker", "_credits_worker"):
            if getattr(self, name, None) is worker:
                setattr(self, name, None)

    def has_live_workers(self) -> bool:
        for worker in list(self._workers):
            try:
                if worker.is_alive():
                    return True
            except Exception:
                continue
        return False

    def shutdown(self, timeout: float = 0.8) -> None:
        self._conversation_generation += 1
        self._request_generation += 1
        self._active_request_generation = -1
        self._talk_generation += 1
        self._model_generation += 1
        self._credits_generation += 1
        self._search_token = int(getattr(self, "_search_token", 0)) + 1
        self._request_active = False
        self._recording = False
        self._recognizing = False
        for timer in (
            self._tick_timer,
            self._render_timer,
            self._copy_timer,
            self._stop_fallback_timer,
            self._credits_timer,
        ):
            try:
                timer.stop()
            except Exception:
                pass
        active_workers: list[Any] = []
        cancelled_ids: set[int] = set()
        for name in ("_llm_worker", "_search_worker", "_asr_worker", "_catalog_worker", "_credits_worker"):
            worker = getattr(self, name, None)
            if worker is not None:
                active_workers.append(worker)
                cancelled_ids.add(id(worker))
                try:
                    worker.cancel()
                except Exception:
                    pass
        for worker in list(self._workers):
            if id(worker) in cancelled_ids:
                continue
            cancelled_ids.add(id(worker))
            try:
                if worker.is_alive() and not _worker_already_cancelled(worker):
                    worker.cancel()
            except Exception:
                pass
        recorder = self._recorder
        if recorder is not None:
            try:
                recorder.cancel()
            except Exception:
                pass
        self._recorder = None
        self.close_wb_login_dialog()
        popover = self._credits_popover
        if popover is not None:
            try:
                popover.close()
            except Exception:
                pass
        try:
            deadline = time.monotonic() + max(0.0, float(timeout))
            workers = list(self._workers)
            workers.sort(key=lambda w: 0 if any(w is item for item in active_workers) else 1)
            for worker in workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    if worker.is_alive():
                        worker.join(remaining)
                except Exception:
                    continue
        except Exception:
            pass

# ---------------------------------------------------------------------------
# module level helpers


def _workbuddy_backend() -> Any:
    try:
        return importlib.import_module("app.core.workbuddy")
    except Exception:
        return None


def _workspaces_backend() -> Any:
    try:
        return importlib.import_module("app.core.workspaces")
    except Exception:
        return None


def _worker_already_cancelled(worker: Any) -> bool:
    for name in ("is_cancelled", "_is_cancelled"):
        checker = getattr(worker, name, None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                pass
    try:
        return bool(getattr(worker, "_cancelled", False))
    except Exception:
        return False


def _error_message(error: Any, default: str) -> str:
    text = ""
    message = getattr(error, "message", None)
    if isinstance(message, str) and message.strip():
        text = message.strip()
    if not text:
        try:
            text = str(error or "").strip()
        except Exception:
            text = ""
    if not text:
        text = str(default or "")
    return text


def _source_get(source: Any, key: str, default: Any = None) -> Any:
    if isinstance(source, dict):
        return source.get(key, default)
    return getattr(source, key, default)


def _source_dict(source: Any) -> dict[str, Any]:
    if isinstance(source, dict):
        raw = source
    else:
        raw = {}
        for key in ("title", "url", "source_name", "snippet", "verified", "is_search_entry"):
            raw[key] = getattr(source, key, None)
    verified = raw.get("verified", True)
    if verified is None:
        verified = True
    return {
        "title": str(raw.get("title", "") or ""),
        "url": str(raw.get("url", "") or ""),
        "source_name": str(raw.get("source_name", "") or ""),
        "snippet": str(raw.get("snippet", "") or ""),
        "verified": bool(verified),
        "is_search_entry": bool(raw.get("is_search_entry", False)),
    }


def _source_objects(sources: list[dict[str, Any]]) -> list[Any]:
    import types

    items: list[Any] = []
    for item in sources or []:
        try:
            items.append(types.SimpleNamespace(**_source_dict(item)))
        except Exception:
            continue
    return items


def _coerce_credit(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_usage(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _fallback_sources(question: str) -> list[Any]:
    try:
        items = list(fallback_sources(question))
        if items:
            return items
    except Exception:
        pass
    keyword = str(question or "").strip()[:30] or "问题"
    try:
        from urllib.parse import quote

        url = "https://baike.baidu.com/item/" + quote(keyword)
    except Exception:
        url = ""
    return [
        {
            "title": f"百度百科：{keyword}（搜索入口）",
            "url": url,
            "source_name": "百度百科",
            "snippet": "搜索入口，未核实条目",
            "verified": False,
            "is_search_entry": True,
        }
    ]
