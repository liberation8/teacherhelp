"""WorkspaceStore / 附件提取 / 上下文块 核心测试（仅标准库 + tmp_path）。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.core.workspaces import (
    Attachment,
    AttachmentError,
    Conversation,
    WorkspaceError,
    WorkspaceStore,
    build_context_block,
    extract_attachment,
    list_workspace_files,
)

CONTEXT_HEADER = "【工作区附件资料（仅供本次提问参考，非用户正文）】"
TRUNCATED_NOTICE = "[附件内容因长度限制已截断]"


def _make_zip(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return path


def _docx_parts(body_xml: str) -> dict[str, str]:
    return {
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body_xml}</w:body></w:document>"
        )
    }


def _pptx_parts(slides: dict[int, str]) -> dict[str, str]:
    parts: dict[str, str] = {}
    for number, content in slides.items():
        parts[f"ppt/slides/slide{number}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree>'
            f"{content}</p:spTree></p:cSld></p:sld>"
        )
    return parts


def _xlsx_parts(shared_xml: str | None, sheets: dict[int, str]) -> dict[str, str]:
    parts: dict[str, str] = {}
    if shared_xml is not None:
        parts["xl/sharedStrings.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"{shared_xml}</sst>"
        )
    for number, rows in sheets.items():
        parts[f"xl/worksheets/sheet{number}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{rows}</sheetData></worksheet>"
        )
    return parts


# ---------------------------------------------------------------------------
# WorkspaceStore CRUD / 持久化 / 排序
# ---------------------------------------------------------------------------


def test_workspace_crud_persists_across_store_instances(tmp_path):
    root = tmp_path / "storage"
    folder_a = tmp_path / "vault" / "生物"
    folder_b = tmp_path / "vault" / "物理"
    folder_a.mkdir(parents=True)
    folder_b.mkdir(parents=True)
    (folder_a / "光合作用.txt").write_text("叶绿体", encoding="utf-8")

    store = WorkspaceStore(root)
    assert store.list_workspaces() == []

    first = store.create_workspace("生物组", folder_a)
    second = store.create_workspace("", folder_b)
    assert second.name == "物理"  # 名称留空回退文件夹名
    assert len(first.id) == 12 and first.id != second.id
    assert first.folder_path == str(folder_a.resolve())
    assert first.created_at and first.updated_at

    listed = [item.id for item in store.list_workspaces()]
    assert listed == [second.id, first.id]  # updated_at 降序

    # 重新打开：数据落盘到 workspaces.json
    reopened = WorkspaceStore(root)
    got = reopened.get_workspace(first.id)
    assert got is not None and got.name == "生物组" and got.folder_path == first.folder_path
    assert reopened.get_workspace("0" * 12) is None
    registry = json.loads((root / "workspaces.json").read_text(encoding="utf-8"))
    assert registry["version"] == 1
    assert [item["id"] for item in registry["workspaces"]] == [first.id, second.id]

    # 同名同文件夹拒绝；同文件夹不同名允许
    with pytest.raises(WorkspaceError, match="同名"):
        store.create_workspace("生物组", folder_a)
    same_folder_other_name = store.create_workspace("生物（副本）", folder_a)
    assert same_folder_other_name.id != first.id

    # 重命名：空白拒绝；与同文件夹其他工作区重名拒绝；正常更新 updated_at
    with pytest.raises(WorkspaceError):
        store.rename_workspace(first.id, "   ")
    with pytest.raises(WorkspaceError):
        store.rename_workspace(first.id, "生物（副本）")
    with pytest.raises(WorkspaceError):
        store.rename_workspace("missing-id", "新名称")
    renamed = store.rename_workspace(first.id, "生物改名")
    assert renamed.name == "生物改名"
    assert WorkspaceStore(root).get_workspace(first.id).name == "生物改名"

    # 删除：只删登记，不碰工作区文件夹
    assert store.delete_workspace(first.id) is True
    assert store.delete_workspace(first.id) is False
    assert store.get_workspace(first.id) is None
    assert (folder_a / "光合作用.txt").read_text(encoding="utf-8") == "叶绿体"
    assert WorkspaceStore(root).get_workspace(second.id) is not None

    # 不存在或不是文件夹
    with pytest.raises(WorkspaceError):
        store.create_workspace("缺失", tmp_path / "nope")
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        store.create_workspace("文件", file_path)
    with pytest.raises(WorkspaceError):
        store.create_workspace("空路径", "  ")
    with pytest.raises(WorkspaceError):
        WorkspaceStore("   ")


def test_workspace_id_validation(tmp_path):
    store = WorkspaceStore(tmp_path / "storage")
    for bad in ("../escape", "a/b", "", "x" * 65, "中文", "a b"):
        with pytest.raises(WorkspaceError):
            store.get_workspace(bad)
        with pytest.raises(WorkspaceError):
            store.save_conversation(Conversation(id="ok", workspace_id=bad))
    with pytest.raises(WorkspaceError):
        store.save_conversation(Conversation(id="../x", workspace_id="ok"))
    with pytest.raises(WorkspaceError):
        store.save_conversation(Conversation(id="ok", workspace_id="ok", messages="not-list"))
    with pytest.raises(WorkspaceError):
        store.save_conversation("not-a-conversation")


# ---------------------------------------------------------------------------
# 对话持久化 / 排序 / 损坏容错
# ---------------------------------------------------------------------------


def test_conversation_crud_persistence_and_ordering(tmp_path):
    root = tmp_path / "storage"
    folder = tmp_path / "ws"
    folder.mkdir()
    store = WorkspaceStore(root)
    workspace = store.create_workspace("数学", folder)

    with pytest.raises(WorkspaceError, match="工作区不存在"):
        store.new_conversation("0" * 12)

    c1 = store.new_conversation(workspace.id)
    assert c1.title == "新对话" and c1.messages == []
    assert store.load_conversation(workspace.id, c1.id).messages == []

    c2 = store.new_conversation(workspace.id, "  函数复习  ")
    assert c2.title == "函数复习"

    c1.messages.append({"role": "user", "content": "二次函数顶点式怎么求？\n请举例"})
    store.save_conversation(c1)
    assert c1.updated_at >= c2.updated_at
    c2.messages.append({"role": "user", "content": "三角函数"})
    c2.messages.append({"role": "assistant", "content": "正弦余弦"})
    c2.title = "   "  # 空白标题落盘时回退默认值
    store.save_conversation(c2)
    assert c2.title == "新对话"

    path = root / "conversations" / workspace.id / f"{c1.id}.json"
    assert path.exists()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["id"] == c1.id and on_disk["workspace_id"] == workspace.id
    assert on_disk["messages"][0]["content"].startswith("二次函数")

    summaries = store.list_conversations(workspace.id)
    assert [item.id for item in summaries] == [c2.id, c1.id]  # updated_at 降序
    first = summaries[0]
    assert first.message_count == 2
    assert first.preview == "三角函数"  # 取首条消息，空白归一化
    assert summaries[1].preview == "二次函数顶点式怎么求？ 请举例"[:80]

    # 第二个实例可读；原始消息结构原样保留
    reopened = WorkspaceStore(root)
    loaded = reopened.load_conversation(workspace.id, c2.id)
    assert loaded is not None
    assert loaded.messages == c2.messages
    assert loaded.title == "新对话"

    # 保存同 ID 更新而非重复，created_at 保留
    created = loaded.created_at
    loaded.messages.append({"role": "user", "content": "追加"})
    reopened.save_conversation(loaded)
    again = WorkspaceStore(root).load_conversation(workspace.id, c2.id)
    assert len(again.messages) == 3 and again.created_at == created
    assert len(reopened.list_conversations(workspace.id)) == 2

    assert reopened.delete_conversation(workspace.id, c1.id) is True
    assert reopened.delete_conversation(workspace.id, c1.id) is False
    assert reopened.load_conversation(workspace.id, c1.id) is None

    # delete_workspace(delete_conversations=True) 清掉对话目录
    assert reopened.delete_workspace(workspace.id, delete_conversations=True) is True
    assert not (root / "conversations" / workspace.id).exists()
    assert reopened.load_conversation(workspace.id, c2.id) is None
    assert reopened.list_conversations(workspace.id) == []


def test_corrupt_registry_and_conversation_tolerance(tmp_path):
    root = tmp_path / "storage"
    root.mkdir()
    store = WorkspaceStore(root)

    # 损坏 JSON：回退空列表并备份
    (root / "workspaces.json").write_text("{not valid json", encoding="utf-8")
    assert store.list_workspaces() == []
    backup = root / "workspaces.json.corrupt.bak"
    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == "{not valid json"

    # 结构无效：同样回退
    (root / "workspaces.json").write_text('{"version": 1, "workspaces": "oops"}', encoding="utf-8")
    assert store.list_workspaces() == []

    # 混合有效/无效记录
    folder = tmp_path / "folder"
    folder.mkdir()
    payload = {
        "version": 1,
        "workspaces": [
            {"id": "good1", "name": "有效", "folder_path": str(folder), "updated_at": "2026-01-02T00:00:00+00:00"},
            {"id": "bad id", "name": "非法ID", "folder_path": str(folder)},
            {"id": "nofolder", "name": "缺目录", "folder_path": "  "},
            "not-a-dict",
            {"id": "good1", "name": "重复", "folder_path": str(folder)},
            {"id": "noname", "name": "  ", "folder_path": str(folder), "updated_at": "2026-01-01T00:00:00+00:00"},
        ],
    }
    (root / "workspaces.json").write_text(json.dumps(payload), encoding="utf-8")
    listed = store.list_workspaces()
    assert [item.id for item in listed] == ["good1", "noname"]
    assert listed[1].name == folder.name  # 缺名回退文件夹名

    # 对话损坏：列表跳过，单条读取返回 None
    conv_dir = root / "conversations" / "good1"
    conv_dir.mkdir(parents=True)
    (conv_dir / "broken.json").write_text("{broken", encoding="utf-8")
    (conv_dir / "list.json").write_text("[1, 2, 3]", encoding="utf-8")
    (conv_dir / "notjson.txt").write_text("ignored", encoding="utf-8")
    (conv_dir / "bad name.json").write_text("{}", encoding="utf-8")
    store.save_conversation(
        Conversation(id="ok1", workspace_id="good1", title="正常", messages=[{"role": "user", "content": "hi"}])
    )
    summaries = store.list_conversations("good1")
    assert [item.id for item in summaries] == ["ok1"]
    assert store.load_conversation("good1", "broken") is None
    assert store.load_conversation("good1", "list") is None
    assert store.load_conversation("good1", "missing") is None
    # 目录不存在 / 工作区 ID 非法
    assert store.list_conversations("ghost") == []
    with pytest.raises(WorkspaceError):
        store.load_conversation("good1", "bad name")
    with pytest.raises(WorkspaceError):
        store.load_conversation("good1", "../x")


# ---------------------------------------------------------------------------
# list_workspace_files
# ---------------------------------------------------------------------------


def test_list_workspace_files_filters_order_and_reasons(tmp_path):
    folder = tmp_path / "workspace"
    (folder / "sub" / "deep" / "deeper").mkdir(parents=True)
    (folder / "sub" / "deep" / "deeper" / "too_deep.txt").write_text("x", encoding="utf-8")
    (folder / "node_modules" / "pkg").mkdir(parents=True)
    (folder / "node_modules" / "pkg" / "skip.js").write_text("x", encoding="utf-8")
    (folder / ".git").mkdir()
    (folder / ".git" / "config").write_text("x", encoding="utf-8")
    (folder / "notes.txt").write_text("hello", encoding="utf-8")
    (folder / "B.MD").write_text("# title", encoding="utf-8")
    (folder / "slides.pptx").write_bytes(b"zip-placeholder")
    (folder / "report.pdf").write_bytes(b"%PDF-1.4")
    (folder / "archive.zip").write_bytes(b"PK")
    (folder / "noext").write_text("x", encoding="utf-8")
    (folder / ".hidden.txt").write_text("x", encoding="utf-8")
    (folder / "~$lock.docx").write_text("x", encoding="utf-8")
    (folder / "Thumbs.db").write_text("x", encoding="utf-8")
    (folder / "sub" / "c.txt").write_text("x", encoding="utf-8")
    (folder / "sub" / "deep" / "d.txt").write_text("x", encoding="utf-8")

    items = list_workspace_files(folder)
    rels = [item.rel_path for item in items]
    # 每个目录内先递归子目录（子目录名排序）再列本目录文件
    assert rels == [
        "sub/deep/d.txt",
        "sub/c.txt",
        "archive.zip",
        "B.MD",
        "noext",
        "notes.txt",
        "report.pdf",
        "slides.pptx",
    ]
    by_rel = {item.rel_path: item for item in items}
    assert by_rel["notes.txt"].size == 5
    assert by_rel["notes.txt"].ext == "txt" and by_rel["notes.txt"].readable is True
    assert by_rel["B.MD"].ext == "md" and by_rel["B.MD"].name == "B.MD"
    assert by_rel["slides.pptx"].readable is True
    assert by_rel["noext"].ext == "" and by_rel["noext"].readable is False
    assert by_rel["report.pdf"].readable is False
    assert by_rel["report.pdf"].reason == "PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"
    assert by_rel["archive.zip"].readable is False
    assert "暂不支持" in by_rel["archive.zip"].reason
    assert not any("too_deep" in rel or "skip.js" in rel or "hidden" in rel for rel in rels)

    # limit 生效 / 非法 limit / 缺失文件夹
    assert [item.rel_path for item in list_workspace_files(folder, limit=2)] == [
        "sub/deep/d.txt",
        "sub/c.txt",
    ]
    assert list_workspace_files(folder, limit=0) == []
    assert list_workspace_files(folder, limit="bad") != []
    assert list_workspace_files(tmp_path / "missing") == []
    assert list_workspace_files("   ") == []
    file_not_dir = tmp_path / "single.txt"
    file_not_dir.write_text("x", encoding="utf-8")
    assert list_workspace_files(file_not_dir) == []


# ---------------------------------------------------------------------------
# extract_attachment：文本 / 编码 / 截断 / 拒绝
# ---------------------------------------------------------------------------


def test_extract_text_encodings_and_truncation(tmp_path):
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "utf8.txt").write_bytes(b"\xef\xbb\xbfFirst line\r\nSecond line")
    (folder / "gb.txt").write_bytes("中文内容：光合作用".encode("gb18030"))
    (folder / "sub").mkdir()
    (folder / "sub" / "nested.md").write_text("片段", encoding="utf-8")

    att = extract_attachment(folder, "utf8.txt")
    assert att.name == "utf8.txt" and att.rel_path == "utf8.txt"
    assert att.text == "First line\r\nSecond line"
    assert att.truncated is False and att.char_count == len(att.text)
    assert att.size_bytes == (folder / "utf8.txt").stat().st_size

    gb = extract_attachment(folder, "gb.txt")
    assert gb.text == "中文内容：光合作用"

    nested = extract_attachment(folder, "sub\\nested.md")
    assert nested.rel_path == "sub/nested.md" and nested.text == "片段"

    # 截断在 CRLF 中间时去掉尾部 CR
    cut = extract_attachment(folder, "utf8.txt", max_chars=11)
    assert cut.text == "First line"  # 原文本第 11 个字符是 \r，下一字符为 \n
    assert cut.truncated is True and cut.char_count == len(cut.text)
    whole = extract_attachment(folder, "utf8.txt", max_chars=10000)
    assert whole.truncated is False
    zero = extract_attachment(folder, "utf8.txt", max_chars=0)
    assert zero.text == "" and zero.truncated is True and zero.char_count == 0


def test_extract_rejects_binary_nul_unsupported_pdf_and_traversal(tmp_path):
    folder = tmp_path / "ws"
    (folder / "sub").mkdir(parents=True)
    (folder / "bin.txt").write_bytes(b"abc\x00def")
    (folder / "doc.pdf").write_bytes(b"%PDF-1.4")
    (folder / "img.png").write_bytes(b"\x89PNG")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (folder / "sub" / "in.txt").write_text("ok", encoding="utf-8")

    with pytest.raises(AttachmentError, match="二进制"):
        extract_attachment(folder, "bin.txt")

    with pytest.raises(AttachmentError) as pdf_exc:
        extract_attachment(folder, "doc.pdf")
    assert str(pdf_exc.value) == "PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"

    with pytest.raises(AttachmentError, match="暂不支持的文件类型"):
        extract_attachment(folder, "img.png")
    with pytest.raises(AttachmentError, match="附件不存在"):
        extract_attachment(folder, "missing.txt")
    with pytest.raises(AttachmentError, match="不是有效的文件"):
        extract_attachment(folder, "sub")

    for bad in (
        "../outside.txt",
        "sub/../../outside.txt",
        "..\\outside.txt",
        str(outside),
        "C:/Windows/win.ini",
        "/etc/passwd",
        "sub/./in.txt",
        "sub//in.txt",
        "sub/in.txt:stream",
        "",
        "   ",
    ):
        with pytest.raises(AttachmentError) as exc:
            extract_attachment(folder, bad)
        assert "不安全" in str(exc.value) or "为空" in str(exc.value), (bad, str(exc.value))

    # 文件夹不存在
    with pytest.raises(AttachmentError, match="工作区文件夹"):
        extract_attachment(tmp_path / "no-such-folder", "x.txt")


def test_extract_text_size_limit(tmp_path, monkeypatch):
    folder = tmp_path / "ws"
    folder.mkdir()
    big = folder / "big.txt"
    big.write_bytes(b"a" * (5 * 1024 * 1024 + 1))
    with pytest.raises(AttachmentError, match="附件过大"):
        extract_attachment(folder, "big.txt")
    big.write_bytes(b"a" * 16)
    monkeypatch.setattr("app.core.workspaces._TEXT_MAX_BYTES", 8)
    with pytest.raises(AttachmentError, match="附件过大"):
        extract_attachment(folder, "big.txt")


# ---------------------------------------------------------------------------
# OOXML（docx / pptx / xlsx）
# ---------------------------------------------------------------------------


def test_extract_docx_paragraphs_table_and_errors(tmp_path):
    folder = tmp_path / "ws"
    folder.mkdir()
    body = (
        "<w:p><w:r><w:t>第一段</w:t></w:r><w:r><w:t xml:space=\"preserve\"> 续写</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>第二段</w:t></w:r><w:r><w:br/></w:r><w:r><w:t>换行后</w:t></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>表格单元格</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    )
    _make_zip(folder / "教案.docx", _docx_parts(body))
    att = extract_attachment(folder, "教案.docx")
    assert att.text == "第一段 续写\n第二段\n换行后\n表格单元格"

    _make_zip(folder / "missing.xml.docx", {"word/other.xml": "<x/>"})
    with pytest.raises(AttachmentError, match="缺少正文内容"):
        extract_attachment(folder, "missing.xml.docx")

    (folder / "broken.docx").write_bytes(b"not a zip")
    with pytest.raises(AttachmentError, match="损坏|格式不正确"):
        extract_attachment(folder, "broken.docx")

    _make_zip(folder / "badxml.docx", {"word/document.xml": "<w:document><unclosed>"})
    with pytest.raises(AttachmentError, match="XML"):
        extract_attachment(folder, "badxml.docx")


def test_extract_pptx_slides_numeric_order(tmp_path):
    folder = tmp_path / "ws"
    folder.mkdir()
    slides = {
        10: "<a:p><a:r><a:t>第十页</a:t></a:r></a:p>",
        2: "<a:p><a:r><a:t>第二页上</a:t></a:r><a:r><a:t>半句</a:t></a:r></a:p><a:p><a:r><a:t>第二页下</a:t></a:r></a:p>",
        1: "<a:p><a:r><a:t>第一页</a:t></a:r><a:br/><a:r><a:t>换行</a:t></a:r></a:p>",
    }
    _make_zip(folder / "课件.pptx", _pptx_parts(slides))
    att = extract_attachment(folder, "课件.pptx")
    assert att.text == "第一页\n换行\n第二页上半句\n第二页下\n第十页"

    _make_zip(folder / "noslides.pptx", {"ppt/presentation.xml": "<x/>"})
    with pytest.raises(AttachmentError, match="未找到幻灯片"):
        extract_attachment(folder, "noslides.pptx")


def test_extract_xlsx_shared_strings_inline_and_types(tmp_path):
    folder = tmp_path / "ws"
    folder.mkdir()
    shared = (
        "<si><t>普通文本</t></si>"
        "<si><r><t>富文本</t></r><r><t>拼接</t></r></si>"
    )
    sheet1 = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1"><v>42</v></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>行内字符串</t></is></c>'
        '<c r="B2" t="b"><v>1</v></c><c r="C2" t="b"><v>0</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>99</v></c><c r="B3" t="s"><v>oops</v></c><c r="C3"/></row>'
    )
    sheet2 = '<row r="1"><c r="A1" t="inlineStr"><is><t>第二张表</t></is></c></row>'
    _make_zip(folder / "成绩.xlsx", _xlsx_parts(shared, {1: sheet1, 2: sheet2}))
    att = extract_attachment(folder, "成绩.xlsx")
    assert att.text == (
        "普通文本\t富文本拼接\t42\n"
        "行内字符串\tTRUE\tFALSE\n"
        "\t\t\n"
        "第二张表"
    )

    _make_zip(folder / "nosheets.xlsx", {"xl/sharedStrings.xml": "<sst/>"})
    with pytest.raises(AttachmentError, match="未找到工作表"):
        extract_attachment(folder, "nosheets.xlsx")


# ---------------------------------------------------------------------------
# build_context_block
# ---------------------------------------------------------------------------


def _att(name: str, text: str, rel_path: str | None = None) -> Attachment:
    return Attachment(
        name=name,
        rel_path=name if rel_path is None else rel_path,
        text=text,
        truncated=False,
        char_count=len(text),
        size_bytes=len(text.encode("utf-8")),
    )


def test_build_context_block_format_and_limits():
    assert build_context_block([]) == ""
    assert build_context_block([_att("a.txt", "abc")], total_limit=0) == ""

    block = build_context_block([_att("a.txt", "alpha"), _att("b.txt", "beta", "sub/b.txt")])
    assert block == (
        f"{CONTEXT_HEADER}\n"
        "--- 文件 1：a.txt（a.txt）---\nalpha\n"
        "--- 文件 2：b.txt（sub/b.txt）---\nbeta"
    )
    assert not block.endswith("\n")

    # 不安全 rel_path 被净化：绝对路径取文件名，.. 与盘符丢弃
    dirty = _att("c.txt", "gamma", "C:/Users/secret/ws/../c.txt")
    assert "secret" not in build_context_block([dirty])
    assert "--- 文件 1：c.txt（c.txt）---" in build_context_block([dirty])
    dirty2 = _att("d.txt", "delta", "..\\..\\d.txt")
    cleaned = build_context_block([dirty2])
    assert ".." not in cleaned and "--- 文件 1：d.txt（d.txt）---" in cleaned

    # 恰好塞满：不截断
    exact = build_context_block([_att("a.txt", "alpha")], total_limit=len(block.split("\n--- 文件 2")[0]))
    assert exact.endswith("alpha") and TRUNCATED_NOTICE not in exact

    # 总长截断：追加提示，后续附件丢弃
    limited = build_context_block([_att("a.txt", "x" * 200), _att("b.txt", "beta")], total_limit=120)
    assert len(limited) <= 120
    assert limited.startswith(CONTEXT_HEADER)
    assert "--- 文件 1：a.txt（a.txt）---" in limited
    assert limited.endswith(TRUNCATED_NOTICE)
    assert "文件 2" not in limited
    assert "beta" not in limited

    # 总长只够放截断提示
    header_only = build_context_block([_att("a.txt", "x" * 50)], total_limit=len(CONTEXT_HEADER) + len(TRUNCATED_NOTICE) + 2)
    assert len(header_only) <= len(CONTEXT_HEADER) + len(TRUNCATED_NOTICE) + 2
    assert header_only.endswith(TRUNCATED_NOTICE)

    # 比标题还短：返回标题前缀
    tiny = build_context_block([_att("a.txt", "x")], total_limit=5)
    assert tiny == CONTEXT_HEADER[:5]
    assert build_context_block([_att("a.txt", "x")], total_limit="bad")  # 非法值回退 16000

    # 非 Attachment 项跳过；换行名被压成一行
    mixed = build_context_block([_att("bad\nname.txt", "body"), "not-attachment"])
    assert "--- 文件 1：bad name.txt（bad name.txt）---" in mixed
    assert "not-attachment" not in mixed
