from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, Signal


class _WorkerBase(QObject):
    """A daemon-thread worker that emits Qt signals back to the GUI thread."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread = threading.Thread(target=self._run_safe, daemon=True)
        self._lock = threading.Lock()
        self._cancelled = False

    def start(self) -> None:
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.ident is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._is_cancelled()

    def _is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def _emit(self, signal: Any, *args: Any) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:
            # The receiving widget was already destroyed during shutdown.
            pass

    def _run_safe(self) -> None:
        try:
            self._run()
        except BaseException:
            # Subclasses translate expected failures into Chinese messages. This
            # is only a last-resort guard so a daemon thread never dies loudly.
            pass

    def _run(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError


class LLMWorker(_WorkerBase):
    first_token = Signal(int)
    delta = Signal(int, str)
    result_ready = Signal(int, object)
    error_ready = Signal(int, object)

    def __init__(
        self,
        generation: int,
        config: Any,
        api_key: str,
        messages: Sequence[dict],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._config = copy.deepcopy(config)
        self._api_key = api_key or ""
        self._messages = copy.deepcopy(list(messages))
        from app.core.llm import LLMStreamHandle

        self._handle = LLMStreamHandle()

    def cancel(self) -> None:
        super().cancel()
        try:
            self._handle.cancel()
        except Exception:
            pass

    def _run(self) -> None:
        from app.core.errors import LLMError
        from app.core.llm import stream_chat

        try:
            result = stream_chat(
                self._config,
                self._api_key,
                self._messages,
                on_first_token=lambda: (
                    None
                    if self._is_cancelled()
                    else self._emit(self.first_token, self.generation)
                ),
                on_delta=lambda text: (
                    None
                    if self._is_cancelled()
                    else self._emit(self.delta, self.generation, text)
                ),
                handle=self._handle,
            )
            self._emit(self.result_ready, self.generation, result)
        except LLMError as exc:
            self._emit(self.error_ready, self.generation, exc)
        except Exception as exc:  # defensive: keep the UI language Chinese
            try:
                error = LLMError(f"模型请求失败：{exc}", code="unexpected", retryable=True)
            except Exception:
                error = exc
            self._emit(self.error_ready, self.generation, error)


class SearchWorker(_WorkerBase):
    outcome_ready = Signal(int, object)
    failed = Signal(int, str)

    def __init__(
        self,
        generation: int,
        config: Any,
        api_key: str,
        question: str,
        parent: QObject | None = None,
        *,
        workbuddy_config: Any = None,
        storage_root: Any = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._config = copy.deepcopy(config)
        self._api_key = api_key or ""
        self._question = question
        self._workbuddy_config = copy.deepcopy(workbuddy_config)
        self._storage_root = Path(storage_root) if storage_root is not None else None
        self._cancelled_event = threading.Event()

    def cancel(self) -> None:
        super().cancel()
        self._cancelled_event.set()

    def _run(self) -> None:
        from app.core.errors import AppError
        from app.core.search import search_sources

        try:
            outcome = search_sources(
                self._config,
                self._api_key,
                self._question,
                workbuddy_config=self._workbuddy_config,
                storage_root=self._storage_root,
            )
            if not self._is_cancelled():
                self._emit(self.outcome_ready, self.generation, outcome)
        except AppError as exc:
            self._emit(self.failed, self.generation, exc.message)
        except Exception as exc:
            self._emit(self.failed, self.generation, f"联网搜索失败：{exc}")


class WarmupWorker(_WorkerBase):
    done = Signal()

    def __init__(self, model_path: str | Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._model_path = str(model_path)

    def _run(self) -> None:
        try:
            from app.core.asr import warm_up_offline_model

            warm_up_offline_model(self._model_path)
        except Exception:
            pass
        self._emit(self.done)


class ASRWorker(_WorkerBase):
    result_ready = Signal(int, str)
    error_ready = Signal(int, str)

    def __init__(
        self,
        generation: int,
        pcm: bytes,
        config: Any,
        storage_root: Path,
        online_api_key: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._pcm = pcm
        self._config = copy.deepcopy(config)
        self._storage_root = Path(storage_root)
        self._online_api_key = online_api_key or ""

    def _run(self) -> None:
        from app.core.asr import recognize
        from app.core.errors import AppError

        try:
            text = recognize(
                self._pcm,
                self._config,
                self._storage_root,
                online_api_key=self._online_api_key,
            )
            self._emit(self.result_ready, self.generation, text or "")
        except AppError as exc:
            self._emit(self.error_ready, self.generation, exc.message)
        except Exception as exc:
            self._emit(self.error_ready, self.generation, f"语音识别失败：{exc}")


class DiagnosticWorker(_WorkerBase):
    progress = Signal(object)
    report_ready = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        config: Any,
        paths: Any,
        app_version: str,
        llm_api_key: str,
        search_api_key: str,
        asr_online_api_key: str,
        config_path: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = copy.deepcopy(config)
        self._paths = paths
        self._app_version = app_version
        self._llm_api_key = llm_api_key or ""
        self._search_api_key = search_api_key or ""
        self._asr_online_api_key = asr_online_api_key or ""
        self._config_path = Path(config_path)

    def _run(self) -> None:
        from app.core.diagnostics import format_report, run_self_check

        try:
            results = run_self_check(
                config=self._config,
                paths=self._paths,
                app_version=self._app_version,
                llm_api_key=self._llm_api_key,
                search_api_key=self._search_api_key,
                asr_online_api_key=self._asr_online_api_key,
                on_progress=lambda item: self._emit(self.progress, item),
            )
            report = format_report(
                results,
                app_version=self._app_version,
                paths=self._paths,
                config_path=self._config_path,
            )
            self._emit(self.report_ready, report)
        except Exception as exc:
            self._emit(self.failed, f"一键自检失败：{exc}")


class _WorkBuddyCancelHandle:
    """Minimal cancel handle shared with app.core.workbuddy.stream_chat."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


class WorkBuddyChatWorker(_WorkerBase):
    first_token = Signal(int)
    delta = Signal(int, str)
    result_ready = Signal(int, object)
    error_ready = Signal(int, object)

    def __init__(
        self,
        generation: int,
        storage_root: Path,
        wb_config: Any,
        llm_config: Any,
        messages: Sequence[dict],
        *,
        region: str = "",
        account_id: str = "",
        model: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._storage_root = Path(storage_root)
        try:
            self._wb_config = copy.deepcopy(wb_config)
            self._llm_config = copy.deepcopy(llm_config)
            self._messages = copy.deepcopy(list(messages))
        except Exception:
            self._wb_config = wb_config
            self._llm_config = llm_config
            self._messages = [dict(item) for item in messages]
        self._region = region or ""
        self._account_id = account_id or ""
        self._model = model or ""
        self._handle = _WorkBuddyCancelHandle()

    def cancel(self) -> None:
        super().cancel()
        try:
            self._handle.cancel()
        except Exception:
            pass

    def _run(self) -> None:
        from app.core.errors import LLMError

        try:
            from app.core import workbuddy
        except Exception as exc:
            error = LLMError(
                f"WorkBuddy 模块不可用：{exc}", code="unexpected", retryable=True
            )
            self._emit(self.error_ready, self.generation, error)
            return
        try:
            result = workbuddy.stream_chat(
                self._storage_root,
                self._wb_config,
                self._llm_config,
                self._messages,
                region=self._region or None,
                account_id=self._account_id or None,
                model=self._model or None,
                on_first_token=lambda: (
                    None
                    if self._is_cancelled()
                    else self._emit(self.first_token, self.generation)
                ),
                on_delta=lambda chunk: (
                    None
                    if self._is_cancelled()
                    else self._emit(self.delta, self.generation, chunk)
                ),
                handle=self._handle,
            )
            self._emit(self.result_ready, self.generation, result)
        except LLMError as exc:
            self._emit(self.error_ready, self.generation, exc)
        except Exception as exc:
            try:
                error = LLMError(
                    f"WorkBuddy 请求失败：{type(exc).__name__}: {exc}",
                    code="unexpected",
                    retryable=True,
                )
            except Exception:
                error = exc
            self._emit(self.error_ready, self.generation, error)


class WorkBuddyCatalogWorker(_WorkerBase):
    result_ready = Signal(int, object)
    error_ready = Signal(int, object)

    def __init__(
        self,
        generation: int,
        storage_root: Path,
        wb_config: Any,
        llm_config: Any,
        region: str = "",
        account_id: str = "",
        force: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._storage_root = Path(storage_root)
        try:
            self._wb_config = copy.deepcopy(wb_config)
            self._llm_config = copy.deepcopy(llm_config)
        except Exception:
            self._wb_config = wb_config
            self._llm_config = llm_config
        self._region = region or ""
        self._account_id = account_id or ""
        self._force = bool(force)

    def _run(self) -> None:
        from app.core.errors import AppError, LLMError

        try:
            from app.core import workbuddy
        except Exception as exc:
            error = LLMError(
                f"WorkBuddy 模块不可用：{exc}", code="unexpected", retryable=True
            )
            self._emit(self.error_ready, self.generation, error)
            return
        try:
            models = workbuddy.fetch_catalog(
                self._storage_root,
                self._wb_config,
                self._llm_config,
                region=self._region or None,
                account_id=self._account_id or None,
                force=self._force,
            )
            if not self._is_cancelled():
                self._emit(self.result_ready, self.generation, list(models or []))
        except LLMError as exc:
            self._emit(self.error_ready, self.generation, exc)
        except AppError as exc:
            try:
                wrapped = LLMError(
                    exc.message,
                    code=getattr(exc, "code", "unexpected") or "unexpected",
                    retryable=False,
                )
            except Exception:
                wrapped = exc
            self._emit(self.error_ready, self.generation, wrapped)
        except Exception as exc:
            try:
                wrapped = LLMError(
                    f"获取模型列表失败：{type(exc).__name__}: {exc}",
                    code="unexpected",
                    retryable=True,
                )
            except Exception:
                wrapped = exc
            self._emit(self.error_ready, self.generation, wrapped)


class WorkBuddyCreditsWorker(_WorkerBase):
    result_ready = Signal(int, object)
    error_ready = Signal(int, object)

    def __init__(
        self,
        generation: int,
        storage_root: Path,
        wb_config: Any,
        llm_config: Any,
        region: str = "",
        account_ids: Sequence[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.generation = generation
        self._storage_root = Path(storage_root)
        try:
            self._wb_config = copy.deepcopy(wb_config)
            self._llm_config = copy.deepcopy(llm_config)
        except Exception:
            self._wb_config = wb_config
            self._llm_config = llm_config
        self._region = region or ""
        self._account_ids = [str(item) for item in (account_ids or [])]

    def _run(self) -> None:
        try:
            from app.core import workbuddy
        except Exception as exc:
            self._emit(
                self.error_ready,
                self.generation,
                f"WorkBuddy 模块不可用：{type(exc).__name__}: {exc}",
            )
            return
        results: dict[str, Any] = {}
        try:
            for account_id in self._account_ids:
                if self._is_cancelled():
                    return
                try:
                    credits = workbuddy.fetch_credits(
                        self._storage_root,
                        self._wb_config,
                        self._llm_config,
                        region=self._region or None,
                        account_id=account_id or None,
                    )
                    results[account_id] = credits
                except Exception as exc:
                    message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
                    results[account_id] = {"error": str(message)}
            if not self._is_cancelled():
                self._emit(self.result_ready, self.generation, results)
        except Exception as exc:
            self._emit(
                self.error_ready,
                self.generation,
                f"读取 WorkBuddy 积分失败：{type(exc).__name__}: {exc}",
            )


class WorkBuddyOAuthStartWorker(_WorkerBase):
    """Start a WorkBuddy QR login session in the background."""

    started_ready = Signal(object)
    error_ready = Signal(object)

    def __init__(self, timeout: float = 30.0, parent: QObject | None = None) -> None:
        super().__init__(parent)
        try:
            self._timeout = max(1.0, float(timeout))
        except (TypeError, ValueError):
            self._timeout = 30.0

    def _run(self) -> None:
        try:
            from app.core import workbuddy
            from app.core.errors import LLMError

            start = workbuddy.oauth_start(timeout=self._timeout)
            if self._is_cancelled():
                return
            self._emit(self.started_ready, start)
        except Exception as exc:
            if self._is_cancelled():
                return
            message = getattr(exc, "message", None)
            if isinstance(message, str) and message.strip():
                error: Any = exc
            else:
                try:
                    from app.core.errors import LLMError

                    error = LLMError(
                        f"获取登录二维码失败：{type(exc).__name__}: {exc}",
                        code="oauth_start_failed",
                        retryable=True,
                    )
                except Exception:
                    error = exc
            self._emit(self.error_ready, error)


class WorkBuddyOAuthPollWorker(_WorkerBase):
    """Poll a WorkBuddy QR login session until done, failed or cancelled."""

    completed = Signal(object)
    waiting = Signal(object)
    transient_error = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        storage_root: str | Path,
        login_id: str,
        expires_at_ms: int,
        poll_interval: float = 2.0,
        request_timeout: float = 15.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._storage_root = Path(storage_root)
        self._login_id = str(login_id or "")
        try:
            self._expires_at_ms = int(expires_at_ms or 0)
        except (TypeError, ValueError):
            self._expires_at_ms = 0
        try:
            self._poll_interval = max(0.05, float(poll_interval))
        except (TypeError, ValueError):
            self._poll_interval = 2.0
        try:
            self._request_timeout = max(1.0, float(request_timeout))
        except (TypeError, ValueError):
            self._request_timeout = 15.0
        self._stop_event = threading.Event()

    def cancel(self) -> None:
        super().cancel()
        self._stop_event.set()

    def _expired(self) -> bool:
        if self._expires_at_ms <= 0:
            return False
        return time.time() * 1000.0 >= float(self._expires_at_ms)

    def _best_effort_cancel(self) -> None:
        try:
            from app.core import workbuddy

            cancel = getattr(workbuddy, "oauth_cancel", None)
            if callable(cancel):
                cancel(self._login_id)
        except Exception:
            pass

    def _sleep(self, seconds: float) -> bool:
        if seconds <= 0:
            return self._stop_event.is_set() or self._is_cancelled()
        return bool(self._stop_event.wait(seconds))

    def _run(self) -> None:
        from app.core.errors import AppError, LLMError

        started = time.monotonic()
        succeeded = False
        try:
            while not self._is_cancelled() and not self._stop_event.is_set():
                if self._expired():
                    self._emit(self.failed, "登录二维码已过期，请重新开始。")
                    return
                try:
                    from app.core import workbuddy

                    result = workbuddy.oauth_poll(
                        self._storage_root,
                        self._login_id,
                        timeout=self._request_timeout,
                    )
                except LLMError as exc:
                    if self._is_cancelled() or self._stop_event.is_set():
                        return
                    message = str(
                        getattr(exc, "message", "") or str(exc) or "网络异常，请稍后重试。"
                    )
                    if bool(getattr(exc, "retryable", False)):
                        self._emit(self.transient_error, message)
                        if self._sleep(self._poll_interval):
                            return
                        continue
                    self._emit(self.failed, message)
                    return
                except AppError as exc:
                    if self._is_cancelled() or self._stop_event.is_set():
                        return
                    self._emit(
                        self.failed,
                        str(getattr(exc, "message", "") or str(exc) or "登录失败"),
                    )
                    return
                except Exception as exc:
                    if self._is_cancelled() or self._stop_event.is_set():
                        return
                    self._emit(self.failed, f"登录失败：{type(exc).__name__}: {exc}")
                    return
                if self._is_cancelled() or self._stop_event.is_set():
                    return
                if bool(getattr(result, "done", False)):
                    succeeded = True
                    self._emit(self.completed, result)
                    return
                if self._expired():
                    self._emit(self.failed, "登录二维码已过期，请重新开始。")
                    return
                elapsed = max(0.0, time.monotonic() - started)
                self._emit(self.waiting, int(elapsed))
                if self._sleep(self._poll_interval):
                    return
        finally:
            if not succeeded:
                self._best_effort_cancel()

