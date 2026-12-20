"""数据目录探测、指针文件与可写性检查。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from .errors import StorageError

DEFAULT_STORAGE_ROOT = Path("D:/TeacherAgent")


@dataclass(frozen=True)
class StoragePaths:
    root: Path
    config_file: Path
    logs_dir: Path
    cache_dir: Path
    models_dir: Path

    @classmethod
    def from_root(cls, root: str | Path) -> "StoragePaths":
        raw = os.path.expanduser(str(root).strip()) if str(root).strip() else str(DEFAULT_STORAGE_ROOT)
        resolved = Path(os.path.abspath(raw))
        return cls(
            root=resolved,
            config_file=resolved / "config.json",
            logs_dir=resolved / "logs",
            cache_dir=resolved / "cache",
            models_dir=resolved / "models",
        )

    def ensure(self) -> None:
        for directory in (self.root, self.logs_dir, self.cache_dir, self.models_dir):
            try:
                Path(directory).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageError(
                    f"无法创建数据目录：{directory}（{_reason(exc)}）"
                ) from exc


def _reason(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "没有写入权限"
    if isinstance(exc, FileNotFoundError):
        return "路径不存在"
    winerror = getattr(exc, "winerror", None)
    if winerror == 112:
        return "磁盘空间不足"
    if winerror == 19:
        return "磁盘写保护"
    if winerror == 5:
        return "没有写入权限"
    return f"文件系统错误（{type(exc).__name__}）"


def app_dir() -> Path:
    """冻结运行时返回 exe 所在目录；源码运行时返回项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def system_drive() -> str:
    drive = os.environ.get("SystemDrive", "C:")
    drive = drive.strip().upper()
    if not drive.endswith(":"):
        drive += ":"
    return drive


def is_on_system_drive(path: str | Path) -> bool:
    text = os.path.abspath(os.path.expanduser(str(path)))
    drive, _ = os.path.splitdrive(text)
    return bool(drive) and drive.upper() == system_drive().upper()


def probe_writable(directory: str | Path) -> tuple[bool, str]:
    """通过实际创建并删除临时文件来验证目录可写。"""
    target = Path(os.path.abspath(os.path.expanduser(str(directory))))
    temp_path: str | None = None
    try:
        target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            return False, "路径不是目录"
        fd, temp_path = tempfile.mkstemp(prefix=".teacherhelper_write_test_", dir=str(target))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(b"teacherhelper-write-probe")
                handle.flush()
                os.fsync(handle.fileno())
            os.remove(temp_path)
            temp_path = None
        finally:
            if temp_path is not None:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
        return True, ""
    except Exception as exc:  # noqa: BLE001 - 统一转为可读原因
        if temp_path is not None:
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return False, _reason(exc)


def _localappdata_pointer() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "TeacherHelper" / "storage_path.txt"
    return Path.home() / "AppData" / "Local" / "TeacherHelper" / "storage_path.txt"


def _read_pointer_file(path: Path) -> Path | None:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8-sig").strip()
        if not text:
            return None
        first = text.splitlines()[0].strip().strip('"')
        if not first:
            return None
        return Path(os.path.abspath(os.path.expanduser(first)))
    except Exception:  # noqa: BLE001 - 指针损坏时忽略
        return None


def load_pointer(app_dir: Path) -> Path | None:
    app_dir = Path(app_dir)
    primary = app_dir / "storage_path.txt"
    found = _read_pointer_file(primary)
    if found is not None:
        return found
    return _read_pointer_file(_localappdata_pointer())


def save_pointer(app_dir: Path, root: Path) -> None:
    """把数据目录指针尽力写到 exe 同级与 LOCALAPPDATA；失败不抛出。"""
    try:
        text = str(Path(os.path.abspath(os.path.expanduser(str(root)))))
    except Exception:  # noqa: BLE001
        return
    targets = [Path(app_dir) / "storage_path.txt", _localappdata_pointer()]
    seen: set[str] = set()
    for target in targets:
        key = os.path.normcase(str(target))
        if key in seen:
            continue
        seen.add(key)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
        except Exception:  # noqa: BLE001 - 两个位置都是尽力而为
            try:
                if "tmp" in locals() and tmp.exists():
                    tmp.unlink()
            except Exception:  # noqa: BLE001
                pass
            continue


def _drive_order() -> list[str]:
    preferred = ["D:", "C:"]
    others = [f"{letter}:" for letter in "EFGHIJKLMNOPQRSTUVWXYZ"]
    return preferred + others


def _norm_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def bootstrap_storage(
    app_dir: Path,
    *,
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
    interactive: Callable[[str], str | None] | None = None,
) -> StoragePaths:
    """按契约顺序确定数据目录。"""
    app_dir = Path(app_dir)
    env_map = os.environ if env is None else env

    if explicit is not None and str(explicit).strip():
        chosen = StoragePaths.from_root(explicit)
        ok, why = probe_writable(chosen.root)
        if not ok:
            raise StorageError(f"指定的数据目录不可写：{chosen.root}（{why}）")
        chosen.ensure()
        return chosen

    env_value = ""
    try:
        env_value = str(env_map.get("TEACHER_AGENT_HOME") or "").strip()
    except Exception:  # noqa: BLE001
        env_value = ""
    if env_value:
        chosen = StoragePaths.from_root(env_value)
        ok, _why = probe_writable(chosen.root)
        if ok:
            chosen.ensure()
            return chosen

    pointer = load_pointer(app_dir)
    if pointer is not None:
        chosen = StoragePaths.from_root(pointer)
        ok, _why = probe_writable(chosen.root)
        if ok:
            chosen.ensure()
            return chosen

    for drive in _drive_order():
        candidate = Path(f"{drive}/TeacherAgent")
        try:
            has_config = (candidate / "config.json").is_file()
        except OSError:
            has_config = False
        if not has_config:
            continue
        chosen = StoragePaths.from_root(candidate)
        ok, _why = probe_writable(chosen.root)
        if ok:
            chosen.ensure()
            return chosen

    default_paths = StoragePaths.from_root(DEFAULT_STORAGE_ROOT)
    ok, default_reason = probe_writable(default_paths.root)
    if ok:
        default_paths.ensure()
        return default_paths

    prompt = (
        "未找到可写的数据目录。请选择数据目录（建议非系统盘，例如 D:\\TeacherAgent）；"
        "若只能使用系统盘，将再次提示确认。"
    )
    if interactive is None:
        raise StorageError(
            f"未找到可写的数据目录（默认目录 {DEFAULT_STORAGE_ROOT} 不可写：{default_reason}），且无法选择其它目录"
        )

    pending: list[str] = []
    attempts = 0
    while attempts < 8:
        if pending:
            choice = pending.pop(0)
        else:
            attempts += 1
            try:
                choice = interactive(prompt)
            except Exception as exc:  # noqa: BLE001
                raise StorageError(f"选择数据目录失败（{type(exc).__name__}）") from exc
        if choice is None:
            raise StorageError("未选择可写的数据目录")
        text = str(choice).strip()
        if not text:
            raise StorageError("未选择可写的数据目录")
        root = Path(os.path.abspath(os.path.expanduser(text)))
        ok, why = probe_writable(root)
        if not ok:
            prompt = f"所选目录不可写：{root}（{why}）。请重新选择非系统盘上的可写目录。"
            continue
        if is_on_system_drive(root):
            confirm_prompt = (
                f"提示：所选目录 {root} 位于系统盘（{system_drive()}），可能占用系统盘空间或在还原后丢失。"
                "建议改选非系统盘目录；若仍要使用此目录，请再次选择同一目录确认，或选择其它可写目录；取消则不使用。"
            )
            try:
                confirm = interactive(confirm_prompt)
            except Exception as exc:  # noqa: BLE001
                raise StorageError(f"选择数据目录失败（{type(exc).__name__}）") from exc
            if confirm is None:
                raise StorageError("未选择可写的数据目录")
            confirm_text = str(confirm).strip()
            if not confirm_text:
                raise StorageError("未选择可写的数据目录")
            confirm_root = Path(os.path.abspath(os.path.expanduser(confirm_text)))
            if _norm_key(confirm_root) != _norm_key(root):
                pending.append(confirm_text)
                prompt = "请选择非系统盘上的可写数据目录。"
                continue
        chosen = StoragePaths.from_root(root)
        chosen.ensure()
        save_pointer(app_dir, chosen.root)
        return chosen

    raise StorageError("未选择可写的数据目录")


def switch_storage_root(old: StoragePaths, new_root: str | Path, app_dir: Path) -> StoragePaths:
    """切换数据目录：校验可写、建目录、迁移旧配置、保存指针。"""
    new_paths = StoragePaths.from_root(new_root)
    ok, why = probe_writable(new_paths.root)
    if not ok:
        raise StorageError(f"新的数据目录不可写：{new_paths.root}（{why}）")
    try:
        new_paths.ensure()
        if (
            old is not None
            and Path(old.config_file).is_file()
            and _norm_key(Path(old.config_file)) != _norm_key(new_paths.config_file)
            and not new_paths.config_file.exists()
        ):
            shutil.copy2(old.config_file, new_paths.config_file)
    except StorageError:
        raise
    except OSError as exc:
        raise StorageError(f"切换数据目录失败：{new_paths.root}（{_reason(exc)}）") from exc
    save_pointer(app_dir, new_paths.root)
    return new_paths
