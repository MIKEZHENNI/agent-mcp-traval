"""Public errors are intentionally separate from upstream exceptions."""
from __future__ import annotations

import os
import re


class AppError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code, self.message, self.status_code = code, message, status_code


def redact(value: str) -> str:
    for name, secret in os.environ.items():
        if any(part in name.upper() for part in ("API_KEY", "TOKEN", "SECRET")) and len(secret) > 5:
            value = value.replace(secret, "[已隐藏]")
    value = re.sub(r"(?i)([?&](?:key|api_key|token)=)[^&\s]+", r"\1[hidden]", value)
    return re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[已隐藏]", value)


def public_error(exc: Exception) -> dict:
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": redact(exc.message)}
    if isinstance(exc, (TimeoutError,)):
        return {"code": "timeout", "message": "服务响应超时，请稍后重试。"}
    return {"code": "service_error", "message": "服务暂时不可用，请检查服务状态后重试。"}
