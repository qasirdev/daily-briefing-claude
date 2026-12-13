"""Acceptance checks for spec 007 (OpenRouter LLM client)."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from backend.app.features.config.settings import Settings
from backend.app.features.llm.client import (
    LlmError,
    LocalModel,
    OpenRouterClient,
    client_from_settings,
)
from backend.app.features.llm.fake import FakeLlm

CHAIN = ["openai/gpt-oss-120b", "openai/gpt-4o-mini"]
Handler = Callable[[httpx2.Request], httpx2.Response]


def _ok(model: str = "openai/gpt-oss-120b", cost: float | None = 0.00042) -> httpx2.Response:
    usage: dict[str, Any] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    if cost is not None:
        usage["cost"] = cost
    return httpx2.Response(
        200,
        json={
            "id": "gen-1",
            "object": "chat.completion",
            "created": 1,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "hello"},
                }
            ],
            "usage": usage,
        },
    )


def _client(
    handler: Handler,
    *,
    local: LocalModel | None = None,
    max_retries: int = 0,
) -> OpenRouterClient:
    return OpenRouterClient(
        SecretStr("sk-or-test"),
        "https://openrouter.test/api/v1",
        CHAIN,
        "fallback",
        5.0,
        local=local,
        max_retries=max_retries,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )


def _recording(
    bodies: list[dict[str, Any]], response: Callable[[], httpx2.Response] = _ok
) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return response()

    return handler


async def test_sends_chain_and_usage_flags() -> None:
    bodies: list[dict[str, Any]] = []
    await _client(_recording(bodies)).complete(system="s", user="u")
    body = bodies[0]
    assert body["models"] == CHAIN
    assert body["model"] == CHAIN[0]
    assert body["usage"]["include"] is True
    assert body["route"] == "fallback"
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert "response_format" not in body


async def test_json_schema_response_format_sent() -> None:
    bodies: list[dict[str, Any]] = []
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    await _client(_recording(bodies)).complete(system="s", user="u", json_schema=schema)
    assert bodies[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "schema": schema, "strict": False},
    }


async def test_400_retries_once_without_response_format() -> None:
    bodies: list[dict[str, Any]] = []
    responses = [httpx2.Response(400, json={"error": "unsupported"}), _ok()]

    reply = await _client(_recording(bodies, lambda: responses.pop(0))).complete(
        system="s", user="u", json_schema={"type": "object"}
    )
    assert reply.text == "hello"
    assert len(bodies) == 2
    assert "response_format" in bodies[0]
    assert "response_format" not in bodies[1]


async def test_second_400_raises_llm_error() -> None:
    bodies: list[dict[str, Any]] = []
    client = _client(_recording(bodies, lambda: httpx2.Response(400, json={"error": "x"})))
    with pytest.raises(LlmError, match="BadRequestError"):
        await client.complete(system="s", user="u", json_schema={"type": "object"})
    assert len(bodies) == 2


async def test_data_collection_deny_sent_by_default() -> None:
    bodies: list[dict[str, Any]] = []
    await _client(_recording(bodies)).complete(system="s", user="u")
    assert bodies[0]["provider"]["data_collection"] == "deny"


async def test_reports_served_model_and_cost() -> None:
    bodies: list[dict[str, Any]] = []
    client = _client(_recording(bodies, lambda: _ok("openai/gpt-4o-mini", 0.00042)))
    reply = await client.complete(system="s", user="u")
    assert reply.model == "openai/gpt-4o-mini"
    assert reply.usage.cost_usd == Decimal("0.00042")
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (10, 5)


async def test_missing_cost_is_zero() -> None:
    bodies: list[dict[str, Any]] = []
    reply = await _client(_recording(bodies, lambda: _ok(cost=None))).complete(system="s", user="u")
    assert reply.usage.cost_usd == Decimal("0")


async def test_local_fallback_used_when_enabled() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.host, json.loads(request.content)))
        if request.url.host == "openrouter.test":
            return httpx2.Response(503)
        return _ok("llama-3-8b", None)

    client = _client(handler, local=LocalModel("http://local.test/v1", "local/llama-3-8b"))
    reply = await client.complete(system="s", user="u")
    assert [host for host, _ in seen] == ["openrouter.test", "local.test"]
    assert seen[1][1]["model"] == "llama-3-8b"
    assert "models" not in seen[1][1]
    assert reply.text == "hello"
    assert reply.usage.cost_usd == Decimal("0")


async def test_local_fallback_gets_placeholder_key() -> None:
    auth: dict[str, str] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        auth[request.url.host] = request.headers["Authorization"]
        if request.url.host == "openrouter.test":
            return httpx2.Response(503)
        return _ok("llama-3-8b", None)

    client = _client(handler, local=LocalModel("http://local.test/v1", "local/llama-3-8b"))
    await client.complete(system="s", user="u")
    assert auth["local.test"] == "Bearer local"
    assert "sk-or-test" not in auth["local.test"]
    assert auth["openrouter.test"] == "Bearer sk-or-test"


async def test_error_has_no_prompt_text() -> None:
    client = _client(lambda request: httpx2.Response(503, text="secret meeting echoed"))
    with pytest.raises(LlmError) as info:
        await client.complete(system="s", user="secret meeting")
    assert "secret meeting" not in str(info.value)
    assert "sk-or-test" not in str(info.value)
    assert "503" in str(info.value)


async def test_retries_then_succeeds_on_503() -> None:
    responses = [httpx2.Response(503, headers={"retry-after-ms": "1"}), _ok()]
    client = _client(lambda request: responses.pop(0), max_retries=1)
    assert (await client.complete(system="s", user="u")).text == "hello"


def test_client_from_settings_requires_key() -> None:
    with pytest.raises(LlmError, match="OPENROUTER_API_KEY is not set"):
        client_from_settings(Settings(_env_file=None, openrouter_api_key=None))  # type: ignore[call-arg]


def test_client_from_settings_builds_client() -> None:
    settings = Settings(_env_file=None, openrouter_api_key=SecretStr("k"))  # type: ignore[call-arg]
    assert isinstance(client_from_settings(settings, models=["a/b"]), OpenRouterClient)


async def test_fake_llm_replays_in_order_and_runs_out() -> None:
    fake = FakeLlm(["one", RuntimeError("boom")])
    assert (await fake.complete(system="s", user="u")).text == "one"
    with pytest.raises(RuntimeError):
        await fake.complete(system="s2", user="u2")
    with pytest.raises(AssertionError, match="no more replies"):
        await fake.complete(system="s", user="u")
    assert fake.calls == [("s", "u"), ("s2", "u2"), ("s", "u")]
