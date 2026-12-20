from __future__ import annotations

import argparse
import re
import sys
import traceback
from pathlib import Path
from typing import Any

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from app import APP_DISPLAY_NAME, APP_NAME, __version__
from app.core.config import ConfigManager
from app.core.errors import AppError
from app.core.logging_setup import setup_logging
from app.core.paths import StoragePaths, app_dir as core_app_dir, bootstrap_storage
from app.ui.main_window import MainWindow


def _sanitize_error_text(text: str) -> str:
    """Remove common credential shapes from user-visible/logged exception text."""
    sanitized = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1***", text)
    sanitized = re.sub(r"sk-[A-Za-z0-9_-]{6,}", "sk-***", sanitized)
    sanitized = re.sub(
        r"(?i)((?:api[_-]?key|authorization|access[_-]?token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}\]]+",
        r"\1***",
        sanitized,
    )
    return sanitized


def _find_icon(app_dir: Path) -> Path | None:
    candidates = [
        Path(app_dir) / "assets" / "icon.ico",
        Path(app_dir) / "assets" / "icon.png",
        Path(__file__).resolve().parent.parent / "assets" / "icon.ico",
        Path(__file__).resolve().parent.parent / "assets" / "icon.png",
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _load_app_icon(app_dir: Path) -> QIcon | None:
    path = _find_icon(app_dir)
    if path is None:
        return None
    icon = QIcon(str(path))
    return icon if not icon.isNull() else None


def _make_excepthook(logger: Any, paths: StoragePaths, manager: ConfigManager | None = None):
    def _secrets() -> list[str]:
        if manager is None:
            return []
        values: list[str] = []
        for getter in (
            manager.get_llm_api_key,
            manager.get_search_api_key,
            manager.get_asr_online_api_key,
        ):
            try:
                value = str(getter() or "")
            except Exception:
                continue
            if len(value) >= 4:
                values.append(value)
        return values

    def _hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        raw = "".join(traceback.format_exception(exc_type, exc, tb))
        sanitized = _sanitize_error_text(raw)
        for secret in _secrets():
            sanitized = sanitized.replace(secret, "***")
        try:
            logger.error("未捕获异常：\n%s", sanitized)
        except Exception:
            pass
        try:
            app = QApplication.instance()
            if app is not None:
                summary = _sanitize_error_text(str(exc) or exc_type.__name__)
                for secret in _secrets():
                    summary = summary.replace(secret, "***")
                box = QMessageBox(
                    QMessageBox.Icon.Critical,
                    "程序发生错误",
                    "程序发生未预期错误：\n"
                    f"{summary}\n\n详细信息已写入日志：\n{paths.logs_dir}",
                )
                box.setWindowTitle("程序发生错误")
                box.exec()
        except Exception:
            pass

    return _hook


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_NAME, description=APP_DISPLAY_NAME)
    parser.add_argument(
        "--storage-dir",
        dest="storage_dir",
        default=None,
        help="指定数据目录（覆盖环境变量与指针文件）",
    )
    return parser


def _choose_storage_directory(reason: str) -> str | None:
    parent = QApplication.activeModalWidget() or QApplication.activeWindow()
    caption = "选择可写的数据目录"
    if "系统盘" in reason:
        caption = "选择数据目录（建议使用非系统盘）"
    chosen = QFileDialog.getExistingDirectory(
        parent, caption, str(Path.home()), QFileDialog.Option.ShowDirsOnly
    )
    return chosen or None


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0] if sys.argv else APP_NAME])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setOrganizationName(APP_NAME)

    app_dir = core_app_dir()
    icon = _load_app_icon(app_dir)
    if icon is not None:
        app.setWindowIcon(icon)

    try:
        paths = bootstrap_storage(
            app_dir,
            explicit=args.storage_dir,
            interactive=_choose_storage_directory,
        )
    except AppError as exc:
        QMessageBox.critical(None, "无法启动", exc.message)
        return 1
    except Exception as exc:
        QMessageBox.critical(
            None, "无法启动", f"无法确定数据目录：{_sanitize_error_text(str(exc))}"
        )
        return 1

    try:
        manager = ConfigManager(paths)
        manager.load()
    except AppError as exc:
        try:
            setup_logging(paths.logs_dir)
        except Exception:
            pass
        QMessageBox.critical(None, "无法加载配置", exc.message)
        return 1
    except Exception as exc:
        QMessageBox.critical(
            None, "无法加载配置", f"读取配置失败：{_sanitize_error_text(str(exc))}"
        )
        return 1

    try:
        logger = setup_logging(paths.logs_dir)
    except Exception:
        logger = None
    if logger is not None:
        try:
            logger.info("启动 %s v%s，数据目录：%s", APP_NAME, __version__, paths.root)
        except Exception:
            pass

    sys.excepthook = _make_excepthook(logger, paths, manager)

    window = MainWindow(manager, paths, app_dir)
    if icon is not None:
        window.setWindowIcon(icon)
    window.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
