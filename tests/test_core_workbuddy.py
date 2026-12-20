"""WorkBuddy 原生通道核心测试：全部使用 127.0.0.1 mock，不访问公网。"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core import workbuddy as wb
from app.core.config import (
    AppConfig,
    ConfigManager,
    DEFAULT_WORKBUDDY_VAULT_DIR,
    LLMConfig,
    WorkBuddyConfig,
)
from app.core.errors import ConfigError, LLMError
from app.core.llm import LLMStreamHandle
from app.core.paths import StoragePaths
from app.core.security import is_protected_secret
from tests.mock_workbuddy import (
    DEFAULT_CATALOG,
    MockWorkBuddyServer,
    billing_payload,
    credit_account,
)

DAY_MS = 86_400_000


def now_ms() -> int:
    return int(time.time() * 1000)


def future_ms(seconds: float = 3600.0) -> int:
    return now_ms() + int(seconds * 1000)


def make_entry(
    account_id: str = "acct-cn-1",
    *,
    region: str = "cn",
    access: str = "test-access-token-1",
    refresh: str = "test-refresh-token-1",
    expires_at: int | None = None,
    auth_domain: str = "",
    nickname: str = "测试同学",
    display_name: str = "Test User",
    uid: str | None = None,
    **extra,
) -> dict:
    auth: dict = {"accessToken": access, "refreshToken": refresh}
    if expires_at is not None:
        auth["expiresAt"] = expires_at
    if auth_domain:
        auth["domain"] = auth_domain
    entry = {
        "region": region,
        "account_id": account_id,
        "uid": uid if uid is not None else f"uid-{account_id}",
        "nickname": nickname,
        "display_name": display_name,
        "domain": auth_domain,
        "source": "copy",
        "auth": auth,
    }
    entry.update(extra)
    return entry


def seed_accounts(root: Path, *entries: dict) -> int:
    return wb.import_accounts_payload(root, {"version": 1, "accounts": list(entries)})


def write_vault_account(
    vault_dir: Path,
    account_id: str,
    *,
    region: str = "cn",
    access: str,
    refresh: str,
    nickname: str = "Vault 用户",
) -> Path:
    folder = Path(vault_dir) / region
    folder.mkdir(parents=True, exist_ok=True)
    doc = {
        "version": 1,
        "accountId": account_id,
        "account": {
            "uid": f"uid-{account_id}",
            "nickname": nickname,
            "displayName": nickname,
        },
        "auth": {"accessToken": access, "refreshToken": refresh},
    }
    path = folder / f"{account_id}.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def make_cfg(root: Path, **overrides) -> WorkBuddyConfig:
    params = dict(
        provider="workbuddy",
        vault_dir=str(root / "no-such-vault"),
        region="cn",
        account_id="",
        model="",
        reasoning_effort="",
        credits_refresh_minutes=5,
        catalog_refresh_hours=6.0,
    )
    params.update(overrides)
    return WorkBuddyConfig(**params)


def make_llm(**overrides) -> LLMConfig:
    params = dict(
        base_url="http://127.0.0.1:9/v1",
        model="mock-model",
        api_key_enc="",
        temperature=0.3,
        max_tokens=64,
        system_prompt="你是一位老师助手。",
        first_token_timeout=2.0,
        total_timeout=6.0,
    )
    params.update(overrides)
    return LLMConfig(**params)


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


# ---------------------------------------------------------------------------
# 账号存储 / vault 导入 / 导出导入
# ---------------------------------------------------------------------------


def test_account_store_dpapi_vault_import_export_and_delete(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    (vault / "cn").mkdir(parents=True)
    vault_doc = {
        "version": 1,
        "accountId": "acct-vault",
        "account": {"uid": "u-vault", "nickname": "小助手", "displayName": "Vault User"},
        "auth": {"accessToken": "test-vault-access", "refreshToken": "test-vault-refresh"},
    }
    vault_file = vault / "cn" / "acct-vault.json"
    vault_file.write_text(json.dumps(vault_doc, ensure_ascii=False), encoding="utf-8")

    infos = wb.list_accounts(root, vault)
    assert len(infos) == 1
    info = infos[0]
    assert info.region == "cn"
    assert info.account_id == "acct-vault"
    assert info.uid == "u-vault"
    assert info.label == "小助手"
    assert info.source == "vault"
    assert Path(info.vault_path) == vault_file.resolve()

    store_path = root / "workbuddy_accounts.json"
    raw_text = store_path.read_text(encoding="utf-8")
    assert "test-vault-access" not in raw_text
    assert "test-vault-refresh" not in raw_text
    stored_doc = json.loads(raw_text)
    assert stored_doc["version"] == 1
    secret = stored_doc["accounts"][0]["secret"]
    assert secret and is_protected_secret(secret)
    assert "test-vault" not in secret

    records = wb.WorkBuddyAccountStore(root).load()
    assert len(records) == 1
    assert records[0].access_token == "test-vault-access"
    assert records[0].refresh_token == "test-vault-refresh"
    assert records[0].source == "vault"

    # 导入后即使 vault 删除，本地 DPAPI 副本仍可用
    shutil.rmtree(vault)
    again = wb.list_accounts(root, vault)
    assert [i.account_id for i in again] == ["acct-vault"]

    exported = wb.export_accounts_payload(root)
    assert exported["version"] == 1
    assert len(exported["accounts"]) == 1
    entry = exported["accounts"][0]
    assert entry["account_id"] == "acct-vault"
    assert entry["auth"]["accessToken"] == "test-vault-access"
    assert entry["auth"]["refreshToken"] == "test-vault-refresh"
    assert "vault_path" not in entry
    assert "source" not in entry
    assert str(vault) not in json.dumps(exported, ensure_ascii=False)
    wb.validate_accounts_payload(exported)

    root2 = tmp_path / "TeacherAgent2"
    assert wb.import_accounts_payload(root2, exported) == 1
    records2 = wb.WorkBuddyAccountStore(root2).load()
    assert records2[0].account_id == "acct-vault"
    assert records2[0].access_token == "test-vault-access"
    assert records2[0].source == "copy"
    assert records2[0].vault_path == ""

    assert wb.delete_account(root, "cn", "acct-vault") is True
    assert wb.WorkBuddyAccountStore(root).load() == []
    assert wb.delete_account(root, "cn", "acct-vault") is False


def test_store_skips_bad_secret_and_reports_corruption(tmp_path: Path, monkeypatch):
    root = tmp_path / "TeacherAgent"
    seed_accounts(
        root,
        make_entry("acct-a", access="test-access-a"),
        make_entry("acct-b", access="test-access-b"),
    )
    store_path = root / "workbuddy_accounts.json"
    doc = json.loads(store_path.read_text(encoding="utf-8"))
    doc["accounts"][0]["secret"] = "not-a-valid-protected-secret"
    store_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    records = wb.WorkBuddyAccountStore(root).load()
    assert [a.account_id for a in records] == ["acct-b"]
    assert records[0].access_token == "test-access-b"

    store_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        wb.WorkBuddyAccountStore(root).load()
    assert exc_info.value.code == "workbuddy_store_corrupt"

    seed_accounts(root, make_entry("acct-c"))
    monkeypatch.setattr(wb, "dpapi_available", lambda: False)
    with pytest.raises(ConfigError) as exc_info:
        wb.WorkBuddyAccountStore(root).load()
    assert exc_info.value.code == "workbuddy_dpapi_unavailable"


def test_import_account_file_formats_and_validation_errors(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    with pytest.raises(ConfigError) as missing:
        wb.import_account_file(root, tmp_path / "missing.json")
    assert missing.value.code == "workbuddy_invalid_account_file"
    assert "不存在" in missing.value.message

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{oops", encoding="utf-8")
    with pytest.raises(ConfigError) as bad:
        wb.import_account_file(root, bad_json)
    assert bad.value.code == "workbuddy_invalid_account_file"
    assert "JSON" in bad.value.message

    bad_cases = [
        {"version": 2, "accountId": "a", "auth": {"accessToken": "t"}},
        {"version": 1, "accountId": "a"},
        {"version": 1, "accountId": "a", "auth": {"accessToken": "", "refreshToken": ""}},
        {"version": 1, "auth": {"accessToken": "t"}},
    ]
    for index, payload in enumerate(bad_cases):
        path = tmp_path / f"bad-{index}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ConfigError) as exc_info:
            wb.import_account_file(root, path)
        assert exc_info.value.code == "workbuddy_invalid_account_file"

    single = tmp_path / "single.json"
    single.write_text(
        json.dumps(
            {
                "version": 1,
                "accountId": "acct-single",
                "account": {"nickname": "单文件"},
                "auth": {"accessToken": "test-single-access", "refreshToken": "test-single-refresh"},
            }
        ),
        encoding="utf-8",
    )
    infos = wb.import_account_file(root, single)
    assert [(i.region, i.account_id, i.label) for i in infos] == [("cn", "acct-single", "单文件")]
    assert infos[0].source == "copy"
    assert infos[0].vault_path == ""
    single_record = next(a for a in wb.WorkBuddyAccountStore(root).load() if a.account_id == "acct-single")
    assert single_record.source == "copy"
    assert single_record.vault_path == ""

    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    make_entry("acct-b1", region="cn"),
                    make_entry("acct-b2", region="global", auth_domain="www.workbuddy.ai"),
                ],
            }
        ),
        encoding="utf-8",
    )
    infos = wb.import_account_file(root, bundle)
    assert {i.account_id for i in infos} == {"acct-b1", "acct-b2"}
    assert len(wb.WorkBuddyAccountStore(root).load()) == 3

    invalid_bundle = [
        {"version": 2, "accounts": []},
        {"accounts": "nope"},
        {"version": 1, "accounts": [{"auth": {"accessToken": "x"}}]},
        {"version": 1, "accounts": [{"account_id": "x", "auth": {}}]},
    ]
    for payload in invalid_bundle:
        with pytest.raises(ConfigError) as exc_info:
            wb.validate_accounts_payload(payload)
        assert exc_info.value.code == "workbuddy_invalid_accounts"


# ---------------------------------------------------------------------------
# 退出账号：持久化退出记录 / 阻止 auto_import 复活 / 显式重导入恢复
# ---------------------------------------------------------------------------


def test_logout_account_blocks_auto_import_and_request_resurrection(
    tmp_path: Path, wb_server
):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    account_id = "acct-logout-cn-1"
    access = "logout-access-secret-1"
    refresh = "logout-refresh-secret-1"
    write_vault_account(vault, account_id, access=access, refresh=refresh)
    cfg = make_cfg(
        root,
        vault_dir=str(vault),
        region="cn",
        account_id=account_id,
    )

    infos = wb.list_accounts(root, vault, auto_import=True)
    assert [info.account_id for info in infos] == [account_id]
    assert wb.is_account_logged_out(root, "cn", account_id) is False

    assert wb.logout_account(root, "cn", account_id) is True
    assert wb.is_account_logged_out(root, "cn", account_id) is True
    assert wb.WorkBuddyAccountStore(root).load() == []

    logout_path = root / "workbuddy_logout.json"
    assert logout_path.is_file()
    raw_logout = logout_path.read_text(encoding="utf-8")
    assert access not in raw_logout
    assert refresh not in raw_logout
    logout_doc = json.loads(raw_logout)
    assert logout_doc["version"] == 1
    entries = logout_doc["accounts"]
    assert len(entries) == 1
    assert entries[0]["region"] == "cn"
    assert entries[0]["account_id"] == account_id
    assert entries[0]["logged_out_at"]

    # 关键回归点：auto_import=True 不会从 vault 把账号重新导入回来。
    assert wb.list_accounts(root, vault, auto_import=True) == []
    assert wb.WorkBuddyAccountStore(root).list_accounts(vault, auto_import=True) == []
    assert wb.WorkBuddyAccountStore(root).load() == []
    assert (vault / "cn" / f"{account_id}.json").is_file()

    # 请求路径同样不会把账号复活。
    assert wb._records_for_request(root, cfg, "cn", account_id) == []
    assert wb._records_for_request(root, cfg, "cn", "") == []
    assert wb.WorkBuddyAccountStore(root).load() == []
    with pytest.raises(LLMError) as exc_info:
        wb.fetch_credits(root, cfg, make_llm())
    assert exc_info.value.code == "workbuddy_account_not_found"
    assert wb.is_account_logged_out(root, "cn", account_id) is True

    # 用户显式调用 import_vault_accounts 才解除退出记录并重新导入。
    assert wb.import_vault_accounts(root, vault) == 1
    assert wb.is_account_logged_out(root, "cn", account_id) is False
    assert [
        info.account_id
        for info in wb.list_accounts(root, vault, auto_import=True)
    ] == [account_id]


def test_logout_account_multi_account_only_affects_target(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    write_vault_account(
        vault, "acct-logout-a", access="access-a-secret", refresh="refresh-a-secret"
    )
    write_vault_account(
        vault, "acct-logout-b", access="access-b-secret", refresh="refresh-b-secret"
    )
    infos = wb.list_accounts(root, vault, auto_import=True)
    assert {info.account_id for info in infos} == {"acct-logout-a", "acct-logout-b"}

    assert wb.logout_account(root, "cn", "acct-logout-a") is True
    assert wb.is_account_logged_out(root, "cn", "acct-logout-a") is True
    assert wb.is_account_logged_out(root, "cn", "acct-logout-b") is False

    remaining = wb.list_accounts(root, vault, auto_import=True)
    assert [info.account_id for info in remaining] == ["acct-logout-b"]
    cfg = make_cfg(root, vault_dir=str(vault), region="cn", account_id="")
    records = wb._records_for_request(root, cfg, "cn", "")
    assert [record.account_id for record in records] == ["acct-logout-b"]
    assert (vault / "cn" / "acct-logout-a.json").is_file()

    # 显式重新导入 A 只解除 A 的记录，不影响其他账号。
    wb.import_vault_accounts(root, vault)
    assert wb.is_account_logged_out(root, "cn", "acct-logout-a") is False
    assert wb.is_account_logged_out(root, "cn", "acct-logout-b") is False
    assert {
        info.account_id
        for info in wb.list_accounts(root, vault, auto_import=False)
    } == {"acct-logout-a", "acct-logout-b"}


def test_logout_record_missing_or_corrupt_does_not_break_other_accounts(
    tmp_path: Path, caplog
):
    root = tmp_path / "TeacherAgent"
    seed_accounts(
        root,
        make_entry("acct-logout-ok-1", access="ok-access-1", refresh="ok-refresh-1"),
        make_entry("acct-logout-ok-2", access="ok-access-2", refresh="ok-refresh-2"),
    )
    logout_path = root / "workbuddy_logout.json"

    assert wb.is_account_logged_out(root, "cn", "acct-logout-ok-1") is False
    assert {
        info.account_id
        for info in wb.list_accounts(root, "", auto_import=False)
    } == {"acct-logout-ok-1", "acct-logout-ok-2"}

    logout_path.write_text("{broken json", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="teacherhelper.workbuddy"):
        infos = wb.list_accounts(root, "", auto_import=False)
    assert {info.account_id for info in infos} == {
        "acct-logout-ok-1",
        "acct-logout-ok-2",
    }
    assert "退出账号记录" in caplog.text
    assert wb.is_account_logged_out(root, "cn", "acct-logout-ok-1") is False

    logout_path.write_text(
        json.dumps({"version": 1, "accounts": "not-a-list"}), encoding="utf-8"
    )
    assert {
        info.account_id
        for info in wb.list_accounts(root, "", auto_import=False)
    } == {"acct-logout-ok-1", "acct-logout-ok-2"}

    logout_path.unlink()
    assert {
        info.account_id
        for info in wb.list_accounts(root, "", auto_import=False)
    } == {"acct-logout-ok-1", "acct-logout-ok-2"}


def test_logout_account_write_failure_is_not_silent(tmp_path: Path, monkeypatch):
    root = tmp_path / "TeacherAgent"
    seed_accounts(
        root,
        make_entry("acct-logout-io", access="io-access", refresh="io-refresh"),
    )

    def fail_write(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(wb, "_atomic_write_json", fail_write)
    with pytest.raises(ConfigError) as exc_info:
        wb.logout_account(root, "cn", "acct-logout-io")
    assert exc_info.value.code == "workbuddy_logout_io"
    # 退出记录写入失败时不应先删除本地账号副本。
    records = wb.WorkBuddyAccountStore(root).load()
    assert [record.account_id for record in records] == ["acct-logout-io"]
    assert wb.is_account_logged_out(root, "cn", "acct-logout-io") is False


def test_logout_account_clears_configured_account_id(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    write_vault_account(
        vault, "acct-logout-cfg", access="cfg-access", refresh="cfg-refresh"
    )
    wb.list_accounts(root, vault, auto_import=True)
    cfg = make_cfg(
        root,
        vault_dir=str(vault),
        region="cn",
        account_id="acct-logout-cfg",
    )
    assert wb.logout_account(root, "cn", "acct-logout-cfg", wb_config=cfg) is True
    assert cfg.account_id == ""

    # 未显式传配置对象时，回退清理数据目录 config.json 中的 account_id。
    root2 = tmp_path / "TeacherAgent-raw-config"
    vault2 = tmp_path / "vault-raw-config"
    write_vault_account(
        vault2, "acct-logout-raw", access="raw-access", refresh="raw-refresh"
    )
    wb.list_accounts(root2, vault2, auto_import=True)
    config_path = root2 / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "version": 1,
                "workbuddy": {
                    "provider": "workbuddy",
                    "region": "cn",
                    "vault_dir": str(vault2),
                    "account_id": "acct-logout-raw",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert wb.logout_account(root2, "cn", "acct-logout-raw") is True
    persisted = json.loads(config_path.read_text(encoding="utf-8"))
    assert persisted["workbuddy"]["account_id"] == ""
    assert persisted["workbuddy"]["vault_dir"] == str(vault2)

    # UI 传入 ConfigManager 时同时清理内存配置并持久化。
    paths = StoragePaths.from_root(tmp_path / "TeacherAgent-manager")
    manager = ConfigManager(paths)
    manager.load()
    vault3 = tmp_path / "vault-manager"
    write_vault_account(
        vault3, "acct-logout-mgr", access="mgr-access", refresh="mgr-refresh"
    )
    wb.list_accounts(paths.root, vault3, auto_import=True)
    manager.config.workbuddy.provider = "workbuddy"
    manager.config.workbuddy.region = "cn"
    manager.config.workbuddy.vault_dir = str(vault3)
    manager.config.workbuddy.account_id = "acct-logout-mgr"
    manager.save()
    assert (
        wb.logout_account(
            paths.root,
            "cn",
            "acct-logout-mgr",
            config_manager=manager,
        )
        is True
    )
    assert manager.config.workbuddy.account_id == ""
    raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
    assert raw["workbuddy"]["account_id"] == ""


def test_import_account_file_and_oauth_save_clear_logout_record(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    account_id = "acct-logout-explicit"
    seed_accounts(
        root,
        make_entry(account_id, access="explicit-access", refresh="explicit-refresh"),
    )
    assert wb.logout_account(root, "cn", account_id) is True
    assert wb.is_account_logged_out(root, "cn", account_id) is True

    account_file = tmp_path / "account.json"
    account_file.write_text(
        json.dumps(
            {
                "version": 1,
                "accountId": account_id,
                "account": {"nickname": "显式导入用户"},
                "auth": {
                    "accessToken": "explicit-access-2",
                    "refreshToken": "explicit-refresh-2",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    infos = wb.import_account_file(root, account_file)
    assert [info.account_id for info in infos] == [account_id]
    assert wb.is_account_logged_out(root, "cn", account_id) is False
    assert [
        info.account_id
        for info in wb.list_accounts(root, "", auto_import=False)
    ] == [account_id]

    assert wb.logout_account(root, "cn", account_id) is True
    assert wb.is_account_logged_out(root, "cn", account_id) is True
    oauth_account = wb._Account(
        region="cn",
        account_id=account_id,
        uid="uid-oauth-logout",
        nickname="扫码恢复用户",
        auth={
            "accessToken": "oauth-access",
            "refreshToken": "oauth-refresh",
        },
        source="oauth",
        vault_path="",
    )
    wb._oauth_save_account(root, oauth_account)
    assert wb.is_account_logged_out(root, "cn", account_id) is False
    infos = wb.list_accounts(root, "", auto_import=False)
    assert [(info.account_id, info.source) for info in infos] == [
        (account_id, "oauth")
    ]


# ---------------------------------------------------------------------------
# 模型目录解析 / 缓存
# ---------------------------------------------------------------------------


def test_parse_catalog_data_free_vs_unknown_multiplier_and_promo_rules():
    data = {
        "models": [
            {"id": "free", "name": "免费模型", "credits": "x0", "description": "零倍率"},
            {"id": "paid", "name": "付费模型", "creditMultiplier": 1.5},
            {"id": "unknown", "descriptionZh": "中文描述"},
            {"id": "string-mult", "credits": "x 2.25", "maxOutputTokens": 4096},
            {"id": "disabled", "disabled": True},
            {"id": "bad-limit", "maxInputTokens": 0},
            {"id": "free", "name": "重复条目"},
            {"name": "缺少 id"},
            "not-a-mapping",
        ],
        "modelPromotions": [
            {"modelIds": ["paid"], "badge": {"label": "低优先级"}, "priority": 1},
            {"modelIds": ["paid"], "label": "高优先级", "priority": 5},
            {"modelIds": ["free"], "label": "已禁用推广", "enabled": False},
            {"modelIds": ["unknown"], "badge": {"labelEn": "Tier Badge"}},
        ],
        "modelTiers": [
            {"modelIds": ["paid"], "shortLabel": "层标签", "priority": 3},
        ],
        "agents": [
            {"name": "other", "models": ["disabled"]},
            {"name": "cli", "models": ["string-mult", "paid", "missing-id", "free", "unknown", "string-mult"]},
        ],
    }
    models = wb._parse_catalog_data(data, "cn")
    assert [m.id for m in models] == ["string-mult", "paid", "free", "unknown"]
    by_id = {m.id: m for m in models}

    free = by_id["free"]
    assert free.is_free is True
    assert free.credit_multiplier == 0.0
    assert free.name == "免费模型"
    assert free.promo_label == ""  # enabled=False 的推广不生效
    assert "credits" not in free.raw or free.raw["credits"] == "x0"

    paid = by_id["paid"]
    assert paid.credit_multiplier == 1.5
    assert paid.is_free is False
    assert paid.promo_label == "高优先级"  # 最高 priority 胜出

    unknown = by_id["unknown"]
    assert unknown.credit_multiplier is None
    assert unknown.is_free is False
    assert unknown.name == "unknown"
    assert unknown.description == "中文描述"
    assert unknown.promo_label == "Tier Badge"

    string_mult = by_id["string-mult"]
    assert string_mult.credit_multiplier == 2.25
    assert string_mult.is_free is False
    assert string_mult.name == "string-mult"

    # 纯列表目录没有推广信息，按原顺序全部保留
    listed = wb._parse_catalog_data(
        [{"id": "a", "credits": "x0"}, {"id": "b"}, {"id": "a"}, {"id": "c", "credit_multiplier": 0}],
        "global",
    )
    assert [m.id for m in listed] == ["a", "b", "c"]
    assert [(m.is_free, m.credit_multiplier) for m in listed] == [
        (True, 0.0),
        (False, None),
        (True, 0.0),
    ]
    assert all(m.promo_label == "" for m in listed)
    assert all(m.region == "global" for m in listed)


def test_fetch_catalog_cn_fallback_cache_fresh_and_stale_fallback(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, catalog_refresh_hours=1.0)
    llm = make_llm()

    wb_server.catalog_config_actions = [
        {"kind": "json", "payload": {"code": 0, "data": {"models": []}}}
    ]
    wb_server.catalog_fallback_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "models": [
                        {"id": "fb-1", "name": "回退模型", "credits": "x3", "description": "fallback"}
                    ]
                },
            },
        }
    ]

    models = wb.fetch_catalog(root, cfg, llm)
    assert [(m.id, m.name, m.credit_multiplier, m.is_free, m.region) for m in models] == [
        ("fb-1", "回退模型", 3.0, False, "cn")
    ]
    assert [r["path"] for r in wb_server.requests] == [
        "/v3/config",
        "/v2/enterprises/personal/models",
    ]
    first_request = wb_server.requests[0]
    assert first_request["method"] == "GET"
    assert first_request["headers"].get("user-agent") == wb.PRODUCT_UA
    assert first_request["headers"].get("authorization") == "Bearer test-access-token-1"

    cache_path = root / "cache" / "workbuddy_catalog_cn.json"
    assert cache_path.is_file()
    cache_doc = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cache_doc["version"] == 1
    assert cache_doc["region"] == "cn"
    assert cache_doc["models"][0]["id"] == "fb-1"
    assert cache_doc["models"][0]["credit_multiplier"] == 3.0

    # 新鲜缓存：不再发请求
    wb_server.reset_requests()
    cached = wb.fetch_catalog(root, cfg, llm)
    assert [m.id for m in cached] == ["fb-1"]
    assert wb_server.requests == []

    # 过期缓存 + 上游 503：回退到旧缓存
    cache_doc["fetched_at_ms"] = now_ms() - 2 * 3600 * 1000
    cache_path.write_text(json.dumps(cache_doc, ensure_ascii=False), encoding="utf-8")
    wb_server.catalog_config_actions = [
        {"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}
    ]
    wb_server.catalog_fallback_actions = [
        {"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}
    ]
    stale = wb.fetch_catalog(root, cfg, llm)
    assert [(m.id, m.credit_multiplier) for m in stale] == [("fb-1", 3.0)]
    assert len(wb_server.requests) == 2

    # 强制刷新但上游失败：依然回退到旧缓存
    forced_stale = wb.fetch_catalog(root, cfg, llm, force=True)
    assert [m.id for m in forced_stale] == ["fb-1"]
    assert len(wb_server.requests) == 4

    # 没有旧缓存时上游失败：抛出可重试错误
    fresh_root = tmp_path / "FreshFail"
    seed_accounts(fresh_root, make_entry())
    with pytest.raises(LLMError) as exc_info:
        wb.fetch_catalog(fresh_root, cfg, llm)
    assert exc_info.value.code == "http_503"
    assert exc_info.value.retryable is True
    assert "HTTP 503" in exc_info.value.message


def test_fetch_catalog_global_merges_cli_and_app_passes(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry("acct-gl", region="global", auth_domain="www.workbuddy.ai"))
    cfg = make_cfg(root, region="global")
    llm = make_llm()

    wb_server.catalog_config_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "models": [
                        {"id": "g1", "name": "Global One", "credits": "x2", "description": "来自 CLI"},
                        {"id": "only-cli", "name": "CLI Only"},
                    ]
                },
            },
        },
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "models": [
                        {"id": "g1", "name": "Global One", "credits": "x2"},
                        {"id": "g2", "name": "Global Two", "credits": "x1"},
                    ],
                    "modelPromotions": [{"modelIds": ["g1"], "label": "限时"}],
                },
            },
        },
    ]

    models = wb.fetch_catalog(root, cfg, llm)
    assert [m.id for m in models] == ["g1", "only-cli", "g2"]
    by_id = {m.id: m for m in models}
    assert by_id["g1"].promo_label == "限时"
    assert by_id["g1"].description == "来自 CLI"
    assert by_id["g1"].credit_multiplier == 2.0
    assert by_id["only-cli"].credit_multiplier is None
    assert by_id["only-cli"].is_free is False
    assert by_id["g2"].credit_multiplier == 1.0

    assert len(wb_server.requests) == 2
    assert [r["path"] for r in wb_server.requests] == ["/v3/config", "/v3/config"]
    assert wb_server.requests[0]["headers"].get("user-agent") == wb.CATALOG_CLI_UA
    assert wb_server.requests[1]["headers"].get("user-agent") == wb.APP_CHANNEL_UA
    assert wb_server.requests[0]["headers"].get("authorization") == "Bearer test-access-token-1"
    assert (root / "cache" / "workbuddy_catalog_global.json").is_file()


# ---------------------------------------------------------------------------
# 积分解析 / 查询
# ---------------------------------------------------------------------------


def test_parse_credits_data_precise_monthly_expiring_and_filtering():
    now = 1_700_000_000_000
    accounts = [
        {
            "PackageName": "月度积分",
            "CapacityUnit": "credits",
            "CapacityType": 4,
            "CycleCapacityRemainPrecise": "100.5",
            "CycleCapacityRemain": 0,
            "CycleCapacitySizePrecise": "1000",
            "CycleCapacitySize": 0,
            "CycleEndTime": now + 2 * DAY_MS,
        },
        {
            "PackageName": "体验包",
            "CapacityUnit": "credit",
            "CapacityType": 1,
            "CapacityRemain": 5,
            "CapacitySize": 50,
            "ExpiredTime": now + DAY_MS,
        },
        {
            "PackageName": "已过期",
            "CapacityUnit": "credits",
            "CapacityRemain": "10",
            "ExpiredTime": now - 1000,
        },
        {
            "PackageName": "零余额",
            "CapacityUnit": "credits",
            "CapacityRemain": "0",
            "ExpiredTime": now + DAY_MS,
        },
        {
            "PackageName": "积分资源点",
            "CapacityUnit": "",
            "SubProductCode": "resource_points_xyz",
            "CapacityRemain": "9",
            "ExpiredTime": now + DAY_MS,
        },
        {
            "PackageName": "错误单位",
            "CapacityUnit": "tokens",
            "CapacityRemain": "7",
            "ExpiredTime": now + DAY_MS,
        },
        {
            "PackageName": "负数月度",
            "CapacityUnit": "credits",
            "CapacityType": 4,
            "CycleCapacityRemain": -5,
            "CycleEndTime": now + 10 * DAY_MS,
        },
        {
            "PackageName": "",
            "CapacityUnit": "credits",
            "CapacityRemain": 2.5,
            "CapacitySize": 10,
            "ExpiredTime": now + 10 * DAY_MS,
        },
        {
            "PackageName": "永不过期",
            "CapacityUnit": "Credit",
            "CapacityRemain": 3,
        },
    ]
    credits = wb._parse_credits_data(
        {"Response": {"Data": {"Accounts": accounts}}}, "cn", "acct-1", now
    )
    assert credits.region == "cn"
    assert credits.account_id == "acct-1"
    assert credits.fetched_at_ms == now
    assert [p.name for p in credits.packages] == ["月度积分", "体验包", "负数月度", "(unnamed)", "永不过期"]
    assert [p.remain for p in credits.packages] == [100.5, 5.0, 0.0, 2.5, 3.0]
    assert credits.total == pytest.approx(111.0)

    monthly = credits.packages[0]
    assert monthly.monthly is True
    assert monthly.expires_at_ms is None
    assert monthly.refresh_at_ms == now + 2 * DAY_MS + 1000
    assert monthly.size == 1000.0

    trial = credits.packages[1]
    assert trial.monthly is False
    assert trial.expires_at_ms == now + DAY_MS
    assert trial.refresh_at_ms is None
    assert trial.size == 50.0

    assert credits.packages[2].monthly is True
    assert credits.packages[2].remain == 0.0
    assert credits.packages[3].size == 10.0
    assert credits.packages[4].monthly is False
    assert credits.packages[4].expires_at_ms is None
    assert credits.packages[4].size == 0.0

    assert credits.expiring_soon is True
    assert credits.nearest_expiry_ms == now + DAY_MS
    assert credits.resetting_soon is True
    assert credits.nearest_reset_ms == now + 2 * DAY_MS + 1000
    assert credits.expiring_amount == pytest.approx(5.0)
    assert credits.resetting_amount == pytest.approx(100.5)

    steady = wb._parse_credits_data(
        {
            "Response": {
                "Data": {
                    "Accounts": [
                        {
                            "PackageName": "稳定月度",
                            "CapacityUnit": "credits",
                            "CapacityType": "4",
                            "CycleCapacityRemain": 50,
                            "CycleEndTime": now + 20 * DAY_MS,
                        }
                    ]
                }
            }
        },
        "global",
        "acct-2",
        now,
    )
    assert steady.total == pytest.approx(50.0)
    assert steady.expiring_soon is False
    assert steady.nearest_expiry_ms is None
    assert steady.resetting_soon is False
    assert steady.nearest_reset_ms is None
    assert steady.expiring_amount == 0.0
    assert steady.resetting_amount == 0.0

    empty = wb._parse_credits_data({"Response": {"Data": {"Accounts": []}}}, "cn", "x", now)
    assert empty.total == 0.0
    assert empty.packages == []
    assert empty.expiring_soon is False
    assert empty.resetting_soon is False
    assert empty.expiring_amount == 0.0
    assert empty.resetting_amount == 0.0
    assert wb._parse_credits_data(None, "cn", "x", now).total == 0.0


def test_fetch_credits_request_contract_and_enterprise_rejection(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry(uid="uid-cn-1"))
    cfg = make_cfg(root)
    llm = make_llm()

    wb_server.billing_actions = [
        {
            "kind": "json",
            "payload": billing_payload(
                [
                    credit_account(
                        "月度积分",
                        "88",
                        capacity_type=4,
                        cycle_end_ms=now_ms() + 20 * DAY_MS,
                        size="1000",
                        precise=True,
                    ),
                    credit_account(
                        "体验包",
                        12,
                        unit="credit",
                        expire_ms=now_ms() + DAY_MS,
                        size=100,
                    ),
                ]
            ),
        }
    ]
    credits = wb.fetch_credits(root, cfg, llm)
    assert credits.region == "cn"
    assert credits.account_id == "acct-cn-1"
    assert credits.total == pytest.approx(100.0)
    assert len(credits.packages) == 2
    assert credits.expiring_soon is True
    assert credits.nearest_expiry_ms is not None
    assert credits.resetting_soon is False
    assert len(wb_server.requests) == 1
    rec = wb_server.requests[0]
    assert rec["method"] == "POST"
    assert rec["path"] == "/v2/billing/meter/get-user-resource"
    assert rec["headers"].get("user-agent") == wb.APP_CHANNEL_UA
    assert rec["headers"].get("authorization") == "Bearer test-access-token-1"
    assert rec["headers"].get("x-user-id") == "uid-cn-1"
    body = rec["body"]
    assert body["PageNumber"] == 1
    assert body["PageSize"] == 100
    assert body["ProductCode"] == "p_tcaca"
    assert body["Status"] == [0, 3]
    assert body["PackageEndTimeRangeBegin"]
    assert body["PackageEndTimeRangeEnd"]

    wb_server.reset_requests()
    ent_root = tmp_path / "Enterprise"
    seed_accounts(ent_root, make_entry("acct-ent", uid="uid-ent-1", enterpriseId="ent-9"))
    with pytest.raises(LLMError) as exc_info:
        wb.fetch_credits(ent_root, make_cfg(ent_root), llm)
    assert exc_info.value.code == "workbuddy_enterprise_unsupported"
    assert exc_info.value.retryable is False
    assert wb_server.requests == []


# ---------------------------------------------------------------------------
# SSE 流式 / 完成原因 / 超时 / 取消
# ---------------------------------------------------------------------------


def test_stream_chat_sse_deltas_reasoning_usage_and_request_contract(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5", reasoning_effort="high")
    llm = make_llm(temperature=0.2, max_tokens=64, first_token_timeout=2.0, total_timeout=6.0)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "问题"},
    ]
    original_messages = json.loads(json.dumps(messages))
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "reasoning_chunks": ["先思考", "再回答"],
            "chunks": ["你好，", "世界！"],
            "finish_reason": "stop",
            "usage": {
                "prompt_tokens": 5,
                "completion_tokens": 8,
                "total_tokens": 13,
                "credit": 2.5,
            },
            "comment": True,
            "crlf": True,
        }
    ]

    first_calls: list[int] = []
    deltas: list[str] = []
    result = wb.stream_chat(
        root,
        cfg,
        llm,
        messages,
        on_first_token=lambda: first_calls.append(1),
        on_delta=deltas.append,
    )

    assert result.text == "你好，世界！"
    assert result.reasoning_text == "先思考再回答"
    assert result.finish_reason == "stop"
    assert result.timed_out is False
    assert result.cancelled is False
    assert result.attempts == 1
    assert result.model == "glm-4.5"
    assert result.usage_credit == pytest.approx(2.5)
    assert result.usage["total_tokens"] == 13
    assert result.usage["prompt_tokens"] == 5
    assert result.wrote_back_vault is False
    assert result.first_token_seconds is not None and result.first_token_seconds >= 0.0
    assert result.elapsed_seconds >= result.first_token_seconds
    assert first_calls == [1]
    assert deltas == ["你好，", "世界！"]
    assert messages == original_messages

    assert len(wb_server.requests) == 1
    rec = wb_server.requests[0]
    assert rec["method"] == "POST"
    assert rec["path"] == "/v2/chat/completions"
    assert rec["headers"].get("authorization") == "Bearer test-access-token-1"
    assert rec["headers"].get("content-type") == "application/json"
    assert rec["headers"].get("x-conversation-id")
    assert rec["headers"].get("user-agent") == wb.CLIENT_UA
    body = rec["body"]
    assert body["model"] == "glm-4.5"
    assert body["stream"] is True
    assert body["reasoning_effort"] == "high"
    assert body["max_tokens"] == 64
    assert body["temperature"] == pytest.approx(0.2)
    assert body["messages"] == original_messages


def test_stream_chat_finish_reason_length_and_nonstream_json(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")
    llm = make_llm()

    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["被截断"], "finish_reason": "length"},
        {
            "kind": "nonstream",
            "content": "非流式回答",
            "finish_reason": "stop",
            "usage": {"credit": 1.25, "total_tokens": 9},
        },
    ]

    first = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q1"}])
    assert first.text == "被截断"
    assert first.finish_reason == "length"
    assert first.timed_out is False
    assert first.cancelled is False
    assert first.attempts == 1

    second = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q2"}])
    assert second.text == "非流式回答"
    assert second.finish_reason == "stop"
    assert second.timed_out is False
    assert second.usage_credit == pytest.approx(1.25)
    assert second.usage["total_tokens"] == 9
    assert second.first_token_seconds is not None
    assert len(wb_server.requests) == 2


def test_stream_chat_auto_model_selection_and_missing_account_errors(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root)  # model 留空
    llm = make_llm()

    result = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "hi"}])
    assert result.text == "你好，世界！"
    assert result.model == "auto"
    assert [r["path"] for r in wb_server.requests] == [
        "/v3/config",
        "/v2/chat/completions",
    ]
    assert wb_server.requests[1]["body"]["model"] == "auto"

    wb_server.reset_requests()
    empty_root = tmp_path / "NoAccount"
    empty_cfg = make_cfg(empty_root)
    for call in (
        lambda: wb.fetch_catalog(empty_root, empty_cfg, llm),
        lambda: wb.fetch_credits(empty_root, empty_cfg, llm),
        lambda: wb.stream_chat(empty_root, empty_cfg, llm, [{"role": "user", "content": "hi"}]),
    ):
        with pytest.raises(LLMError) as exc_info:
            call()
        assert exc_info.value.code == "workbuddy_no_account"
        assert "未找到 WorkBuddy 账号" in exc_info.value.message
    assert wb_server.requests == []

    missing_cfg = make_cfg(root, account_id="missing-account")
    with pytest.raises(LLMError) as exc_info:
        wb.fetch_credits(root, missing_cfg, llm)
    assert exc_info.value.code == "workbuddy_account_not_found"
    assert "missing-account" in exc_info.value.message
    with pytest.raises(LLMError) as exc_info:
        wb.fetch_catalog(root, missing_cfg, llm)
    assert exc_info.value.code == "workbuddy_account_not_found"

    # 空模型目录：CN 回退也为空 -> catalog_empty
    empty_cat_root = tmp_path / "EmptyCatalog"
    seed_accounts(empty_cat_root, make_entry())
    wb_server.catalog_config_actions = [
        {"kind": "json", "payload": {"code": 0, "data": {"models": []}}}
    ]
    wb_server.catalog_fallback_actions = [
        {"kind": "json", "payload": {"code": 0, "data": {"models": []}}}
    ]
    with pytest.raises(LLMError) as exc_info:
        wb.stream_chat(empty_cat_root, make_cfg(empty_cat_root), llm, [{"role": "user", "content": "hi"}])
    assert exc_info.value.code == "catalog_empty"
    assert exc_info.value.retryable is False


def test_stream_chat_retries_once_on_503_429_and_disconnect(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")
    llm = make_llm(first_token_timeout=2.0, total_timeout=4.0)

    cases = [
        (
            [{"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}],
            "503 重试成功",
            503,
        ),
        (
            [{"kind": "status", "status": 429, "payload": {"code": 429, "message": "rate"}}],
            "429 重试成功",
            429,
        ),
        ([{"kind": "disconnect"}], "断连重试成功", None),
    ]
    for first_action, expected_text, status in cases:
        wb_server.reset_requests()
        wb_server.chat_actions = [
            first_action,
            {"kind": "sse", "chunks": [expected_text], "finish_reason": "stop"},
        ]
        result = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "retry"}])
        assert result.text == expected_text
        assert result.attempts == 2
        assert result.timed_out is False
        assert result.cancelled is False
        assert [r["path"] for r in wb_server.requests] == [
            "/v2/chat/completions",
            "/v2/chat/completions",
        ]

    # 连续 503 两次：耗尽一次重试后抛出可重试错误
    wb_server.reset_requests()
    wb_server.chat_actions = [
        {"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}
    ]
    with pytest.raises(LLMError) as exc_info:
        wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "fail"}])
    err = exc_info.value
    assert err.code == "http_503"
    assert err.retryable is True
    assert err.attempts == 2
    assert err.partial_text == ""
    assert "HTTP 503" in err.message
    assert len(wb_server.requests) == 2


def test_stream_chat_business_error_codes_no_retry_vs_retry(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")
    llm = make_llm(first_token_timeout=2.0, total_timeout=4.0)

    # 14018 / HTTP 402：积分不足，不重试
    for action in (
        {"kind": "status", "status": 402, "payload": {"code": 14018, "message": "积分不足"}},
        {"kind": "status", "status": 200, "payload": {"code": 14018, "message": "积分不足"}},
    ):
        wb_server.reset_requests()
        wb_server.chat_actions = [action]
        with pytest.raises(LLMError) as exc_info:
            wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q"}])
        err = exc_info.value
        assert err.code == "credits_exhausted"
        assert err.retryable is False
        assert err.attempts == 1
        assert "积分额度不足" in err.message
        assert len(wb_server.requests) == 1

    # 11140 内容策略 / 11133 非法请求：不重试
    for status, code, expected_code in (
        (400, 11140, "content_policy"),
        (400, 11133, "invalid_request"),
    ):
        wb_server.reset_requests()
        wb_server.chat_actions = [
            {"kind": "status", "status": status, "payload": {"code": code, "message": "bad"}}
        ]
        with pytest.raises(LLMError) as exc_info:
            wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q"}])
        err = exc_info.value
        assert err.code == expected_code
        assert err.retryable is False
        assert err.attempts == 1
        assert len(wb_server.requests) == 1

    # 14003 模型繁忙：可重试一次并成功
    wb_server.reset_requests()
    wb_server.chat_actions = [
        {"kind": "status", "status": 500, "payload": {"code": 14003, "message": "繁忙"}},
        {"kind": "sse", "chunks": ["繁忙后成功"], "finish_reason": "stop"},
    ]
    result = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q"}])
    assert result.text == "繁忙后成功"
    assert result.attempts == 2
    assert len(wb_server.requests) == 2


def test_stream_chat_first_token_timeout_retry_and_exhaustion(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")

    # 首次无首 token，重试一次成功
    wb_server.chat_actions = [
        {"kind": "stall", "seconds": 2.0},
        {"kind": "sse", "chunks": ["第二次成功"], "finish_reason": "stop"},
    ]
    result = wb.stream_chat(
        root,
        cfg,
        make_llm(first_token_timeout=0.25, total_timeout=4.0),
        [{"role": "user", "content": "q"}],
    )
    assert result.text == "第二次成功"
    assert result.attempts == 2
    assert result.timed_out is False
    assert len(wb_server.requests) == 2

    # 两次均无首 token：抛出 first_token_timeout
    wb_server.reset_requests()
    wb_server.chat_actions = [{"kind": "stall", "seconds": 2.0}]
    with pytest.raises(LLMError) as exc_info:
        wb.stream_chat(
            root,
            cfg,
            make_llm(first_token_timeout=0.25, total_timeout=3.0),
            [{"role": "user", "content": "q"}],
        )
    err = exc_info.value
    assert err.code == "first_token_timeout"
    assert err.retryable is True
    assert err.attempts == 2
    assert "0.25 秒内未开始返回内容" in err.message
    assert len(wb_server.requests) == 2


def test_stream_chat_total_timeout_keeps_partial_and_cancel(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")

    # 总超时保留已收到的部分内容
    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["部分回答"], "stall_after": 1.8}
    ]
    partial = wb.stream_chat(
        root,
        cfg,
        make_llm(first_token_timeout=2.0, total_timeout=0.8),
        [{"role": "user", "content": "q"}],
    )
    assert partial.text == "部分回答"
    assert partial.finish_reason == "timeout"
    assert partial.timed_out is True
    assert partial.cancelled is False
    assert partial.attempts == 1
    assert partial.first_token_seconds is not None
    assert 0.7 <= partial.elapsed_seconds < 2.0
    assert len(wb_server.requests) == 1

    # 中途取消：保留已收到的 delta，finish_reason=cancelled
    wb_server.reset_requests()
    wb_server.chat_actions = [
        {
            "kind": "sse",
            "chunks": ["一", "二", "三", "四", "五", "六"],
            "chunk_delay": 0.12,
            "stall_after": 1.2,
        }
    ]
    handle = LLMStreamHandle()
    timer = threading.Timer(0.32, handle.cancel)
    timer.start()
    try:
        cancelled = wb.stream_chat(
            root,
            cfg,
            make_llm(first_token_timeout=2.0, total_timeout=3.0),
            [{"role": "user", "content": "q"}],
            handle=handle,
        )
    finally:
        timer.cancel()
    assert cancelled.cancelled is True
    assert cancelled.finish_reason == "cancelled"
    assert cancelled.timed_out is False
    assert cancelled.attempts == 1
    assert cancelled.text.startswith("一")
    assert len(wb_server.requests) == 1

    # 调用前已取消：直接返回，不访问上游
    wb_server.reset_requests()
    pre = LLMStreamHandle()
    pre.cancel()
    early = wb.stream_chat(
        root,
        cfg,
        make_llm(),
        [{"role": "user", "content": "q"}],
        handle=pre,
    )
    assert early.cancelled is True
    assert early.finish_reason == "cancelled"
    assert early.text == ""
    assert early.attempts == 0
    assert wb_server.requests == []


# ---------------------------------------------------------------------------
# 401 刷新 / 存储回写 / vault 回写
# ---------------------------------------------------------------------------


def test_stream_chat_401_refreshes_once_updates_store_and_auth_failure(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    seed_accounts(root, make_entry())
    cfg = make_cfg(root, model="glm-4.5")
    llm = make_llm(first_token_timeout=2.0, total_timeout=5.0)

    wb_server.valid_access_tokens = {"tok-access-2"}
    wb_server.refresh_expected_tokens = {"test-refresh-token-1"}
    wb_server.add_refreshed_token = True
    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["刷新后成功"], "finish_reason": "stop"}
    ]

    result = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q"}])
    assert result.text == "刷新后成功"
    assert result.attempts == 2
    assert result.wrote_back_vault is False
    assert [r["path"] for r in wb_server.requests] == [
        "/v2/chat/completions",
        "/v2/plugin/auth/token/refresh",
        "/v2/chat/completions",
    ]
    chat1, refresh, chat2 = wb_server.requests
    assert chat1["headers"].get("authorization") == "Bearer test-access-token-1"
    assert refresh["method"] == "POST"
    assert refresh["headers"].get("x-refresh-token") == "test-refresh-token-1"
    assert "authorization" not in refresh["headers"]
    assert refresh["body"] is None
    assert chat2["headers"].get("authorization") == "Bearer tok-access-2"

    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.access_token == "tok-access-2"
    assert stored.refresh_token == "tok-refresh-2"
    assert stored.auth["expiresAt"] > int(time.time()) + 3000
    assert stored.auth["lastRefreshTime"] > 0

    # 刷新后的令牌仍被拒绝：只刷新一次，随后以 workbuddy_auth 失败
    wb_server.reset_requests()
    wb_server.valid_access_tokens = {"never-valid"}
    wb_server.refresh_expected_tokens = {"tok-refresh-2"}
    wb_server.add_refreshed_token = False
    wb_server.refresh_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "accessToken": "tok-access-3",
                    "refreshToken": "tok-refresh-3",
                    "expiresIn": 3600,
                },
            },
        }
    ]
    with pytest.raises(LLMError) as exc_info:
        wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "q"}])
    err = exc_info.value
    assert err.code == "workbuddy_auth"
    assert err.retryable is False
    assert err.attempts == 2
    assert [r["path"] for r in wb_server.requests] == [
        "/v2/chat/completions",
        "/v2/plugin/auth/token/refresh",
        "/v2/chat/completions",
    ]
    stored2 = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored2.access_token == "tok-access-3"
    assert stored2.refresh_token == "tok-refresh-3"


def test_refresh_writes_back_to_vault_only_on_401(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    (vault / "cn").mkdir(parents=True)
    vault_file = vault / "cn" / "acct-vault.json"
    vault_doc = {
        "version": 1,
        "accountId": "acct-vault",
        "account": {"uid": "u-vault", "nickname": "Vault 用户"},
        "auth": {
            "accessToken": "test-vault-access-old",
            "refreshToken": "tok-refresh-1",
            "expiresAt": int(time.time()) + 3600,
        },
        "extraField": "keep-me",
    }
    vault_file.write_text(json.dumps(vault_doc, ensure_ascii=False), encoding="utf-8")

    infos = wb.list_accounts(root, vault)
    assert infos[0].source == "vault"
    assert Path(infos[0].vault_path) == vault_file.resolve()

    wb_server.valid_access_tokens = {"tok-access-2"}
    wb_server.refresh_expected_tokens = {"tok-refresh-1"}
    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["vault 回写成功"], "finish_reason": "stop"}
    ]
    cfg = make_cfg(root, vault_dir=str(vault), model="glm-4.5")
    result = wb.stream_chat(
        root,
        cfg,
        make_llm(first_token_timeout=2.0, total_timeout=5.0),
        [{"role": "user", "content": "q"}],
    )
    assert result.text == "vault 回写成功"
    assert result.wrote_back_vault is True
    assert result.attempts == 2

    updated = json.loads(vault_file.read_text(encoding="utf-8"))
    assert updated["accountId"] == "acct-vault"
    assert updated["extraField"] == "keep-me"
    assert updated["auth"]["accessToken"] == "tok-access-2"
    assert updated["auth"]["refreshToken"] == "tok-refresh-2"
    assert updated["auth"]["expiresAt"] > int(time.time()) + 3000
    assert updated["refreshedAtMs"] > 0

    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.access_token == "tok-access-2"
    assert stored.refresh_token == "tok-refresh-2"


# ---------------------------------------------------------------------------
# quick_check
# ---------------------------------------------------------------------------


def test_quick_check_ok_warn_and_fail_paths(tmp_path: Path, wb_server):
    llm = make_llm()
    root_ok = tmp_path / "Ok"
    seed_accounts(root_ok, make_entry(nickname="测试同学"))

    ok = wb.quick_check(root_ok, make_cfg(root_ok), llm)
    assert ok["ok"] is True
    assert ok["status"] == "ok"
    assert ok["summary"] == "WorkBuddy 可用：2 个模型，积分余额 100（1 个套餐）"
    detail = ok["detail"]
    assert "当前账号：测试同学（cn）" in detail
    assert "账号：国内 1 个，国际 0 个" in detail
    assert "模型目录：2 个模型" in detail
    assert "当前模型：auto（免费）" in detail
    assert "积分余额：100（1 个套餐）" in detail
    assert "最近到期时间：无；最近重置时间：无" in detail
    assert "3 天内" not in detail

    # provider=openai：warn 且不访问上游
    wb_server.reset_requests()
    warn_openai = wb.quick_check(root_ok, make_cfg(root_ok, provider="openai"), llm)
    assert warn_openai["ok"] is False
    assert warn_openai["status"] == "warn"
    assert warn_openai["summary"] == "当前使用 OpenAI 兼容回退通道"
    assert "WorkBuddy 原生通道未启用" in warn_openai["detail"]
    assert wb_server.requests == []

    # 无账号：warn 且不访问上游
    root_empty = tmp_path / "Empty"
    warn_none = wb.quick_check(root_empty, make_cfg(root_empty), llm)
    assert warn_none["ok"] is False
    assert warn_none["status"] == "warn"
    assert warn_none["summary"] == "未找到 WorkBuddy 账号"
    assert "未找到 WorkBuddy 账号" in warn_none["detail"]
    assert wb_server.requests == []

    # 指定账号不存在：fail
    fail_missing = wb.quick_check(
        root_ok, make_cfg(root_ok, account_id="missing-account"), llm
    )
    assert fail_missing["ok"] is False
    assert fail_missing["status"] == "fail"
    assert fail_missing["summary"] == "WorkBuddy 检查失败"
    assert "所选区域或账号未找到" in fail_missing["detail"]
    assert wb_server.requests == []

    # 上游目录失败（新 root 无缓存）：fail，detail 带原因
    root_fail = tmp_path / "Fail"
    seed_accounts(root_fail, make_entry())
    wb_server.catalog_config_actions = [
        {"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}
    ]
    wb_server.catalog_fallback_actions = [
        {"kind": "status", "status": 503, "payload": {"code": 503, "message": "busy"}}
    ]
    fail_remote = wb.quick_check(root_fail, make_cfg(root_fail), llm)
    assert fail_remote["ok"] is False
    assert fail_remote["status"] == "fail"
    assert fail_remote["summary"] == "WorkBuddy 检查失败"
    assert "原因：" in fail_remote["detail"]
    assert "HTTP 503" in fail_remote["detail"]


def test_quick_check_expiring_resetting_and_model_multiplier_text(tmp_path: Path, wb_server):
    root = tmp_path / "Notice"
    seed_accounts(root, make_entry(nickname="提醒用户"))
    llm = make_llm()
    wb_server.catalog_config_actions = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "models": [
                        {"id": "auto", "name": "Auto", "credits": "x0"},
                        {"id": "m-unknown", "name": "神秘模型"},
                        {"id": "m-paid", "name": "付费模型", "credits": "x2"},
                    ]
                },
            },
        }
    ]
    wb_server.billing_actions = [
        {
            "kind": "json",
            "payload": billing_payload(
                [
                    credit_account(
                        "月度积分",
                        "30",
                        capacity_type=4,
                        cycle_end_ms=now_ms() + DAY_MS,
                        size="100",
                        precise=True,
                    ),
                    credit_account(
                        "体验包",
                        5,
                        expire_ms=now_ms() + DAY_MS,
                        size=50,
                    ),
                ]
            ),
        }
    ]

    unknown = wb.quick_check(root, make_cfg(root, model="m-unknown"), llm)
    assert unknown["ok"] is True
    assert unknown["status"] == "ok"
    assert unknown["summary"] == "WorkBuddy 可用：3 个模型，积分余额 35（2 个套餐）"
    assert "当前模型：m-unknown（倍率未知）" in unknown["detail"]
    assert "最近到期时间：无" not in unknown["detail"]
    assert "最近重置时间：无" not in unknown["detail"]
    assert "有积分套餐将在 3 天内到期。" in unknown["detail"]
    assert "有月度积分将在 3 天内重置。" in unknown["detail"]

    paid = wb.quick_check(root, make_cfg(root, model="m-paid"), llm)
    assert paid["ok"] is True
    assert "当前模型：m-paid（2 倍积分）" in paid["detail"]
    assert "当前账号：提醒用户（cn）" in paid["detail"]


# ---------------------------------------------------------------------------
# 期后回归：首次请求自动导入 vault / 并发 / 积分金额字段
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["catalog", "credits", "chat"])
def test_first_request_auto_imports_vault_without_list_accounts(tmp_path: Path, wb_server, kind: str):
    root = tmp_path / f"root-{kind}"
    vault = tmp_path / f"vault-{kind}"
    account_id = f"acct-auto-{kind}"
    access = f"auto-access-{kind}"
    refresh = f"auto-refresh-{kind}"
    write_vault_account(vault, account_id, access=access, refresh=refresh)
    cfg = make_cfg(
        root,
        vault_dir=str(vault),
        region="cn",
        account_id="",
        model="auto" if kind == "chat" else "",
    )
    llm = make_llm()
    store_path = root / "workbuddy_accounts.json"
    assert not store_path.exists()

    if kind == "catalog":
        models = wb.fetch_catalog(root, cfg, llm)
        assert any(model.id == "auto" for model in models)
    elif kind == "credits":
        credits = wb.fetch_credits(root, cfg, llm)
        assert credits.total == pytest.approx(100.0)
        assert credits.account_id == account_id
    else:
        result = wb.stream_chat(root, cfg, llm, [{"role": "user", "content": "你好"}])
        assert result.text == "你好，世界！"
        assert result.finish_reason == "stop"

    assert store_path.is_file()
    raw = store_path.read_text(encoding="utf-8")
    assert access not in raw
    assert refresh not in raw
    doc = json.loads(raw)
    entries = doc["accounts"]
    assert len(entries) == 1
    assert entries[0]["region"] == "cn"
    assert entries[0]["account_id"] == account_id
    assert is_protected_secret(entries[0]["secret"])


def test_request_auto_imports_missing_region_and_keeps_existing_account(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    write_vault_account(
        vault,
        "acct-cn-auto",
        region="cn",
        access="cn-auto-access",
        refresh="cn-auto-refresh",
    )
    seed_accounts(
        root,
        make_entry(
            "acct-global-keep",
            region="global",
            access="global-access-keep",
            refresh="global-refresh-keep",
            nickname="Global 用户",
        ),
    )
    cfg = make_cfg(root, vault_dir=str(vault), region="cn", account_id="")
    credits = wb.fetch_credits(root, cfg, make_llm())
    assert credits.region == "cn"
    assert credits.account_id == "acct-cn-auto"
    assert credits.total == pytest.approx(100.0)

    infos = wb.list_accounts(root, vault, auto_import=False)
    keys = {(info.region, info.account_id) for info in infos}
    assert keys == {("global", "acct-global-keep"), ("cn", "acct-cn-auto")}
    exported = wb.export_accounts_payload(root)
    by_key = {(item["region"], item["account_id"]): item for item in exported["accounts"]}
    assert by_key[("global", "acct-global-keep")]["auth"]["accessToken"] == "global-access-keep"
    assert by_key[("cn", "acct-cn-auto")]["auth"]["accessToken"] == "cn-auto-access"


def test_request_auto_import_keeps_account_not_found_and_no_account_errors(tmp_path: Path, wb_server):
    root = tmp_path / "root-missing"
    vault = tmp_path / "vault-missing"
    write_vault_account(vault, "acct-present", access="present-access", refresh="present-refresh")
    missing_cfg = make_cfg(
        root,
        vault_dir=str(vault),
        region="cn",
        account_id="acct-not-there",
        model="auto",
    )
    llm = make_llm()
    with pytest.raises(LLMError) as exc:
        wb.fetch_catalog(root, missing_cfg, llm)
    assert exc.value.code == "workbuddy_account_not_found"
    assert "acct-not-there" in exc.value.message

    with pytest.raises(LLMError) as exc2:
        wb.fetch_credits(root, missing_cfg, llm)
    assert exc2.value.code == "workbuddy_account_not_found"

    with pytest.raises(LLMError) as exc3:
        wb.stream_chat(root, missing_cfg, llm, [{"role": "user", "content": "你好"}])
    assert exc3.value.code == "workbuddy_account_not_found"

    empty_root = tmp_path / "root-empty"
    empty_vault = tmp_path / "vault-empty"
    empty_cfg = make_cfg(empty_root, vault_dir=str(empty_vault), region="cn", account_id="")
    with pytest.raises(LLMError) as exc4:
        wb.fetch_catalog(empty_root, empty_cfg, llm)
    assert exc4.value.code == "workbuddy_no_account"
    with pytest.raises(LLMError) as exc5:
        wb.fetch_credits(empty_root, empty_cfg, llm)
    assert exc5.value.code == "workbuddy_no_account"
    with pytest.raises(LLMError) as exc6:
        wb.stream_chat(empty_root, empty_cfg, llm, [{"role": "user", "content": "你好"}])
    assert exc6.value.code == "workbuddy_no_account"


def test_concurrent_first_requests_do_not_corrupt_store(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    vault = tmp_path / "vault"
    access = "concurrent-access-token"
    refresh = "concurrent-refresh-token"
    write_vault_account(vault, "acct-concurrent", access=access, refresh=refresh)
    cfg = make_cfg(root, vault_dir=str(vault), region="cn", account_id="")
    llm = make_llm()
    barrier = threading.Barrier(2)
    results: list[float] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            credits = wb.fetch_credits(root, cfg, llm)
            with guard:
                results.append(float(credits.total))
        except BaseException as exc:  # noqa: BLE001
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(results) == 2
    assert all(abs(value - 100.0) < 1e-6 for value in results)

    raw = (root / "workbuddy_accounts.json").read_text(encoding="utf-8")
    assert access not in raw
    assert refresh not in raw
    records = wb.WorkBuddyAccountStore(root).load()
    assert len(records) == 1
    assert records[0].region == "cn"
    assert records[0].account_id == "acct-concurrent"


def test_parse_credits_amounts_and_zero_amount_fields():
    now = 1_700_000_000_000
    credits = wb._parse_credits_data(
        {
            "Response": {
                "Data": {
                    "Accounts": [
                        {
                            "PackageName": "短期包",
                            "CapacityUnit": "credits",
                            "CapacityType": 1,
                            "CapacityRemain": 300,
                            "CapacitySize": 500,
                            "ExpiredTime": now + DAY_MS,
                        },
                        {
                            "PackageName": "月度积分",
                            "CapacityUnit": "credits",
                            "CapacityType": 4,
                            "CycleCapacityRemain": 500,
                            "CycleCapacitySize": 2000,
                            "CycleEndTime": now + 2 * DAY_MS,
                        },
                    ]
                }
            }
        },
        "cn",
        "acct-amount",
        now,
    )
    assert credits.expiring_soon is True
    assert credits.resetting_soon is True
    assert credits.expiring_amount == 300.0
    assert credits.resetting_amount == 500.0
    assert credits.total == pytest.approx(800.0)

    zero = wb._parse_credits_data(
        {
            "Response": {
                "Data": {
                    "Accounts": [
                        {
                            "PackageName": "月度积分",
                            "CapacityUnit": "credits",
                            "CapacityType": 4,
                            "CycleCapacityRemain": 500,
                            "CycleEndTime": now + 20 * DAY_MS,
                        }
                    ]
                }
            }
        },
        "cn",
        "acct-zero",
        now,
    )
    assert zero.expiring_soon is False
    assert zero.resetting_soon is False
    assert zero.expiring_amount == 0.0
    assert zero.resetting_amount == 0.0


def external_vault_doc(
    account_id: str,
    uid: str,
    *,
    access: str = "external-access-token",
    refresh: str = "external-refresh-token",
    nickname: str = "外部账号",
) -> dict:
    return {
        "version": 1,
        "accountId": account_id,
        "account": {"uid": uid, "nickname": nickname, "displayName": nickname},
        "auth": {
            "accessToken": access,
            "refreshToken": refresh,
            "expiresAt": int(time.time()) + 3600,
        },
        "externalMarker": "must-stay-unchanged",
    }


def write_external_vault(path: Path, doc: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def test_imported_bundle_accounts_are_detached_from_external_vault(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    external = write_external_vault(
        tmp_path / "other-vault" / "cn" / "acct-other.json",
        external_vault_doc("acct-other", "uid-other"),
    )
    original_hash = hashlib.sha256(external.read_bytes()).hexdigest()
    entry = make_entry(
        "acct-imported",
        access="import-access-token",
        refresh="import-refresh-token",
        source="vault",
        vault_path=str(external),
    )

    assert wb.import_accounts_payload(root, {"version": 1, "accounts": [entry]}) == 1
    record = wb.WorkBuddyAccountStore(root).load()[0]
    assert record.account_id == "acct-imported"
    assert record.source == "copy"
    assert record.vault_path == ""
    assert record.uid == "uid-acct-imported"
    assert record.access_token == "import-access-token"
    assert record.refresh_token == "import-refresh-token"

    exported = wb.export_accounts_payload(root)
    exported_entry = exported["accounts"][0]
    assert "vault_path" not in exported_entry
    assert "source" not in exported_entry
    assert str(external) not in json.dumps(exported, ensure_ascii=False)
    assert hashlib.sha256(external.read_bytes()).hexdigest() == original_hash


def test_imported_account_refresh_never_reads_or_writes_external_vault(tmp_path: Path, wb_server):
    root = tmp_path / "TeacherAgent"
    external = write_external_vault(
        tmp_path / "other-vault" / "cn" / "acct-other.json",
        external_vault_doc(
            "acct-other",
            "uid-other",
            access="external-access-token",
            refresh="external-refresh-token",
        ),
    )
    original_bytes = external.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()
    original_mtime_ns = external.stat().st_mtime_ns
    entry = make_entry(
        "acct-imported",
        access="test-access-token-1",
        refresh="test-refresh-token-1",
        source="vault",
        vault_path=str(external),
    )
    wb.import_accounts_payload(root, {"version": 1, "accounts": [entry]})
    assert wb.WorkBuddyAccountStore(root).load()[0].source == "copy"

    wb_server.valid_access_tokens = {"tok-access-2"}
    wb_server.refresh_expected_tokens = {"test-refresh-token-1"}
    wb_server.add_refreshed_token = True
    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["导入副本刷新成功"], "finish_reason": "stop"}
    ]
    cfg = make_cfg(root, model="glm-4.5")
    result = wb.stream_chat(
        root,
        cfg,
        make_llm(first_token_timeout=2.0, total_timeout=5.0),
        [{"role": "user", "content": "q"}],
    )

    assert result.text == "导入副本刷新成功"
    assert result.attempts == 2
    assert result.wrote_back_vault is False
    assert [r["path"] for r in wb_server.requests] == [
        "/v2/chat/completions",
        "/v2/plugin/auth/token/refresh",
        "/v2/chat/completions",
    ]
    chat1, _refresh, chat2 = wb_server.requests
    assert chat1["headers"].get("authorization") == "Bearer test-access-token-1"
    assert chat2["headers"].get("authorization") == "Bearer tok-access-2"

    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.account_id == "acct-imported"
    assert stored.uid == "uid-acct-imported"
    assert stored.source == "copy"
    assert stored.vault_path == ""
    assert stored.access_token == "tok-access-2"
    assert stored.refresh_token == "tok-refresh-2"
    assert external.read_bytes() == original_bytes
    assert hashlib.sha256(external.read_bytes()).hexdigest() == original_hash
    assert external.stat().st_mtime_ns == original_mtime_ns
    raw_store = (root / "workbuddy_accounts.json").read_text(encoding="utf-8")
    assert "external-access-token" not in raw_store
    assert "external-refresh-token" not in raw_store


@pytest.mark.parametrize(
    ("folder", "doc_account_id", "doc_uid"),
    [
        ("cn", "acct-other", "uid-legacy"),
        ("cn", "acct-legacy", "uid-other"),
        ("global", "acct-legacy", "uid-legacy"),
    ],
    ids=["account_id_mismatch", "uid_mismatch", "region_mismatch"],
)
def test_legacy_vault_refresh_skips_identity_mismatch_and_detaches(
    tmp_path: Path,
    wb_server,
    caplog,
    folder: str,
    doc_account_id: str,
    doc_uid: str,
):
    caplog.set_level("WARNING", logger="teacherhelper.workbuddy")
    root = tmp_path / "TeacherAgent"
    external = write_external_vault(
        tmp_path / "legacy-vault" / folder / "acct-legacy.json",
        external_vault_doc(
            doc_account_id,
            doc_uid,
            access="disk-other-access-token",
            refresh="disk-other-refresh-token",
            nickname="外部账号",
        ),
    )
    original_bytes = external.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()
    original_mtime_ns = external.stat().st_mtime_ns

    store = wb.WorkBuddyAccountStore(root)
    store.save(
        [
            wb._Account(
                region="cn",
                account_id="acct-legacy",
                uid="uid-legacy",
                nickname="Legacy 用户",
                auth={
                    "accessToken": "test-access-token-1",
                    "refreshToken": "test-refresh-token-1",
                },
                source="vault",
                vault_path=str(external),
            )
        ]
    )

    wb_server.valid_access_tokens = {"tok-access-2"}
    wb_server.refresh_expected_tokens = {"test-refresh-token-1"}
    wb_server.add_refreshed_token = True
    wb_server.chat_actions = [
        {"kind": "sse", "chunks": ["本机刷新成功"], "finish_reason": "stop"}
    ]
    cfg = make_cfg(root, model="glm-4.5")
    result = wb.stream_chat(
        root,
        cfg,
        make_llm(first_token_timeout=2.0, total_timeout=5.0),
        [{"role": "user", "content": "q"}],
    )

    assert result.text == "本机刷新成功"
    assert result.attempts == 2
    assert result.wrote_back_vault is False
    assert [r["path"] for r in wb_server.requests] == [
        "/v2/chat/completions",
        "/v2/plugin/auth/token/refresh",
        "/v2/chat/completions",
    ]
    assert wb_server.requests[-1]["headers"].get("authorization") == "Bearer tok-access-2"
    assert external.read_bytes() == original_bytes
    assert hashlib.sha256(external.read_bytes()).hexdigest() == original_hash
    assert external.stat().st_mtime_ns == original_mtime_ns
    assert "跳过身份不一致" in caplog.text
    for secret_value in (
        "tok-access-2",
        "tok-refresh-2",
        "disk-other-access-token",
        "disk-other-refresh-token",
    ):
        assert secret_value not in caplog.text

    stored = store.load()[0]
    assert stored.region == "cn"
    assert stored.account_id == "acct-legacy"
    assert stored.uid == "uid-legacy"
    assert stored.nickname == "Legacy 用户"
    assert stored.access_token == "tok-access-2"
    assert stored.refresh_token == "tok-refresh-2"
    assert stored.source == "copy"
    assert stored.vault_path == ""
    raw_store = (root / "workbuddy_accounts.json").read_text(encoding="utf-8")
    assert "disk-other-access-token" not in raw_store
    assert "disk-other-refresh-token" not in raw_store


def test_config_export_import_workbuddy_accounts_roundtrip_detached(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    external = write_external_vault(
        tmp_path / "external-vault" / "cn" / "acct-other.json",
        external_vault_doc("acct-other", "uid-other"),
    )
    original_hash = hashlib.sha256(external.read_bytes()).hexdigest()
    entry = make_entry(
        "acct-config",
        access="config-access-token",
        refresh="config-refresh-token",
        source="vault",
        vault_path=str(external),
    )
    wb.import_accounts_payload(root, {"version": 1, "accounts": [entry]})
    target = tmp_path / "export.json"
    passphrase = "test-passphrase"
    ConfigManager(StoragePaths.from_root(root)).export_config(target, passphrase=passphrase)
    export_text = target.read_text(encoding="utf-8")
    assert "config-access-token" not in export_text
    assert "config-refresh-token" not in export_text
    assert "vault_path" not in export_text

    fresh_root = tmp_path / "FreshTeacherAgent"
    ConfigManager(StoragePaths.from_root(fresh_root)).import_config(target, passphrase=passphrase)
    stored = wb.WorkBuddyAccountStore(fresh_root).load()
    assert len(stored) == 1
    assert stored[0].account_id == "acct-config"
    assert stored[0].access_token == "config-access-token"
    assert stored[0].refresh_token == "config-refresh-token"
    assert stored[0].source == "copy"
    assert stored[0].vault_path == ""

    wrong_root = tmp_path / "WrongTeacherAgent"
    with pytest.raises(ConfigError) as exc_info:
        ConfigManager(StoragePaths.from_root(wrong_root)).import_config(
            target,
            passphrase="wrong-passphrase",
        )
    assert exc_info.value.code == "import_decrypt_failed"
    assert not (wrong_root / "workbuddy_accounts.json").exists()
    assert hashlib.sha256(external.read_bytes()).hexdigest() == original_hash

# ---------------------------------------------------------------------------
# WorkBuddy CN OAuth 扫码登录
# ---------------------------------------------------------------------------

OAUTH_TEST_BASE = "http://127.0.0.1:9"


class _OAuthHTTP:
    """Monkeypatch 版 _http_request_raw：只走内存队列，不触网。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.responses: dict[tuple[str, str], list] = {}

    def add(self, method: str, path: str, *responses) -> None:
        self.responses.setdefault((method, path), []).extend(responses)

    def __call__(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        self.requests.append(
            {
                "method": method,
                "path": parts.path,
                "query": parse_qs(parts.query),
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        queue = self.responses.get((method, parts.path))
        assert queue, f"unexpected request: {method} {parts.path}"
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        status, payload = item
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return status, payload


@pytest.fixture
def oauth_http(monkeypatch):
    http = _OAuthHTTP()
    monkeypatch.setattr(wb, "_http_request_raw", http)
    monkeypatch.setattr(wb, "CN_BILLING_BASE", OAUTH_TEST_BASE)
    with wb._OAUTH_LOCK:
        wb._OAUTH_SESSIONS.clear()
    try:
        yield http
    finally:
        with wb._OAUTH_LOCK:
            wb._OAUTH_SESSIONS.clear()


def _oauth_seed_state(http, state: str = "st-1", auth_url: str | None = None) -> None:
    if auth_url is None:
        auth_url = f"https://www.codebuddy.cn/login?state={state}"
    http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (200, {"code": 0, "data": {"state": state, "authUrl": auth_url}}),
    )


def _oauth_profile_payload(uid: str, nickname: str = "扫码用户", **extra) -> dict:
    data = {"uid": uid, "nickname": nickname}
    data.update(extra)
    return {"code": 0, "data": data}


def _oauth_jwt(payload: dict) -> str:
    def part(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(payload)}.signature"


def test_oauth_start_request_contract_and_url_validation(oauth_http):
    state1 = "state-a-1"
    auth_url1 = "https://www.codebuddy.cn/login?state=state-a-1&x=1"
    _oauth_seed_state(oauth_http, state1, auth_url1)
    before = int(time.time() * 1000)
    start1 = wb.oauth_start(timeout=7.0)
    after = int(time.time() * 1000)

    req = oauth_http.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == wb.OAUTH_AUTH_STATE_PATH
    assert req["path"] == "/v2/plugin/auth/state"
    assert req["query"] == {"platform": ["workbuddy"]}
    assert req["headers"]["Content-Type"] == "application/json"
    assert req["headers"]["Accept"] == "application/json"
    assert req["body"] == b"{}"
    assert req["timeout"] == 7.0

    assert start1.login_id.startswith("wbo_") and len(start1.login_id) == 36
    assert start1.auth_url == auth_url1
    assert start1.expires_in == 600
    assert start1.region == "cn"
    assert before + 600_000 <= start1.expires_at_ms <= after + 600_000

    # 缺省 authUrl 用登录页兜底，state 做 URL 编码；code=200 也接受。
    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (200, {"code": 200, "data": {"state": "st 2/x"}}),
    )
    start2 = wb.oauth_start()
    assert start2.login_id != start1.login_id
    assert start2.auth_url == f"{OAUTH_TEST_BASE}/login?state=st%202%2Fx"

    # 非 http(s) 的 authUrl 与缺失 state 都拒绝。
    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (200, {"code": 0, "data": {"state": "st-bad", "authUrl": "ftp://example.com/login"}}),
    )
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.retryable is False

    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (200, {"code": 0, "data": {"authUrl": "https://example.com/login"}}),
    )
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.retryable is False

    assert wb.oauth_cancel(start1.login_id) is True
    assert wb.oauth_cancel(start2.login_id) is True


def test_oauth_start_accepts_official_subdomain_and_loopback_auth_urls(oauth_http):
    cases = [
        ("official", "https://www.codebuddy.cn/login?state={state}"),
        ("subdomain", "https://app.codebuddy.cn/login?state={state}"),
        ("loopback", OAUTH_TEST_BASE + "/login?state={state}"),
        ("localhost", "http://localhost:1234/login?state={state}"),
    ]
    for index, (_name, template) in enumerate(cases):
        state = f"state-ok-{index}"
        auth_url = template.format(state=state)
        _oauth_seed_state(oauth_http, state, auth_url)
        start = wb.oauth_start()
        assert start.auth_url == auth_url
        with wb._OAUTH_LOCK:
            assert start.login_id in wb._OAUTH_SESSIONS
        assert wb.oauth_cancel(start.login_id) is True
    with wb._OAUTH_LOCK:
        assert wb._OAUTH_SESSIONS == {}


def test_oauth_poll_pending_then_success_saves_dpapi_account(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    state = "state-b"
    _oauth_seed_state(oauth_http, state)
    token_data = {
        "accessToken": "oauth-access-b",
        "refreshToken": "oauth-refresh-b",
        "expiresAt": 1893456000000,
        "refreshExpiresAt": 1893542400,
        "domain": "codebuddy.cn",
        "enterpriseId": "ent-b",
    }
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (200, {"code": 11217, "msg": "login ing..."}),
        (200, {"code": 0, "data": token_data}),
    )
    oauth_http.add(
        "GET",
        wb.OAUTH_ACCOUNT_PATH,
        (
            200,
            {
                "code": 0,
                "data": {
                    "account": {
                        "uid": "uid-b",
                        "nickname": "扫码用户",
                        "uin": 10001,
                        "enterpriseId": "ent-b",
                    }
                },
            },
        ),
    )
    start = wb.oauth_start()

    pending = wb.oauth_poll(root, start.login_id)
    assert pending.done is False
    assert pending.account is None
    assert pending.account_id == ""
    with wb._OAUTH_LOCK:
        assert start.login_id in wb._OAUTH_SESSIONS

    token_req = oauth_http.requests[1]
    assert token_req["method"] == "GET"
    assert token_req["path"] == wb.OAUTH_AUTH_TOKEN_PATH
    assert token_req["query"] == {"state": [state]}
    assert token_req["headers"]["Accept"] == "application/json"

    done = wb.oauth_poll(root, start.login_id)
    expected_id = hashlib.sha256(("workbuddy\0" + "10001").encode("utf-8")).hexdigest()[:24]
    assert done.done is True
    assert done.account_id == expected_id
    assert done.account_name == "扫码用户"
    assert done.account is not None
    assert done.account.region == "cn"
    assert done.account.account_id == expected_id
    assert done.account.uid == "uid-b"
    assert done.account.nickname == "扫码用户"
    assert done.account.domain == "codebuddy.cn"
    assert done.account.expires_at == 1893456000
    assert done.account.refresh_expires_at == 1893542400
    assert done.account.source == "oauth"
    assert done.account.vault_path == ""

    account_req = oauth_http.requests[3]
    assert account_req["method"] == "GET"
    assert account_req["path"] == wb.OAUTH_ACCOUNT_PATH
    assert account_req["headers"]["Authorization"] == "Bearer oauth-access-b"
    assert account_req["headers"]["Accept"] == "application/json"
    assert account_req["headers"]["X-Domain"] == "codebuddy.cn"

    stored = wb.WorkBuddyAccountStore(root).load()
    assert len(stored) == 1
    record = stored[0]
    assert record.region == "cn"
    assert record.account_id == expected_id
    assert record.uid == "uid-b"
    assert record.nickname == "扫码用户"
    assert record.domain == "codebuddy.cn"
    assert record.source == "oauth"
    assert record.vault_path == ""
    assert record.access_token == "oauth-access-b"
    assert record.refresh_token == "oauth-refresh-b"
    assert record.enterprise_id == "ent-b"
    assert type(record.auth["expiresAt"]) is int and record.auth["expiresAt"] == 1893456000
    assert type(record.auth["refreshExpiresAt"]) is int and record.auth["refreshExpiresAt"] == 1893542400
    assert abs(int(record.auth["lastRefreshTime"]) - int(time.time())) < 10

    raw_store = (root / "workbuddy_accounts.json").read_text(encoding="utf-8")
    assert "oauth-access-b" not in raw_store
    assert "oauth-refresh-b" not in raw_store

    # 会话一次性：成功后再 poll 视为过期，且不再请求上游。
    requests_before = len(oauth_http.requests)
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_expired"
    assert exc_info.value.retryable is False
    assert len(oauth_http.requests) == requests_before

    # 同一账号重复扫码 -> 替换，不重复。
    _oauth_seed_state(oauth_http, "state-b2")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (
            200,
            {
                "code": 0,
                "data": {
                    "accessToken": "oauth-access-b2",
                    "refreshToken": "oauth-refresh-b2",
                    "expiresAt": 1893456000000,
                    "domain": "codebuddy.cn",
                },
            },
        ),
    )
    oauth_http.add(
        "GET",
        wb.OAUTH_ACCOUNT_PATH,
        (200, _oauth_profile_payload("uid-b", "扫码用户", uin=10001)),
    )
    start2 = wb.oauth_start()
    again = wb.oauth_poll(root, start2.login_id)
    assert again.done is True
    assert again.account_id == expected_id
    reloaded = wb.WorkBuddyAccountStore(root).load()
    assert len(reloaded) == 1
    assert reloaded[0].access_token == "oauth-access-b2"
    assert reloaded[0].refresh_token == "oauth-refresh-b2"
    assert reloaded[0].source == "oauth"


def test_oauth_profile_failure_falls_back_to_legacy_endpoint(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    _oauth_seed_state(oauth_http, "state-c1")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (200, {"code": 0, "data": {"accessToken": "tok-c1", "refreshToken": "", "expiresIn": 3600}}),
    )
    oauth_http.add("GET", wb.OAUTH_ACCOUNT_PATH, (500, {"code": 500, "message": "account unavailable"}))
    oauth_http.add(
        "GET",
        wb.OAUTH_LEGACY_ACCOUNT_PATH,
        (
            200,
            {
                "code": 0,
                "data": {
                    "user": {
                        "userId": "legacy-uid",
                        "nickname": "旧接口用户",
                        "name": "Legacy Name",
                    }
                },
            },
        ),
    )
    start = wb.oauth_start()
    result = wb.oauth_poll(root, start.login_id)
    expected_id = hashlib.sha256(("workbuddy\0" + "legacy-uid").encode("utf-8")).hexdigest()[:24]
    assert result.done is True
    assert result.account_id == expected_id
    assert result.account is not None
    assert result.account.uid == "legacy-uid"
    assert result.account.nickname == "旧接口用户"
    assert result.account.display_name == "Legacy Name"
    assert result.account.source == "oauth"
    assert [r["path"] for r in oauth_http.requests] == [
        wb.OAUTH_AUTH_STATE_PATH,
        wb.OAUTH_AUTH_TOKEN_PATH,
        wb.OAUTH_ACCOUNT_PATH,
        wb.OAUTH_LEGACY_ACCOUNT_PATH,
    ]
    legacy_req = oauth_http.requests[3]
    assert legacy_req["headers"]["Authorization"] == "Bearer tok-c1"
    assert legacy_req["headers"]["Accept"] == "application/json"
    assert "X-Domain" not in legacy_req["headers"]


def test_oauth_profile_missing_uid_also_falls_back_to_legacy(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    _oauth_seed_state(oauth_http, "state-c1b")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (200, {"code": 0, "data": {"accessToken": "tok-c1b", "refreshToken": "ref-c1b"}}),
    )
    oauth_http.add(
        "GET",
        wb.OAUTH_ACCOUNT_PATH,
        (200, {"code": 0, "data": {"nickname": "没有 uid 的资料"}}),
    )
    oauth_http.add(
        "GET",
        wb.OAUTH_LEGACY_ACCOUNT_PATH,
        (200, {"code": 0, "data": {"account": {"uid": "legacy-uid-2", "displayName": "旧账号"}}}),
    )
    start = wb.oauth_start()
    result = wb.oauth_poll(root, start.login_id)
    expected_id = hashlib.sha256(("workbuddy\0" + "legacy-uid-2").encode("utf-8")).hexdigest()[:24]
    assert result.done is True
    assert result.account_id == expected_id
    assert result.account is not None
    assert result.account.uid == "legacy-uid-2"
    assert result.account.display_name == "旧账号"
    assert [r["path"] for r in oauth_http.requests][2:] == [
        wb.OAUTH_ACCOUNT_PATH,
        wb.OAUTH_LEGACY_ACCOUNT_PATH,
    ]


def test_oauth_profile_failures_fall_back_to_jwt_identity(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    token = _oauth_jwt(
        {
            "sub": "jwt-sub-1",
            "nickname": "JWT 用户",
            "uin": 7788,
            "preferred_username": "jwt_user",
        }
    )
    _oauth_seed_state(oauth_http, "state-c2")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (
            200,
            {
                "code": 0,
                "data": {"accessToken": token, "refreshToken": "r-jwt", "domain": "jwt.example"},
            },
        ),
    )
    oauth_http.add("GET", wb.OAUTH_ACCOUNT_PATH, wb._MetaNetworkError("连接被拒绝"))
    oauth_http.add("GET", wb.OAUTH_LEGACY_ACCOUNT_PATH, (200, b"not-json"))
    start = wb.oauth_start()
    result = wb.oauth_poll(root, start.login_id)
    expected_id = hashlib.sha256(("workbuddy\0" + "7788").encode("utf-8")).hexdigest()[:24]
    assert result.done is True
    assert result.account_id == expected_id
    assert result.account is not None
    assert result.account.uid == "jwt-sub-1"
    assert result.account.nickname == "JWT 用户"
    assert result.account.display_name == "jwt_user"
    assert result.account.domain == "jwt.example"
    assert result.account.source == "oauth"
    for req in oauth_http.requests[2:]:
        assert req["headers"]["Authorization"] == f"Bearer {token}"
        assert req["headers"]["X-Domain"] == "jwt.example"

    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.uid == "jwt-sub-1"
    assert stored.nickname == "JWT 用户"
    raw_store = (root / "workbuddy_accounts.json").read_text(encoding="utf-8")
    assert token not in raw_store


def test_oauth_profile_failures_without_jwt_identity_raise(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    _oauth_seed_state(oauth_http, "state-c3")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (200, {"code": 0, "data": {"accessToken": "opaque-token-not-jwt", "refreshToken": "ref-c3"}}),
    )
    oauth_http.add("GET", wb.OAUTH_ACCOUNT_PATH, (500, {"code": 500}))
    oauth_http.add("GET", wb.OAUTH_LEGACY_ACCOUNT_PATH, (404, {"code": 404}))
    start = wb.oauth_start()
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_identity"
    assert exc_info.value.retryable is False
    assert "无法识别这个账号" in exc_info.value.message
    assert wb.WorkBuddyAccountStore(root).load() == []
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_expired"


def test_oauth_token_time_fields_conversion(oauth_http, tmp_path: Path):
    cases = [
        ("ms", {"expiresAt": 1893456000000, "refreshExpiresAt": 1893542400000}, "abs", 1893456000, 1893542400),
        ("sec", {"expires_at": 1893456001, "refresh_expires_at": 1893542401}, "abs", 1893456001, 1893542401),
        ("rel", {"expiresIn": 3600, "refreshExpiresIn": 7200}, "rel", 3600, 7200),
        ("missing", {}, "zero", 0, 0),
    ]
    for name, extra, kind, exp_value, refresh_value in cases:
        root = tmp_path / name
        state = f"state-d-{name}"
        _oauth_seed_state(oauth_http, state)
        token_data = {"accessToken": f"access-{name}"}
        if name != "missing":
            token_data["refreshToken"] = "refresh-x"
        token_data.update(extra)
        oauth_http.add("GET", wb.OAUTH_AUTH_TOKEN_PATH, (200, {"code": 200, "data": token_data}))
        oauth_http.add(
            "GET",
            wb.OAUTH_ACCOUNT_PATH,
            (200, _oauth_profile_payload(f"uid-d-{name}", "过期测试")),
        )
        start = wb.oauth_start()
        before = int(time.time())
        result = wb.oauth_poll(root, start.login_id)
        after = int(time.time())
        assert result.done is True
        stored = wb.WorkBuddyAccountStore(root).load()[0]
        auth = stored.auth
        assert type(auth["expiresAt"]) is int
        assert type(auth["refreshExpiresAt"]) is int
        assert type(auth["lastRefreshTime"]) is int
        assert before <= auth["lastRefreshTime"] <= after
        if kind == "abs":
            assert auth["expiresAt"] == exp_value
            assert auth["refreshExpiresAt"] == refresh_value
        elif kind == "rel":
            assert before + exp_value <= auth["expiresAt"] <= after + exp_value
            assert before + refresh_value <= auth["refreshExpiresAt"] <= after + refresh_value
        else:
            assert auth["expiresAt"] == 0
            assert auth["refreshExpiresAt"] == 0
            assert auth["refreshToken"] == ""
        assert auth["domain"] == ""
        assert auth["enterpriseId"] == ""
        assert stored.source == "oauth"


def test_oauth_expired_unknown_and_cancelled_sessions_never_hit_upstream(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, "wbo_unknown")
    assert exc_info.value.code == "oauth_expired"
    assert exc_info.value.retryable is False
    assert exc_info.value.message == "登录二维码已过期或已取消，请重新开始。"
    assert oauth_http.requests == []

    _oauth_seed_state(oauth_http, "state-e1")
    start = wb.oauth_start()
    assert wb.oauth_cancel(start.login_id) is True
    assert wb.oauth_cancel(start.login_id) is False
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_expired"
    assert len(oauth_http.requests) == 1

    _oauth_seed_state(oauth_http, "state-e2")
    start2 = wb.oauth_start()
    with wb._OAUTH_LOCK:
        wb._OAUTH_SESSIONS[start2.login_id]["expires_at_ms"] = int(time.time() * 1000) - 1
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start2.login_id)
    assert exc_info.value.code == "oauth_expired"
    assert len(oauth_http.requests) == 2
    with wb._OAUTH_LOCK:
        assert start2.login_id not in wb._OAUTH_SESSIONS


def test_oauth_network_and_retryable_errors_do_not_leak_secrets(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"

    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, wb._MetaNetworkError("连接被拒绝"))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "network"
    assert exc_info.value.retryable is True
    assert "连接被拒绝" in exc_info.value.message

    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, (503, {"code": 503, "message": "上游繁忙"}))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.retryable is True

    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, (429, {"code": 429, "message": "上游限流"}))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.retryable is True

    secret_state = "STATE-SECRET-4242"
    secret_url = "https://www.codebuddy.cn/login?state=STATE-SECRET-4242&token=TOKEN-SECRET-7777"
    _oauth_seed_state(oauth_http, secret_state, secret_url)
    start = wb.oauth_start()

    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (503, {"message": "upstream busy"}),
        (429, {"message": "too many"}),
        wb._MetaNetworkError("请求超时"),
        (400, {"code": 400, "message": "bad state"}),
        (200, {"code": 11217, "msg": "login ing..."}),
    )
    for _ in range(3):
        with pytest.raises(LLMError) as exc_info:
            wb.oauth_poll(root, start.login_id)
        assert exc_info.value.code == "network"
        assert exc_info.value.retryable is True
        message = exc_info.value.message
        assert secret_state not in message
        assert "TOKEN-SECRET-7777" not in message
        assert "codebuddy.cn" not in message
        with wb._OAUTH_LOCK:
            assert start.login_id in wb._OAUTH_SESSIONS

    assert wb.oauth_poll(root, start.login_id).done is False
    with wb._OAUTH_LOCK:
        assert start.login_id in wb._OAUTH_SESSIONS
    assert wb.oauth_poll(root, start.login_id).done is False
    with wb._OAUTH_LOCK:
        assert start.login_id in wb._OAUTH_SESSIONS
    assert wb.oauth_cancel(start.login_id) is True


def test_oauth_account_refresh_keeps_source_and_export_import_roundtrip(
    oauth_http, tmp_path: Path, monkeypatch
):
    root = tmp_path / "TeacherAgent"
    _oauth_seed_state(oauth_http, "state-g")
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (
            200,
            {
                "code": 0,
                "data": {
                    "accessToken": "old-access",
                    "refreshToken": "old-refresh",
                    "expiresAt": int(time.time()) - 60,
                },
            },
        ),
    )
    oauth_http.add("GET", wb.OAUTH_ACCOUNT_PATH, (200, _oauth_profile_payload("uid-g", "刷新用户")))
    start = wb.oauth_start()
    assert wb.oauth_poll(root, start.login_id).done is True

    vault_touched = {"write": False}

    def _forbid_vault_write(*args, **kwargs):
        vault_touched["write"] = True
        raise AssertionError("oauth account must not write vault")

    monkeypatch.setattr(wb, "_write_vault_update", _forbid_vault_write)

    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.source == "oauth"
    assert stored.vault_path == ""
    account_id = stored.account_id

    oauth_http.add(
        "POST",
        wb.REFRESH_PATH,
        (
            200,
            {
                "code": 0,
                "data": {
                    "accessToken": "new-access",
                    "refreshToken": "new-refresh",
                    "expiresIn": 7200,
                    "refreshExpiresIn": 86400,
                    "domain": "new.example",
                },
            },
        ),
    )
    session = wb._Session(stored)
    before = int(time.time())
    wb._refresh_session(root, session, timeout=5.0)
    after = int(time.time())

    refresh_req = oauth_http.requests[-1]
    assert refresh_req["method"] == "POST"
    assert refresh_req["path"] == wb.REFRESH_PATH
    assert session.wrote_back_vault is False
    assert vault_touched["write"] is False

    reloaded = wb.WorkBuddyAccountStore(root).load()
    assert len(reloaded) == 1
    refreshed = reloaded[0]
    assert refreshed.account_id == account_id
    assert refreshed.uid == "uid-g"
    assert refreshed.nickname == "刷新用户"
    assert refreshed.source == "oauth"
    assert refreshed.vault_path == ""
    assert refreshed.access_token == "new-access"
    assert refreshed.refresh_token == "new-refresh"
    assert refreshed.domain == "new.example"
    assert before + 7200 <= refreshed.auth["expiresAt"] <= after + 7200
    assert before + 86400 <= refreshed.auth["refreshExpiresAt"] <= after + 86400
    assert before <= refreshed.auth["lastRefreshTime"] <= after
    assert session.account.source == "oauth"

    payload = wb.export_accounts_payload(root)
    assert len(payload["accounts"]) == 1
    entry = payload["accounts"][0]
    assert set(entry.keys()) == {"region", "account_id", "uid", "nickname", "display_name", "domain", "auth"}
    assert "source" not in entry
    assert "vault_path" not in entry
    assert entry["region"] == "cn"
    assert entry["account_id"] == account_id
    assert entry["auth"]["accessToken"] == "new-access"

    fresh_root = tmp_path / "FreshTeacherAgent"
    assert wb.import_accounts_payload(fresh_root, payload) == 1
    imported = wb.WorkBuddyAccountStore(fresh_root).load()
    assert len(imported) == 1
    assert imported[0].source == "copy"
    assert imported[0].vault_path == ""
    assert imported[0].account_id == account_id
    assert imported[0].access_token == "new-access"
    assert imported[0].refresh_token == "new-refresh"
    assert imported[0].region == "cn"


def test_oauth_never_logs_sensitive_values(oauth_http, tmp_path: Path, caplog):
    root = tmp_path / "TeacherAgent"
    state_secret = "LOGSECRETSTATE123"
    access_secret = "LOGSECRETACCESS456"
    refresh_secret = "LOGSECRETREFRESH789"
    with caplog.at_level(logging.DEBUG):
        _oauth_seed_state(oauth_http, state_secret, f"https://www.codebuddy.cn/login?state={state_secret}")
        start = wb.oauth_start()
        oauth_http.add(
            "GET",
            wb.OAUTH_AUTH_TOKEN_PATH,
            (200, {"code": 11217, "msg": "login ing...", "data": {"state": state_secret}}),
            (
                200,
                {
                    "code": 0,
                    "data": {
                        "accessToken": access_secret,
                        "refreshToken": refresh_secret,
                        "domain": "log.example",
                    },
                },
            ),
        )
        oauth_http.add(
            "GET",
            wb.OAUTH_ACCOUNT_PATH,
            (200, {"code": 0, "data": {"uid": "log-uid", "nickname": "日志用户"}}),
        )
        assert wb.oauth_poll(root, start.login_id).done is False
        assert wb.oauth_poll(root, start.login_id).done is True

    text = caplog.text
    for forbidden in (
        state_secret,
        access_secret,
        refresh_secret,
        "accessToken",
        "refreshToken",
        "authUrl",
        "state",
    ):
        assert forbidden not in text

def test_oauth_start_rejects_malformed_and_error_responses(oauth_http):
    secret = "START-SECRET-500"
    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (500, {"code": 500, "message": f"state {secret} authUrl https://secret.invalid"}),
    )
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    err = exc_info.value
    assert err.code == "http_500"
    assert err.retryable is True
    assert "HTTP 500" in err.message
    assert secret not in err.message and "secret.invalid" not in err.message

    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, (200, b"<html>oops</html>"))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.retryable is False
    assert "格式无效" in exc_info.value.message

    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, (200, [1, 2, 3]))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "invalid_response"

    echo_state = "STATE-400-LEAK-SECRET-42"
    echo_url = f"https://www.codebuddy.cn/login?state={echo_state}&token=TOKEN-LEAK-77"
    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (400, {"code": 400, "message": f"invalid state {echo_state} authUrl {echo_url}"}),
    )
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    err = exc_info.value
    assert err.code == "http_400"
    assert err.retryable is False
    for forbidden in (echo_state, echo_url, "www.codebuddy.cn", "http://", "https://", "TOKEN-LEAK-77"):
        assert forbidden not in err.message

    envelope_state = "STATE-ENVELOPE-SECRET-88"
    oauth_http.add("POST", wb.OAUTH_AUTH_STATE_PATH, (200, {"code": 14001, "message": "平台维护"}))
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "oauth_error"
    assert exc_info.value.retryable is False
    assert "平台维护" not in exc_info.value.message
    assert "14001" in exc_info.value.message

    oauth_http.add(
        "POST",
        wb.OAUTH_AUTH_STATE_PATH,
        (200, {"code": 14002, "message": f"bad state {envelope_state}"}),
    )
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_start()
    assert exc_info.value.code == "oauth_error"
    assert exc_info.value.retryable is False
    assert envelope_state not in exc_info.value.message
    assert "14002" in exc_info.value.message

    bad_url_templates = (
        "javascript:alert(1)",
        "https:///login",
        "data:text/html,hi",
        "ftp://www.codebuddy.cn/login?state={state}",
        "http://www.codebuddy.cn/login?state={state}",
        "https://evil.example/login?state={state}",
        "https://www.codebuddy.cn.evil.example/login?state={state}",
        "https://user:pass@www.codebuddy.cn/login?state={state}",
        "http://example.com/login?state={state}",
        "https://www.codebuddy.cn/login",
        "https://www.codebuddy.cn/login?state=other-state",
    )
    for index, template in enumerate(bad_url_templates):
        state = f"st-bad-{index}"
        bad_url = template.format(state=state)
        oauth_http.add(
            "POST",
            wb.OAUTH_AUTH_STATE_PATH,
            (200, {"code": 0, "data": {"state": state, "authUrl": bad_url}}),
        )
        with pytest.raises(LLMError) as exc_info:
            wb.oauth_start()
        err = exc_info.value
        assert err.code == "invalid_response"
        assert err.retryable is False
        assert err.message
        assert bad_url not in err.message
        assert state not in err.message
        assert "http://" not in err.message and "https://" not in err.message

    with wb._OAUTH_LOCK:
        assert wb._OAUTH_SESSIONS == {}


def test_oauth_poll_multiple_pending_forms_then_success(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    state = "state-multi"
    _oauth_seed_state(oauth_http, state)
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        (200, {"code": 11217, "msg": "login ing..."}),
        (200, {"code": 200, "data": {"state": state}}),
        (200, b"not-json"),
        (200, [1, 2]),
        (400, {"code": 400, "message": "bad state"}),
        (
            200,
            {
                "code": 0,
                "data": {
                    "accessToken": "tok-multi",
                    "refreshToken": "ref-multi",
                    "expiresIn": 3600,
                },
            },
        ),
    )
    oauth_http.add("GET", wb.OAUTH_ACCOUNT_PATH, (200, _oauth_profile_payload("uid-multi", "多次轮询")))
    start = wb.oauth_start()
    for _ in range(5):
        result = wb.oauth_poll(root, start.login_id)
        assert result.done is False
        assert result.account is None
        with wb._OAUTH_LOCK:
            assert start.login_id in wb._OAUTH_SESSIONS
    done = wb.oauth_poll(root, start.login_id)
    assert done.done is True
    assert done.account_id == hashlib.sha256(("workbuddy\0" + "uid-multi").encode("utf-8")).hexdigest()[:24]
    with wb._OAUTH_LOCK:
        assert start.login_id not in wb._OAUTH_SESSIONS
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_expired"


def test_oauth_poll_upstream_error_message_and_unknown_cancel(oauth_http, tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    secret = "POLL-STATE-SECRET-99"
    assert wb.oauth_cancel("wbo_never_existed") is False
    assert wb.oauth_cancel("") is False
    _oauth_seed_state(oauth_http, secret)
    oauth_http.add(
        "GET",
        wb.OAUTH_AUTH_TOKEN_PATH,
        # code 0/200 但没有 accessToken：即使带 errMsg/msg 也是继续等待，不能报错或消费会话。
        (200, {"code": 200, "data": {"errMsg": "二维码会话不存在", "state": secret}}),
        (200, {"code": 0, "msg": "等待扫码", "data": {"state": secret}}),
        (
            200,
            {
                "code": 0,
                "data": {
                    "accessToken": "tok-poll-final",
                    "refreshToken": "ref-poll-final",
                    "expiresIn": 3600,
                },
            },
        ),
    )
    oauth_http.add(
        "GET",
        wb.OAUTH_ACCOUNT_PATH,
        (200, _oauth_profile_payload("uid-poll-final", "轮询用户")),
    )
    start = wb.oauth_start()
    for _ in range(2):
        pending = wb.oauth_poll(root, start.login_id)
        assert pending.done is False
        assert pending.account is None
        assert pending.account_id == ""
        with wb._OAUTH_LOCK:
            assert start.login_id in wb._OAUTH_SESSIONS

    done = wb.oauth_poll(root, start.login_id)
    expected_id = hashlib.sha256(("workbuddy\0" + "uid-poll-final").encode("utf-8")).hexdigest()[:24]
    assert done.done is True
    assert done.account_id == expected_id
    with wb._OAUTH_LOCK:
        assert start.login_id not in wb._OAUTH_SESSIONS
    assert wb.oauth_cancel(start.login_id) is False
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start.login_id)
    assert exc_info.value.code == "oauth_expired"

    # 已知取消 -> True，重复取消 -> False；取消后 poll 不再请求上游。
    _oauth_seed_state(oauth_http, "state-cancel-2")
    start2 = wb.oauth_start()
    requests_before = len(oauth_http.requests)
    assert wb.oauth_cancel(start2.login_id) is True
    assert wb.oauth_cancel(start2.login_id) is False
    with pytest.raises(LLMError) as exc_info:
        wb.oauth_poll(root, start2.login_id)
    assert exc_info.value.code == "oauth_expired"
    assert len(oauth_http.requests) == requests_before


def test_oauth_store_compat_old_entries_and_oauth_sanitization(tmp_path: Path):
    root = tmp_path / "TeacherAgent"
    root.mkdir(parents=True, exist_ok=True)

    def _entry(region, account_id, source_marker="__absent__", vault_path_marker="__absent__"):
        item = {
            "region": region,
            "account_id": account_id,
            "uid": f"uid-{account_id}",
            "nickname": "老用户",
            "domain": "",
            "secret": wb.protect_secret(
                json.dumps({"accessToken": f"tok-{account_id}", "refreshToken": "ref"}, ensure_ascii=False)
            ),
        }
        if source_marker != "__absent__":
            item["source"] = source_marker
        if vault_path_marker != "__absent__":
            item["vault_path"] = vault_path_marker
        return item

    doc = {
        "version": 1,
        "accounts": [
            _entry("cn", "old-no-source"),
            _entry("cn", "oauth-with-stale-vault", source_marker="oauth", vault_path_marker="D:/legacy/vault/x.json"),
            _entry("cn", "unknown-source", source_marker="mystery", vault_path_marker="D:/kept/path.json"),
            {"region": "cn", "account_id": "missing-secret"},
            "not-a-dict",
            {"region": "", "account_id": "no-region", "secret": wb.protect_secret(json.dumps({"accessToken": "t"}))},
        ],
    }
    (root / "workbuddy_accounts.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    records = {a.account_id: a for a in wb.WorkBuddyAccountStore(root).load()}
    assert set(records) == {"old-no-source", "oauth-with-stale-vault", "unknown-source"}
    assert records["old-no-source"].source == "copy"
    assert records["old-no-source"].vault_path == ""
    assert records["oauth-with-stale-vault"].source == "oauth"
    assert records["oauth-with-stale-vault"].vault_path == ""
    assert records["unknown-source"].source == "copy"
    assert records["unknown-source"].vault_path == "D:/kept/path.json"
    infos = {i.account_id: i for i in wb.list_accounts(root, "", auto_import=False)}
    assert set(infos) == set(records)
    assert infos["oauth-with-stale-vault"].source == "oauth"
    assert infos["oauth-with-stale-vault"].vault_path == ""

    (root / "workbuddy_accounts.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        wb.list_accounts(root, "", auto_import=False)
    assert exc_info.value.code == "workbuddy_store_corrupt"


def test_workbuddy_vault_dir_defaults_when_missing_or_none_and_empty_preserved():
    # 缺失 workbuddy 段、缺失 vault_dir 键、vault_dir=None 都应回退默认目录。
    assert AppConfig.from_dict({}).workbuddy.vault_dir == DEFAULT_WORKBUDDY_VAULT_DIR
    assert AppConfig.from_dict({"workbuddy": {}}).workbuddy.vault_dir == DEFAULT_WORKBUDDY_VAULT_DIR
    assert (
        AppConfig.from_dict({"workbuddy": {"region": "cn"}}).workbuddy.vault_dir
        == DEFAULT_WORKBUDDY_VAULT_DIR
    )
    assert (
        AppConfig.from_dict({"workbuddy": {"vault_dir": None}}).workbuddy.vault_dir
        == DEFAULT_WORKBUDDY_VAULT_DIR
    )

    # 显式空串/纯空白是 OAuth-only 用户的合法配置，不能再被回填成默认目录。
    assert AppConfig.from_dict({"workbuddy": {"vault_dir": ""}}).workbuddy.vault_dir == ""
    assert AppConfig.from_dict({"workbuddy": {"vault_dir": "   "}}).workbuddy.vault_dir == ""
    assert (
        AppConfig.from_dict({"workbuddy": {"vault_dir": "  D:/custom/wb-vault  "}}).workbuddy.vault_dir
        == "D:/custom/wb-vault"
    )

    direct_empty = AppConfig(workbuddy=WorkBuddyConfig(vault_dir="")).sanitize()
    assert direct_empty.workbuddy.vault_dir == ""
    assert AppConfig().sanitize().workbuddy.vault_dir == DEFAULT_WORKBUDDY_VAULT_DIR


def test_workbuddy_vault_dir_empty_roundtrip_through_config_manager_and_json(tmp_path: Path):
    paths = StoragePaths.from_root(tmp_path / "TeacherAgent")
    manager = ConfigManager(paths)
    manager.load()
    manager.config.workbuddy.vault_dir = ""
    manager.config.workbuddy.account_id = "acct-empty-vault-roundtrip"
    manager.save()

    raw = json.loads(manager.config_path.read_text(encoding="utf-8"))
    assert raw["workbuddy"]["vault_dir"] == ""
    assert raw["workbuddy"]["account_id"] == "acct-empty-vault-roundtrip"

    reloaded = ConfigManager(paths)
    loaded = reloaded.load()
    assert loaded.workbuddy.vault_dir == ""
    assert loaded.workbuddy.account_id == "acct-empty-vault-roundtrip"

    reloaded.config.workbuddy.vault_dir = ""
    reloaded.save()
    raw_again = json.loads(paths.config_file.read_text(encoding="utf-8"))
    assert raw_again["workbuddy"]["vault_dir"] == ""
    assert raw_again["workbuddy"]["account_id"] == "acct-empty-vault-roundtrip"


# ---------------------------------------------------------------------------
# WorkBuddy 快路径联网搜索 / 可用账号判断
# ---------------------------------------------------------------------------


def _seed_search_account(
    root: Path,
    *,
    region: str = "cn",
    account_id: str = "acct-search",
    access: str = "search-access-token",
    refresh: str = "search-refresh-token",
    auth_domain: str = "",
) -> None:
    seed_accounts(
        root,
        make_entry(
            account_id,
            region=region,
            access=access,
            refresh=refresh,
            auth_domain=auth_domain,
        ),
    )


def _search_json(payload: dict) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_has_available_accounts_local_store_vault_and_no_accounts(tmp_path: Path, caplog):
    root = tmp_path / "wb-root"
    root.mkdir()
    vault = tmp_path / "wb-vault"

    assert wb.has_available_accounts(root) is False
    assert wb.has_available_accounts(root, "") is False
    assert wb.has_available_accounts(root, vault) is False
    assert list(root.iterdir()) == []

    vault_token = "vault-access-secret-xyz"
    write_vault_account(vault, "vault-acct", access=vault_token, refresh="vault-refresh-secret")
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.workbuddy"):
        assert wb.has_available_accounts(root, vault) is True
    assert vault_token not in caplog.text
    assert "vault-refresh-secret" not in caplog.text
    assert list(root.iterdir()) == []

    seed_accounts(
        root,
        make_entry("local-acct", access="local-access-secret", refresh="local-refresh-secret"),
    )
    assert wb.has_available_accounts(root, "") is True
    assert (root / "workbuddy_accounts.json").is_file()

    (root / "workbuddy_accounts.json").write_text("{broken", encoding="utf-8")
    assert wb.has_available_accounts(root, "") is False
    assert wb.has_available_accounts(root, vault) is True


def test_web_search_cn_request_shape_and_data_results_are_sanitized(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="cn-search-secret-token",
        refresh="cn-refresh-secret-token",
    )
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.search.test")

    calls: list[dict] = []
    payload = {
        "code": 0,
        "data": {
            "results": [
                {
                    "url": " https://example.com/a ",
                    "title": "  标题A  ",
                    "snippet": "  摘要A  ",
                    "date": " 2026-01-02 ",
                },
                {"url": "https://example.com/a", "title": "重复", "snippet": "重复"},
                {"url": "javascript:alert(1)", "title": "坏", "snippet": "x"},
                {"url": "https://example.com:bad/a", "title": "坏端口"},
                {
                    "url": "https://example.com/b",
                    "title": 123,
                    "snippet": None,
                    "publishedAt": "2026-01-03",
                },
                {"url": "https://example.com/c", "title": "第三", "snippet": "不会返回"},
            ]
        },
    }

    def fake_http(method, url, headers, body, timeout):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": bytes(body or b""),
                "timeout": timeout,
            }
        )
        return _search_json(payload)

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    items = wb.web_search(root, cfg, "  光合作用  ", max_results=2, timeout=1.5)
    assert len(items) == 2
    assert items[0]["url"] == "https://example.com/a"
    assert items[0]["title"] == "标题A"
    assert items[0]["snippet"] == "摘要A"
    assert items[0]["source_name"] == ""
    assert items[0]["date"] == "2026-01-02"
    assert items[1]["url"] == "https://example.com/b"
    assert items[1]["title"] == "123"
    assert items[1]["snippet"] == ""
    assert items[1]["source_name"] == ""
    assert items[1]["date"] == "2026-01-03"

    assert len(calls) == 1
    req = calls[0]
    assert req["method"] == "POST"
    assert req["url"] == "https://cn.search.test/agenttool/v1/search"
    assert req["headers"] == {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": "Bearer cn-search-secret-token",
    }
    assert json.loads(req["body"].decode("utf-8")) == {"query": "光合作用", "max_results": 2}
    assert req["timeout"] == 1.5

    assert wb.web_search(root, cfg, "   ", max_results=4, timeout=1.0) == []
    assert len(calls) == 1


def test_web_search_global_base_root_results_clamps_and_defaults_timeout(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        region="global",
        account_id="acct-global",
        access="global-search-secret-token",
        refresh="global-refresh-secret",
        auth_domain="workbuddy.ai",
    )
    cfg = make_cfg(root, region="global")
    monkeypatch.setattr(wb, "GLOBAL_BASE", "https://global.search.test")

    calls: list[dict] = []
    root_results = [
        {"url": f"https://global.example/{index}", "title": f"标题{index}", "snippet": f"摘要{index}"}
        for index in range(12)
    ]

    def fake_http(method, url, headers, body, timeout):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": bytes(body or b""),
                "timeout": timeout,
            }
        )
        return _search_json({"results": root_results})

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    items = wb.web_search(root, cfg, "全球搜索", max_results=99, timeout=0)
    assert len(items) == 10
    assert [item["url"] for item in items] == [f"https://global.example/{index}" for index in range(10)]
    assert len(calls) == 1
    req = calls[0]
    assert req["url"] == "https://global.search.test/agenttool/v1/search"
    assert req["headers"]["Authorization"] == "Bearer global-search-secret-token"
    assert set(req["headers"]) == {"Accept", "Content-Type", "Authorization"}
    assert json.loads(req["body"].decode("utf-8")) == {"query": "全球搜索", "max_results": 10}
    assert req["timeout"] == 8.0


def test_web_search_filters_unsafe_urls_dedupes_and_clamps_results(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.filter.test")

    calls: list[dict] = []
    raw_results = [
        {"url": " https://ok.example/a ", "title": "  A  ", "snippet": "  S  "},
        {"url": "https://ok.example/a", "title": "重复"},
        {"url": "http://ok.example/b", "title": "B"},
        {"url": "HTTPS://OK.example/C", "title": "C"},
        {"url": "javascript:alert(1)", "title": "js"},
        {"url": "ftp://ok.example/d", "title": "ftp"},
        {"url": "https:///no-host", "title": "nohost"},
        {"url": "https://ok.example:bad/x", "title": "badport"},
        {"url": "https://ok.example:70000/x", "title": "badport2"},
        {"url": "https://ok.example/e space", "title": "space"},
        "not-a-mapping",
        {"url": "https://ok.example/f", "title": "F"},
        {"url": "https://ok.example/g", "title": "G"},
        {"url": "https://ok.example/h", "title": "H"},
    ]

    def fake_http(method, url, headers, body, timeout):
        calls.append({"body": json.loads(bytes(body or b"").decode("utf-8"))})
        return _search_json({"data": {"results": raw_results}})

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    items = wb.web_search(root, cfg, "过滤测试", max_results=100, timeout=1.0)
    assert [item["url"] for item in items] == [
        "https://ok.example/a",
        "http://ok.example/b",
        "HTTPS://OK.example/C",
        "https://ok.example/f",
        "https://ok.example/g",
        "https://ok.example/h",
    ]
    assert items[0]["title"] == "A"
    assert items[0]["snippet"] == "S"
    assert calls[0]["body"]["max_results"] == 10

    assert len(wb.web_search(root, cfg, "过滤测试", max_results=2, timeout=1.0)) == 2
    assert calls[1]["body"]["max_results"] == 2
    assert len(wb.web_search(root, cfg, "过滤测试", max_results=0, timeout=1.0)) == 1
    assert calls[2]["body"]["max_results"] == 1


def test_web_search_empty_results_is_valid(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.empty.test")
    monkeypatch.setattr(
        wb,
        "_http_request_raw",
        lambda method, url, headers, body, timeout: _search_json({"code": 0, "data": {"results": []}}),
    )

    assert wb.web_search(root, cfg, "空结果", max_results=4, timeout=1.0) == []


@pytest.mark.parametrize(
    ("invalid_status", "invalid_body"),
    [
        (401, b'{"code":401,"msg":"secret upstream"}'),
        (200, json.dumps({"code": 12153, "msg": "secret upstream"}).encode("utf-8")),
        (200, b'{"msg":"Offline user session not found"}'),
    ],
)
def test_web_search_session_invalid_refreshes_once_and_retries_with_new_token(
    tmp_path: Path,
    monkeypatch,
    invalid_status: int,
    invalid_body: bytes,
):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="old-search-access-token",
        refresh="old-search-refresh-token",
    )
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.refresh.test")

    calls: list[dict] = []
    replies = [
        (invalid_status, invalid_body),
        _search_json(
            {
                "code": 0,
                "data": {
                    "results": [
                        {"url": "https://example.com/after-refresh", "title": "刷新成功", "snippet": "ok"}
                    ]
                },
            }
        ),
    ]

    def fake_http(method, url, headers, body, timeout):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": bytes(body or b""),
                "timeout": timeout,
            }
        )
        return replies[len(calls) - 1]

    refreshes: list[tuple[Path, int, float]] = []

    def fake_refresh(storage_root, session, *, timeout=8.0):
        refreshes.append((Path(storage_root), session.refresh_budget, timeout))
        session.account.auth["accessToken"] = "new-search-access-token"

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)
    monkeypatch.setattr(wb, "_refresh_session", fake_refresh)

    items = wb.web_search(root, cfg, "会话查询", max_results=2, timeout=2.5)
    assert [item["url"] for item in items] == ["https://example.com/after-refresh"]
    assert len(calls) == 2
    assert len(refreshes) == 1
    assert refreshes[0][0] == root
    assert refreshes[0][1] == 0
    assert refreshes[0][2] == 2.5
    assert calls[0]["headers"]["Authorization"] == "Bearer old-search-access-token"
    assert calls[1]["headers"]["Authorization"] == "Bearer new-search-access-token"
    assert calls[0]["body"] == calls[1]["body"]
    assert calls[0]["url"] == calls[1]["url"]


def test_web_search_session_invalid_forces_real_refresh_and_persists_new_token(
    tmp_path: Path,
    monkeypatch,
):
    root = tmp_path / "data"
    _seed_search_account(root, access="old-real-access", refresh="old-real-refresh")
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.real-refresh.test")

    search_calls: list[dict] = []
    refresh_calls: list[dict] = []

    def fake_http(method, url, headers, body, timeout):
        if url.endswith(wb.REFRESH_PATH):
            refresh_calls.append({"url": url, "headers": dict(headers)})
            return _search_json(
                {
                    "code": 0,
                    "data": {
                        "accessToken": "new-real-access",
                        "refreshToken": "new-real-refresh",
                        "expiresIn": 3600,
                    },
                }
            )
        search_calls.append({"url": url, "headers": dict(headers), "body": bytes(body or b"")})
        if len(search_calls) == 1:
            return 401, b'{"code":401}'
        return _search_json(
            {
                "code": 0,
                "data": {
                    "results": [
                        {
                            "url": "https://example.com/real-refresh",
                            "title": "真实刷新",
                            "snippet": "ok",
                        }
                    ]
                },
            }
        )

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    items = wb.web_search(root, cfg, "真实刷新", max_results=2, timeout=2.0)
    assert [item["url"] for item in items] == ["https://example.com/real-refresh"]
    assert len(refresh_calls) == 1
    assert refresh_calls[0]["url"] == "https://cn.real-refresh.test" + wb.REFRESH_PATH
    assert refresh_calls[0]["headers"].get("X-Refresh-Token") == "old-real-refresh"
    assert len(search_calls) == 2
    assert search_calls[0]["headers"]["Authorization"] == "Bearer old-real-access"
    assert search_calls[1]["headers"]["Authorization"] == "Bearer new-real-access"

    records = wb.WorkBuddyAccountStore(root).load()
    assert len(records) == 1
    assert records[0].access_token == "new-real-access"
    assert records[0].refresh_token == "new-real-refresh"


def test_web_search_still_invalid_after_refresh_raises_auth_and_logs_no_secrets(
    tmp_path: Path,
    monkeypatch,
    caplog,
):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="leak-check-access-token",
        refresh="leak-check-refresh-token",
    )
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.refresh.test")

    calls: list[dict] = []

    def fake_http(method, url, headers, body, timeout):
        calls.append({"headers": dict(headers), "body": bytes(body or b"")})
        return 401, b'{"msg":"still secret upstream"}'

    refreshes: list[int] = []

    def fake_refresh(storage_root, session, *, timeout=8.0):
        refreshes.append(session.refresh_budget)
        session.account.auth["accessToken"] = "leak-check-access-token-2"

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)
    monkeypatch.setattr(wb, "_refresh_session", fake_refresh)

    query_secret = "SECRET_QUERY_SHOULD_NOT_LEAK"
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.workbuddy"):
        with pytest.raises(LLMError) as exc_info:
            wb.web_search(root, cfg, query_secret, max_results=2, timeout=1.0)

    assert exc_info.value.code == "workbuddy_auth"
    assert exc_info.value.retryable is False
    assert exc_info.value.message == "WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。"
    assert len(calls) == 2
    assert refreshes == [0]
    combined = exc_info.value.message + "\n" + caplog.text
    assert "leak-check-access-token" not in combined
    assert "leak-check-refresh-token" not in combined
    assert query_secret not in combined
    assert "secret upstream" not in combined


def test_web_search_without_refresh_token_raises_auth_without_refresh(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(root, access="no-refresh-access-token", refresh="")
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.refresh.test")

    calls: list[int] = []

    def fake_http(method, url, headers, body, timeout):
        calls.append(1)
        return 401, b"{}"

    def fail_refresh(*args, **kwargs):
        raise AssertionError("缺少 refresh_token 时不应尝试刷新")

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)
    monkeypatch.setattr(wb, "_refresh_session", fail_refresh)

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "无刷新令牌", max_results=2, timeout=1.0)
    assert exc_info.value.code == "workbuddy_auth"
    assert exc_info.value.retryable is False
    assert len(calls) == 1


def test_web_search_refresh_error_propagates_without_retry(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.refresh.test")

    calls: list[int] = []
    refresh_calls: list[int] = []
    refresh_error = LLMError("刷新失败", code="network", retryable=True)

    def fake_http(method, url, headers, body, timeout):
        calls.append(1)
        return 401, b"{}"

    def fake_refresh(storage_root, session, *, timeout=8.0):
        refresh_calls.append(1)
        raise refresh_error

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)
    monkeypatch.setattr(wb, "_refresh_session", fake_refresh)

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "刷新失败", max_results=2, timeout=1.0)
    assert exc_info.value is refresh_error
    assert len(calls) == 1
    assert refresh_calls == [1]


def test_web_search_missing_account_errors_propagate(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    calls: list[int] = []
    monkeypatch.setattr(
        wb,
        "_http_request_raw",
        lambda *args, **kwargs: (calls.append(1) or _search_json({"results": []})),
    )

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, make_cfg(root), "无账号", max_results=2, timeout=1.0)
    assert exc_info.value.code == "workbuddy_no_account"
    assert exc_info.value.retryable is False

    with pytest.raises(LLMError) as exc_info2:
        wb.web_search(root, make_cfg(root, account_id="missing-acct"), "无账号", max_results=2, timeout=1.0)
    assert exc_info2.value.code == "workbuddy_account_not_found"
    assert exc_info2.value.retryable is False
    assert "missing-acct" in exc_info2.value.message
    assert calls == []


@pytest.mark.parametrize(
    ("status", "body", "expected_code", "expected_retryable"),
    [
        (429, b'{"msg":"secret upstream"}', "http_429", True),
        (503, b'{"msg":"secret upstream"}', "http_503", True),
        (400, b'{"msg":"secret upstream"}', "http_400", False),
        (403, b'{"msg":"secret upstream"}', "workbuddy_auth", False),
        (200, b'{"code":14018,"msg":"secret upstream"}', "credits_exhausted", False),
        (200, b'{"code":14003,"msg":"secret upstream"}', "model_busy", True),
        (200, b'{"code":"11133","msg":"secret upstream"}', "invalid_request", False),
    ],
)
def test_web_search_maps_http_and_business_errors_without_upstream_message(
    tmp_path: Path,
    monkeypatch,
    status: int,
    body: bytes,
    expected_code: str,
    expected_retryable: bool,
):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.error.test")
    monkeypatch.setattr(wb, "_http_request_raw", lambda *args, **kwargs: (status, body))

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "错误映射", max_results=2, timeout=1.0)
    assert exc_info.value.code == expected_code
    assert exc_info.value.retryable is expected_retryable
    assert "secret upstream" not in exc_info.value.message


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        b"[]",
        b'{"code":0}',
        b'{"data":{}}',
        b'{"data":{"results":"bad"}}',
        b'{"results":{}}',
    ],
)
def test_web_search_invalid_response_formats(tmp_path: Path, monkeypatch, body: bytes):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.bad.test")
    monkeypatch.setattr(wb, "_http_request_raw", lambda *args, **kwargs: (200, body))

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "格式异常", max_results=2, timeout=1.0)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.retryable is False
    assert exc_info.value.message == "WorkBuddy 搜索返回数据格式异常。"


def test_web_search_network_error_is_sanitized_and_logs_no_secrets(tmp_path: Path, monkeypatch, caplog):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="network-leak-access-token",
        refresh="network-leak-refresh-token",
    )
    cfg = make_cfg(root)
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.network.test")

    def fake_http(method, url, headers, body, timeout):
        raise wb._MetaNetworkError(
            "network-leak-access-token network-leak-refresh-token SECRET_QUERY_NETWORK"
        )

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    query_secret = "SECRET_QUERY_NETWORK"
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.workbuddy"):
        with pytest.raises(LLMError) as exc_info:
            wb.web_search(root, cfg, query_secret, max_results=2, timeout=1.0)

    assert exc_info.value.code == "workbuddy_search_network"
    assert exc_info.value.retryable is True
    assert exc_info.value.message == "WorkBuddy 搜索请求失败（网络连接失败）。"
    combined = exc_info.value.message + "\n" + caplog.text
    assert "network-leak-access-token" not in combined
    assert "network-leak-refresh-token" not in combined
    assert query_secret not in combined




# ---------------------------------------------------------------------------
# 真实 127.0.0.1 loopback 集成（MockWorkBuddyServer）
# ---------------------------------------------------------------------------


def test_web_search_loopback_request_shape_and_result(tmp_path: Path, wb_server):
    root = tmp_path / "data"
    _seed_search_account(root, access="loop-access-token", refresh="loop-refresh-token")
    cfg = make_cfg(root)
    wb_server.search_actions[:] = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "results": [
                        {
                            "title": "循环搜索标题",
                            "url": "https://example.com/loop-result",
                            "snippet": "循环搜索摘要",
                        }
                    ]
                },
            },
        }
    ]

    items = wb.web_search(root, cfg, "循环查询", max_results=3, timeout=2.0)

    assert items == [
        {
            "title": "循环搜索标题",
            "url": "https://example.com/loop-result",
            "snippet": "循环搜索摘要",
            "source_name": "",
        }
    ]
    assert [r["path"] for r in wb_server.requests] == ["/agenttool/v1/search"]
    req = wb_server.requests[0]
    assert req["method"] == "POST"
    assert req["body"] == {"query": "循环查询", "max_results": 3}
    headers = req["headers"]
    assert headers["accept"] == "application/json"
    assert headers["content-type"] == "application/json"
    assert headers["authorization"] == "Bearer loop-access-token"
    allowed = {
        "host",
        "accept-encoding",
        "content-length",
        "connection",
        "accept",
        "content-type",
        "authorization",
    }
    assert set(headers) <= allowed
    assert not (root / "workbuddy_device.json").exists()


@pytest.mark.parametrize(
    "invalid_action",
    [
        {
            "kind": "status",
            "status": 401,
            "payload": {"code": 401, "message": "unauthorized"},
        },
        {
            "kind": "json",
            "payload": {"code": 12153, "message": "session expired"},
        },
    ],
    ids=["http-401", "envelope-12153"],
)
def test_web_search_loopback_refreshes_once_and_retries_with_new_token(
    tmp_path: Path, wb_server, invalid_action
):
    root = tmp_path / "data"
    _seed_search_account(root, access="old-access-token", refresh="old-refresh-token")
    cfg = make_cfg(root)
    wb_server.search_actions[:] = [
        invalid_action,
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "results": [
                        {
                            "title": "刷新后成功",
                            "url": "https://example.com/after-refresh",
                            "snippet": "刷新令牌后重试返回",
                        }
                    ]
                },
            },
        },
    ]

    items = wb.web_search(root, cfg, "刷新查询", max_results=2, timeout=2.0)

    assert items[0]["url"] == "https://example.com/after-refresh"
    assert [r["path"] for r in wb_server.requests] == [
        "/agenttool/v1/search",
        "/v2/plugin/auth/token/refresh",
        "/agenttool/v1/search",
    ]
    first_search, refresh, second_search = wb_server.requests
    assert refresh["method"] == "POST"
    assert refresh["headers"].get("x-refresh-token") == "old-refresh-token"
    assert "authorization" not in refresh["headers"]
    assert first_search["headers"].get("authorization") == "Bearer old-access-token"
    assert second_search["headers"].get("authorization") == "Bearer tok-access-2"
    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.access_token == "tok-access-2"
    assert stored.refresh_token == "tok-refresh-2"


def test_web_search_loopback_refresh_failure_is_auth_error_without_retry(
    tmp_path: Path, wb_server
):
    root = tmp_path / "data"
    _seed_search_account(root, access="old-access-token", refresh="old-refresh-token")
    cfg = make_cfg(root)
    wb_server.search_actions[:] = [
        {
            "kind": "status",
            "status": 401,
            "payload": {"code": 401, "message": "unauthorized"},
        }
    ]
    wb_server.refresh_actions[:] = [
        {
            "kind": "status",
            "status": 401,
            "payload": {"code": 401, "message": "refresh token rejected"},
        }
    ]

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "刷新失败", max_results=2, timeout=2.0)

    assert exc_info.value.code == "workbuddy_auth"
    assert exc_info.value.retryable is False
    assert "自动刷新失败" in exc_info.value.message
    assert [r["path"] for r in wb_server.requests] == [
        "/agenttool/v1/search",
        "/v2/plugin/auth/token/refresh",
    ]


def test_web_search_loopback_second_401_after_refresh_fails_without_extra_retry(
    tmp_path: Path, wb_server
):
    root = tmp_path / "data"
    _seed_search_account(root, access="old-access-token", refresh="old-refresh-token")
    cfg = make_cfg(root)
    unauthorized = {
        "kind": "status",
        "status": 401,
        "payload": {"code": 401, "message": "unauthorized"},
    }
    wb_server.search_actions[:] = [
        unauthorized,
        unauthorized,
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "results": [
                        {
                            "title": "不应到达",
                            "url": "https://example.com/should-not-reach",
                            "snippet": "不应被消费",
                        }
                    ]
                },
            },
        },
    ]

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "二次失效", max_results=2, timeout=2.0)

    assert exc_info.value.code == "workbuddy_auth"
    assert exc_info.value.retryable is False
    assert exc_info.value.message == "WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。"
    assert [r["path"] for r in wb_server.requests] == [
        "/agenttool/v1/search",
        "/v2/plugin/auth/token/refresh",
        "/agenttool/v1/search",
    ]


def test_web_search_does_not_create_device_state_file(tmp_path: Path, wb_server, monkeypatch):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)

    def fail_if_called(_root):
        raise AssertionError("web_search 不得读取或创建设备状态文件 workbuddy_device.json")

    monkeypatch.setattr(wb, "_load_device_state", fail_if_called)

    items = wb.web_search(root, cfg, "设备状态隔离", max_results=2, timeout=2.0)

    assert [item["url"] for item in items] == ["https://example.com/workbuddy-search"]
    assert not (root / "workbuddy_device.json").exists()
    assert [r["path"] for r in wb_server.requests] == ["/agenttool/v1/search"]

# ---------------------------------------------------------------------------
# H 回归：搜索刷新脱敏、总预算截止时间、离线标记与 URL 安全过滤
# ---------------------------------------------------------------------------


def test_web_search_refresh_envelope_error_redacts_upstream_detail_and_logs(
    tmp_path: Path, wb_server, caplog
):
    root = tmp_path / "data"
    marker = "UPSTREAM_REFRESH_DETAIL_MARKER_42"
    access = "refresh-error-access-secret-high1"
    refresh = "refresh-error-refresh-secret-high1"
    query = "机密查询-刷新信封-HIGH1"
    _seed_search_account(root, access=access, refresh=refresh)
    cfg = make_cfg(root)
    wb_server.search_actions[:] = [
        {
            "kind": "status",
            "status": 401,
            "payload": {"code": 401, "message": "unauthorized"},
        }
    ]
    wb_server.refresh_actions[:] = [
        {"kind": "json", "payload": {"code": 54321, "msg": marker}}
    ]

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.workbuddy"):
        with pytest.raises(LLMError) as exc_info:
            wb.web_search(root, cfg, query, max_results=2, timeout=2.0)

    error = exc_info.value
    assert error.code == "workbuddy_error"
    assert error.retryable is False
    assert error.message == "WorkBuddy 服务返回错误（错误码 54321）。"
    assert getattr(error, "_workbuddy_search_refresh_failed", False) is True
    assert [r["path"] for r in wb_server.requests] == [wb.SEARCH_PATH, wb.REFRESH_PATH]
    combined = error.message + "\n" + caplog.text
    assert marker not in combined
    assert access not in combined
    assert refresh not in combined
    assert query not in combined


def test_web_search_pre_refresh_failure_is_sanitized_and_single_http(
    tmp_path: Path, wb_server, caplog
):
    root = tmp_path / "data"
    marker = "UPSTREAM_PRE_REFRESH_DETAIL_MARKER_42"
    access = "pre-refresh-access-secret-high1"
    refresh = "pre-refresh-refresh-secret-high1"
    query = "机密查询-预刷新-HIGH1"
    seed_accounts(
        root,
        make_entry(
            "acct-search",
            access=access,
            refresh=refresh,
            expires_at=now_ms() - 60_000,
        ),
    )
    cfg = make_cfg(root)
    wb_server.refresh_actions[:] = [
        {"kind": "json", "payload": {"code": 54321, "msg": marker}}
    ]

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="teacherhelper.workbuddy"):
        with pytest.raises(LLMError) as exc_info:
            wb.web_search(root, cfg, query, max_results=2, timeout=2.0)

    error = exc_info.value
    assert error.code == "workbuddy_error"
    assert error.retryable is False
    assert error.message == "WorkBuddy 服务返回错误（错误码 54321）。"
    assert getattr(error, "_workbuddy_search_refresh_failed", False) is True
    assert [r["path"] for r in wb_server.requests] == [wb.REFRESH_PATH]
    combined = error.message + "\n" + caplog.text
    assert marker not in combined
    assert access not in combined
    assert refresh not in combined
    assert query not in combined


class _SearchClock:
    def __init__(self, start: float = 1000.0) -> None:
        self._start = start
        self._ticks = 0

    def monotonic(self) -> float:
        return self._start + self._ticks / 10000.0

    def advance(self, seconds: float) -> None:
        self._ticks += int(round(seconds * 10000.0))


def test_web_search_total_deadline_propagates_remaining_budget_to_http(
    tmp_path: Path, monkeypatch
):
    root = tmp_path / "data"
    _seed_search_account(root, access="budget-old-access", refresh="budget-old-refresh")
    cfg = make_cfg(root)
    clock = _SearchClock()
    real_time = time
    monkeypatch.setattr(
        wb,
        "time",
        SimpleNamespace(
            monotonic=clock.monotonic,
            time=real_time.time,
            sleep=real_time.sleep,
        ),
    )
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.budget.test")

    calls: list[dict] = []
    durations = [1.0, 1.0, 1.0]

    def fake_http(method, url, headers, body, timeout):
        index = len(calls)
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
        if index < len(durations):
            clock.advance(durations[index])
        if path == wb.SEARCH_PATH:
            if index == 0:
                return 401, b'{"code":401,"message":"unauthorized"}'
            return _search_json(
                {
                    "code": 0,
                    "data": {
                        "results": [
                            {
                                "title": "预算内成功",
                                "url": "https://example.com/budget-ok",
                                "snippet": "ok",
                            }
                        ]
                    },
                }
            )
        if path == wb.REFRESH_PATH:
            return _search_json(
                {
                    "code": 0,
                    "data": {
                        "accessToken": "budget-new-access",
                        "refreshToken": "budget-new-refresh",
                        "expiresIn": 3600,
                        "refreshExpiresIn": 86400,
                    },
                }
            )
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    items = wb.web_search(root, cfg, "预算查询", max_results=2, timeout=3.0)

    assert [item["url"] for item in items] == ["https://example.com/budget-ok"]
    assert [c["path"] for c in calls] == [
        wb.SEARCH_PATH,
        wb.REFRESH_PATH,
        wb.SEARCH_PATH,
    ]
    assert [c["timeout"] for c in calls] == pytest.approx([3.0, 2.0, 1.0], abs=0.02)
    assert calls[0]["headers"]["Authorization"] == "Bearer budget-old-access"
    assert calls[2]["headers"]["Authorization"] == "Bearer budget-new-access"
    stored = wb.WorkBuddyAccountStore(root).load()[0]
    assert stored.access_token == "budget-new-access"


def test_web_search_budget_exhaustion_raises_timeout_without_second_search(
    tmp_path: Path, monkeypatch
):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="exhaust-old-access",
        refresh="exhaust-old-refresh",
    )
    cfg = make_cfg(root)
    clock = _SearchClock()
    real_time = time
    monkeypatch.setattr(
        wb,
        "time",
        SimpleNamespace(
            monotonic=clock.monotonic,
            time=real_time.time,
            sleep=real_time.sleep,
        ),
    )
    monkeypatch.setattr(wb, "CN_CHAT_BASE", "https://cn.budget.test")

    calls: list[dict] = []
    durations = [2.2, 0.8]

    def fake_http(method, url, headers, body, timeout):
        index = len(calls)
        path = urlsplit(url).path
        calls.append({"method": method, "url": url, "path": path, "timeout": timeout})
        if index < len(durations):
            clock.advance(durations[index])
        if path == wb.SEARCH_PATH:
            if index == 0:
                return 401, b'{"code":401,"message":"unauthorized"}'
            raise AssertionError("预算耗尽后不得再次发起搜索请求")
        if path == wb.REFRESH_PATH:
            return _search_json(
                {
                    "code": 0,
                    "data": {
                        "accessToken": "exhaust-new-access",
                        "refreshToken": "exhaust-new-refresh",
                        "expiresIn": 3600,
                        "refreshExpiresIn": 86400,
                    },
                }
            )
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(wb, "_http_request_raw", fake_http)

    with pytest.raises(LLMError) as exc_info:
        wb.web_search(root, cfg, "预算耗尽", max_results=2, timeout=3.0)

    error = exc_info.value
    assert error.code == "workbuddy_search_timeout"
    assert error.retryable is False
    assert error.message == "WorkBuddy 搜索请求超时，请稍后重试。"
    assert getattr(error, "_workbuddy_search_refresh_failed", False) is False
    assert [c["path"] for c in calls] == [wb.SEARCH_PATH, wb.REFRESH_PATH]
    assert [c["timeout"] for c in calls] == pytest.approx([3.0, 0.8], abs=0.02)


def test_web_search_loopback_ignores_offline_markers_outside_envelope_message_fields(
    tmp_path: Path, wb_server
):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    marker_title = "Offline user session not found in notes"
    marker_snippet = "12153 Offline user session not found"
    wb_server.search_actions[:] = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "trace": "Offline user session not found / 12153",
                "data": {
                    "results": [
                        {
                            "title": marker_title,
                            "url": "https://example.com/12153",
                            "snippet": marker_snippet,
                        }
                    ]
                },
            },
        }
    ]

    items = wb.web_search(root, cfg, "离线标记不误判", max_results=2, timeout=2.0)

    assert items == [
        {
            "title": marker_title,
            "url": "https://example.com/12153",
            "snippet": marker_snippet,
            "source_name": "",
        }
    ]
    assert [r["path"] for r in wb_server.requests] == [wb.SEARCH_PATH]


def test_web_search_loopback_envelope_message_offline_marker_refreshes_once(
    tmp_path: Path, wb_server
):
    root = tmp_path / "data"
    _seed_search_account(
        root,
        access="message-marker-old-access",
        refresh="message-marker-old-refresh",
    )
    cfg = make_cfg(root)
    wb_server.search_actions[:] = [
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "message": "Offline user session not found",
                "data": {
                    "results": [
                        {
                            "title": "不应返回",
                            "url": "https://example.com/first-attempt",
                            "snippet": "首次响应需刷新",
                        }
                    ]
                },
            },
        },
        {
            "kind": "json",
            "payload": {
                "code": 0,
                "data": {
                    "results": [
                        {
                            "title": "刷新后成功",
                            "url": "https://example.com/after-marker-refresh",
                            "snippet": "ok",
                        }
                    ]
                },
            },
        },
    ]

    items = wb.web_search(root, cfg, "信封消息离线标记", max_results=2, timeout=2.0)

    assert [item["url"] for item in items] == [
        "https://example.com/after-marker-refresh"
    ]
    assert [r["path"] for r in wb_server.requests] == [
        wb.SEARCH_PATH,
        wb.REFRESH_PATH,
        wb.SEARCH_PATH,
    ]
    first_search, refresh, second_search = wb_server.requests
    assert first_search["headers"]["authorization"] == "Bearer message-marker-old-access"
    assert refresh["headers"].get("x-refresh-token") == "message-marker-old-refresh"
    assert second_search["headers"]["authorization"] == "Bearer tok-access-2"


def test_web_search_loopback_rejects_unsafe_url_forms_and_dedupes_to_limit(
    tmp_path: Path, wb_server
):
    root = tmp_path / "data"
    _seed_search_account(root)
    cfg = make_cfg(root)
    bad_urls = [
        "https://exa mple.com/host-space",
        "https://example.com/path space",
        "https://example.com/tab\tchar",
        "https://example.com/nul\x00char",
        "https://example.com/c0\x01char",
        "https://example.com/c0\x1fchar",
        "https://example.com/del\x7fchar",
        "https://example.com/c1\x85char",
        "https://example.com/c1\x9fchar",
        "https://user:pass@example.com/private",
        "https://user@example.com/private",
        "https://@example.com/private",
        "https://example.com:99999/port",
        "https://example.com:abc/port",
        "javascript:alert(1)",
        "ftp://example.com/file",
        "data:text/plain,hello",
        "",
        "   ",
    ]
    raw_results = [
        {"title": f"坏-{index}", "url": bad_url, "snippet": "坏"}
        for index, bad_url in enumerate(bad_urls)
    ]
    raw_results.extend(
        [
            {
                "title": "中文路径",
                "url": "https://example.com/中文路径",
                "snippet": "合法中文路径",
            },
            {
                "title": "中文路径重复",
                "url": "https://example.com/中文路径",
                "snippet": "重复",
            },
            {
                "title": "合法HTTP",
                "url": "http://example.com/ok",
                "snippet": "合法 HTTP",
            },
            {
                "title": "超出上限",
                "url": "https://example.com/third",
                "snippet": "不应返回",
            },
        ]
    )
    wb_server.search_actions[:] = [
        {
            "kind": "json",
            "payload": {"code": 0, "data": {"results": raw_results}},
        }
    ]

    items = wb.web_search(root, cfg, "URL 过滤回归", max_results=2, timeout=2.0)

    assert [item["url"] for item in items] == [
        "https://example.com/中文路径",
        "http://example.com/ok",
    ]
    assert [item["title"] for item in items] == ["中文路径", "合法HTTP"]
    assert wb_server.requests[0]["body"] == {
        "query": "URL 过滤回归",
        "max_results": 2,
    }
    assert [r["path"] for r in wb_server.requests] == [wb.SEARCH_PATH]

