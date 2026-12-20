from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Iterable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

RISK_NOTICE = (
    "WorkBuddy 为非官方接入，上游收紧可能导致不可用或账号封禁，仅供个人学习。"
)


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def format_credit(value: Any) -> str:
    number = _to_float(value)
    if number is None:
        return "--"
    if abs(number - round(number)) < 0.05:
        return f"{int(round(number)):,}"
    return f"{number:,.1f}"


def format_epoch_ms(ms: Any, *, with_date: bool = False) -> str:
    number = _to_float(ms)
    if number is None or number <= 0:
        return ""
    if number < 1e11:  # tolerate seconds
        number *= 1000.0
    try:
        stamp = datetime.fromtimestamp(number / 1000.0)
    except (OverflowError, OSError, ValueError):
        return ""
    now = datetime.now()
    if with_date or stamp.date() != now.date():
        return stamp.strftime("%Y-%m-%d %H:%M")
    return stamp.strftime("%H:%M")


def normalize_region(region: Any) -> str:
    text = str(region or "").strip().lower()
    if text in ("global", "intl", "international", "world"):
        return "global"
    return "cn"


def region_short(region: Any) -> str:
    return "全球" if normalize_region(region) == "global" else "CN"


def region_display(region: Any) -> str:
    return "全球版" if normalize_region(region) == "global" else "CN 国内版"


def short_text(text: Any, limit: int = 28) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)] + "…"


def mask_account_id(account_id: Any) -> str:
    value = str(account_id or "").strip()
    if not value:
        return ""
    if len(value) <= 8:
        return value
    return value[:8] + "…"


def model_multiplier(model: Any) -> float | None:
    value = getattr(model, "credit_multiplier", None)
    if value is None and isinstance(model, dict):
        value = model.get("credit_multiplier")
    return _to_float(value)


def model_is_free(model: Any) -> bool:
    value = getattr(model, "is_free", None)
    if value is None and isinstance(model, dict):
        value = model.get("is_free")
    return bool(value)


def model_id(model: Any) -> str:
    if isinstance(model, dict):
        return str(model.get("id") or "")
    return str(getattr(model, "id", "") or "")


def model_name(model: Any) -> str:
    if isinstance(model, dict):
        return str(model.get("name") or model.get("id") or "")
    return str(getattr(model, "name", "") or getattr(model, "id", "") or "")


def model_display_text(model: Any) -> str:
    text = model_name(model)
    multiplier = model_multiplier(model)
    if multiplier is not None:
        text += f" · x{multiplier:.2f}"
    if model_is_free(model):
        text += " · 免费"
    return text


def model_info_text(model: Any) -> str:
    if model is None:
        return ""
    parts: list[str] = []
    multiplier = model_multiplier(model)
    if multiplier is not None:
        parts.append(f"倍率 x{multiplier:.2f}")
    if model_is_free(model):
        parts.append("免费")
    return " · ".join(parts)


def account_label(account: Any) -> str:
    label = getattr(account, "label", None)
    if label:
        return str(label)
    for key in ("display_name", "nickname", "uid", "account_id"):
        value = getattr(account, key, None)
        if value:
            return str(value)
    return ""


def account_id_of(account: Any) -> str:
    return str(getattr(account, "account_id", "") or "")


def account_region_of(account: Any) -> str:
    return normalize_region(getattr(account, "region", "") or "cn")


def _escape(text: Any) -> str:
    return html.escape(str(text or ""))


def packages_html(
    credits: Any,
    *,
    loading: bool = False,
    error: str = "",
) -> str:
    if error and credits is None:
        return f'<span class="credits-error">读取失败：{_escape(error)}</span>'
    if credits is None:
        return "正在读取积分…" if loading else "暂无积分数据"
    if isinstance(credits, dict):
        message = credits.get("error")
        if message:
            return f'<span class="credits-error">读取失败：{_escape(message)}</span>'
        return "暂无积分数据"
    parts: list[str] = []
    expiring = _to_float(getattr(credits, "expiring_amount", None))
    if expiring is None:
        expiring = _to_float(getattr(credits, "expiring_soon", None))
    if expiring is not None and expiring > 0:
        when = format_epoch_ms(getattr(credits, "nearest_expiry_ms", None), with_date=True)
        suffix = f"（最近 {when}）" if when else ""
        parts.append(
            f'<div class="credits-warning">即将到期：{format_credit(expiring)} 积分{suffix}</div>'
        )
    resetting = _to_float(getattr(credits, "resetting_amount", None))
    if resetting is None:
        resetting = _to_float(getattr(credits, "resetting_soon", None))
    if resetting is not None and resetting > 0:
        when = format_epoch_ms(getattr(credits, "nearest_reset_ms", None), with_date=True)
        suffix = f"（最近 {when}）" if when else ""
        parts.append(
            f'<div class="credits-warning">即将重置：{format_credit(resetting)} 积分{suffix}</div>'
        )
    packages = list(getattr(credits, "packages", None) or [])
    if not packages:
        parts.append('<div class="credits-empty">暂无套餐明细</div>')
        return "".join(parts)
    for package in packages:
        name = _escape(getattr(package, "name", "") or "积分包")
        remain = format_credit(getattr(package, "remain", None))
        size = format_credit(getattr(package, "size", None))
        line = f'<div class="credits-package"><b>{name}</b>：{remain} / {size}'
        if bool(getattr(package, "monthly", False)):
            line += ' <span class="credits-badge">月度</span>'
        line += "</div>"
        parts.append(line)
        details: list[str] = []
        expires = getattr(package, "expires_at_ms", None)
        refresh = getattr(package, "refresh_at_ms", None)
        if expires:
            details.append(f"到期：{_escape(format_epoch_ms(expires, with_date=True))}")
        if refresh:
            details.append(f"重置：{_escape(format_epoch_ms(refresh, with_date=True))}")
        if details:
            parts.append(
                '<div class="credits-package-meta">' + "　".join(details) + "</div>"
            )
    return "".join(parts)


class AccountRow(QFrame):
    clicked = Signal(str, str)

    def __init__(
        self,
        region: str,
        account_id: str,
        label_text: str,
        masked_id: str,
        balance: str,
        is_current: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._region = region
        self._account_id = account_id
        self.setObjectName("accountRow")
        self.setProperty("current", "true" if is_current else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tip = f"{label_text} · {masked_id}" if masked_id else str(label_text)
        tip += "\n当前选用账号" if is_current else "\n点击切换为当前账号"
        self.setToolTip(tip)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)
        dot = QLabel("●", self)
        dot.setObjectName("accountDot")
        row.addWidget(dot, 0)
        name_label = QLabel(short_text(label_text, 24), self)
        name_label.setObjectName("accountNameLabel")
        name_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        name_label.setToolTip(tip)
        row.addWidget(name_label, 1)
        if is_current:
            badge = QLabel("当前选用", self)
            badge.setObjectName("accountCurrentBadge")
            row.addWidget(badge, 0)
        balance_label = QLabel(balance, self)
        balance_label.setObjectName("accountBalanceLabel")
        balance_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(balance_label, 0)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._region, self._account_id)
        super().mouseReleaseEvent(event)


class CreditsPopover(QDialog):
    """Read-only WorkBuddy credits and account switcher."""

    accountSelected = Signal(str, str)
    regionRequested = Signal(str)
    refreshRequested = Signal()
    manageRequested = Signal()
    loginRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("creditsPopover")
        self.setWindowTitle("WorkBuddy 积分")
        self.setModal(False)
        self.setMinimumWidth(480)
        self.resize(540, 640)
        self._accounts: list[Any] = []
        self._credits: dict[str, Any] = {}
        self._selected_account_id = ""
        self._region = "cn"
        self._loading = False
        self._error = ""
        self._fetched_at_ms: int | None = None
        self._populating = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        title = QLabel("WorkBuddy 积分", self)
        title.setObjectName("creditsTitleLabel")
        root.addWidget(title)
        risk = QLabel(
            "WorkBuddy 为非官方接入，上游收紧可能导致不可用或账号封禁，仅供个人学习。"
            "积分信息为只读展示，不提供签到、自动领取或自动切换账号。",
            self,
        )
        risk.setObjectName("creditsRiskLabel")
        risk.setWordWrap(True)
        root.addWidget(risk)

        region_row = QHBoxLayout()
        region_row.setSpacing(8)
        region_label = QLabel("区域", self)
        region_row.addWidget(region_label, 0)
        self.regionCombo = QComboBox(self)
        self.regionCombo.setObjectName("creditsRegionCombo")
        self.regionCombo.addItem("CN 国内版", "cn")
        self.regionCombo.addItem("全球版", "global")
        self.regionCombo.currentIndexChanged.connect(self._on_region_changed)
        region_row.addWidget(self.regionCombo, 0)
        region_row.addStretch(1)
        root.addLayout(region_row)

        section_accounts = QLabel("账号", self)
        section_accounts.setObjectName("creditsSectionLabel")
        root.addWidget(section_accounts)

        self.guideLabel = QLabel("", self)
        self.guideLabel.setObjectName("creditsGuideLabel")
        self.guideLabel.setWordWrap(True)
        self.guideLabel.setVisible(False)
        root.addWidget(self.guideLabel)

        self.goSettingsButton = QPushButton("去设置导入 WorkBuddy 账号", self)
        self.goSettingsButton.setObjectName("creditsGoSettingsButton")
        self.goSettingsButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.goSettingsButton.setVisible(False)
        self.goSettingsButton.clicked.connect(self.manageRequested.emit)
        root.addWidget(self.goSettingsButton)

        self.accountScroll = QScrollArea(self)
        self.accountScroll.setObjectName("creditsAccountScroll")
        self.accountScroll.setWidgetResizable(True)
        self.accountScroll.setFrameShape(QFrame.Shape.NoFrame)
        self.accountScroll.setMaximumHeight(210)
        self.accountContainer = QWidget(self.accountScroll)
        self.accountContainer.setObjectName("accountListContainer")
        self.accountLayout = QVBoxLayout(self.accountContainer)
        self.accountLayout.setContentsMargins(0, 0, 0, 0)
        self.accountLayout.setSpacing(6)
        self.accountScroll.setWidget(self.accountContainer)
        root.addWidget(self.accountScroll)

        section_packages = QLabel("套餐明细", self)
        section_packages.setObjectName("creditsSectionLabel")
        root.addWidget(section_packages)

        self.packagesLabel = QLabel("", self)
        self.packagesLabel.setObjectName("creditsPackagesLabel")
        self.packagesLabel.setWordWrap(True)
        self.packagesLabel.setTextFormat(Qt.TextFormat.RichText)
        self.packagesLabel.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.packagesLabel.setMinimumHeight(120)
        self.packagesLabel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        root.addWidget(self.packagesLabel, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.refreshedLabel = QLabel("最近刷新 —", self)
        self.refreshedLabel.setObjectName("creditsRefreshLabel")
        footer.addWidget(self.refreshedLabel, 1)
        self.refreshButton = QPushButton("刷新", self)
        self.refreshButton.setObjectName("creditsRefreshButton")
        self.refreshButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refreshButton.clicked.connect(self.refreshRequested.emit)
        footer.addWidget(self.refreshButton, 0)
        self.loginButton = QPushButton("扫码登录", self)
        self.loginButton.setObjectName("creditsLoginButton")
        self.loginButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loginButton.setMinimumHeight(44)
        self.loginButton.setToolTip("扫码登录 WorkBuddy（仅支持国内 CN 账号）")
        self.loginButton.clicked.connect(self.loginRequested.emit)
        footer.addWidget(self.loginButton, 0)
        self.manageButton = QPushButton("管理账号/导入", self)
        self.manageButton.setObjectName("creditsManageButton")
        self.manageButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manageButton.clicked.connect(self.manageRequested.emit)
        footer.addWidget(self.manageButton, 0)
        root.addLayout(footer)

    # ------------------------------------------------------------ updates
    def _on_region_changed(self, index: int) -> None:
        if self._populating or index < 0:
            return
        region = normalize_region(self.regionCombo.itemData(index))
        if region != self._region:
            self._region = region
            self.regionRequested.emit(region)

    def set_region(self, region: Any) -> None:
        code = normalize_region(region)
        self._region = code
        self._populating = True
        try:
            index = self.regionCombo.findData(code)
            if index >= 0:
                self.regionCombo.setCurrentIndex(index)
        finally:
            self._populating = False

    def set_accounts(self, accounts: Iterable[Any] | None) -> None:
        self._accounts = list(accounts or [])
        self.refresh_view()

    def set_credits(self, credits_by_id: dict[str, Any] | None) -> None:
        self._credits = dict(credits_by_id or {})
        self.refresh_view()

    def set_selected_account(self, account_id: str) -> None:
        self._selected_account_id = str(account_id or "")
        self.refresh_view()

    def set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        self.refresh_view()

    def set_error(self, message: str) -> None:
        self._error = str(message or "")
        self.refresh_view()

    def set_updated(self, fetched_at_ms: Any) -> None:
        self._fetched_at_ms = int(fetched_at_ms) if fetched_at_ms else None
        self.refresh_view()

    def _entry_for(self, account_id: str) -> Any:
        return self._credits.get(account_id)

    def _balance_text(self, account_id: str) -> str:
        entry = self._credits.get(account_id)
        if entry is None:
            return "读取失败" if self._error else ("…" if self._loading else "--")
        if isinstance(entry, dict):
            return "读取失败"
        return format_credit(getattr(entry, "total", None))

    def refresh_view(self) -> None:
        self._clear_account_rows()
        if not self._accounts:
            self.accountScroll.setVisible(False)
            self.goSettingsButton.setVisible(True)
            if self._loading:
                self.guideLabel.setText("正在读取 WorkBuddy 账号…")
            elif self._error:
                self.guideLabel.setText(f"读取账号失败：{self._error}")
            else:
                self.guideLabel.setText(
                    "未找到 WorkBuddy 账号。可在设置中点击「扫码登录（仅 CN）」、导入账号文件，"
                    "或配置 vault 目录；没有账号时仍可使用 OpenAI 兼容回退。"
                )
            self.guideLabel.setVisible(True)
            self.packagesLabel.setText(
                '<span class="credits-empty">暂无积分数据</span>'
            )
        else:
            self.guideLabel.setVisible(False)
            self.goSettingsButton.setVisible(False)
            self.accountScroll.setVisible(True)
            selected = self._selected_account_id
            for account in self._accounts:
                region = account_region_of(account) if not self._region else self._region
                account_id = account_id_of(account)
                row = AccountRow(
                    region,
                    account_id,
                    account_label(account),
                    mask_account_id(account_id),
                    self._balance_text(account_id),
                    account_id == selected and bool(selected),
                    self.accountContainer,
                )
                row.clicked.connect(self.accountSelected.emit)
                self.accountLayout.addWidget(row)
            self.accountLayout.addStretch(1)
            self._refresh_packages()
        self._refresh_footer()

    def _clear_account_rows(self) -> None:
        while self.accountLayout.count():
            item = self.accountLayout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _selected_entry(self) -> tuple[str, Any]:
        if not self._accounts:
            return "", None
        selected = self._selected_account_id
        ids = [account_id_of(item) for item in self._accounts]
        if not selected or selected not in ids:
            selected = ids[0]
        return selected, self._credits.get(selected)

    def _refresh_packages(self) -> None:
        _, entry = self._selected_entry()
        self.packagesLabel.setText(
            packages_html(entry, loading=self._loading, error=self._error)
        )

    def _refresh_footer(self) -> None:
        when = format_epoch_ms(self._fetched_at_ms)
        self.refreshedLabel.setText(f"最近刷新 {when}" if when else "最近刷新 —")
        self.refreshButton.setEnabled(not self._loading)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self.refresh_view()
