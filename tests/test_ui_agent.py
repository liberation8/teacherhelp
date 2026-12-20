"""Agent 主页 UI 集成测试：真实 WorkBuddy 模块 + 127.0.0.1 mock 上游。"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from app.core import workbuddy as wb
from app.core.workspaces import WorkspaceStore
from app.ui.agent_widgets import AccountRow, packages_html
from app.ui.main_window import MainWindow
from app.ui.workers import LLMWorker, WorkBuddyChatWorker
from tests.mock_workbuddy import (
    MockWorkBuddyServer,
    billing_payload,
    credit_account,
)

DAY_MS = 86_400_000
ATTACH_BODY = "F=ma 是牛顿第二定律的表达式。"
ATTACH_HEADER = "【工作区附件资料（仅供本次提问参考，非用户正文）】"


def _now_ms() -> int:
    import time

    return int(time.time() * 1000)


def _seed_account(
    root: Path,
    *,
    account_id: str = "acct-ui-main",
    nickname: str = "测试同学",
    access: str = "ui-access-token-1",
    refresh: str = "ui-refresh-token-1",
) -> dict:
    entry = {
        "region": "cn",
        "account_id": account_id,
        "uid": f"uid-{account_id}",
        "nickname": nickname,
        "display_name": "UI Tester",
        "domain": "",
        "source": "copy",
        "auth": {"accessToken": access, "refreshToken": refresh},
    }
    wb.import_accounts_payload(root, {"version": 1, "accounts": [entry]})
    return entry


def _configure(
    manager,
    paths,
    *,
    provider: str = "workbuddy",
    llm_base_url: str = "",
) -> None:
    cfg = manager.config
    cfg.llm.base_url = str(llm_base_url or "http://127.0.0.1:9/v1")
    cfg.llm.model = "mock-model"
    cfg.llm.temperature = 0.2
    cfg.llm.max_tokens = 128
    cfg.llm.first_token_timeout = 8.0
    cfg.llm.total_timeout = 40.0
    cfg.llm.max_history_messages = 12
    cfg.search.provider = "none"
    cfg.search.base_url = ""
    cfg.search.timeout = 1.0
    cfg.search.max_results = 3
    cfg.asr.mode = "disabled"
    cfg.asr.offline_model_path = str(Path(paths.root).parent / "no-such-model")
    cfg.workbuddy.provider = provider
    cfg.workbuddy.vault_dir = str(Path(paths.root) / "no-such-vault")
    cfg.workbuddy.region = "cn"
    cfg.workbuddy.account_id = ""
    cfg.workbuddy.model = ""
    cfg.workbuddy.reasoning_effort = ""
    cfg.workbuddy.credits_refresh_minutes = 5
    cfg.workbuddy.catalog_refresh_hours = 6.0
    manager.save(cfg)
    manager.set_llm_api_key("test-openai-key")
    manager.set_search_api_key("")
    manager.set_asr_online_api_key("")
    manager.save()


def _window_has_live_workers(win) -> bool:
    try:
        return bool(win.home_view.has_live_workers()) or bool(win.about_view.has_live_workers())
    except Exception:
        return False


@contextmanager
def _open_window(qtbot, manager, paths):
    app_dir = Path(paths.root).parent / "appdir"
    app_dir.mkdir(parents=True, exist_ok=True)
    win = MainWindow(manager, paths, app_dir=app_dir)
    qtbot.addWidget(win)
    win.resize(1440, 900)
    win.show()
    qtbot.wait(25)
    try:
        yield win
    finally:
        try:
            if win.is_class_mode():
                win.exit_class_mode()
        except Exception:
            pass
        try:
            win.close()
        except Exception:
            pass
        try:
            qtbot.waitUntil(lambda: not _window_has_live_workers(win), timeout=6000)
        except Exception:
            pass
        for attr in ("home_view", "about_view"):
            view = getattr(win, attr, None)
            if view is not None:
                try:
                    view.shutdown(0.6)
                except Exception:
                    pass


def _wait_home_ready(qtbot, home, timeout: int = 8000) -> None:
    qtbot.waitUntil(
        lambda: bool(home._models)
        and bool(home._credits_by_id)
        and not home._catalog_loading
        and not home._credits_loading
        and not home.has_live_workers(),
        timeout=timeout,
    )


def _wait_answer_and_search(qtbot, home, timeout: int = 8000) -> None:
    qtbot.waitUntil(
        lambda: (not home._request_active) and home._request_state == "ready",
        timeout=timeout,
    )
    qtbot.waitUntil(
        lambda: home._sources_state in ("done", "failed", "idle") and not home.has_live_workers(),
        timeout=timeout,
    )


def _requests(server: MockWorkBuddyServer, path: str) -> list[dict]:
    return [
        item
        for item in server.requests
        if str(item.get("path", "")).split("?", 1)[0] == path
    ]


def _conversation_row(home, cid: str) -> int:
    for index in range(home.conversationList.count()):
        item = home.conversationList.item(index)
        if str(item.data(Qt.ItemDataRole.UserRole) or "") == cid:
            return index
    return -1


def _select_conversation(home, cid: str) -> None:
    row = _conversation_row(home, cid)
    assert row >= 0, f"conversation row not found: {cid}"
    current = home.conversationList.currentItem()
    if current is not None and str(current.data(Qt.ItemDataRole.UserRole) or "") == cid:
        # 已选中时不会触发 currentItemChanged；直接走同一入口验证恢复。
        home._open_conversation(cid)
        return
    home.conversationList.setCurrentRow(row)


@pytest.fixture
def wb_server(monkeypatch):
    server = MockWorkBuddyServer()
    monkeypatch.setattr(wb, "CN_CHAT_BASE", server.url)
    monkeypatch.setattr(wb, "CN_BILLING_BASE", server.url)
    monkeypatch.setattr(wb, "GLOBAL_BASE", server.url)
    try:
        yield server
    finally:
        server.stop()


def test_workbuddy_home_catalog_credits_popover_and_refresh(qtbot, manager, paths, wb_server):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)

        assert home._wb_provider() == "workbuddy"
        assert home.modelCombo.isEnabled()
        assert home.modelCombo.count() == 2
        assert home.modelCombo.itemData(0) == "auto"
        assert home.modelCombo.itemText(0) == "Auto · x0.00 · 免费"
        assert "GLM 4.5 · x1.50" in home.modelCombo.itemText(1)
        assert "免费" not in home.modelCombo.itemText(1)
        assert home.modelCombo.currentIndex() == 0
        assert home.modelCombo.currentData() == "auto"
        assert home.modelInfoLabel.text() == "倍率 x0.00 · 免费"
        assert home.creditsCapsuleButton.isVisible()
        assert home.creditsCapsuleButton.text() == "WB CN · 100"

        home.creditsCapsuleButton.click()
        qtbot.waitUntil(
            lambda: home._credits_popover is not None and home._credits_popover.isVisible(),
            timeout=3000,
        )
        pop = home._credits_popover
        risk = pop.findChild(QLabel, "creditsRiskLabel")
        assert risk is not None
        assert "非官方接入" in risk.text()
        assert "封禁" in risk.text()
        assert "只读" in risk.text()

        rows = pop.findChildren(AccountRow)
        assert len(rows) == 1
        row = rows[0]
        assert row.property("current") == "true"
        assert row.findChild(QLabel, "accountNameLabel").text() == "测试同学"
        assert row.findChild(QLabel, "accountCurrentBadge").text() == "当前选用"
        assert row.findChild(QLabel, "accountBalanceLabel").text() == "100"
        packages = pop.packagesLabel.text()
        assert "月度积分" in packages
        assert "100 / 1,000" in packages
        assert "月度" in packages
        assert pop.refreshedLabel.text().startswith("最近刷新 ")
        assert pop.refreshedLabel.text() != "最近刷新 —"

        now = _now_ms()
        wb_server.billing_actions = [
            {
                "kind": "json",
                "payload": billing_payload(
                    [
                        credit_account(
                            "短期包",
                            300,
                            expire_ms=now + DAY_MS,
                            size=500,
                        ),
                        credit_account(
                            "月度积分",
                            500,
                            capacity_type=4,
                            cycle_end_ms=now + 2 * DAY_MS,
                            size=2000,
                            precise=True,
                        ),
                    ]
                ),
            }
        ]
        aid = "acct-ui-main"
        before = len(_requests(wb_server, wb.BILLING_PATH))
        pop.refreshButton.click()
        qtbot.waitUntil(
            lambda: len(_requests(wb_server, wb.BILLING_PATH)) > before,
            timeout=5000,
        )
        qtbot.waitUntil(
            lambda: (
                aid in home._credits_by_id
                and abs(float(getattr(home._credits_by_id[aid], "total", -1)) - 800.0) < 1e-6
                and not home._credits_loading
            ),
            timeout=6000,
        )
        qtbot.waitUntil(
            lambda: "即将到期" in pop.packagesLabel.text()
            and "即将重置" in pop.packagesLabel.text(),
            timeout=3000,
        )
        assert home.creditsCapsuleButton.text() == "WB CN · 800"
        refreshed = pop.packagesLabel.text()
        assert "即将到期：300 积分" in refreshed
        assert "即将重置：500 积分" in refreshed
        assert "500 / 2,000" in refreshed
        entry = home._credits_by_id[aid]
        assert entry.expiring_soon is True
        assert entry.resetting_soon is True
        assert entry.expiring_amount == 300.0
        assert entry.resetting_amount == 500.0


def test_workbuddy_stream_sources_persist_switch_and_reopen(qtbot, manager, paths, wb_server, tmp_path):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")
    folder = tmp_path / "geometry"
    folder.mkdir()
    store = WorkspaceStore(paths.root)
    ws = store.create_workspace("几何课", str(folder))
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "chunks": ["勾股定理", "：a²+b²=c²。"],
            "finish_reason": "stop",
            "chunk_delay": 0.4,
        },
        {
            "kind": "sse",
            "chunks": ["第二个回答。"],
            "finish_reason": "stop",
        },
    ]

    first_cid = ""
    second_cid = ""
    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        assert home._workspace_id == ws.id
        assert home._workspace is not None and home._workspace.name == "几何课"
        assert home.headerWorkspaceLabel.text() == "几何课"

        home.questionEdit.setPlainText("什么是勾股定理？")
        home.sendButton.click()
        assert isinstance(home._llm_worker, WorkBuddyChatWorker)

        qtbot.waitUntil(lambda: home._current_text == "勾股定理", timeout=5000)
        assert home._request_active is True
        assert home._request_state in ("thinking", "generating")
        qtbot.waitUntil(
            lambda: "正在思考" not in home.answerBrowser.toPlainText()
            and "正在生成" not in home.answerBrowser.toPlainText(),
            timeout=2000,
        )
        assert "a²+b²=c²" not in home._current_text
        assert home._request_active is True

        _wait_answer_and_search(qtbot, home)
        assert home._current_text == "勾股定理：a²+b²=c²。"
        ui_text = home.answerBrowser.toPlainText()
        assert "勾股定理：a²+b²=c²。" in ui_text
        assert "参考资料" in ui_text
        assert "来源：百度百科" in ui_text
        assert "未核实" in ui_text
        assert "未配置联网搜索" in ui_text
        assert home.sourcesBrowser.isHidden()
        assert "来源：百度百科" in home.sourcesBrowser.toPlainText()
        assert home.sourcesStatusLabel.text() == "1 条"
        assert home._sources_state == "done"
        assert home._sources and home._sources[0].source_name == "百度百科"
        assert home._sources[0].verified is False
        assert home._sources[0].is_search_entry is True

        chats = _requests(wb_server, wb.CHAT_PATH)
        assert len(chats) == 1
        body = chats[0]["body"]
        assert body["model"] == "auto"
        assert body["stream"] is True
        assert chats[0]["headers"].get("authorization") == "Bearer ui-access-token-1"
        assert body["messages"][-1] == {"role": "user", "content": "什么是勾股定理？"}

        store = WorkspaceStore(paths.root)
        convs = store.list_conversations(ws.id)
        assert len(convs) == 1
        first_cid = convs[0].id
        conv = store.load_conversation(ws.id, first_cid)
        assert conv is not None
        assert [m["role"] for m in conv.messages] == ["user", "assistant"]
        assert conv.messages[0]["content"] == "什么是勾股定理？"
        assert conv.messages[1]["content"] == "勾股定理：a²+b²=c²。"
        assert conv.messages[1]["sources"][0]["source_name"] == "百度百科"
        assert conv.messages[1]["sources"][0]["verified"] is False
        assert conv.messages[1]["sources"][0]["is_search_entry"] is True

        home.newChatButton.click()
        qtbot.waitUntil(lambda: home._display == [] and home._conversation is None, timeout=3000)
        home.questionEdit.setPlainText("第二个问题")
        home.sendButton.click()
        assert isinstance(home._llm_worker, WorkBuddyChatWorker)
        _wait_answer_and_search(qtbot, home)
        assert "第二个回答。" in home.answerBrowser.toPlainText()

        convs = store.list_conversations(ws.id)
        assert len(convs) == 2
        second_cid = next(c.id for c in convs if c.id != first_cid)
        chats = _requests(wb_server, wb.CHAT_PATH)
        assert len(chats) == 2
        assert chats[1]["body"]["model"] == "auto"
        assert chats[1]["body"]["messages"][-1] == {"role": "user", "content": "第二个问题"}

        _select_conversation(home, first_cid)
        qtbot.waitUntil(
            lambda: home._conversation is not None
            and home._conversation.id == first_cid
            and "勾股定理：a²+b²=c²。" in home.answerBrowser.toPlainText(),
            timeout=4000,
        )
        restored = home.answerBrowser.toPlainText()
        assert "什么是勾股定理？" in restored
        assert "第二个回答。" not in restored
        assert "来源：百度百科" in restored and "未核实" in restored
        assert home._sources and home._sources[0].is_search_entry is True

        _select_conversation(home, second_cid)
        qtbot.waitUntil(
            lambda: home._conversation is not None
            and home._conversation.id == second_cid
            and "第二个回答。" in home.answerBrowser.toPlainText(),
            timeout=4000,
        )
        assert "勾股定理：a²+b²=c²。" not in home.answerBrowser.toPlainText()

    with _open_window(qtbot, manager, paths) as win2:
        home2 = win2.home_view
        _wait_home_ready(qtbot, home2)
        qtbot.waitUntil(
            lambda: home2._workspace_id == ws.id
            and home2._conversation is not None
            and home2._conversation.id == second_cid
            and "第二个回答。" in home2.answerBrowser.toPlainText(),
            timeout=5000,
        )
        assert home2.conversationList.count() == 2
        assert home2.headerWorkspaceLabel.text() == "几何课"
        _select_conversation(home2, first_cid)
        qtbot.waitUntil(
            lambda: home2._conversation is not None
            and home2._conversation.id == first_cid
            and "勾股定理：a²+b²=c²。" in home2.answerBrowser.toPlainText(),
            timeout=4000,
        )
        text2 = home2.answerBrowser.toPlainText()
        assert "什么是勾股定理？" in text2
        assert "来源：百度百科" in text2
        assert "第二个回答。" not in text2


def test_workbuddy_workspace_attachment_context_and_history(qtbot, manager, paths, wb_server, tmp_path):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")
    folder = tmp_path / "physics"
    folder.mkdir()
    (folder / "notes.txt").write_text(ATTACH_BODY, encoding="utf-8")
    (folder / "slides.pdf").write_bytes(b"%PDF-1.4\n%fake\n")
    store = WorkspaceStore(paths.root)
    ws = store.create_workspace("物理课", str(folder))
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "chunks": ["已根据附件", "完成复习。"],
            "finish_reason": "stop",
        }
    ]

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        qtbot.waitUntil(
            lambda: home._workspace_id == ws.id and home.filesList.count() == 2,
            timeout=4000,
        )
        txt_item = None
        pdf_item = None
        for index in range(home.filesList.count()):
            item = home.filesList.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == "notes.txt":
                txt_item = item
            elif str(item.data(Qt.ItemDataRole.UserRole) or "") == "slides.pdf":
                pdf_item = item
        assert txt_item is not None and pdf_item is not None
        assert bool(txt_item.flags() & Qt.ItemFlag.ItemIsEnabled)
        assert bool(txt_item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        assert bool(pdf_item.flags() & Qt.ItemFlag.ItemIsEnabled) is False
        assert home.filesHintLabel.isVisible()
        assert "只读" in home.filesHintLabel.text()

        pdf_item.setCheckState(Qt.CheckState.Checked)
        assert home._attachment_paths == []
        assert home.attachNoticeLabel.isVisible()
        assert "slides.pdf" in home.attachNoticeLabel.text()
        assert "无法附加" in home.attachNoticeLabel.text()
        assert pdf_item.checkState() == Qt.CheckState.Unchecked

        txt_item.setCheckState(Qt.CheckState.Checked)
        assert home._attachment_paths == ["notes.txt"]
        chips = home.findChildren(QLabel, "attachmentChipLabel")
        assert any(label.text() == "notes.txt" for label in chips)
        assert "已选 1/4" in home.attachHintLabel.text()
        assert home.attachNoticeLabel.isHidden()

        question = "请解释牛顿第二定律"
        home.questionEdit.setPlainText(question)
        home.sendButton.click()
        assert isinstance(home._llm_worker, WorkBuddyChatWorker)
        _wait_answer_and_search(qtbot, home)

        chats = _requests(wb_server, wb.CHAT_PATH)
        assert len(chats) == 1
        messages = chats[0]["body"]["messages"]
        assert len(messages) >= 2
        last = messages[-1]
        assert last["role"] == "user"
        content = last["content"]
        assert content.startswith(question + "\n\n")
        assert ATTACH_HEADER in content
        assert "--- 文件 1：notes.txt（notes.txt）---" in content
        assert ATTACH_BODY in content
        assert "slides.pdf" not in content
        for other in messages[:-1]:
            assert ATTACH_BODY not in str(other.get("content", ""))

        ui_text = home.answerBrowser.toPlainText()
        assert "已根据附件完成复习。" in ui_text
        assert question in ui_text
        assert "附件：notes.txt" in ui_text
        assert ATTACH_BODY not in ui_text
        assert ATTACH_HEADER not in ui_text
        assert home._display[0]["role"] == "user"
        assert home._display[0]["text"] == question
        assert home._display[0]["attachments"] == ["notes.txt"]
        assert ATTACH_BODY in home._display[0]["api_content"]
        assert ATTACH_HEADER in home._display[0]["api_content"]
        assert home._display[1]["text"] == "已根据附件完成复习。"

        saved = WorkspaceStore(paths.root)
        convs = saved.list_conversations(ws.id)
        assert len(convs) == 1
        conv = saved.load_conversation(ws.id, convs[0].id)
        assert conv is not None
        assert [m["role"] for m in conv.messages] == ["user", "assistant"]
        user_msg = conv.messages[0]
        assert user_msg["content"] == question
        assert user_msg["attachments"] == ["notes.txt"]
        assert ATTACH_BODY in user_msg["api_content"]
        assert ATTACH_HEADER in user_msg["api_content"]
        assert "attachments" not in conv.messages[1]
        assert conv.messages[1]["content"] == "已根据附件完成复习。"


def test_openai_fallback_uses_llm_worker_and_never_calls_workbuddy(
    qtbot, manager, paths, wb_server, mock_servers
):
    srv = mock_servers("normal")
    srv.chunks = ["回退回答"]
    srv.chunk_delay = 0.0
    _seed_account(paths.root)
    _configure(manager, paths, provider="openai", llm_base_url=srv.url)

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        qtbot.waitUntil(lambda: not home.has_live_workers(), timeout=5000)
        assert home._wb_provider() == "openai"
        assert home.workbuddyFallbackBadge.isVisible()
        assert "OpenAI 兼容回退模式" in home.workbuddyFallbackBadge.text()
        assert home.modelCombo.isEnabled() is False
        assert home.modelCombo.count() == 1
        assert home.modelCombo.itemData(0) == "openai"
        assert home.modelCombo.itemText(0) == "OpenAI 兼容：mock-model（回退）"
        assert home.modelInfoLabel.text() == "回退模式"
        assert home.creditsCapsuleButton.isHidden()
        assert home.refreshModelsButton.isHidden()
        assert home.riskBanner.isHidden()
        assert home._catalog_loading is False
        assert home._credits_loading is False
        assert home._models == []
        assert home._credits_by_id == {}
        assert wb_server.requests == []

        home.questionEdit.setPlainText("回退问题")
        home.sendButton.click()
        assert isinstance(home._llm_worker, LLMWorker)
        assert not isinstance(home._llm_worker, WorkBuddyChatWorker)
        qtbot.waitUntil(
            lambda: not home._request_active and home._request_state == "ready",
            timeout=6000,
        )
        qtbot.waitUntil(
            lambda: home._sources_state in ("done", "failed", "idle") and not home.has_live_workers(),
            timeout=6000,
        )
        assert "回退回答" in home.answerBrowser.toPlainText()
        assert srv.chat_request_count == 1
        assert wb_server.requests == []


def test_without_workspace_chat_works_but_is_not_persisted(qtbot, manager, paths, wb_server):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "chunks": ["无工作区回答", "完成。"],
            "finish_reason": "stop",
        }
    ]

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        assert home._workspace is None
        assert home._workspace_id == ""
        assert home.workspaceList.count() == 0
        assert home.filesList.count() == 0
        assert home.headerWorkspaceLabel.text() == "未选择工作区"
        assert home.filesHintLabel.text() == "新建或选择工作区后，可在此勾选文件附加到提问。"

        home.questionEdit.setPlainText("没有工作区的问题")
        home.sendButton.click()
        assert isinstance(home._llm_worker, WorkBuddyChatWorker)
        _wait_answer_and_search(qtbot, home)

        ui_text = home.answerBrowser.toPlainText()
        assert "无工作区回答完成。" in ui_text
        assert "没有工作区的问题" in ui_text
        assert [entry["role"] for entry in home._display] == ["user", "assistant"]
        assert home._conversation is None

        chats = _requests(wb_server, wb.CHAT_PATH)
        assert len(chats) == 1
        assert chats[0]["body"]["messages"][-1] == {
            "role": "user",
            "content": "没有工作区的问题",
        }

        store = WorkspaceStore(paths.root)
        assert store.list_workspaces() == []
        assert not (Path(paths.root) / "conversations").exists()

        home.newChatButton.click()
        qtbot.waitUntil(lambda: home._display == [], timeout=3000)
        assert home._workspace is None


def test_packages_html_warning_amounts_and_no_warning_cases():
    now = _now_ms()
    credits = wb.WorkBuddyCredits(
        region="cn",
        account_id="acct-amount",
        total=800.0,
        packages=[
            wb.WorkBuddyCreditPackage(
                name="短期包",
                remain=300.0,
                size=500.0,
                expires_at_ms=now + DAY_MS,
            ),
            wb.WorkBuddyCreditPackage(
                name="月度积分",
                remain=500.0,
                size=2000.0,
                monthly=True,
                refresh_at_ms=now + 2 * DAY_MS + 1000,
            ),
        ],
        expiring_soon=True,
        nearest_expiry_ms=now + DAY_MS,
        resetting_soon=True,
        nearest_reset_ms=now + 2 * DAY_MS + 1000,
        fetched_at_ms=now,
        expiring_amount=300.0,
        resetting_amount=500.0,
    )
    html = packages_html(credits)
    assert "即将到期：300 积分" in html
    assert "即将重置：500 积分" in html
    assert "短期包" in html and "300 / 500" in html
    assert "月度积分" in html and "500 / 2,000" in html

    zero = wb.WorkBuddyCredits(
        region="cn",
        account_id="acct-zero",
        total=0.0,
        packages=[],
        expiring_soon=True,
        resetting_soon=True,
        expiring_amount=0.0,
        resetting_amount=0.0,
    )
    zero_html = packages_html(zero)
    assert "即将到期" not in zero_html
    assert "即将重置" not in zero_html

    bool_only = SimpleNamespace(expiring_soon=True, resetting_soon=True, packages=[])
    bool_html = packages_html(bool_only)
    assert "即将到期" not in bool_html
    assert "即将重置" not in bool_html


class _FakeLifecycleWorker:
    """记录 cancel/join 调用的假 worker（用于上下文切换与关闭生命周期回归）。"""

    def __init__(self, *, alive: bool = True, cancelled: bool = False) -> None:
        self._alive = alive
        self._cancelled = cancelled
        self.cancel_calls = 0
        self.join_timeouts: list = []

    def cancel(self) -> None:
        self.cancel_calls += 1
        self._cancelled = True

    def is_alive(self) -> bool:
        return self._alive

    def is_cancelled(self) -> bool:
        return self._cancelled

    def join(self, timeout=None) -> None:
        self.join_timeouts.append(timeout)
        self._alive = False


def test_reload_preserves_attachment_api_content_and_assistant_note(
    qtbot, manager, paths, wb_server, tmp_path
):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")
    folder = tmp_path / "reload_physics"
    folder.mkdir()
    (folder / "notes.txt").write_text(ATTACH_BODY, encoding="utf-8")
    store = WorkspaceStore(paths.root)
    ws = store.create_workspace("恢复物理课", str(folder))
    marker = "TXTMARKER_RELOAD_KEEP_CTX_9f3a"
    question = "旧问题：牛顿第二定律是什么？"
    old_api = (
        f"{question}\n\n{ATTACH_HEADER}\n"
        f"--- 文件 1：notes.txt（notes.txt）---\n{ATTACH_BODY}\n{marker}"
    )
    conv = store.new_conversation(ws.id, title="旧附件会话")
    conv.messages = [
        {
            "role": "user",
            "content": question,
            "api_content": old_api,
            "attachments": ["notes.txt"],
        },
        {
            "role": "assistant",
            "content": "旧回答：F=ma。",
            "sources": [
                {
                    "title": "百度百科：牛顿第二定律（搜索入口）",
                    "url": "https://baike.baidu.com/item/牛顿第二定律",
                    "source_name": "百度百科",
                    "snippet": "搜索入口，未核实条目",
                    "verified": False,
                    "is_search_entry": True,
                }
            ],
            "source_notice": "联网搜索不可用或没有结果，以下为搜索入口，未核实条目。",
            "usage_credit": 1.5,
            "model": "auto",
            "status": "timeout",
            "note": "已超时，以上为部分回答",
        },
        {"role": "user", "content": "第二个旧问题", "attachments": []},
        {
            "role": "assistant",
            "content": "",
            "sources": [],
            "source_notice": "",
            "status": "error",
            "note": "请求失败：测试网络原因",
        },
    ]
    store.save_conversation(conv)
    cid = conv.id
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "chunks": ["追问回答：", "继续保持上下文。"],
            "finish_reason": "stop",
        }
    ]

    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        qtbot.waitUntil(lambda: home._workspace_id == ws.id, timeout=4000)
        _select_conversation(home, cid)
        qtbot.waitUntil(
            lambda: home._conversation is not None
            and home._conversation.id == cid
            and "旧回答：F=ma。" in home.answerBrowser.toPlainText(),
            timeout=4000,
        )

        assert home._display[0]["text"] == question
        assert home._display[0]["attachments"] == ["notes.txt"]
        assert home._display[0]["api_content"] == old_api
        assert home._history[0] == {"role": "user", "content": old_api}
        assert home._display[1]["note"] == "已超时，以上为部分回答"
        assert home._display[3]["note"] == "请求失败：测试网络原因"
        ui = home.answerBrowser.toPlainText()
        assert question in ui
        assert "附件：notes.txt" in ui
        assert "已超时，以上为部分回答" in ui
        assert "请求失败：测试网络原因" in ui
        assert "（暂无回答内容）" in ui
        assert "来源：百度百科" in ui and "未核实" in ui
        assert marker not in ui and ATTACH_HEADER not in ui

        home.questionEdit.setPlainText("追问：继续解释")
        home.sendButton.click()
        assert isinstance(home._llm_worker, WorkBuddyChatWorker)
        _wait_answer_and_search(qtbot, home)

        chats = _requests(wb_server, wb.CHAT_PATH)
        assert len(chats) == 1
        sent = chats[0]["body"]["messages"]
        old_users = [
            m
            for m in sent
            if m.get("role") == "user"
            and str(m.get("content", "")).startswith("旧问题：牛顿第二定律")
        ]
        assert len(old_users) == 1
        assert old_users[0]["content"] == old_api
        assert marker in old_users[0]["content"]
        assert any(m.get("role") == "assistant" and m.get("content") == "旧回答：F=ma。" for m in sent)
        assert sent[-1] == {"role": "user", "content": "追问：继续解释"}

        saved = WorkspaceStore(paths.root).load_conversation(ws.id, cid)
        assert saved is not None
        assert [m["role"] for m in saved.messages] == [
            "user",
            "assistant",
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert saved.messages[0]["content"] == question
        assert saved.messages[0]["api_content"] == old_api
        assert saved.messages[0]["attachments"] == ["notes.txt"]
        assert saved.messages[1]["note"] == "已超时，以上为部分回答"
        assert saved.messages[1]["status"] == "timeout"
        assert saved.messages[1]["sources"][0]["source_name"] == "百度百科"
        assert saved.messages[2]["content"] == "第二个旧问题"
        assert saved.messages[3]["content"] == ""
        assert saved.messages[3]["note"] == "请求失败：测试网络原因"
        assert saved.messages[4]["content"] == "追问：继续解释"
        assert "追问回答：继续保持上下文。" in saved.messages[5]["content"]

        # 重新选中同一会话（从 store 重新加载）后再次保存，附件上下文与 note 仍不丢失。
        _select_conversation(home, cid)
        qtbot.waitUntil(
            lambda: home._conversation is not None
            and home._conversation.id == cid
            and "追问回答：继续保持上下文。" in home.answerBrowser.toPlainText(),
            timeout=4000,
        )
        assert home._display[0]["api_content"] == old_api
        assert home._display[1]["note"] == "已超时，以上为部分回答"
        assert home._display[3]["note"] == "请求失败：测试网络原因"
        reloaded_ui = home.answerBrowser.toPlainText()
        assert "已超时，以上为部分回答" in reloaded_ui
        assert "请求失败：测试网络原因" in reloaded_ui
        assert "（暂无回答内容）" in reloaded_ui
        home._save_conversation()
        again = WorkspaceStore(paths.root).load_conversation(ws.id, cid)
        assert again is not None
        assert again.messages[0]["api_content"] == old_api
        assert "api_content" not in again.messages[2]
        assert again.messages[1]["note"] == "已超时，以上为部分回答"
        assert again.messages[3]["note"] == "请求失败：测试网络原因"

    with _open_window(qtbot, manager, paths) as win2:
        home2 = win2.home_view
        _wait_home_ready(qtbot, home2)
        qtbot.waitUntil(
            lambda: home2._conversation is not None
            and home2._conversation.id == cid
            and "追问回答：继续保持上下文。" in home2.answerBrowser.toPlainText(),
            timeout=5000,
        )
        text2 = home2.answerBrowser.toPlainText()
        assert "旧回答：F=ma。" in text2
        assert "附件：notes.txt" in text2
        assert "已超时，以上为部分回答" in text2
        assert "请求失败：测试网络原因" in text2
        assert "（暂无回答内容）" in text2
        assert marker not in text2 and ATTACH_HEADER not in text2


def test_context_change_and_shutdown_cancel_orphaned_workers(
    qtbot, manager, paths, wb_server
):
    _seed_account(paths.root)
    _configure(manager, paths, provider="workbuddy")
    with _open_window(qtbot, manager, paths) as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)

        search = _FakeLifecycleWorker()
        catalog = _FakeLifecycleWorker()
        credits = _FakeLifecycleWorker()
        home._search_worker = search
        home._catalog_worker = catalog
        home._credits_worker = credits
        conv_gen = home._conversation_generation
        home._stop_active_for_context_change()
        assert search.cancel_calls == 1
        assert catalog.cancel_calls == 1
        assert credits.cancel_calls == 1
        assert home._search_worker is None
        assert home._catalog_worker is None
        assert home._credits_worker is None
        assert home._conversation_generation == conv_gen + 1
        assert home._request_active is False
        assert home.state == "ready"

        orphan = _FakeLifecycleWorker(alive=True)
        attribute_worker = _FakeLifecycleWorker(alive=True)
        already = _FakeLifecycleWorker(alive=True, cancelled=True)
        dead = _FakeLifecycleWorker(alive=False)
        try:
            home._workers.update({orphan, attribute_worker, already, dead})
            home._credits_worker = attribute_worker
            home.shutdown(0.5)

            assert orphan.cancel_calls == 1
            assert orphan.join_timeouts
            assert 0.0 < orphan.join_timeouts[0] <= 0.5
            assert attribute_worker.cancel_calls == 1
            assert already.cancel_calls == 0
            assert dead.cancel_calls == 0
            assert not orphan.is_alive()
            assert not attribute_worker.is_alive()
            assert not already.is_alive()
            assert not dead.is_alive()
            assert not home.has_live_workers()
            for timer in (
                home._tick_timer,
                home._render_timer,
                home._copy_timer,
                home._stop_fallback_timer,
                home._credits_timer,
            ):
                assert not timer.isActive()
        finally:
            for fake in (orphan, attribute_worker, already, dead):
                try:
                    home._workers.discard(fake)
                except Exception:
                    pass
            home._credits_worker = None
