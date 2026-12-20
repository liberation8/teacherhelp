from __future__ import annotations

import copy
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import __version__ as APP_VERSION
from app.core.asr import resolve_model_path
from app.core.config import ConfigManager
from app.core.paths import StoragePaths, app_dir as default_app_dir
from app.ui.widgets import set_text_selectable
from app.ui.workers import DiagnosticWorker

logger = logging.getLogger("teacherhelper.about")

_STATUS_TEXT = {
    "ok": "通过",
    "warn": "警告",
    "fail": "失败",
    "skip": "跳过",
}

_ABOUT_TEXT = (
    "老师授课 AI 助手（TeacherHelper）是一款面向课堂的绿色桌面应用，"
    "提供流式问答、参考资料提示、离线/在线语音输入和大字号上课模式。"
)
_STACK_TEXT = (
    "Python 3.11 · PySide6 · Vosk 离线语音 · 标准库 SSE 流式传输 · "
    "Python-Markdown / Pygments"
)
_LICENSES_TEXT = (
    "PySide6 — LGPLv3；Vosk — Apache-2.0；Vosk 中文小模型 — Apache-2.0；"
    "Python-Markdown — BSD；Pygments — BSD；cryptography — Apache-2.0/BSD；"
    "httpx — BSD；sounddevice — MIT；Pillow — HPND。\n"
    "完整许可与合规说明见应用目录中的 THIRD_PARTY_NOTICES.md。"
    "本应用为自研实现，未复用 NextChat、LobeChat 等第三方应用源码。"
)
_LIMITS_TEXT = (
    "• 离线 Vosk 小模型准确率有限，嘈杂环境或专业术语可能识别不准，可随时改用键盘输入。\n"
    "• 未配置联网搜索或搜索失败时，仅显示标注「未核实」的百度百科搜索入口，请点开核实。\n"
    "• WorkBuddy 联网搜索只返回搜索摘要，不抓取网页全文；没有可用账号、登录失效或请求失败时回退未核实的百度百科搜索入口。\n"
    "• LaTeX 公式会转换为可读文本，复杂公式的排版效果有限。\n"
    "• 课堂模式强制所有可见文字不小于 24px，低分辨率屏幕上可能需要滚动查看。\n"
    "• 语音识别依赖本机麦克风与系统权限，模型 API 依赖网络与有效 API Key。\n"
    "• 附件暂不支持 PDF；支持文本、Word（.docx）、PPT（.pptx）和 Excel（.xlsx）文件。\n"
    "• AI 仅提供文字建议，不会自主编辑、保存或删除任何文件。"
)


class AboutView(QWidget):
    backRequested = Signal()

    def __init__(
        self,
        manager: ConfigManager,
        paths: StoragePaths,
        app_dir: Path | None = None,
        version: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aboutView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.manager = manager
        self.paths = paths
        self.app_dir = Path(app_dir) if app_dir is not None else default_app_dir()
        self.version = version or str(APP_VERSION)

        self._diagnosing = False
        self._diag_worker: DiagnosticWorker | None = None
        self._workers: set[Any] = set()
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(self._reset_copy_button)

        self._build_ui()
        self.refresh_info()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("关于与诊断", self)
        title.setObjectName("aboutTitleLabel")
        title.setStyleSheet("font-size: 28px; font-weight: 800;")
        header.addWidget(title, 0)
        header.addStretch(1)
        self.backButton = QPushButton("返回授课", self)
        self.backButton.setObjectName("aboutBackButton")
        self.backButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.backButton.clicked.connect(self.backRequested.emit)
        header.addWidget(self.backButton, 0)
        root.addLayout(header)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("aboutScrollArea")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(self.scroll)
        content.setObjectName("aboutContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 4, 12, 8)
        layout.setSpacing(10)

        layout.addWidget(self._build_info_group(content))
        layout.addWidget(self._build_license_group(content))
        layout.addWidget(self._build_limits_group(content))
        layout.addWidget(self._build_diagnose_group(content), 1)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)

    def _info_label(self, object_name: str = "") -> QLabel:
        label = QLabel("", self)
        if object_name:
            label.setObjectName(object_name)
        label.setWordWrap(True)
        set_text_selectable(label)
        return label

    def _build_info_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("应用信息", parent)
        group.setObjectName("aboutInfoGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 18, 14, 12)
        layout.setSpacing(6)
        self.aboutAppLabel = self._info_label("aboutAppLabel")
        self.aboutAppLabel.setText(f"老师授课 AI 助手（TeacherHelper） · 版本 {self.version}")
        layout.addWidget(self.aboutAppLabel)
        stack_label = QLabel(f"技术栈：{_STACK_TEXT}", group)
        stack_label.setObjectName("aboutStackLabel")
        stack_label.setWordWrap(True)
        layout.addWidget(stack_label)
        self.aboutDataDirLabel = self._info_label("aboutDataDirLabel")
        layout.addWidget(self.aboutDataDirLabel)
        self.aboutConfigPathLabel = self._info_label("aboutConfigPathLabel")
        layout.addWidget(self.aboutConfigPathLabel)
        self.aboutModelStatusLabel = self._info_label("aboutModelStatusLabel")
        layout.addWidget(self.aboutModelStatusLabel)
        self.aboutWorkBuddyLabel = self._info_label("aboutWorkBuddyLabel")
        layout.addWidget(self.aboutWorkBuddyLabel)
        return group

    def _build_license_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("开源许可与声明", parent)
        group.setObjectName("licenseGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 18, 14, 12)
        label = QLabel(_LICENSES_TEXT, group)
        label.setObjectName("licenseLabel")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        return group

    def _build_limits_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("已知限制", parent)
        group.setObjectName("limitationsGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 18, 14, 12)
        label = QLabel(_LIMITS_TEXT, group)
        label.setObjectName("limitationsLabel")
        label.setWordWrap(True)
        layout.addWidget(label)
        return group

    def _build_diagnose_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("一键自检", parent)
        group.setObjectName("diagnoseGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 18, 14, 12)
        layout.setSpacing(8)

        buttons_row = QHBoxLayout()
        buttons_row.setSpacing(10)
        self.diagnoseButton = QPushButton("一键自检", group)
        self.diagnoseButton.setObjectName("diagnoseButton")
        self.diagnoseButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.diagnoseButton.clicked.connect(self.start_diagnostics)
        buttons_row.addWidget(self.diagnoseButton, 0)

        self.copyReportButton = QPushButton("复制自检结果", group)
        self.copyReportButton.setObjectName("copyReportButton")
        self.copyReportButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copyReportButton.clicked.connect(self.copy_report)
        self.copyReportButton.setEnabled(False)
        buttons_row.addWidget(self.copyReportButton, 0)

        self.openDataDirButton = QPushButton("打开数据目录", group)
        self.openDataDirButton.setObjectName("openDataDirButton")
        self.openDataDirButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.openDataDirButton.clicked.connect(self.open_data_directory)
        buttons_row.addWidget(self.openDataDirButton, 0)
        buttons_row.addStretch(1)
        layout.addLayout(buttons_row)

        self.diagnoseProgressLabel = QLabel("尚未运行自检", group)
        self.diagnoseProgressLabel.setObjectName("diagnoseProgressLabel")
        self.diagnoseProgressLabel.setWordWrap(True)
        layout.addWidget(self.diagnoseProgressLabel)

        self.diagnoseOutput = QTextEdit(group)
        self.diagnoseOutput.setObjectName("diagnoseOutput")
        self.diagnoseOutput.setReadOnly(True)
        self.diagnoseOutput.setAcceptDrops(False)
        self.diagnoseOutput.setPlaceholderText(
            "点击「一键自检」检查存储路径、麦克风、语音识别、模型 API、"
            "WorkBuddy 反代（账号/模型目录/积分）与搜索服务。"
        )
        self.diagnoseOutput.setMinimumHeight(260)
        self.diagnoseOutput.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout.addWidget(self.diagnoseOutput, 1)
        return group

    # ------------------------------------------------------------ context
    def set_context(self, manager: ConfigManager, paths: StoragePaths) -> None:
        self.manager = manager
        self.paths = paths
        self.refresh_info()

    def refresh_info(self) -> None:
        root = str(self.paths.root)
        try:
            config_path = str(getattr(self.manager, "config_path", self.paths.config_file))
        except Exception:
            config_path = str(self.paths.config_file)
        self.aboutAppLabel.setText(
            f"老师授课 AI 助手（TeacherHelper） · 版本 {self.version}"
        )
        self.aboutDataDirLabel.setText(f"当前数据目录：{root}")
        self.aboutConfigPathLabel.setText(f"当前配置文件：{config_path}")
        try:
            cfg = self.manager.config
            mode = str(cfg.asr.mode)
            if mode == "offline":
                model_path = resolve_model_path(cfg.asr, self.paths.root)
                exists = Path(model_path).exists()
                if exists:
                    self.aboutModelStatusLabel.setText(
                        f"离线语音模型：已找到（{model_path}）"
                    )
                else:
                    self.aboutModelStatusLabel.setText(
                        f"离线语音模型：未找到（{model_path}），请在设置中指定模型目录或运行模型下载脚本。"
                    )
            elif mode == "online":
                self.aboutModelStatusLabel.setText(
                    f"语音识别模式：在线（{cfg.asr.online_model} @ {cfg.asr.online_base_url}）"
                )
            else:
                self.aboutModelStatusLabel.setText("语音识别模式：关闭")
        except Exception as exc:
            self.aboutModelStatusLabel.setText(f"离线语音模型状态读取失败：{exc}")
        self._refresh_workbuddy_summary()

    @staticmethod
    def _search_provider_summary(cfg: Any) -> str:
        try:
            raw = str(
                getattr(getattr(cfg, "search", None), "provider", "none") or "none"
            ).strip().lower()
        except Exception:
            raw = "none"
        if raw == "workbuddy":
            return "联网搜索：WorkBuddy（复用上述账号）"
        labels = {
            "none": "关闭",
            "tavily": "Tavily",
            "bocha": "博查（Bocha）",
            "searxng": "SearXNG",
            "wikipedia": "维基百科",
        }
        return f"联网搜索：{labels.get(raw, raw or 'none')}"

    def _refresh_workbuddy_summary(self) -> None:
        try:
            cfg = self.manager.config
            search_summary = self._search_provider_summary(cfg)
            wb = getattr(cfg, "workbuddy", None)
            if wb is None:
                self.aboutWorkBuddyLabel.setText(
                    f"当前模型来源：WorkBuddy 反代设置未配置；{search_summary}。"
                )
                return
            provider = str(getattr(wb, "provider", "workbuddy") or "workbuddy").strip().lower()
            if provider == "openai":
                source = "OpenAI 兼容回退"
            else:
                region = str(getattr(wb, "region", "cn") or "cn").strip().lower()
                region_label = "全球 Global" if region == "global" else "国内 CN"
                source = f"WorkBuddy 反代（{region_label}）"
            raw_vault_dir = str(getattr(wb, "vault_dir", "") or "").strip()
            vault_dir = raw_vault_dir or "未设置"
            cn_count = 0
            global_count = 0
            accounts_error = False
            try:
                from app.core.workbuddy import list_accounts
                accounts = (
                    list_accounts(self.paths.root, raw_vault_dir, auto_import=False)
                    if raw_vault_dir
                    else []
                )
                for account in accounts or []:
                    region = str(getattr(account, "region", "") or "").strip().lower()
                    if region == "global":
                        global_count += 1
                    elif region == "cn":
                        cn_count += 1
            except Exception as exc:  # noqa: BLE001
                logger.info("读取 WorkBuddy 账号概览失败：%s", type(exc).__name__)
                accounts_error = True
            if accounts_error:
                self.aboutWorkBuddyLabel.setText(
                    f"当前模型来源：{source}；WorkBuddy 账号：读取失败；"
                    f"vault：{vault_dir}；{search_summary}"
                )
                return
            self.aboutWorkBuddyLabel.setText(
                f"当前模型来源：{source}；WorkBuddy 账号：CN {cn_count} 个，"
                f"Global {global_count} 个；vault：{vault_dir}；{search_summary}"
            )
        except Exception as exc:  # noqa: BLE001
            logger.info("读取 WorkBuddy 状态失败：%s", type(exc).__name__)
            self.aboutWorkBuddyLabel.setText("当前模型来源：WorkBuddy 状态读取失败，请查看日志。")

    # --------------------------------------------------------- diagnostics
    def _set_diagnosing_controls(self, running: bool) -> None:
        self.diagnoseButton.setEnabled(not running)
        self.copyReportButton.setEnabled(
            (not running) and bool(self.diagnoseOutput.toPlainText().strip())
        )

    def _safe_key(self, getter: Any) -> str:
        try:
            return str(getter() or "")
        except Exception:
            return ""

    def start_diagnostics(self) -> None:
        if self._diagnosing:
            return
        self._diagnosing = True
        self.diagnoseButton.setEnabled(False)
        self.copyReportButton.setEnabled(False)
        self.diagnoseProgressLabel.setText("正在检查…")
        self.diagnoseOutput.setPlainText(
            "正在检查存储路径、麦克风、语音识别、模型 API、WorkBuddy 反代与搜索服务，请稍候…"
        )
        try:
            cfg = copy.deepcopy(self.manager.config)
            paths = self.paths
            config_path = getattr(self.manager, "config_path", paths.config_file)
            llm_key = self._safe_key(self.manager.get_llm_api_key)
            search_key = self._safe_key(self.manager.get_search_api_key)
            asr_key = self._safe_key(self.manager.get_asr_online_api_key)
            worker = DiagnosticWorker(
                cfg,
                paths,
                self.version,
                llm_key,
                search_key,
                asr_key,
                config_path,
            )
        except Exception as exc:
            self._on_diag_failed(f"一键自检失败：{exc}")
            return
        self._diag_worker = worker
        worker.progress.connect(self._on_diag_progress, Qt.ConnectionType.QueuedConnection)
        worker.report_ready.connect(self._on_diag_report, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_diag_failed, Qt.ConnectionType.QueuedConnection)
        self._track_worker(worker, [worker.report_ready, worker.failed])
        worker.start()

    def _on_diag_progress(self, item: Any) -> None:
        if not self._diagnosing:
            return
        status = str(getattr(item, "status", "") or "")
        status_text = _STATUS_TEXT.get(status, status or "信息")
        name = str(getattr(item, "name", "") or "检查项")
        detail = str(getattr(item, "detail", "") or "")
        elapsed_ms = int(getattr(item, "elapsed_ms", 0) or 0)
        line = f"[{status_text}] {name}（{elapsed_ms} ms）"
        if detail:
            line += f"\n{detail}"
        self.diagnoseOutput.append(line)
        cursor = self.diagnoseOutput.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.diagnoseOutput.setTextCursor(cursor)
        self.diagnoseOutput.ensureCursorVisible()
        self.diagnoseProgressLabel.setText(f"正在检查：{name}…")

    def _on_diag_report(self, report: str) -> None:
        self._diagnosing = False
        self.diagnoseOutput.setPlainText(report)
        self.diagnoseOutput.moveCursor(QTextCursor.MoveOperation.Start)
        self.diagnoseProgressLabel.setText(
            "自检完成 · " + datetime.now().strftime("%H:%M:%S")
        )
        self.diagnoseButton.setEnabled(True)
        self.copyReportButton.setEnabled(bool(report.strip()))

    def _on_diag_failed(self, message: str) -> None:
        self._diagnosing = False
        self.diagnoseOutput.setPlainText(message)
        self.diagnoseProgressLabel.setText("自检失败")
        self.diagnoseButton.setEnabled(True)
        self.copyReportButton.setEnabled(bool(message.strip()))

    def copy_report(self) -> None:
        text = self.diagnoseOutput.toPlainText().strip()
        if not text:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.copyReportButton.setText("已复制")
        self._copy_timer.start(1200)

    def _reset_copy_button(self) -> None:
        self.copyReportButton.setText("复制自检结果")

    def open_data_directory(self) -> None:
        try:
            self.paths.root.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root)))
        except Exception:
            pass

    def _on_worker_finished(self, *_args: Any) -> None:
        worker = self.sender()
        if worker is None:
            return
        self._workers.discard(worker)
        if self._diag_worker is worker:
            self._diag_worker = None

    def _track_worker(self, worker: Any, terminal_signals: list[Any]) -> None:
        self._workers.add(worker)
        for signal in terminal_signals:
            signal.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)

    def has_live_workers(self) -> bool:
        return any(worker.is_alive() for worker in list(self._workers))

    def shutdown(self, timeout: float = 0.4) -> None:
        self._diagnosing = False
        self._copy_timer.stop()
        deadline = time.monotonic() + max(0.0, timeout)
        for worker in list(self._workers):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                worker.join(remaining)
            except Exception:
                pass
