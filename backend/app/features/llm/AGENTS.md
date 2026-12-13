# llm

## Purpose
Single OpenRouter client for every model call (briefing agent, eval judge): model chain, optional local fallback, per-call cost.
Spec: `specs/007-llm.md`.

## Owns
- `client.py`: `LlmClient`, `OpenRouterClient`, `LocalModel`, `LlmReply`, `LlmUsage`, `LlmError`, `client_from_settings`.
- `fake.py`: `FakeLlm` for tests. No tables, no endpoints.

## Contracts
- `await client.complete(system=, user=, json_schema=None) -> LlmReply(text, model, usage)`; `usage.cost_usd` is read from OpenRouter (`usage.cost`), `0` when absent; `model` is the model that served.
- `client_from_settings(settings, *, models=None)`; raises `LlmError("OPENROUTER_API_KEY is not set")` without a key.
- `FakeLlm(replies, model, cost)`: pops replies in order, raises `Exception` entries, records `calls`.
- The SDK takes its transport as `httpx2.AsyncClient` (not `httpx`); tests use `httpx2.MockTransport`.

## Never
- Log prompts or replies, or put them in exceptions, spans or state. `LlmError` holds class name and HTTP status only.
- Send keys anywhere but `base_url`; never send the OpenRouter key to the local server.
- Put `LLM_JUDGE_MODEL` in the briefing chain.
- Call the network in tests.

## Test command
`uv run pytest backend/app/features/llm`

## Learnings
