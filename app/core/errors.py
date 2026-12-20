"""应用统一异常类型。"""

from __future__ import annotations


class AppError(Exception):
    """所有可读业务异常的基类。消息面向最终用户，使用简体中文。"""

    def __init__(self, message: str, *, code: str = "app_error", detail: str = ""):
        self.message = str(message)
        self.code = str(code or "app_error")
        self.detail = str(detail or "")
        super().__init__(self.message)

    def __str__(self) -> str:
        return self.message


class ConfigError(AppError):
    def __init__(self, message: str, *, code: str = "config_error", detail: str = ""):
        super().__init__(message, code=code, detail=detail)


class SecretError(AppError):
    def __init__(self, message: str, *, code: str = "secret_error", detail: str = ""):
        super().__init__(message, code=code, detail=detail)


class StorageError(AppError):
    def __init__(self, message: str, *, code: str = "storage_error", detail: str = ""):
        super().__init__(message, code=code, detail=detail)


class LLMError(AppError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "llm_error",
        retryable: bool = False,
        partial_text: str = "",
        first_token_seconds: float | None = None,
        elapsed_seconds: float = 0.0,
        attempts: int = 1,
    ):
        self.retryable = bool(retryable)
        self.partial_text = str(partial_text or "")
        self.first_token_seconds = first_token_seconds
        self.elapsed_seconds = float(elapsed_seconds)
        self.attempts = int(attempts)
        super().__init__(message, code=code)


class SearchError(AppError):
    def __init__(self, message: str, *, code: str = "search_error", detail: str = ""):
        super().__init__(message, code=code, detail=detail)


class ASRError(AppError):
    def __init__(self, message: str, *, code: str = "asr_error", detail: str = ""):
        super().__init__(message, code=code, detail=detail)
