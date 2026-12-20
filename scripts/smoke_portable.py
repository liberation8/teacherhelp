#!/usr/bin/env python3
"""Smoke-test a built TeacherHelper exe (isolated storage, no network).

Works for both builds:
  - onedir: dist\TeacherHelper\TeacherHelper.exe (default)
  - onefile: dist\TeacherHelper-<version>-win64.exe (pass --exe)

Safety: run_once() pre-seeds an isolated config.json in <smoke-dir>/TeacherAgent
before launching the exe -- provider="openai" (so no WorkBuddy vault import and
no startup HTTP), workbuddy.vault_dir=<smoke-dir>/empty-vault (empty dir), no
API keys, ASR disabled. Without this seed the app writes its default config
(provider="workbuddy", vault_dir="D:/dsh/workbuddy-vault") and HomeView's
startup refresh would scan the real vault and reach the network. Run with the
project venv (.venv\Scripts\python.exe) so app.core.config can be imported
for seeding.

Checks in a native Windows session: process stays alive, a top-level window
titled with the app display name appears, isolated config/log files are
created with safe defaults and no keys, then stops the process tree.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXE = ROOT / "dist" / "TeacherHelper" / "TeacherHelper.exe"


def find_window_titles() -> list[str]:
    titles: list[str] = []
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if "老师授课" in buf.value:
                    titles.append(buf.value)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return titles


def stop_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def seed_safe_config(data: Path, empty_vault: Path, provider: str = "openai") -> None:
    """Write an isolated config that guarantees no real vault/network use."""
    empty_vault.mkdir(parents=True, exist_ok=True)
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.core.config import ConfigManager
    from app.core.paths import StoragePaths

    paths = StoragePaths.from_root(data)
    paths.ensure()
    manager = ConfigManager(paths)
    cfg = manager.config
    cfg.workbuddy.provider = provider
    cfg.workbuddy.vault_dir = str(empty_vault)
    cfg.workbuddy.account_id = ""
    cfg.search.provider = "none"
    cfg.asr.mode = "disabled"
    manager.save(cfg)


def run_once(exe: Path, smoke_dir: Path, platform: str | None, provider: str = "openai") -> dict:
    data = smoke_dir / "TeacherAgent"
    if smoke_dir.exists():
        shutil.rmtree(smoke_dir)
    data.mkdir(parents=True)
    empty_vault = smoke_dir / "empty-vault"
    seed_safe_config(data, empty_vault, provider)
    env = os.environ.copy()
    if platform:
        env["QT_QPA_PLATFORM"] = platform
    else:
        env.pop("QT_QPA_PLATFORM", None)

    started = time.monotonic()
    proc = subprocess.Popen([str(exe), "--storage-dir", str(data)], cwd=str(exe.parent), env=env)
    cfg = data / "config.json"
    log = data / "logs" / "teacherhelper.log"

    def booted() -> bool:
        try:
            return log.is_file() and log.stat().st_size > 0
        except OSError:
            return False

    # Config is pre-seeded, so the first log line marks completed app boot
    # (config loaded + logging set up) rather than config.json creation.
    boot_deadline = started + 60
    while time.monotonic() < boot_deadline and proc.poll() is None and not booted():
        time.sleep(0.2)
    boot_seconds = round(time.monotonic() - started, 2) if booted() else None
    alive_after_boot = proc.poll() is None

    titles: list[str] = []
    window_seconds = None
    if alive_after_boot and platform is None:
        title_deadline = time.monotonic() + 20
        while time.monotonic() < title_deadline and not titles and proc.poll() is None:
            titles = find_window_titles()
            if not titles:
                time.sleep(0.2)
        if titles:
            window_seconds = round(time.monotonic() - started, 2)

    # Give the event loop a moment, then verify it is still alive.
    time.sleep(0.8)
    alive = proc.poll() is None
    result = {
        "platform": platform or "windows (native)",
        "exe": str(exe),
        "alive": alive,
        "exit_code": proc.poll(),
        "config_exists": cfg.exists(),
        "log_exists": log.exists(),
        "window_titles": titles,
        "boot_seconds": boot_seconds,
        "boot_marker": "logs/teacherhelper.log",
        "window_seconds": window_seconds,
        "data_dir": str(data),
        "empty_vault": str(empty_vault),
        "config_seeded": True,
        "workbuddy_files": {
            "accounts": (data / "workbuddy_accounts.json").is_file(),
            "device": (data / "workbuddy_device.json").is_file(),
            "catalog_cache": (data / "cache" / "workbuddy_catalog_cn.json").is_file(),
        },
    }
    if cfg.exists():
        raw = cfg.read_text(encoding="utf-8")
        result["config_bytes"] = cfg.stat().st_size
        try:
            payload = json.loads(raw)
            result["config_version"] = payload.get("version")
            result["config_workbuddy_provider"] = (payload.get("workbuddy") or {}).get("provider")
            result["config_workbuddy_vault_dir"] = (payload.get("workbuddy") or {}).get("vault_dir")
            result["config_base_url"] = (payload.get("llm") or {}).get("base_url")
            result["config_search_provider"] = (payload.get("search") or {}).get("provider")
            result["saved_key_fields"] = {
                "llm": bool((payload.get("llm") or {}).get("api_key_enc")),
                "search": bool((payload.get("search") or {}).get("api_key_enc")),
                "asr_online": bool((payload.get("asr") or {}).get("online_api_key_enc")),
            }
        except Exception as exc:  # noqa: BLE001
            result["config_parse_error"] = str(exc)

    stop_process_tree(proc)
    result["stopped"] = proc.poll() is not None
    result["exit_code_after_stop"] = proc.poll()
    if platform is None:
        # The window should disappear with the process tree.
        time.sleep(0.5)
        result["window_titles_after_stop"] = find_window_titles()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a built TeacherHelper exe")
    parser.add_argument("--exe", default=str(DEFAULT_EXE), help="Path to TeacherHelper exe")
    parser.add_argument("--smoke-dir", default=None, help="Isolated smoke directory")
    parser.add_argument(
        "--provider",
        choices=("openai", "workbuddy"),
        default="openai",
        help="WorkBuddy provider seeded into the isolated config (default: openai; "
        "workbuddy still uses the empty synthetic vault, so no network without an account)",
    )
    args = parser.parse_args(argv)

    exe = Path(args.exe).resolve()
    if not exe.is_file():
        print(json.dumps({"ok": False, "error": f"missing {exe}"}, ensure_ascii=False))
        return 1
    if args.smoke_dir:
        smoke_dir = Path(args.smoke_dir).resolve()
    elif exe == DEFAULT_EXE.resolve():
        smoke_dir = ROOT / ".test-assets" / "exe-smoke"
    else:
        smoke_dir = ROOT / ".test-assets" / ("exe-smoke-" + exe.stem)

    native = run_once(exe, smoke_dir, None, args.provider)
    result = native
    native_ok = bool(
        native["alive"]
        and native["config_exists"]
        and native["log_exists"]
        and native["window_titles"]
    )
    if not native_ok:
        fallback = run_once(exe, smoke_dir, "offscreen", args.provider)
        fallback["native_attempt"] = native
        result = fallback

    no_keys_yet = result.get("saved_key_fields") == {"llm": False, "search": False, "asr_online": False}
    result_ok = bool(
        result["alive"]
        and result["config_exists"]
        and result["log_exists"]
        and result["stopped"]
        and result.get("config_version") == 1
        and no_keys_yet
    )
    ok = result_ok and native_ok
    payload = {
        "ok": ok,
        "exe": str(exe),
        "exe_bytes": exe.stat().st_size,
        "exe_sha256": sha256_of(exe),
        "result": result,
    }
    smoke_dir.mkdir(parents=True, exist_ok=True)
    (smoke_dir / "smoke_result.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
