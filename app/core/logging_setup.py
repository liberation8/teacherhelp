"""日志初始化：滚动文件，UTF-8，幂等。"""

from __future__ import annotations

import logging
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .errors import StorageError

_LOGGER_NAME = "teacherhelper"
_LOG_FILE_NAME = "teacherhelper.log"
_MAX_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 3
_lock = threading.Lock()


class _TeacherHelperFormatter(logging.Formatter):
    pass


def setup_logging(logs_dir: Path, level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger(_LOGGER_NAME)
    directory = Path(logs_dir)
    log_file = directory / _LOG_FILE_NAME
    with _lock:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(f"无法创建日志目录：{directory}（{exc.__class__.__name__}）") from exc
        for handler in list(logger.handlers):
            if getattr(handler, "_teacherhelper_managed", False):
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:  # noqa: BLE001
                    pass
        handler = RotatingFileHandler(
            str(log_file),
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        handler._teacherhelper_managed = True  # type: ignore[attr-defined]
        handler.setLevel(level)
        handler.setFormatter(
            _TeacherHelperFormatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.setLevel(level)
        logger.propagate = False
        logger.addHandler(handler)
    return logger


def get_logger(name: str = "teacherhelper") -> logging.Logger:
    base = logging.getLogger(_LOGGER_NAME)
    if name == _LOGGER_NAME or name.startswith(_LOGGER_NAME + "."):
        return logging.getLogger(name)
    return base
