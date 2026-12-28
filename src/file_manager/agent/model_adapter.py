from __future__ import annotations

import json
import time
from typing import Any, Protocol

from file_manager.core.errors import AppError
from file_manager.core.schemas import (
    ModelReply,
    ModelTestResult,
    ModelToolCall,
    canonical_json,
)
from file_manager.logging_config import get_logger
from file_manager.services.settings_service import ResolvedProviderConfig


class ModelAdapterError(AppError):
    def __init__(self, code: str, message: str, *, retryable: bool = False, status: int | None = None):
        super().__init__(code, message, {"status": status}, retryable=retryable)
        self.status = status


class ModelAuthError(ModelAdapterError):
    def __init__(self, message: str = "模型服务鉴权失败", status: int | None = None):
        super().__init__("MODEL_AUTH", message, retryable=False, status=status)


class ModelUnavailableError(ModelAdapterError):
    def __init__(self, message: str = "模型不可用", status: int | None = None):
        super().__init__("MODEL_MODEL_UNAVAILABLE", message, retryable=False, status=status)


class ModelIncompatibleError(ModelAdapterError):
    def __init__(self, message: str = "模型不支持工具调用", status: int | None = None):
        super().__init__("MODEL_INCOMPATIBLE", message, retryable=False, status=status)


class ModelRateLimitError(ModelAdapterError):
    def __init__(self, message: str = "模型服务限流", status: int | None = None):
        super().__init__("MODEL_RATE_LIMIT", message, retryable=True, status=status)


class ModelNetworkError(ModelAdapterError):
    def __init__(self, message: str = "无法连接模型服务"):
        super().__init__("MODEL_NETWORK", message, retryable=True)


class ModelTimeoutError(ModelAdapterError):
    def __init__(self, message: str = "模型响应超时"):
        super().__init__("MODEL_TIMEOUT", message, retryable=True)


class ModelServerError(ModelAdapterError):
    def __init__(self, message: str = "模型服务暂时异常", status: int | None = None):
        super().__init__("MODEL_SERVER", message, retryable=True, status=status)


class ModelRequestRejectedError(ModelAdapterError):
    def __init__(self, message: str = "模型服务拒绝了请求", status: int | None = None):
        super().__init__("MODEL_REQUEST_REJECTED", message, retryable=False, status=status)


class ModelAdapter(Protocol):
    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_seconds: float,
        tool_choice: Any = "auto",
    ) -> ModelReply: ...

    def close(self) -> None: ...


def build_chat_endpoint(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.casefold().endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _error_message_from_body(response: httpx.Response) -> str:
    try:
        body = response.json()
        error = body.get("error", body) if isinstance(body, dict) else {}
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "")[:300]
    except Exception:
        pass
    return ""


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    detail = _error_message_from_body(response).casefold()
    if status in (401, 403):
        raise ModelAuthError(status=status)
    if status == 404:
        raise ModelUnavailableError(status=status)
    if status == 429:
        raise ModelRateLimitError(status=status)
    if status >= 500:
        raise ModelServerError(status=status)
    if status in (400, 422):
        if any(token in detail for token in ("tool", "function call", "functions", "tool_choice")):
            raise ModelIncompatibleError(status=status)
        if any(token in detail for token in ("model not found", "model_not_found", "does not exist", "unknown model")):
            raise ModelUnavailableError(status=status)
        raise ModelRequestRejectedError(status=status)
    raise ModelRequestRejectedError(status=status)


class OpenAICompatibleAdapter:
    def __init__(
        self,
        config: ResolvedProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.config = config
        self.endpoint = build_chat_endpoint(config.base_url)
        self._transport = transport
        self._active_client: httpx.Client | None = None
        self._logger = get_logger(__name__)

    def close(self) -> None:
        client = self._active_client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
            self._active_client = None

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_seconds: float,
        tool_choice: Any = "auto",
    ) -> ModelReply:
        if timeout_seconds <= 0:
            raise ModelTimeoutError()
        payload: dict[str, Any] = {
            "model": self.config.model_name,
            "messages": messages,
            "tools": tools,
            "tool_choice": tool_choice,
        }
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        import httpx  # 延迟导入：仅真实请求模型时加载

        timeout = httpx.Timeout(
            connect=min(10.0, timeout_seconds),
            read=timeout_seconds,
            write=min(20.0, timeout_seconds),
            pool=min(5.0, timeout_seconds),
        )
        started = time.perf_counter()
        try:
            client = httpx.Client(timeout=timeout, transport=self._transport)
            self._active_client = client
            response = client.post(self.endpoint, headers=headers, json=payload)
            self._active_client = None
            client.close()
        except httpx.TimeoutException as exc:
            self.close()
            self._logger.warning("model timeout endpoint=%s", self.endpoint)
            raise ModelTimeoutError() from exc
        except httpx.RequestError as exc:
            self.close()
            self._logger.warning("model network error type=%s", type(exc).__name__)
            raise ModelNetworkError() from exc
        elapsed_ms = (time.perf_counter() - started) * 1000
        self._logger.info("model response status=%s duration_ms=%.1f", response.status_code, elapsed_ms)
        _raise_for_status(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise ModelIncompatibleError("服务返回的不是 JSON 工具调用响应") from exc
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ModelIncompatibleError("服务响应缺少 choices")
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
            )
        raw_calls = message.get("tool_calls") or []
        tool_calls: list[ModelToolCall] = []
        if isinstance(raw_calls, list):
            for index, raw in enumerate(raw_calls):
                if not isinstance(raw, dict):
                    continue
                function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
                name = str(function.get("name") or "").strip()
                if not name:
                    continue
                arguments = function.get("arguments", "{}")
                if not isinstance(arguments, str):
                    arguments = canonical_json(arguments)
                tool_calls.append(
                    ModelToolCall(
                        id=str(raw.get("id") or f"call_{index}"),
                        name=name,
                        arguments=arguments,
                    )
                )
        return ModelReply(
            content=str(content),
            tool_calls=tool_calls,
            raw_finish_reason=choice.get("finish_reason"),
            usage=body.get("usage") if isinstance(body.get("usage"), dict) else {},
        )


def test_model_connection(
    config: ResolvedProviderConfig,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 30.0,
) -> ModelTestResult:
    adapter = OpenAICompatibleAdapter(config, transport=transport)
    probe_tool = {
        "type": "function",
        "function": {
            "name": "connection_probe",
            "description": "仅用于验证模型能否返回结构化工具调用，不访问任何文件。",
            "parameters": {
                "type": "object",
                "properties": {"nonce": {"type": "string"}},
                "required": ["nonce"],
                "additionalProperties": False,
            },
        },
    }
    messages = [
        {
            "role": "system",
            "content": "你是连接测试助手。只调用 connection_probe，不回答其他内容。",
        },
        {"role": "user", "content": "请调用 connection_probe，nonce 使用 readonly-check。"},
    ]
    started = time.perf_counter()
    try:
        reply = adapter.complete(
            messages,
            [probe_tool],
            timeout_seconds=timeout_seconds,
            tool_choice={"type": "function", "function": {"name": "connection_probe"}},
        )
        latency = int((time.perf_counter() - started) * 1000)
        if len(reply.tool_calls) != 1 or reply.tool_calls[0].name != "connection_probe":
            return ModelTestResult(
                ok=False,
                status="incompatible",
                message="服务已响应，但模型没有返回结构化工具调用",
                error_code="MODEL_INCOMPATIBLE",
                latency_ms=latency,
            )
        try:
            args = json.loads(reply.tool_calls[0].arguments)
        except Exception:
            args = None
        if not isinstance(args, dict):
            return ModelTestResult(
                ok=False,
                status="incompatible",
                message="模型返回了工具调用，但参数不是合法 JSON 对象",
                error_code="MODEL_INCOMPATIBLE",
                latency_ms=latency,
            )
        return ModelTestResult(
            ok=True,
            status="ok",
            message=f"连接成功，模型支持结构化工具调用（{latency} ms）",
            latency_ms=latency,
        )
    except ModelAuthError:
        return ModelTestResult(ok=False, status="auth", message="鉴权失败：请检查 API 密钥", error_code="MODEL_AUTH")
    except ModelUnavailableError:
        return ModelTestResult(ok=False, status="model_unavailable", message="模型不可用：请检查模型名称", error_code="MODEL_MODEL_UNAVAILABLE")
    except ModelIncompatibleError:
        return ModelTestResult(ok=False, status="incompatible", message="模型或服务不支持兼容的工具调用", error_code="MODEL_INCOMPATIBLE")
    except ModelRateLimitError:
        return ModelTestResult(ok=False, status="rate_limit", message="服务繁忙或触发限流，请稍后重试", error_code="MODEL_RATE_LIMIT")
    except (ModelNetworkError, ModelTimeoutError):
        return ModelTestResult(ok=False, status="network", message="无法连接服务，请检查网络与服务地址", error_code="MODEL_NETWORK")
    except ModelServerError:
        return ModelTestResult(ok=False, status="server", message="服务暂时异常，请稍后重试", error_code="MODEL_SERVER")
    except ModelRequestRejectedError:
        return ModelTestResult(ok=False, status="incompatible", message="服务拒绝了测试请求，请检查地址或模型兼容性", error_code="MODEL_REQUEST_REJECTED")
    except Exception:
        return ModelTestResult(ok=False, status="server", message="连接测试失败，请检查服务设置", error_code="MODEL_SERVER")
    finally:
        adapter.close()

