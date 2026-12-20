"""search.py 契约测试：防幻觉来源、排序、provider 解析与失败回退（只用本地 mock）。"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import pytest

from app.core import search as search_module
from app.core import workbuddy as workbuddy_module
from app.core.config import SearchConfig, WorkBuddyConfig
from app.core.errors import LLMError
from app.core.search import (
    SearchOutcome,
    SourceItem,
    baike_search_url,
    extract_keyword,
    fallback_sources,
    search_sources,
)


def _cfg(provider: str, *, base_url: str = "", timeout: float = 2.0, max_results: int = 4) -> SearchConfig:
    return SearchConfig(
        provider=provider,
        api_key_enc="",
        base_url=base_url,
        timeout=timeout,
        max_results=max_results,
    )


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("请问光合作用是什么？", "光合作用"),
        ("帮我查一下牛顿第一定律", "牛顿第一定律"),
        ("什么是细胞？", "细胞"),
        ("光合作用的原理是什么", "光合作用"),
        ("请帮我搜索一下 勾股定理 吗", "勾股定理"),
        ("请解释一下牛顿第一定律的概念是什么", "牛顿第一定律"),
        ("   ", ""),
        ("？？", ""),
    ],
)
def test_extract_keyword_variants(question, expected):
    assert extract_keyword(question) == expected


def test_extract_keyword_truncates_to_40_chars():
    assert extract_keyword("啊" * 80) == "啊" * 40


def test_baike_search_url_quotes_keyword():
    assert (
        baike_search_url("光合作用")
        == "https://baike.baidu.com/item/%E5%85%89%E5%90%88%E4%BD%9C%E7%94%A8"
    )
    assert " " not in baike_search_url("a b")
    assert baike_search_url("") == "https://baike.baidu.com/item/"


def test_fallback_sources_single_unverified_entry():
    result = fallback_sources("请问光合作用是什么？")
    assert isinstance(result, list) and len(result) == 1
    item = result[0]
    assert isinstance(item, SourceItem)
    assert item.title == "百度百科：光合作用（搜索入口）"
    assert item.url == baike_search_url("光合作用")
    assert item.source_name == "百度百科"
    assert "未核实" in item.snippet
    assert item.verified is False
    assert item.is_search_entry is True
    data = item.to_dict()
    assert data["verified"] is False and data["is_search_entry"] is True
    assert set(data) == {"title", "url", "source_name", "snippet", "verified", "is_search_entry"}


def test_provider_none_returns_only_one_unverified_entry(mock_server):
    outcome = search_sources(_cfg("none", base_url=mock_server.url), "should-not-be-used", "请问光合作用是什么？")
    assert isinstance(outcome, SearchOutcome)
    assert outcome.provider == "none"
    assert outcome.used_fallback is True
    assert outcome.notice == "未配置联网搜索，以下为搜索入口，未核实条目。"
    assert len(outcome.sources) == 1
    assert [s.url for s in outcome.sources] == [baike_search_url("光合作用")]
    assert outcome.sources[0].verified is False
    assert outcome.sources[0].is_search_entry is True
    assert outcome.sources[0].title == "百度百科：光合作用（搜索入口）"
    assert outcome.elapsed_seconds >= 0
    # 没有访问任何搜索服务
    assert mock_server.search_requests == []


def test_provider_none_does_not_use_other_urls():
    outcome = search_sources(_cfg("none"), "", "牛顿第一定律")
    assert len(outcome.sources) == 1
    urls = [s.url for s in outcome.sources]
    assert urls == ["https://baike.baidu.com/item/" + quote("牛顿第一定律", safe="")]
    assert all(u.startswith("https://baike.baidu.com/item/") for u in urls)


def test_tavily_real_results_ranked_baike_first_without_fallback(mock_servers):
    mock = mock_servers(
        "normal",
        tavily_results=[
            {"title": "其他结果", "url": "https://example.com/a", "content": "其他"},
            {
                "title": "百度百科 - 光合作用",
                "url": "https://baike.baidu.com/item/光合作用",
                "content": "<b>光合作用</b> 是绿色植物利用光能的过程。",
            },
            {"title": "政府科普", "url": "https://www.gov.cn/kepu/gh.htm", "content": "政府"},
            {
                "title": "维基百科",
                "url": "https://zh.wikipedia.org/wiki/光合作用",
                "content": "维基内容",
            },
            {
                "title": "重复百科",
                "url": "https://baike.baidu.com/item/光合作用",
                "content": "重复",
            },
            {"title": "不安全", "url": "javascript:alert(1)", "content": "x"},
        ],
    )
    cfg = _cfg("tavily", base_url=mock.url)
    outcome = search_sources(cfg, "tvly-test-key", "光合作用是什么")

    assert outcome.provider == "tavily"
    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert len(outcome.sources) == 4
    assert [s.url for s in outcome.sources] == [
        "https://baike.baidu.com/item/光合作用",
        "https://zh.wikipedia.org/wiki/光合作用",
        "https://www.gov.cn/kepu/gh.htm",
        "https://example.com/a",
    ]
    for item in outcome.sources:
        assert item.verified is True
        assert item.is_search_entry is False
    assert outcome.sources[0].source_name == "百度百科"
    assert outcome.sources[0].snippet == "光合作用 是绿色植物利用光能的过程。"
    assert "<b>" not in outcome.sources[0].snippet
    assert outcome.sources[1].source_name == "维基百科"
    assert outcome.sources[2].source_name == "www.gov.cn"
    assert outcome.sources[3].source_name == "example.com"

    assert len(mock.search_requests) == 1
    req = mock.search_requests[0]
    assert req["kind"] == "tavily"
    assert req["method"] == "POST"
    assert req["path"].endswith("/search")
    assert req["body"]["api_key"] == "tvly-test-key"
    assert req["body"]["query"] == "光合作用是什么"
    assert req["body"]["max_results"] == 4
    assert req["body"]["search_depth"] == "basic"


def test_no_baike_appends_unverified_search_entry(mock_server):
    cfg = _cfg("bocha", base_url=mock_server.url)
    outcome = search_sources(cfg, "bocha-key", "光合作用")

    assert outcome.provider == "bocha"
    assert outcome.used_fallback is False
    assert outcome.notice == "未找到百度百科条目，附百度百科搜索入口（未核实）。"
    assert len(outcome.sources) == 3
    assert outcome.sources[0].url == "https://zh.wikipedia.org/wiki/光合作用"
    assert outcome.sources[1].url == "https://www.gov.cn/kepu/guanghe.htm"
    assert outcome.sources[0].verified is True
    assert outcome.sources[1].verified is True
    tail = outcome.sources[-1]
    assert tail.is_search_entry is True
    assert tail.verified is False
    assert tail.url == baike_search_url("光合作用")
    assert tail.title == "百度百科：光合作用（搜索入口）"

    assert len(mock_server.search_requests) == 1
    req = mock_server.search_requests[0]
    assert req["kind"] == "bocha"
    assert req["method"] == "POST"
    assert req["path"].endswith("/web-search")
    assert req["headers"]["authorization"] == "Bearer bocha-key"
    assert req["body"]["query"] == "光合作用"
    assert req["body"]["count"] == 4


def test_searxng_provider_against_local_mock(mock_server):
    cfg = _cfg("searxng", base_url=mock_server.url)
    outcome = search_sources(cfg, "", "光合作用")

    assert outcome.provider == "searxng"
    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert len(outcome.sources) == 1
    assert outcome.sources[0].url == "https://baike.baidu.com/item/光合作用"
    assert outcome.sources[0].verified is True

    assert len(mock_server.search_requests) == 1
    req = mock_server.search_requests[0]
    assert req["kind"] == "searxng"
    assert req["method"] == "GET"
    assert req["path"].endswith("/search")
    assert req["query"]["q"] == "光合作用"
    assert req["query"]["format"] == "json"


def test_searxng_requires_base_url():
    outcome = search_sources(_cfg("searxng", base_url=""), "", "光合作用")
    assert outcome.used_fallback is True
    assert len(outcome.sources) == 1
    assert outcome.sources[0].is_search_entry is True
    assert "SearXNG 未配置服务地址" in outcome.notice
    assert "联网搜索不可用或没有结果" in outcome.notice
    assert "搜索入口，未核实条目" in outcome.notice


def test_wikipedia_provider_against_local_mock(mock_server):
    cfg = _cfg("wikipedia", base_url=mock_server.url)
    outcome = search_sources(cfg, "", "光合作用")

    assert outcome.provider == "wikipedia"
    assert outcome.used_fallback is False
    assert outcome.notice == "未找到百度百科条目，附百度百科搜索入口（未核实）。"
    # 两条真实维基结果 + 末尾 1 条未核实百度百科入口
    assert len(outcome.sources) == 3
    first, second = outcome.sources[0], outcome.sources[1]
    assert first.title == "光合作用"
    assert first.url == "https://zh.wikipedia.org/wiki/" + quote("光合作用", safe="")
    assert first.source_name == "维基百科"
    assert "<span" not in first.snippet
    assert "光合作用是绿色植物利用光能的过程" in first.snippet.replace(" ", "")
    assert second.title == "叶绿体"
    assert second.url == "https://zh.wikipedia.org/wiki/" + quote("叶绿体", safe="")
    assert outcome.sources[2].is_search_entry is True
    assert outcome.sources[2].verified is False

    assert len(mock_server.search_requests) == 1
    req = mock_server.search_requests[0]
    assert req["kind"] == "wikipedia"
    assert req["method"] == "GET"
    assert req["path"].endswith("/w/api.php")
    assert req["query"]["action"] == "query"
    assert req["query"]["list"] == "search"
    assert req["query"]["srsearch"] == "光合作用"
    assert req["query"]["format"] == "json"
    assert req["query"]["srlimit"] == "3"


def test_wikipedia_accepts_full_api_php_base_url(mock_server):
    cfg = _cfg("wikipedia", base_url=f"{mock_server.url}/w/api.php")
    outcome = search_sources(cfg, "", "光合作用")
    assert [s.title for s in outcome.sources[:2]] == ["光合作用", "叶绿体"]
    assert mock_server.search_requests[0]["path"].endswith("/w/api.php")


@pytest.mark.parametrize("provider", ["tavily", "bocha"])
def test_api_key_providers_require_key(provider, mock_server):
    cfg = _cfg(provider, base_url=mock_server.url)
    outcome = search_sources(cfg, "", "光合作用")
    assert outcome.used_fallback is True
    assert outcome.provider == provider
    assert len(outcome.sources) == 1
    assert outcome.sources[0].is_search_entry is True
    assert "未填写搜索 API Key" in outcome.notice
    assert mock_server.search_requests == []


def test_unknown_provider_falls_back(mock_server):
    outcome = search_sources(_cfg("bogus", base_url=mock_server.url), "key", "光合作用")
    assert outcome.used_fallback is True
    assert outcome.provider == "bogus"
    assert len(outcome.sources) == 1
    assert "不支持的搜索服务" in outcome.notice
    assert mock_server.search_requests == []


def test_500_retries_once_then_falls_back(mock_servers):
    mock = mock_servers("normal", search_mode="500", search_error_message="boom")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")

    assert outcome.used_fallback is True
    assert outcome.provider == "tavily"
    assert len(outcome.sources) == 1
    assert outcome.sources[0].verified is False
    assert outcome.sources[0].is_search_entry is True
    assert outcome.notice.startswith("联网搜索不可用或没有结果（")
    assert "HTTP 500" in outcome.notice
    assert "搜索入口，未核实条目" in outcome.notice
    assert len(mock.search_requests) == 2


def test_500_then_ok_recovers_without_fallback(mock_servers):
    mock = mock_servers("normal", search_mode="500-then-ok")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")

    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert len(outcome.sources) == 2
    assert outcome.sources[0].url.startswith("https://baike.baidu.com/")
    assert len(mock.search_requests) == 2


def test_empty_results_falls_back_with_notice(mock_servers):
    mock = mock_servers("normal", search_mode="empty")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")

    assert outcome.used_fallback is True
    assert len(outcome.sources) == 1
    assert "未找到匹配结果" in outcome.notice
    assert "搜索入口，未核实条目" in outcome.notice
    assert len(mock.search_requests) == 1


def test_bad_json_does_not_retry(mock_servers):
    mock = mock_servers("normal", search_mode="bad-json")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")

    assert outcome.used_fallback is True
    assert "返回数据格式异常" in outcome.notice
    assert len(mock.search_requests) == 1


def test_timeout_falls_back(mock_servers):
    mock = mock_servers("normal", search_mode="slow", search_delay=5.0)
    cfg = _cfg("tavily", base_url=mock.url, timeout=0.25)
    outcome = search_sources(cfg, "key", "光合作用")

    assert outcome.used_fallback is True
    assert len(outcome.sources) == 1
    assert outcome.sources[0].is_search_entry is True
    assert "请求超时" in outcome.notice
    assert outcome.elapsed_seconds < 1.2


def test_non_retryable_401_does_not_retry(mock_servers):
    mock = mock_servers("normal", search_mode="401", search_error_message="nope")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")
    assert outcome.used_fallback is True
    assert "搜索服务鉴权失败（HTTP 401）" in outcome.notice
    assert len(mock.search_requests) == 1


def test_429_retries_then_falls_back(mock_servers):
    mock = mock_servers("normal", search_mode="429", search_error_message="slow down")
    cfg = _cfg("tavily", base_url=mock.url, timeout=2.0)
    outcome = search_sources(cfg, "key", "光合作用")
    assert outcome.used_fallback is True
    assert "搜索请求过于频繁（HTTP 429）" in outcome.notice
    assert len(mock.search_requests) == 2


def test_normalization_filters_bad_urls_and_truncates(mock_servers):
    long_title = "<b>标" + "题" * 200 + "</b>"
    long_snippet = "<b>简</b>介<script>alert(1)</script>" + "介" * 200
    mock = mock_servers(
        "normal",
        tavily_results=[
            {"title": "js", "url": "javascript:alert(1)", "content": "x"},
            {"title": "ftp", "url": "ftp://example.com/a", "content": "x"},
            {"title": "space", "url": "https://exa mple.com/x", "content": "x"},
            {"title": "nohost", "url": "https:///nohost", "content": "x"},
            {"title": "empty", "url": "", "content": "x"},
            {"title": long_title, "url": "https://baike.baidu.com/item/test", "content": long_snippet},
        ],
    )
    outcome = search_sources(_cfg("tavily", base_url=mock.url), "key", "光合作用")

    assert outcome.used_fallback is False
    assert len(outcome.sources) == 1
    item = outcome.sources[0]
    assert item.url == "https://baike.baidu.com/item/test"
    assert item.title.startswith("标")
    assert len(item.title) == 120 and item.title.endswith("…")
    assert "<" not in item.title and "<" not in item.snippet
    assert "alert" not in item.snippet
    assert item.snippet.startswith("简介")
    assert len(item.snippet) == 120 and item.snippet.endswith("…")


def test_only_invalid_urls_fall_back(mock_servers):
    mock = mock_servers(
        "normal",
        tavily_results=[
            {"title": "js", "url": "javascript:alert(1)", "content": "x"},
            {"title": "rel", "url": "/relative/path", "content": "x"},
        ],
    )
    outcome = search_sources(_cfg("tavily", base_url=mock.url), "key", "光合作用")
    assert outcome.used_fallback is True
    assert len(outcome.sources) == 1
    assert "未找到匹配结果" in outcome.notice


def test_max_results_clamped_between_1_and_4(mock_servers):
    items = [
        {"title": "百科", "url": "https://baike.baidu.com/item/a", "content": "a"},
        {"title": "维基", "url": "https://zh.wikipedia.org/wiki/a", "content": "a"},
        {"title": "政府", "url": "https://www.gov.cn/a", "content": "a"},
        {"title": "教育", "url": "https://www.edu.cn/a", "content": "a"},
        {"title": "机构", "url": "https://www.org.cn/a", "content": "a"},
        {"title": "其它", "url": "https://example.com/a", "content": "a"},
    ]
    mock = mock_servers("normal", tavily_results=items)

    outcome = search_sources(_cfg("tavily", base_url=mock.url, max_results=99), "key", "光合作用")
    assert len(outcome.sources) == 4
    assert [s.url for s in outcome.sources] == [
        "https://baike.baidu.com/item/a",
        "https://zh.wikipedia.org/wiki/a",
        "https://www.gov.cn/a",
        "https://www.edu.cn/a",
    ]
    assert mock.search_requests[0]["body"]["max_results"] == 4

    outcome2 = search_sources(_cfg("tavily", base_url=mock.url, max_results=0), "key", "光合作用")
    assert len(outcome2.sources) == 1
    assert outcome2.sources[0].url == "https://baike.baidu.com/item/a"
    assert mock.search_requests[1]["body"]["max_results"] == 1


# ---------------------------------------------------------------------------
# workbuddy provider（复用 WorkBuddy 账号，无 API Key / Base URL）
# ---------------------------------------------------------------------------


def _wb_config(tmp_path: Path) -> WorkBuddyConfig:
    return WorkBuddyConfig(
        provider="workbuddy",
        vault_dir=str(tmp_path / "no-such-vault"),
        region="cn",
    )


def _baike_raw_item() -> dict:
    return {
        "title": "百度百科 - 光合作用",
        "url": "https://baike.baidu.com/item/光合作用",
        "snippet": "绿色植物利用光能的过程。",
        "source_name": "",
    }


def _wb_fallback_notice(reason: str) -> str:
    return f"联网搜索不可用或没有结果（{reason}），以下为搜索入口，未核实条目。"


def _install_fake_web_search(monkeypatch, handler):
    calls: list[dict] = []

    def fake_web_search(storage_root, wb_config, query, *, max_results=4, timeout=8.0):
        calls.append(
            {
                "storage_root": storage_root,
                "wb_config": wb_config,
                "query": query,
                "max_results": max_results,
                "timeout": timeout,
            }
        )
        return handler(len(calls))

    monkeypatch.setattr(workbuddy_module, "web_search", fake_web_search)
    return calls


def test_workbuddy_provider_no_key_or_base_url_and_baike_result_has_no_extra_entry(
    tmp_path: Path, monkeypatch
):
    wb_cfg = _wb_config(tmp_path)
    cfg = _cfg("workbuddy", base_url="", max_results=4, timeout=2.0)
    calls = _install_fake_web_search(
        monkeypatch,
        lambda _i: [
            _baike_raw_item(),
            {
                "title": "维基百科 - 光合作用",
                "url": "https://zh.wikipedia.org/wiki/光合作用",
                "snippet": "维基内容",
                "source_name": "",
            },
        ],
    )

    outcome = search_sources(
        cfg,
        "",
        "光合作用是什么",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert [s.url for s in outcome.sources] == [
        "https://baike.baidu.com/item/光合作用",
        "https://zh.wikipedia.org/wiki/光合作用",
    ]
    assert all(s.verified is True for s in outcome.sources)
    assert all(s.is_search_entry is False for s in outcome.sources)
    assert outcome.sources[0].source_name == "百度百科"
    assert outcome.sources[1].source_name == "维基百科"
    assert len(calls) == 1
    call = calls[0]
    assert call["storage_root"] == Path(tmp_path)
    assert call["wb_config"] is wb_cfg
    assert call["query"] == "光合作用是什么"
    assert call["max_results"] == 4
    assert 0 < call["timeout"] <= 2.0


def test_workbuddy_provider_without_baike_result_appends_unverified_entry_and_notice(
    tmp_path: Path, monkeypatch
):
    wb_cfg = _wb_config(tmp_path)
    cfg = _cfg("workbuddy")
    _install_fake_web_search(
        monkeypatch,
        lambda _i: [
            {
                "title": "其他结果",
                "url": "https://example.com/a",
                "snippet": "其他",
                "source_name": "自定义来源",
            },
            {
                "title": "维基百科 - 光合作用",
                "url": "https://zh.wikipedia.org/wiki/光合作用",
                "snippet": "维基内容",
                "source_name": "",
            },
        ],
    )

    outcome = search_sources(
        cfg, "", "光合作用", workbuddy_config=wb_cfg, storage_root=tmp_path
    )

    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is False
    assert outcome.notice == "未找到百度百科条目，附百度百科搜索入口（未核实）。"
    assert [s.url for s in outcome.sources] == [
        "https://zh.wikipedia.org/wiki/光合作用",
        "https://example.com/a",
        baike_search_url("光合作用"),
    ]
    assert [s.verified for s in outcome.sources] == [True, True, False]
    assert [s.is_search_entry for s in outcome.sources] == [False, False, True]
    assert outcome.sources[1].source_name == "自定义来源"
    assert outcome.sources[2].title == "百度百科：光合作用（搜索入口）"


@pytest.mark.parametrize(
    ("workbuddy_config", "storage_root"),
    [
        (None, "tmp"),
        ("wb", None),
        ("wb", ""),
        ("wb", "   "),
    ],
    ids=["no-config", "no-root", "empty-root", "blank-root"],
)
def test_workbuddy_provider_missing_config_or_root_falls_back_without_call(
    tmp_path: Path, monkeypatch, workbuddy_config, storage_root
):
    wb_cfg = _wb_config(tmp_path)
    if workbuddy_config == "wb":
        workbuddy_config = wb_cfg
    root_value = tmp_path if storage_root == "tmp" else storage_root
    calls = _install_fake_web_search(monkeypatch, lambda _i: [_baike_raw_item()])

    outcome = search_sources(
        _cfg("workbuddy"),
        "",
        "光合作用",
        workbuddy_config=workbuddy_config,
        storage_root=root_value,
    )

    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice("未配置 WorkBuddy 数据目录")
    assert len(outcome.sources) == 1
    assert outcome.sources[0].url == baike_search_url("光合作用")
    assert outcome.sources[0].verified is False
    assert outcome.sources[0].is_search_entry is True
    assert calls == []


@pytest.mark.parametrize(
    "code",
    ["http_429", "model_busy", "workbuddy_search_network"],
    ids=["http-429", "model-busy", "network"],
)
def test_workbuddy_retryable_error_retries_once_then_succeeds(
    tmp_path: Path, monkeypatch, code
):
    wb_cfg = _wb_config(tmp_path)

    def handler(index):
        if index == 1:
            raise LLMError("SECRET 上游错误 body", code=code, retryable=True)
        return [_baike_raw_item()]

    calls = _install_fake_web_search(monkeypatch, handler)

    outcome = search_sources(
        _cfg("workbuddy", timeout=2.5),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == 2
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert len(outcome.sources) == 1
    assert outcome.sources[0].verified is True
    assert "SECRET" not in outcome.notice


@pytest.mark.parametrize(
    ("code", "message", "retryable", "expected_reason", "expected_calls"),
    [
        (
            "workbuddy_no_account",
            "SECRET upstream no account",
            False,
            "未找到可用的 WorkBuddy 账号",
            1,
        ),
        (
            "workbuddy_account_not_found",
            "SECRET upstream account missing",
            False,
            "未找到可用的 WorkBuddy 账号",
            1,
        ),
        (
            "workbuddy_auth",
            "SECRET upstream auth expired",
            False,
            "WorkBuddy 登录会话已失效，请重新登录或导入账号",
            1,
        ),
        (
            "credits_exhausted",
            "SECRET upstream credits",
            False,
            "WorkBuddy 积分不足",
            1,
        ),
        (
            "http_429",
            "SECRET upstream 429 detail",
            True,
            "WorkBuddy 搜索请求过于频繁",
            2,
        ),
        (
            "model_busy",
            "SECRET upstream busy detail",
            True,
            "WorkBuddy 搜索服务繁忙",
            2,
        ),
        (
            "workbuddy_search_network",
            "SECRET upstream network detail",
            True,
            "WorkBuddy 搜索请求失败",
            2,
        ),
        (
            "custom_hard_error",
            "自定义失败详情",
            False,
            "自定义失败详情",
            1,
        ),
        (
            "custom_retryable_error",
            "自定义可重试失败",
            True,
            "自定义可重试失败",
            2,
        ),
    ],
    ids=[
        "no-account",
        "account-not-found",
        "auth",
        "credits",
        "429",
        "model-busy",
        "network",
        "custom-hard",
        "custom-retryable",
    ],
)
def test_workbuddy_error_mapping_and_retry_counts(
    tmp_path: Path,
    monkeypatch,
    code,
    message,
    retryable,
    expected_reason,
    expected_calls,
):
    wb_cfg = _wb_config(tmp_path)

    def handler(_index):
        raise LLMError(message, code=code, retryable=retryable)

    calls = _install_fake_web_search(monkeypatch, handler)

    outcome = search_sources(
        _cfg("workbuddy", timeout=2.5),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == expected_calls
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice(expected_reason)
    assert len(outcome.sources) == 1
    assert outcome.sources[0].url == baike_search_url("光合作用")
    assert outcome.sources[0].verified is False
    assert outcome.sources[0].is_search_entry is True
    assert "SECRET" not in outcome.notice
    assert "SECRET" not in outcome.sources[0].snippet
    assert "SECRET" not in outcome.sources[0].title


@pytest.mark.parametrize(
    ("behavior", "expected_reason"),
    [
        ("raise", "WorkBuddy 搜索服务异常"),
        ("nonlist", "WorkBuddy 搜索返回数据格式异常"),
    ],
    ids=["generic-exception", "non-list-payload"],
)
def test_workbuddy_unexpected_exception_and_invalid_payload_fall_back(
    tmp_path: Path, monkeypatch, behavior, expected_reason
):
    wb_cfg = _wb_config(tmp_path)

    def handler(_index):
        if behavior == "raise":
            raise RuntimeError("SECRET runtime detail")
        return {"results": []}

    calls = _install_fake_web_search(monkeypatch, handler)

    outcome = search_sources(
        _cfg("workbuddy"),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == 1
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice(expected_reason)
    assert outcome.sources[0].url == baike_search_url("光合作用")
    assert outcome.sources[0].verified is False
    assert "SECRET" not in outcome.notice


def test_workbuddy_empty_results_fall_back_with_no_results_notice(tmp_path: Path, monkeypatch):
    wb_cfg = _wb_config(tmp_path)
    calls = _install_fake_web_search(monkeypatch, lambda _i: [])

    outcome = search_sources(
        _cfg("workbuddy"),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == 1
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert "没有结果" in outcome.notice
    assert outcome.notice == _wb_fallback_notice("未找到匹配结果")
    assert len(outcome.sources) == 1
    assert outcome.sources[0].url == baike_search_url("光合作用")
    assert outcome.sources[0].verified is False
    assert outcome.sources[0].is_search_entry is True


def test_workbuddy_provider_clamps_max_results_and_passes_timeout_and_config(
    tmp_path: Path, monkeypatch
):
    wb_cfg = _wb_config(tmp_path)
    calls = _install_fake_web_search(monkeypatch, lambda _i: [_baike_raw_item()])

    high = search_sources(
        _cfg("workbuddy", max_results=99, timeout=2.0),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )
    low = search_sources(
        _cfg("workbuddy", max_results=0, timeout=2.0),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert high.used_fallback is False and low.used_fallback is False
    assert [c["max_results"] for c in calls] == [4, 1]
    assert all(c["storage_root"] == Path(tmp_path) for c in calls)
    assert all(c["wb_config"] is wb_cfg for c in calls)
    assert all(0 < c["timeout"] <= 2.0 for c in calls)

# ---------------------------------------------------------------------------
# H 回归：刷新失败脱敏/非重试、总预算超时映射与 URL 安全过滤
# ---------------------------------------------------------------------------


def _seed_wb_account(
    root: Path,
    *,
    account_id: str = "acct-search",
    access: str = "search-access-1",
    refresh: str = "search-refresh-1",
    expires_at: int | None = None,
) -> None:
    auth = {"accessToken": access, "refreshToken": refresh}
    if expires_at is not None:
        auth["expiresAt"] = expires_at
    workbuddy_module.import_accounts_payload(
        root,
        {
            "version": 1,
            "accounts": [
                {
                    "region": "cn",
                    "account_id": account_id,
                    "uid": f"uid-{account_id}",
                    "nickname": "测试同学",
                    "display_name": "Test User",
                    "domain": "",
                    "source": "copy",
                    "auth": auth,
                }
            ],
        },
    )


def _json_body(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _install_fake_wb_http(
    monkeypatch,
    handler,
    *,
    base: str = "https://cn.search-test.invalid",
):
    monkeypatch.setattr(workbuddy_module, "CN_CHAT_BASE", base)
    calls: list[dict] = []

    def fake_http(method, url, headers, body, timeout):
        path = urlsplit(url).path
        raw_body = bytes(body or b"").decode("utf-8") if body else ""
        calls.append(
            {
                "method": method,
                "url": url,
                "path": path,
                "headers": dict(headers),
                "body": json.loads(raw_body) if raw_body else None,
                "timeout": timeout,
            }
        )
        return handler(len(calls), method, url, path)

    monkeypatch.setattr(workbuddy_module, "_http_request_raw", fake_http)
    return calls


def test_search_workbuddy_refresh_envelope_failure_notice_is_sanitized(
    tmp_path: Path, monkeypatch, caplog
):
    access = "refresh-envelope-access-secret-42"
    refresh = "refresh-envelope-refresh-secret-42"
    marker = "UPSTREAM_REFRESH_DETAIL_MARKER_42"
    query = "机密查询-REFRESH-ENVELOPE-42"
    _seed_wb_account(tmp_path, access=access, refresh=refresh)

    def handler(index, method, url, path):
        if path == workbuddy_module.SEARCH_PATH:
            return 401, b'{"code":401,"message":"unauthorized"}'
        if path == workbuddy_module.REFRESH_PATH:
            return 200, _json_body({"code": 54321, "msg": marker})
        raise AssertionError(f"unexpected path: {path}")

    calls = _install_fake_wb_http(monkeypatch, handler)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        outcome = search_sources(
            _cfg("workbuddy", timeout=2.0),
            "",
            query,
            workbuddy_config=_wb_config(tmp_path),
            storage_root=tmp_path,
        )

    assert [c["path"] for c in calls] == [
        workbuddy_module.SEARCH_PATH,
        workbuddy_module.REFRESH_PATH,
    ]
    assert len(calls) == 2
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice("WorkBuddy 搜索请求失败")
    assert len(outcome.sources) == 1
    fallback = outcome.sources[0]
    assert fallback.verified is False
    assert fallback.is_search_entry is True
    assert fallback.url.startswith("https://baike.baidu.com/item/")
    combined = outcome.notice + "\n" + caplog.text
    assert marker not in combined
    assert access not in combined
    assert refresh not in combined
    assert query not in combined


def test_search_workbuddy_pre_refresh_failure_is_sanitized_single_http(
    tmp_path: Path, monkeypatch, caplog
):
    access = "pre-refresh-access-secret-42"
    refresh = "pre-refresh-refresh-secret-42"
    marker = "UPSTREAM_PRE_REFRESH_DETAIL_MARKER_42"
    query = "机密查询-PRE-REFRESH-42"
    _seed_wb_account(
        tmp_path,
        access=access,
        refresh=refresh,
        expires_at=int(time.time() * 1000) - 60_000,
    )

    def handler(index, method, url, path):
        if path == workbuddy_module.REFRESH_PATH:
            return 200, _json_body({"code": 54321, "msg": marker})
        raise AssertionError(f"unexpected path after failed pre-refresh: {path}")

    calls = _install_fake_wb_http(monkeypatch, handler)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        outcome = search_sources(
            _cfg("workbuddy", timeout=2.0),
            "",
            query,
            workbuddy_config=_wb_config(tmp_path),
            storage_root=tmp_path,
        )

    assert len(calls) == 1
    assert calls[0]["path"] == workbuddy_module.REFRESH_PATH
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice("WorkBuddy 搜索请求失败")
    assert len(outcome.sources) == 1
    fallback = outcome.sources[0]
    assert fallback.verified is False
    assert fallback.is_search_entry is True
    assert fallback.url.startswith("https://baike.baidu.com/item/")
    combined = outcome.notice + "\n" + caplog.text
    assert marker not in combined
    assert access not in combined
    assert refresh not in combined
    assert query not in combined


def test_workbuddy_search_timeout_falls_back_without_outer_retry(tmp_path: Path, monkeypatch):
    wb_cfg = _wb_config(tmp_path)

    def handler(_index):
        raise LLMError(
            "SECRET upstream timeout detail",
            code="workbuddy_search_timeout",
            retryable=True,
        )

    calls = _install_fake_web_search(monkeypatch, handler)
    outcome = search_sources(
        _cfg("workbuddy", timeout=2.5),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == 1
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice("WorkBuddy 搜索请求超时")
    assert len(outcome.sources) == 1
    fallback = outcome.sources[0]
    assert fallback.verified is False
    assert fallback.is_search_entry is True
    assert fallback.url == baike_search_url("光合作用")
    assert "SECRET" not in outcome.notice
    assert "SECRET" not in fallback.snippet
    assert "SECRET" not in fallback.title


def test_workbuddy_direct_network_failure_still_retries_once(tmp_path: Path, monkeypatch):
    wb_cfg = _wb_config(tmp_path)

    def handler(_index):
        raise LLMError(
            "SECRET network detail",
            code="workbuddy_search_network",
            retryable=True,
        )

    calls = _install_fake_web_search(monkeypatch, handler)
    outcome = search_sources(
        _cfg("workbuddy", timeout=2.5),
        "",
        "光合作用",
        workbuddy_config=wb_cfg,
        storage_root=tmp_path,
    )

    assert len(calls) == 2
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice("WorkBuddy 搜索请求失败")
    assert len(outcome.sources) == 1
    fallback = outcome.sources[0]
    assert fallback.verified is False
    assert fallback.is_search_entry is True
    assert fallback.url == baike_search_url("光合作用")
    assert "SECRET" not in outcome.notice


@pytest.mark.parametrize(
    ("mode", "expected_reason"),
    [
        ("reset", "WorkBuddy 搜索请求失败"),
        ("timeout", "WorkBuddy 搜索请求失败"),
        ("429", "WorkBuddy 搜索请求过于频繁"),
    ],
    ids=["reset", "timeout", "refresh-429"],
)
def test_search_workbuddy_refresh_failure_modes_are_non_retryable(
    tmp_path: Path, monkeypatch, mode, expected_reason
):
    marker = "UPSTREAM_REFRESH_NETWORK_MARKER_42"
    _seed_wb_account(
        tmp_path,
        access="refresh-mode-access-secret-42",
        refresh="refresh-mode-refresh-secret-42",
    )

    def handler(index, method, url, path):
        if path == workbuddy_module.SEARCH_PATH:
            return 401, b'{"code":401,"message":"unauthorized"}'
        if path == workbuddy_module.REFRESH_PATH:
            if mode == "reset":
                raise workbuddy_module._MetaNetworkError("连接被重置")
            if mode == "timeout":
                raise workbuddy_module._MetaNetworkError("请求超时")
            return 429, _json_body({"code": 429, "msg": marker})
        raise AssertionError(f"unexpected path: {path}")

    calls = _install_fake_wb_http(monkeypatch, handler)
    outcome = search_sources(
        _cfg("workbuddy", timeout=2.0),
        "",
        "刷新失败模式",
        workbuddy_config=_wb_config(tmp_path),
        storage_root=tmp_path,
    )

    assert [c["path"] for c in calls] == [
        workbuddy_module.SEARCH_PATH,
        workbuddy_module.REFRESH_PATH,
    ]
    assert len(calls) == 2
    assert outcome.provider == "workbuddy"
    assert outcome.used_fallback is True
    assert outcome.notice == _wb_fallback_notice(expected_reason)
    assert marker not in outcome.notice
    assert len(outcome.sources) == 1
    fallback = outcome.sources[0]
    assert fallback.verified is False
    assert fallback.is_search_entry is True
    assert fallback.url.startswith("https://baike.baidu.com/item/")


def test_normalize_sources_rejects_unsafe_urls_for_non_workbuddy_provider(monkeypatch):
    raw_items = [
        {
            "title": "用户信息",
            "url": "https://user:pass@example.com/private",
            "snippet": "坏",
        },
        {"title": "DEL", "url": "https://example.com/del\x7fchar", "snippet": "坏"},
        {"title": "C1", "url": "https://example.com/c1\x85char", "snippet": "坏"},
        {"title": "C0", "url": "https://example.com/c0\x01char", "snippet": "坏"},
        {"title": "中间空格", "url": "https://example.com/path space", "snippet": "坏"},
        {
            "title": "坏端口",
            "url": "https://example.com:70000/port",
            "snippet": "坏",
        },
        {"title": "JS", "url": "javascript:alert(1)", "snippet": "坏"},
        {"title": "FTP", "url": "ftp://example.com/file", "snippet": "坏"},
        {
            "title": "中文路径",
            "url": "https://example.com/中文路径",
            "snippet": "合法摘要",
        },
        {
            "title": "中文路径重复",
            "url": "https://example.com/中文路径",
            "snippet": "重复",
        },
        {
            "title": "百度百科 - 光合作用",
            "url": "https://baike.baidu.com/item/光合作用",
            "snippet": "百科摘要",
        },
    ]
    fetch_calls: list[dict] = []

    def fake_fetch_tavily(cfg, api_key, question, timeout, max_results):
        fetch_calls.append(
            {
                "cfg": cfg,
                "api_key": api_key,
                "question": question,
                "timeout": timeout,
                "max_results": max_results,
            }
        )
        return raw_items

    monkeypatch.setattr(search_module, "_fetch_tavily", fake_fetch_tavily)
    outcome = search_sources(
        _cfg("tavily", timeout=2.0),
        "tvly-test-key",
        "光合作用是什么",
    )

    assert len(fetch_calls) == 1
    assert outcome.provider == "tavily"
    assert outcome.used_fallback is False
    assert outcome.notice == ""
    assert [s.url for s in outcome.sources] == [
        "https://baike.baidu.com/item/光合作用",
        "https://example.com/中文路径",
    ]
    assert all(s.verified is True for s in outcome.sources)
    assert all(s.is_search_entry is False for s in outcome.sources)
    assert outcome.sources[1].title == "中文路径"
    assert outcome.sources[1].snippet == "合法摘要"

