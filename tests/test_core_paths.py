"""paths.py 契约测试：bootstrap 顺序、交互回调、指针。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app.core.paths as paths_mod
from app.core.errors import StorageError
from app.core.paths import (
    StoragePaths,
    bootstrap_storage,
    load_pointer,
    probe_writable,
    save_pointer,
    switch_storage_root,
)


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    local = tmp_path / "localappdata"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(paths_mod, "_drive_order", lambda: [])
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    return app_dir, local


def test_storage_paths_layout_and_ensure(tmp_path: Path):
    sp = StoragePaths.from_root(tmp_path / "TeacherAgent")
    assert sp.root.is_absolute()
    assert sp.config_file == sp.root / "config.json"
    assert sp.logs_dir == sp.root / "logs"
    assert sp.cache_dir == sp.root / "cache"
    assert sp.models_dir == sp.root / "models"
    sp.ensure()
    for folder in (sp.root, sp.logs_dir, sp.cache_dir, sp.models_dir):
        assert folder.is_dir()


def test_probe_writable_success_and_file_target(tmp_path: Path):
    target = tmp_path / "writable"
    ok, reason = probe_writable(target)
    assert ok is True
    assert reason == ""
    assert target.is_dir()

    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    ok2, reason2 = probe_writable(blocker)
    assert ok2 is False
    assert reason2


def test_pointer_roundtrip_prefers_app_dir_and_reads_localappdata(isolated, tmp_path: Path):
    app_dir, local = isolated
    root1 = tmp_path / "root1"
    root2 = tmp_path / "root2"
    save_pointer(app_dir, root1)
    assert (app_dir / "storage_path.txt").is_file()
    assert (local / "TeacherHelper" / "storage_path.txt").is_file()
    assert _key(load_pointer(app_dir)) == _key(root1)

    # 只有 LOCALAPPDATA 指针（app_dir 指针缺失）
    (app_dir / "storage_path.txt").unlink()
    local_pointer = local / "TeacherHelper" / "storage_path.txt"
    local_pointer.write_text(str(root2), encoding="utf-8")
    assert _key(load_pointer(app_dir)) == _key(root2)

    # 指针文件为空/无意义时返回 None
    (app_dir / "storage_path.txt").write_text("   \n", encoding="utf-8")
    local_pointer.unlink()
    assert load_pointer(app_dir) is None


def test_bootstrap_explicit_wins_and_does_not_write_pointer(isolated, tmp_path: Path):
    app_dir, _local = isolated
    explicit_root = tmp_path / "explicit"
    env_root = tmp_path / "env_root"
    called: list[str] = []

    result = bootstrap_storage(
        app_dir,
        explicit=str(explicit_root),
        env={"TEACHER_AGENT_HOME": str(env_root)},
        interactive=lambda prompt: called.append(prompt) or None,
    )
    assert _key(result.root) == _key(explicit_root)
    assert result.root.is_dir()
    assert called == []
    assert not (app_dir / "storage_path.txt").exists()


def test_bootstrap_explicit_unwritable_raises_chinese_message(isolated, tmp_path: Path):
    app_dir, _local = isolated
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(StorageError) as excinfo:
        bootstrap_storage(app_dir, explicit=str(blocker / "sub"), env={})
    assert "指定的数据目录不可写" in str(excinfo.value)


def test_bootstrap_env_overrides_pointer_and_unwritable_env_falls_through(isolated, tmp_path: Path):
    app_dir, _local = isolated
    pointer_root = tmp_path / "pointer_root"
    env_root = tmp_path / "env_root"
    save_pointer(app_dir, pointer_root)

    res = bootstrap_storage(app_dir, env={"TEACHER_AGENT_HOME": str(env_root)})
    assert _key(res.root) == _key(env_root)
    assert res.root.is_dir()

    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    res2 = bootstrap_storage(app_dir, env={"TEACHER_AGENT_HOME": str(blocker / "env")})
    assert _key(res2.root) == _key(pointer_root)

    # 指针也不可写时继续向后回退
    save_pointer(app_dir, blocker / "pointer")
    fallback = tmp_path / "default_root"
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", fallback)
        res3 = bootstrap_storage(app_dir, env={})
    finally:
        monkeypatch.undo()
    assert _key(res3.root) == _key(fallback)
    assert res3.root.is_dir()


def test_bootstrap_existing_drive_config_before_default(isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app_dir, _local = isolated
    fake_drive = tmp_path / "fakedrive"
    existing = fake_drive / "TeacherAgent"
    existing.mkdir(parents=True)
    (existing / "config.json").write_text("{}", encoding="utf-8")
    default = tmp_path / "default_root"
    monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", default)
    monkeypatch.setattr(paths_mod, "_drive_order", lambda: [fake_drive.as_posix()])

    res = bootstrap_storage(app_dir, env={})
    assert _key(res.root) == _key(existing)


def test_bootstrap_default_when_no_other_candidate(isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app_dir, _local = isolated
    default = tmp_path / "default_root"
    monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", default)
    res = bootstrap_storage(app_dir, env={})
    assert _key(res.root) == _key(default)
    assert res.root.is_dir()


def test_bootstrap_interactive_retries_unwritable_then_accepts(
    isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app_dir, _local = isolated
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", blocker / "default")
    monkeypatch.setattr(paths_mod, "is_on_system_drive", lambda _p: False)

    chosen = tmp_path / "chosen"
    prompts: list[str] = []
    replies = [str(blocker / "bad"), str(chosen)]

    def fake_interactive(prompt: str) -> str | None:
        prompts.append(prompt)
        return replies.pop(0)

    res = bootstrap_storage(app_dir, env={}, interactive=fake_interactive)
    assert _key(res.root) == _key(chosen)
    assert len(prompts) == 2
    assert "不可写" in prompts[1]
    assert _key(load_pointer(app_dir)) == _key(chosen)
    assert (chosen / "logs").is_dir()


def test_bootstrap_interactive_cancel_raises(isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app_dir, _local = isolated
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", blocker / "default")
    with pytest.raises(StorageError, match="未选择可写的数据目录"):
        bootstrap_storage(app_dir, env={}, interactive=lambda _prompt: None)

    # 无 interactive 时给出错误
    with pytest.raises(StorageError, match="未找到可写的数据目录"):
        bootstrap_storage(app_dir, env={}, interactive=None)


def test_bootstrap_system_drive_requires_confirmation(
    isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app_dir, _local = isolated
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "DEFAULT_STORAGE_ROOT", blocker / "default")
    monkeypatch.setattr(paths_mod, "is_on_system_drive", lambda _p: True)
    monkeypatch.setattr(paths_mod, "system_drive", lambda: "C:")

    chosen = tmp_path / "chosen_system"
    prompts: list[str] = []
    replies = [str(chosen), str(chosen)]

    def fake_interactive(prompt: str) -> str | None:
        prompts.append(prompt)
        return replies.pop(0)

    res = bootstrap_storage(app_dir, env={}, interactive=fake_interactive)
    assert _key(res.root) == _key(chosen)
    assert len(prompts) == 2
    assert "确认" in prompts[1]
    assert "系统盘" in prompts[1]
    assert _key(load_pointer(app_dir)) == _key(chosen)

    # 清除已保存指针，模拟首次引导时的第二次确认被取消
    (app_dir / "storage_path.txt").unlink(missing_ok=True)
    (_local / "TeacherHelper" / "storage_path.txt").unlink(missing_ok=True)
    replies2 = [str(chosen), None]
    with pytest.raises(StorageError, match="未选择可写的数据目录"):
        bootstrap_storage(
            app_dir,
            env={},
            interactive=lambda _prompt: replies2.pop(0),
        )


def test_switch_storage_root_copies_config_and_updates_pointer(isolated, tmp_path: Path):
    app_dir, _local = isolated
    old = StoragePaths.from_root(tmp_path / "old_root")
    old.ensure()
    old.config_file.write_text('{"hello": "old"}', encoding="utf-8")
    new_root = tmp_path / "new_root"

    switched = switch_storage_root(old, new_root, app_dir)
    assert _key(switched.root) == _key(new_root)
    assert switched.config_file.read_text(encoding="utf-8") == '{"hello": "old"}'
    assert _key(load_pointer(app_dir)) == _key(new_root)

    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(StorageError, match="新的数据目录不可写"):
        switch_storage_root(switched, blocker / "child", app_dir)
