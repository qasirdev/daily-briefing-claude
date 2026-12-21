# 0002. One OpenRouter client with a model fallback chain

Date: 2026-12-12

## Status
Accepted

## Context
Every model call (briefing, classifier, judge) needs a provider, a bounded cost and a way to survive one model
being down. The Phase 1 design mirrored the owner's earlier app: OpenRouter with a free primary and a small paid
fallback ([design section 3](../superpowers/specs/2026-12-12-phase-1-thin-briefing-design.md)), with a target below $0.05 per run (design section 2, Goals). The design lists no
formal "approaches" table for this decision; the alternatives below are the ones it names or rules out.

## Decision
We will send every model call through one OpenRouter client ([spec 007](../../specs/007-llm.md)).
- The chain is `LLM_OPENROUTER_MODELS` (at most 3 entries), sent as OpenRouter's `models` array with the
  `fallback` route. An empty list falls back to `LLM_PRIMARY_MODEL` ([spec 002](../../specs/002-config.md)).
- The client is the `openai` SDK pointed at `OPENROUTER_BASE_URL`, built with `max_retries=0`. Its own loop makes at most 2
  retries on connection errors, timeouts, 429 and 5xx (standing rule 7). The key goes only to the OpenRouter URL.
- `provider.data_collection` is `deny` by default, so endpoints that log prompts are skipped (`test_data_collection_deny_sent_by_default`).
- A local OpenAI-compatible model is used only when `LOCAL_LLM_ENABLED=true`, after OpenRouter fails: Mac only,
  never CI (`test_local_fallback_used_when_enabled`).
- The classifier and the judge are different models, outside the briefing chain ([ADR 0004](0004-tiered-guardrails.md)).

Alternatives considered:
- **LangChain model wrappers.** Not used: LangGraph only orchestrates (design section 7).
- **A single fixed model with no chain.** Only the empty-list fallback to `LLM_PRIMARY_MODEL` remains; the chain
  is what survives one model failing.
- **A local model as the main path.** Allowed only as an optional last fallback, never in CI.

## Consequences
- One place enforces timeouts, retries, usage and cost capture, and the no-prompt-text rule: `LlmError` carries
  the exception class and HTTP status only (`test_error_has_no_prompt_text`).
- Cost is read from OpenRouter's `usage.cost` and stored per run. A fallback is billed at its own price, so a
  run served by `openai/gpt-4o-mini` costs money although the primary is `:free` (design section 7).
- Per-run limits (10 calls, $0.05, 300 s) count classifier and judge calls too (Phase 2 design section 3; [spec 009](../../specs/009-runs.md); counters carry across a resume, `test_run_timeout_resume_carries_counters`).
- Privacy is a setting: with `deny`, free endpoints that log prompts are skipped and the paid fallback answers.
- Tests and offline evals never need a key: `FakeLlm` replays replies in order (`test_fake_llm_replays_in_order_and_runs_out`).

## References
- Merged: PR #3 (design), PR #8 (OpenRouter client and screening), PR #14 (run limits).
- Specs: [007](../../specs/007-llm.md), [002](../../specs/002-config.md), [009](../../specs/009-runs.md).
