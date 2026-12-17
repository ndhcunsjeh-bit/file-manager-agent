from __future__ import annotations

import json
import logging

import httpx
import pytest

from file_manager.agent.model_adapter import (
    ModelAuthError,
    ModelIncompatibleError,
    ModelNetworkError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelServerError,
    ModelUnavailableError,
    OpenAICompatibleAdapter,
    build_chat_endpoint,
    test_model_connection as probe_model_connection,
)
from file_manager.core.errors import SettingsError
from file_manager.logging_config import configure_logging
from file_manager.services.settings_service import (
    MemoryCredentialStore,
    ResolvedProviderConfig,
    SettingsService,
    validate_base_url,
)
from file_manager.storage.repositories import SettingsRepository


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://api.example.com/v1", "https://api.example.com/v1"),
        ("https://api.example.com/v1/", "https://api.example.com/v1"),
        ("http://localhost:8000/v1", "http://localhost:8000/v1"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
    ],
)
def test_valid_base_urls(url, expected):
    assert validate_base_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        "api.example.com/v1",
        "ftp://example.com/v1",
        "http://api.example.com/v1",
        "https://user:pass@example.com/v1",
        "https://example.com/v1?x=1",
        "https://example.com/v1#frag",
        "https:///v1",
    ],
)
def test_invalid_base_urls(url):
    with pytest.raises(SettingsError) as exc:
        validate_base_url(url)
    assert exc.value.code == "INVALID_URL"


def test_settings_persist_nonsecret_and_key_only_in_credential_store(make_context):
    ctx = make_context()
    service = SettingsService(SettingsRepository(ctx.db), context_store := MemoryCredentialStore())
    stored = service.save_provider_settings(
        provider_name="兼容服务",
        base_url="http://localhost:8000/v1/",
        model_name="tool-model",
        api_key="sk-super-secret-value",
    )
    assert stored.base_url == "http://localhost:8000/v1"
    assert stored.model_name == "tool-model"
    assert stored.api_key_configured is True
    assert stored.status == "configured_untested"
    assert context_store.get() == "sk-super-secret-value"
    assert service.is_ready()
    config = service.resolve_ready_config()
    assert config.api_key == "sk-super-secret-value"

    for path in ctx.paths.db_path.parent.glob("test.db*"):
        assert b"sk-super-secret-value" not in path.read_bytes()
    assert ctx.settings_repo.get("provider.base_url") == "http://localhost:8000/v1"
    assert ctx.settings_repo.get("provider.model") == "tool-model"

    # 留空保存保留旧密钥，但状态回到“已配置未测试”
    stored = service.save_provider_settings(
        provider_name="兼容服务",
        base_url="http://localhost:8000/v1",
        model_name="tool-model-v2",
        api_key=None,
    )
    assert context_store.get() == "sk-super-secret-value"
    assert stored.status == "configured_untested"
    cleared = service.clear_api_key()
    assert cleared.api_key_configured is False
    assert cleared.status == "unconfigured"
    assert context_store.get() is None
    with pytest.raises(SettingsError) as exc:
        service.resolve_ready_config()
    assert exc.value.code == "MODEL_NOT_CONFIGURED"


def test_chat_endpoint_construction():
    assert build_chat_endpoint("https://api.example.com/v1") == "https://api.example.com/v1/chat/completions"
    assert (
        build_chat_endpoint("https://api.example.com/v1/chat/completions")
        == "https://api.example.com/v1/chat/completions"
    )


def sample_config() -> ResolvedProviderConfig:
    return ResolvedProviderConfig(
        provider_name="测试",
        base_url="https://api.example.test/v1",
        model_name="tool-model",
        api_key="sk-test-key",
    )


def test_openai_compatible_adapter_parses_single_tool_call_and_sends_no_extra_tools():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "search_files",
                                        "arguments": '{"time_preset":"last_week"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    adapter = OpenAICompatibleAdapter(sample_config(), transport=httpx.MockTransport(handler))
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_files",
                "description": "test",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    reply = adapter.complete([{"role": "user", "content": "hi"}], tools, timeout_seconds=5)
    adapter.close()
    assert captured["url"] == "https://api.example.test/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test-key"
    assert captured["body"]["model"] == "tool-model"
    assert captured["body"]["tools"] == tools
    assert reply.tool_call and reply.tool_call.name == "search_files"
    assert reply.tool_call.arguments == '{"time_preset":"last_week"}'
    assert reply.usage["prompt_tokens"] == 10


@pytest.mark.parametrize(
    ("status", "body", "error_type"),
    [
        (401, {"error": {"message": "bad key"}}, ModelAuthError),
        (403, {"error": {"message": "forbidden"}}, ModelAuthError),
        (404, {"error": {"message": "not found"}}, ModelUnavailableError),
        (429, {"error": {"message": "too many"}}, ModelRateLimitError),
        (500, {"error": {"message": "oops"}}, ModelServerError),
        (400, {"error": {"message": "tools are not supported"}}, ModelIncompatibleError),
        (400, {"error": {"code": "model_not_found"}}, ModelUnavailableError),
        (400, {"error": {"message": "bad parameter"}}, ModelRequestRejectedError),
    ],
)
def test_adapter_maps_http_errors(status, body, error_type):
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(status, json=body)

    adapter = OpenAICompatibleAdapter(sample_config(), transport=httpx.MockTransport(handler))
    with pytest.raises(error_type):
        adapter.complete([], [], timeout_seconds=5)


def test_connection_probe_accepts_valid_tool_call_and_rejects_plain_text():
    def good(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "call_probe",
                                    "type": "function",
                                    "function": {
                                        "name": "connection_probe",
                                        "arguments": '{"nonce":"readonly-check"}',
                                    },
                                }
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    result = probe_model_connection(sample_config(), transport=httpx.MockTransport(good))
    assert result.ok is True
    assert result.status == "ok"
    assert "支持结构化工具调用" in result.message

    def plain(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}]},
        )

    result = probe_model_connection(sample_config(), transport=httpx.MockTransport(plain))
    assert result.ok is False
    assert result.status == "incompatible"
    assert result.error_code == "MODEL_INCOMPATIBLE"


def test_connection_probe_maps_auth_and_network_errors():
    def unauthorized(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    result = probe_model_connection(sample_config(), transport=httpx.MockTransport(unauthorized))
    assert result.ok is False and result.status == "auth"

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    result = probe_model_connection(sample_config(), transport=httpx.MockTransport(offline))
    assert result.ok is False and result.status == "network"
    assert result.error_code == "MODEL_NETWORK"


def test_adapter_network_timeout_and_bad_json():
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    adapter = OpenAICompatibleAdapter(sample_config(), transport=httpx.MockTransport(offline))
    with pytest.raises(ModelNetworkError):
        adapter.complete([], [], timeout_seconds=5)

    def bad_json(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content=b"not-json")

    adapter = OpenAICompatibleAdapter(sample_config(), transport=httpx.MockTransport(bad_json))
    with pytest.raises(ModelIncompatibleError):
        adapter.complete([], [], timeout_seconds=5)

    with pytest.raises(Exception):
        OpenAICompatibleAdapter(sample_config(), transport=httpx.MockTransport(bad_json)).complete(
            [], [], timeout_seconds=0
        )


def test_logging_redacts_secret_patterns_without_touching_content(tmp_path):
    log_path = configure_logging(tmp_path / "logs")
    logger = logging.getLogger("file_manager.test_redaction")
    logger.info("request failed header=Bearer abc.def.ghi key=sk-1234567890abcdef")
    for handler in logging.getLogger().handlers:
        handler.flush()
    text = log_path.read_text(encoding="utf-8")
    assert "abc.def.ghi" not in text
    assert "sk-1234567890abcdef" not in text
    assert "[REDACTED]" in text

