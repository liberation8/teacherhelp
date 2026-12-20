"""WorkBuddy 原生反向代理（CN / Global）：账号、令牌刷新、模型目录、积分与流式对话。

协议与头部逻辑为最小化移植，参考 MIT 许可项目 dsh-connect-workbuddy
(Copyright (c) 2026 LaoDing, github.com/dingminhua/dsh-connect-workbuddy) 的
lib/host-heartbeat-DfPuoYn7.js 与 lib/index.js；搜索协议同样最小化移植自
dsh-connect-workbuddy（MIT, Copyright (c) 2026 LaoDing）lib/index.js 的 web-search 部分。
运行时不依赖 DSH、Node 或任何常驻服务。
"""

from __future__ import annotations

import base64
import copy
import datetime
import hashlib
import http.client
import inspect
import ipaddress
import io
import json
import logging
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, quote, urlsplit

from . import llm as _llm
from .errors import ConfigError, LLMError, SecretError
from .llm import (
    LLMStreamHandle,
    _AttemptContext,
    _AttemptState,
    _Cancelled,
    _FirstTokenTimeout,
    _NetworkError,
    _ReaderAdapter,
    _SocketReader,
    _TotalTimeout,
    _connect_socket,
    _read_error_body,
    _wait_backoff,
)
from .security import dpapi_available, protect_secret, unprotect_secret

logger = logging.getLogger("teacherhelper.workbuddy")

CN_CHAT_BASE = "https://copilot.tencent.com"
CN_BILLING_BASE = "https://www.codebuddy.cn"
GLOBAL_BASE = "https://www.workbuddy.ai"

PRODUCT_UA = "WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0"
CLIENT_UA = "CLI/2.63.2 CodeBuddy/2.63.2"
APP_CHANNEL_UA = "WorkBuddy/5.8.3"
APP_VERSION = "5.8.3"
CATALOG_CLI_UA = CLIENT_UA

GLOBAL_CONFIG_PATH = "/v3/config"
MODELS_CATALOG_PATH = "/v2/enterprises/personal/models"
CHAT_PATH = "/v2/chat/completions"
SEARCH_PATH = "/agenttool/v1/search"
REFRESH_PATH = "/v2/plugin/auth/token/refresh"
BILLING_PATH = "/v2/billing/meter/get-user-resource"

# WorkBuddy CN OAuth 扫码登录（仅 CN）
OAUTH_AUTH_STATE_PATH = "/v2/plugin/auth/state"
OAUTH_AUTH_TOKEN_PATH = "/v2/plugin/auth/token"
OAUTH_ACCOUNT_PATH = "/v2/plugin/account"
OAUTH_LEGACY_ACCOUNT_PATH = "/v2/plugin/login/account"

DEFAULT_VAULT_DIR = "D:/dsh/workbuddy-vault"
_DEFAULT_TIMEOUT = 8.0
_FINISH_GRACE_SECONDS = 0.75
_EXPIRY_SKEW_SECONDS = 60.0
_EXPIRING_SOON_MS = 259_200_000.0
# 37 days, per the provider contract. (The JS reference contains a much larger literal.)
_BILLING_RANGE_MS = 37.0 * 24 * 60 * 60 * 1000
_MAX_META_BODY = 4 * 1024 * 1024
_DEVICE_ID_NAMESPACE = "dsh-connect-workbuddy/device/v1"

_KNOWN_BUSINESS_CODES = {14018, 14003, 11140, 11133}
_RETRY_ABLE_HTTP = {408, 425, 429}

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}

_OAUTH_LOCK = threading.Lock()
_OAUTH_SESSIONS: dict[str, dict[str, Any]] = {}
_OAUTH_EXPIRES_IN = 600


def _cfg_get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _lock_for_key(key: str) -> threading.RLock:
    normalized = os.path.normcase(os.path.abspath(str(key)))
    with _LOCK_GUARD:
        lock = _PATH_LOCKS.get(normalized)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[normalized] = lock
        return lock


def _path_text(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _atomic_write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _id_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _first_id(*values: Any) -> str:
    for value in values:
        text = _id_text(value)
        if text:
            return text
    return ""


def _first_text(*values: Any) -> str:
    for value in values:
        text = _text(value)
        if text:
            return text
    return ""


def _coerce_code(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"-?\d+", text):
            try:
                return int(text)
            except ValueError:
                return None
    return None


def _safe_detail(message: Any) -> str:
    if not isinstance(message, str):
        return ""
    text = message.strip()
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", text)
    text = " ".join(text.split())
    if len(text) > 200:
        text = text[:200] + "…"
    return text


def _to_seconds(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number: float | None = None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    if number is None or not math.isfinite(number):
        return None
    if number > 100_000_000_000:
        number /= 1000.0
    return max(0, int(number))


def _date_ms(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        number = int(value)
        return number if number > 1_000_000_000_000 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.isdigit() and len(text) >= 13:
        number = int(text)
        return number if number > 1_000_000_000_000 else None
    iso = text
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(iso)
        return int(parsed.timestamp() * 1000)
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d",
        "%Y/%m/%d",
    ):
        try:
            parsed = datetime.datetime.strptime(text, fmt)
            return int(parsed.timestamp() * 1000)
        except ValueError:
            continue
    try:
        from email.utils import parsedate_to_datetime

        parsed = parsedate_to_datetime(text)
        if parsed is not None:
            return int(parsed.timestamp() * 1000)
    except Exception:  # noqa: BLE001
        pass
    return None


def _coerce_timeout(value: Any, default: float = _DEFAULT_TIMEOUT) -> float:
    try:
        number = float(value) if value is not None else float(default)
    except (TypeError, ValueError):
        number = float(default)
    if not math.isfinite(number) or number <= 0:
        number = float(default)
    return max(0.05, min(number, 60.0))


@dataclass
class WorkBuddyModel:
    id: str
    name: str
    region: str
    description: str = ""
    credit_multiplier: float | None = None
    is_free: bool = False
    promo_label: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class WorkBuddyCreditPackage:
    name: str
    remain: float
    size: float
    monthly: bool = False
    expires_at_ms: int | None = None
    refresh_at_ms: int | None = None


@dataclass
class WorkBuddyCredits:
    region: str
    account_id: str
    total: float
    packages: list[WorkBuddyCreditPackage]
    expiring_soon: bool = False
    nearest_expiry_ms: int | None = None
    resetting_soon: bool = False
    nearest_reset_ms: int | None = None
    fetched_at_ms: int = 0
    expiring_amount: float = 0.0
    resetting_amount: float = 0.0


@dataclass
class WorkBuddyChatResult:
    text: str
    finish_reason: str
    timed_out: bool = False
    first_token_seconds: float | None = None
    elapsed_seconds: float = 0.0
    attempts: int = 1
    cancelled: bool = False
    reasoning_text: str = ""
    usage_credit: float | None = None
    usage: dict = field(default_factory=dict)
    model: str = ""
    wrote_back_vault: bool = False


@dataclass
class WorkBuddyAccountInfo:
    region: str
    account_id: str
    uid: str = ""
    nickname: str = ""
    display_name: str = ""
    domain: str = ""
    expires_at: int = 0
    refresh_expires_at: int = 0
    source: str = "copy"
    vault_path: str = ""

    @property
    def label(self) -> str:
        return self.nickname or self.display_name or self.account_id[:8]


@dataclass
class WorkBuddyOAuthStart:
    login_id: str
    auth_url: str
    expires_at_ms: int
    expires_in: int
    region: str = "cn"


@dataclass
class WorkBuddyOAuthPoll:
    done: bool
    account_id: str = ""
    account_name: str = ""
    account: WorkBuddyAccountInfo | None = None


@dataclass
class _Account:
    region: str
    account_id: str
    uid: str = ""
    nickname: str = ""
    display_name: str = ""
    domain: str = ""
    auth: dict = field(default_factory=dict)
    source: str = "copy"
    vault_path: str = ""

    @property
    def access_token(self) -> str:
        value = self.auth.get("accessToken")
        return value if isinstance(value, str) else ""

    @property
    def refresh_token(self) -> str:
        value = self.auth.get("refreshToken")
        return value if isinstance(value, str) else ""

    @property
    def enterprise_id(self) -> str:
        return _first_id(self.auth.get("enterpriseId"), self.auth.get("enterprise_id"))

    @property
    def label(self) -> str:
        return self.nickname or self.display_name or self.account_id[:8]


def _normalize_region(value: Any, default: str = "cn") -> str:
    text = value.strip().lower() if isinstance(value, str) else ""
    if text in ("cn", "global"):
        return text
    return default


def _region_of_domain(domain: Any) -> str:
    text = _text(domain).lower().strip(".")
    if text in ("workbuddy.ai", "codebuddy.ai") or text.endswith(".workbuddy.ai") or text.endswith(".codebuddy.ai"):
        return "global"
    return "cn"


def _global_base_for_domain(domain: Any) -> str:
    text = _text(domain).lower().strip(".")
    if text in ("codebuddy.ai",) or text.endswith(".codebuddy.ai"):
        return "https://www.codebuddy.ai"
    return GLOBAL_BASE


def _chat_base(region: str, domain: str = "") -> str:
    if region == "global":
        return _global_base_for_domain(domain)
    return CN_CHAT_BASE


def _billing_base(region: str, domain: str = "") -> str:
    if region == "global":
        return _global_base_for_domain(domain)
    return CN_BILLING_BASE


def _origin_referer(region: str, domain: str = "") -> str:
    if region == "global":
        return _global_base_for_domain(domain)
    return CN_BILLING_BASE


def _normalize_auth(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise ConfigError("WorkBuddy 账号令牌数据格式无效。", code="workbuddy_invalid_accounts")
    auth = copy.deepcopy(dict(raw))
    for token_key in ("accessToken", "refreshToken"):
        value = auth.get(token_key)
        if value is None:
            auth[token_key] = ""
        elif not isinstance(value, str):
            raise ConfigError("WorkBuddy 账号令牌格式无效。", code="workbuddy_invalid_accounts")
        else:
            auth[token_key] = value.strip()
    for time_key in ("expiresAt", "refreshExpiresAt", "lastRefreshTime"):
        if time_key in auth:
            seconds = _to_seconds(auth.get(time_key))
            auth[time_key] = seconds if seconds is not None else 0
    if "domain" in auth:
        auth["domain"] = _text(auth.get("domain"))
    for ent_key in ("enterpriseId", "enterprise_id"):
        if ent_key in auth and not _id_text(auth.get(ent_key)):
            auth[ent_key] = ""
    return auth


def _account_from_dsh(
    obj: Any,
    *,
    region_hint: str | None = None,
    source: str = "vault",
    vault_path: str = "",
    fallback_account_id: str = "",
) -> _Account:
    if not isinstance(obj, Mapping):
        raise ConfigError("WorkBuddy 账号文件内容格式无效。", code="workbuddy_invalid_account_file")
    if "version" in obj and obj.get("version") != 1:
        raise ConfigError("WorkBuddy 账号文件版本不受支持（需要 version=1）。", code="workbuddy_invalid_account_file")
    auth_raw = obj.get("auth")
    if not isinstance(auth_raw, Mapping):
        raise ConfigError("WorkBuddy 账号文件缺少有效的 auth 数据。", code="workbuddy_invalid_account_file")
    try:
        auth = _normalize_auth(auth_raw)
    except ConfigError as exc:
        raise ConfigError(exc.message, code="workbuddy_invalid_account_file") from None
    if not auth.get("accessToken") and not auth.get("refreshToken"):
        raise ConfigError("WorkBuddy 账号文件缺少访问令牌或刷新令牌。", code="workbuddy_invalid_account_file")

    account_top = obj.get("account") if isinstance(obj.get("account"), Mapping) else {}
    account_id = _first_id(
        obj.get("accountId"),
        obj.get("account_id"),
        account_top.get("accountId"),
        account_top.get("account_id"),
        fallback_account_id,
    )
    if not account_id:
        raise ConfigError("WorkBuddy 账号文件缺少 accountId。", code="workbuddy_invalid_account_file")

    domain = _first_text(auth.get("domain"), obj.get("domain"), account_top.get("domain"))
    region = _normalize_region(region_hint, default="")
    if not region:
        region = _normalize_region(obj.get("region"), default="")
    if not region:
        region = _region_of_domain(domain)

    uid = _first_id(account_top.get("uid"), obj.get("uid"), obj.get("uin"), account_top.get("uin"))
    nickname = _first_text(account_top.get("nickname"), obj.get("nickname"))
    display_name = _first_text(
        account_top.get("displayName"),
        account_top.get("display_name"),
        obj.get("displayName"),
        obj.get("display_name"),
    )
    enterprise_id = _first_id(
        account_top.get("enterpriseId"),
        obj.get("enterpriseId"),
        auth.get("enterpriseId"),
        auth.get("enterprise_id"),
    )
    if enterprise_id:
        auth["enterpriseId"] = enterprise_id
    if domain and not _text(auth.get("domain")):
        auth["domain"] = domain

    return _Account(
        region=region,
        account_id=account_id,
        uid=uid,
        nickname=nickname,
        display_name=display_name,
        domain=domain,
        auth=auth,
        source="vault" if source == "vault" else "copy",
        vault_path=vault_path,
    )


def _account_from_bundle_entry(entry: Any) -> _Account:
    if not isinstance(entry, Mapping):
        raise ConfigError("WorkBuddy 账号导出数据包含无效条目。", code="workbuddy_invalid_accounts")
    auth_raw = entry.get("auth")
    if isinstance(auth_raw, Mapping) and not isinstance(entry.get("account"), Mapping):
        account_id = _first_id(entry.get("account_id"), entry.get("accountId"))
        if not account_id:
            raise ConfigError("WorkBuddy 账号导出数据缺少 account_id。", code="workbuddy_invalid_accounts")
        try:
            auth = _normalize_auth(auth_raw)
        except ConfigError as exc:
            raise ConfigError(exc.message, code="workbuddy_invalid_accounts") from None
        if not auth.get("accessToken") and not auth.get("refreshToken"):
            raise ConfigError("WorkBuddy 账号导出数据缺少账号令牌。", code="workbuddy_invalid_accounts")
        domain = _first_text(auth.get("domain"), entry.get("domain"))
        region = _normalize_region(entry.get("region"), default="")
        if not region:
            region = _region_of_domain(domain)
        enterprise_id = _first_id(
            entry.get("enterpriseId"),
            entry.get("enterprise_id"),
            auth.get("enterpriseId"),
            auth.get("enterprise_id"),
        )
        if enterprise_id:
            auth["enterpriseId"] = enterprise_id
        if domain and not _text(auth.get("domain")):
            auth["domain"] = domain
        return _Account(
            region=region,
            account_id=account_id,
            uid=_first_id(entry.get("uid"), entry.get("uin")),
            nickname=_first_text(entry.get("nickname")),
            display_name=_first_text(entry.get("display_name"), entry.get("displayName")),
            domain=domain,
            auth=auth,
            source="copy",
            vault_path="",
        )
    try:
        return _account_from_dsh(
            entry,
            source="copy",
            vault_path="",
        )
    except ConfigError as exc:
        raise ConfigError(exc.message, code="workbuddy_invalid_accounts") from None


def _parse_accounts_bundle(payload: Any) -> list[_Account]:
    if not isinstance(payload, Mapping):
        raise ConfigError("WorkBuddy 账号导出数据格式无效。", code="workbuddy_invalid_accounts")
    if "version" in payload and payload.get("version") != 1:
        raise ConfigError("WorkBuddy 账号导出数据版本不受支持（需要 version=1）。", code="workbuddy_invalid_accounts")
    entries = payload.get("accounts")
    if not isinstance(entries, list):
        raise ConfigError("WorkBuddy 账号导出数据缺少 accounts 列表。", code="workbuddy_invalid_accounts")
    result: list[_Account] = []
    for entry in entries:
        result.append(_account_from_bundle_entry(entry))
    return result


def validate_accounts_payload(payload: Any) -> None:
    """校验导出/导入的 WorkBuddy 账号包；不写文件。"""
    _parse_accounts_bundle(payload)


def _account_info(account: _Account) -> WorkBuddyAccountInfo:
    return WorkBuddyAccountInfo(
        region=account.region,
        account_id=account.account_id,
        uid=account.uid,
        nickname=account.nickname,
        display_name=account.display_name,
        domain=account.domain,
        expires_at=int(account.auth.get("expiresAt") or 0) if not isinstance(account.auth.get("expiresAt"), bool) else 0,
        refresh_expires_at=(
            int(account.auth.get("refreshExpiresAt") or 0)
            if not isinstance(account.auth.get("refreshExpiresAt"), bool)
            else 0
        ),
        source=account.source,
        vault_path=account.vault_path,
    )


class WorkBuddyAccountStore:
    """TeacherHelper 的 DPAPI 加密账号副本。"""

    def __init__(self, storage_root: str | Path) -> None:
        self.root = Path(storage_root)
        self.path = self.root / "workbuddy_accounts.json"
        self._lock = _lock_for_key(_path_text(self.path))

    def load(self) -> list[_Account]:
        with self._lock:
            if not self.path.is_file():
                return []
            try:
                text = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigError(
                    f"无法读取 WorkBuddy 账号存储文件（{exc.__class__.__name__}）。",
                    code="workbuddy_store_io",
                ) from None
            try:
                doc = json.loads(text)
            except Exception as exc:  # noqa: BLE001
                raise ConfigError("WorkBuddy 账号存储文件已损坏，无法解析。", code="workbuddy_store_corrupt") from exc
            if not isinstance(doc, Mapping) or not isinstance(doc.get("accounts"), list):
                raise ConfigError("WorkBuddy 账号存储文件格式无效。", code="workbuddy_store_corrupt")
            entries = doc.get("accounts")
            if entries and not dpapi_available():
                raise ConfigError(
                    "无法读取 WorkBuddy 账号：Windows DPAPI 不可用，无法解密账号令牌。",
                    code="workbuddy_dpapi_unavailable",
                )
            records: list[_Account] = []
            for entry in entries:
                if not isinstance(entry, Mapping):
                    logger.warning("WorkBuddy 账号存储包含无效条目，已跳过。")
                    continue
                region = _normalize_region(entry.get("region"), default="")
                account_id = _id_text(entry.get("account_id"))
                protected = entry.get("secret")
                if not region or not account_id or not isinstance(protected, str) or not protected:
                    logger.warning("WorkBuddy 账号存储条目缺少必要字段，已跳过。")
                    continue
                try:
                    plain = unprotect_secret(protected)
                    auth = _normalize_auth(json.loads(plain))
                except SecretError:
                    logger.warning("WorkBuddy 账号密文无法解密，已跳过：region=%s account=%s", region, account_id)
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "WorkBuddy 账号密文格式无效，已跳过：region=%s account=%s（%s）",
                        region,
                        account_id,
                        exc.__class__.__name__,
                    )
                    continue
                if not auth.get("accessToken") and not auth.get("refreshToken"):
                    logger.warning("WorkBuddy 账号令牌为空，已跳过：region=%s account=%s", region, account_id)
                    continue
                source = _text(entry.get("source")).lower()
                if source not in ("vault", "copy", "oauth"):
                    source = "copy"
                records.append(
                    _Account(
                        region=region,
                        account_id=account_id,
                        uid=_id_text(entry.get("uid")),
                        nickname=_text(entry.get("nickname")),
                        display_name=_text(entry.get("display_name")),
                        domain=_text(entry.get("domain")),
                        auth=auth,
                        source=source,
                        vault_path=_text(entry.get("vault_path")) if source != "oauth" else "",
                    )
                )
            return records

    def save(self, accounts: list[_Account]) -> None:
        serialized: list[dict] = []
        for account in accounts:
            try:
                plain = json.dumps(account.auth, ensure_ascii=False, separators=(",", ":"))
                protected = protect_secret(plain)
            except SecretError as exc:
                raise ConfigError(
                    "无法保存 WorkBuddy 账号：Windows DPAPI 不可用，无法加密账号令牌。",
                    code="workbuddy_dpapi_unavailable",
                ) from exc
            except Exception as exc:  # noqa: BLE001
                raise ConfigError(
                    f"无法加密 WorkBuddy 账号令牌（{exc.__class__.__name__}）。",
                    code="workbuddy_dpapi_unavailable",
                ) from exc
            serialized.append(
                {
                    "region": account.region,
                    "account_id": account.account_id,
                    "uid": account.uid,
                    "nickname": account.nickname,
                    "display_name": account.display_name,
                    "domain": account.domain,
                    "vault_path": account.vault_path,
                    "source": account.source,
                    "secret": protected,
                }
            )
        payload = {"version": 1, "accounts": serialized}
        with self._lock:
            try:
                _atomic_write_json(self.path, payload)
            except OSError as exc:
                raise ConfigError(
                    f"无法写入 WorkBuddy 账号存储文件（{exc.__class__.__name__}）。",
                    code="workbuddy_store_io",
                ) from None

    def list_accounts(self, vault_dir: str | Path = "", *, auto_import: bool = True) -> list[WorkBuddyAccountInfo]:
        return list_accounts(self.root, vault_dir, auto_import=auto_import)

    def delete_account(self, region: str, account_id: str) -> bool:
        """只删除本地 DPAPI 账号副本（不会写入退出记录，自动导入仍可能恢复）。

        「退出账号」请使用 :func:`logout_account`：它会在删除本地副本的同时
        持久化退出记录，阻止自动导入复活账号。
        """
        region_value = _normalize_region(region, default="")
        account_value = _id_text(account_id)
        with self._lock:
            records = self.load()
            kept = [a for a in records if not (a.region == region_value and a.account_id == account_value)]
            if len(kept) == len(records):
                return False
            self.save(kept)
            return True


class WorkBuddyLogoutStore:
    """持久化「已退出 WorkBuddy 账号」列表，阻止自动导入把账号复活。

    记录保存在数据目录下的 ``workbuddy_logout.json``，只包含区域、账号 ID
    与退出时间，不保存任何令牌或其他敏感信息。记录文件缺失或损坏时优雅
    降级为空列表并记录 warning，不影响应用启动和其他账号读取。
    """

    VERSION = 1

    def __init__(self, storage_root: str | Path) -> None:
        self.root = Path(storage_root)
        self.path = self.root / "workbuddy_logout.json"
        self._lock = _lock_for_key(_path_text(self.path))

    def load(self) -> list[dict[str, str]]:
        with self._lock:
            return self._load_unlocked()

    def _load_unlocked(self) -> list[dict[str, str]]:
        if not self.path.is_file():
            return []
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "无法读取 WorkBuddy 退出账号记录，已按空列表处理（%s）。",
                exc.__class__.__name__,
            )
            return []
        try:
            doc = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "WorkBuddy 退出账号记录文件已损坏，已按空列表处理（%s）。",
                exc.__class__.__name__,
            )
            return []
        entries = doc.get("accounts") if isinstance(doc, Mapping) else None
        if not isinstance(entries, list):
            logger.warning("WorkBuddy 退出账号记录文件格式无效，已按空列表处理。")
            return []
        result: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            if not isinstance(entry, Mapping):
                logger.warning("WorkBuddy 退出账号记录包含无效条目，已跳过。")
                continue
            region = _normalize_region(entry.get("region"), default="")
            account_id = _id_text(entry.get("account_id"))
            if not region or not account_id:
                logger.warning("WorkBuddy 退出账号记录条目缺少必要字段，已跳过。")
                continue
            key = (region, account_id)
            if key in seen:
                continue
            seen.add(key)
            result.append(
                {
                    "region": region,
                    "account_id": account_id,
                    "logged_out_at": _text(entry.get("logged_out_at")),
                }
            )
        return result

    def _save_unlocked(self, entries: list[dict[str, str]]) -> None:
        payload = {
            "version": self.VERSION,
            "accounts": [
                {
                    "region": item["region"],
                    "account_id": item["account_id"],
                    "logged_out_at": item.get("logged_out_at", ""),
                }
                for item in entries
            ],
        }
        try:
            _atomic_write_json(self.path, payload)
        except Exception as exc:  # noqa: BLE001
            raise ConfigError(
                f"无法写入 WorkBuddy 退出账号记录（{exc.__class__.__name__}）。",
                code="workbuddy_logout_io",
            ) from None

    @staticmethod
    def _key(region: Any, account_id: Any) -> tuple[str, str]:
        return (
            _normalize_region(region, default=""),
            _id_text(account_id),
        )

    def contains(self, region: str, account_id: str) -> bool:
        key = self._key(region, account_id)
        if not key[0] or not key[1]:
            return False
        with self._lock:
            return any(
                (item["region"], item["account_id"]) == key
                for item in self._load_unlocked()
            )

    def keys(self) -> set[tuple[str, str]]:
        with self._lock:
            return {
                (item["region"], item["account_id"])
                for item in self._load_unlocked()
            }

    def mark_logged_out(self, region: str, account_id: str) -> bool:
        """记录账号已退出；新增返回 True，已存在或参数无效返回 False。"""
        key = self._key(region, account_id)
        if not key[0] or not key[1]:
            return False
        logged_out_at = (
            datetime.datetime.now(datetime.timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        with self._lock:
            entries = self._load_unlocked()
            if any((item["region"], item["account_id"]) == key for item in entries):
                return False
            entries.append(
                {
                    "region": key[0],
                    "account_id": key[1],
                    "logged_out_at": logged_out_at,
                }
            )
            self._save_unlocked(entries)
            return True

    def remove(self, region: str, account_id: str) -> bool:
        """移除某账号的退出记录；确实删除返回 True。"""
        return self.discard({self._key(region, account_id)}) > 0

    def discard(self, keys: Any) -> int:
        """移除一组 (region, account_id) 的退出记录，返回移除条数。"""
        normalized = {
            (_normalize_region(region, default=""), _id_text(account_id))
            for region, account_id in keys
        }
        normalized = {key for key in normalized if key[0] and key[1]}
        if not normalized:
            return 0
        with self._lock:
            entries = self._load_unlocked()
            if not entries:
                return 0
            kept = [
                item
                for item in entries
                if (item["region"], item["account_id"]) not in normalized
            ]
            removed = len(entries) - len(kept)
            if removed <= 0:
                return 0
            self._save_unlocked(kept)
            return removed


def _merge_accounts(existing: list[_Account], incoming: list[_Account]) -> tuple[list[_Account], int]:
    result = list(existing)
    index = {(a.region, a.account_id): i for i, a in enumerate(result)}
    merged = 0
    for account in incoming:
        key = (account.region, account.account_id)
        pos = index.get(key)
        if pos is not None:
            new = copy.deepcopy(account)
            result[pos] = new
        else:
            index[key] = len(result)
            result.append(copy.deepcopy(account))
        merged += 1
    return result, merged


def _scan_vault_accounts(vault_dir: str | Path) -> list[_Account]:
    vault_root = Path(vault_dir)
    if not vault_root.is_dir():
        return []
    accounts: list[_Account] = []
    for region in ("cn", "global"):
        folder = vault_root / region
        if not folder.is_dir():
            continue
        try:
            entries = list(folder.iterdir())
        except OSError as exc:
            logger.warning("无法遍历 WorkBuddy vault 目录：%s（%s）", folder, exc.__class__.__name__)
            continue
        for path in entries:
            try:
                if path.name.startswith(".") or path.suffix.lower() != ".json" or not path.is_file():
                    continue
            except OSError:
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping) and "version" in raw and raw.get("version") != 1:
                    logger.warning("跳过版本不受支持的 WorkBuddy vault 账号文件：%s", path)
                    continue
                account = _account_from_dsh(
                    raw,
                    region_hint=region,
                    source="vault",
                    vault_path=str(path.resolve()),
                    fallback_account_id=path.stem,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("跳过无法读取的 WorkBuddy vault 账号文件：%s（%s）", path, exc.__class__.__name__)
                continue
            accounts.append(account)
    return accounts


def import_vault_accounts(
    storage_root: str | Path,
    vault_dir: str | Path,
    *,
    explicit: bool = True,
) -> int:
    """从 vault 导入 WorkBuddy 账号。

    ``explicit=True`` 表示用户显式导入（设置页按钮等）：会重新导入所有账号，
    并解除这些账号的「已退出」记录。``explicit=False`` 用于自动导入路径：
    跳过已退出账号，且不会解除退出记录。
    """
    incoming = _scan_vault_accounts(vault_dir)
    if not incoming:
        return 0
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        filtered = incoming
        if not explicit:
            logged_out = logout_store.keys()
            if logged_out:
                filtered = [
                    account
                    for account in incoming
                    if (account.region, account.account_id) not in logged_out
                ]
        if not filtered:
            return 0
        records = store.load()
        merged_records, count = _merge_accounts(records, filtered)
        store.save(merged_records)
        if explicit:
            logout_store.discard(
                {(account.region, account.account_id) for account in filtered}
            )
    return count


def _filter_logged_out(
    records: list[_Account], logged_out: set[tuple[str, str]]
) -> list[_Account]:
    if not logged_out:
        return records
    return [
        account
        for account in records
        if (account.region, account.account_id) not in logged_out
    ]


def list_accounts(
    storage_root: str | Path,
    vault_dir: str | Path,
    *,
    auto_import: bool = True,
) -> list[WorkBuddyAccountInfo]:
    if auto_import and str(vault_dir or "").strip():
        import_vault_accounts(storage_root, vault_dir, explicit=False)
    records = WorkBuddyAccountStore(storage_root).load()
    logged_out = WorkBuddyLogoutStore(storage_root).keys()
    return [
        _account_info(account)
        for account in _filter_logged_out(records, logged_out)
    ]


def import_account_file(storage_root: str | Path, file_path: str | Path) -> list[WorkBuddyAccountInfo]:
    path = Path(file_path)
    if not path.is_file():
        raise ConfigError(f"WorkBuddy 账号文件不存在：{path}", code="workbuddy_invalid_account_file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(
            f"无法读取 WorkBuddy 账号文件（{exc.__class__.__name__}）。",
            code="workbuddy_invalid_account_file",
        ) from None
    try:
        data = json.loads(text)
    except Exception:
        raise ConfigError("WorkBuddy 账号文件不是有效的 JSON。", code="workbuddy_invalid_account_file") from None

    try:
        if isinstance(data, Mapping) and isinstance(data.get("accounts"), list):
            imported = _parse_accounts_bundle(data)
        elif isinstance(data, list):
            imported = [
                _account_from_dsh(item, source="copy", vault_path="")
                for item in data
            ]
        elif isinstance(data, Mapping):
            imported = [
                _account_from_dsh(
                    data,
                    source="copy",
                    vault_path="",
                )
            ]
        else:
            raise ConfigError("WorkBuddy 账号文件内容格式无效。", code="workbuddy_invalid_account_file")
    except ConfigError as exc:
        if exc.code == "workbuddy_invalid_account_file":
            raise
        raise ConfigError(exc.message, code="workbuddy_invalid_account_file") from None

    if not imported:
        return []
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        records = store.load()
        merged_records, _ = _merge_accounts(records, imported)
        store.save(merged_records)
        logout_store.discard(
            {(account.region, account.account_id) for account in imported}
        )
    return [_account_info(account) for account in imported]


def delete_account(storage_root: str | Path, region: str, account_id: str) -> bool:
    """只删除本地 DPAPI 账号副本，不记录退出状态。

    该函数保留原有语义以兼容既有调用与测试；需要持久化「退出账号」并阻止
    vault 自动导入复活时请使用 :func:`logout_account`。
    """
    return WorkBuddyAccountStore(storage_root).delete_account(region, account_id)


def is_account_logged_out(
    storage_root: str | Path, region: str, account_id: str
) -> bool:
    """查询某账号是否已被用户退出（记录在 workbuddy_logout.json）。"""
    return WorkBuddyLogoutStore(storage_root).contains(region, account_id)


def _config_account_id(wb_config: Any) -> str:
    if isinstance(wb_config, Mapping):
        return _id_text(wb_config.get("account_id"))
    return _id_text(getattr(wb_config, "account_id", ""))


def _set_config_account_id(wb_config: Any, value: str) -> None:
    if isinstance(wb_config, dict):
        wb_config["account_id"] = value
    else:
        setattr(wb_config, "account_id", value)


def _clear_config_account_id_for_logout(
    storage_root: str | Path,
    account_id: str,
    *,
    wb_config: Any | None = None,
    config_manager: Any | None = None,
) -> bool:
    """若配置的 workbuddy.account_id 指向被退出账号，则清空回退到自动选择。"""
    if config_manager is not None:
        cfg = getattr(config_manager, "config", None)
        wb = getattr(cfg, "workbuddy", None)
        if wb is None:
            return False
        if _config_account_id(wb) != account_id:
            return False
        _set_config_account_id(wb, "")
        if wb_config is not None and wb_config is not wb:
            if _config_account_id(wb_config) == account_id:
                _set_config_account_id(wb_config, "")
        try:
            config_manager.save()
        except Exception as exc:  # noqa: BLE001
            message = getattr(exc, "message", None)
            if isinstance(message, str) and message.strip():
                raise
            raise ConfigError(
                f"已退出账号，但保存配置失败（{exc.__class__.__name__}）。",
                code="workbuddy_logout_config_io",
            ) from None
        return True
    if wb_config is not None:
        if _config_account_id(wb_config) != account_id:
            return False
        _set_config_account_id(wb_config, "")
        return True
    config_path = Path(storage_root) / "config.json"
    if not config_path.is_file():
        return False
    lock = _lock_for_key(_path_text(config_path))
    with lock:
        try:
            text = config_path.read_text(encoding="utf-8-sig")
            doc = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "读取 WorkBuddy 主页账号配置失败，未清理 account_id（%s）。",
                exc.__class__.__name__,
            )
            return False
        if not isinstance(doc, Mapping):
            return False
        wb_doc = doc.get("workbuddy")
        if not isinstance(wb_doc, Mapping):
            return False
        if _id_text(wb_doc.get("account_id")) != account_id:
            return False
        updated = dict(doc)
        updated_wb = dict(wb_doc)
        updated_wb["account_id"] = ""
        updated["workbuddy"] = updated_wb
        try:
            _atomic_write_json(config_path, updated)
        except Exception as exc:  # noqa: BLE001
            raise ConfigError(
                f"已退出账号，但保存配置失败（{exc.__class__.__name__}）。",
                code="workbuddy_logout_config_io",
            ) from None
    return True


def logout_account(
    storage_root: str | Path,
    region: str,
    account_id: str,
    *,
    wb_config: Any | None = None,
    config_manager: Any | None = None,
) -> bool:
    """退出 WorkBuddy 账号并持久化退出状态。

    依次完成：写入 ``workbuddy_logout.json`` 退出记录、删除本地 DPAPI 账号
    副本、在配置的 ``workbuddy.account_id`` 指向该账号时清空为自动选择。
    退出记录写入失败会抛出 :class:`ConfigError`，不会静默删除本地副本。
    显式重新导入（vault 按钮 / 账号 JSON / 扫码登录）会解除该账号的退出记录，
    而自动导入路径始终跳过已退出账号。

    ``config_manager`` 若提供，会直接清理其内存配置并调用 ``save()``；
    否则若提供 ``wb_config``，仅清理该对象上的 ``account_id``；
    两者都未提供时会尝试更新数据目录下的 ``config.json``。
    """
    region_value = _normalize_region(region, default="")
    account_value = _id_text(account_id)
    if not region_value or not account_value:
        return False
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        newly_marked = logout_store.mark_logged_out(region_value, account_value)
        try:
            records = store.load()
            kept = [
                item
                for item in records
                if not (
                    item.region == region_value
                    and item.account_id == account_value
                )
            ]
            if len(kept) != len(records):
                store.save(kept)
        except Exception:
            if newly_marked:
                try:
                    logout_store.remove(region_value, account_value)
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "回滚 WorkBuddy 退出账号记录失败（%s）。",
                        rollback_exc.__class__.__name__,
                    )
            raise
    _clear_config_account_id_for_logout(
        storage_root,
        account_value,
        wb_config=wb_config,
        config_manager=config_manager,
    )
    return True


def export_accounts_payload(storage_root: str | Path) -> dict:
    records = WorkBuddyAccountStore(storage_root).load()
    logged_out = WorkBuddyLogoutStore(storage_root).keys()
    records = _filter_logged_out(records, logged_out)
    accounts = []
    for account in records:
        accounts.append(
            {
                "region": account.region,
                "account_id": account.account_id,
                "uid": account.uid,
                "nickname": account.nickname,
                "display_name": account.display_name,
                "domain": account.domain,
                "auth": copy.deepcopy(account.auth),
            }
        )
    return {"version": 1, "accounts": accounts}


def import_accounts_payload(storage_root: str | Path, payload: dict) -> int:
    accounts = _parse_accounts_bundle(payload)
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        store.save(accounts)
        logout_store.discard(
            {(account.region, account.account_id) for account in accounts}
        )
    return len(accounts)


def _select_account(records: list[_Account], region: str, account_id: str) -> _Account | None:
    if account_id:
        for account in records:
            if account.region == region and account.account_id == account_id:
                return account
        return None
    for account in records:
        if account.region == region:
            return account
    return None


def _records_for_request(
    storage_root: str | Path,
    wb_config: Any,
    region: str,
    account_id: str,
) -> list[_Account]:
    """读取请求所需账号；本地副本未命中时，从配置 vault 自动导入一次。

    自动导入会跳过已退出账号，返回结果也会过滤掉仍留在本地存储中的已退出
    账号，确保退出后请求路径不会把账号复活。
    """
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        records = _filter_logged_out(store.load(), logout_store.keys())
        if _select_account(records, region, account_id) is not None:
            return records
        vault_dir = _text(_cfg_get(wb_config, "vault_dir", DEFAULT_VAULT_DIR)) or DEFAULT_VAULT_DIR
        try:
            list_accounts(storage_root, vault_dir, auto_import=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "WorkBuddy 自动导入 vault 账号失败（%s），将继续使用本地账号副本。",
                exc.__class__.__name__,
            )
        return _filter_logged_out(store.load(), logout_store.keys())


def _no_account_error() -> LLMError:
    return LLMError(
        "未找到 WorkBuddy 账号，请在设置或账号面板从 vault 导入账号。",
        code="workbuddy_no_account",
        retryable=False,
    )


def _account_not_found_error(region: str, account_id: str) -> LLMError:
    return LLMError(
        f"未找到指定的 WorkBuddy 账号（{region}/{account_id}），请重新选择或从 vault 导入。",
        code="workbuddy_account_not_found",
        retryable=False,
    )


def _resolve_region(region: str | None, wb_config: Any) -> str:
    if region is not None and _normalize_region(region, default="") in ("cn", "global"):
        return _normalize_region(region)
    return _normalize_region(_cfg_get(wb_config, "region", "cn"), default="cn")


def _resolve_account_id(account_id: str | None, wb_config: Any) -> str:
    if account_id is not None:
        return _id_text(account_id)
    return _id_text(_cfg_get(wb_config, "account_id", ""))


def _needs_refresh(account: _Account) -> bool:
    if not account.access_token:
        return bool(account.refresh_token)
    expires = account.auth.get("expiresAt")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool):
        return False
    return float(expires) <= time.time() + _EXPIRY_SKEW_SECONDS


def _default_or_value(value: Any, default: Any = "") -> Any:
    return default if value is None else value


class _Session:
    def __init__(self, account: _Account) -> None:
        self.account = account
        self.refresh_budget = 1
        self.wrote_back_vault = False


def _load_device_state(root: Path) -> dict:
    path = root / "workbuddy_device.json"
    lock = _lock_for_key(_path_text(path))
    with lock:
        state: dict = {}
        loaded_state: dict | None = None
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, Mapping):
                    state = dict(loaded)
                    loaded_state = dict(loaded)
            except Exception as exc:  # noqa: BLE001
                logger.warning("WorkBuddy 设备状态文件无法解析，将重新生成（%s）。", exc.__class__.__name__)
        salt = state.get("salt")
        valid_salt = isinstance(salt, str) and re.fullmatch(r"[0-9a-f]{64}", salt) is not None
        if not valid_salt:
            salt = secrets.token_hex(32)
        conversation_id = state.get("conversation_id")
        valid_conversation = False
        if isinstance(conversation_id, str) and conversation_id:
            try:
                uuid.UUID(conversation_id)
                valid_conversation = True
            except ValueError:
                valid_conversation = False
        if not valid_conversation:
            conversation_id = str(uuid.uuid4())
        state = {"version": 1, "salt": salt, "conversation_id": conversation_id}
        if loaded_state != state:
            try:
                _atomic_write_json(path, state)
            except OSError as exc:
                logger.warning("无法保存 WorkBuddy 设备状态（%s）。", exc.__class__.__name__)
        return state


def _derive_device_id(salt: str, purpose: str, uid: str) -> str:
    if not salt or not uid:
        return ""
    raw = f"{_DEVICE_ID_NAMESPACE}\0{salt}\0{purpose}\0{uid}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:36]


def _legacy_common_headers(region: str, domain: str) -> dict[str, str]:
    origin = _origin_referer(region, domain)
    return {
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": origin,
        "Referer": origin + "/",
        "User-Agent": CLIENT_UA,
    }


def _common_headers(region: str, domain: str) -> dict[str, str]:
    headers = _legacy_common_headers(region, domain)
    headers["X-CodeBuddy-Request"] = "1"
    headers["Accept-Language"] = "en-US" if region == "global" else "zh-CN"
    headers["X-Private-Data"] = "true"
    return headers


def _attribution_headers() -> dict[str, str]:
    return {
        "X-Agent-Purpose": "conversation",
        "X-IDE-Name": "WorkBuddy",
        "X-IDE-Type": "WorkBuddy",
        "X-IDE-Version": APP_VERSION,
        "X-Product": "WorkBuddy",
    }


def _identity_headers(account: _Account, *, with_tenant: bool) -> dict[str, str]:
    headers: dict[str, str] = {}
    uid = account.uid
    enterprise = account.enterprise_id
    domain = account.domain or _text(account.auth.get("domain"))
    if uid:
        headers["X-User-Id"] = uid
    if uid and enterprise:
        headers["X-Enterprise-Id"] = enterprise
        if with_tenant:
            headers["X-Tenant-Id"] = enterprise
    if domain:
        headers["X-Domain"] = domain
    return headers


def _device_headers(account: _Account, device: dict) -> dict[str, str]:
    salt = device.get("salt") if isinstance(device.get("salt"), str) else ""
    uid = account.uid
    headers: dict[str, str] = {}
    if salt and uid:
        machine = _derive_device_id(salt, "machine", uid)
        session = _derive_device_id(salt, "session", uid)
        if machine:
            headers["X-Machine-ID"] = machine
        if session:
            headers["X-Session-ID"] = session
    return headers


def _conversation_headers(device: dict) -> dict[str, str]:
    conversation_id = device.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id:
        conversation_id = str(uuid.uuid4())
    request_id = str(uuid.uuid4())
    message_id = str(uuid.uuid4())
    return {
        "X-Conversation-ID": conversation_id,
        "X-Conversation-Request-ID": request_id,
        "X-Root-Request-ID": request_id,
        "X-Conversation-Message-ID": message_id,
    }


def _chat_headers(account: _Account, device: dict) -> dict[str, str]:
    region = account.region
    domain = account.domain or _text(account.auth.get("domain"))
    headers = _common_headers(region, domain)
    headers["Content-Type"] = "application/json"
    uid = account.uid
    enterprise = account.enterprise_id
    if uid:
        headers["X-User-Id"] = uid
    else:
        headers["X-No-User-Id"] = "1"
    if enterprise:
        headers["X-Enterprise-Id"] = enterprise
    else:
        headers["X-No-Enterprise-Id"] = "1"
    if domain:
        headers["X-Domain"] = domain
    else:
        headers["X-No-Department-Info"] = "1"
    headers.update(_attribution_headers())
    headers.update(_device_headers(account, device))
    headers.update(_conversation_headers(device))
    token = account.access_token
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _refresh_headers(account: _Account, token: str) -> dict[str, str]:
    region = account.region
    domain = account.domain or _text(account.auth.get("domain"))
    headers = _legacy_common_headers(region, domain)
    headers["X-Refresh-Token"] = token
    headers["X-Auth-Refresh-Source"] = "workbuddy"
    if account.enterprise_id:
        headers["X-Enterprise-Id"] = account.enterprise_id
    return headers


def _billing_headers(account: _Account, device: dict) -> dict[str, str]:
    region = account.region
    domain = account.domain or _text(account.auth.get("domain"))
    origin = _origin_referer(region, domain)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": APP_CHANNEL_UA,
        "X-Requested-With": "XMLHttpRequest",
        "X-CodeBuddy-Request": "1",
        "Accept-Language": "en-US" if region == "global" else "zh-CN",
        "Origin": origin,
        "Referer": origin + "/",
    }
    headers.update(_identity_headers(account, with_tenant=True))
    headers.update(_attribution_headers())
    headers.update(_device_headers(account, device))
    return headers


def _catalog_headers_cn(account: _Account) -> dict[str, str]:
    region = account.region
    domain = account.domain or _text(account.auth.get("domain"))
    origin = _origin_referer(region, domain)
    headers = {
        "Accept": "application/json",
        "Origin": origin,
        "Referer": origin + "/",
        "User-Agent": PRODUCT_UA,
    }
    headers.update(_identity_headers(account, with_tenant=True))
    return headers


def _catalog_headers_global(account: _Account, user_agent: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "X-Product": "SaaS",
        "X-Requested-With": "XMLHttpRequest",
        "Connection": "close",
        "User-Agent": user_agent,
    }
    headers.update(_identity_headers(account, with_tenant=True))
    return headers


class _MetaNetworkError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _network_reason(exc: BaseException) -> str:
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒绝"
    if isinstance(exc, socket.gaierror):
        return "无法解析域名"
    if isinstance(exc, ConnectionResetError):
        return "连接被重置"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "请求超时"
    return "网络连接失败"


def _http_request_raw(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host:
        raise _MetaNetworkError("服务地址无效")
    try:
        port = parts.port
    except ValueError:
        raise _MetaNetworkError("服务地址端口无效") from None
    if port is None:
        port = 443 if scheme == "https" else 80
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    deadline = time.monotonic() + timeout
    conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    sock = None
    try:
        conn.connect()
        sock = conn.sock
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _MetaNetworkError("请求超时")
            if sock is not None:
                try:
                    sock.settimeout(max(0.05, remaining))
                except OSError:
                    pass
            try:
                piece = resp.read1(min(65536, _MAX_META_BODY + 1 - total))
            except http.client.IncompleteRead as exc:
                piece = exc.partial
                if not piece:
                    raise _MetaNetworkError("响应中途断开") from None
            if not piece:
                break
            chunks.append(piece)
            total += len(piece)
            if total > _MAX_META_BODY:
                raise _MetaNetworkError("响应内容过大")
        return status, b"".join(chunks)
    except _MetaNetworkError:
        raise
    except (socket.timeout, TimeoutError):
        raise _MetaNetworkError("请求超时") from None
    except ConnectionRefusedError:
        raise _MetaNetworkError("连接被拒绝") from None
    except ConnectionResetError:
        raise _MetaNetworkError("连接被重置") from None
    except socket.gaierror:
        raise _MetaNetworkError("无法解析域名") from None
    except http.client.HTTPException:
        raise _MetaNetworkError("HTTP 响应异常") from None
    except OSError as exc:
        raise _MetaNetworkError(_network_reason(exc)) from None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _error_fields(raw: bytes) -> tuple[int | None, str, dict | None]:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None, "", None
    try:
        obj = json.loads(text)
    except Exception:
        return None, _safe_detail(text), None
    if not isinstance(obj, Mapping):
        return None, "", None
    code = _coerce_code(obj.get("code"))
    msg = _first_text(obj.get("msg"), obj.get("message"), obj.get("detail"))
    err = obj.get("error")
    if isinstance(err, Mapping):
        if code is None:
            code = _coerce_code(err.get("code"))
        if not msg:
            msg = _first_text(err.get("message"), err.get("msg"))
    elif isinstance(err, str) and not msg:
        msg = _text(err)
    return code, _safe_detail(msg), dict(obj)


def _peek_envelope_auth(raw: bytes) -> bool:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        return False
    if not isinstance(obj, Mapping):
        return False
    code = _coerce_code(obj.get("code"))
    if code is None:
        err = obj.get("error")
        if isinstance(err, Mapping):
            code = _coerce_code(err.get("code"))
    return code in (401, 403)


def _map_error(status: int | None, code: int | None, message: str = "") -> LLMError:
    detail = _safe_detail(message)
    if code == 14018 or status == 402:
        return LLMError(
            "WorkBuddy 积分额度不足，请充值或等待积分重置后重试。",
            code="credits_exhausted",
            retryable=False,
        )
    if code == 14003:
        return LLMError("WorkBuddy 模型当前繁忙，请稍后重试。", code="model_busy", retryable=True)
    if code == 11140:
        return LLMError("请求内容未通过 WorkBuddy 内容安全审核，请调整后重试。", code="content_policy", retryable=False)
    if code == 11133:
        return LLMError(
            "WorkBuddy 请求参数无效或模型不可用，请检查模型名称与请求内容。",
            code="invalid_request",
            retryable=False,
        )
    if code in (401, 403) or status in (401, 403):
        return LLMError(
            "WorkBuddy 登录凭证已失效或无权限，请重新登录或刷新账号。",
            code="workbuddy_auth",
            retryable=False,
        )
    if status is not None:
        if status == 404:
            return LLMError(
                "WorkBuddy 接口或模型不存在，请检查模型名称与账号区域配置。",
                code="http_404",
                retryable=False,
            )
        if status == 429:
            return LLMError("WorkBuddy 请求过于频繁，请稍后重试。", code="http_429", retryable=True)
        if status == 408:
            return LLMError("WorkBuddy 请求超时，请稍后重试。", code="http_408", retryable=True)
        if 500 <= status <= 599:
            return LLMError(
                f"WorkBuddy 服务暂时不可用（HTTP {status}），请稍后重试。",
                code=f"http_{status}",
                retryable=True,
            )
        if 400 <= status <= 499:
            suffix = f"（{detail}）" if detail else ""
            return LLMError(
                f"WorkBuddy 请求失败（HTTP {status}），请检查账号配置与请求内容。{suffix}",
                code=f"http_{status}",
                retryable=False,
            )
    if code is not None and code != 0:
        suffix = f"：{detail}" if detail else "。"
        return LLMError(
            f"WorkBuddy 服务返回错误（错误码 {code}）{suffix}",
            code="workbuddy_error",
            retryable=False,
        )
    suffix = f"：{detail}" if detail else "。"
    return LLMError(f"WorkBuddy 服务请求失败{suffix}", code="workbuddy_error", retryable=False)


def _read_envelope(
    raw: bytes,
    *,
    allow_root_data: bool = False,
    include_detail: bool = True,
) -> tuple[Any, dict]:
    code, msg, doc = _error_fields(raw)
    if doc is None:
        raise LLMError("WorkBuddy 服务返回的数据格式无效。", code="invalid_response", retryable=False)
    if code is not None and code != 0:
        raise _map_error(200, code, msg if include_detail else "")
    if "data" in doc:
        data = doc.get("data")
    elif allow_root_data:
        data = doc
    else:
        data = None
    return data, doc


class _MetaAuthRejected(Exception):
    def __init__(self, status: int, code: int | None, msg: str, access_token: str) -> None:
        super().__init__(str(status))
        self.status = status
        self.code = code
        self.msg = msg
        self.access_token = access_token


def _authorized_json_request(
    session: _Session,
    storage_root: Path,
    method: str,
    url: str,
    headers_builder: Callable[[_Account], dict[str, str]],
    body_bytes: bytes | None,
    timeout: float,
) -> bytes:
    refreshed = False

    def perform() -> bytes:
        account = session.account
        headers = dict(headers_builder(account))
        headers["Authorization"] = "Bearer " + account.access_token
        try:
            status, raw = _http_request_raw(method, url, headers, body_bytes, timeout)
        except _MetaNetworkError as exc:
            raise LLMError(
                f"无法连接 WorkBuddy 服务：{exc.message}。",
                code="network",
                retryable=True,
            ) from None
        if 200 <= status < 300:
            if _peek_envelope_auth(raw):
                code, msg, _ = _error_fields(raw)
                raise _MetaAuthRejected(status, code if code is not None else 401, msg, account.access_token)
            first_code, _, _ = _error_fields(raw)
            if first_code in _KNOWN_BUSINESS_CODES:
                raise _map_error(status, first_code, "")
            return raw
        code, msg, _ = _error_fields(raw)
        if code in _KNOWN_BUSINESS_CODES:
            raise _map_error(status, code, msg)
        if status in (401, 403) or code in (401, 403):
            raise _MetaAuthRejected(status, code if code is not None else status, msg, account.access_token)
        raise _map_error(status, code, msg)

    while True:
        try:
            return perform()
        except _MetaAuthRejected as rejected:
            if (
                not refreshed
                and session.refresh_budget > 0
                and session.account.refresh_token
            ):
                refreshed = True
                session.refresh_budget -= 1
                remaining = max(0.2, timeout)
                _refresh_session(
                    storage_root,
                    session,
                    timeout=remaining,
                    failed_access_token=rejected.access_token,
                )
                continue
            if rejected.code in _KNOWN_BUSINESS_CODES:
                raise _map_error(rejected.status, rejected.code, rejected.msg) from None
            if rejected.code not in (None, 0, 401, 403):
                raise _map_error(200, rejected.code, rejected.msg) from None
            raise LLMError(
                "WorkBuddy 登录凭证已失效或无权限，请重新登录或刷新账号。",
                code="workbuddy_auth",
                retryable=False,
            ) from None


def _write_vault_update(path: Path, raw_document: Mapping, new_auth: Mapping, now_ms: int) -> bool:
    updated = copy.deepcopy(dict(raw_document))
    existing_auth = updated.get("auth")
    auth = dict(existing_auth) if isinstance(existing_auth, Mapping) else {}
    for key in (
        "accessToken",
        "refreshToken",
        "expiresAt",
        "refreshExpiresAt",
        "lastRefreshTime",
        "domain",
    ):
        if key in new_auth:
            auth[key] = copy.deepcopy(new_auth.get(key))
    updated["auth"] = auth
    updated["refreshedAtMs"] = int(now_ms)
    lock = _lock_for_key(_path_text(path))
    with lock:
        _atomic_write_json(path, updated)
    return True


def _refresh_session(
    storage_root: Path,
    session: _Session,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    failed_access_token: str | None = None,
) -> None:
    account = session.account
    lock = _lock_for_key(f"{account.region}:{account.account_id}:workbuddy-refresh")
    with lock:
        store = WorkBuddyAccountStore(storage_root)
        try:
            records = store.load()
        except ConfigError:
            raise
        current = _select_account(records, account.region, account.account_id)
        if current is None:
            current = copy.deepcopy(account)
        else:
            current = copy.deepcopy(current)

        if failed_access_token is not None and current.access_token and current.access_token != failed_access_token:
            session.account = current
            return
        if failed_access_token is None and not _needs_refresh(current):
            session.account = current
            return

        if not current.refresh_token:
            if failed_access_token is not None or not current.access_token:
                raise LLMError(
                    "WorkBuddy 账号缺少可用的登录令牌，请重新登录或重新导入账号。",
                    code="workbuddy_auth",
                    retryable=False,
                )
            session.account = current
            return

        pre_refresh_token = current.refresh_token
        domain = current.domain or _text(current.auth.get("domain"))
        url = _chat_base(current.region, domain) + REFRESH_PATH
        headers = _refresh_headers(current, pre_refresh_token)
        try:
            status, raw = _http_request_raw("POST", url, headers, None, _coerce_timeout(timeout))
        except _MetaNetworkError as exc:
            raise LLMError(
                f"刷新 WorkBuddy 登录令牌失败：{_network_reason(exc)}。",
                code="network",
                retryable=True,
            ) from None
        code, _msg, _ = _error_fields(raw)
        if code in _KNOWN_BUSINESS_CODES:
            raise _map_error(status, code, "")
        if status in (401, 403) or code in (401, 403):
            raise LLMError(
                "WorkBuddy 登录凭证已失效，自动刷新失败，请重新登录或从 vault 导入账号。",
                code="workbuddy_auth",
                retryable=False,
            )
        if not (200 <= status < 300):
            raise _map_error(status, code, "")
        data, _doc = _read_envelope(raw, include_detail=False)
        if not isinstance(data, Mapping):
            raise LLMError("WorkBuddy 刷新令牌响应格式无效。", code="invalid_response", retryable=False)
        new_access = data.get("accessToken")
        if not isinstance(new_access, str) or not new_access.strip():
            raise LLMError("WorkBuddy 刷新令牌响应缺少 accessToken。", code="invalid_response", retryable=False)
        now_ms = int(time.time() * 1000)
        now_sec = int(time.time())
        new_auth = copy.deepcopy(current.auth)
        new_auth["accessToken"] = new_access.strip()
        refresh_new = data.get("refreshToken")
        if isinstance(refresh_new, str) and refresh_new.strip():
            new_auth["refreshToken"] = refresh_new.strip()
        expires_in = data.get("expiresIn")
        if (
            isinstance(expires_in, (int, float))
            and not isinstance(expires_in, bool)
            and math.isfinite(float(expires_in))
            and float(expires_in) > 0
        ):
            new_auth["expiresAt"] = now_sec + int(expires_in)
        refresh_expires_in = data.get("refreshExpiresIn")
        if (
            isinstance(refresh_expires_in, (int, float))
            and not isinstance(refresh_expires_in, bool)
            and math.isfinite(float(refresh_expires_in))
            and float(refresh_expires_in) > 0
        ):
            new_auth["refreshExpiresAt"] = now_sec + int(refresh_expires_in)
        new_auth["lastRefreshTime"] = now_sec
        new_domain = data.get("domain")
        if isinstance(new_domain, str) and new_domain.strip():
            new_auth["domain"] = new_domain.strip()
            current.domain = new_domain.strip()
        else:
            new_auth["domain"] = current.domain or _text(current.auth.get("domain"))

        final_account = copy.deepcopy(current)
        final_account.auth = new_auth
        final_account.domain = _first_text(new_auth.get("domain"), current.domain)

        wrote_back = False
        vault_path = current.vault_path if current.source == "vault" else ""
        if vault_path:
            vault_file = Path(vault_path)
            if vault_file.is_file():
                disk_auth_token = None
                disk_doc = None
                disk_account = None
                try:
                    loaded_doc = json.loads(vault_file.read_text(encoding="utf-8"))
                    if isinstance(loaded_doc, Mapping) and (
                        "version" not in loaded_doc or loaded_doc.get("version") == 1
                    ):
                        disk_doc = loaded_doc
                        folder_region = _normalize_region(vault_file.parent.name, default="")
                        disk_account = _account_from_dsh(
                            loaded_doc,
                            region_hint=folder_region or None,
                            source="vault",
                            vault_path=str(vault_file.resolve()),
                            fallback_account_id=vault_file.stem,
                        )
                        disk_auth_token = disk_account.refresh_token
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "无法读取 WorkBuddy vault 账号以进行 CAS 写回：region=%s account=%s（%s）",
                        current.region,
                        current.account_id,
                        exc.__class__.__name__,
                    )
                if disk_account is not None and disk_doc is not None:
                    identity_ok = (
                        disk_account.region == current.region
                        and disk_account.account_id == current.account_id
                        and not (disk_account.uid and current.uid and disk_account.uid != current.uid)
                    )
                    if not identity_ok:
                        logger.warning(
                            "跳过身份不一致的 WorkBuddy vault 文件，不采用也不写回其中令牌：region=%s account=%s",
                            current.region,
                            current.account_id,
                        )
                        final_account.source = "copy"
                        final_account.vault_path = ""
                    elif disk_auth_token == pre_refresh_token:
                        try:
                            wrote_back = _write_vault_update(vault_file, disk_doc, new_auth, now_ms)
                        except OSError as exc:
                            logger.warning(
                                "写入 WorkBuddy vault 令牌失败：region=%s account=%s（%s）",
                                current.region,
                                current.account_id,
                                exc.__class__.__name__,
                            )
                            wrote_back = False
                        final_account = copy.deepcopy(current)
                        final_account.auth = new_auth
                        final_account.domain = _first_text(new_auth.get("domain"), current.domain)
                    else:
                        final_account = copy.deepcopy(disk_account)
                        final_account.source = "vault"
                        final_account.vault_path = str(vault_file.resolve())
                        final_account.region = current.region
                        final_account.account_id = current.account_id
                        if not final_account.domain:
                            final_account.domain = disk_account.domain
                        logger.info(
                            "WorkBuddy vault 账号令牌已被其他进程更新，已采用较新令牌：region=%s account=%s",
                            current.region,
                            current.account_id,
                        )

        record = final_account
        records2 = store.load()
        replaced = False
        for idx, item in enumerate(records2):
            if item.region == record.region and item.account_id == record.account_id:
                records2[idx] = record
                replaced = True
                break
        if not replaced:
            records2.append(record)
        store.save(records2)
        session.account = copy.deepcopy(record)
        session.wrote_back_vault = wrote_back
        logger.info(
            "WorkBuddy 账号令牌已刷新：region=%s account=%s vault_writeback=%s",
            record.region,
            record.account_id,
            wrote_back,
        )


def _oauth_expired_error() -> LLMError:
    return LLMError(
        "登录二维码已过期或已取消，请重新开始。",
        code="oauth_expired",
        retryable=False,
    )


def _oauth_cleanup_locked(now_ms: int) -> None:
    expired = [key for key, item in _OAUTH_SESSIONS.items() if now_ms >= int(item.get("expires_at_ms", 0))]
    for key in expired:
        _OAUTH_SESSIONS.pop(key, None)


def _oauth_is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _oauth_validate_auth_url(auth_url: str, state: str) -> None:
    def invalid() -> LLMError:
        return LLMError("WorkBuddy 扫码登录地址无效。", code="invalid_response", retryable=False)

    if not isinstance(auth_url, str) or not auth_url:
        raise invalid()
    for ch in auth_url:
        if ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise invalid()
    try:
        parts = urlsplit(auth_url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        username = parts.username
        password = parts.password
        _ = parts.port
        query = parts.query
    except ValueError:
        raise invalid() from None
    if scheme not in ("http", "https") or not host:
        raise invalid()
    if username is not None or password is not None:
        raise invalid()

    try:
        base = urlsplit(CN_BILLING_BASE)
        base_scheme = base.scheme.lower()
        base_host = (base.hostname or "").lower()
    except ValueError:
        base_scheme = ""
        base_host = ""
    base_loopback = _oauth_is_loopback_host(base_host)
    target_loopback = _oauth_is_loopback_host(host)
    if not (base_loopback and target_loopback):
        if scheme != "https":
            raise invalid()
        official = host == "codebuddy.cn" or host.endswith(".codebuddy.cn")
        base_allowed = (
            base_scheme == "https"
            and bool(base_host)
            and not base_loopback
            and (host == base_host or host.endswith("." + base_host))
        )
        if not (official or base_allowed):
            raise invalid()

    states = parse_qs(query, keep_blank_values=True).get("state")
    if not isinstance(state, str) or not state or not states or state not in states:
        raise invalid()


def oauth_start(*, timeout: float = 30.0) -> WorkBuddyOAuthStart:
    url = CN_BILLING_BASE + OAUTH_AUTH_STATE_PATH + "?platform=workbuddy"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    try:
        status, raw = _http_request_raw("POST", url, headers, b"{}", _coerce_timeout(timeout, 30.0))
    except _MetaNetworkError as exc:
        raise LLMError(
            f"发起 WorkBuddy 扫码登录失败：{exc.message}。",
            code="network",
            retryable=True,
        ) from None
    if not (200 <= status < 300):
        code, _msg, _ = _error_fields(raw)
        raise _map_error(status, code, "")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception:
        raise LLMError("WorkBuddy 扫码登录响应格式无效。", code="invalid_response", retryable=False) from None
    if not isinstance(doc, Mapping):
        raise LLMError("WorkBuddy 扫码登录响应格式无效。", code="invalid_response", retryable=False)
    envelope_code = _coerce_code(doc.get("code"))
    if envelope_code is not None and envelope_code not in (0, 200):
        raise LLMError(
            f"发起 WorkBuddy 扫码登录失败（错误码 {envelope_code}）。",
            code="oauth_error",
            retryable=False,
        )
    data = doc.get("data") if isinstance(doc.get("data"), Mapping) else doc
    state = _first_id(data.get("state"), doc.get("state"))
    if not state:
        raise LLMError("WorkBuddy 扫码登录响应缺少 state。", code="invalid_response", retryable=False)
    auth_url = _first_text(
        data.get("authUrl"),
        data.get("auth_url"),
        data.get("url"),
        data.get("Url"),
        doc.get("authUrl"),
        doc.get("auth_url"),
        doc.get("url"),
        doc.get("Url"),
    )
    if not auth_url:
        auth_url = f"{CN_BILLING_BASE}/login?state={quote(state, safe='')}"
    _oauth_validate_auth_url(auth_url, state)

    now_ms = int(time.time() * 1000)
    expires_at_ms = now_ms + _OAUTH_EXPIRES_IN * 1000
    login_id = "wbo_" + uuid.uuid4().hex
    with _OAUTH_LOCK:
        _oauth_cleanup_locked(now_ms)
        _OAUTH_SESSIONS[login_id] = {"state": state, "expires_at_ms": expires_at_ms}
    return WorkBuddyOAuthStart(
        login_id=login_id,
        auth_url=auth_url,
        expires_at_ms=expires_at_ms,
        expires_in=_OAUTH_EXPIRES_IN,
        region="cn",
    )


def oauth_cancel(login_id: str) -> bool:
    with _OAUTH_LOCK:
        return _OAUTH_SESSIONS.pop(login_id, None) is not None


def _oauth_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    if number is None or not math.isfinite(number):
        return None
    return number


def _oauth_expiry(data: Mapping, absolute_keys: tuple[str, ...], relative_keys: tuple[str, ...], now_sec: int) -> int:
    for key in absolute_keys:
        number = _oauth_number(data.get(key))
        if number is not None and number > 0:
            if number > 1_000_000_000_000:
                number /= 1000.0
            return int(number)
    for key in relative_keys:
        number = _oauth_number(data.get(key))
        if number is not None and number > 0:
            return now_sec + int(number)
    return 0


def _oauth_profile_request(path: str, access_token: str, domain: str, timeout: float) -> Mapping | None:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    if domain:
        headers["X-Domain"] = domain
    try:
        status, raw = _http_request_raw("GET", CN_BILLING_BASE + path, headers, None, timeout)
    except _MetaNetworkError:
        return None
    if not (200 <= status < 300):
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return doc if isinstance(doc, Mapping) else None


def _oauth_profile_roots(doc: Mapping) -> list[Mapping]:
    roots: list[Mapping] = []
    data = doc.get("data")
    if isinstance(data, Mapping):
        for key in ("account", "user", "properties"):
            value = data.get(key)
            if isinstance(value, Mapping):
                roots.append(value)
        roots.append(data)
    for key in ("account", "user", "properties"):
        value = doc.get(key)
        if isinstance(value, Mapping):
            roots.append(value)
    roots.append(doc)
    return roots


def _oauth_pick_id(roots: list[Mapping], keys: tuple[str, ...]) -> str:
    for root in roots:
        for key in keys:
            value = _id_text(root.get(key))
            if value:
                return value
    return ""


def _oauth_pick_text(roots: list[Mapping], keys: tuple[str, ...]) -> str:
    for root in roots:
        for key in keys:
            value = _text(root.get(key))
            if value:
                return value
    return ""


def _oauth_identity(doc: Mapping) -> dict[str, str]:
    roots = _oauth_profile_roots(doc)
    return {
        "uid": _oauth_pick_id(roots, ("uid", "Uid", "userId", "UserID")),
        "nickname": _oauth_pick_text(roots, ("nickname",)),
        "uin": _oauth_pick_id(roots, ("uin",)),
        "display_name": _oauth_pick_text(roots, ("displayName", "display_name", "name")),
        "enterprise_id": _oauth_pick_id(roots, ("enterpriseId",)),
    }


def _oauth_jwt_payload(token: str) -> Mapping:
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return {}
    encoded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
        doc = json.loads(raw.decode("utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, Mapping) else {}


def _oauth_collect_account(token_data: Mapping, access_token: str, timeout: float) -> _Account:
    domain = _text(token_data.get("domain"))
    profile = _oauth_profile_request(OAUTH_ACCOUNT_PATH, access_token, domain, timeout)
    identity = _oauth_identity(profile) if profile is not None else {}
    if not identity.get("uid"):
        legacy = _oauth_profile_request(OAUTH_LEGACY_ACCOUNT_PATH, access_token, domain, timeout)
        if legacy is not None:
            alt = _oauth_identity(legacy)
            for key, value in alt.items():
                if value and not identity.get(key):
                    identity[key] = value
    if not identity.get("uid"):
        payload = _oauth_jwt_payload(access_token)
        if payload:
            identity["uid"] = _first_id(payload.get("sub"))
            if not identity.get("nickname"):
                identity["nickname"] = _text(payload.get("nickname"))
            if not identity.get("uin"):
                identity["uin"] = _id_text(payload.get("uin"))
            if not identity.get("display_name"):
                identity["display_name"] = _text(payload.get("preferred_username"))

    uid = identity.get("uid", "")
    if not uid:
        raise LLMError(
            "无法识别这个账号：上游没有返回账号资料，登录令牌里也没有可用的身份信息。"
            "这通常是上游资料接口临时异常，请稍后重新登录；如果一直这样，说明这种登录方式不再提供身份信息。",
            code="oauth_identity",
            retryable=False,
        )

    now_sec = int(time.time())
    refresh_token = _text(token_data.get("refreshToken"))
    enterprise_id = _first_id(token_data.get("enterpriseId"), identity.get("enterprise_id"))
    auth_raw = {
        "accessToken": access_token,
        "refreshToken": refresh_token,
        "domain": domain,
        "enterpriseId": enterprise_id,
        "expiresAt": _oauth_expiry(
            token_data, ("expiresAt", "expires_at"), ("expiresIn", "expires_in"), now_sec
        ),
        "refreshExpiresAt": _oauth_expiry(
            token_data,
            ("refreshExpiresAt", "refresh_expires_at"),
            ("refreshExpiresIn", "refresh_expires_in"),
            now_sec,
        ),
        "lastRefreshTime": now_sec,
    }
    try:
        auth = _normalize_auth(auth_raw)
    except ConfigError as exc:
        raise LLMError(exc.message, code="invalid_response", retryable=False) from None

    stable = _first_id(identity.get("uin"), uid, identity.get("nickname")) or "unknown"
    account_id = hashlib.sha256(("workbuddy\0" + stable).encode("utf-8")).hexdigest()[:24]
    return _Account(
        region="cn",
        account_id=account_id,
        uid=uid,
        nickname=identity.get("nickname", ""),
        display_name=identity.get("display_name", ""),
        domain=domain,
        auth=auth,
        source="oauth",
        vault_path="",
    )


def _oauth_save_account(storage_root: str | Path, account: _Account) -> None:
    store = WorkBuddyAccountStore(storage_root)
    logout_store = WorkBuddyLogoutStore(storage_root)
    with store._lock:
        records = store.load()
        replaced = False
        for index, item in enumerate(records):
            if item.region == account.region and item.account_id == account.account_id:
                records[index] = account
                replaced = True
                break
        if not replaced:
            records.append(account)
        store.save(records)
        logout_store.discard({(account.region, account.account_id)})


def oauth_poll(storage_root: str | Path, login_id: str, *, timeout: float = 15.0) -> WorkBuddyOAuthPoll:
    now_ms = int(time.time() * 1000)
    with _OAUTH_LOCK:
        session = _OAUTH_SESSIONS.get(login_id)
        if session is None:
            raise _oauth_expired_error()
        if now_ms >= int(session.get("expires_at_ms", 0)):
            _OAUTH_SESSIONS.pop(login_id, None)
            raise _oauth_expired_error()
        state = session["state"]

    request_timeout = _coerce_timeout(timeout, 15.0)
    url = CN_BILLING_BASE + OAUTH_AUTH_TOKEN_PATH + "?state=" + quote(state, safe="")
    headers = {"Accept": "application/json"}
    try:
        status, raw = _http_request_raw("GET", url, headers, None, request_timeout)
    except _MetaNetworkError as exc:
        raise LLMError(
            f"扫码登录网络请求失败：{exc.message}。",
            code="network",
            retryable=True,
        ) from None
    if status == 429 or status >= 500:
        raise LLMError(
            f"扫码登录服务暂时不可用（HTTP {status}），请稍后重试。",
            code="network",
            retryable=True,
        )
    if not (200 <= status < 300):
        return WorkBuddyOAuthPoll(done=False)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception:
        return WorkBuddyOAuthPoll(done=False)
    if not isinstance(doc, Mapping):
        return WorkBuddyOAuthPoll(done=False)

    code = _coerce_code(doc.get("code"))
    data = doc.get("data") if isinstance(doc.get("data"), Mapping) else doc
    if code not in (0, 200):
        return WorkBuddyOAuthPoll(done=False)
    access_token = _text(data.get("accessToken"))
    if not access_token:
        return WorkBuddyOAuthPoll(done=False)

    with _OAUTH_LOCK:
        popped = _OAUTH_SESSIONS.pop(login_id, None)
    if popped is None:
        raise _oauth_expired_error()

    account = _oauth_collect_account(data, access_token, request_timeout)
    _oauth_save_account(storage_root, account)
    return WorkBuddyOAuthPoll(
        done=True,
        account_id=account.account_id,
        account_name=account.label,
        account=_account_info(account),
    )


def _make_session(
    storage_root: Path,
    wb_config: Any,
    region: str,
    account_id: str,
    timeout: float = _DEFAULT_TIMEOUT,
) -> _Session:
    records = _records_for_request(storage_root, wb_config, region, account_id)
    account = _select_account(records, region, account_id)
    if account is None:
        if account_id:
            raise _account_not_found_error(region, account_id)
        raise _no_account_error()
    session = _Session(account)
    if _needs_refresh(account):
        if account.refresh_token:
            session.refresh_budget -= 1
            _refresh_session(storage_root, session, timeout=timeout)
        elif not account.access_token:
            raise LLMError(
                "WorkBuddy 账号缺少可用的登录令牌，请重新导入账号。",
                code="workbuddy_auth",
                retryable=False,
            )
    return session


def _parse_credit_multiplier(raw: Mapping) -> float | None:
    credits = raw.get("credits")
    if isinstance(credits, str):
        match = re.search(r"x\s*([0-9]*\.?[0-9]+)", credits, re.IGNORECASE)
        if match:
            try:
                value = float(match.group(1))
            except ValueError:
                value = -1.0
            if math.isfinite(value) and value >= 0:
                return value
    candidates = [raw.get("creditMultiplier"), raw.get("credit_multiplier")]
    for value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0:
            return float(value)
    return None


def _promo_labels(data: Mapping) -> dict[str, str]:
    best: dict[str, tuple[float, str]] = {}
    for key in ("modelPromotions", "modelTiers"):
        entries = data.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping) or entry.get("enabled") is False:
                continue
            ids = entry.get("modelIds")
            if not isinstance(ids, list):
                continue
            badge = entry.get("badge")
            if isinstance(badge, Mapping):
                label = _first_text(
                    badge.get("label"),
                    badge.get("labelEn"),
                    badge.get("shortLabel"),
                    badge.get("shortLabelEn"),
                )
            elif isinstance(badge, str):
                label = _text(badge)
            else:
                label = ""
            if not label:
                label = _first_text(
                    entry.get("label"),
                    entry.get("labelEn"),
                    entry.get("shortLabel"),
                    entry.get("shortLabelEn"),
                )
            if not label:
                continue
            priority = entry.get("priority")
            try:
                priority_value = float(priority) if isinstance(priority, (int, float)) and not isinstance(priority, bool) else 0.0
            except (TypeError, ValueError):
                priority_value = 0.0
            for model_id in ids:
                mid = _id_text(model_id)
                if not mid:
                    continue
                current = best.get(mid)
                if current is None or priority_value > current[0]:
                    best[mid] = (priority_value, label)
    return {mid: pair[1] for mid, pair in best.items()}


def _parse_catalog_data(data: Any, region: str) -> list[WorkBuddyModel]:
    models_raw: list = []
    agents = None
    promo_source: Mapping = {}
    if isinstance(data, Mapping):
        if isinstance(data.get("models"), list):
            models_raw = data.get("models")
        agents = data.get("agents")
        promo_source = data
    elif isinstance(data, list):
        models_raw = data
    promotions = _promo_labels(promo_source)
    parsed: dict[str, WorkBuddyModel] = {}
    order: list[str] = []
    for raw in models_raw:
        if not isinstance(raw, Mapping):
            continue
        if raw.get("disabled") is True:
            continue
        mid = _id_text(raw.get("id"))
        if not mid:
            continue
        invalid_limits = False
        for limit_key in ("maxInputTokens", "maxOutputTokens"):
            if limit_key in raw:
                value = raw.get(limit_key)
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and (not math.isfinite(float(value)) or float(value) <= 0)
                ):
                    invalid_limits = True
        if invalid_limits:
            continue
        if mid in parsed:
            continue
        multiplier = _parse_credit_multiplier(raw)
        name = _text(raw.get("name")) or mid
        description = _first_text(
            raw.get("description"),
            raw.get("descriptionZh"),
            raw.get("descriptionEn"),
        )
        promo = _first_text(raw.get("promoLabel"), raw.get("promo_label")) or promotions.get(mid, "")
        parsed[mid] = WorkBuddyModel(
            id=mid,
            name=name,
            region=region,
            description=description,
            credit_multiplier=multiplier,
            is_free=multiplier is not None and multiplier == 0.0,
            promo_label=promo,
            raw=copy.deepcopy(dict(raw)),
        )
        order.append(mid)

    selected_ids: list[str] = []
    if isinstance(agents, list):
        for agent in agents:
            if not isinstance(agent, Mapping) or _text(agent.get("name")) != "cli":
                continue
            agent_models = agent.get("models")
            if isinstance(agent_models, list):
                ids = [_id_text(item) for item in agent_models if _id_text(item)]
                if ids:
                    selected_ids = ids
                    break
    if not selected_ids:
        selected_ids = order
    result: list[WorkBuddyModel] = []
    seen: set[str] = set()
    for mid in selected_ids:
        model = parsed.get(mid)
        if model is None or mid in seen:
            continue
        seen.add(mid)
        result.append(model)
    return result


def _catalog_url(region: str, account: _Account, path: str) -> str:
    return _chat_base(region, account.domain) + path


def _read_catalog_from_url(
    session: _Session,
    storage_root: Path,
    url: str,
    headers_builder: Callable[[_Account], dict[str, str]],
    timeout: float,
    region: str,
) -> list[WorkBuddyModel]:
    raw = _authorized_json_request(session, storage_root, "GET", url, headers_builder, None, timeout)
    data, doc = _read_envelope(raw, allow_root_data=True)
    if data is None:
        data = doc
    return _parse_catalog_data(data, region)


def _fetch_catalog_remote(storage_root: Path, session: _Session, region: str, timeout: float) -> list[WorkBuddyModel]:
    account = session.account
    domain = account.domain or _text(account.auth.get("domain"))
    if region == "global":
        base = _global_base_for_domain(domain)
        url = base + GLOBAL_CONFIG_PATH
        cli_models: list[WorkBuddyModel] | None = None
        app_models: list[WorkBuddyModel] | None = None
        cli_error: LLMError | None = None
        app_error: LLMError | None = None
        try:
            data, _doc = _read_envelope(
                _authorized_json_request(
                    session,
                    storage_root,
                    "GET",
                    url,
                    lambda acct: _catalog_headers_global(acct, CATALOG_CLI_UA),
                    None,
                    timeout,
                ),
                allow_root_data=True,
            )
            cli_models = _parse_catalog_data(data, region)
        except LLMError as exc:
            if exc.code == "workbuddy_auth":
                raise
            cli_error = exc
        try:
            data, _doc = _read_envelope(
                _authorized_json_request(
                    session,
                    storage_root,
                    "GET",
                    url,
                    lambda acct: _catalog_headers_global(acct, APP_CHANNEL_UA),
                    None,
                    timeout,
                ),
                allow_root_data=True,
            )
            app_models = _parse_catalog_data(data, region)
        except LLMError as exc:
            if exc.code == "workbuddy_auth":
                raise
            app_error = exc
        if cli_models is None and app_models is None:
            raise app_error or cli_error or LLMError(
                "WorkBuddy 模型目录获取失败，请稍后重试。",
                code="catalog_failed",
                retryable=False,
            )
        if cli_models is None:
            return app_models or []
        if app_models is None:
            return cli_models
        merged = list(cli_models)
        index = {model.id: idx for idx, model in enumerate(merged)}
        for model in app_models:
            pos = index.get(model.id)
            if pos is None:
                index[model.id] = len(merged)
                merged.append(model)
            elif not merged[pos].promo_label and model.promo_label:
                merged[pos].promo_label = model.promo_label
        return merged

    chat_base = CN_CHAT_BASE
    headers_cn = lambda acct: _catalog_headers_cn(acct)
    first_error: LLMError | None = None
    try:
        models = _read_catalog_from_url(
            session,
            storage_root,
            chat_base + GLOBAL_CONFIG_PATH,
            headers_cn,
            timeout,
            region,
        )
        if models:
            return models
    except LLMError as exc:
        first_error = exc
    try:
        models = _read_catalog_from_url(
            session,
            storage_root,
            chat_base + MODELS_CATALOG_PATH,
            headers_cn,
            timeout,
            region,
        )
        if models:
            return models
        fallback_error: LLMError | None = LLMError(
            "WorkBuddy 模型目录为空，请稍后重试或检查账号权限。",
            code="catalog_empty",
            retryable=False,
        )
    except LLMError as exc:
        fallback_error = exc
    if fallback_error.code == "workbuddy_auth" or (first_error is not None and first_error.code == "workbuddy_auth"):
        raise fallback_error if fallback_error.code == "workbuddy_auth" else first_error
    if first_error is not None and first_error.code == "network" and fallback_error.code != "network":
        raise fallback_error or first_error
    raise fallback_error


def _catalog_cache_path(storage_root: Path, region: str) -> Path:
    return Path(storage_root) / "cache" / f"workbuddy_catalog_{region}.json"


def _load_catalog_cache(path: Path, region: str) -> tuple[list[WorkBuddyModel], int] | None:
    if not path.is_file():
        return None
    lock = _lock_for_key(_path_text(path))
    try:
        with lock:
            doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("WorkBuddy 模型目录缓存无法读取（%s）。", exc.__class__.__name__)
        return None
    if not isinstance(doc, Mapping) or not isinstance(doc.get("models"), list):
        logger.warning("WorkBuddy 模型目录缓存格式无效，已忽略。")
        return None
    fetched = doc.get("fetched_at_ms")
    if not isinstance(fetched, (int, float)) or isinstance(fetched, bool) or not math.isfinite(float(fetched)):
        return None
    models: list[WorkBuddyModel] = []
    seen: set[str] = set()
    for item in doc.get("models"):
        if not isinstance(item, Mapping):
            continue
        mid = _id_text(item.get("id"))
        if not mid or mid in seen:
            continue
        multiplier = item.get("credit_multiplier")
        if not isinstance(multiplier, (int, float)) or isinstance(multiplier, bool) or not math.isfinite(float(multiplier)):
            multiplier = None
        else:
            multiplier = float(multiplier)
        raw = item.get("raw")
        models.append(
            WorkBuddyModel(
                id=mid,
                name=_text(item.get("name")) or mid,
                region=region,
                description=_text(item.get("description")),
                credit_multiplier=multiplier,
                is_free=multiplier is not None and multiplier == 0.0,
                promo_label=_text(item.get("promo_label")),
                raw=copy.deepcopy(dict(raw)) if isinstance(raw, Mapping) else {},
            )
        )
        seen.add(mid)
    return models, int(fetched)


def _save_catalog_cache(path: Path, region: str, models: list[WorkBuddyModel], fetched_at_ms: int) -> None:
    payload = {
        "version": 1,
        "region": region,
        "fetched_at_ms": int(fetched_at_ms),
        "models": [
            {
                "id": model.id,
                "name": model.name,
                "description": model.description,
                "credit_multiplier": model.credit_multiplier,
                "is_free": model.is_free,
                "promo_label": model.promo_label,
                "raw": model.raw,
            }
            for model in models
        ],
    }
    lock = _lock_for_key(_path_text(path))
    try:
        with lock:
            _atomic_write_json(path, payload)
    except OSError as exc:
        logger.warning("无法写入 WorkBuddy 模型目录缓存（%s）。", exc.__class__.__name__)


def _catalog_is_fresh(fetched_at_ms: int, wb_config: Any) -> bool:
    hours = _cfg_get(wb_config, "catalog_refresh_hours", 6.0)
    try:
        value = float(hours)
    except (TypeError, ValueError):
        value = 6.0
    if not math.isfinite(value) or value <= 0:
        value = 6.0
    value = max(1.0, min(24.0, value))
    age_ms = int(time.time() * 1000) - int(fetched_at_ms)
    return age_ms < int(value * 3600 * 1000)


def fetch_catalog(
    storage_root: str | Path,
    wb_config: Any,
    llm_config: Any,
    *,
    region: str | None = None,
    account_id: str | None = None,
    force: bool = False,
    timeout: float | None = None,
) -> list[WorkBuddyModel]:
    root = Path(storage_root)
    region_value = _resolve_region(region, wb_config)
    account_value = _resolve_account_id(account_id, wb_config)
    records = _records_for_request(root, wb_config, region_value, account_value)
    record = _select_account(records, region_value, account_value)
    if record is None:
        if account_value:
            raise _account_not_found_error(region_value, account_value)
        raise _no_account_error()
    cache_path = _catalog_cache_path(root, region_value)
    cached = _load_catalog_cache(cache_path, region_value)
    if not force and cached is not None and cached[0] and _catalog_is_fresh(cached[1], wb_config):
        return cached[0]

    timeout_value = _coerce_timeout(timeout, _DEFAULT_TIMEOUT)
    session = _make_session(root, wb_config, region_value, record.account_id, timeout_value)
    try:
        models = _fetch_catalog_remote(root, session, region_value, timeout_value)
    except LLMError as exc:
        if exc.code != "workbuddy_auth" and exc.retryable and exc.code != "credits_exhausted":
            stale = _load_catalog_cache(cache_path, region_value)
            if stale is not None and stale[0]:
                logger.warning(
                    "WorkBuddy 模型目录刷新失败，已回退到缓存目录：region=%s（%s）",
                    region_value,
                    exc.message,
                )
                return stale[0]
        raise
    if not models:
        raise LLMError(
            "WorkBuddy 模型目录为空，请稍后重试或检查账号权限。",
            code="catalog_empty",
            retryable=False,
        )
    _save_catalog_cache(cache_path, region_value, models, int(time.time() * 1000))
    return models


def _precise_field(account: Mapping, key: str) -> float:
    precise_key = key + "Precise"
    if precise_key in account:
        value = account.get(precise_key)
        if isinstance(value, str) and value.strip():
            try:
                number = float(value.strip())
            except ValueError:
                number = None
            if number is not None and math.isfinite(number):
                return number
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number):
                return number
    value = account.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if math.isfinite(number):
            return number
    return 0.0


def _monthly_at_risk(packages: list[WorkBuddyCreditPackage], now_ms: int) -> tuple[float, int | None]:
    amount = 0.0
    earliest: int | None = None
    for package in packages:
        if not package.monthly or package.remain <= 0 or package.refresh_at_ms is None:
            continue
        delta = int(package.refresh_at_ms) - now_ms
        if 0 < delta <= _EXPIRING_SOON_MS:
            amount += package.remain
            if earliest is None or package.refresh_at_ms < earliest:
                earliest = package.refresh_at_ms
    return amount, earliest


def _parse_credits_data(data: Any, region: str, account_id: str, now_ms: int) -> WorkBuddyCredits:
    raw_accounts: list = []
    if isinstance(data, Mapping):
        response = data.get("Response")
        if isinstance(response, Mapping):
            payload = response.get("Data")
            if isinstance(payload, Mapping) and isinstance(payload.get("Accounts"), list):
                raw_accounts = payload.get("Accounts")
    packages: list[WorkBuddyCreditPackage] = []
    total = 0.0
    expiring_amount = 0.0
    nearest_expiry: int | None = None
    for raw in raw_accounts:
        if not isinstance(raw, Mapping):
            continue
        unit_value = raw.get("CapacityUnit")
        unit = unit_value.strip().lower() if isinstance(unit_value, str) else ""
        if unit:
            if unit not in ("credits", "credit"):
                continue
        else:
            sub_product = raw.get("SubProductCode")
            if isinstance(sub_product, str) and "resource_points" in sub_product.lower():
                continue
        capacity_type = raw.get("CapacityType")
        monthly = False
        if isinstance(capacity_type, (int, float, str)) and not isinstance(capacity_type, bool):
            try:
                monthly = math.isfinite(float(capacity_type)) and float(capacity_type) == 4.0
            except (TypeError, ValueError):
                monthly = False
        if "CycleCapacityRemain" in raw or "CycleCapacityRemainPrecise" in raw:
            remain = _precise_field(raw, "CycleCapacityRemain")
        else:
            remain = _precise_field(raw, "CapacityRemain")
        if remain < 0:
            remain = 0.0
        cycle_end = _date_ms(raw.get("CycleEndTime"))
        if monthly:
            expires_at = None
            refresh_at = cycle_end + 1000 if cycle_end is not None else None
        else:
            expired = _date_ms(raw.get("ExpiredTime"))
            expires_at = expired if expired is not None else cycle_end
            refresh_at = None
            if remain <= 0:
                continue
            if expires_at is not None and expires_at <= now_ms:
                continue
        size = _precise_field(raw, "CycleCapacitySize") or _precise_field(raw, "CapacitySize")
        package_name = raw.get("PackageName")
        if not isinstance(package_name, str) or not package_name:
            package_name = "(unnamed)"
        package = WorkBuddyCreditPackage(
            name=package_name,
            remain=float(remain),
            size=float(size),
            monthly=monthly,
            expires_at_ms=expires_at,
            refresh_at_ms=refresh_at,
        )
        packages.append(package)
        total += remain
        if expires_at is not None:
            if nearest_expiry is None or expires_at < nearest_expiry:
                nearest_expiry = expires_at
            if expires_at - now_ms <= _EXPIRING_SOON_MS:
                expiring_amount += remain
    reset_amount, nearest_reset = _monthly_at_risk(packages, now_ms)
    return WorkBuddyCredits(
        region=region,
        account_id=account_id,
        total=float(total),
        packages=packages,
        expiring_soon=expiring_amount > 0.0,
        nearest_expiry_ms=nearest_expiry,
        resetting_soon=reset_amount > 0.0,
        nearest_reset_ms=nearest_reset,
        fetched_at_ms=int(now_ms),
        expiring_amount=float(expiring_amount),
        resetting_amount=float(reset_amount),
    )


def fetch_credits(
    storage_root: str | Path,
    wb_config: Any,
    llm_config: Any,
    *,
    region: str | None = None,
    account_id: str | None = None,
    timeout: float | None = None,
) -> WorkBuddyCredits:
    root = Path(storage_root)
    region_value = _resolve_region(region, wb_config)
    account_value = _resolve_account_id(account_id, wb_config)
    records = _records_for_request(root, wb_config, region_value, account_value)
    record = _select_account(records, region_value, account_value)
    if record is None:
        if account_value:
            raise _account_not_found_error(region_value, account_value)
        raise _no_account_error()
    if record.enterprise_id:
        raise LLMError(
            "暂不支持查询企业 WorkBuddy 账号的积分余额，请使用个人账号或前往官方客户端查看。",
            code="workbuddy_enterprise_unsupported",
            retryable=False,
        )
    timeout_value = _coerce_timeout(timeout, _DEFAULT_TIMEOUT)
    session = _make_session(root, wb_config, region_value, record.account_id, timeout_value)
    if session.account.enterprise_id:
        raise LLMError(
            "暂不支持查询企业 WorkBuddy 账号的积分余额，请使用个人账号或前往官方客户端查看。",
            code="workbuddy_enterprise_unsupported",
            retryable=False,
        )
    device = _load_device_state(root)
    now_dt = datetime.datetime.now()
    end_dt = now_dt + datetime.timedelta(milliseconds=_BILLING_RANGE_MS)
    body = {
        "PageNumber": 1,
        "PageSize": 100,
        "ProductCode": "p_tcaca",
        "Status": [0, 3],
        "PackageEndTimeRangeBegin": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "PackageEndTimeRangeEnd": end_dt.strftime("%Y-%m-%d %H:%M:%S"),
    }
    body_bytes = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    account = session.account
    domain = account.domain or _text(account.auth.get("domain"))
    url = _billing_base(account.region, domain) + BILLING_PATH
    raw = _authorized_json_request(
        session,
        root,
        "POST",
        url,
        lambda acct: _billing_headers(acct, device),
        body_bytes,
        timeout_value,
    )
    data, _doc = _read_envelope(raw, allow_root_data=True)
    if not (isinstance(data, Mapping) and isinstance(data.get("Response"), Mapping)) and isinstance(
        _doc.get("Response"), Mapping
    ):
        data = _doc
    return _parse_credits_data(data, session.account.region, session.account.account_id, int(time.time() * 1000))


class _StreamAuthRejected(Exception):
    def __init__(self, status: int, code: int | None, msg: str, access_token: str) -> None:
        super().__init__(str(status))
        self.status = status
        self.code = code
        self.msg = msg
        self.access_token = access_token


class _StreamGraceDone(Exception):
    pass


@dataclass
class _WBState(_AttemptState):
    reasoning_parts: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    usage_credit: float | None = None
    usage_seen: bool = False
    finish_seen_at: float | None = None


def _build_chat_body(wb_config: Any, llm_config: Any, messages: list[dict], model: str) -> dict:
    copied_messages = []
    for message in messages or []:
        if isinstance(message, Mapping):
            copied_messages.append(copy.deepcopy(dict(message)))
        else:
            copied_messages.append(copy.deepcopy(message))
    body: dict[str, Any] = {
        "model": model,
        "messages": copied_messages,
        "stream": True,
    }
    temperature = _cfg_get(llm_config, "temperature", None)
    if (
        isinstance(temperature, (int, float))
        and not isinstance(temperature, bool)
        and math.isfinite(float(temperature))
    ):
        body["temperature"] = float(temperature)
    max_tokens = _cfg_get(llm_config, "max_tokens", None)
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
        body["max_tokens"] = max_tokens
    effort = _text(_cfg_get(wb_config, "reasoning_effort", "")).lower()
    if effort in ("low", "medium", "high", "max"):
        body["reasoning_effort"] = effort
    return body


def _send_wb_socket(
    url: str,
    headers: dict[str, str],
    payload: bytes,
    ctx: _AttemptContext,
) -> socket.socket:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host:
        raise LLMError("WorkBuddy 服务地址无效，请检查配置。", code="invalid_url", retryable=False)
    try:
        port = parts.port
    except ValueError:
        raise LLMError("WorkBuddy 服务地址端口无效。", code="invalid_url", retryable=False) from None
    if port is None:
        port = 443 if scheme == "https" else 80
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    ctx.check()
    sock = _connect_socket(host, port, scheme == "https", ctx)
    if scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=_llm._POLL_SECONDS)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=_llm._POLL_SECONDS)
    conn.sock = sock
    try:
        ctx.check()
        sock.settimeout(0.5)
        conn.request("POST", path, body=payload, headers=headers)
    except (_Cancelled, _TotalTimeout, _FirstTokenTimeout):
        raise
    except (socket.timeout, TimeoutError) as exc:
        raise _NetworkError("发送 WorkBuddy 请求超时。") from exc
    except (http.client.HTTPException, ValueError, UnicodeError) as exc:
        raise LLMError(
            "WorkBuddy 请求格式或服务地址无效。",
            code="invalid_url",
            retryable=False,
        ) from exc
    except OSError as exc:
        raise _NetworkError(f"发送 WorkBuddy 请求失败（{exc.__class__.__name__}）。") from exc
    finally:
        try:
            sock.settimeout(_llm._POLL_SECONDS)
        except OSError:
            pass
    return sock


def _handle_delta(
    state: _WBState,
    *,
    content: str,
    reasoning: str,
    elapsed: Callable[[], float],
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
) -> None:
    if reasoning:
        if state.first_token_time is None:
            state.first_token_time = elapsed()
            if on_first_token is not None:
                try:
                    on_first_token()
                except Exception:  # noqa: BLE001
                    logger.exception("WorkBuddy on_first_token 回调异常。")
        state.reasoning_parts.append(reasoning)
    if content:
        if state.first_token_time is None:
            state.first_token_time = elapsed()
            if on_first_token is not None:
                try:
                    on_first_token()
                except Exception:  # noqa: BLE001
                    logger.exception("WorkBuddy on_first_token 回调异常。")
        state.parts.append(content)
        if on_delta is not None:
            try:
                on_delta(content)
            except Exception:  # noqa: BLE001
                logger.exception("WorkBuddy on_delta 回调异常。")


def _handle_usage(state: _WBState, usage: Any) -> None:
    if not isinstance(usage, Mapping):
        return
    state.usage = copy.deepcopy(dict(usage))
    state.usage_seen = True
    credit = usage.get("credit")
    if isinstance(credit, (int, float)) and not isinstance(credit, bool) and math.isfinite(float(credit)):
        state.usage_credit = float(credit)


def _process_sse_object(
    obj: Any,
    state: _WBState,
    *,
    elapsed: Callable[[], float],
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
    auth_token: str = "",
) -> None:
    if not isinstance(obj, Mapping):
        return
    code = _coerce_code(obj.get("code"))
    err = obj.get("error")
    if isinstance(err, Mapping) and code is None:
        code = _coerce_code(err.get("code"))
    if code is not None and code != 0:
        msg = _first_text(obj.get("msg"), obj.get("message"))
        if not msg and isinstance(err, Mapping):
            msg = _first_text(err.get("message"), err.get("msg"))
        if code in (401, 403):
            raise _StreamAuthRejected(200, code, msg, auth_token)
        raise _map_error(None, code, msg)
    if err:
        if isinstance(err, Mapping):
            msg = _first_text(err.get("message"), err.get("msg"))
        elif isinstance(err, str):
            msg = _text(err)
        else:
            msg = ""
        raise _map_error(None, None, msg or "WorkBuddy 流式响应返回错误。")
    choices = obj.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        choice = choices[0]
        delta = choice.get("delta")
        if isinstance(delta, Mapping):
            reasoning = delta.get("reasoning_content")
            if not isinstance(reasoning, str) or not reasoning:
                fallback_reasoning = delta.get("reasoning")
                reasoning = fallback_reasoning if isinstance(fallback_reasoning, str) else ""
            content = delta.get("content")
            if not isinstance(content, str):
                content = ""
            _handle_delta(
                state,
                content=content,
                reasoning=reasoning,
                elapsed=elapsed,
                on_first_token=on_first_token,
                on_delta=on_delta,
            )
        finish = choice.get("finish_reason")
        if isinstance(finish, str) and finish:
            if not state.finish_reason:
                state.finish_reason = finish
            if state.finish_seen_at is None:
                state.finish_seen_at = time.monotonic()
    _handle_usage(state, obj.get("usage"))


def _read_sse_wb(
    resp: http.client.HTTPResponse,
    ctx: _AttemptContext,
    state: _WBState,
    *,
    initial: bytes = b"",
    elapsed: Callable[[], float],
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
    auth_token: str = "",
) -> None:
    buffer = bytearray(initial)
    data_lines: list[str] = []

    def dispatch() -> bool:
        if not data_lines:
            return False
        payload = "\n".join(data_lines)
        data_lines.clear()
        if payload.strip() == "[DONE]":
            state.saw_done = True
            return True
        try:
            obj = json.loads(payload)
        except Exception:
            logger.warning("WorkBuddy 流式响应包含无法解析的数据块，已忽略。")
            return False
        _process_sse_object(
            obj,
            state,
            elapsed=elapsed,
            on_first_token=on_first_token,
            on_delta=on_delta,
            auth_token=auth_token,
        )
        return False

    def process_line(raw_line: bytes) -> bool:
        if raw_line.endswith(b"\r"):
            raw_line = raw_line[:-1]
        line = raw_line.decode("utf-8", errors="replace")
        if line == "":
            return dispatch()
        if line.startswith(":"):
            return False
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            if data_lines:
                joined = "\n".join(data_lines)
                valid_accumulated = False
                if joined.strip() == "[DONE]":
                    valid_accumulated = True
                else:
                    try:
                        json.loads(joined)
                        valid_accumulated = True
                    except Exception:
                        valid_accumulated = False
                if valid_accumulated and dispatch():
                    return True
            data_lines.append(value)
        return False

    while not state.saw_done:
        try:
            piece = resp.read1(4096)
        except _StreamGraceDone:
            return
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
            raise
        except http.client.IncompleteRead as exc:
            raise _NetworkError("WorkBuddy 响应中途断开。") from exc
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"读取 WorkBuddy 响应失败（{exc.__class__.__name__}）。") from exc
        if not piece:
            if buffer:
                if process_line(bytes(buffer)):
                    return
                buffer.clear()
            dispatch()
            return
        buffer.extend(piece)
        while True:
            newline = buffer.find(b"\n")
            if newline == -1:
                break
            raw_line = bytes(buffer[:newline])
            del buffer[:newline + 1]
            if process_line(raw_line):
                return
            if state.finish_seen_at is not None and time.monotonic() - state.finish_seen_at >= _FINISH_GRACE_SECONDS:
                return
        if state.finish_seen_at is not None and time.monotonic() - state.finish_seen_at >= _FINISH_GRACE_SECONDS:
            return


def _read_json_wb(
    resp: http.client.HTTPResponse,
    ctx: _AttemptContext,
    state: _WBState,
    *,
    initial: bytes = b"",
    elapsed: Callable[[], float],
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
    auth_token: str = "",
) -> None:
    chunks: list[bytes] = [initial] if initial else []
    total = len(initial)
    while True:
        ctx.check()
        try:
            piece = resp.read1(65536)
        except (_StreamGraceDone,):
            break
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError):
            raise
        except http.client.IncompleteRead as exc:
            raise _NetworkError("WorkBuddy 响应中途断开。") from exc
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"读取 WorkBuddy 响应失败（{exc.__class__.__name__}）。") from exc
        if not piece:
            break
        total += len(piece)
        if total > _llm._MAX_JSON_BODY:
            raise _NetworkError("WorkBuddy 响应内容过大。")
        chunks.append(piece)
    raw = b"".join(chunks)
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        raise _NetworkError("WorkBuddy 返回的数据格式无效。") from None
    if not isinstance(obj, Mapping):
        raise _NetworkError("WorkBuddy 返回的数据格式无效。")
    code = _coerce_code(obj.get("code"))
    err = obj.get("error")
    if code is not None and code != 0:
        msg = _first_text(obj.get("msg"), obj.get("message"))
        if not msg and isinstance(err, Mapping):
            msg = _first_text(err.get("message"), err.get("msg"))
        if code in (401, 403):
            raise _StreamAuthRejected(200, code, msg, auth_token)
        raise _map_error(None, code, msg)
    if err:
        msg = _first_text(err.get("message"), err.get("msg")) if isinstance(err, Mapping) else _text(err)
        raise _map_error(None, None, msg or "WorkBuddy 返回错误。")
    choices = obj.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        choice = choices[0]
        container = choice.get("message") if isinstance(choice.get("message"), Mapping) else choice.get("delta")
        if isinstance(container, Mapping):
            reasoning = container.get("reasoning_content")
            if not isinstance(reasoning, str):
                fallback_reasoning = container.get("reasoning")
                reasoning = fallback_reasoning if isinstance(fallback_reasoning, str) else ""
            content = container.get("content")
            if not isinstance(content, str):
                content = ""
            _handle_delta(
                state,
                content=content,
                reasoning=reasoning,
                elapsed=elapsed,
                on_first_token=on_first_token,
                on_delta=on_delta,
            )
        finish = choice.get("finish_reason")
        if isinstance(finish, str) and finish:
            state.finish_reason = finish
            state.finish_seen_at = time.monotonic()
    _handle_usage(state, obj.get("usage"))


def _stream_once_wb(
    session: _Session,
    device: dict,
    url: str,
    payload: bytes,
    ctx: _AttemptContext,
    state: _WBState,
    *,
    stream_check: Callable[[], None],
    elapsed: Callable[[], float],
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
) -> None:
    sock: socket.socket | None = None
    resp: http.client.HTTPResponse | None = None
    try:
        headers = _chat_headers(session.account, device)
        sock = _send_wb_socket(url, headers, payload, ctx)
        raw = _SocketReader(sock, stream_check)
        adapter = _ReaderAdapter(raw)
        resp = http.client.HTTPResponse(adapter, method="POST")
        try:
            resp.begin()
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _StreamGraceDone):
            raise
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"WorkBuddy 响应异常（{exc.__class__.__name__}）。") from exc
        status = int(resp.status)
        if not (200 <= status < 300):
            body = _llm._read_error_body(resp, ctx)
            code, msg, _ = _error_fields(body)
            if code in _KNOWN_BUSINESS_CODES:
                raise _map_error(status, code, msg)
            if status in (401, 403) or code in (401, 403):
                raise _StreamAuthRejected(
                    status,
                    code if code is not None else status,
                    msg,
                    session.account.access_token,
                )
            raise _map_error(status, code, msg)
        content_type = (resp.getheader("Content-Type") or "").lower()
        if "text/event-stream" in content_type:
            _read_sse_wb(
                resp,
                ctx,
                state,
                elapsed=elapsed,
                on_first_token=on_first_token,
                on_delta=on_delta,
                auth_token=session.account.access_token,
            )
            return
        try:
            initial = resp.read1(4096)
        except (_Cancelled, _TotalTimeout, _FirstTokenTimeout, _NetworkError, _StreamGraceDone):
            raise
        except http.client.IncompleteRead as exc:
            raise _NetworkError("WorkBuddy 响应中途断开。") from exc
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise _NetworkError(f"读取 WorkBuddy 响应失败（{exc.__class__.__name__}）。") from exc
        if not initial:
            return
        stripped = initial.lstrip()
        if stripped.startswith(b"{"):
            _read_json_wb(
                resp,
                ctx,
                state,
                initial=initial,
                elapsed=elapsed,
                on_first_token=on_first_token,
                on_delta=on_delta,
                auth_token=session.account.access_token,
            )
        else:
            _read_sse_wb(
                resp,
                ctx,
                state,
                initial=initial,
                elapsed=elapsed,
                on_first_token=on_first_token,
                on_delta=on_delta,
                auth_token=session.account.access_token,
            )
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _safe_callbacks(
    on_first_token: Callable[[], None] | None,
    on_delta: Callable[[str], None] | None,
) -> tuple[Callable[[], None] | None, Callable[[str], None] | None]:
    def first() -> None:
        if on_first_token is not None:
            try:
                on_first_token()
            except Exception:  # noqa: BLE001
                logger.exception("WorkBuddy on_first_token 回调异常。")

    def delta(piece: str) -> None:
        if on_delta is not None:
            try:
                on_delta(piece)
            except Exception:  # noqa: BLE001
                logger.exception("WorkBuddy on_delta 回调异常。")

    return first, delta


def stream_chat(
    storage_root: str | Path,
    wb_config: Any,
    llm_config: Any,
    messages: list[dict],
    *,
    region: str | None = None,
    account_id: str | None = None,
    model: str | None = None,
    on_first_token: Callable[[], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
    handle: LLMStreamHandle | None = None,
    deadline_seconds: float | None = None,
) -> WorkBuddyChatResult:
    start = time.monotonic()

    def elapsed() -> float:
        return time.monotonic() - start

    total_limit = deadline_seconds if deadline_seconds is not None else _cfg_get(llm_config, "total_timeout", 40.0)
    try:
        total_limit = float(total_limit)
    except (TypeError, ValueError):
        total_limit = 40.0
    if not math.isfinite(total_limit):
        total_limit = 40.0
    total_limit = max(0.0, total_limit)
    total_deadline = start + total_limit

    first_limit = _cfg_get(llm_config, "first_token_timeout", 8.0)
    try:
        first_limit = float(first_limit)
    except (TypeError, ValueError):
        first_limit = 8.0
    if not math.isfinite(first_limit):
        first_limit = 8.0
    if first_limit <= 0:
        first_limit = 0.01

    root = Path(storage_root)
    region_value = _resolve_region(region, wb_config)
    account_value = _resolve_account_id(account_id, wb_config)
    timeout_meta = _coerce_timeout(None, _DEFAULT_TIMEOUT)
    session: _Session | None = None
    selected_model = ""

    def cancelled_result(state: _WBState | None, attempts: int) -> WorkBuddyChatResult:
        return WorkBuddyChatResult(
            text="".join(state.parts) if state is not None else "",
            finish_reason="cancelled",
            timed_out=False,
            first_token_seconds=state.first_token_time if state is not None else None,
            elapsed_seconds=elapsed(),
            attempts=attempts,
            cancelled=True,
            reasoning_text="".join(state.reasoning_parts) if state is not None else "",
            usage_credit=state.usage_credit if state is not None else None,
            usage=copy.deepcopy(state.usage) if state is not None else {},
            model=selected_model,
            wrote_back_vault=session.wrote_back_vault if session is not None else False,
        )

    def partial_timeout_result(state: _WBState, attempts: int) -> WorkBuddyChatResult:
        return WorkBuddyChatResult(
            text="".join(state.parts),
            finish_reason="timeout",
            timed_out=True,
            first_token_seconds=state.first_token_time,
            elapsed_seconds=elapsed(),
            attempts=attempts,
            cancelled=False,
            reasoning_text="".join(state.reasoning_parts),
            usage_credit=state.usage_credit,
            usage=copy.deepcopy(state.usage),
            model=selected_model,
            wrote_back_vault=session.wrote_back_vault if session is not None else False,
        )

    def success_result(state: _WBState, attempts: int) -> WorkBuddyChatResult:
        return WorkBuddyChatResult(
            text="".join(state.parts),
            finish_reason="length" if state.finish_reason == "length" else "stop",
            timed_out=False,
            first_token_seconds=state.first_token_time,
            elapsed_seconds=elapsed(),
            attempts=attempts,
            cancelled=False,
            reasoning_text="".join(state.reasoning_parts),
            usage_credit=state.usage_credit,
            usage=copy.deepcopy(state.usage),
            model=selected_model,
            wrote_back_vault=session.wrote_back_vault if session is not None else False,
        )

    if handle is not None and handle.cancelled:
        return cancelled_result(None, 0)

    session = _make_session(root, wb_config, region_value, account_value, timeout_meta)

    if handle is not None and handle.cancelled:
        return cancelled_result(None, 0)

    model_arg = _cfg_get(wb_config, "model", "") if model is None else model
    selected_model = _text(model_arg)
    if not selected_model:
        remaining = total_deadline - time.monotonic()
        catalog_timeout = _coerce_timeout(min(_DEFAULT_TIMEOUT, max(0.2, remaining)), 0.2)
        models = fetch_catalog(
            root,
            wb_config,
            llm_config,
            region=session.account.region,
            account_id=session.account.account_id,
            timeout=catalog_timeout,
        )
        if any(item.id == "auto" for item in models):
            selected_model = "auto"
        elif models:
            selected_model = models[0].id
        else:
            raise LLMError(
                "WorkBuddy 模型目录为空，无法确定要使用的模型。",
                code="catalog_empty",
                retryable=False,
            )

    if handle is not None and handle.cancelled:
        return cancelled_result(None, 0)

    body = _build_chat_body(wb_config, llm_config, messages, selected_model)
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    device = _load_device_state(root)
    domain = session.account.domain or _text(session.account.auth.get("domain"))
    url = _chat_base(session.account.region, domain) + CHAT_PATH

    first_cb, delta_cb = _safe_callbacks(on_first_token, on_delta)
    attempts = 0
    shared_parts: list[str] = []
    shared_reasoning: list[str] = []
    last_state: _WBState | None = None

    def can_retry() -> bool:
        return attempts < 2 and (total_deadline - time.monotonic()) > _llm._RETRY_MIN_REMAINING

    def wait_backoff() -> str:
        try:
            _wait_backoff(handle, time.sleep, total_deadline, _llm._BACKOFF_SECONDS)
            return "ok"
        except _Cancelled:
            return "cancelled"
        except _TotalTimeout:
            return "timeout"

    while attempts < 2:
        if total_deadline - time.monotonic() <= 0:
            raise LLMError(
                f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                code="timeout_no_content",
                retryable=True,
                partial_text="",
                elapsed_seconds=elapsed(),
                attempts=attempts,
            )
        attempts += 1
        attempt_start = time.monotonic()
        first_deadline = min(total_deadline, attempt_start + first_limit)
        state = _WBState(parts=shared_parts, reasoning_parts=shared_reasoning)
        last_state = state
        ctx = _AttemptContext(handle, start, total_deadline, first_deadline, state)

        def stream_check() -> None:
            ctx.check()
            if (
                state.finish_seen_at is not None
                and time.monotonic() - state.finish_seen_at >= _FINISH_GRACE_SECONDS
            ):
                raise _StreamGraceDone()

        try:
            _stream_once_wb(
                session,
                device,
                url,
                payload,
                ctx,
                state,
                stream_check=stream_check,
                elapsed=elapsed,
                on_first_token=first_cb,
                on_delta=delta_cb,
            )
        except _StreamGraceDone:
            pass
        except _Cancelled:
            return cancelled_result(state, attempts)
        except _FirstTokenTimeout:
            if can_retry():
                outcome = wait_backoff()
                if outcome == "cancelled":
                    return cancelled_result(state, attempts)
                if outcome == "timeout":
                    raise LLMError(
                        f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                        code="timeout_no_content",
                        retryable=True,
                        partial_text="",
                        first_token_seconds=None,
                        elapsed_seconds=elapsed(),
                        attempts=attempts,
                    )
                continue
            raise LLMError(
                f"WorkBuddy 在 {first_limit:g} 秒内未开始返回内容，请稍后重试。",
                code="first_token_timeout",
                retryable=True,
                partial_text="",
                first_token_seconds=None,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            )
        except _TotalTimeout:
            if state.finish_reason and (state.parts or state.reasoning_parts):
                return success_result(state, attempts)
            if state.parts or state.reasoning_parts:
                return partial_timeout_result(state, attempts)
            raise LLMError(
                f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                code="timeout_no_content",
                retryable=True,
                partial_text="",
                first_token_seconds=None,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            )
        except _StreamAuthRejected as rejected:
            if (
                session.refresh_budget > 0
                and session.account.refresh_token
            ):
                session.refresh_budget -= 1
                remaining = max(0.2, min(_DEFAULT_TIMEOUT, total_deadline - time.monotonic()))
                _refresh_session(
                    root,
                    session,
                    timeout=remaining,
                    failed_access_token=rejected.access_token,
                )
                if attempts < 2 and total_deadline - time.monotonic() > 0:
                    continue
                if time.monotonic() >= total_deadline:
                    raise LLMError(
                        f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                        code="timeout_no_content",
                        retryable=True,
                        elapsed_seconds=elapsed(),
                        attempts=attempts,
                    )
            raise LLMError(
                "WorkBuddy 登录凭证已失效，自动刷新失败，请重新登录或从 vault 导入账号。",
                code="workbuddy_auth",
                retryable=False,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            ) from None
        except _NetworkError as exc:
            if state.parts or state.reasoning_parts:
                return partial_timeout_result(state, attempts)
            message = f"WorkBuddy 网络连接异常：{exc.message}"
            if can_retry():
                outcome = wait_backoff()
                if outcome == "cancelled":
                    return cancelled_result(state, attempts)
                if outcome == "timeout":
                    raise LLMError(
                        f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                        code="timeout_no_content",
                        retryable=True,
                        partial_text="",
                        elapsed_seconds=elapsed(),
                        attempts=attempts,
                    )
                continue
            raise LLMError(
                message,
                code="network",
                retryable=True,
                partial_text="",
                first_token_seconds=None,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            ) from None
        except LLMError as exc:
            if not (state.parts or state.reasoning_parts) and exc.retryable and can_retry():
                outcome = wait_backoff()
                if outcome == "cancelled":
                    return cancelled_result(state, attempts)
                if outcome == "timeout":
                    raise LLMError(
                        f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                        code="timeout_no_content",
                        retryable=True,
                        partial_text="",
                        elapsed_seconds=elapsed(),
                        attempts=attempts,
                    )
                continue
            raised = LLMError(
                exc.message,
                code=exc.code,
                retryable=exc.retryable,
                partial_text="".join(state.parts),
                first_token_seconds=state.first_token_time,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            )
            raise raised from None

        has_output = bool(state.parts or state.reasoning_parts)
        if state.saw_done or state.finish_reason:
            if has_output:
                return success_result(state, attempts)
            if can_retry():
                outcome = wait_backoff()
                if outcome == "cancelled":
                    return cancelled_result(state, attempts)
                if outcome == "timeout":
                    raise LLMError(
                        f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                        code="timeout_no_content",
                        retryable=True,
                        elapsed_seconds=elapsed(),
                        attempts=attempts,
                    )
                continue
            raise LLMError(
                "WorkBuddy 返回了空响应，请稍后重试。",
                code="timeout_no_content",
                retryable=True,
                partial_text="",
                first_token_seconds=None,
                elapsed_seconds=elapsed(),
                attempts=attempts,
            )
        if has_output:
            return partial_timeout_result(state, attempts)
        if can_retry():
            outcome = wait_backoff()
            if outcome == "cancelled":
                return cancelled_result(state, attempts)
            if outcome == "timeout":
                raise LLMError(
                    f"WorkBuddy 响应超时（总时限 {total_limit:g} 秒内未收到任何内容），请稍后重试。",
                    code="timeout_no_content",
                    retryable=True,
                    elapsed_seconds=elapsed(),
                    attempts=attempts,
                )
            continue
        raise LLMError(
            "WorkBuddy 返回了空响应，请稍后重试。",
            code="timeout_no_content",
            retryable=True,
            partial_text="",
            first_token_seconds=None,
            elapsed_seconds=elapsed(),
            attempts=attempts,
        )

    # The loop only exits through returns/raises; keep a defensive final error.
    raise LLMError(
        "WorkBuddy 未返回内容，请稍后重试。",
        code="timeout_no_content",
        retryable=True,
        partial_text="".join(last_state.parts) if last_state is not None else "",
        elapsed_seconds=elapsed(),
        attempts=attempts,
    )


def _fmt_ms(value: int | None) -> str:
    if value is None:
        return "无"
    try:
        return datetime.datetime.fromtimestamp(value / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(value)


def quick_check(storage_root: str | Path, wb_config: Any, llm_config: Any) -> dict:
    root = Path(storage_root)
    vault_dir = _text(_cfg_get(wb_config, "vault_dir", DEFAULT_VAULT_DIR)) or DEFAULT_VAULT_DIR
    provider = _text(_cfg_get(wb_config, "provider", "workbuddy")).lower() or "workbuddy"
    vault_exists = Path(vault_dir).is_dir()
    try:
        accounts = list_accounts(root, vault_dir, auto_import=True)
    except Exception as exc:  # noqa: BLE001
        message = getattr(exc, "message", None) or str(exc)
        return {
            "ok": False,
            "status": "fail",
            "summary": "WorkBuddy 检查失败",
            "detail": f"读取账号失败：{message}",
        }
    cn_count = sum(1 for account in accounts if account.region == "cn")
    global_count = sum(1 for account in accounts if account.region == "global")
    lines = [
        f"账号：国内 {cn_count} 个，国际 {global_count} 个",
        f"Vault 目录：{vault_dir}（{'存在' if vault_exists else '不存在'}）",
    ]
    if provider != "workbuddy":
        lines.insert(0, "当前使用 OpenAI 兼容回退通道，WorkBuddy 原生通道未启用。")
        return {
            "ok": False,
            "status": "warn",
            "summary": "当前使用 OpenAI 兼容回退通道",
            "detail": "\n".join(lines),
        }
    if not accounts:
        lines.append("未找到 WorkBuddy 账号，请在设置或账号面板从 vault 导入账号。")
        return {
            "ok": False,
            "status": "warn",
            "summary": "未找到 WorkBuddy 账号",
            "detail": "\n".join(lines),
        }
    region = _normalize_region(_cfg_get(wb_config, "region", "cn"), default="cn")
    account_id = _id_text(_cfg_get(wb_config, "account_id", ""))
    record = _select_account(_records_from_infos(accounts), region, account_id)
    if record is None:
        lines.append("所选区域或账号未找到，请检查 WorkBuddy 账号选择。")
        return {
            "ok": False,
            "status": "fail",
            "summary": "WorkBuddy 检查失败",
            "detail": "\n".join(lines),
        }
    first_timeout = _cfg_get(llm_config, "first_token_timeout", 8.0)
    try:
        timeout_value = _coerce_timeout(min(float(first_timeout), 8.0), _DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout_value = _DEFAULT_TIMEOUT
    try:
        session = _make_session(root, wb_config, region, record.account_id, timeout_value)
        models = fetch_catalog(
            root,
            wb_config,
            llm_config,
            region=region,
            account_id=record.account_id,
            timeout=timeout_value,
        )
        credits = fetch_credits(
            root,
            wb_config,
            llm_config,
            region=region,
            account_id=record.account_id,
            timeout=timeout_value,
        )
    except Exception as exc:  # noqa: BLE001
        message = getattr(exc, "message", None) or str(exc)
        lines.append(f"原因：{message}")
        return {
            "ok": False,
            "status": "fail",
            "summary": "WorkBuddy 检查失败",
            "detail": "\n".join(lines),
        }

    configured_model = _text(_cfg_get(wb_config, "model", ""))
    if configured_model:
        selected_model = configured_model
    elif any(model.id == "auto" for model in models):
        selected_model = "auto"
    elif models:
        selected_model = models[0].id
    else:
        selected_model = ""
    matched = next((model for model in models if model.id == selected_model), None)
    if matched is None:
        multiplier_text = "倍率未知"
    elif matched.is_free:
        multiplier_text = "免费"
    elif matched.credit_multiplier is not None:
        multiplier_text = f"{matched.credit_multiplier:g} 倍积分"
    else:
        multiplier_text = "倍率未知"
    lines.append(f"模型目录：{len(models)} 个模型")
    lines.append(f"当前模型：{selected_model or '未确定'}（{multiplier_text}）")
    lines.append(f"积分余额：{credits.total:g}（{len(credits.packages)} 个套餐）")
    lines.append(
        "最近到期时间："
        + _fmt_ms(credits.nearest_expiry_ms)
        + f"；最近重置时间：{_fmt_ms(credits.nearest_reset_ms)}"
    )
    if credits.expiring_soon:
        lines.append("有积分套餐将在 3 天内到期。")
    if credits.resetting_soon:
        lines.append("有月度积分将在 3 天内重置。")
    lines.insert(0, f"当前账号：{record.label}（{region}）")
    summary = f"WorkBuddy 可用：{len(models)} 个模型，积分余额 {credits.total:g}（{len(credits.packages)} 个套餐）"
    return {"ok": True, "status": "ok", "summary": summary, "detail": "\n".join(lines)}


class _SearchSessionInvalid(Exception):
    pass


def _search_offline_marker(text: str) -> bool:
    return "Offline user session not found" in text


def _search_valid_url(value: Any) -> str:
    item_url = _text(value)
    if not item_url:
        return ""
    for ch in item_url:
        code = ord(ch)
        if ch.isspace() or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            return ""
    lower_url = item_url.lower()
    if not (lower_url.startswith("http://") or lower_url.startswith("https://")):
        return ""
    try:
        parsed = urlsplit(item_url)
        host = parsed.hostname or ""
        _ = parsed.port
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not host:
        return ""
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return ""
    return item_url


def _search_http_once(session: _Session, query: str, max_results: int, timeout: float) -> list[dict]:
    account = session.account
    domain = account.domain or _text(account.auth.get("domain"))
    base = _chat_base(account.region, domain)
    url = base.rstrip("/") + SEARCH_PATH
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": "Bearer " + account.access_token,
    }
    body = json.dumps({"query": query, "max_results": max_results}, ensure_ascii=False).encode("utf-8")
    try:
        status, raw = _http_request_raw("POST", url, headers, body, timeout)
    except _MetaNetworkError as exc:
        raise LLMError(
            f"WorkBuddy 搜索请求失败（{_network_reason(exc)}）。",
            code="workbuddy_search_network",
            retryable=True,
        ) from None

    if status == 401:
        raise _SearchSessionInvalid()
    if not (200 <= status < 300):
        text = raw.decode("utf-8", errors="replace")
        if "12153" in text or _search_offline_marker(text):
            raise _SearchSessionInvalid()
        code, _msg, _doc = _error_fields(raw)
        logger.warning("WorkBuddy 搜索请求失败：status=%s code=%s", status, code)
        raise _map_error(status, code, "")

    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        raise LLMError("WorkBuddy 搜索返回数据格式异常。", code="invalid_response", retryable=False) from None
    if not isinstance(doc, Mapping):
        raise LLMError("WorkBuddy 搜索返回数据格式异常。", code="invalid_response", retryable=False)

    code = _coerce_code(doc.get("code"))
    msg = _first_text(doc.get("msg"), doc.get("message"), doc.get("detail"))
    err = doc.get("error")
    if isinstance(err, Mapping):
        if code is None:
            code = _coerce_code(err.get("code"))
        if not msg:
            msg = _first_text(err.get("message"), err.get("msg"))
    elif isinstance(err, str) and not msg:
        msg = _text(err)
    if code == 12153 or _search_offline_marker(msg) or "12153" in msg:
        raise _SearchSessionInvalid()
    if code not in (None, 0):
        logger.warning("WorkBuddy 搜索返回业务错误：code=%s", code)
        raise _map_error(200, code, "")

    data_obj = doc.get("data")
    raw_items = data_obj.get("results") if isinstance(data_obj, Mapping) else doc.get("results")
    if not isinstance(raw_items, list):
        raise LLMError("WorkBuddy 搜索返回数据格式异常。", code="invalid_response", retryable=False)

    items: list[dict] = []
    seen: set[str] = set()
    for entry in raw_items:
        if len(items) >= max_results:
            break
        if not isinstance(entry, Mapping):
            continue
        item_url = _search_valid_url(entry.get("url"))
        if not item_url:
            continue
        if item_url in seen:
            continue
        seen.add(item_url)
        title_value = entry.get("title")
        snippet_value = entry.get("snippet")
        title = ("" if title_value is None else str(title_value)).strip()
        snippet = ("" if snippet_value is None else str(snippet_value)).strip()
        item = {
            "title": title,
            "url": item_url,
            "snippet": snippet,
            "source_name": "",
        }
        date_text = ""
        for key in ("date", "publishedAt"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                date_text = value.strip()
                break
        if date_text:
            item["date"] = date_text
        items.append(item)
    return items


def _search_refresh_session(storage_root: Path, session: _Session, timeout: float) -> None:
    failed_token = session.account.access_token
    try:
        accepts_failed_token = "failed_access_token" in inspect.signature(_refresh_session).parameters
    except (TypeError, ValueError):
        accepts_failed_token = False
    if accepts_failed_token:
        _refresh_session(
            storage_root,
            session,
            timeout=timeout,
            failed_access_token=failed_token,
        )
    else:
        _refresh_session(storage_root, session, timeout=timeout)


# 忽略计时器粒度（Windows 约 15.6ms）与极小调度抖动，避免无实际耗时时削减预算。
_SEARCH_CLOCK_TOLERANCE = 0.02


def _search_remaining_timeout(deadline: float, budget: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LLMError(
            "WorkBuddy 搜索请求超时，请稍后重试。",
            code="workbuddy_search_timeout",
            retryable=False,
        )
    if remaining >= budget - _SEARCH_CLOCK_TOLERANCE:
        return budget
    return remaining


def _mark_search_refresh_failure(exc: BaseException) -> None:
    try:
        setattr(exc, "_workbuddy_search_refresh_failed", True)
    except Exception:  # noqa: BLE001
        pass


def web_search(
    storage_root: str | Path,
    wb_config: Any,
    query: str,
    *,
    max_results: int = 4,
    timeout: float = 8.0,
) -> list[dict]:
    """WorkBuddy 快路径联网搜索，返回结构化摘要条目。"""
    query_text = str(query or "").strip()
    if not query_text:
        return []
    timeout_value = _coerce_timeout(timeout)
    try:
        limit = int(max_results)
    except (TypeError, ValueError):
        limit = 4
    limit = max(1, min(limit, 10))

    deadline = time.monotonic() + timeout_value
    root = Path(storage_root)
    region = _resolve_region(None, wb_config)
    account_id = _resolve_account_id(None, wb_config)
    session_timeout = _search_remaining_timeout(deadline, timeout_value)
    try:
        session = _make_session(root, wb_config, region, account_id, timeout=session_timeout)
    except Exception as exc:
        _mark_search_refresh_failure(exc)
        raise

    refreshed = False
    while True:
        request_timeout = _search_remaining_timeout(deadline, timeout_value)
        try:
            return _search_http_once(session, query_text, limit, request_timeout)
        except _SearchSessionInvalid:
            if not refreshed and session.refresh_budget > 0 and session.account.refresh_token:
                refreshed = True
                session.refresh_budget -= 1
                logger.info("WorkBuddy 搜索登录会话失效，尝试刷新令牌后重试。")
                refresh_timeout = _search_remaining_timeout(deadline, timeout_value)
                try:
                    _search_refresh_session(root, session, timeout=refresh_timeout)
                except Exception as exc:
                    _mark_search_refresh_failure(exc)
                    raise
                continue
            raise LLMError(
                "WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。",
                code="workbuddy_auth",
                retryable=False,
            ) from None


def has_available_accounts(storage_root: str | Path, vault_dir: str | Path = "") -> bool:
    """只读判断是否存在可用的 WorkBuddy 账号，不写文件、不联网、不刷新令牌。"""
    records: list[_Account] = []
    logged_out = WorkBuddyLogoutStore(storage_root).keys()
    try:
        records = WorkBuddyAccountStore(storage_root).load()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 WorkBuddy 本地账号失败（%s）。", exc.__class__.__name__)
    if _filter_logged_out(records, logged_out):
        return True
    vault_text = str(vault_dir or "").strip()
    if not vault_text:
        return False
    try:
        scanned = _filter_logged_out(_scan_vault_accounts(vault_text), logged_out)
        return bool(scanned)
    except Exception as exc:  # noqa: BLE001
        logger.warning("只读扫描 WorkBuddy vault 失败（%s）。", exc.__class__.__name__)
        return False


def _records_from_infos(infos: list[WorkBuddyAccountInfo]) -> list[_Account]:
    result: list[_Account] = []
    for info in infos:
        result.append(
            _Account(
                region=info.region,
                account_id=info.account_id,
                uid=info.uid,
                nickname=info.nickname,
                display_name=info.display_name,
                domain=info.domain,
                source=info.source,
                vault_path=info.vault_path,
            )
        )
    return result


__all__ = [
    "CN_CHAT_BASE",
    "CN_BILLING_BASE",
    "GLOBAL_BASE",
    "SEARCH_PATH",
    "PRODUCT_UA",
    "CLIENT_UA",
    "APP_VERSION",
    "WorkBuddyModel",
    "WorkBuddyCreditPackage",
    "WorkBuddyCredits",
    "WorkBuddyChatResult",
    "WorkBuddyAccountInfo",
    "WorkBuddyAccountStore",
    "WorkBuddyLogoutStore",
    "list_accounts",
    "has_available_accounts",
    "web_search",
    "import_vault_accounts",
    "import_account_file",
    "delete_account",
    "logout_account",
    "is_account_logged_out",
    "export_accounts_payload",
    "import_accounts_payload",
    "validate_accounts_payload",
    "fetch_catalog",
    "fetch_credits",
    "stream_chat",
    "quick_check",
]
