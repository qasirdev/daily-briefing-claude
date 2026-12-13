# llm

## Purpose
Single OpenRouter client for every model call (briefing agent, eval judge): model chain, optional local fallback, per-call cost.
Spec: `specs/007-llm.md`.

## Owns
- `client.py`: `LlmClient`, `OpenRouterClient`, `LocalModel`, `LlmReply`, `LlmUsage`, `LlmError`, `client_from_settings`.
- `fake.py`: `FakeLlm` for tests. No tables, no endpoints.

## Contracts
- `await client.complete(system=, user=, json_schema=None) -> LlmReply(text, model, usage, attempts, fallback)`; `usage.cost_usd` is read from OpenRouter (`usage.cost`), `0` when absent; `model` is the model that served.
- Retries are the client's own loop (SDK `max_retries=0`): ≤ 2 on connection errors, timeouts, 429, 5xx; backoff 0.5 s, 1 s (tests pass `backoff_s=(0, 0)`). `LlmError.timeout`/`.attempts` describe the failure.
- `client_from_settings(settings, *, models=None)` sends `max_tokens = LLM_MAX_OUTPUT_TOKENS`; raises `LlmError("OPENROUTER_API_KEY is not set")` without a key.
- `FakeLlm(replies, model, cost)`: pops replies in order (str or a full `LlmReply`), raises `Exception` entries, records `calls`.
- The SDK takes its transport as `httpx2.AsyncClient` (not `httpx`); tests use `httpx2.MockTransport`.

## Never
- Log prompts or replies, or put them in exceptions, spans or state. `LlmError` holds class name and HTTP status only.
- Send keys anywhere but `base_url`; never send the OpenRouter key to the local server.
- Put `LLM_JUDGE_MODEL` in the briefing chain.
- Call the network in tests.

## Test command
`uv run pytest backend/app/features/llm`

## Learnings
