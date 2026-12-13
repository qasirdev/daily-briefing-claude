"""OpenRouter chat client with a model chain, optional local fallback and per-call cost."""

import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal, Protocol

import openai
from openai import AsyncOpenAI
from pydantic import SecretStr

from backend.app.features.config.settings import Settings

if TYPE_CHECKING:
    import httpx2

logger = logging.getLogger(__name__)

LOCAL_PREFIX = "local/"
LOCAL_API_KEY = "local"  # placeholder: local servers ignore it  # noqa: S105


@dataclass(frozen=True)
class LlmUsage:
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


@dataclass(frozen=True)
class LlmReply:
    text: str
    model: str
    usage: LlmUsage


class LlmError(Exception):
    """Carries an exception class name and HTTP status only; never prompt or reply text."""


class LlmClient(Protocol):
    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply: ...


@dataclass
class LocalModel:
    base_url: str
    model: str


def _describe(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    return f"{name} (HTTP {status})" if status is not None else name


def _cost(usage: Any) -> Decimal:
    extra = getattr(usage, "model_extra", None) or {}
    raw = extra.get("cost")
    if raw is None:
        return Decimal("0")
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        return Decimal("0")


class OpenRouterClient:
    def __init__(
        self,
        api_key: SecretStr,
        base_url: str,
        models: list[str],
        route: str | None,
        timeout_s: float,
        *,
        data_collection: Literal["allow", "deny"] = "deny",
        local: LocalModel | None = None,
        max_retries: int = 2,
        http_client: "httpx2.AsyncClient | None" = None,
    ) -> None:
        self._models = list(models)
        self._route = route
        self._data_collection = data_collection
        self._local = local
        self._remote = AsyncOpenAI(
            api_key=api_key.get_secret_value(),
            base_url=base_url,
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=http_client,
        )
        self._local_client = (
            AsyncOpenAI(
                api_key=LOCAL_API_KEY,
                base_url=local.base_url,
                timeout=timeout_s,
                max_retries=0,
                http_client=http_client,
            )
            if local is not None
            else None
        )

    async def complete(
        self, *, system: str, user: str, json_schema: dict[str, Any] | None = None
    ) -> LlmReply:
        extra_body: dict[str, Any] = {
            "models": self._models,
            "usage": {"include": True},
            "provider": {"data_collection": self._data_collection},
        }
        if self._route:
            extra_body["route"] = self._route
        try:
            return await self._call(
                self._remote, self._models[0], system, user, json_schema, extra_body
            )
        except LlmError as remote_error:
            if self._local is None or self._local_client is None:
                raise
            logger.warning("openrouter failed, trying local model")
            model = self._local.model.removeprefix(LOCAL_PREFIX)
            try:
                return await self._call(self._local_client, model, system, user, json_schema, None)
            except LlmError as local_error:
                raise LlmError(f"{remote_error}; local: {local_error}") from None

    async def _call(
        self,
        client: AsyncOpenAI,
        model: str,
        system: str,
        user: str,
        json_schema: dict[str, Any] | None,
        extra_body: dict[str, Any] | None,
    ) -> LlmReply:
        messages: Any = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        response_format: Any = (
            {
                "type": "json_schema",
                "json_schema": {"name": "reply", "schema": json_schema, "strict": False},
            }
            if json_schema is not None
            else openai.NOT_GIVEN
        )
        try:
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    response_format=response_format,
                    extra_body=extra_body,
                )
            except openai.BadRequestError:
                if json_schema is None:
                    raise
                response = await client.chat.completions.create(
                    model=model, messages=messages, extra_body=extra_body
                )
        except openai.APIError as exc:
            raise LlmError(_describe(exc)) from None
        text = response.choices[0].message.content if response.choices else None
        if text is None:
            raise LlmError("empty reply")
        usage = response.usage
        return LlmReply(
            text=text,
            model=response.model,
            usage=LlmUsage(
                input_tokens=usage.prompt_tokens if usage else 0,
                output_tokens=usage.completion_tokens if usage else 0,
                cost_usd=_cost(usage),
            ),
        )


def client_from_settings(
    settings: Settings, *, models: list[str] | None = None, local_fallback: bool = True
) -> OpenRouterClient:
    if settings.openrouter_api_key is None:
        raise LlmError("OPENROUTER_API_KEY is not set")
    local = (
        LocalModel(settings.local_llm_base_url, settings.llm_fallback_model)
        if settings.local_llm_enabled and local_fallback
        else None
    )
    return OpenRouterClient(
        settings.openrouter_api_key,
        settings.openrouter_base_url,
        models or settings.models_chain(),
        settings.llm_openrouter_route or None,
        settings.llm_timeout_s,
        data_collection=settings.openrouter_data_collection,
        local=local,
    )
