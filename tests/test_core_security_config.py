"""安全存储与配置管理测试（DPAPI、导出导入加密、范围校验、损坏恢复）。"""

from __future__ import annotations

import base64
import json

import pytest

from app.core.config import (
    AppConfig,
    ConfigManager,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    DEFAULT_SYSTEM_PROMPT,
)
from app.core import workbuddy as wb
from app.core.errors import ConfigError, SecretError, StorageError
from app.core.paths import StoragePaths
from app.core.security import (
    decrypt_export_secret,
    dpapi_available,
    encrypt_export_secret,
    is_protected_secret,
    protect_secret,
    unprotect_secret,
)


def _all_text(data) -> str:
    return json.dumps(data, ensure_ascii=False)


# ---------------------------------------------------------------------------
# DPAPI
# ---------------------------------------------------------------------------


def test_dpapi_roundtrip_and_format():
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    plain = "sk-dpapi-中文-测试-0123456789"
    token = protect_secret(plain)
    assert isinstance(token, str)
    assert token.startswith("dpapi:v1:")
    assert plain not in token
    assert is_protected_secret(token)
    assert protect_secret("") == ""
    assert unprotect_secret("") == ""
    assert unprotect_secret(token) == plain

    token2 = protect_secret(plain)
    assert token2 != token
    assert unprotect_secret(token2) == plain

    assert is_protected_secret("sk-plain") is False
    assert is_protected_secret("") is False
    assert is_protected_secret("dpapi:v1:") is False

    with pytest.raises(SecretError) as excinfo:
        unprotect_secret("dpapi:v1:not-valid-base64!!!")
    assert "API Key" in str(excinfo.value)

    with pytest.raises(SecretError) as excinfo2:
        unprotect_secret("dpapi:v1:" + base64.b64encode(b"garbage-bytes").decode("ascii"))
    assert "API Key" in str(excinfo2.value)


# ---------------------------------------------------------------------------
# AES-GCM 导出密钥
# ---------------------------------------------------------------------------


def test_export_secret_aes_gcm_roundtrip_and_tamper():
    plain = "sk-export-secret-机密-42"
    passphrase = "口令-Pass-123"

    payload = encrypt_export_secret(plain, passphrase)
    assert payload["alg"] == "AES-256-GCM"
    assert payload["kdf"] == "PBKDF2-SHA256"
    assert payload["iterations"] == 600000
    assert len(base64.b64decode(payload["salt"])) == 16
    assert len(base64.b64decode(payload["nonce"])) == 12
    assert isinstance(payload["ciphertext"], str) and payload["ciphertext"]
    assert plain not in _all_text(payload)

    assert decrypt_export_secret(payload, passphrase) == plain

    payload2 = encrypt_export_secret(plain, passphrase)
    assert payload2["salt"] != payload["salt"]
    assert payload2["nonce"] != payload["nonce"]
    assert payload2["ciphertext"] != payload["ciphertext"]

    with pytest.raises(SecretError) as excinfo:
        decrypt_export_secret(payload, "错误口令")
    assert str(excinfo.value) == "导出密码错误或文件已损坏"

    raw = bytearray(base64.b64decode(payload["ciphertext"]))
    raw[0] ^= 0x01
    tampered = dict(payload)
    tampered["ciphertext"] = base64.b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(SecretError) as excinfo2:
        decrypt_export_secret(tampered, passphrase)
    assert str(excinfo2.value) == "导出密码错误或文件已损坏"

    bad_alg = dict(payload)
    bad_alg["alg"] = "AES-128-CBC"
    with pytest.raises(SecretError):
        decrypt_export_secret(bad_alg, passphrase)

    with pytest.raises(SecretError):
        decrypt_export_secret({"alg": "AES-256-GCM"}, passphrase)


def test_export_secret_unicode_passphrase_and_plaintext():
    plain = "sk-中文密钥-abc"
    payload = encrypt_export_secret(plain, "中文口令-π-空格 测试")
    assert plain not in _all_text(payload)
    assert decrypt_export_secret(payload, "中文口令-π-空格 测试") == plain


# ---------------------------------------------------------------------------
# 配置 KEY 保存与明文不落盘
# ---------------------------------------------------------------------------


def test_config_keys_dpapi_roundtrip_and_plaintext_never_on_disk(manager, paths):
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    llm_key = "sk-llm-明文不应落盘-001"
    search_key = "sk-search-明文不应落盘-002"
    asr_key = "sk-asr-明文不应落盘-003"

    manager.set_llm_api_key(llm_key)
    manager.set_search_api_key(search_key)
    manager.set_asr_online_api_key(asr_key)
    manager.save()

    config_path = manager.config_path
    raw = config_path.read_text(encoding="utf-8")
    for key in (llm_key, search_key, asr_key):
        assert key not in raw
    data = json.loads(raw)
    assert data["llm"]["api_key_enc"].startswith("dpapi:v1:")
    assert data["search"]["api_key_enc"].startswith("dpapi:v1:")
    assert data["asr"]["online_api_key_enc"].startswith("dpapi:v1:")
    for section in data.values():
        if isinstance(section, dict):
            assert "api_key" not in section
    for backup in config_path.parent.glob("config.json*"):
        if backup.is_file():
            assert llm_key not in backup.read_text(encoding="utf-8", errors="ignore")

    reloaded = ConfigManager(StoragePaths.from_root(paths.root))
    reloaded.load()
    assert reloaded.get_llm_api_key() == llm_key
    assert reloaded.get_search_api_key() == search_key
    assert reloaded.get_asr_online_api_key() == asr_key

    # 清空 KEY 后不再保留旧密文
    reloaded.set_llm_api_key("")
    assert reloaded.get_llm_api_key() == ""
    assert reloaded.config.llm.api_key_enc == ""
    reloaded.save()
    assert reloaded.get_llm_api_key() == ""
    reloaded2 = ConfigManager(StoragePaths.from_root(paths.root))
    reloaded2.load()
    assert reloaded2.get_llm_api_key() == ""
    assert reloaded2.get_search_api_key() == search_key


def test_get_api_key_raises_chinese_when_dpapi_payload_corrupt(manager):
    manager.config.llm.api_key_enc = "dpapi:v1:" + base64.b64encode(b"broken").decode("ascii")
    with pytest.raises(SecretError) as excinfo:
        manager.get_llm_api_key()
    assert "无法解密" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 导出 / 导入
# ---------------------------------------------------------------------------


def test_export_without_passphrase_contains_no_keys_and_import_preserves_local(
    manager, paths, tmp_path
):
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    llm_key = "sk-local-llm-keep-111"
    search_key = "sk-local-search-keep-222"
    asr_key = "sk-local-asr-keep-333"
    manager.set_llm_api_key(llm_key)
    manager.set_search_api_key(search_key)
    manager.set_asr_online_api_key(asr_key)
    manager.save()

    target = tmp_path / "export_plain.json"
    manager.export_config(target)

    raw = target.read_text(encoding="utf-8")
    for key in (llm_key, search_key, asr_key):
        assert key not in raw
    payload = json.loads(raw)
    assert payload["format"] == "teacher-helper-config"
    assert payload["version"] == 1
    assert "secrets" not in payload
    assert "api_key_enc" not in _all_text(payload["config"])
    assert "api_key" not in _all_text(payload["config"])
    assert "dpapi:v1:" not in raw
    assert manager.export_has_secrets(target) is False

    # 导出后修改导出文件内容并注入伪造的密文字段：导入时不得采用导入文件的密文
    payload["config"]["llm"]["model"] = "imported-model-1"
    payload["config"]["llm"]["api_key_enc"] = "dpapi:v1:" + base64.b64encode(b"attacker").decode("ascii")
    payload["config"]["search"]["api_key_enc"] = "dpapi:v1:" + base64.b64encode(b"attacker2").decode("ascii")
    payload["config"]["asr"]["online_api_key_enc"] = "dpapi:v1:" + base64.b64encode(b"attacker3").decode("ascii")
    payload["config"]["llm"]["api_key"] = "sk-injected-plaintext"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    imported = manager.import_config(target)
    assert imported.llm.model == "imported-model-1"
    assert manager.get_llm_api_key() == llm_key
    assert manager.get_search_api_key() == search_key
    assert manager.get_asr_online_api_key() == asr_key
    saved_text = manager.config_path.read_text(encoding="utf-8")
    assert "sk-injected-plaintext" not in saved_text
    assert llm_key not in saved_text

    # 全新环境导入无 secrets 文件：没有本机 KEY，KEY 为空
    fresh = ConfigManager(StoragePaths.from_root(tmp_path / "fresh_plain"))
    fresh.load()
    fresh.import_config(target)
    assert fresh.get_llm_api_key() == ""
    assert fresh.get_search_api_key() == ""
    assert fresh.get_asr_online_api_key() == ""
    assert fresh.config.llm.model == "imported-model-1"

    # 全新环境已有本机 KEY：导入无 secrets 文件时保留全部本机 KEY
    fresh.set_llm_api_key("sk-fresh-local-llm")
    fresh.set_search_api_key("sk-fresh-local-search")
    fresh.set_asr_online_api_key("sk-fresh-local-asr")
    fresh.save()
    fresh.import_config(target)
    assert fresh.get_llm_api_key() == "sk-fresh-local-llm"
    assert fresh.get_search_api_key() == "sk-fresh-local-search"
    assert fresh.get_asr_online_api_key() == "sk-fresh-local-asr"


def test_export_with_passphrase_aes_gcm_and_wrong_password(manager, tmp_path):
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    llm_key = "sk-export-llm-444"
    search_key = "sk-export-search-555"
    manager.set_llm_api_key(llm_key)
    manager.set_search_api_key(search_key)
    manager.set_asr_online_api_key("")
    manager.save()

    target = tmp_path / "export_secret.json"
    passphrase = "Strong-Pass-中文-789"
    manager.export_config(target, passphrase=passphrase)

    raw = target.read_text(encoding="utf-8")
    assert llm_key not in raw
    assert search_key not in raw
    payload = json.loads(raw)
    secrets = payload.get("secrets")
    assert isinstance(secrets, dict)
    assert set(secrets) == {"llm", "search"}
    for entry in secrets.values():
        assert entry["alg"] == "AES-256-GCM"
        assert entry["kdf"] == "PBKDF2-SHA256"
        assert entry["iterations"] == 600000
        assert len(base64.b64decode(entry["salt"])) == 16
        assert len(base64.b64decode(entry["nonce"])) == 12
    assert manager.export_has_secrets(target) is True
    assert "api_key_enc" not in _all_text(payload["config"])

    before = json.dumps(manager.config.to_dict(), ensure_ascii=False, sort_keys=True)
    with pytest.raises(ConfigError) as excinfo:
        manager.import_config(target, passphrase="错误口令")
    assert excinfo.value.code == "import_decrypt_failed"
    assert str(excinfo.value) == "导出密码错误或文件已损坏"
    assert json.dumps(manager.config.to_dict(), ensure_ascii=False, sort_keys=True) == before

    with pytest.raises(ConfigError) as excinfo2:
        manager.import_config(target)
    assert "请输入导出密码" in str(excinfo2.value)

    # 正确口令导入全新环境：还原导出的两个 KEY，第三项为空
    fresh = ConfigManager(StoragePaths.from_root(tmp_path / "fresh_secret"))
    fresh.load()
    fresh.import_config(target, passphrase=passphrase)
    assert fresh.get_llm_api_key() == llm_key
    assert fresh.get_search_api_key() == search_key
    assert fresh.get_asr_online_api_key() == ""
    fresh_text = fresh.config_path.read_text(encoding="utf-8")
    assert llm_key not in fresh_text
    assert search_key not in fresh_text

    # 已有本机 KEY 时：secrets 中未提供的项保留本机 KEY，提供的项被覆盖
    other = ConfigManager(StoragePaths.from_root(tmp_path / "with_local"))
    other.load()
    other.set_llm_api_key("sk-old-local-llm")
    other.set_search_api_key("sk-old-local-search")
    other.set_asr_online_api_key("sk-local-asr-666")
    other.save()
    other.import_config(target, passphrase=passphrase)
    assert other.get_llm_api_key() == llm_key
    assert other.get_search_api_key() == search_key
    assert other.get_asr_online_api_key() == "sk-local-asr-666"

    # 文件全部 secrets 解密后均为空串时，对应 KEY 被清空
    empty_plain = tmp_path / "export_empty_values.json"
    payload_empty = json.loads(raw)
    payload_empty["secrets"] = {
        "llm": encrypt_export_secret("", passphrase),
        "search": encrypt_export_secret("   ", passphrase),
        "asr": encrypt_export_secret("sk-alias-asr", passphrase),
    }
    empty_plain.write_text(json.dumps(payload_empty, ensure_ascii=False), encoding="utf-8")
    assert other.export_has_secrets(empty_plain) is True
    other.import_config(empty_plain, passphrase=passphrase)
    assert other.get_llm_api_key() == ""
    assert other.get_search_api_key() == ""
    assert other.get_asr_online_api_key() == "sk-alias-asr"


def test_export_with_passphrase_but_no_keys_omits_secrets(manager, tmp_path):
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    target = tmp_path / "export_nokeys.json"
    manager.export_config(target, passphrase="some-password")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert "secrets" not in payload
    assert manager.export_has_secrets(target) is False
    # 无 secrets 时不需要口令也可导入
    manager.import_config(target)


@pytest.mark.parametrize(
    "content, expected_part",
    [
        ("{not json", "JSON"),
        ("[]", "根节点"),
        (json.dumps({"format": "other", "version": 1, "config": {}}), "format"),
        (json.dumps({"format": "teacher-helper-config", "version": 2, "config": {}}), "版本"),
        (json.dumps({"format": "teacher-helper-config", "version": True, "config": {}}), "版本"),
        (json.dumps({"format": "teacher-helper-config", "version": 1}), "config"),
        (json.dumps({"format": "teacher-helper-config", "version": 1, "config": {}, "secrets": []}), "secrets"),
        (
            json.dumps(
                {
                    "format": "teacher-helper-config",
                    "version": 1,
                    "config": {},
                    "secrets": {"llm": "not-a-mapping"},
                },
                ensure_ascii=False,
            ),
            "损坏",
        ),
    ],
)
def test_import_rejects_bad_files_with_chinese_errors(manager, tmp_path, content, expected_part):
    source = tmp_path / "bad.json"
    source.write_text(content, encoding="utf-8")
    passphrase = "pw" if "secrets" in content and '"secrets": []' not in content else None
    with pytest.raises(ConfigError) as excinfo:
        manager.import_config(source, passphrase=passphrase)
    assert expected_part in str(excinfo.value)


def test_import_missing_file_raises_chinese(manager, tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        manager.import_config(tmp_path / "not-exists.json")
    assert "无法读取配置文件" in str(excinfo.value)


def test_export_has_secrets_handles_invalid_files(manager, tmp_path):
    for content in ("{not json", "[]", json.dumps({"format": "teacher-helper-config"}), json.dumps({"secrets": {}})):
        path = tmp_path / "check.json"
        path.write_text(content, encoding="utf-8")
        assert manager.export_has_secrets(path) is False
    assert manager.export_has_secrets(tmp_path / "missing.json") is False


# ---------------------------------------------------------------------------
# 范围校验 / from_dict
# ---------------------------------------------------------------------------


def test_sanitize_clamps_high_values_and_strips_plaintext():
    raw = {
        "version": 7,
        "unknown_top": "ignored",
        "llm": {
            "base_url": "",
            "model": "  ",
            "api_key": "sk-plain-never-store",
            "api_key_enc": "sk-plain-never-store",
            "temperature": 99,
            "max_tokens": 99999,
            "system_prompt": "",
            "first_token_timeout": 0.01,
            "total_timeout": 999,
            "max_history_messages": 100,
            "unknown": True,
        },
        "search": {
            "provider": "EvilProvider",
            "api_key_enc": "plain-search-key",
            "api_key": "plain-search-key-2",
            "timeout": 0.1,
            "max_results": 99,
        },
        "asr": {
            "mode": "weird",
            "offline_model_path": "",
            "online_base_url": "",
            "online_model": "",
            "online_api_key_enc": "plain-asr-key",
            "silence_seconds": -1,
            "max_record_seconds": 900,
            "recognize_timeout": 0,
        },
        "ui": {"font_scale": 9.9},
    }
    cfg = AppConfig.from_dict(raw)
    assert cfg.version == 1
    assert cfg.llm.base_url == DEFAULT_LLM_BASE_URL
    assert cfg.llm.model == DEFAULT_LLM_MODEL
    assert cfg.llm.system_prompt == DEFAULT_SYSTEM_PROMPT
    assert cfg.llm.api_key_enc == ""
    assert cfg.llm.temperature == 2.0
    assert cfg.llm.max_tokens == 8192
    assert cfg.llm.first_token_timeout == 1.0
    assert cfg.llm.total_timeout == 180.0
    assert cfg.llm.max_history_messages == 40

    assert cfg.search.provider == "none"
    assert cfg.search.api_key_enc == ""
    assert cfg.search.timeout == 1.0
    assert cfg.search.max_results == 4

    assert cfg.asr.mode == "offline"
    assert cfg.asr.offline_model_path == "models/vosk-model-small-cn-0.22"
    assert cfg.asr.online_base_url == "https://api.openai.com/v1"
    assert cfg.asr.online_model == "whisper-1"
    assert cfg.asr.online_api_key_enc == ""
    assert cfg.asr.silence_seconds == 0.0
    assert cfg.asr.max_record_seconds == 120.0
    assert cfg.asr.recognize_timeout == 1.0
    assert cfg.ui.font_scale == 1.4

    dumped = _all_text(cfg.to_dict())
    assert "sk-plain-never-store" not in dumped
    assert "plain-search-key" not in dumped
    assert "plain-asr-key" not in dumped
    assert "unknown" not in cfg.to_dict()["llm"]
    assert "unknown_top" not in cfg.to_dict()


def test_sanitize_clamps_low_values_and_invalid_types():
    raw = {
        "llm": {
            "temperature": -5,
            "max_tokens": 0,
            "first_token_timeout": 0,
            "total_timeout": 0,
            "max_history_messages": -3,
        },
        "search": {"provider": "TAVILY", "timeout": 100, "max_results": 0},
        "asr": {
            "mode": "ONLINE",
            "silence_seconds": 100,
            "max_record_seconds": 0,
            "recognize_timeout": 100,
        },
        "ui": {"font_scale": 0.1},
    }
    cfg = AppConfig.from_dict(raw)
    assert cfg.llm.temperature == 0.0
    assert cfg.llm.max_tokens == 1
    assert cfg.llm.first_token_timeout == 1.0
    assert cfg.llm.total_timeout == 5.0
    assert cfg.llm.max_history_messages == 0
    assert cfg.search.provider == "tavily"
    assert cfg.search.timeout == 60.0
    assert cfg.search.max_results == 1
    assert cfg.asr.mode == "online"
    assert cfg.asr.silence_seconds == 10.0
    assert cfg.asr.max_record_seconds == 1.0
    assert cfg.asr.recognize_timeout == 60.0
    assert cfg.ui.font_scale == 0.9

    bad_types = {
        "llm": {
            "temperature": "not-a-number",
            "max_tokens": "abc",
            "first_token_timeout": None,
            "total_timeout": [],
            "max_history_messages": {},
        },
        "search": {"timeout": "x", "max_results": "y"},
        "asr": {"silence_seconds": "z", "max_record_seconds": None, "recognize_timeout": []},
        "ui": {"font_scale": "big"},
    }
    cfg2 = AppConfig.from_dict(bad_types)
    assert cfg2.llm.temperature == 0.3
    assert cfg2.llm.max_tokens == 1024
    assert cfg2.llm.first_token_timeout == 8.0
    assert cfg2.llm.total_timeout == 40.0
    assert cfg2.llm.max_history_messages == 12
    assert cfg2.search.timeout == 8.0
    assert cfg2.search.max_results == 4
    assert cfg2.asr.silence_seconds == 1.5
    assert cfg2.asr.max_record_seconds == 15.0
    assert cfg2.asr.recognize_timeout == 5.0
    assert cfg2.ui.font_scale == 1.0

    with pytest.raises(ConfigError) as excinfo:
        AppConfig.from_dict(["not", "a", "mapping"])
    assert "配置内容格式无效" in str(excinfo.value)

    # 非 Mapping 的 section 回退默认，不崩溃
    cfg3 = AppConfig.from_dict({"llm": "bad", "search": 5, "asr": None, "ui": []})
    assert cfg3.llm.temperature == 0.3
    assert cfg3.search.provider == "workbuddy"
    assert cfg3.asr.mode == "offline"
    assert cfg3.ui.font_scale == 1.0


def test_sanitize_keeps_valid_dpapi_encrypted_field():
    if not dpapi_available():
        pytest.skip("当前环境不支持 Windows DPAPI（仅限真实 Windows 会话）")

    token = protect_secret("sk-valid-token")
    cfg = AppConfig.from_dict({"llm": {"api_key_enc": token}})
    assert cfg.llm.api_key_enc == token


# ---------------------------------------------------------------------------
# 保存 / 加载 / 损坏恢复
# ---------------------------------------------------------------------------


def test_save_sanitizes_writes_atomic_backup_and_updates_state(manager, paths):
    cfg = AppConfig()
    cfg.llm.temperature = 5.0
    cfg.llm.max_tokens = 0
    cfg.llm.api_key_enc = "plain-should-not-persist"
    manager.save(cfg)

    data = json.loads(manager.config_path.read_text(encoding="utf-8"))
    assert data["llm"]["temperature"] == 2.0
    assert data["llm"]["max_tokens"] == 1
    assert data["llm"]["api_key_enc"] == ""
    assert "plain-should-not-persist" not in manager.config_path.read_text(encoding="utf-8")
    assert manager.config is cfg
    assert manager.config.llm.temperature == 2.0

    # 保存第二次生成 .bak，且不残留临时文件
    cfg2 = AppConfig()
    cfg2.llm.model = "second-model"
    manager.save(cfg2)
    data2 = json.loads(manager.config_path.read_text(encoding="utf-8"))
    assert data2["llm"]["model"] == "second-model"
    bak = manager.config_path.with_name(manager.config_path.name + ".bak")
    assert bak.exists()
    bak_data = json.loads(bak.read_text(encoding="utf-8"))
    assert bak_data["llm"]["model"] == DEFAULT_LLM_MODEL
    leftovers = [p.name for p in manager.config_path.parent.glob("*.tmp")]
    assert leftovers == []


def test_new_manager_does_not_load_until_called(paths):
    manager = ConfigManager(paths)
    assert manager.config_path == paths.config_file
    assert not manager.config_path.exists()
    # 未 load 时仅使用内存默认配置，不自动写文件
    assert manager.config.llm.temperature == 0.3
    assert not manager.config_path.exists()


def test_load_missing_creates_default_file(paths):
    paths.ensure()
    cm = ConfigManager(paths)
    assert not cm.config_path.exists()
    cfg = cm.load()
    assert isinstance(cfg, AppConfig)
    assert cm.config_path.exists()
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["llm"]["base_url"] == DEFAULT_LLM_BASE_URL
    assert saved["llm"]["model"] == DEFAULT_LLM_MODEL
    assert saved["llm"]["temperature"] == 0.3
    assert saved["search"]["provider"] == "workbuddy"
    assert saved["asr"]["mode"] == "offline"
    assert saved["ui"]["font_scale"] == 1.0


def test_load_valid_config_preserves_values_and_does_not_create_backup(manager, paths):
    paths.ensure()
    payload = {
        "version": 1,
        "llm": {"model": "my-model", "temperature": 0.7, "max_tokens": 2048},
        "search": {"provider": "wikipedia", "max_results": 2},
        "asr": {"mode": "disabled", "silence_seconds": 2.5},
        "ui": {"font_scale": 1.2},
    }
    manager.config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    cfg = manager.load()
    assert cfg.llm.model == "my-model"
    assert cfg.llm.temperature == 0.7
    assert cfg.llm.max_tokens == 2048
    assert cfg.search.provider == "wikipedia"
    assert cfg.search.max_results == 2
    assert cfg.asr.mode == "disabled"
    assert cfg.asr.silence_seconds == 2.5
    assert cfg.ui.font_scale == 1.2
    assert list(manager.config_path.parent.glob("config.json.corrupt-*")) == []


def test_load_recovers_from_corrupt_json(manager, paths):
    paths.ensure()
    corrupt_payloads = [
        '{"llm": {"temperature": 0.7, ',  # 半截 JSON
        "[1, 2, 3]",  # 根节点不是对象
        "",  # 空文件
    ]
    for index, broken in enumerate(corrupt_payloads):
        manager.config_path.write_text(broken, encoding="utf-8")
        fresh = ConfigManager(StoragePaths.from_root(paths.root))
        cfg = fresh.load()
        assert isinstance(cfg, AppConfig)
        assert cfg.llm.base_url == DEFAULT_LLM_BASE_URL
        assert cfg.llm.temperature == 0.3
        assert cfg.search.provider == "workbuddy"
        # 已用默认配置覆盖为有效 JSON
        repaired = json.loads(manager.config_path.read_text(encoding="utf-8"))
        assert repaired["llm"]["model"] == DEFAULT_LLM_MODEL
        backups = sorted(manager.config_path.parent.glob("config.json.corrupt-*"))
        assert len(backups) == index + 1
        assert any(p.read_text(encoding="utf-8") == broken for p in backups)


def test_load_recovers_from_corrupt_config_with_invalid_types(manager, paths):
    paths.ensure()
    broken = json.dumps({"llm": {"max_tokens": "not-a-number", "temperature": 99}})
    manager.config_path.write_text(broken, encoding="utf-8")
    cfg = manager.load()
    # 合法 JSON 但字段非法：清理为合法范围，不视为文件损坏
    assert cfg.llm.max_tokens == 1024
    assert cfg.llm.temperature == 2.0
    assert list(manager.config_path.parent.glob("config.json.corrupt-*")) == []


# ---------------------------------------------------------------------------
# 联网搜索默认 WorkBuddy 与旧配置自动迁移
# ---------------------------------------------------------------------------


def _workbuddy_entry(account_id: str = "acct-config") -> dict:
    return {
        "region": "cn",
        "account_id": account_id,
        "uid": f"uid-{account_id}",
        "nickname": "配置测试用户",
        "display_name": "Config User",
        "domain": "",
        "source": "copy",
        "auth": {
            "accessToken": "config-access-token",
            "refreshToken": "config-refresh-token",
        },
    }


def _workbuddy_vault_account(vault_dir, account_id: str = "acct-vault") -> None:
    folder = vault_dir / "cn"
    folder.mkdir(parents=True, exist_ok=True)
    doc = {
        "version": 1,
        "accountId": account_id,
        "account": {
            "uid": f"uid-{account_id}",
            "nickname": "Vault 用户",
            "displayName": "Vault 用户",
        },
        "auth": {"accessToken": "vault-access-token", "refreshToken": "vault-refresh-token"},
    }
    (folder / f"{account_id}.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8"
    )


def _write_config_file(paths, config_payload: dict) -> None:
    paths.ensure()
    paths.config_file.write_text(
        json.dumps(config_payload, ensure_ascii=False), encoding="utf-8"
    )


def test_default_search_provider_is_workbuddy_and_persisted(paths):
    assert AppConfig().search.provider == "workbuddy"
    paths.ensure()
    cm = ConfigManager(paths)
    cfg = cm.load()
    assert cfg.search.provider == "workbuddy"
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "workbuddy"


def test_load_migrates_none_search_to_workbuddy_when_store_has_account(paths):
    paths.ensure()
    wb.import_accounts_payload(
        paths.root, {"version": 1, "accounts": [_workbuddy_entry()]}
    )
    _write_config_file(
        paths,
        {
            "version": 1,
            "search": {"provider": "none"},
            "workbuddy": {"vault_dir": str(paths.root / "no-such-vault")},
        },
    )
    cm = ConfigManager(paths)
    cfg = cm.load()
    assert cfg.search.provider == "workbuddy"
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "workbuddy"


def test_load_migrates_none_search_from_vault_without_importing_store(paths, tmp_path):
    vault = tmp_path / "vault"
    _workbuddy_vault_account(vault)
    _write_config_file(
        paths,
        {
            "version": 1,
            "search": {"provider": "none"},
            "workbuddy": {"vault_dir": str(vault)},
        },
    )
    cm = ConfigManager(paths)
    cfg = cm.load()
    assert cfg.search.provider == "workbuddy"
    assert not (paths.root / "workbuddy_accounts.json").exists()
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "workbuddy"


def test_load_keeps_none_search_when_no_workbuddy_accounts(paths, tmp_path):
    empty_vault = tmp_path / "empty-vault"
    empty_vault.mkdir()
    _write_config_file(
        paths,
        {
            "version": 1,
            "search": {"provider": "none"},
            "workbuddy": {"vault_dir": str(empty_vault)},
        },
    )
    cm = ConfigManager(paths)
    cfg = cm.load()
    assert cfg.search.provider == "none"
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "none"


@pytest.mark.parametrize("provider", ["wikipedia", "tavily", "bocha", "searxng"])
def test_load_keeps_explicit_search_provider_with_workbuddy_accounts(paths, provider):
    paths.ensure()
    wb.import_accounts_payload(
        paths.root, {"version": 1, "accounts": [_workbuddy_entry()]}
    )
    _write_config_file(paths, {"version": 1, "search": {"provider": provider}})
    cm = ConfigManager(paths)
    cfg = cm.load()
    assert cfg.search.provider == provider


def test_from_dict_defaults_search_to_workbuddy_but_respects_explicit_none():
    assert AppConfig.from_dict({}).search.provider == "workbuddy"
    assert AppConfig.from_dict({"search": {}}).search.provider == "workbuddy"
    assert AppConfig.from_dict({"search": {"provider": "none"}}).search.provider == "none"
    assert AppConfig.from_dict({"search": {"provider": "unknown"}}).search.provider == "none"


def test_export_import_roundtrip_does_not_migrate_search_provider(tmp_path, storage_root):
    src_paths = StoragePaths.from_root(storage_root)
    src_paths.ensure()
    wb.import_accounts_payload(
        src_paths.root, {"version": 1, "accounts": [_workbuddy_entry()]}
    )
    src = ConfigManager(src_paths)
    cfg = AppConfig()
    cfg.search.provider = "none"
    cfg.workbuddy.vault_dir = str(src_paths.root / "no-such-vault")
    src.save(cfg)
    target = tmp_path / "export.json"
    src.export_config(target)

    dst_paths = StoragePaths.from_root(tmp_path / "dst")
    dst_paths.ensure()
    wb.import_accounts_payload(
        dst_paths.root, {"version": 1, "accounts": [_workbuddy_entry()]}
    )
    dst = ConfigManager(dst_paths)
    imported = dst.import_config(target)
    assert imported.search.provider == "none"
    assert dst.config.search.provider == "none"
    saved = json.loads(dst.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "none"


def test_load_migration_save_failure_is_tolerated(paths, monkeypatch):
    paths.ensure()
    wb.import_accounts_payload(
        paths.root, {"version": 1, "accounts": [_workbuddy_entry()]}
    )
    _write_config_file(
        paths,
        {
            "version": 1,
            "search": {"provider": "none"},
            "workbuddy": {"vault_dir": str(paths.root / "no-such-vault")},
        },
    )
    cm = ConfigManager(paths)

    def failing_save(*args, **kwargs):
        raise StorageError("磁盘已满（模拟）")

    monkeypatch.setattr(cm, "save", failing_save)
    cfg = cm.load()
    assert cfg.search.provider == "workbuddy"
    saved = json.loads(cm.config_path.read_text(encoding="utf-8"))
    assert saved["search"]["provider"] == "none"
