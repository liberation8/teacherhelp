from __future__ import annotations

import copy
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.config import DEFAULT_SYSTEM_PROMPT, ConfigManager
from app.core.errors import AppError
from app.core.logging_setup import setup_logging
from app.core.paths import StoragePaths, app_dir as default_app_dir, switch_storage_root
from app.ui.oauth_dialog import WorkBuddyLoginDialog
from app.ui.widgets import set_text_selectable

logger = logging.getLogger("teacherhelper.settings")

DEFAULT_WB_VAULT_DIR = "D:/dsh/workbuddy-vault"


class _ValidationError(Exception):
    def __init__(self, message: str, widget: QWidget | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.widget = widget


class SettingsView(QWidget):
    backRequested = Signal()
    configSaved = Signal(object)
    storageChanged = Signal(object, object)
    loginDialogOpened = Signal()

    def __init__(
        self,
        manager: ConfigManager,
        paths: StoragePaths,
        app_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.manager = manager
        self.paths = paths
        self.app_dir = Path(app_dir) if app_dir is not None else default_app_dir()
        self._loading = False
        self._clear_flags = {"llm": False, "search": False, "asr": False}
        self._key_edits: dict[str, QLineEdit] = {}
        self._key_toggle_buttons: dict[str, QPushButton] = {}
        self._key_status_labels: dict[str, QLabel] = {}
        self._wb_loading_account_id: str | None = None
        self._wb_reloading_accounts = False
        self._wb_login_dialog: WorkBuddyLoginDialog | None = None
        self._build_ui()
        self.load_from_config()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("设置", self)
        title.setObjectName("settingsTitleLabel")
        title.setStyleSheet("font-size: 28px; font-weight: 800;")
        header.addWidget(title, 0)
        header.addStretch(1)
        self.backButton = self._button("settingsBackButton", "返回授课", self.backRequested.emit)
        header.addWidget(self.backButton, 0)
        root.addLayout(header)

        path_panel = QFrame(self)
        path_panel.setObjectName("pathPanel")
        path_layout = QHBoxLayout(path_panel)
        path_layout.setContentsMargins(12, 8, 12, 8)
        path_layout.setSpacing(10)
        path_caption = QLabel("当前配置文件：", path_panel)
        path_caption.setObjectName("pathCaptionLabel")
        path_layout.addWidget(path_caption, 0)
        self.configPathLabel = QLabel("", path_panel)
        self.configPathLabel.setObjectName("configPathLabel")
        self.configPathLabel.setWordWrap(True)
        self.configPathLabel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        set_text_selectable(self.configPathLabel)
        path_layout.addWidget(self.configPathLabel, 1)
        root.addWidget(path_panel, 0)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("settingsScrollArea")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(self.scroll)
        content.setObjectName("settingsContent")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(4, 4, 12, 8)
        self.content_layout.setSpacing(10)

        self._build_model_group(content)
        self._build_workbuddy_group(content)
        self._build_search_group(content)
        self._build_asr_group(content)
        self._build_timeout_group(content)
        self._build_storage_group(content)
        self._build_ui_group(content)
        self.content_layout.addStretch(1)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        self.saveStatusLabel = QLabel("", self)
        self.saveStatusLabel.setObjectName("saveStatusLabel")
        self.saveStatusLabel.setWordWrap(True)
        self.saveStatusLabel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        bottom.addWidget(self.saveStatusLabel, 1)
        self.saveButton = self._button(
            "settingsSaveButton", "保存设置", self.save_settings
        )
        self.saveButton.setMinimumWidth(190)
        bottom.addWidget(self.saveButton, 0)
        root.addLayout(bottom)

    def _button(self, object_name: str, text: str, slot: Any) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAutoDefault(False)
        button.clicked.connect(slot)
        return button

    def _group(self, parent: QWidget, title: str, object_name: str) -> tuple[QGroupBox, QFormLayout]:
        group = QGroupBox(title, parent)
        group.setObjectName(object_name)
        form = QFormLayout(group)
        form.setContentsMargins(14, 18, 14, 12)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.content_layout.addWidget(group)
        return group, form

    def _line_edit(self, object_name: str, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(self)
        edit.setObjectName(object_name)
        edit.setPlaceholderText(placeholder)
        edit.setMinimumWidth(220)
        return edit

    def _key_row(
        self, which: str, edit: QLineEdit, toggle_text: str = "显示"
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        row = QWidget(self)
        row.setObjectName(f"{which}KeyRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText("留空保持不变；输入新 Key 将覆盖已保存的 Key")
        self._key_edits[which] = edit
        layout.addWidget(edit, 1)

        toggle = QPushButton(toggle_text, row)
        toggle.setObjectName(f"{which}KeyToggleButton")
        toggle.setCheckable(True)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle.clicked.connect(
            lambda checked=False, e=edit, b=toggle: self._toggle_echo(e, b)
        )
        self._key_toggle_buttons[which] = toggle
        layout.addWidget(toggle, 0)

        clear = QPushButton("清除已保存 Key", row)
        clear.setObjectName(f"{which}ClearKeyButton")
        clear.setCursor(Qt.CursorShape.PointingHandCursor)
        clear.clicked.connect(lambda checked=False, w=which: self._mark_clear_key(w))
        layout.addWidget(clear, 0)
        return row, toggle, clear

    def _status_label(self, object_name: str) -> QLabel:
        label = QLabel("", self)
        label.setObjectName(object_name)
        label.setWordWrap(True)
        return label

    def _build_model_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "模型 API", "modelApiGroup")
        self.llmBaseUrlEdit = self._line_edit(
            "llmBaseUrlEdit", "例如 https://api.deepseek.com/v1"
        )
        form.addRow("Base URL：", self.llmBaseUrlEdit)

        self.llmApiKeyEdit = self._line_edit("llmApiKeyEdit")
        key_row, toggle, clear = self._key_row("llm", self.llmApiKeyEdit)
        toggle.setObjectName("llmKeyToggleButton")
        clear.setObjectName("llmClearKeyButton")
        form.addRow("API Key：", key_row)
        self.llmKeyStatusLabel = self._status_label("llmKeyStatusLabel")
        form.addRow("", self.llmKeyStatusLabel)
        self._key_status_labels["llm"] = self.llmKeyStatusLabel
        self.llmApiKeyEdit.textEdited.connect(
            lambda text, w="llm": self._on_key_text_edited(w, text)
        )

        self.llmModelEdit = self._line_edit("llmModelEdit", "例如 deepseek-chat")
        form.addRow("模型：", self.llmModelEdit)

        self.llmTemperatureSpin = QDoubleSpinBox(self)
        self.llmTemperatureSpin.setObjectName("llmTemperatureSpin")
        self.llmTemperatureSpin.setRange(0.0, 2.0)
        self.llmTemperatureSpin.setSingleStep(0.1)
        self.llmTemperatureSpin.setDecimals(1)
        form.addRow("Temperature：", self.llmTemperatureSpin)

        self.llmMaxTokensSpin = QSpinBox(self)
        self.llmMaxTokensSpin.setObjectName("llmMaxTokensSpin")
        self.llmMaxTokensSpin.setRange(1, 8192)
        self.llmMaxTokensSpin.setSingleStep(64)
        form.addRow("最大输出长度：", self.llmMaxTokensSpin)

        self.llmSystemPromptEdit = QPlainTextEdit(self)
        self.llmSystemPromptEdit.setObjectName("llmSystemPromptEdit")
        self.llmSystemPromptEdit.setMinimumHeight(86)
        self.llmSystemPromptEdit.setMaximumHeight(140)
        self.llmSystemPromptEdit.setPlaceholderText("系统提示词")
        form.addRow("系统提示词：", self.llmSystemPromptEdit)

    def _build_workbuddy_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "WorkBuddy 反代（主页）", "workbuddyGroup")

        self.wbProviderCombo = QComboBox(self)
        self.wbProviderCombo.setObjectName("wbProviderCombo")
        self.wbProviderCombo.addItem("WorkBuddy 反代（推荐）", "workbuddy")
        self.wbProviderCombo.addItem("OpenAI 兼容（高级/回退）", "openai")
        form.addRow("模型来源：", self.wbProviderCombo)

        self.wbRegionCombo = QComboBox(self)
        self.wbRegionCombo.setObjectName("wbRegionCombo")
        self.wbRegionCombo.addItem("国内 CN（copilot.tencent.com）", "cn")
        self.wbRegionCombo.addItem("全球 Global（workbuddy.ai）", "global")
        self.wbRegionCombo.currentIndexChanged.connect(self._on_wb_region_changed)
        form.addRow("账号区域：", self.wbRegionCombo)

        vault_row = QWidget(self)
        vault_row.setObjectName("wbVaultRow")
        vault_layout = QHBoxLayout(vault_row)
        vault_layout.setContentsMargins(0, 0, 0, 0)
        vault_layout.setSpacing(8)
        self.wbVaultDirEdit = self._line_edit("wbVaultDirEdit", DEFAULT_WB_VAULT_DIR)
        self.wbVaultDirEdit.editingFinished.connect(self._on_wb_vault_edited)
        vault_layout.addWidget(self.wbVaultDirEdit, 1)
        self.wbVaultBrowseButton = QPushButton("浏览…", vault_row)
        self.wbVaultBrowseButton.setObjectName("wbVaultBrowseButton")
        self.wbVaultBrowseButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbVaultBrowseButton.clicked.connect(self._browse_wb_vault_dir)
        vault_layout.addWidget(self.wbVaultBrowseButton, 0)
        form.addRow("Vault 目录：", vault_row)

        vault_hint = QLabel(
            "vault 目录为可选项，仅「从 vault 导入」时使用；OAuth 扫码登录和账号 JSON 导入无需填写。"
            "填写后只会读取 cn/global 子文件夹，仅导入账号信息，不会删除或修改 vault 中的文件。",
            self,
        )
        vault_hint.setObjectName("wbVaultHintLabel")
        vault_hint.setWordWrap(True)
        form.addRow("", vault_hint)

        account_row = QWidget(self)
        account_row.setObjectName("wbAccountRow")
        account_layout = QHBoxLayout(account_row)
        account_layout.setContentsMargins(0, 0, 0, 0)
        account_layout.setSpacing(8)
        self.wbAccountCombo = QComboBox(self)
        self.wbAccountCombo.setObjectName("wbAccountCombo")
        self.wbAccountCombo.setMinimumWidth(220)
        self.wbAccountCombo.currentIndexChanged.connect(
            self._update_wb_logout_button_state
        )
        account_layout.addWidget(self.wbAccountCombo, 1)
        self.wbLogoutAccountButton = QPushButton("退出账号", account_row)
        self.wbLogoutAccountButton.setObjectName("wbLogoutAccountButton")
        self.wbLogoutAccountButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbLogoutAccountButton.setAutoDefault(False)
        self.wbLogoutAccountButton.setEnabled(False)
        self.wbLogoutAccountButton.clicked.connect(self._on_wb_logout_account)
        account_layout.addWidget(self.wbLogoutAccountButton, 0)
        self.wbRefreshAccountsButton = QPushButton("刷新", account_row)
        self.wbRefreshAccountsButton.setObjectName("wbRefreshAccountsButton")
        self.wbRefreshAccountsButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbRefreshAccountsButton.clicked.connect(self._on_wb_refresh_accounts)
        account_layout.addWidget(self.wbRefreshAccountsButton, 0)
        form.addRow("主页账号：", account_row)

        import_row = QWidget(self)
        import_row.setObjectName("wbImportRow")
        import_layout = QHBoxLayout(import_row)
        import_layout.setContentsMargins(0, 0, 0, 0)
        import_layout.setSpacing(8)
        self.wbImportVaultButton = QPushButton("从 vault 导入账号", import_row)
        self.wbImportVaultButton.setObjectName("wbImportVaultButton")
        self.wbImportVaultButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbImportVaultButton.clicked.connect(self._on_wb_import_vault)
        import_layout.addWidget(self.wbImportVaultButton, 0)
        self.wbImportAccountJsonButton = QPushButton("导入账号 JSON…", import_row)
        self.wbImportAccountJsonButton.setObjectName("wbImportAccountJsonButton")
        self.wbImportAccountJsonButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbImportAccountJsonButton.clicked.connect(self._on_wb_import_account_json)
        import_layout.addWidget(self.wbImportAccountJsonButton, 0)
        self.wbLoginButton = QPushButton("扫码登录 / 添加账号", import_row)
        self.wbLoginButton.setObjectName("wbLoginButton")
        self.wbLoginButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wbLoginButton.clicked.connect(self._on_wb_login)
        import_layout.addWidget(self.wbLoginButton, 0)
        import_layout.addStretch(1)
        form.addRow("导入账号：", import_row)

        self.wbImportStatusLabel = self._status_label("wbImportStatusLabel")
        form.addRow("", self.wbImportStatusLabel)

        self.wbReasoningEffortCombo = QComboBox(self)
        self.wbReasoningEffortCombo.setObjectName("wbReasoningEffortCombo")
        self.wbReasoningEffortCombo.addItem("默认（不指定）", "")
        self.wbReasoningEffortCombo.addItem("low", "low")
        self.wbReasoningEffortCombo.addItem("medium", "medium")
        self.wbReasoningEffortCombo.addItem("high", "high")
        self.wbReasoningEffortCombo.addItem("max", "max")
        form.addRow("推理强度：", self.wbReasoningEffortCombo)

        reasoning_hint = QLabel("部分模型可能不支持，失败会显示上游提示。", self)
        reasoning_hint.setObjectName("wbReasoningHintLabel")
        reasoning_hint.setWordWrap(True)
        form.addRow("", reasoning_hint)

        self.wbCreditsRefreshSpin = QSpinBox(self)
        self.wbCreditsRefreshSpin.setObjectName("wbCreditsRefreshSpin")
        self.wbCreditsRefreshSpin.setRange(1, 60)
        self.wbCreditsRefreshSpin.setSuffix(" 分钟")
        form.addRow("积分刷新间隔：", self.wbCreditsRefreshSpin)

        self.wbCatalogRefreshSpin = QDoubleSpinBox(self)
        self.wbCatalogRefreshSpin.setObjectName("wbCatalogRefreshSpin")
        self.wbCatalogRefreshSpin.setRange(1.0, 24.0)
        self.wbCatalogRefreshSpin.setSingleStep(0.5)
        self.wbCatalogRefreshSpin.setDecimals(1)
        self.wbCatalogRefreshSpin.setSuffix(" 小时")
        form.addRow("模型目录刷新间隔：", self.wbCatalogRefreshSpin)

        risk = QLabel(
            "WorkBuddy 为非官方接入，上游收紧可能导致不可用或账号封禁，仅供个人学习。"
            "主页积分为只读提示（不签到、不自动换号）。",
            self,
        )
        risk.setObjectName("wbRiskLabel")
        risk.setWordWrap(True)
        form.addRow("", risk)

        export_hint = QLabel(
            "导出配置并设置导出密码时，WorkBuddy 账号会随加密内容一并导出；"
            "不设置导出密码的导出不包含 WorkBuddy 账号。",
            self,
        )
        export_hint.setObjectName("wbExportHintLabel")
        export_hint.setWordWrap(True)
        form.addRow("", export_hint)

    def _build_search_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "联网搜索", "searchGroup")
        self.searchProviderCombo = QComboBox(self)
        self.searchProviderCombo.setObjectName("searchProviderCombo")
        self.searchProviderCombo.addItem("关闭（仅显示未核实搜索入口）", "none")
        self.searchProviderCombo.addItem("WorkBuddy（复用 WorkBuddy 账号）", "workbuddy")
        self.searchProviderCombo.addItem("Tavily", "tavily")
        self.searchProviderCombo.addItem("博查（Bocha）", "bocha")
        self.searchProviderCombo.addItem("SearXNG", "searxng")
        self.searchProviderCombo.addItem("维基百科", "wikipedia")
        self.searchProviderCombo.currentIndexChanged.connect(
            self._on_search_provider_changed
        )
        form.addRow("搜索服务：", self.searchProviderCombo)

        self.searchBaseUrlRow = QWidget(self)
        self.searchBaseUrlRow.setObjectName("searchBaseUrlRow")
        base_layout = QHBoxLayout(self.searchBaseUrlRow)
        base_layout.setContentsMargins(0, 0, 0, 0)
        base_layout.setSpacing(8)
        base_label = QLabel("Base URL（仅 SearXNG）：", self.searchBaseUrlRow)
        base_layout.addWidget(base_label, 0)
        self.searchBaseUrlEdit = self._line_edit(
            "searchBaseUrlEdit", "例如 https://searx.example.com"
        )
        base_layout.addWidget(self.searchBaseUrlEdit, 1)
        form.addRow(self.searchBaseUrlRow)

        self.searchApiKeyEdit = self._line_edit("searchApiKeyEdit")
        key_row, _, _ = self._key_row("search", self.searchApiKeyEdit)
        key_row.findChild(QPushButton, "searchKeyToggleButton")
        # Give the two buttons the contract-friendly object names.
        for button in key_row.findChildren(QPushButton):
            if button.isCheckable():
                button.setObjectName("searchKeyToggleButton")
            else:
                button.setObjectName("searchClearKeyButton")
        form.addRow("API Key：", key_row)
        self.searchKeyStatusLabel = self._status_label("searchKeyStatusLabel")
        form.addRow("", self.searchKeyStatusLabel)
        self._key_status_labels["search"] = self.searchKeyStatusLabel
        self.searchApiKeyEdit.textEdited.connect(
            lambda text, w="search": self._on_key_text_edited(w, text)
        )
        self._key_status_labels["search"].setToolTip("仅 Tavily 和博查需要 API Key。")

        self.searchWorkBuddyHintLabel = QLabel(
            "使用上方 WorkBuddy 分组的区域与当前账号，无需 API Key；"
            "检索失败或没有可用账号时，将回退未核实的百度百科搜索入口。",
            self,
        )
        self.searchWorkBuddyHintLabel.setObjectName("searchWorkBuddyHintLabel")
        self.searchWorkBuddyHintLabel.setWordWrap(True)
        form.addRow("", self.searchWorkBuddyHintLabel)

        self.searchTimeoutSpin = QDoubleSpinBox(self)
        self.searchTimeoutSpin.setObjectName("searchTimeoutSpin")
        self.searchTimeoutSpin.setRange(1.0, 60.0)
        self.searchTimeoutSpin.setSingleStep(0.5)
        self.searchTimeoutSpin.setDecimals(1)
        self.searchTimeoutSpin.setSuffix(" 秒")
        form.addRow("搜索超时：", self.searchTimeoutSpin)

        self.searchResultsSpin = QSpinBox(self)
        self.searchResultsSpin.setObjectName("searchResultsSpin")
        self.searchResultsSpin.setRange(1, 4)
        self.searchResultsSpin.setSuffix(" 条")
        form.addRow("最多结果数：", self.searchResultsSpin)

    def _build_asr_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "语音识别", "asrGroup")
        self.asrModeCombo = QComboBox(self)
        self.asrModeCombo.setObjectName("asrModeCombo")
        self.asrModeCombo.addItem("离线 Vosk（推荐）", "offline")
        self.asrModeCombo.addItem("在线 OpenAI 兼容（Whisper）", "online")
        self.asrModeCombo.addItem("关闭语音输入", "disabled")
        form.addRow("识别模式：", self.asrModeCombo)

        model_row = QWidget(self)
        model_row.setObjectName("asrOfflineModelRow")
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(8)
        self.asrModelPathEdit = self._line_edit(
            "asrModelPathEdit", "相对数据目录或绝对路径"
        )
        model_layout.addWidget(self.asrModelPathEdit, 1)
        self.asrModelBrowseButton = QPushButton("浏览…", model_row)
        self.asrModelBrowseButton.setObjectName("asrModelBrowseButton")
        self.asrModelBrowseButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.asrModelBrowseButton.clicked.connect(self._browse_model_dir)
        model_layout.addWidget(self.asrModelBrowseButton, 0)
        form.addRow("离线模型目录：", model_row)

        self.asrOnlineBaseUrlEdit = self._line_edit(
            "asrOnlineBaseUrlEdit", "例如 https://api.openai.com/v1"
        )
        form.addRow("在线 Base URL：", self.asrOnlineBaseUrlEdit)

        self.asrOnlineModelEdit = self._line_edit(
            "asrOnlineModelEdit", "例如 whisper-1"
        )
        form.addRow("在线模型：", self.asrOnlineModelEdit)

        self.asrOnlineApiKeyEdit = self._line_edit("asrOnlineApiKeyEdit")
        online_key_row, _, _ = self._key_row("asr", self.asrOnlineApiKeyEdit)
        for button in online_key_row.findChildren(QPushButton):
            if button.isCheckable():
                button.setObjectName("asrOnlineKeyToggleButton")
            else:
                button.setObjectName("asrOnlineClearKeyButton")
        form.addRow("在线 API Key：", online_key_row)
        self.asrOnlineKeyStatusLabel = self._status_label("asrOnlineKeyStatusLabel")
        form.addRow("", self.asrOnlineKeyStatusLabel)
        self._key_status_labels["asr"] = self.asrOnlineKeyStatusLabel
        self.asrOnlineApiKeyEdit.textEdited.connect(
            lambda text, w="asr": self._on_key_text_edited(w, text)
        )

        self.asrSilenceSpin = QDoubleSpinBox(self)
        self.asrSilenceSpin.setObjectName("asrSilenceSpin")
        self.asrSilenceSpin.setRange(0.0, 10.0)
        self.asrSilenceSpin.setSingleStep(0.1)
        self.asrSilenceSpin.setDecimals(1)
        self.asrSilenceSpin.setSuffix(" 秒")
        self.asrSilenceSpin.setToolTip("检测到说话后，连续静音达到该时长自动结束录音；0 表示关闭。")
        form.addRow("静音自动结束：", self.asrSilenceSpin)

        self.asrMaxRecordSpin = QDoubleSpinBox(self)
        self.asrMaxRecordSpin.setObjectName("asrMaxRecordSpin")
        self.asrMaxRecordSpin.setRange(1.0, 120.0)
        self.asrMaxRecordSpin.setSingleStep(0.5)
        self.asrMaxRecordSpin.setDecimals(1)
        self.asrMaxRecordSpin.setSuffix(" 秒")
        form.addRow("最长录音：", self.asrMaxRecordSpin)

        self.asrRecognizeTimeoutSpin = QDoubleSpinBox(self)
        self.asrRecognizeTimeoutSpin.setObjectName("asrRecognizeTimeoutSpin")
        self.asrRecognizeTimeoutSpin.setRange(1.0, 60.0)
        self.asrRecognizeTimeoutSpin.setSingleStep(0.5)
        self.asrRecognizeTimeoutSpin.setDecimals(1)
        self.asrRecognizeTimeoutSpin.setSuffix(" 秒")
        form.addRow("识别超时：", self.asrRecognizeTimeoutSpin)

    def _build_timeout_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "响应超时", "timeoutGroup")
        self.llmFirstTokenTimeoutSpin = QDoubleSpinBox(self)
        self.llmFirstTokenTimeoutSpin.setObjectName("llmFirstTokenTimeoutSpin")
        self.llmFirstTokenTimeoutSpin.setRange(1.0, 60.0)
        self.llmFirstTokenTimeoutSpin.setSingleStep(0.5)
        self.llmFirstTokenTimeoutSpin.setDecimals(1)
        self.llmFirstTokenTimeoutSpin.setSuffix(" 秒")
        self.llmFirstTokenTimeoutSpin.setToolTip("首 Token 目标超时，允许 1–60 秒。")
        form.addRow("首 Token 目标：", self.llmFirstTokenTimeoutSpin)

        self.llmTotalTimeoutSpin = QDoubleSpinBox(self)
        self.llmTotalTimeoutSpin.setObjectName("llmTotalTimeoutSpin")
        self.llmTotalTimeoutSpin.setRange(5.0, 180.0)
        self.llmTotalTimeoutSpin.setSingleStep(1.0)
        self.llmTotalTimeoutSpin.setDecimals(1)
        self.llmTotalTimeoutSpin.setSuffix(" 秒")
        self.llmTotalTimeoutSpin.setToolTip(
            "整体硬超时，允许 5–180 秒；超时后保留部分回答并可点击「继续」。"
        )
        form.addRow("整体硬超时：", self.llmTotalTimeoutSpin)

        self.maxHistorySpin = QSpinBox(self)
        self.maxHistorySpin.setObjectName("maxHistorySpin")
        self.maxHistorySpin.setRange(0, 40)
        self.maxHistorySpin.setSuffix(" 条")
        self.maxHistorySpin.setToolTip("发送给模型的历史消息最多条数，允许 0–40。")
        form.addRow("历史消息条数：", self.maxHistorySpin)

    def _build_storage_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "存储路径", "storageGroup")
        self.storageRootLabel = QLabel("", self)
        self.storageRootLabel.setObjectName("storageRootLabel")
        self.storageRootLabel.setWordWrap(True)
        set_text_selectable(self.storageRootLabel)
        form.addRow("当前数据目录：", self.storageRootLabel)

        self.storageConfigPathLabel = QLabel("", self)
        self.storageConfigPathLabel.setObjectName("storageConfigPathLabel")
        self.storageConfigPathLabel.setWordWrap(True)
        set_text_selectable(self.storageConfigPathLabel)
        form.addRow("当前配置文件：", self.storageConfigPathLabel)

        buttons_row = QWidget(self)
        buttons_layout = QHBoxLayout(buttons_row)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(8)
        self.changeStorageButton = QPushButton("更改数据目录…", buttons_row)
        self.changeStorageButton.setObjectName("changeStorageButton")
        self.changeStorageButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.changeStorageButton.clicked.connect(self.change_data_directory)
        self.openDataDirButton = QPushButton("打开数据目录", buttons_row)
        self.openDataDirButton.setObjectName("openDataDirButton")
        self.openDataDirButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.openDataDirButton.clicked.connect(self.open_data_directory)
        self.exportConfigButton = QPushButton("导出配置…", buttons_row)
        self.exportConfigButton.setObjectName("exportConfigButton")
        self.exportConfigButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exportConfigButton.clicked.connect(self.export_config)
        self.importConfigButton = QPushButton("导入配置…", buttons_row)
        self.importConfigButton.setObjectName("importConfigButton")
        self.importConfigButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.importConfigButton.clicked.connect(self.import_config)
        for button in (
            self.changeStorageButton,
            self.openDataDirButton,
            self.exportConfigButton,
            self.importConfigButton,
        ):
            buttons_layout.addWidget(button)
        buttons_layout.addStretch(1)
        form.addRow("", buttons_row)

        hint = QLabel(
            "更改数据目录会校验可写性、复制旧配置并保存路径指针；导出配置时可选择是否包含经口令加密的 API Key。",
            self,
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        form.addRow("", hint)

    def _build_ui_group(self, parent: QWidget) -> None:
        group, form = self._group(parent, "界面字号", "uiGroup")
        row = QWidget(self)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(12)
        self.fontScaleSlider = QSlider(Qt.Orientation.Horizontal, row)
        self.fontScaleSlider.setObjectName("fontScaleSlider")
        self.fontScaleSlider.setRange(90, 140)
        self.fontScaleSlider.setSingleStep(5)
        self.fontScaleSlider.setPageStep(5)
        self.fontScaleSlider.setTickInterval(10)
        self.fontScaleSlider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.fontScaleSlider.valueChanged.connect(self._on_font_scale_changed)
        row_layout.addWidget(self.fontScaleSlider, 1)
        self.fontScaleValueLabel = QLabel("100%", row)
        self.fontScaleValueLabel.setObjectName("fontScaleValueLabel")
        self.fontScaleValueLabel.setMinimumWidth(64)
        self.fontScaleValueLabel.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_layout.addWidget(self.fontScaleValueLabel, 0)
        form.addRow("普通模式字号：", row)
        note = QLabel(
            "普通模式按 90%–140% 缩放；上课模式自动保证所有可见文字不低于 24px。",
            self,
        )
        note.setObjectName("hintLabel")
        note.setWordWrap(True)
        form.addRow("", note)

    # ------------------------------------------------------------ loading
    def _default_path_placeholder(self) -> str:
        return str(Path(self.app_dir) / "TeacherAgent")

    def load_from_config(self) -> None:
        self._loading = True
        try:
            cfg = self.manager.config
            self.llmBaseUrlEdit.setText(str(cfg.llm.base_url))
            self.llmModelEdit.setText(str(cfg.llm.model))
            self.llmTemperatureSpin.setValue(float(cfg.llm.temperature))
            self.llmMaxTokensSpin.setValue(int(cfg.llm.max_tokens))
            self.llmSystemPromptEdit.setPlainText(str(cfg.llm.system_prompt))

            self._set_combo_data(self.searchProviderCombo, str(cfg.search.provider))
            self.searchBaseUrlEdit.setText(str(cfg.search.base_url))
            self.searchTimeoutSpin.setValue(float(cfg.search.timeout))
            self.searchResultsSpin.setValue(int(cfg.search.max_results))

            self._set_combo_data(self.asrModeCombo, str(cfg.asr.mode))
            self.asrModelPathEdit.setText(str(cfg.asr.offline_model_path))
            self.asrOnlineBaseUrlEdit.setText(str(cfg.asr.online_base_url))
            self.asrOnlineModelEdit.setText(str(cfg.asr.online_model))
            self.asrSilenceSpin.setValue(float(cfg.asr.silence_seconds))
            self.asrMaxRecordSpin.setValue(float(cfg.asr.max_record_seconds))
            self.asrRecognizeTimeoutSpin.setValue(float(cfg.asr.recognize_timeout))

            self.llmFirstTokenTimeoutSpin.setValue(float(cfg.llm.first_token_timeout))
            self.llmTotalTimeoutSpin.setValue(float(cfg.llm.total_timeout))
            self.maxHistorySpin.setValue(int(cfg.llm.max_history_messages))

            percent = int(round(float(cfg.ui.font_scale) * 100))
            percent = max(90, min(140, percent))
            self.fontScaleSlider.setValue(percent)
            self.fontScaleValueLabel.setText(f"{percent}%")

            for which in ("llm", "search", "asr"):
                self._clear_flags[which] = False
                edit = self._key_edits[which]
                edit.clear()
                edit.setEchoMode(QLineEdit.EchoMode.Password)
                toggle = self._key_toggle_buttons[which]
                toggle.setChecked(False)
                toggle.setText("显示")
                self._update_key_status(which)

            wb = getattr(cfg, "workbuddy", None)
            wb_provider = "workbuddy"
            wb_region = "cn"
            wb_vault_dir = DEFAULT_WB_VAULT_DIR
            wb_account_id = ""
            wb_reasoning = ""
            wb_credits = 5
            wb_catalog = 6.0
            if wb is not None:
                wb_provider = str(getattr(wb, "provider", "workbuddy") or "workbuddy")
                wb_region = str(getattr(wb, "region", "cn") or "cn")
                wb_vault_dir = str(getattr(wb, "vault_dir", "") or "")
                wb_account_id = str(getattr(wb, "account_id", "") or "")
                wb_reasoning = str(getattr(wb, "reasoning_effort", "") or "")
                try:
                    wb_credits = int(getattr(wb, "credits_refresh_minutes", 5))
                except (TypeError, ValueError):
                    wb_credits = 5
                try:
                    wb_catalog = float(getattr(wb, "catalog_refresh_hours", 6.0))
                except (TypeError, ValueError):
                    wb_catalog = 6.0
            self._set_combo_data(self.wbProviderCombo, wb_provider)
            self._set_combo_data(self.wbRegionCombo, wb_region)
            self.wbVaultDirEdit.setText(wb_vault_dir)
            self._set_combo_data(self.wbReasoningEffortCombo, wb_reasoning)
            self.wbCreditsRefreshSpin.setValue(max(1, min(60, wb_credits)))
            self.wbCatalogRefreshSpin.setValue(max(1.0, min(24.0, wb_catalog)))
            self._wb_loading_account_id = wb_account_id
            self.wbImportStatusLabel.setText("")
            self._update_search_base_visibility()
        finally:
            self._loading = False
        self.refresh_paths()
        self.saveStatusLabel.setText("")

    @staticmethod
    def _set_combo_data(combo: QComboBox, data: str) -> None:
        index = combo.findData(data)
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setCurrentIndex(0)

    def current_provider(self) -> str:
        data = self.searchProviderCombo.currentData()
        return str(data) if data else "none"

    def current_asr_mode(self) -> str:
        data = self.asrModeCombo.currentData()
        return str(data) if data else "offline"

    def refresh_paths(self) -> None:
        config_path = str(getattr(self.manager, "config_path", self.paths.config_file))
        self.configPathLabel.setText(config_path)
        self.storageRootLabel.setText(str(self.paths.root))
        self.storageConfigPathLabel.setText(config_path)
        desired = self._wb_loading_account_id
        self._wb_loading_account_id = None
        if desired is None:
            desired = self._current_wb_account_id()
        self._reload_wb_accounts(desired_account_id=desired)

    # ---------------------------------------------------------- key fields
    def _key_enc(self, which: str) -> str:
        cfg = self.manager.config
        if which == "llm":
            return str(cfg.llm.api_key_enc or "")
        if which == "search":
            return str(cfg.search.api_key_enc or "")
        return str(cfg.asr.online_api_key_enc or "")

    def _update_key_status(self, which: str) -> None:
        label = self._key_status_labels.get(which)
        if label is None:
            return
        if self._clear_flags.get(which):
            label.setText("保存后将清除已保存的 Key")
        elif self._key_enc(which):
            label.setText("已保存 Key（留空保持不变）")
        else:
            label.setText("未设置 Key")

    def _on_key_text_edited(self, which: str, text: str) -> None:
        label = self._key_status_labels.get(which)
        if label is None:
            return
        if text.strip():
            self._clear_flags[which] = False
            label.setText("输入了新 Key，保存后生效（输入框不会显示已保存的 Key）")
        else:
            self._update_key_status(which)

    def _toggle_echo(self, edit: QLineEdit, button: QPushButton) -> None:
        if button.isChecked():
            edit.setEchoMode(QLineEdit.EchoMode.Normal)
            button.setText("隐藏")
        else:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            button.setText("显示")

    def _mark_clear_key(self, which: str) -> None:
        edit = self._key_edits.get(which)
        if edit is not None:
            edit.clear()
            edit.setEchoMode(QLineEdit.EchoMode.Password)
        toggle = self._key_toggle_buttons.get(which)
        if toggle is not None:
            toggle.setChecked(False)
            toggle.setText("显示")
        self._clear_flags[which] = True
        self._update_key_status(which)

    def _apply_key_changes(self) -> None:
        changed = False
        actions = (
            ("llm", self.manager.set_llm_api_key),
            ("search", self.manager.set_search_api_key),
            ("asr", self.manager.set_asr_online_api_key),
        )
        for which, setter in actions:
            edit = self._key_edits[which]
            text = edit.text().strip()
            if text:
                setter(text)
                changed = True
            elif self._clear_flags.get(which):
                setter("")
                changed = True
        # ConfigManager setters may already persist; a final save guarantees the
        # encrypted fields and other settings land in the same config file.
        self.manager.save()
        if changed:
            for edit in self._key_edits.values():
                edit.clear()

    # ------------------------------------------------------------- actions
    def _on_font_scale_changed(self, value: int) -> None:
        self.fontScaleValueLabel.setText(f"{value}%")

    def _on_search_provider_changed(self, _index: int) -> None:
        self._update_search_provider_state()

    def _update_search_base_visibility(self) -> None:
        self._update_search_provider_state()

    def _update_search_provider_state(self) -> None:
        provider = self.current_provider()
        if hasattr(self, "searchBaseUrlRow"):
            self.searchBaseUrlRow.setVisible(provider == "searxng")
        if hasattr(self, "searchApiKeyEdit"):
            self.searchApiKeyEdit.setEnabled(provider in ("tavily", "bocha"))
        if hasattr(self, "searchWorkBuddyHintLabel"):
            self.searchWorkBuddyHintLabel.setVisible(provider == "workbuddy")

    # --------------------------------------------------------- WorkBuddy
    def _current_wb_provider(self) -> str:
        data = self.wbProviderCombo.currentData()
        return str(data) if data in ("workbuddy", "openai") else "workbuddy"

    def _current_wb_region(self) -> str:
        data = self.wbRegionCombo.currentData()
        return str(data) if data in ("cn", "global") else "cn"

    def _current_wb_account_id(self) -> str:
        data = self.wbAccountCombo.currentData()
        return str(data) if data else ""

    def _current_wb_reasoning_effort(self) -> str:
        data = self.wbReasoningEffortCombo.currentData()
        value = str(data) if data is not None else ""
        return value if value in ("", "low", "medium", "high", "max") else ""

    @staticmethod
    def _wb_account_label(account: Any) -> str:
        name = (
            str(getattr(account, "nickname", "") or "").strip()
            or str(getattr(account, "display_name", "") or "").strip()
            or str(getattr(account, "uid", "") or "").strip()
            or "账号"
        )
        region = str(getattr(account, "region", "") or "").strip()
        account_id = str(getattr(account, "account_id", "") or "").strip()
        short_id = (account_id[:8] + "…") if len(account_id) > 8 else account_id
        source = str(getattr(account, "source", "") or "").strip()
        parts = [part for part in (region, short_id, source) if part]
        if parts:
            return f"{name}（{' · '.join(parts)}）"
        return name

    def _set_wb_import_status(self, text: str) -> None:
        self.wbImportStatusLabel.setText(text)

    def _reload_wb_accounts(self, desired_account_id: str | None = None) -> None:
        if self._wb_reloading_accounts:
            return
        region = self._current_wb_region()
        if desired_account_id is None:
            desired_account_id = self._current_wb_account_id()
        desired = str(desired_account_id or "")
        self._wb_reloading_accounts = True
        try:
            self.wbAccountCombo.clear()
            self.wbAccountCombo.addItem("自动选择（第一个可用账号）", "")
            vault_dir = self.wbVaultDirEdit.text().strip()
            accounts: list[Any] = []
            try:
                from app.core.workbuddy import list_accounts
                accounts = list(
                    list_accounts(self.paths.root, vault_dir, auto_import=True) or []
                )
            except AppError as exc:
                self._set_wb_import_status(f"读取账号失败：{exc.message}")
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 WorkBuddy 账号失败：%s", type(exc).__name__)
                self._set_wb_import_status(f"读取账号失败：{type(exc).__name__}")
            matched = False
            for account in accounts:
                acc_region = str(getattr(account, "region", "") or "").strip().lower()
                if acc_region and acc_region != region:
                    continue
                account_id = str(getattr(account, "account_id", "") or "").strip()
                if not account_id:
                    continue
                self.wbAccountCombo.addItem(self._wb_account_label(account), account_id)
                if account_id == desired:
                    matched = True
            if desired and matched:
                self.wbAccountCombo.setCurrentIndex(
                    max(0, self.wbAccountCombo.findData(desired))
                )
            else:
                self.wbAccountCombo.setCurrentIndex(0)
        finally:
            self._wb_reloading_accounts = False
            self._update_wb_logout_button_state()

    def _update_wb_logout_button_state(self, _index: int = 0) -> None:
        button = getattr(self, "wbLogoutAccountButton", None)
        if button is None:
            return
        try:
            has_account = bool(str(self.wbAccountCombo.currentData() or "").strip())
        except Exception:
            has_account = False
        button.setEnabled(has_account)

    def _on_wb_logout_account(self) -> None:
        if self._wb_reloading_accounts:
            return
        account_id = self._current_wb_account_id()
        if not account_id:
            self._set_wb_import_status("请先在下拉里选择一个账号")
            return
        region = self._current_wb_region()
        confirm_text = (
            f"确定要退出账号 {account_id} 吗？\n\n"
            "退出后该账号将从本机账号库移除，不再自动从 vault 导入；"
            "以后仍可通过「从 vault 导入账号」、导入账号 JSON 或扫码登录重新恢复。"
        )
        try:
            answer = QMessageBox.question(
                self,
                "退出账号",
                confirm_text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("显示退出 WorkBuddy 账号确认框失败：%s", type(exc).__name__)
            self._set_wb_import_status(
                f"退出账号失败：{self._wb_error_text(exc)}"
            )
            return
        if answer != QMessageBox.StandardButton.Yes:
            return
        cfg = getattr(self.manager, "config", None)
        wb_cfg = getattr(cfg, "workbuddy", None)
        before_account_id = str(getattr(wb_cfg, "account_id", "") or "")
        try:
            from app.core.workbuddy import logout_account

            logout_account(
                self.paths.root,
                region,
                account_id,
                config_manager=self.manager,
            )
        except AppError as exc:
            try:
                self._reload_wb_accounts(desired_account_id="")
            except Exception:
                pass
            self._set_wb_import_status(
                f"退出账号失败：{self._wb_error_text(exc)}"
            )
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("退出 WorkBuddy 账号失败：%s", type(exc).__name__)
            try:
                self._reload_wb_accounts(desired_account_id="")
            except Exception:
                pass
            self._set_wb_import_status(
                f"退出账号失败：{self._wb_error_text(exc)}"
            )
            return
        self._reload_wb_accounts(desired_account_id="")
        self._set_wb_import_status(f"已退出账号 {account_id}")
        after_account_id = str(getattr(wb_cfg, "account_id", "") or "")
        if cfg is not None and before_account_id != after_account_id:
            try:
                self.configSaved.emit(copy.deepcopy(cfg))
            except Exception:
                pass

    def _on_wb_region_changed(self, _index: int) -> None:
        if self._loading or self._wb_reloading_accounts:
            return
        self._reload_wb_accounts()

    def _on_wb_refresh_accounts(self) -> None:
        self._set_wb_import_status("")
        self._reload_wb_accounts()

    def _on_wb_vault_edited(self) -> None:
        if self._loading:
            return
        self._reload_wb_accounts()

    def _browse_wb_vault_dir(self) -> None:
        current = self.wbVaultDirEdit.text().strip()
        start = current if current else DEFAULT_WB_VAULT_DIR
        chosen = QFileDialog.getExistingDirectory(
            self, "选择 WorkBuddy vault 目录", start
        )
        if chosen:
            self.wbVaultDirEdit.setText(chosen)
            self._reload_wb_accounts()

    def _on_wb_import_vault(self) -> None:
        vault_dir = self.wbVaultDirEdit.text().strip()
        if not vault_dir:
            self._set_wb_import_status("导入失败：请先填写 WorkBuddy vault 目录")
            return
        try:
            from app.core.workbuddy import import_vault_accounts
            count = int(import_vault_accounts(self.paths.root, vault_dir) or 0)
        except AppError as exc:
            self._set_wb_import_status(f"导入失败：{exc.message}")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("从 vault 导入 WorkBuddy 账号失败：%s", type(exc).__name__)
            self._set_wb_import_status(f"导入失败：{type(exc).__name__}")
            return
        self._reload_wb_accounts()
        self._set_wb_import_status(f"已导入/更新 {count} 个账号")

    def _on_wb_import_account_json(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "导入 WorkBuddy 账号 JSON",
            str(self.paths.root / "exports"),
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if not filename:
            return
        try:
            from app.core.workbuddy import import_account_file
            imported = list(import_account_file(self.paths.root, Path(filename)) or [])
            count = len(imported)
        except AppError as exc:
            self._set_wb_import_status(f"导入失败：{exc.message}")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("导入 WorkBuddy 账号 JSON 失败：%s", type(exc).__name__)
            self._set_wb_import_status(f"导入失败：{type(exc).__name__}")
            return
        self._reload_wb_accounts()
        self._set_wb_import_status(f"已导入/更新 {count} 个账号")

    @staticmethod
    def _wb_error_text(error: Any, default: str = "未知错误") -> str:
        message = getattr(error, "message", None)
        if isinstance(message, str) and message.strip():
            return message.strip()
        try:
            text = str(error or "").strip()
        except Exception:
            text = ""
        return text or default

    def _on_wb_login(self) -> None:
        if self._current_wb_region() != "cn":
            self._set_wb_import_status(
                "扫码登录目前仅支持国内 CN 账号；请先把账号区域切换为国内 CN，或使用 vault/JSON 导入。"
            )
            return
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
            dialog = WorkBuddyLoginDialog(self.paths.root, self, poll_interval=2.0)
        except Exception as exc:
            self._set_wb_import_status(
                f"无法打开扫码登录：{self._wb_error_text(exc)}"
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
            self._set_wb_import_status(
                f"无法打开扫码登录：{self._wb_error_text(exc)}"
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
        self._close_wb_login_dialog()

    def _close_wb_login_dialog(self) -> None:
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

    def sync_workbuddy_account(self, region: str, account_id: str) -> None:
        target_region = str(region or "").strip().lower()
        if target_region not in ("cn", "global"):
            target_region = "cn"
        try:
            blocked = self.wbRegionCombo.blockSignals(True)
            try:
                self._set_combo_data(self.wbRegionCombo, target_region)
            finally:
                self.wbRegionCombo.blockSignals(blocked)
        except Exception:
            pass
        target_account_id = str(account_id or "").strip()
        try:
            self._reload_wb_accounts(desired_account_id=target_account_id)
            if target_account_id:
                index = self.wbAccountCombo.findData(target_account_id)
                if index >= 0:
                    self.wbAccountCombo.setCurrentIndex(index)
        except Exception as exc:
            self._set_wb_import_status(
                f"账号已添加，但同步账号列表失败：{self._wb_error_text(exc)}"
            )

    def _on_wb_login_account_added(self, account: Any) -> None:
        if self._wb_login_dialog is None:
            return
        sender = self.sender()
        if sender is not None and sender is not self._wb_login_dialog:
            return
        account_id = str(getattr(account, "account_id", "") or "").strip()
        try:
            blocked = self.wbRegionCombo.blockSignals(True)
            try:
                self._set_combo_data(self.wbRegionCombo, "cn")
            finally:
                self.wbRegionCombo.blockSignals(blocked)
        except Exception:
            pass
        try:
            self._reload_wb_accounts(desired_account_id=account_id)
            if account_id:
                index = self.wbAccountCombo.findData(account_id)
                if index >= 0:
                    self.wbAccountCombo.setCurrentIndex(index)
        except Exception as exc:
            self._set_wb_import_status(
                f"账号已添加，但刷新账号列表失败：{self._wb_error_text(exc)}"
            )
            return
        try:
            cfg = self.manager.config
            wb = getattr(cfg, "workbuddy", None)
            if wb is None:
                raise RuntimeError("配置中缺少 WorkBuddy 设置")
            wb.region = "cn"
            if account_id:
                wb.account_id = account_id
            self.manager.save()
            self.configSaved.emit(copy.deepcopy(cfg))
        except Exception as exc:
            self._set_wb_import_status(
                f"账号已扫码添加，但保存账号选择失败：{self._wb_error_text(exc)}"
            )
            return
        if account is not None:
            label_text = self._wb_account_label(account)
        else:
            label_text = "WorkBuddy 账号（cn）"
        self._set_wb_import_status(f"已扫码添加并选中账号：{label_text}")

    def _browse_model_dir(self) -> None:
        current = self.asrModelPathEdit.text().strip()
        start = current if current else str(self.paths.root / "models")
        chosen = QFileDialog.getExistingDirectory(
            self, "选择离线语音识别模型目录", start
        )
        if chosen:
            self.asrModelPathEdit.setText(chosen)

    def _validated_http_url(self, value: str, label: str, widget: QWidget) -> str:
        value = value.strip()
        if not re.match(r"^https?://", value, re.IGNORECASE):
            raise _ValidationError(
                f"{label} 必须以 http:// 或 https:// 开头", widget
            )
        return value

    def _save_error(self, message: str, widget: QWidget | None = None) -> None:
        self.saveStatusLabel.setText(f"保存失败：{message}")
        if widget is not None:
            widget.setFocus()

    def save_settings(self) -> None:
        try:
            cfg = copy.deepcopy(self.manager.config)
            llm_base = self._validated_http_url(
                self.llmBaseUrlEdit.text(), "模型 API Base URL", self.llmBaseUrlEdit
            )
            llm_model = self.llmModelEdit.text().strip()
            if not llm_model:
                raise _ValidationError("模型名称不能为空", self.llmModelEdit)
            prompt = self.llmSystemPromptEdit.toPlainText().strip()
            if not prompt:
                prompt = DEFAULT_SYSTEM_PROMPT

            provider = self.current_provider()
            search_base = self.searchBaseUrlEdit.text().strip()
            if provider == "searxng":
                search_base = self._validated_http_url(
                    search_base, "SearXNG Base URL", self.searchBaseUrlEdit
                )
            else:
                search_base = ""

            asr_mode = self.current_asr_mode()
            offline_path = self.asrModelPathEdit.text().strip()
            if asr_mode == "offline" and not offline_path:
                raise _ValidationError(
                    "离线模型目录不能为空", self.asrModelPathEdit
                )
            online_base = self.asrOnlineBaseUrlEdit.text().strip()
            online_model = self.asrOnlineModelEdit.text().strip()
            if asr_mode == "online":
                online_base = self._validated_http_url(
                    online_base, "在线语音识别 Base URL", self.asrOnlineBaseUrlEdit
                )
                if not online_model:
                    raise _ValidationError(
                        "在线语音识别模型不能为空", self.asrOnlineModelEdit
                    )
            else:
                if online_base and not re.match(r"^https?://", online_base, re.IGNORECASE):
                    raise _ValidationError(
                        "在线语音识别 Base URL 必须以 http:// 或 https:// 开头",
                        self.asrOnlineBaseUrlEdit,
                    )

            cfg.llm.base_url = llm_base
            cfg.llm.model = llm_model
            cfg.llm.temperature = float(self.llmTemperatureSpin.value())
            cfg.llm.max_tokens = int(self.llmMaxTokensSpin.value())
            cfg.llm.system_prompt = prompt
            cfg.llm.first_token_timeout = float(self.llmFirstTokenTimeoutSpin.value())
            cfg.llm.total_timeout = float(self.llmTotalTimeoutSpin.value())
            cfg.llm.max_history_messages = int(self.maxHistorySpin.value())

            cfg.search.provider = provider
            cfg.search.base_url = search_base
            cfg.search.timeout = float(self.searchTimeoutSpin.value())
            cfg.search.max_results = int(self.searchResultsSpin.value())

            cfg.asr.mode = asr_mode
            cfg.asr.offline_model_path = offline_path
            cfg.asr.online_base_url = online_base or cfg.asr.online_base_url
            cfg.asr.online_model = online_model or cfg.asr.online_model
            cfg.asr.silence_seconds = float(self.asrSilenceSpin.value())
            cfg.asr.max_record_seconds = float(self.asrMaxRecordSpin.value())
            cfg.asr.recognize_timeout = float(self.asrRecognizeTimeoutSpin.value())

            wb = getattr(cfg, "workbuddy", None)
            if wb is not None:
                wb_vault_dir = self.wbVaultDirEdit.text().strip()
                wb_account_id = self._current_wb_account_id()
                if wb_account_id and self.wbAccountCombo.findData(wb_account_id) < 0:
                    wb_account_id = ""
                wb.provider = self._current_wb_provider()
                wb.region = self._current_wb_region()
                wb.vault_dir = wb_vault_dir
                wb.account_id = wb_account_id
                wb.reasoning_effort = self._current_wb_reasoning_effort()
                wb.credits_refresh_minutes = int(
                    max(1, min(60, int(self.wbCreditsRefreshSpin.value())))
                )
                wb.catalog_refresh_hours = float(
                    max(1.0, min(24.0, float(self.wbCatalogRefreshSpin.value())))
                )

            cfg.ui.font_scale = float(self.fontScaleSlider.value()) / 100.0
            cfg.sanitize()
            self.manager.save(cfg)
            self._apply_key_changes()
            self.manager.save()
        except _ValidationError as exc:
            self._save_error(exc.message, exc.widget)
            return
        except AppError as exc:
            self._save_error(str(exc.message))
            return
        except Exception as exc:
            self._save_error(str(exc) or "未知错误")
            return

        self.load_from_config()
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.saveStatusLabel.setText(f"已保存并生效 · {timestamp}")
        self.configSaved.emit(self.manager.config)

    # --------------------------------------------------------- storage / io
    def change_data_directory(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "选择新的数据目录", str(self.paths.root)
        )
        if not chosen:
            return
        try:
            new_paths = switch_storage_root(self.paths, chosen, self.app_dir)
            new_manager = ConfigManager(new_paths)
            new_manager.load()
            setup_logging(new_paths.logs_dir)
        except AppError as exc:
            QMessageBox.critical(self, "更改数据目录失败", exc.message)
            self.saveStatusLabel.setText(f"更改数据目录失败：{exc.message}")
            return
        except Exception as exc:
            message = str(exc) or "未知错误"
            QMessageBox.critical(self, "更改数据目录失败", message)
            self.saveStatusLabel.setText(f"更改数据目录失败：{message}")
            return
        self.paths = new_paths
        self.manager = new_manager
        self.load_from_config()
        self.saveStatusLabel.setText(f"数据目录已切换并生效 · {new_paths.root}")
        self.storageChanged.emit(new_paths, new_manager)

    def open_data_directory(self) -> None:
        try:
            self.paths.root.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root)))
        except Exception as exc:
            self.saveStatusLabel.setText(f"无法打开数据目录：{exc}")

    def export_config(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d")
        default_path = self.paths.root / "exports" / f"teacher-helper-config-{stamp}.json"
        try:
            default_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "导出配置",
            str(default_path),
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if not filename:
            return
        answer = QMessageBox.question(
            self,
            "导出配置",
            "是否将 API Key 包含在导出文件中？\n包含 Key 时必须设置至少 6 位导出密码。",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return
        passphrase: str | None = None
        if answer == QMessageBox.StandardButton.Yes:
            password, ok = QInputDialog.getText(
                self,
                "设置导出密码",
                "请输入导出密码（至少 6 位）：",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return
            if len(password) < 6:
                QMessageBox.warning(self, "导出密码不符合要求", "导出密码至少需要 6 位。")
                self.saveStatusLabel.setText("导出失败：导出密码至少 6 位")
                return
            confirm, ok = QInputDialog.getText(
                self,
                "确认导出密码",
                "请再次输入导出密码：",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return
            if password != confirm:
                QMessageBox.warning(self, "导出密码不一致", "两次输入的导出密码不一致。")
                self.saveStatusLabel.setText("导出失败：两次输入的导出密码不一致")
                return
            passphrase = password
        try:
            self.manager.export_config(Path(filename), passphrase=passphrase)
        except Exception as exc:
            message = str(getattr(exc, "message", "") or exc or "未知错误")
            QMessageBox.critical(self, "导出失败", message)
            self.saveStatusLabel.setText(f"导出失败：{message}")
            return
        self.saveStatusLabel.setText(f"配置已导出：{filename}")
        QMessageBox.information(self, "导出成功", f"配置已导出到：\n{filename}")

    def import_config(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "导入配置",
            str(self.paths.root / "exports"),
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if not filename:
            return
        source = Path(filename)
        passphrase: str | None = None
        try:
            has_secrets = bool(self.manager.export_has_secrets(source))
        except Exception as exc:
            message = str(getattr(exc, "message", "") or exc or "未知错误")
            QMessageBox.critical(self, "导入失败", message)
            self.saveStatusLabel.setText(f"导入失败：{message}")
            return
        if has_secrets:
            password, ok = QInputDialog.getText(
                self,
                "导入配置",
                "该配置文件包含加密的 API Key，请输入导出密码：",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return
            passphrase = password
        try:
            self.manager.import_config(source, passphrase=passphrase)
            try:
                setup_logging(self.paths.logs_dir)
            except Exception:
                pass
        except Exception as exc:
            message = str(getattr(exc, "message", "") or exc or "未知错误")
            QMessageBox.critical(self, "导入失败", message)
            self.saveStatusLabel.setText(f"导入失败：{message}")
            return
        self.load_from_config()
        self.saveStatusLabel.setText("已导入并生效")
        self.configSaved.emit(self.manager.config)
        QMessageBox.information(self, "导入成功", "配置已导入并生效。")

    def shutdown(self, timeout: float = 0.0) -> None:
        self._close_wb_login_dialog()
