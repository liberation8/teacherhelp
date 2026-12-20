"""本地教学工作区、对话持久化与附件文本提取。

本模块只依赖标准库，不读写 config.py，也不会修改工作区文件夹内的任何文件。
所有时间戳均为 UTC ISO-8601（带时区，微秒精度），例如 2026-01-02T03:04:05.123456+00:00。
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import stat
import threading
import uuid
import zipfile
import zlib
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import AppError

logger = logging.getLogger("teacherhelper.workspaces")

__all__ = [
    "Attachment",
    "AttachmentError",
    "Conversation",
    "ConversationSummary",
    "Workspace",
    "WorkspaceError",
    "WorkspaceFile",
    "WorkspaceStore",
    "build_context_block",
    "extract_attachment",
    "list_workspace_files",
]

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_REGISTRY_VERSION = 1
_REGISTRY_FILENAME = "workspaces.json"
_CONVERSATIONS_DIRNAME = "conversations"
DEFAULT_CONVERSATION_TITLE = "新对话"
ENGINEERING_LIST_MAX_SUBDIR_DEPTH = 2

_TEXT_MAX_BYTES = 5 * 1024 * 1024
_OOXML_MAX_BYTES = 20 * 1024 * 1024
_ZIP_MEMBER_MAX_BYTES = 50 * 1024 * 1024
_ZIP_TOTAL_MAX_BYTES = 80 * 1024 * 1024
_XLSX_MAX_SHEETS = 30
_XLSX_MAX_CELLS = 50000
_PREVIEW_MAX_CHARS = 80

_PDF_UNSUPPORTED_MESSAGE = "PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"
_CONTEXT_HEADER = "【工作区附件资料（仅供本次提问参考，非用户正文）】"
_CONTEXT_TRUNCATED_NOTICE = "[附件内容因长度限制已截断]"

_TEXT_EXTENSIONS = frozenset(
    {
        "txt",
        "md",
        "markdown",
        "csv",
        "tsv",
        "json",
        "jsonl",
        "yaml",
        "yml",
        "xml",
        "html",
        "htm",
        "ini",
        "cfg",
        "conf",
        "log",
        "py",
        "js",
        "ts",
        "tsx",
        "jsx",
        "java",
        "c",
        "h",
        "cpp",
        "hpp",
        "cs",
        "go",
        "rs",
        "rb",
        "php",
        "sql",
        "sh",
        "bat",
        "ps1",
        "rst",
    }
)
_OOXML_EXTENSIONS = frozenset({"docx", "pptx", "xlsx"})
_IGNORED_DIR_NAMES = frozenset(
    {
        "venv",
        "env",
        "__pycache__",
        "node_modules",
        "build",
        "dist",
        "site-packages",
        ".git",
        ".venv",
        ".idea",
        ".vscode",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "$recycle.bin",
        "system volume information",
    }
)
_IGNORED_FILE_NAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})

_XML_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_XML_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_XML_NS_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

_W_P = f"{{{_XML_NS_W}}}p"
_W_PPR = f"{{{_XML_NS_W}}}pPr"
_W_T = f"{{{_XML_NS_W}}}t"
_W_TAB = f"{{{_XML_NS_W}}}tab"
_W_BR = f"{{{_XML_NS_W}}}br"
_W_CR = f"{{{_XML_NS_W}}}cr"

_A_P = f"{{{_XML_NS_A}}}p"
_A_T = f"{{{_XML_NS_A}}}t"
_A_BR = f"{{{_XML_NS_A}}}br"

_X_ROW = f"{{{_XML_NS_S}}}row"
_X_C = f"{{{_XML_NS_S}}}c"
_X_V = f"{{{_XML_NS_S}}}v"
_X_IS = f"{{{_XML_NS_S}}}is"
_X_T = f"{{{_XML_NS_S}}}t"
_X_SI = f"{{{_XML_NS_S}}}si"
_X_R = f"{{{_XML_NS_S}}}r"

_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_SHEET_RE = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")


class WorkspaceError(AppError):
    """工作区与对话存储的可读业务异常。"""

    def __init__(self, message: str, *, code: str = "workspace_error", detail: str = "") -> None:
        super().__init__(message, code=code, detail=detail)


class AttachmentError(AppError):
    """附件读取与解析的可读业务异常。"""

    def __init__(self, message: str, *, code: str = "attachment_error", detail: str = "") -> None:
        super().__init__(message, code=code, detail=detail)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _str_or_empty(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _strip_or_empty(value: Any) -> str:
    return _str_or_empty(value).strip()


def _validate_id(value: Any, label: str) -> str:
    text = value if isinstance(value, str) else ""
    if not _ID_RE.match(text):
        raise WorkspaceError(f"无效的{label} ID，已拒绝访问。")
    return text


def _atomic_write_json(path: Path, payload: Any) -> None:
    """原子写入 JSON：同目录临时文件 + flush/fsync + os.replace。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("创建数据目录失败：%s", type(exc).__name__)
        raise WorkspaceError("无法创建数据目录，请检查存储位置是否可写。") from exc
    tmp_path: Path | None = None
    try:
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError as exc:
        logger.warning("写入 JSON 文件失败：%s（%s）", path.name, type(exc).__name__)
        raise WorkspaceError("保存数据失败，请检查存储目录是否可写或磁盘空间是否充足。") from exc
    except (TypeError, ValueError) as exc:
        logger.warning("序列化 JSON 数据失败：%s（%s）", path.name, type(exc).__name__)
        raise WorkspaceError("保存失败：数据无法序列化为 JSON。") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


@dataclass
class Workspace:
    id: str = ""
    name: str = ""
    folder_path: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "folder_path": self.folder_path,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | Any) -> "Workspace":
        source: Mapping[str, Any] = data if isinstance(data, Mapping) else {}
        return cls(
            id=_str_or_empty(source.get("id")),
            name=_str_or_empty(source.get("name")),
            folder_path=_str_or_empty(source.get("folder_path")),
            created_at=_str_or_empty(source.get("created_at")),
            updated_at=_str_or_empty(source.get("updated_at")),
        )


def _preview_from_messages(messages: Any, limit: int = _PREVIEW_MAX_CHARS) -> str:
    if not isinstance(messages, list):
        return ""
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            content = message.get("text")
        if isinstance(content, str):
            normalized = " ".join(content.split())
            if normalized:
                return normalized[:limit]
    return ""


@dataclass
class Conversation:
    id: str = ""
    workspace_id: str = ""
    title: str = DEFAULT_CONVERSATION_TITLE
    created_at: str = ""
    updated_at: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "messages": self.messages,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | Any) -> "Conversation":
        source: Mapping[str, Any] = data if isinstance(data, Mapping) else {}
        raw_messages = source.get("messages")
        messages = list(raw_messages) if isinstance(raw_messages, list) else []
        return cls(
            id=_str_or_empty(source.get("id")),
            workspace_id=_str_or_empty(source.get("workspace_id")),
            title=_strip_or_empty(source.get("title")) or DEFAULT_CONVERSATION_TITLE,
            created_at=_str_or_empty(source.get("created_at")),
            updated_at=_str_or_empty(source.get("updated_at")),
            messages=messages,
        )

    @property
    def message_count(self) -> int:
        return len(self.messages) if isinstance(self.messages, list) else 0

    @property
    def preview(self) -> str:
        return _preview_from_messages(self.messages)


@dataclass
class ConversationSummary:
    id: str
    workspace_id: str
    title: str
    updated_at: str
    message_count: int
    preview: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "updated_at": self.updated_at,
            "message_count": self.message_count,
            "preview": self.preview,
        }


@dataclass
class WorkspaceFile:
    rel_path: str
    name: str
    size: int
    ext: str
    readable: bool
    reason: str


@dataclass
class Attachment:
    name: str
    rel_path: str
    text: str
    truncated: bool
    char_count: int
    size_bytes: int


def _extension_of(name: str) -> str:
    suffix = Path(name).suffix
    return suffix[1:].lower() if suffix.startswith(".") else suffix.lower()


def _classify_extension(ext: str) -> tuple[bool, str]:
    if ext in _TEXT_EXTENSIONS or ext in _OOXML_EXTENSIONS:
        return True, ""
    if ext == "pdf":
        return False, _PDF_UNSUPPORTED_MESSAGE
    return False, "暂不支持该文件类型，仅支持文本类文件与 docx/pptx/xlsx"


def _normalize_relative_parts(rel_path: Any) -> list[str]:
    raw = _str_or_empty(rel_path)
    if "\x00" in raw:
        raise ValueError("路径包含非法字符")
    if not raw.strip():
        raise ValueError("路径为空")
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_RE.match(normalized):
        raise ValueError("不允许绝对路径")
    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            raise ValueError("路径包含非法片段")
    return parts


def _is_within(root: Path, target: Path) -> bool:
    try:
        root_text = os.path.normcase(str(root))
        target_text = os.path.normcase(str(target))
        return os.path.commonpath([root_text, target_text]) == root_text
    except ValueError:
        return False


_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _is_reparse_dir(entry: os.DirEntry[str]) -> bool:
    """判断目录项是否为 NTFS 联接点/挂载点等重解析目录（防止越界遍历）。"""
    if not _FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError:
        return True
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _truncate_text(text: str, max_chars: Any) -> tuple[str, bool]:
    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = 8000
    if limit < 0:
        limit = 0
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    if cut.endswith("\r") and text[limit : limit + 1] == "\n":
        cut = cut[:-1]
    return cut, True


def _decode_text(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise AttachmentError("不支持二进制文件，请选择文本文件或 docx/pptx/xlsx 文档。")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AttachmentError("无法识别文本编码，请将文件另存为 UTF-8 或 GB18030 编码后重试。")


def _resolve_folder(folder: Any) -> Path:
    raw = _str_or_empty(folder).strip()
    if not raw:
        raise AttachmentError("工作区文件夹未设置或无法访问。")
    try:
        root = Path(os.path.abspath(os.path.expanduser(raw))).resolve()
    except OSError as exc:
        raise AttachmentError("工作区文件夹无法访问。") from exc
    if not root.is_dir():
        raise AttachmentError("工作区文件夹不存在或已被移动。")
    return root


def list_workspace_files(folder: str | Path, limit: int = 200) -> list[WorkspaceFile]:
    """扫描工作区文件（只读，不读取文件内容）。

    - 只返回文件，不返回目录；不跟随符号链接，也不进入 NTFS 联接点/挂载点（重解析目录）。
    - 最多递归 2 层子目录（根目录下的 sub/ 与 sub/deep/ 中的文件会被列出，更深层忽略）。
    - 跳过隐藏文件/目录（以 "." 开头）、Office 临时锁文件（"~$" 开头）以及常见构建/依赖目录
      （.git、.venv、venv、env、node_modules、__pycache__、build、dist、.idea、.vscode 等）。
    - 顺序：每个目录内先按目录名不区分大小写递归子目录，再按文件名不区分大小写列出当前目录文件。
    - 缺失或不可读的文件夹返回 []（记录警告），结果最多 limit 条（limit <= 0 返回 []）。
    - ext 为小写扩展名（不含点，无扩展名为 ""）；readable/reason 依据 extract_attachment 的支持规则。
    """
    try:
        max_files = int(limit)
    except (TypeError, ValueError):
        max_files = 200
    if max_files <= 0:
        return []
    raw = _str_or_empty(folder).strip()
    if not raw:
        return []
    try:
        candidate = Path(os.path.abspath(os.path.expanduser(raw)))
        if not candidate.is_dir():
            logger.warning("工作区文件夹不存在或不是目录，返回空文件列表。")
            return []
        root = candidate.resolve()
    except OSError as exc:
        logger.warning("无法访问工作区文件夹，返回空文件列表：%s", type(exc).__name__)
        return []

    results: list[WorkspaceFile] = []

    def scan(directory: Path, rel_dir: str, depth: int) -> None:
        if len(results) >= max_files:
            return
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            logger.warning("无法读取工作区子目录（%s）：%s", rel_dir or ".", type(exc).__name__)
            return
        dirs: list[os.DirEntry[str]] = []
        files: list[os.DirEntry[str]] = []
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name.startswith("~$"):
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if _is_reparse_dir(entry) or name.casefold() in _IGNORED_DIR_NAMES:
                        continue
                    dirs.append(entry)
                elif entry.is_file(follow_symlinks=False):
                    if name.casefold() in _IGNORED_FILE_NAMES:
                        continue
                    files.append(entry)
            except OSError:
                continue
        dirs.sort(key=lambda item: item.name.casefold())
        files.sort(key=lambda item: item.name.casefold())
        if depth < ENGINEERING_LIST_MAX_SUBDIR_DEPTH:
            for sub in dirs:
                if len(results) >= max_files:
                    return
                rel_sub = f"{rel_dir}/{sub.name}" if rel_dir else sub.name
                scan(Path(sub.path), rel_sub, depth + 1)
        for entry in files:
            if len(results) >= max_files:
                return
            rel_path = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                size = int(entry.stat(follow_symlinks=False).st_size)
            except OSError:
                continue
            ext = _extension_of(entry.name)
            readable, reason = _classify_extension(ext)
            results.append(
                WorkspaceFile(
                    rel_path=rel_path,
                    name=entry.name,
                    size=size,
                    ext=ext,
                    readable=readable,
                    reason=reason,
                )
            )

    scan(root, "", 0)
    return results


def _read_zip_part(archive: zipfile.ZipFile, name: str, budget: list[int]) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.is_dir():
        return None
    if info.file_size > _ZIP_MEMBER_MAX_BYTES or info.file_size > budget[0]:
        raise AttachmentError("Office 文档内部内容过大，无法解析。")
    try:
        data = archive.read(info)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, RuntimeError, ValueError, EOFError, NotImplementedError, zlib.error) as exc:
        logger.warning("读取 Office 压缩包内部文件失败：%s（%s）", name, type(exc).__name__)
        raise AttachmentError("无法读取 Office 文档：压缩包内容损坏或已加密。") from exc
    if len(data) > _ZIP_MEMBER_MAX_BYTES or len(data) > budget[0]:
        raise AttachmentError("Office 文档内部内容过大，无法解析。")
    budget[0] -= len(data)
    return data


def _parse_xml(data: bytes, label: str) -> ET.Element:
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError) as exc:
        logger.warning("解析 %s XML 失败：%s", label, type(exc).__name__)
        raise AttachmentError("无法解析 Office 文档：XML 内容损坏或格式不正确。") from exc


def _docx_collect_runs(element: ET.Element, out: list[str]) -> None:
    for child in element:
        tag = child.tag
        if tag == _W_P or tag == _W_PPR:
            continue
        if tag == _W_T:
            out.append(child.text or "")
        elif tag == _W_TAB:
            out.append("\t")
        elif tag == _W_BR or tag == _W_CR:
            out.append("\n")
        else:
            _docx_collect_runs(child, out)


def _extract_docx(archive: zipfile.ZipFile, budget: list[int]) -> str:
    raw = _read_zip_part(archive, "word/document.xml", budget)
    if raw is None:
        raise AttachmentError("无法解析 Word 文档：缺少正文内容。")
    root = _parse_xml(raw, "docx")
    paragraphs: list[str] = []
    for paragraph in root.iter(_W_P):
        buffer: list[str] = []
        _docx_collect_runs(paragraph, buffer)
        paragraphs.append("".join(buffer))
    return "\n".join(paragraphs)


def _extract_pptx(archive: zipfile.ZipFile, budget: list[int]) -> str:
    slide_names: list[tuple[int, str]] = []
    for name in archive.namelist():
        match = _SLIDE_RE.match(name)
        if match:
            slide_names.append((int(match.group(1)), name))
    if not slide_names:
        raise AttachmentError("无法解析 PowerPoint 文档：未找到幻灯片内容。")
    slide_names.sort()
    slides: list[str] = []
    for _, name in slide_names:
        raw = _read_zip_part(archive, name, budget)
        if raw is None:
            continue
        root = _parse_xml(raw, "pptx")
        paragraphs: list[str] = []
        for paragraph in root.iter(_A_P):
            buffer: list[str] = []
            for node in paragraph.iter():
                if node is paragraph:
                    continue
                if node.tag == _A_T:
                    buffer.append(node.text or "")
                elif node.tag == _A_BR:
                    buffer.append("\n")
            paragraphs.append("".join(buffer))
        slides.append("\n".join(paragraphs))
    return "\n".join(slides)


def _xlsx_rich_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    out: list[str] = []
    for child in element:
        tag = child.tag
        if tag == _X_T:
            out.append(child.text or "")
        elif tag == _X_R:
            for node in child.iter(_X_T):
                out.append(node.text or "")
    return "".join(out)


def _xlsx_cell_text(cell: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell.get("t", "")
    if cell_type == "inlineStr":
        inline = cell.find(_X_IS)
        return _xlsx_rich_text(inline)
    value_node = cell.find(_X_V)
    raw = value_node.text if value_node is not None and value_node.text is not None else ""
    if cell_type == "s":
        try:
            index = int(raw.strip())
        except ValueError:
            return ""
        if 0 <= index < len(shared_strings):
            return shared_strings[index]
        return ""
    if cell_type == "b":
        stripped = raw.strip()
        if stripped == "1":
            return "TRUE"
        if stripped == "0":
            return "FALSE"
        return raw
    return raw


def _extract_xlsx(archive: zipfile.ZipFile, budget: list[int]) -> str:
    sheet_names: list[tuple[int, str]] = []
    for name in archive.namelist():
        match = _SHEET_RE.match(name)
        if match:
            sheet_names.append((int(match.group(1)), name))
    if not sheet_names:
        raise AttachmentError("无法解析 Excel 文档：未找到工作表内容。")
    sheet_names.sort()

    shared_strings: list[str] = []
    shared_raw = _read_zip_part(archive, "xl/sharedStrings.xml", budget)
    if shared_raw is not None:
        shared_root = _parse_xml(shared_raw, "xlsx")
        for item in shared_root.iter(_X_SI):
            shared_strings.append(_xlsx_rich_text(item))

    lines: list[str] = []
    cell_count = 0
    capped = False
    for _, name in sheet_names[:_XLSX_MAX_SHEETS]:
        raw = _read_zip_part(archive, name, budget)
        if raw is None:
            continue
        root = _parse_xml(raw, "xlsx")
        for row in root.iter(_X_ROW):
            if capped:
                break
            cells: list[str] = []
            for cell in row:
                if cell.tag != _X_C:
                    continue
                if cell_count >= _XLSX_MAX_CELLS:
                    capped = True
                    break
                cells.append(_xlsx_cell_text(cell, shared_strings))
                cell_count += 1
            if cells:
                lines.append("\t".join(cells))
        if capped:
            break
    return "\n".join(lines)


def _extract_ooxml(ext: str, data: bytes) -> str:
    budget = [_ZIP_TOTAL_MAX_BYTES]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if ext == "docx":
                return _extract_docx(archive, budget)
            if ext == "pptx":
                return _extract_pptx(archive, budget)
            return _extract_xlsx(archive, budget)
    except AttachmentError:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        EOFError,
        NotImplementedError,
        zlib.error,
    ) as exc:
        logger.warning("解析 %s 文档失败：%s", ext, type(exc).__name__)
        raise AttachmentError("无法读取 Office 文档：文件已损坏、已加密或格式不正确。") from exc


def extract_attachment(folder: str | Path, rel_path: str, max_chars: int = 8000) -> Attachment:
    """在文件夹下安全读取附件并提取纯文本（只读）。

    - rel_path 必须是相对路径（接受 "/" 或 "\\" 分隔），拒绝绝对路径、盘符、"."、".."、
      含 ":" 的片段以及解析后（含符号链接）逃逸出工作区文件夹的路径。
    - 文本类：txt/md/markdown/csv/tsv/json/jsonl/yaml/yml/xml/html/htm/ini/cfg/conf/log/py/js/ts/
      tsx/jsx/java/c/h/cpp/hpp/cs/go/rs/rb/php/sql/sh/bat/ps1/rst（大小写不敏感）。
      上限 5 MB；先查前 4 KB 是否含 NUL（二进制 -> "不支持二进制文件"），再依次用 UTF-8-sig、GB18030 解码。
    - OOXML（标准库 zipfile + ElementTree 解析）：docx（word/document.xml 的 w:p 段落按换行拼接，
      包含表格内段落）、pptx（ppt/slides/slideN.xml 按页码排序，a:t 文本按段落换行拼接；不解析备注）、
      xlsx（xl/sharedStrings.xml 共享字符串含富文本，xl/worksheets/sheetN.xml 按编号排序，行内字符串/布尔/数字；
      最多 30 个工作表、50000 个单元格）。zip 上限 20 MB；损坏/加密/缺内容 -> 可读 AttachmentError。
    - PDF -> "PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"；其他扩展名 -> 可读 AttachmentError。
    - 文本严格截断到 max_chars 个字符（不追加提示；若切点恰在 CRLF 中间则去掉尾部 CR），
      truncated 表示是否发生截断，char_count == len(text)，size_bytes 为原始文件字节数，
      rel_path 使用 "/" 分隔，name 为文件名。
    """
    root = _resolve_folder(folder)
    try:
        parts = _normalize_relative_parts(rel_path)
    except ValueError as exc:
        if "绝对路径" in str(exc):
            raise AttachmentError("附件路径不安全：不允许使用绝对路径。") from exc
        raise AttachmentError("附件路径不安全：不允许包含 .. 或非法路径片段。") from exc
    display_path = "/".join(parts)
    if not rel_path or not _str_or_empty(rel_path).strip():
        raise AttachmentError("附件路径为空。")
    candidate = root.joinpath(*parts)
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise AttachmentError(f"无法访问附件：{display_path}") from exc
    if resolved == root or not _is_within(root, resolved):
        raise AttachmentError("附件路径不安全：不允许访问工作区以外的文件。")
    if not resolved.exists():
        raise AttachmentError(f"附件不存在：{display_path}")
    if not resolved.is_file():
        raise AttachmentError(f"不是有效的文件：{display_path}")

    filename = parts[-1]
    ext = _extension_of(filename)
    if ext == "pdf":
        raise AttachmentError(_PDF_UNSUPPORTED_MESSAGE)
    if ext not in _TEXT_EXTENSIONS and ext not in _OOXML_EXTENSIONS:
        raise AttachmentError(f"暂不支持的文件类型：{display_path}（仅支持文本类文件与 docx/pptx/xlsx）")

    try:
        stat_result = resolved.stat()
    except OSError as exc:
        raise AttachmentError(f"无法读取附件信息：{display_path}") from exc
    size_bytes = int(stat_result.st_size)
    is_ooxml = ext in _OOXML_EXTENSIONS
    max_bytes = _OOXML_MAX_BYTES if is_ooxml else _TEXT_MAX_BYTES
    if size_bytes > max_bytes:
        limit_mb = 20 if is_ooxml else 5
        raise AttachmentError(f"附件过大：{display_path}（最大支持 {limit_mb} MB）")
    try:
        with open(resolved, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        logger.warning("读取附件失败：%s（%s）", display_path, type(exc).__name__)
        raise AttachmentError(f"无法读取附件：{display_path}") from exc
    if len(data) > max_bytes:
        limit_mb = 20 if is_ooxml else 5
        raise AttachmentError(f"附件过大：{display_path}（最大支持 {limit_mb} MB）")

    if is_ooxml:
        full_text = _extract_ooxml(ext, data)
    else:
        full_text = _decode_text(data)
    text, truncated = _truncate_text(full_text, max_chars)
    return Attachment(
        name=filename,
        rel_path=display_path,
        text=text,
        truncated=truncated,
        char_count=len(text),
        size_bytes=size_bytes,
    )


def _one_line(value: Any) -> str:
    return _str_or_empty(value).replace("\r", " ").replace("\n", " ").strip()


def _safe_display_rel(rel_path: Any, fallback_name: str) -> str:
    raw = _str_or_empty(rel_path).replace("\\", "/").strip()
    if raw.startswith("/") or _DRIVE_RE.match(raw):
        raw = raw.rsplit("/", 1)[-1]
    cleaned: list[str] = []
    for part in raw.split("/"):
        if part in ("", ".", ".."):
            continue
        line = _one_line(part)
        if line and not _DRIVE_RE.match(line):
            cleaned.append(line)
    if not cleaned:
        return _one_line(fallback_name) or "附件"
    return "/".join(cleaned)


def build_context_block(attachments: Sequence[Attachment], total_limit: int = 16000) -> str:
    """把附件文本拼成与用户正文明确分隔的提示词资料块。

    精确格式（无尾随换行）：
        【工作区附件资料（仅供本次提问参考，非用户正文）】
        --- 文件 1：{name}（{rel_path}）---
        {text}
        --- 文件 2：{name}（{rel_path}）---
        {text}
    - attachments 为空或 total_limit <= 0 时返回 ""。
    - 总长度严格不超过 total_limit；超出时截断当前附件文本并追加 "[附件内容因长度限制已截断]"，
      后续附件不再加入。若 total_limit 过小放不下完整文件头，则尽量在剩余空间内只放截断提示；
      若连首行标题都放不下，则返回标题的前 total_limit 个字符。
    - name/rel_path 会去掉换行并净化：绝对路径只保留文件名，丢弃 ".."、"." 与盘符，不会泄露工作区绝对路径。
    """
    items = list(attachments or [])
    if not items:
        return ""
    try:
        limit = int(total_limit)
    except (TypeError, ValueError):
        limit = 16000
    if limit <= 0:
        return ""
    if len(_CONTEXT_HEADER) >= limit:
        return _CONTEXT_HEADER[:limit]
    chunks: list[str] = [_CONTEXT_HEADER]
    used = len(_CONTEXT_HEADER)
    file_index = 0
    for attachment in items:
        if not isinstance(attachment, Attachment):
            continue
        file_index += 1
        remaining = limit - used
        name = _one_line(attachment.name) or "附件"
        rel_path = _safe_display_rel(attachment.rel_path, name)
        section_header = f"\n--- 文件 {file_index}：{name}（{rel_path}）---\n"
        body = _str_or_empty(attachment.text)
        if len(section_header) + len(body) <= remaining:
            chunks.append(section_header)
            chunks.append(body)
            used += len(section_header) + len(body)
            continue
        notice = _CONTEXT_TRUNCATED_NOTICE
        if remaining >= len(section_header) + len(notice) + 1:
            available = remaining - len(section_header) - len(notice) - 1
            chunks.append(section_header)
            chunks.append(body[:available])
            chunks.append("\n")
            chunks.append(notice)
        elif remaining >= len(section_header) + len(notice):
            available = remaining - len(section_header) - len(notice)
            chunks.append(section_header)
            chunks.append(body[:available])
            chunks.append(notice)
        elif remaining >= len(notice):
            chunks.append(notice)
        break
    return "".join(chunks)


class WorkspaceStore:
    """本地工作区与对话存储。

    存储布局（仅使用 storage_root，不依赖 config.py）：
    - <storage_root>/workspaces.json：
      {"version": 1, "workspaces": [Workspace.to_dict(), ...]}，UTF-8、ensure_ascii=False、缩进 2。
    - <storage_root>/conversations/<workspace_id>/<conversation_id>.json：
      单个 Conversation JSON 对象（id/workspace_id/title/created_at/updated_at/messages）。
    - ID 必须匹配 [A-Za-z0-9_-]{1,64}，否则抛出 WorkspaceError；新 ID 为 uuid4().hex[:12]。
    - 对话消息 messages 按原样保存与读取；保存时更新 conversation.updated_at、保留 created_at，
      标题为空白时改为 "新对话"。
    - 写入使用临时文件 + fsync + os.replace 原子替换；实例内使用 RLock 串行化访问。
    - 注册表或对话文件缺失/损坏时记录 warning 并回退（损坏注册表备份为 workspaces.json.corrupt.bak），不崩溃。
    - 任何方法都不会创建、修改或删除工作区文件夹内的文件；delete_workspace 只删注册表记录，
      delete_conversations=True 时也只清理 conversations/<workspace_id>。
    - list_workspaces 按 updated_at 降序，相同则按 id 升序；list_conversations 按 updated_at 降序，相同则按 id 升序。
    """

    def __init__(self, storage_root: str | Path) -> None:
        raw = _str_or_empty(storage_root).strip()
        if not raw:
            raise WorkspaceError("工作区存储目录不能为空。")
        try:
            self.storage_root = Path(os.path.abspath(os.path.expanduser(raw)))
        except (OSError, ValueError) as exc:
            raise WorkspaceError("工作区存储目录无效。") from exc
        self.registry_path = self.storage_root / _REGISTRY_FILENAME
        self.conversations_dir = self.storage_root / _CONVERSATIONS_DIRNAME
        self._lock = threading.RLock()

    def _backup_corrupt_registry(self) -> None:
        path = self.registry_path
        if not path.exists():
            return
        backup = path.with_name(path.name + ".corrupt.bak")
        try:
            shutil.copy2(path, backup)
            logger.warning("已备份损坏的工作区注册表：%s", backup.name)
        except OSError as exc:
            logger.warning("备份损坏的工作区注册表失败：%s", type(exc).__name__)

    def _load_registry(self) -> list[Workspace]:
        path = self.registry_path
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("工作区注册表损坏或无法读取，已回退为空列表：%s（%s）", path.name, type(exc).__name__)
            self._backup_corrupt_registry()
            return []
        if not isinstance(data, Mapping) or not isinstance(data.get("workspaces"), list):
            logger.warning("工作区注册表结构无效，已回退为空列表：%s", path.name)
            self._backup_corrupt_registry()
            return []
        result: list[Workspace] = []
        seen: set[str] = set()
        for item in data.get("workspaces", []):
            if not isinstance(item, Mapping):
                logger.warning("忽略无效的工作区记录（不是对象）。")
                continue
            workspace = Workspace.from_dict(item)
            if not _ID_RE.match(workspace.id) or not workspace.folder_path.strip():
                logger.warning("忽略无效的工作区记录（ID 或文件夹路径无效）。")
                continue
            if workspace.id in seen:
                logger.warning("忽略重复的工作区 ID：%s", workspace.id)
                continue
            if not workspace.name.strip():
                workspace.name = Path(workspace.folder_path).name or workspace.folder_path
            seen.add(workspace.id)
            result.append(workspace)
        return result

    def _save_registry(self, workspaces: list[Workspace]) -> None:
        payload = {"version": _REGISTRY_VERSION, "workspaces": [item.to_dict() for item in workspaces]}
        _atomic_write_json(self.registry_path, payload)

    def _conversation_path(self, workspace_id: str, conversation_id: str) -> Path:
        return self.conversations_dir / workspace_id / f"{conversation_id}.json"

    def _read_json_file(self, path: Path, label: str) -> Any | None:
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("%s文件读取失败或内容损坏，已忽略：%s（%s）", label, path.name, type(exc).__name__)
            return None

    def list_workspaces(self) -> list[Workspace]:
        with self._lock:
            items = self._load_registry()
        items.sort(key=lambda item: item.id)
        items.sort(key=lambda item: item.updated_at or "", reverse=True)
        return items

    def get_workspace(self, id: str) -> Workspace | None:
        workspace_id = _validate_id(id, "工作区")
        with self._lock:
            for item in self._load_registry():
                if item.id == workspace_id:
                    return item
        return None

    def create_workspace(self, name: str, folder_path: str | Path) -> Workspace:
        """登记一个已存在的工作区文件夹（只读访问该文件夹）。

        名称留空时使用文件夹名；相同名称且指向同一文件夹的重复登记会被拒绝，
        同一文件夹可使用不同名称再次登记。文件夹不存在/不是目录时抛出 WorkspaceError。
        """
        folder_raw = _str_or_empty(folder_path).strip()
        if not folder_raw:
            raise WorkspaceError("请选择工作区文件夹。")
        try:
            candidate = Path(os.path.abspath(os.path.expanduser(folder_raw)))
            if not candidate.exists():
                raise WorkspaceError(f"工作区文件夹不存在：{candidate}")
            if not candidate.is_dir():
                raise WorkspaceError(f"工作区路径不是文件夹：{candidate}")
            resolved = candidate.resolve()
        except WorkspaceError:
            raise
        except OSError as exc:
            raise WorkspaceError("无法访问所选工作区文件夹，请检查路径和权限。") from exc
        display_name = _strip_or_empty(name) or resolved.name or "工作区"
        folder_text = str(resolved)
        folder_key = os.path.normcase(folder_text)
        with self._lock:
            items = self._load_registry()
            for item in items:
                if item.name.casefold() == display_name.casefold() and os.path.normcase(item.folder_path) == folder_key:
                    raise WorkspaceError("已存在同名且指向同一文件夹的工作区。")
            existing_ids = {item.id for item in items}
            workspace_id = uuid.uuid4().hex[:12]
            while workspace_id in existing_ids:
                workspace_id = uuid.uuid4().hex[:12]
            now = _now_iso()
            workspace = Workspace(
                id=workspace_id,
                name=display_name,
                folder_path=folder_text,
                created_at=now,
                updated_at=now,
            )
            items.append(workspace)
            self._save_registry(items)
            return workspace

    def rename_workspace(self, id: str, name: str) -> Workspace:
        workspace_id = _validate_id(id, "工作区")
        new_name = _strip_or_empty(name)
        if not new_name:
            raise WorkspaceError("工作区名称不能为空。")
        with self._lock:
            items = self._load_registry()
            target = next((item for item in items if item.id == workspace_id), None)
            if target is None:
                raise WorkspaceError("工作区不存在或已被删除。")
            folder_key = os.path.normcase(target.folder_path)
            for item in items:
                if (
                    item.id != workspace_id
                    and item.name.casefold() == new_name.casefold()
                    and os.path.normcase(item.folder_path) == folder_key
                ):
                    raise WorkspaceError("已存在同名且指向同一文件夹的工作区。")
            target.name = new_name
            target.updated_at = _now_iso()
            self._save_registry(items)
            return target

    def delete_workspace(self, id: str, delete_conversations: bool = False) -> bool:
        """删除工作区登记；绝不触碰工作区文件夹本身。"""
        workspace_id = _validate_id(id, "工作区")
        with self._lock:
            items = self._load_registry()
            remaining = [item for item in items if item.id != workspace_id]
            if len(remaining) == len(items):
                return False
            self._save_registry(remaining)
            if delete_conversations:
                target_dir = self.conversations_dir / workspace_id
                try:
                    if target_dir.is_dir():
                        shutil.rmtree(target_dir)
                except OSError as exc:
                    logger.warning("删除工作区对话目录失败（%s）：%s", workspace_id, type(exc).__name__)
            return True

    def list_conversations(self, workspace_id: str) -> list[ConversationSummary]:
        """列出该工作区下的对话摘要；损坏的对话文件会被跳过并记录警告。"""
        wid = _validate_id(workspace_id, "工作区")
        directory = self.conversations_dir / wid
        summaries: list[ConversationSummary] = []
        with self._lock:
            try:
                if not directory.is_dir():
                    return []
                entries = list(os.scandir(directory))
            except OSError as exc:
                logger.warning("无法读取对话目录（%s）：%s", wid, type(exc).__name__)
                return []
            for entry in entries:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                name = entry.name
                if not name.endswith(".json"):
                    continue
                stem = name[:-5]
                if not _ID_RE.match(stem):
                    logger.warning("忽略文件名无效的对话文件：%s", name)
                    continue
                data = self._read_json_file(Path(entry.path), "对话")
                if data is None:
                    continue
                if not isinstance(data, Mapping):
                    logger.warning("对话文件结构无效，已忽略：%s", name)
                    continue
                conversation = Conversation.from_dict(data)
                summaries.append(
                    ConversationSummary(
                        id=stem,
                        workspace_id=wid,
                        title=conversation.title,
                        updated_at=conversation.updated_at,
                        message_count=len(conversation.messages) if isinstance(conversation.messages, list) else 0,
                        preview=_preview_from_messages(conversation.messages),
                    )
                )
        summaries.sort(key=lambda item: item.id)
        summaries.sort(key=lambda item: item.updated_at or "", reverse=True)
        return summaries

    def load_conversation(self, workspace_id: str, conversation_id: str) -> Conversation | None:
        wid = _validate_id(workspace_id, "工作区")
        cid = _validate_id(conversation_id, "对话")
        path = self._conversation_path(wid, cid)
        with self._lock:
            data = self._read_json_file(path, "对话")
        if data is None:
            return None
        if not isinstance(data, Mapping):
            logger.warning("对话文件结构无效，已忽略：%s", path.name)
            return None
        conversation = Conversation.from_dict(data)
        if not conversation.id:
            conversation.id = cid
        if not conversation.workspace_id:
            conversation.workspace_id = wid
        return conversation

    def save_conversation(self, conversation: Conversation) -> None:
        if not isinstance(conversation, Conversation):
            raise WorkspaceError("对话数据类型无效。")
        workspace_id = _validate_id(conversation.workspace_id, "工作区")
        conversation_id = _validate_id(conversation.id, "对话")
        messages = conversation.messages
        if not isinstance(messages, list):
            raise WorkspaceError("对话消息格式无效：messages 必须是列表。")
        now = _now_iso()
        title = _strip_or_empty(conversation.title) or DEFAULT_CONVERSATION_TITLE
        created_at = _strip_or_empty(conversation.created_at) or now
        payload = {
            "id": conversation_id,
            "workspace_id": workspace_id,
            "title": title,
            "created_at": created_at,
            "updated_at": now,
            "messages": messages,
        }
        with self._lock:
            _atomic_write_json(self._conversation_path(workspace_id, conversation_id), payload)
        conversation.id = conversation_id
        conversation.workspace_id = workspace_id
        conversation.title = title
        conversation.created_at = created_at
        conversation.updated_at = now

    def delete_conversation(self, workspace_id: str, conversation_id: str) -> bool:
        wid = _validate_id(workspace_id, "工作区")
        cid = _validate_id(conversation_id, "对话")
        path = self._conversation_path(wid, cid)
        with self._lock:
            try:
                path.unlink()
                return True
            except FileNotFoundError:
                return False
            except OSError as exc:
                logger.warning("删除对话文件失败：%s（%s）", path.name, type(exc).__name__)
                raise WorkspaceError("删除对话失败，请检查文件权限或占用情况。") from exc

    def new_conversation(self, workspace_id: str, title: str = DEFAULT_CONVERSATION_TITLE) -> Conversation:
        """创建并立即保存一个空对话；工作区必须已登记。"""
        wid = _validate_id(workspace_id, "工作区")
        with self._lock:
            if not any(item.id == wid for item in self._load_registry()):
                raise WorkspaceError("工作区不存在或已被删除。")
            directory = self.conversations_dir / wid
            conversation_id = ""
            for _ in range(20):
                candidate = uuid.uuid4().hex[:12]
                if not (directory / f"{candidate}.json").exists():
                    conversation_id = candidate
                    break
            if not conversation_id:
                raise WorkspaceError("无法生成唯一的对话 ID，请重试。")
            now = _now_iso()
            conversation = Conversation(
                id=conversation_id,
                workspace_id=wid,
                title=_strip_or_empty(title) or DEFAULT_CONVERSATION_TITLE,
                created_at=now,
                updated_at=now,
                messages=[],
            )
            self.save_conversation(conversation)
            return conversation
