"""统一 OpenAI 风格错误响应构造。"""
from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from gateway.core.router import GatewayError


def error_response(
    status_code: int,
    message: str,
    *,
    error_type: str = "invalid_request_error",
    code: str = "gateway_error",
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """构造 OpenAI 错误体响应。"""
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "type": error_type, "code": code}},
        headers=headers or None,
    )


def gateway_error_response(err: GatewayError, *, headers: dict[str, str] | None = None) -> JSONResponse:
    """把 GatewayError 转成响应；客户端类上游错误透传原始错误体。"""
    if err.passthrough_body is not None:
        return JSONResponse(status_code=err.status_code, content=err.passthrough_body, headers=headers or None)
    return error_response(
        err.status_code,
        err.message,
        error_type=err.error_type,
        code=err.code,
        headers=headers,
    )


def error_content(message: str, *, error_type: str, code: str) -> dict[str, Any]:
    """错误体字典（测试断言用）。"""
    return {"error": {"message": message, "type": error_type, "code": code}}
