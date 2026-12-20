"""应用配置模型、校验与导入导出。"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError, SecretError, StorageError
from .paths import StoragePaths
from .security import (
    decrypt_export_secret,
    encrypt_export_secret,
    is_protected_secret,
    protect_secret,
    unprotect_secret,
)

logger = logging.getLogger("teacherhelper.config")

DEFAULT_SYSTEM_PROMPT = (
    "你是一位面向中小学与大学课堂的 AI 助教。回答要准确、口语化、条理清楚，适当分点，"
    "不要过度冗长；不确定的内容要明确说明，不要编造。禁止输出任何 URL 或参考资料列表。"
)
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
DEFAULT_OFFLINE_MODEL_PATH = "models/vosk-model-small-cn-0.22"
_EXPORT_FORMAT = "teacher-helper-config"
_EXPORT_VERSION = 1
_SEARCH_PROVIDERS = ("none", "tavily", "bocha", "searxng", "wikipedia", "workbuddy")
_ASR_MODES = ("offline", "online", "disabled")
_WORKBUDDY_PROVIDERS = ("workbuddy", "openai")
_WORKBUDDY_REGIONS = ("cn", "global")
_WORKBUDDY_EFFORTS = ("", "low", "medium", "high", "max")
DEFAULT_WORKBUDDY_VAULT_DIR = "D:/dsh/workbuddy-vault"


@dataclass
class LLMConfig:
    base_url: str = DEFAULT_LLM_BASE_URL
    model: str = DEFAULT_LLM_MODEL
    api_key_enc: str = ""
    temperature: float = 0.3
    max_tokens: int = 1024
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    first_token_timeout: float = 8.0
    total_timeout: float = 40.0
    max_history_messages: int = 12


@dataclass
class SearchConfig:
    provider: str = "workbuddy"
    api_key_enc: str = ""
    base_url: str = ""
    timeout: float = 8.0
    max_results: int = 4


@dataclass
class ASRConfig:
    mode: str = "offline"
    offline_model_path: str = DEFAULT_OFFLINE_MODEL_PATH
    online_base_url: str = "https://api.openai.com/v1"
    online_model: str = "whisper-1"
    online_api_key_enc: str = ""
    silence_seconds: float = 1.5
    max_record_seconds: float = 15.0
    recognize_timeout: float = 5.0


@dataclass
class UIConfig:
    font_scale: float = 1.0


@dataclass
class WorkBuddyConfig:
    provider: str = "workbuddy"
    vault_dir: str = DEFAULT_WORKBUDDY_VAULT_DIR
    region: str = "cn"
    account_id: str = ""
    model: str = ""
    reasoning_effort: str = ""
    credits_refresh_minutes: int = 5
    catalog_refresh_hours: float = 6.0


@dataclass
class WorkspaceConfig:
    active_workspace_id: str = ""
    last_conversation_id: str = ""


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        value = str(value)
    return value.strip()


def _clamp(number: float, low: float, high: float) -> float:
    return max(low, min(high, number))


def _clean_enc(value: Any) -> str:
    text = _as_str(value)
    if text and not is_protected_secret(text):
        return ""
    return text


@dataclass
class AppConfig:
    version: int = 1
    llm: LLMConfig = field(default_factory=LLMConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    asr: ASRConfig = field(default_factory=ASRConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    workbuddy: WorkBuddyConfig = field(default_factory=WorkBuddyConfig)
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)

    def sanitize(self) -> "AppConfig":
        self.version = 1

        llm = self.llm if isinstance(self.llm, LLMConfig) else LLMConfig()
        self.llm = llm
        llm.base_url = _as_str(llm.base_url) or DEFAULT_LLM_BASE_URL
        llm.model = _as_str(llm.model) or DEFAULT_LLM_MODEL
        llm.api_key_enc = _clean_enc(llm.api_key_enc)
        llm.temperature = _clamp(_as_float(llm.temperature, 0.3), 0.0, 2.0)
        llm.max_tokens = int(_clamp(_as_int(llm.max_tokens, 1024), 1, 8192))
        prompt = _as_str(llm.system_prompt)
        llm.system_prompt = prompt or DEFAULT_SYSTEM_PROMPT
        llm.first_token_timeout = _clamp(
            _as_float(llm.first_token_timeout, 8.0), 1.0, 60.0
        )
        llm.total_timeout = _clamp(_as_float(llm.total_timeout, 40.0), 5.0, 180.0)
        llm.max_history_messages = int(
            _clamp(_as_int(llm.max_history_messages, 12), 0, 40)
        )

        search = self.search if isinstance(self.search, SearchConfig) else SearchConfig()
        self.search = search
        provider = _as_str(search.provider).lower()
        search.provider = provider if provider in _SEARCH_PROVIDERS else "none"
        search.api_key_enc = _clean_enc(search.api_key_enc)
        search.base_url = _as_str(search.base_url)
        search.timeout = _clamp(_as_float(search.timeout, 8.0), 1.0, 60.0)
        search.max_results = int(_clamp(_as_int(search.max_results, 4), 1, 4))

        asr = self.asr if isinstance(self.asr, ASRConfig) else ASRConfig()
        self.asr = asr
        mode = _as_str(asr.mode).lower()
        asr.mode = mode if mode in _ASR_MODES else "offline"
        asr.offline_model_path = _as_str(asr.offline_model_path) or DEFAULT_OFFLINE_MODEL_PATH
        asr.online_base_url = _as_str(asr.online_base_url) or "https://api.openai.com/v1"
        asr.online_model = _as_str(asr.online_model) or "whisper-1"
        asr.online_api_key_enc = _clean_enc(asr.online_api_key_enc)
        asr.silence_seconds = _clamp(_as_float(asr.silence_seconds, 1.5), 0.0, 10.0)
        asr.max_record_seconds = _clamp(
            _as_float(asr.max_record_seconds, 15.0), 1.0, 120.0
        )
        asr.recognize_timeout = _clamp(
            _as_float(asr.recognize_timeout, 5.0), 1.0, 60.0
        )

        ui = self.ui if isinstance(self.ui, UIConfig) else UIConfig()
        self.ui = ui
        ui.font_scale = _clamp(_as_float(ui.font_scale, 1.0), 0.9, 1.4)

        wb = self.workbuddy if isinstance(self.workbuddy, WorkBuddyConfig) else WorkBuddyConfig()
        self.workbuddy = wb
        wb.provider = _as_str(wb.provider).lower()
        if wb.provider not in _WORKBUDDY_PROVIDERS:
            wb.provider = "workbuddy"
        if wb.vault_dir is None:
            wb.vault_dir = DEFAULT_WORKBUDDY_VAULT_DIR
        else:
            wb.vault_dir = _as_str(wb.vault_dir)
        wb.region = _as_str(wb.region).lower()
        if wb.region not in _WORKBUDDY_REGIONS:
            wb.region = "cn"
        wb.account_id = _as_str(wb.account_id)
        wb.model = _as_str(wb.model)
        wb.reasoning_effort = _as_str(wb.reasoning_effort).lower()
        if wb.reasoning_effort not in _WORKBUDDY_EFFORTS:
            wb.reasoning_effort = ""
        wb.credits_refresh_minutes = int(
            _clamp(_as_int(wb.credits_refresh_minutes, 5), 1, 60)
        )
        wb.catalog_refresh_hours = _clamp(
            _as_float(wb.catalog_refresh_hours, 6.0), 1.0, 24.0
        )

        workspace = self.workspace if isinstance(self.workspace, WorkspaceConfig) else WorkspaceConfig()
        self.workspace = workspace
        workspace.active_workspace_id = _as_str(workspace.active_workspace_id)
        workspace.last_conversation_id = _as_str(workspace.last_conversation_id)
        return self

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping) -> "AppConfig":
        if not isinstance(data, Mapping):
            raise ConfigError("配置内容格式无效：应为 JSON 对象。")
        cfg = cls()
        llm_raw = data.get("llm")
        if isinstance(llm_raw, Mapping):
            llm = LLMConfig()
            for name in (
                "base_url", "model", "api_key_enc", "temperature", "max_tokens",
                "system_prompt", "first_token_timeout", "total_timeout",
                "max_history_messages",
            ):
                if name in llm_raw:
                    setattr(llm, name, copy.deepcopy(llm_raw[name]))
            cfg.llm = llm
        search_raw = data.get("search")
        if isinstance(search_raw, Mapping):
            search = SearchConfig()
            for name in ("provider", "api_key_enc", "base_url", "timeout", "max_results"):
                if name in search_raw:
                    setattr(search, name, copy.deepcopy(search_raw[name]))
            cfg.search = search
        asr_raw = data.get("asr")
        if isinstance(asr_raw, Mapping):
            asr = ASRConfig()
            for name in (
                "mode", "offline_model_path", "online_base_url", "online_model",
                "online_api_key_enc", "silence_seconds", "max_record_seconds",
                "recognize_timeout",
            ):
                if name in asr_raw:
                    setattr(asr, name, copy.deepcopy(asr_raw[name]))
            cfg.asr = asr
        ui_raw = data.get("ui")
        if isinstance(ui_raw, Mapping):
            ui = UIConfig()
            if "font_scale" in ui_raw:
                ui.font_scale = copy.deepcopy(ui_raw["font_scale"])
            cfg.ui = ui
        wb_raw = data.get("workbuddy")
        if isinstance(wb_raw, Mapping):
            wb = WorkBuddyConfig()
            for name in (
                "provider", "vault_dir", "region", "account_id", "model",
                "reasoning_effort", "credits_refresh_minutes", "catalog_refresh_hours",
            ):
                if name in wb_raw:
                    setattr(wb, name, copy.deepcopy(wb_raw[name]))
            cfg.workbuddy = wb
        workspace_raw = data.get("workspace")
        if isinstance(workspace_raw, Mapping):
            workspace = WorkspaceConfig()
            for name in ("active_workspace_id", "last_conversation_id"):
                if name in workspace_raw:
                    setattr(workspace, name, copy.deepcopy(workspace_raw[name]))
            cfg.workspace = workspace
        raw_version = data.get("version", 1)
        if not isinstance(raw_version, bool) and isinstance(raw_version, int):
            cfg.version = raw_version
        return cfg.sanitize()


def _strip_secret_fields(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if key == "api_key" or key.endswith("_enc"):
                continue
            result[key] = _strip_secret_fields(item)
        return result
    if isinstance(value, list):
        return [_strip_secret_fields(item) for item in value]
    return value


class ConfigManager:
    def __init__(self, paths: StoragePaths):
        self._paths = paths
        self._config = AppConfig().sanitize()
        self._loaded = False

    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def config_path(self) -> Path:
        return Path(self._paths.config_file)

    def _timestamp(self) -> str:
        return time.strftime("%Y%m%d-%H%M%S")

    def _backup_corrupt(self) -> Path | None:
        base_name = self.config_path.name + ".corrupt-" + self._timestamp()
        backup = self.config_path.with_name(base_name)
        counter = 1
        while backup.exists():
            backup = self.config_path.with_name(f"{base_name}-{counter}")
            counter += 1
        try:
            os.replace(self.config_path, backup)
            return backup
        except OSError:
            try:
                shutil.copy2(self.config_path, backup)
                return backup
            except OSError:
                return None

    def _maybe_enable_workbuddy_search(self) -> None:
        if self._config.search.provider != "none":
            return
        try:
            from . import workbuddy

            available = workbuddy.has_available_accounts(
                self._paths.root,
                getattr(self._config.workbuddy, "vault_dir", ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("检查 WorkBuddy 可用账号失败（%s），保持搜索未配置。", exc.__class__.__name__)
            return
        if not available:
            return
        self._config.search.provider = "workbuddy"
        try:
            self.save(self._config)
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存 WorkBuddy 搜索自动迁移配置失败（%s）。", exc.__class__.__name__)
        else:
            logger.info("检测到可用 WorkBuddy 账号，搜索 provider 已从 none 自动迁移为 workbuddy。")

    def load(self) -> AppConfig:
        path = self.config_path
        if not path.exists():
            cfg = AppConfig().sanitize()
            self._config = cfg
            self._loaded = True
            self.save(cfg)
            self._maybe_enable_workbuddy_search()
            return self._config
        try:
            raw_text = path.read_text(encoding="utf-8-sig")
            data = json.loads(raw_text)
            if not isinstance(data, Mapping):
                raise ConfigError("配置根节点不是对象。")
            cfg = AppConfig.from_dict(data)
        except Exception as exc:  # noqa: BLE001 - 配置损坏时恢复默认
            backup = self._backup_corrupt()
            logger.warning(
                "配置文件损坏，已恢复默认配置（备份：%s，原因：%s）",
                backup if backup is not None else "备份失败",
                type(exc).__name__,
            )
            cfg = AppConfig().sanitize()
            self._config = cfg
            self._loaded = True
            self.save(cfg)
            self._maybe_enable_workbuddy_search()
            return self._config
        self._config = cfg
        self._loaded = True
        self._maybe_enable_workbuddy_search()
        return self._config

    def save(self, config: AppConfig | None = None) -> None:
        target = config if config is not None else self._config
        if not isinstance(target, AppConfig):
            raise ConfigError("保存的配置对象无效。")
        target.sanitize()
        path = self.config_path
        directory = path.parent
        tmp_path: Path | None = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(target.to_dict(), ensure_ascii=False, indent=2)
            tmp_path = directory / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            if path.exists():
                bak = path.with_name(path.name + ".bak")
                try:
                    shutil.copy2(path, bak)
                except OSError:
                    logger.warning("写入配置备份失败：%s", bak)
            os.replace(tmp_path, path)
            tmp_path = None
        except OSError as exc:
            raise StorageError(f"保存配置失败：{path}（{exc.__class__.__name__}）") from exc
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        self._config = target
        self._loaded = True

    def _get_key(self, enc: str) -> str:
        if not enc:
            return ""
        return unprotect_secret(enc)

    def get_llm_api_key(self) -> str:
        return self._get_key(self._config.llm.api_key_enc)

    def get_search_api_key(self) -> str:
        return self._get_key(self._config.search.api_key_enc)

    def get_asr_online_api_key(self) -> str:
        return self._get_key(self._config.asr.online_api_key_enc)

    def set_llm_api_key(self, plaintext: str) -> None:
        self._config.llm.api_key_enc = _protect_or_clear(plaintext)

    def set_search_api_key(self, plaintext: str) -> None:
        self._config.search.api_key_enc = _protect_or_clear(plaintext)

    def set_asr_online_api_key(self, plaintext: str) -> None:
        self._config.asr.online_api_key_enc = _protect_or_clear(plaintext)

    def _ensure_loaded_if_exists(self) -> None:
        if self._loaded:
            return
        if self.config_path.exists():
            self.load()

    def export_config(self, target: Path, *, passphrase: str | None = None) -> None:
        self._ensure_loaded_if_exists()
        self._config.sanitize()
        clean_config = _strip_secret_fields(self._config.to_dict())
        payload: dict[str, Any] = {
            "format": _EXPORT_FORMAT,
            "version": _EXPORT_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "config": clean_config,
        }
        password = "" if passphrase is None else str(passphrase)
        if password:
            secret_values = {
                "llm": self.get_llm_api_key(),
                "search": self.get_search_api_key(),
                "asr_online": self.get_asr_online_api_key(),
            }
            secrets: dict[str, Any] = {}
            for name, plain in secret_values.items():
                if plain:
                    secrets[name] = encrypt_export_secret(plain, password)
            try:
                from .workbuddy import export_accounts_payload

                wb_bundle = export_accounts_payload(Path(self._paths.root))
            except Exception as exc:  # noqa: BLE001 - 不向导出文件泄漏账号细节
                message = str(getattr(exc, "message", "") or type(exc).__name__)
                raise ConfigError(f"导出 WorkBuddy 账号信息失败：{message}") from exc
            if isinstance(wb_bundle, Mapping) and wb_bundle.get("accounts"):
                secrets["workbuddy_accounts"] = encrypt_export_secret(
                    json.dumps(wb_bundle, ensure_ascii=False), password
                )
            if secrets:
                payload["secrets"] = secrets
        out_path = Path(target)
        tmp_path: Path | None = None
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            tmp_path = out_path.with_name(
                f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            tmp_path.write_text(text + "\n", encoding="utf-8")
            os.replace(tmp_path, out_path)
            tmp_path = None
        except OSError as exc:
            raise ConfigError(
                f"导出配置失败：{out_path}（{exc.__class__.__name__}）"
            ) from exc
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def export_has_secrets(self, source: Path) -> bool:
        try:
            data = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001 - 由 import_config 报告具体错误
            return False
        if not isinstance(data, Mapping):
            return False
        secrets = data.get("secrets")
        return isinstance(secrets, Mapping) and bool(secrets)

    def import_config(self, source: Path, *, passphrase: str | None = None) -> AppConfig:
        src = Path(source)
        try:
            text = src.read_text(encoding="utf-8-sig")
        except FileNotFoundError as exc:
            raise ConfigError(f"无法读取配置文件：文件不存在（{src}）") from exc
        except OSError as exc:
            raise ConfigError(f"无法读取配置文件：{src}（{exc.__class__.__name__}）") from exc
        try:
            payload = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            raise ConfigError("配置文件格式无效：不是有效的 JSON 文件。") from exc
        if not isinstance(payload, Mapping):
            raise ConfigError("配置文件格式无效：根节点应为对象。")
        if payload.get("format") != _EXPORT_FORMAT:
            raise ConfigError("配置文件格式不受支持（缺少正确的 format 标记）。")
        version = payload.get("version")
        if isinstance(version, bool) or version != _EXPORT_VERSION:
            raise ConfigError("配置文件版本不受支持，请使用本程序导出的 v1 配置文件。")
        config_section = payload.get("config")
        if not isinstance(config_section, Mapping):
            raise ConfigError("配置文件缺少有效的 config 配置内容。")
        imported = AppConfig.from_dict(config_section)

        secrets_raw = payload.get("secrets")
        if secrets_raw is None:
            secrets_raw = {}
        if not isinstance(secrets_raw, Mapping):
            raise ConfigError("配置文件中的 secrets 密钥区格式无效。")
        has_secrets = bool(secrets_raw)
        password = "" if passphrase is None else str(passphrase)
        if has_secrets and not password:
            raise ConfigError("该配置文件包含加密的 API Key，请输入导出密码")

        decrypted: dict[str, str] = {}
        workbuddy_accounts_plain: str | None = None
        if has_secrets:
            alias = {
                "llm": "llm",
                "search": "search",
                "asr_online": "asr_online",
                "asr": "asr_online",
            }
            for raw_name, entry in secrets_raw.items():
                lower_name = str(raw_name).lower()
                if lower_name == "workbuddy_accounts":
                    if not isinstance(entry, Mapping):
                        raise ConfigError("导出密码错误或文件已损坏")
                    try:
                        workbuddy_accounts_plain = decrypt_export_secret(entry, password)
                    except SecretError as exc:
                        raise ConfigError(exc.message, code="import_decrypt_failed") from None
                    continue
                target_name = alias.get(lower_name)
                if target_name is None:
                    continue
                if not isinstance(entry, Mapping):
                    raise ConfigError("导出密码错误或文件已损坏")
                try:
                    plain = decrypt_export_secret(entry, password)
                except SecretError as exc:
                    raise ConfigError(exc.message, code="import_decrypt_failed") from None
                decrypted[target_name] = plain

        workbuddy_bundle: Mapping | None = None
        if workbuddy_accounts_plain is not None:
            try:
                parsed_bundle = json.loads(workbuddy_accounts_plain)
            except Exception:
                raise ConfigError(
                    "WorkBuddy 账号导出数据已损坏。", code="import_invalid_workbuddy_accounts"
                ) from None
            if not isinstance(parsed_bundle, Mapping):
                raise ConfigError(
                    "WorkBuddy 账号导出数据格式无效。", code="import_invalid_workbuddy_accounts"
                )
            try:
                from .workbuddy import validate_accounts_payload

                validate_accounts_payload(parsed_bundle)
            except Exception as exc:  # noqa: BLE001 - 统一转换为配置导入错误
                message = str(getattr(exc, "message", "") or exc or "账号数据无效")
                raise ConfigError(
                    f"WorkBuddy 账号导出数据无效：{message}",
                    code="import_invalid_workbuddy_accounts",
                ) from None
            workbuddy_bundle = parsed_bundle

        self._ensure_loaded_if_exists()
        local = self._config
        # 不信任导入文件中的本机 DPAPI 密文字段，只使用本机现有密文或解密后的 secrets。
        imported.llm.api_key_enc = local.llm.api_key_enc
        imported.search.api_key_enc = local.search.api_key_enc
        imported.asr.online_api_key_enc = local.asr.online_api_key_enc
        try:
            if "llm" in decrypted:
                imported.llm.api_key_enc = _protect_or_clear(decrypted["llm"])
            if "search" in decrypted:
                imported.search.api_key_enc = _protect_or_clear(decrypted["search"])
            if "asr_online" in decrypted:
                imported.asr.online_api_key_enc = _protect_or_clear(decrypted["asr_online"])
        except SecretError as exc:
            raise ConfigError(f"导入配置失败：{exc.message}") from exc
        imported.sanitize()
        if workbuddy_bundle is not None:
            try:
                from .workbuddy import import_accounts_payload

                import_accounts_payload(Path(self._paths.root), workbuddy_bundle)
            except Exception as exc:  # noqa: BLE001 - 不写入配置也不泄漏令牌
                message = str(getattr(exc, "message", "") or exc or "账号数据无效")
                raise ConfigError(f"导入 WorkBuddy 账号失败：{message}") from None
        self.save(imported)
        return self._config


def _protect_or_clear(plaintext: str) -> str:
    text = "" if plaintext is None else str(plaintext).strip()
    if not text:
        return ""
    return protect_secret(text)
