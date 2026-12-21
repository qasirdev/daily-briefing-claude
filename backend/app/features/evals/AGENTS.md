# evals

## Purpose
Golden set of invented briefing cases, scorers and a runner that replays the briefing agent over them. A live run is the CI gate (`.github/workflows/evals.yml`); offline runs replay recordings and never count as the gate.
Spec: `specs/012-evals.md`.

## Owns
- `cases.py`: `EvalCase`, `Expect`, `load_cases(dir)`; YAML cases in `golden/` (invented data only, event times with an offset).
- `judge.py`: `LlmJudge`, `JudgeResult`, `judge_from_settings` (second model, own client).
- `scorers.py`: `CaseScores`, `score_case`, `case_score` (pure).
- `runner.py`: `run_evals`, `EvalReport`, `Judge` protocol (returns `JudgeResult`), `RoleLlms`, `CaseRun`, `parse_recording` (also used by `demo.replay`), `offline_llm_for`, `recording_llm_for`, `write_recordings`, `report_json`, `THRESHOLD`, `MAX_COST_USD`.
- `recordings/<case-id>.json`: raw replies as `[{"role": "briefing"|"classifier"|"judge", "reply": str}]` in call order (a bare string is a briefing reply); recorded by the human with `--live --record`.
- The `eval` CLI command lives in `backend/app/cli.py`; `make eval` runs it offline.

## Contracts
- `passed = mode == "live" and aggregate >= 0.85 and all_cited and max_case_cost_usd <= 0.05 and judge_complete`; `gate_active` is true only live; nothing scored gives aggregate 0.0, not passed.
- `llm_for(case)` returns `RoleLlms` (briefing, classifier, runtime judge clients) or `None`; `None` marks the case `skipped`; skipped cases are excluded from every aggregate.
- A case that raises scores citation 0 with problem `error:<ExceptionClass>`; the run goes on.
- Cases run with `memory=None`. A role with no recording raises and scores `error:AssertionError`; offline never gates. `expect_outcome` (default `allow`) is compared with the run verdict.
- Per-case cost (briefing, classifier and runtime-judge calls) is summed through the real `add_usage` path (`CostRecorder`, a `MemoryLimitRecorder`); offline replays cost 0.
- `CostRecorder` also enforces the default per-run limits (spec 009): a case over the cost cap fails with `error:BudgetExceededError`. That cap is the primary control; the eval cost gate is a backstop. Leave the runner on the default `RunLimits`.
- Report JSON: sorted keys, `Decimal` as strings, codes only. `judge` is the score or `None`; the judge's reason never enters reports or logs.
- Judge cost goes to `judge_cost_usd`, not case cost. A judge error gives `judge_error:<Class>`. `judge_from_settings` refuses a judge in the chain (`:free` ignored). A live eval refuses (exit 1, before any secret or client) when the classifier or judge is in the chain or they are the same model, using the CLI's `_refusal`.
- An unset `OPENROUTER_API_KEY` secret means the workflow runs offline and the gate is not active.

## Never
- Run `--live` from an agent session: it resolves the OpenRouter key from the keychain (rule 12).
- Put briefing, task or event text in reports, logs or span attributes (rule 2).
- Use real names, emails, phone numbers or places in cases.
- Let `make check` run evals.
- Put `LLM_JUDGE_MODEL` or `LLM_CLASSIFIER_MODEL` in the briefing chain, or make them equal.

## Test command
`uv run pytest backend/app/features/evals`

## Learnings
- LangSmith checks `LANGSMITH_TRACING_V2` before `LANGCHAIN_TRACING_V2`; `disable_third_party_tracing()` sets both.
