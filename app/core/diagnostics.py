"""应用自检：存储、麦克风、语音识别、模型 API、搜索服务。绝不向外抛异常。"""

from __future__ import annotations

import copy
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from . import asr as _asr
from . import llm as _llm
from .errors import AppError, LLMError
from .paths import StoragePaths, is_on_system_drive, probe_writable, system_drive
from .search import search_sources

logger = logging.getLogger("teacherhelper.diagnostics")

_STATUS_LABELS = {"ok": "通过", "warn": "警告", "fail": "失败", "skip": "跳过"}


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    elapsed_ms: int = 0


def _check_storage(paths: StoragePaths) -> tuple[str, str]:
    try:
        paths.ensure()
    except Exception as exc:  # noqa: BLE001
        return ("fail", f"无法创建数据目录：{paths.root}（{type(exc).__name__}）。请检查磁盘空间与目录写入权限。")
    write_ok, write_reason = probe_writable(paths.root)
    if write_ok:
        logs_ok, logs_reason = probe_writable(paths.logs_dir)
        if not logs_ok:
            write_ok, write_reason = False, f"日志目录不可写：{logs_reason}"
    path_text = (
        f"数据目录：{paths.root}；配置：{paths.config_file}；"
        f"日志：{paths.logs_dir}；模型：{paths.models_dir}"
    )
    if not write_ok:
        return ("fail", f"数据目录写入测试失败：{write_reason}。{path_text}")
    try:
        on_system = is_on_system_drive(paths.root)
    except Exception:  # noqa: BLE001
        on_system = False
    if on_system:
        return (
            "warn",
            f"{path_text}。目录可写，但位于系统盘（{system_drive()}），"
            "建议在设置中将数据目录迁移到非系统盘，以免占用系统盘空间。",
        )
    return ("ok", f"{path_text}。目录可写，且不在系统盘。")


def _check_microphone() -> tuple[str, str]:
    hint = "请在 Windows“设置 > 隐私和安全性 > 麦克风”中允许桌面应用访问麦克风，并检查麦克风连接。"
    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return ("fail", f"无法加载录音组件（{type(exc).__name__}）。{hint}")
    try:
        raw_devices = sd.query_devices()
        _ = list(raw_devices)
    except Exception as exc:  # noqa: BLE001
        logger.info("查询录音设备失败：%s", type(exc).__name__)
        return ("fail", f"无法查询录音设备（{type(exc).__name__}）。{hint}")
    devices = _asr.list_input_devices()
    if not devices:
        return ("fail", f"未检测到可用麦克风。{hint}")
    names = [str(item.get("name", "") or "未命名设备") for item in devices[:3]]
    suffix = " 等" if len(devices) > 3 else ""
    summary = "、".join(names) + suffix
    stream = None
    try:
        stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600)
        stream.start()
        time.sleep(0.2)
        return ("ok", f"输入设备 {len(devices)} 个（{summary}）；已成功打开 0.2 秒输入流。")
    except Exception as exc:  # noqa: BLE001
        logger.info("打开麦克风输入流失败：%s", type(exc).__name__)
        return ("fail", f"无法打开麦克风输入流（{type(exc).__name__}）。{hint}")
    finally:
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass


def _check_asr(config, paths: StoragePaths, asr_online_api_key: str) -> tuple[str, str]:
    try:
        cfg = config.asr
        mode = str(getattr(cfg, "mode", "offline") or "").strip().lower()
        if mode == "disabled":
            return ("skip", "语音识别已关闭，将使用键盘输入。")
        if mode == "offline":
            model_path = _asr.resolve_model_path(cfg, paths.root)
            missing: list[str] = []
            try:
                import vosk  # type: ignore  # noqa: F401
            except Exception as exc:  # noqa: BLE001
                missing.append(f"未安装或无法加载 Vosk 离线语音识别组件（{type(exc).__name__}）")
            if not _asr._model_ready(model_path):  # noqa: SLF001
                missing.append(f"未找到可用的 Vosk 模型目录（{model_path}）")
            if missing:
                return ("fail", "；".join(missing) + "。请解压模型到模型目录，或在设置中改用在线识别。")
            return ("ok", f"离线模式：Vosk 可导入，模型目录完整（{model_path}）。")
        if mode == "online":
            base_url = str(getattr(cfg, "online_base_url", "") or "").strip()
            model = str(getattr(cfg, "online_model", "") or "").strip()
            key = str(asr_online_api_key or "").strip()
            missing = []
            if not base_url or not base_url.lower().startswith(("http://", "https://")):
                missing.append("在线识别服务地址（需以 http:// 或 https:// 开头）")
            if not model:
                missing.append("在线识别模型名称")
            if not key:
                missing.append("在线识别 API Key")
            if missing:
                return ("fail", "在线语音识别配置不完整：缺少 " + "、".join(missing) + "。请在设置中补全。")
            return ("ok", f"在线模式：服务地址 {base_url}，模型 {model}，API Key 已配置。")
        return ("warn", f"未知的语音识别模式：{mode}。请在设置中重新选择。")
    except Exception as exc:  # noqa: BLE001
        logger.warning("语音识别检查异常：%s", type(exc).__name__)
        return ("fail", "语音识别检查时发生异常，请检查设置或查看日志。")


def _check_llm(config, llm_api_key: str, deadline_seconds: float | None) -> tuple[str, str]:
    model = ""
    try:
        cfg = config.llm
        base_url = str(getattr(cfg, "base_url", "") or "").strip()
        model = str(getattr(cfg, "model", "") or "").strip()
        key = str(llm_api_key or "").strip()
        missing: list[str] = []
        if not base_url or not base_url.lower().startswith(("http://", "https://")):
            missing.append("接口地址")
        if not model:
            missing.append("模型名称")
        if not key:
            missing.append("API Key")
        if missing:
            return ("fail", "模型 API 配置不完整：缺少 " + "、".join(missing) + "。请在设置中补全。")

        try:
            first_cap = float(getattr(cfg, "first_token_timeout", 8.0))
        except (TypeError, ValueError):
            first_cap = 8.0
        if not math.isfinite(first_cap) or first_cap <= 0:
            first_cap = 8.0
        try:
            total_cap = float(getattr(cfg, "total_timeout", 40.0))
        except (TypeError, ValueError):
            total_cap = 40.0
        if not math.isfinite(total_cap) or total_cap <= 0:
            total_cap = 40.0
        first_cap = min(first_cap, 15.0)
        total_cap = min(total_cap, 20.0)
        if deadline_seconds is not None:
            try:
                override = float(deadline_seconds)
            except (TypeError, ValueError):
                override = None
            if override is not None and math.isfinite(override) and override > 0:
                total_cap = min(total_cap, override)
        first_cap = min(first_cap, total_cap)
        if first_cap <= 0:
            first_cap = 0.01

        check_cfg = copy.copy(cfg)
        check_cfg.max_tokens = 8
        check_cfg.temperature = 0.0
        check_cfg.first_token_timeout = first_cap
        check_cfg.total_timeout = total_cap

        messages = [{"role": "user", "content": "请只回复：你好"}]
        started = time.monotonic()
        try:
            result = _llm.stream_chat(
                check_cfg,
                key,
                messages,
                deadline_seconds=total_cap,
            )
        except LLMError as exc:
            elapsed = time.monotonic() - started
            return ("fail", f"{exc.message}（耗时 {elapsed:.2f}s，尝试 {exc.attempts} 次）")
        elapsed = time.monotonic() - started
        if result.cancelled:
            return ("fail", "模型 API 检查被取消。")
        if result.timed_out:
            if result.first_token_seconds is not None and str(result.text or "").strip():
                return (
                    "warn",
                    f"模型 API 已返回首 token（{result.first_token_seconds:.2f}s），"
                    f"但生成未在 {total_cap:.2f}s 内完成（已返回部分内容，耗时 {elapsed:.2f}s）。",
                )
            return ("fail", f"模型 API 响应超时：{total_cap:.2f}s 内未返回有效内容（耗时 {elapsed:.2f}s）。")
        text = str(result.text or "").strip()
        if not text:
            return ("fail", f"模型 API 返回空内容，请检查模型配置（耗时 {elapsed:.2f}s）。")
        first = result.first_token_seconds
        if first is None:
            return ("ok", f"模型 API 可用：模型 {model}，耗时 {elapsed:.2f}s。")
        return ("ok", f"模型 API 可用：模型 {model}，首 token {first:.2f}s，耗时 {elapsed:.2f}s。")
    except Exception as exc:  # noqa: BLE001
        logger.warning("模型 API 检查异常：%s", type(exc).__name__)
        return ("fail", "模型 API 检查时发生异常，请检查配置或查看日志。")
    finally:
        model = ""


def _check_workbuddy(config, paths: StoragePaths) -> tuple[str, str]:
    try:
        wb_config = getattr(config, "workbuddy", None)
        if wb_config is None:
            return ("warn", "未配置 WorkBuddy 设置。")
        try:
            from app.core.workbuddy import quick_check
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载 WorkBuddy 检查模块异常：%s", type(exc).__name__)
            return ("fail", "WorkBuddy 检查时发生异常，请查看日志。")
        try:
            result = quick_check(paths.root, wb_config, config.llm)
        except Exception as exc:  # noqa: BLE001
            logger.warning("WorkBuddy 检查异常：%s", type(exc).__name__)
            return ("fail", "WorkBuddy 检查时发生异常，请查看日志。")
        if not isinstance(result, dict):
            logger.warning("WorkBuddy 检查返回格式无效：%s", type(result).__name__)
            return ("fail", "WorkBuddy 检查返回格式无效，请查看日志。")
        status = str(result.get("status", "") or "").strip().lower()
        if status not in ("ok", "warn", "fail"):
            status = "fail"
        parts = [
            str(result.get("summary", "") or "").strip(),
            str(result.get("detail", "") or "").strip(),
        ]
        detail = "\n".join(part for part in parts if part)
        if not detail:
            detail = "WorkBuddy 检查未返回详情。"
        return (status, detail)
    except Exception as exc:  # noqa: BLE001
        logger.warning("WorkBuddy 检查异常：%s", type(exc).__name__)
        return ("fail", "WorkBuddy 检查时发生异常，请查看日志。")


def _check_search(config, search_api_key: str, paths: StoragePaths | None = None) -> tuple[str, str]:
    try:
        cfg = config.search
        provider = str(getattr(cfg, "provider", "none") or "none").strip().lower()
        if provider == "none":
            return ("skip", "未配置联网搜索，将回退到百度百科搜索入口（未核实条目），不会显示其它链接。")
        key = str(search_api_key or "").strip()
        started = time.monotonic()
        if provider == "workbuddy":
            outcome = search_sources(
                cfg,
                key,
                "光合作用",
                workbuddy_config=getattr(config, "workbuddy", None),
                storage_root=(str(paths.root) if paths is not None else None),
            )
        else:
            outcome = search_sources(cfg, key, "光合作用")
        elapsed = time.monotonic() - started
        if outcome.used_fallback or not outcome.sources:
            notice = outcome.notice.strip() if outcome.notice else "联网搜索不可用或没有结果"
            return ("warn", f"{notice}（耗时 {elapsed:.2f}s）")
        real_count = sum(1 for item in outcome.sources if item.verified and not item.is_search_entry)
        if real_count <= 0:
            return ("warn", f"联网搜索未返回真实结果，已回退百科搜索入口（耗时 {elapsed:.2f}s）。")
        detail = f"联网搜索可用（{outcome.provider}）：返回 {real_count} 条真实结果，耗时 {elapsed:.2f}s。"
        if outcome.notice:
            detail += " " + outcome.notice
        return ("ok", detail)
    except Exception as exc:  # noqa: BLE001
        logger.warning("搜索服务检查异常：%s", type(exc).__name__)
        return ("fail", "搜索服务检查时发生异常，请检查搜索配置或查看日志。")


def run_self_check(
    *,
    config,
    paths: StoragePaths,
    app_version: str,
    llm_api_key: str = "",
    search_api_key: str = "",
    asr_online_api_key: str = "",
    on_progress: Callable[[CheckResult], None] | None = None,
    deadline_seconds: float | None = None,
) -> list[CheckResult]:
    checks: list[tuple[str, Callable[[], tuple[str, str]]]] = [
        ("存储路径", lambda: _check_storage(paths)),
        ("麦克风", _check_microphone),
        ("语音识别", lambda: _check_asr(config, paths, asr_online_api_key)),
        ("模型 API", lambda: _check_llm(config, llm_api_key, deadline_seconds)),
        ("WorkBuddy 反代", lambda: _check_workbuddy(config, paths)),
        ("搜索服务", lambda: _check_search(config, search_api_key, paths)),
    ]
    results: list[CheckResult] = []
    for name, func in checks:
        started = time.monotonic()
        try:
            status, detail = func()
        except Exception as exc:  # noqa: BLE001
            logger.warning("自检项 %s 异常：%s", name, type(exc).__name__)
            status, detail = "fail", "检查过程中发生未预期错误，请查看日志后重试。"
        elapsed_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        result = CheckResult(name=name, status=status, detail=str(detail or ""), elapsed_ms=elapsed_ms)
        results.append(result)
        if on_progress is not None:
            try:
                on_progress(result)
            except Exception as exc:  # noqa: BLE001
                logger.info("自检进度回调异常：%s", type(exc).__name__)
    return results


def format_report(
    results: Sequence[CheckResult],
    *,
    app_version: str,
    paths: StoragePaths,
    config_path: Path,
) -> str:
    lines = [
        "老师授课 AI 助手 自检报告",
        f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"版本：{app_version}",
        f"配置路径：{config_path}",
        f"数据目录：{paths.root}",
        "-" * 48,
    ]
    for item in results or []:
        label = _STATUS_LABELS.get(str(item.status or ""), str(item.status or "失败"))
        lines.append(f"[{label}] {item.name}（{int(item.elapsed_ms)}ms）")
        detail = str(item.detail or "")
        if detail:
            for part in detail.splitlines():
                lines.append("  " + part)
    return "\n".join(lines)
