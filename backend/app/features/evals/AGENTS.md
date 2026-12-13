# evals

## Purpose
Golden set of invented briefing cases, scorers and a runner that replays the briefing agent over them. A live run is the CI gate (next task); offline runs replay recordings and never count as the gate.
Spec: `specs/012-evals.md`.

## Owns
- `cases.py`: `EvalCase`, `Expect`, `load_cases(dir)`; YAML cases in `golden/` (invented data only, event times with an offset).
- `scorers.py`: `CaseScores`, `score_case`, `case_score` (pure).
- `runner.py`: `run_evals`, `EvalReport`, `Judge` protocol, `offline_llm_for`, `recording_llm_for`, `write_recordings`, `check_judge_not_in_chain`, `report_json`, `THRESHOLD`, `MAX_COST_USD`.
- `recordings/<case-id>.json`: raw model replies, a JSON list; recorded by the human with `--live --record`.
- The `eval` CLI command lives in `backend/app/cli.py`; `make eval` runs it offline.

## Contracts
- `passed = aggregate >= 0.85 and all_cited and max_case_cost_usd <= 0.05`; nothing scored gives aggregate 0.0, not passed.
- `llm_for(case)` returning `None` marks the case `skipped`; skipped cases are excluded from every aggregate.
- A case that raises scores citation 0 with problem `error:<ExceptionClass>`; the run goes on.
- Per-case cost is summed through the real `add_usage` path (`CostRecorder`); offline replays cost 0.
- Report JSON: sorted keys, `Decimal` as strings, codes only. `judge` is `None` until Task 14.

## Never
- Run `--live` from an agent session: it resolves the OpenRouter key from the keychain (rule 12).
- Put briefing, task or event text in reports, logs or span attributes (rule 2).
- Use real names, emails, phone numbers or places in cases.
- Let `make check` run evals.
- Put `LLM_JUDGE_MODEL` in the briefing chain.

## Test command
`uv run pytest backend/app/features/evals`

## Learnings
- LangSmith checks `LANGSMITH_TRACING_V2` before `LANGCHAIN_TRACING_V2`; `disable_third_party_tracing()` sets both.
