"""WorkBuddy 联网搜索：设置页、SearchWorker、HomeView 端到端与关于页测试。

所有网络访问只发往本机 127.0.0.1 mock；WorkBuddy store/vault 均位于 pytest 临时目录。
"""

from __future__ import annotations

import copy
import importlib
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from app import __version__
from app.core import workbuddy as wb
from app.core.config import ConfigManager
from app.core.search import SearchOutcome, SourceItem
from app.core.workspaces import WorkspaceStore
from tests.mock_workbuddy import MockWorkBuddyServer

home_view_module = importlib.import_module("app.ui.home_view")
main_window_module = importlib.import_module("app.ui.main_window")
settings_view_module = importlib.import_module("app.ui.settings_view")
about_view_module = importlib.import_module("app.ui.about_view")
workers_module = importlib.import_module("app.ui.workers")
search_module = importlib.import_module("app.core.search")

MainWindow = main_window_module.MainWindow
SettingsView = settings_view_module.SettingsView
AboutView = about_view_module.AboutView
SearchWorker = workers_module.SearchWorker

SEARCH_PATH = "/agenttool/v1/search"
REFRESH_PATH = "/v2/plugin/auth/token/refresh"
SEARCH_TOKEN = "ui-search-access-token-1"
SEARCH_TITLE = "勾股定理 WorkBuddy 搜索结果"
SEARCH_URL = "https://example.com/workbuddy-pythagoras"
SEARCH_SNIPPET = "WorkBuddy 检索到：直角三角形两直角边平方和等于斜边平方。"
BAIKE_NOTICE = "未找到百度百科条目，附百度百科搜索入口（未核实）。"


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


def _seed_account(root: Path) -> None:
    entry = {
        "region": "cn",
        "account_id": "acct-ui-search",
        "uid": "uid-acct-ui-search",
        "nickname": "搜索测试同学",
        "display_name": "Search Tester",
        "domain": "",
        "source": "copy",
        "auth": {"accessToken": SEARCH_TOKEN, "refreshToken": "ui-search-refresh-1"},
    }
    wb.import_accounts_payload(root, {"version": 1, "accounts": [entry]})


def _configure_search(
    manager,
    paths,
    *,
    wb_provider: str = "workbuddy",
    llm_base_url: str = "http://127.0.0.1:9/v1",
    vault_dir: Path,
) -> None:
    cfg = manager.config
    cfg.llm.base_url = llm_base_url
    cfg.llm.model = "mock-model"
    cfg.llm.temperature = 0.2
    cfg.llm.max_tokens = 64
    cfg.llm.first_token_timeout = 8.0
    cfg.llm.total_timeout = 30.0
    cfg.llm.max_history_messages = 12
    cfg.search.provider = "workbuddy"
    cfg.search.base_url = ""
    cfg.search.timeout = 2.0
    cfg.search.max_results = 3
    cfg.asr.mode = "disabled"
    cfg.asr.offline_model_path = str(Path(paths.root).parent / "no-such-model")
    cfg.workbuddy.provider = wb_provider
    cfg.workbuddy.vault_dir = str(vault_dir)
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
def _open_window(qtbot, manager, paths, app_dir):
    app_dir = Path(app_dir)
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
    if home._wb_provider() == "openai":
        qtbot.waitUntil(lambda: not home.has_live_workers(), timeout=timeout)
        return
    qtbot.waitUntil(
        lambda: bool(home._models)
        and bool(home._credits_by_id)
        and not home._catalog_loading
        and not home._credits_loading
        and not home.has_live_workers(),
        timeout=timeout,
    )


def _send_and_wait(qtbot, home, question: str, timeout: int = 12000) -> None:
    home.questionEdit.setPlainText(question)
    home.sendButton.click()
    qtbot.waitUntil(
        lambda: (not home._request_active) and home._request_state == "ready",
        timeout=timeout,
    )
    qtbot.waitUntil(
        lambda: home._sources_state in ("done", "failed", "idle") and not home.has_live_workers(),
        timeout=timeout,
    )


def _install_recording_search_worker(monkeypatch) -> list:
    outcomes: list = []
    real_worker = home_view_module.SearchWorker

    class RecordingSearchWorker(real_worker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.outcome_ready.connect(lambda gen, outcome: outcomes.append(outcome))

    monkeypatch.setattr(home_view_module, "SearchWorker", RecordingSearchWorker)
    return outcomes


def _requests(server: MockWorkBuddyServer, path: str) -> list[dict]:
    return [
        item
        for item in server.requests
        if str(item.get("path", "")).split("?", 1)[0] == path
    ]


# ---------------------------------------------------------------------------
# 设置页
# ---------------------------------------------------------------------------


def test_settings_search_provider_options_and_widget_visibility(qtbot, manager, paths, tmp_path):
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    cfg = manager.config
    cfg.search.provider = "none"
    cfg.search.base_url = ""
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.model = "mock-model"
    cfg.workbuddy.vault_dir = str(empty_vault)
    manager.save(cfg)

    app_dir = tmp_path / "appdir"
    app_dir.mkdir()
    view = SettingsView(manager, paths, app_dir=app_dir)
    qtbot.addWidget(view)
    view.resize(1200, 800)
    view.show()
    qtbot.wait(20)
    try:
        combo = view.searchProviderCombo
        assert combo.count() == 6
        assert [combo.itemData(i) for i in range(combo.count())] == [
            "none",
            "workbuddy",
            "tavily",
            "bocha",
            "searxng",
            "wikipedia",
        ]
        assert [combo.itemText(i) for i in range(combo.count())] == [
            "关闭（仅显示未核实搜索入口）",
            "WorkBuddy（复用 WorkBuddy 账号）",
            "Tavily",
            "博查（Bocha）",
            "SearXNG",
            "维基百科",
        ]
        assert view.searchWorkBuddyHintLabel.text() == (
            "使用上方 WorkBuddy 分组的区域与当前账号，无需 API Key；"
            "检索失败或没有可用账号时，将回退未核实的百度百科搜索入口。"
        )

        for provider in ("none", "workbuddy", "tavily", "bocha", "searxng", "wikipedia"):
            combo.setCurrentIndex(combo.findData(provider))
            qtbot.wait(5)
            assert view.searchBaseUrlRow.isHidden() is (provider != "searxng"), provider
            assert view.searchApiKeyEdit.isEnabled() is (provider in ("tavily", "bocha")), provider
            assert view.searchWorkBuddyHintLabel.isHidden() is (provider != "workbuddy"), provider
    finally:
        view.shutdown(0.5)


def test_settings_load_syncs_workbuddy_search_state(qtbot, manager, paths, tmp_path):
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    cfg = manager.config
    cfg.search.provider = "workbuddy"
    cfg.search.base_url = ""
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.model = "mock-model"
    cfg.workbuddy.vault_dir = str(empty_vault)
    manager.save(cfg)

    app_dir = tmp_path / "appdir"
    app_dir.mkdir()
    view = SettingsView(manager, paths, app_dir=app_dir)
    qtbot.addWidget(view)
    view.resize(1200, 800)
    view.show()
    qtbot.wait(20)
    try:
        assert view.searchProviderCombo.currentData() == "workbuddy"
        assert view.searchWorkBuddyHintLabel.isHidden() is False
        assert view.searchBaseUrlRow.isHidden() is True
        assert view.searchApiKeyEdit.isEnabled() is False
        assert view.searchBaseUrlEdit.isEnabled() is True
    finally:
        view.shutdown(0.5)


def test_settings_save_workbuddy_clears_base_url_without_key(
    qtbot, manager, paths, tmp_path
):
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    cfg = manager.config
    cfg.search.provider = "none"
    cfg.search.base_url = "https://legacy-search.example/base"
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.model = "mock-model"
    cfg.workbuddy.provider = "openai"
    cfg.workbuddy.vault_dir = str(empty_vault)
    manager.save(cfg)
    manager.set_search_api_key("")
    manager.save()
    assert manager.get_search_api_key() == ""

    app_dir = tmp_path / "appdir"
    app_dir.mkdir()
    view = SettingsView(manager, paths, app_dir=app_dir)
    qtbot.addWidget(view)
    view.resize(1200, 800)
    view.show()
    qtbot.wait(20)
    try:
        saved = []
        view.configSaved.connect(lambda config: saved.append(config))
        view.searchProviderCombo.setCurrentIndex(view.searchProviderCombo.findData("workbuddy"))
        qtbot.wait(5)
        # 即使隐藏的 Base URL 输入框里残留旧地址，也必须被清空且不要求 Key。
        view.searchBaseUrlEdit.setText("https://legacy-search.example/ignored")
        view.saveButton.click()
        qtbot.wait(30)

        assert view.saveStatusLabel.text().startswith("已保存并生效 · "), view.saveStatusLabel.text()
        assert manager.config.search.provider == "workbuddy"
        assert manager.config.search.base_url == ""
        assert len(saved) == 1
        assert saved[0] is manager.config
        assert manager.get_search_api_key() == ""
        assert "legacy-search.example" not in manager.config_path.read_text(encoding="utf-8")

        reloaded = ConfigManager(paths)
        reloaded.load()
        assert reloaded.config.search.provider == "workbuddy"
        assert reloaded.config.search.base_url == ""
    finally:
        view.shutdown(0.5)


# ---------------------------------------------------------------------------
# SearchWorker
# ---------------------------------------------------------------------------


def test_search_worker_accepts_old_positional_and_new_keyword_signatures(monkeypatch):
    calls = []
    outcome = SearchOutcome(
        sources=[SourceItem("标题", "https://example.com/a", "example.com")],
        used_fallback=False,
        provider="workbuddy",
    )

    def fake_search_sources(cfg, api_key, question, **kwargs):
        calls.append((cfg, api_key, question, kwargs))
        return outcome

    monkeypatch.setattr(search_module, "search_sources", fake_search_sources)

    cfg = SimpleNamespace(provider="workbuddy", max_results=3, timeout=1.0, base_url="")
    old4 = SearchWorker(11, cfg, "key-1", "问题一")
    got = []
    old4.outcome_ready.connect(lambda gen, out: got.append((gen, out)))
    old4._run()
    assert len(calls) == 1
    assert calls[0][1] == "key-1"
    assert calls[0][2] == "问题一"
    assert calls[0][3] == {"workbuddy_config": None, "storage_root": None}
    assert got == [(11, outcome)]

    old5 = SearchWorker(12, cfg, "key-2", "问题二", None)
    old5._run()
    assert len(calls) == 2
    assert calls[1][1] == "key-2"
    assert calls[1][3] == {"workbuddy_config": None, "storage_root": None}

    wb_cfg = SimpleNamespace(vault_dir="C:/temp/vault")
    new_worker = SearchWorker(
        13,
        cfg,
        "key-3",
        "问题三",
        workbuddy_config=wb_cfg,
        storage_root="C:/temp/store",
    )
    new_got = []
    new_worker.outcome_ready.connect(lambda gen, out: new_got.append((gen, out)))
    new_worker._run()
    assert len(calls) == 3
    assert calls[1][2] == "问题二"
    assert calls[2][2] == "问题三"
    assert calls[2][3]["storage_root"] == Path("C:/temp/store")
    assert calls[2][3]["workbuddy_config"].vault_dir == "C:/temp/vault"
    assert new_got == [(13, outcome)]


def test_search_worker_deepcopies_configs_and_converts_storage_root():
    cfg = SimpleNamespace(provider="workbuddy", max_results=3, nested={"value": 1})
    wb_cfg = SimpleNamespace(vault_dir="C:/temp/vault", nested={"value": 2})
    worker = SearchWorker(
        21,
        cfg,
        None,
        "问题",
        workbuddy_config=wb_cfg,
        storage_root="D:/tmp/workbuddy-store",
    )
    assert worker._api_key == ""
    assert worker._config is not cfg
    assert worker._workbuddy_config is not wb_cfg
    assert isinstance(worker._storage_root, Path)
    assert worker._storage_root == Path("D:/tmp/workbuddy-store")

    cfg.max_results = 99
    cfg.nested["value"] = 99
    wb_cfg.vault_dir = "C:/mutated"
    wb_cfg.nested["value"] = 99
    assert worker._config.max_results == 3
    assert worker._config.nested == {"value": 1}
    assert worker._workbuddy_config.vault_dir == "C:/temp/vault"
    assert worker._workbuddy_config.nested == {"value": 2}

    no_root = SearchWorker(22, cfg, "", "问题")
    assert no_root._storage_root is None
    assert no_root._workbuddy_config is None


def test_search_worker_passes_workbuddy_params_and_emits_outcome(monkeypatch):
    seen = {}
    outcome = SearchOutcome(
        sources=[SourceItem(SEARCH_TITLE, SEARCH_URL, "example.com")],
        used_fallback=False,
        notice="",
        provider="workbuddy",
        elapsed_seconds=0.01,
    )

    def fake_search_sources(cfg, api_key, question, **kwargs):
        seen["cfg"] = cfg
        seen["api_key"] = api_key
        seen["question"] = question
        seen["kwargs"] = kwargs
        return outcome

    monkeypatch.setattr(search_module, "search_sources", fake_search_sources)
    cfg = SimpleNamespace(provider="workbuddy", max_results=4, timeout=2.0)
    wb_cfg = {"vault_dir": "C:/temp/empty-vault", "region": "cn"}
    worker = SearchWorker(
        31,
        cfg,
        "",
        "什么是勾股定理",
        workbuddy_config=wb_cfg,
        storage_root="C:/temp/store",
    )
    got = []
    worker.outcome_ready.connect(lambda gen, out: got.append((gen, out)))
    worker._run()

    assert got and got[0][0] == 31 and got[0][1] is outcome
    assert seen["api_key"] == ""
    assert seen["question"] == "什么是勾股定理"
    assert seen["kwargs"]["storage_root"] == Path("C:/temp/store")
    assert isinstance(seen["kwargs"]["workbuddy_config"], dict)
    assert seen["kwargs"]["workbuddy_config"] == wb_cfg
    assert seen["kwargs"]["workbuddy_config"] is not wb_cfg
    assert seen["cfg"] is not cfg and seen["cfg"].provider == "workbuddy"


# ---------------------------------------------------------------------------
# HomeView 端到端（本机 loopback mock）
# ---------------------------------------------------------------------------


def test_home_workbuddy_search_success_renders_verified_sources_and_notice(
    qtbot, manager, paths, wb_server, tmp_path, monkeypatch
):
    _seed_account(paths.root)
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    _configure_search(manager, paths, wb_provider="workbuddy", vault_dir=empty_vault)
    folder = tmp_path / "geometry"
    folder.mkdir()
    ws = WorkspaceStore(paths.root).create_workspace("几何课", str(folder))

    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["根据检索结果，", "勾股定理描述直角三角形三边关系。"], "finish_reason": "stop"}
    ]
    wb_server.search_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "results": [
                        {"title": SEARCH_TITLE, "url": SEARCH_URL, "snippet": SEARCH_SNIPPET}
                    ]
                },
            },
        }
    ]
    outcomes = _install_recording_search_worker(monkeypatch)
    question = "请解释勾股定理"

    with _open_window(qtbot, manager, paths, tmp_path / "appdir") as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        qtbot.waitUntil(lambda: home._workspace_id == ws.id, timeout=4000)
        _send_and_wait(qtbot, home, question)

        assert home._sources_state == "done"
        assert len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.provider == "workbuddy"
        assert outcome.used_fallback is False
        assert outcome.notice == BAIKE_NOTICE
        assert len(outcome.sources) == 2

        wb_items = [item for item in outcome.sources if item.url == SEARCH_URL]
        assert len(wb_items) == 1
        assert wb_items[0].title == SEARCH_TITLE
        assert wb_items[0].snippet == SEARCH_SNIPPET
        assert wb_items[0].verified is True
        baike_items = [item for item in outcome.sources if "baike.baidu.com" in item.url]
        assert len(baike_items) == 1
        assert baike_items[0].verified is False
        assert baike_items[0].is_search_entry is True

        assert len(home._sources) == 2
        verified_ui = [item for item in home._sources if item.url == SEARCH_URL]
        assert len(verified_ui) == 1 and verified_ui[0].verified is True
        assert any((not item.verified) and "baike.baidu.com" in item.url for item in home._sources)
        assert home._source_notice == BAIKE_NOTICE

        search_requests = _requests(wb_server, SEARCH_PATH)
        assert len(search_requests) == 1
        request = search_requests[0]
        assert request["method"] == "POST"
        assert request["body"] == {"query": question, "max_results": 3}
        assert request["headers"].get("authorization") == "Bearer " + SEARCH_TOKEN
        assert _requests(wb_server, REFRESH_PATH) == []

        rendered = home.answerBrowser.toPlainText()
        assert "勾股定理描述直角三角形三边关系。" in rendered
        assert SEARCH_TITLE in rendered
        assert SEARCH_SNIPPET in rendered
        assert "未核实" in rendered
        assert BAIKE_NOTICE in rendered
        assert "参考资料" in rendered
        html = home.answerBrowser.toHtml()
        assert SEARCH_URL in html
        assert "未核实" in html
        assert home._display[1]["role"] == "assistant"
        assert any(item.get("verified") is True for item in home._display[1]["sources"])


def test_home_workbuddy_search_without_account_falls_back_to_unverified_baike(
    qtbot, manager, paths, wb_server, mock_server, tmp_path, monkeypatch
):
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    # 模型走旧 OpenAI 兼容回退，搜索仍走 WorkBuddy；临时 store/vault 均无账号。
    _configure_search(
        manager,
        paths,
        wb_provider="openai",
        llm_base_url=mock_server.url,
        vault_dir=empty_vault,
    )
    mock_server.chunks = ["无账号时模型仍能正常回答。"]
    mock_server.chunk_delay = 0.0
    folder = tmp_path / "history"
    folder.mkdir()
    ws = WorkspaceStore(paths.root).create_workspace("历史课", str(folder))
    outcomes = _install_recording_search_worker(monkeypatch)
    question = "请介绍秦始皇"

    with _open_window(qtbot, manager, paths, tmp_path / "appdir") as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        qtbot.waitUntil(lambda: home._workspace_id == ws.id, timeout=4000)
        assert home._wb_provider() == "openai"
        _send_and_wait(qtbot, home, question)

        assert home._sources_state == "done"
        assert len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.provider == "workbuddy"
        assert outcome.used_fallback is True
        assert "未找到可用的 WorkBuddy 账号" in outcome.notice
        assert outcome.sources
        assert all(item.verified is False for item in outcome.sources)
        assert all(item.is_search_entry for item in outcome.sources)
        assert any("baike.baidu.com" in item.url for item in outcome.sources)

        assert all(item.verified is False for item in home._sources)
        assert "未找到可用的 WorkBuddy 账号" in home._source_notice
        assert "未核实条目" in home._source_notice
        assert _requests(wb_server, SEARCH_PATH) == []
        assert _requests(wb_server, REFRESH_PATH) == []

        rendered = home.answerBrowser.toPlainText()
        assert "无账号时模型仍能正常回答。" in rendered
        assert "未找到可用的 WorkBuddy 账号" in rendered
        assert "未核实" in rendered
        assert "参考资料" in rendered
        html = home.answerBrowser.toHtml()
        assert "baike.baidu.com" in html
        assert "未核实" in html


def test_home_workbuddy_search_429_retries_once_then_falls_back(
    qtbot, manager, paths, wb_server, mock_server, tmp_path, monkeypatch
):
    _seed_account(paths.root)
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    _configure_search(
        manager,
        paths,
        wb_provider="openai",
        llm_base_url=mock_server.url,
        vault_dir=empty_vault,
    )
    mock_server.chunks = ["模型回答不受搜索限流影响。"]
    mock_server.chunk_delay = 0.0
    folder = tmp_path / "biology"
    folder.mkdir()
    ws = WorkspaceStore(paths.root).create_workspace("生物课", str(folder))
    wb_server.search_actions = [
        {"kind": "status", "status": 429, "payload": {"code": 429, "message": "mock rate limit"}}
    ]
    outcomes = _install_recording_search_worker(monkeypatch)
    question = "请解释细胞分裂"

    with _open_window(qtbot, manager, paths, tmp_path / "appdir") as win:
        home = win.home_view
        _wait_home_ready(qtbot, home)
        qtbot.waitUntil(lambda: home._workspace_id == ws.id, timeout=4000)
        _send_and_wait(qtbot, home, question)

        assert home._sources_state == "done"
        assert len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.provider == "workbuddy"
        assert outcome.used_fallback is True
        assert "WorkBuddy 搜索请求过于频繁" in outcome.notice
        assert outcome.sources
        assert all(item.verified is False for item in outcome.sources)
        assert all(item.is_search_entry for item in outcome.sources)
        assert any("baike.baidu.com" in item.url for item in outcome.sources)

        search_requests = _requests(wb_server, SEARCH_PATH)
        assert len(search_requests) == 2
        assert all(req["body"] == {"query": question, "max_results": 3} for req in search_requests)
        assert all(req["headers"].get("authorization") == "Bearer " + SEARCH_TOKEN for req in search_requests)
        assert _requests(wb_server, REFRESH_PATH) == []

        assert "WorkBuddy 搜索请求过于频繁" in home._source_notice
        assert "未核实" in home._source_notice
        rendered = home.answerBrowser.toPlainText()
        assert "模型回答不受搜索限流影响。" in rendered
        assert "WorkBuddy 搜索请求过于频繁" in rendered
        assert "未核实" in rendered
        assert "baike.baidu.com" in home.answerBrowser.toHtml()


# ---------------------------------------------------------------------------
# 关于页
# ---------------------------------------------------------------------------


def test_about_summary_reports_workbuddy_and_legacy_search_providers(
    qtbot, manager, paths, tmp_path
):
    assert __version__ == "1.2.0"
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    cfg = manager.config
    cfg.workbuddy.vault_dir = str(empty_vault)
    cfg.workbuddy.provider = "openai"
    cfg.search.provider = "workbuddy"
    manager.save(cfg)

    app_dir = tmp_path / "appdir"
    app_dir.mkdir()
    about = AboutView(manager, paths, app_dir=app_dir)
    qtbot.addWidget(about)
    about.show()
    qtbot.wait(20)
    try:
        assert "版本 1.2.0" in about.aboutAppLabel.text()
        label = about.aboutWorkBuddyLabel.text()
        assert "联网搜索：WorkBuddy（复用上述账号）" in label
        assert "当前模型来源：OpenAI 兼容回退" in label

        expected = {
            "workbuddy": "联网搜索：WorkBuddy（复用上述账号）",
            "tavily": "联网搜索：Tavily",
            "bocha": "联网搜索：博查（Bocha）",
            "searxng": "联网搜索：SearXNG",
            "wikipedia": "联网搜索：维基百科",
            "none": "联网搜索：关闭",
        }
        for provider, expected_summary in expected.items():
            manager.config.search.provider = provider
            about._refresh_workbuddy_summary()
            assert expected_summary in about.aboutWorkBuddyLabel.text(), provider

        manager.config.workbuddy.provider = "workbuddy"
        manager.config.search.provider = "workbuddy"
        about._refresh_workbuddy_summary()
        label = about.aboutWorkBuddyLabel.text()
        assert "当前模型来源：WorkBuddy 反代（国内 CN）" in label
        assert "WorkBuddy 账号：" in label
        assert "联网搜索：WorkBuddy（复用上述账号）" in label
    finally:
        about.shutdown(0.5)
