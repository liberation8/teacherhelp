"""pytest 共享夹具：只连接本机 127.0.0.1 mock，不访问公网。"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import workbuddy as workbuddy_module  # noqa: E402
from app.core.config import ConfigManager, LLMConfig  # noqa: E402
from app.core.paths import StoragePaths  # noqa: E402
from tests.mock_openai import MockOpenAIServer  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_workbuddy_vault(monkeypatch):
    """默认配置的 vault_dir 指向真实 D:/dsh/workbuddy-vault；测试只允许扫描系统临时目录下的 vault。"""
    allowed_root = Path(tempfile.gettempdir()).resolve()
    real_scan = workbuddy_module._scan_vault_accounts

    def guarded_scan(vault_dir):
        try:
            target = Path(vault_dir).resolve()
        except OSError:
            return []
        if target != allowed_root and allowed_root not in target.parents:
            return []
        return real_scan(vault_dir)

    monkeypatch.setattr(workbuddy_module, "_scan_vault_accounts", guarded_scan)
    yield


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "TeacherAgent"


@pytest.fixture
def paths(storage_root: Path) -> StoragePaths:
    return StoragePaths.from_root(storage_root)


@pytest.fixture
def manager(paths: StoragePaths) -> ConfigManager:
    cm = ConfigManager(paths)
    cm.load()
    return cm


@pytest.fixture
def mock_servers():
    servers: list[MockOpenAIServer] = []

    def start(mode: str = "normal", **kwargs) -> MockOpenAIServer:
        srv = MockOpenAIServer(mode=mode, **kwargs)
        servers.append(srv)
        return srv

    yield start
    for srv in servers:
        srv.stop()


@pytest.fixture
def mock_server(mock_servers):
    return mock_servers("normal")


@pytest.fixture
def make_llm_config():
    def make(base_url: str, **overrides) -> LLMConfig:
        params = dict(
            base_url=base_url,
            model="mock-model",
            api_key_enc="",
            temperature=0.2,
            max_tokens=64,
            system_prompt="你是一位老师助手。",
            first_token_timeout=0.4,
            total_timeout=1.5,
        )
        params.update(overrides)
        return LLMConfig(**params)

    return make
