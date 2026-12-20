"""联网搜索与来源防幻觉：只返回真实结果或百度百科未核实搜索入口。"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import SplitResult, quote, urlsplit

from .errors import AppError

logger = logging.getLogger("teacherhelper.search")

_BAIKE_NOTICE = "未找到百度百科条目，附百度百科搜索入口（未核实）。"
_NONE_NOTICE = "未配置联网搜索，以下为搜索入口，未核实条目。"
_PROVIDERS = ("none", "tavily", "bocha", "searxng", "wikipedia", "workbuddy")


@dataclass
class SourceItem:
    title: str
    url: str
    source_name: str
    snippet: str = ""
    verified: bool = True
    is_search_entry: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchOutcome:
    sources: list[SourceItem]
    used_fallback: bool
    notice: str = ""
    provider: str = "none"
    elapsed_seconds: float = 0.0


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        tag = (tag or "").lower()
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        tag = (tag or "").lower()
        if tag in ("script", "style") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data):
        if self._skip == 0:
            self.parts.append(data)


def _html_to_text(value: Any) -> str:
    raw = "" if value is None else str(value)
    if not raw:
        return ""
    try:
        parser = _TextExtractor()
        parser.feed(raw)
        parser.close()
        text = "".join(parser.parts)
    except Exception:  # noqa: BLE001
        text = re.sub(r"<[^>]*>", " ", raw)
    return " ".join(text.split())


def _truncate(text: str, limit: int = 120) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"


_PREFIXES = (
    "请问一下", "请问", "请帮我查一下", "请帮我搜索一下", "请帮我搜索", "请帮我",
    "请解释一下", "请介绍一下", "请说明一下", "请查一下", "请查查",
    "请搜索一下", "请搜索", "请告诉我",
    "帮我查一下", "帮我搜索一下", "帮我搜索", "帮我查", "帮我", "我想知道", "我想了解",
    "能告诉我", "能不能告诉我", "你知道", "告诉我", "查一下", "查查", "搜索一下",
    "搜索", "百度一下", "介绍一下", "解释一下", "说明一下", "什么是", "什么叫",
    "啥是", "何谓", "如何理解", "怎么理解",
)
_SUFFIXES = (
    "是什么意思", "什么意思", "是什么", "的原理是什么", "的原理", "的定义是什么",
    "的定义", "的概念是什么", "的概念", "为什么", "怎么样", "怎么理解", "如何理解",
    "怎么读", "吗", "呢",
)
_TRIM_CHARS = " \t\r\n\u3000，。？！；：、,.?!;:\"'“”‘’()（）[]【】<>《》"


def extract_keyword(question: str) -> str:
    text = " ".join(str(question or "").split())
    original = text.strip(_TRIM_CHARS)
    if not original:
        return ""
    current = original
    changed = True
    while changed and current:
        changed = False
        stripped = current.strip(_TRIM_CHARS)
        if stripped != current:
            current = stripped
            changed = True
        for prefix in _PREFIXES:
            if current.startswith(prefix) and len(current) > len(prefix):
                current = current[len(prefix):].strip(_TRIM_CHARS)
                changed = True
                break
        for suffix in _SUFFIXES:
            if current.endswith(suffix) and len(current) > len(suffix):
                current = current[: -len(suffix)].strip(_TRIM_CHARS)
                changed = True
                break
    keyword = " ".join(current.split()).strip(_TRIM_CHARS)
    if not keyword:
        keyword = original
    return keyword[:40].strip()


def baike_search_url(keyword: str) -> str:
    return "https://baike.baidu.com/item/" + quote(str(keyword or ""), safe="")


def fallback_sources(question: str) -> list[SourceItem]:
    keyword = extract_keyword(question)
    return [
        SourceItem(
            title=f"百度百科：{keyword}（搜索入口）",
            url=baike_search_url(keyword),
            source_name="百度百科",
            snippet="搜索入口，未核实条目",
            verified=False,
            is_search_entry=True,
        )
    ]


class _SearchFailure(Exception):
    def __init__(self, reason: str, retryable: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _http_request(
    method: str,
    url: str,
    *,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
) -> tuple[int, bytes]:
    try:
        import httpx
    except Exception as exc:  # noqa: BLE001
        raise _SearchFailure("缺少网络请求组件 httpx", False) from exc
    if timeout <= 0:
        raise _SearchFailure("请求超时", True)
    request_headers = {"User-Agent": "TeacherHelper/1.0"}
    if headers:
        request_headers.update(headers)
    try:
        http_timeout = httpx.Timeout(
            timeout,
            connect=min(timeout, 3.0),
            read=timeout,
            write=min(timeout, 3.0),
            pool=timeout,
        )
        with httpx.Client(
            timeout=http_timeout,
            follow_redirects=False,
            trust_env=not _is_loopback_url(url),
        ) as client:
            response = client.request(
                method,
                url,
                headers=request_headers,
                params=params,
                json=json_body,
            )
            return int(response.status_code), bytes(response.content)
    except httpx.TimeoutException:
        raise _SearchFailure("请求超时", True) from None
    except httpx.ConnectError:
        raise _SearchFailure("网络连接失败", True) from None
    except httpx.RequestError:
        raise _SearchFailure("网络请求失败", True) from None


def _parse_json_body(content: bytes, status: int) -> Any:
    if 500 <= status <= 599:
        raise _SearchFailure(f"搜索服务暂时不可用（HTTP {status}）", True)
    if status == 429:
        raise _SearchFailure("搜索请求过于频繁（HTTP 429）", True)
    if status in (401, 403):
        raise _SearchFailure(f"搜索服务鉴权失败（HTTP {status}）", False)
    if not (200 <= status < 300):
        raise _SearchFailure(f"搜索服务返回错误（HTTP {status}）", False)
    try:
        return json.loads(content.decode("utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise _SearchFailure("返回数据格式异常", False) from exc


def _join_suffix(base_url: str, default_base: str, suffix: str) -> str:
    base = (str(base_url or "").strip() or default_base).rstrip("/")
    if base.endswith(suffix):
        return base
    return base + suffix


def _fetch_tavily(cfg, api_key: str, question: str, timeout: float, max_results: int) -> list[dict]:
    url = _join_suffix(getattr(cfg, "base_url", ""), "https://api.tavily.com", "/search")
    body = {
        "api_key": api_key,
        "query": question,
        "max_results": max_results,
        "search_depth": "basic",
        "include_answer": False,
    }
    status, content = _http_request(
        "POST",
        url,
        timeout=timeout,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        json_body=body,
    )
    data = _parse_json_body(content, status)
    if not isinstance(data, Mapping):
        raise _SearchFailure("返回数据格式异常", False)
    results = data.get("results")
    if not isinstance(results, list):
        raise _SearchFailure("返回数据格式异常", False)
    raw: list[dict] = []
    for item in results:
        if not isinstance(item, Mapping):
            continue
        raw.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content") or item.get("snippet") or "",
                "source_name": "",
            }
        )
    return raw


def _fetch_bocha(cfg, api_key: str, question: str, timeout: float, max_results: int) -> list[dict]:
    url = _join_suffix(getattr(cfg, "base_url", ""), "https://api.bochaai.com/v1", "/web-search")
    body = {"query": question, "summary": True, "count": max_results}
    status, content = _http_request(
        "POST",
        url,
        timeout=timeout,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer " + api_key,
        },
        json_body=body,
    )
    data = _parse_json_body(content, status)
    if not isinstance(data, Mapping):
        raise _SearchFailure("返回数据格式异常", False)
    code = data.get("code")
    if code not in (None, 200, "200"):
        raise _SearchFailure(f"搜索服务返回错误（代码 {code}）", False)
    data_obj = data.get("data")
    if not isinstance(data_obj, Mapping):
        raise _SearchFailure("返回数据格式异常", False)
    web_pages = data_obj.get("webPages")
    values = web_pages.get("value") if isinstance(web_pages, Mapping) else None
    if values is None:
        return []
    if not isinstance(values, list):
        raise _SearchFailure("返回数据格式异常", False)
    raw: list[dict] = []
    for item in values:
        if not isinstance(item, Mapping):
            continue
        raw.append(
            {
                "title": item.get("name", ""),
                "url": item.get("url", ""),
                "snippet": item.get("summary") or item.get("snippet") or "",
                "source_name": item.get("siteName") or "",
            }
        )
    return raw


def _fetch_searxng(cfg, api_key: str, question: str, timeout: float, max_results: int) -> list[dict]:
    base_url = str(getattr(cfg, "base_url", "") or "").strip()
    if not base_url:
        raise _SearchFailure("SearXNG 未配置服务地址", False)
    if not re.match(r"^https?://", base_url, re.IGNORECASE):
        raise _SearchFailure("SearXNG 服务地址无效", False)
    url = _join_suffix(base_url, "", "/search")
    status, content = _http_request(
        "GET",
        url,
        timeout=timeout,
        headers={"Accept": "application/json"},
        params={"q": question, "format": "json"},
    )
    data = _parse_json_body(content, status)
    if not isinstance(data, Mapping):
        raise _SearchFailure("返回数据格式异常", False)
    results = data.get("results")
    if not isinstance(results, list):
        raise _SearchFailure("返回数据格式异常", False)
    raw: list[dict] = []
    for item in results:
        if not isinstance(item, Mapping):
            continue
        raw.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content") or item.get("snippet") or "",
                "source_name": "",
            }
        )
    return raw


def _fetch_wikipedia(cfg, api_key: str, question: str, timeout: float, max_results: int) -> list[dict]:
    base_url = str(getattr(cfg, "base_url", "") or "").strip()
    if base_url:
        if base_url.endswith("api.php"):
            url = base_url
        else:
            url = base_url.rstrip("/") + "/w/api.php"
    else:
        url = "https://zh.wikipedia.org/w/api.php"
    status, content = _http_request(
        "GET",
        url,
        timeout=timeout,
        headers={"Accept": "application/json"},
        params={
            "action": "query",
            "list": "search",
            "srsearch": question,
            "format": "json",
            "utf-8": "1",
            "srlimit": "3",
        },
    )
    data = _parse_json_body(content, status)
    if not isinstance(data, Mapping):
        raise _SearchFailure("返回数据格式异常", False)
    if data.get("error"):
        raise _SearchFailure("搜索服务返回错误", False)
    query_obj = data.get("query")
    search = query_obj.get("search") if isinstance(query_obj, Mapping) else None
    if search is None:
        return []
    if not isinstance(search, list):
        raise _SearchFailure("返回数据格式异常", False)
    raw: list[dict] = []
    for item in search:
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        page_url = "https://zh.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="")
        raw.append(
            {
                "title": title,
                "url": page_url,
                "snippet": item.get("snippet", ""),
                "source_name": "维基百科",
            }
        )
    return raw


def _fetch_workbuddy(
    cfg,
    api_key: str,
    question: str,
    timeout: float,
    max_results: int,
    *,
    workbuddy_config: Any = None,
    storage_root: str | Path | None = None,
) -> list[dict]:
    root_text = str(storage_root or "").strip()
    if not root_text or workbuddy_config is None:
        raise _SearchFailure("未配置 WorkBuddy 数据目录", False)
    try:
        from . import workbuddy

        raw_items = workbuddy.web_search(
            Path(root_text),
            workbuddy_config,
            question,
            max_results=max_results,
            timeout=timeout,
        )
    except AppError as exc:
        code = str(getattr(exc, "code", "") or "")
        refresh_failed = bool(getattr(exc, "_workbuddy_search_refresh_failed", False)) or code == "network"
        if code in ("workbuddy_no_account", "workbuddy_account_not_found"):
            raise _SearchFailure("未找到可用的 WorkBuddy 账号", False) from None
        if code == "workbuddy_auth":
            raise _SearchFailure("WorkBuddy 登录会话已失效，请重新登录或导入账号", False) from None
        if code == "credits_exhausted":
            raise _SearchFailure("WorkBuddy 积分不足", False) from None
        if code == "workbuddy_search_timeout":
            raise _SearchFailure("WorkBuddy 搜索请求超时", False) from None
        if refresh_failed:
            if code == "http_429":
                reason = "WorkBuddy 搜索请求过于频繁"
            elif code == "model_busy":
                reason = "WorkBuddy 搜索服务繁忙"
            else:
                reason = "WorkBuddy 搜索请求失败"
            raise _SearchFailure(reason, False) from None
        if code == "http_429":
            raise _SearchFailure("WorkBuddy 搜索请求过于频繁", True) from None
        if code == "model_busy":
            raise _SearchFailure("WorkBuddy 搜索服务繁忙", True) from None
        if code == "workbuddy_search_network":
            raise _SearchFailure("WorkBuddy 搜索请求失败", True) from None
        message = str(getattr(exc, "message", "") or "")
        message = re.sub(r"(?i)bearer\s+\S+", "Bearer ***", message)
        message = " ".join(message.split())
        reason = _truncate(message or "WorkBuddy 搜索不可用", 80)
        retryable = bool(getattr(exc, "retryable", False))
        raise _SearchFailure(reason, retryable) from None
    except Exception:  # noqa: BLE001 - 外部调用任何异常都回退
        raise _SearchFailure("WorkBuddy 搜索服务异常", False) from None
    if not isinstance(raw_items, list):
        raise _SearchFailure("WorkBuddy 搜索返回数据格式异常", False)
    return raw_items


def _host_rank(host: str) -> int:
    if host == "baike.baidu.com" or host.endswith(".baike.baidu.com"):
        return 0
    if host == "wikipedia.org" or host.endswith(".wikipedia.org"):
        return 1
    if host in ("gov", "edu", "org", "gov.cn", "edu.cn", "org.cn") or host.endswith(
        (".gov", ".edu", ".org", ".gov.cn", ".edu.cn", ".org.cn")
    ):
        return 2
    return 3


def _is_baike_host(host: str) -> bool:
    return host == "baike.baidu.com" or host.endswith(".baike.baidu.com")


def _canonical_source_name(host: str, provided: str) -> str:
    if host == "baike.baidu.com" or host.endswith(".baike.baidu.com"):
        return "百度百科"
    if host == "wikipedia.org" or host.endswith(".wikipedia.org"):
        return "维基百科"
    name = _html_to_text(provided)
    if name:
        return _truncate(name, 40)
    return host


def _parse_source_url(url: str) -> SplitResult | None:
    if not url:
        return None
    for ch in url:
        code = ord(ch)
        if ch.isspace() or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            return None
    try:
        parsed = urlsplit(url)
        _ = parsed.port
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not host:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    return parsed


def _normalize_sources(raw_items: list[dict], max_results: int) -> list[SourceItem]:
    ranked: list[tuple[int, int, SourceItem]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_items or []):
        if not isinstance(raw, Mapping):
            continue
        url = str(raw.get("url") or "").strip()
        parsed = _parse_source_url(url)
        if parsed is None:
            continue
        host = (parsed.hostname or "").lower()
        path = parsed.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")
        dedup_key = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}?{parsed.query}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        title = _truncate(_html_to_text(raw.get("title")) or host, 120)
        snippet = _truncate(_html_to_text(raw.get("snippet")), 120)
        source_name = _canonical_source_name(host, str(raw.get("source_name") or ""))
        item = SourceItem(
            title=title,
            url=url,
            source_name=source_name,
            snippet=snippet,
            verified=True,
            is_search_entry=False,
        )
        ranked.append((_host_rank(host), index, item))
    ranked.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in ranked[:max_results]]


def _fallback_outcome(reason: str, provider: str, question: str, start: float) -> SearchOutcome:
    notice = f"联网搜索不可用或没有结果（{reason}），以下为搜索入口，未核实条目。"
    return SearchOutcome(
        sources=fallback_sources(question),
        used_fallback=True,
        notice=notice,
        provider=provider,
        elapsed_seconds=time.monotonic() - start,
    )


def search_sources(
    cfg,
    api_key: str,
    question: str,
    *,
    timeout: float | None = None,
    workbuddy_config: Any = None,
    storage_root: str | Path | None = None,
) -> SearchOutcome:
    start = time.monotonic()
    raw_provider = str(getattr(cfg, "provider", "none") or "none").strip().lower()
    provider = raw_provider or "none"
    if provider == "none":
        return SearchOutcome(
            sources=fallback_sources(question),
            used_fallback=True,
            notice=_NONE_NOTICE,
            provider="none",
            elapsed_seconds=time.monotonic() - start,
        )
    if provider not in _PROVIDERS:
        return _fallback_outcome("不支持的搜索服务", provider, question, start)

    try:
        max_results = int(getattr(cfg, "max_results", 4))
    except (TypeError, ValueError):
        max_results = 4
    max_results = max(1, min(max_results, 4))

    key = "" if api_key is None else str(api_key).strip()
    if provider in ("tavily", "bocha") and not key:
        return _fallback_outcome("未填写搜索 API Key", provider, question, start)
    if provider == "searxng" and not str(getattr(cfg, "base_url", "") or "").strip():
        return _fallback_outcome("SearXNG 未配置服务地址", provider, question, start)

    raw_timeout = timeout if timeout is not None else getattr(cfg, "timeout", 8.0)
    try:
        total_timeout = float(raw_timeout)
    except (TypeError, ValueError):
        total_timeout = 8.0
    if not math.isfinite(total_timeout):
        total_timeout = 8.0
    total_timeout = max(0.05, total_timeout)
    deadline = start + total_timeout
    query_text = str(question or "").strip()

    if provider == "workbuddy":
        def fetch(c, k, q, t, m):
            return _fetch_workbuddy(
                c,
                k,
                q,
                t,
                m,
                workbuddy_config=workbuddy_config,
                storage_root=storage_root,
            )
    else:
        fetch = {
            "tavily": _fetch_tavily,
            "bocha": _fetch_bocha,
            "searxng": _fetch_searxng,
            "wikipedia": _fetch_wikipedia,
        }[provider]

    raw_items: list[dict] | None = None
    last_reason = "没有结果"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0.01:
            last_reason = "请求超时"
            break
        try:
            raw_items = fetch(cfg, key, query_text, remaining, max_results)
            break
        except _SearchFailure as exc:
            last_reason = exc.reason
            if exc.retryable and attempt == 0:
                remaining = deadline - time.monotonic()
                if remaining > 0.05:
                    time.sleep(min(0.2, max(0.0, remaining - 0.01)))
                    continue
            break
        except Exception:  # noqa: BLE001 - 外部调用任何异常都回退
            last_reason = "搜索服务异常"
            break

    if raw_items is None:
        logger.info("联网搜索失败，回退搜索入口：provider=%s reason=%s", provider, last_reason)
        return _fallback_outcome(last_reason, provider, question, start)

    real = _normalize_sources(raw_items, max_results)
    if not real:
        logger.info("联网搜索无结果，回退搜索入口：provider=%s", provider)
        return _fallback_outcome("未找到匹配结果", provider, question, start)

    has_baike = False
    for item in real:
        try:
            host = (urlsplit(item.url).hostname or "").lower()
        except ValueError:
            host = ""
        if _is_baike_host(host):
            has_baike = True
            break
    sources = list(real)
    notice = ""
    if not has_baike:
        sources.extend(fallback_sources(question))
        notice = _BAIKE_NOTICE
    return SearchOutcome(
        sources=sources,
        used_fallback=False,
        notice=notice,
        provider=provider,
        elapsed_seconds=time.monotonic() - start,
    )
