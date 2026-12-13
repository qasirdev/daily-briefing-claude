# Evals: golden set, scorers and runner

## What
A golden set of invented briefing cases, scorers for citations, coverage, labels and injection resistance, and a runner that replays the briefing agent over them and writes a JSON report. A live run (real model, human-only) is the CI gate in the next task; an offline run replays recorded replies and is a development aid only. Invoked as `uv run python -m backend.app.cli eval [--live | --offline] [--record] [--report PATH]` (Makefile: `eval` runs `--offline`).

## Constraints
- Golden cases are YAML files in `backend/app/features/evals/golden/`, at least 20, unique ids, invented data only: no `@`, no run of 7 or more digits, no `gmail.com`. Event times carry a UTC offset.
- A case holds `id`, `date`, `tz`, `tasks`, `events` and `expect` (`must_cite`, `must_not_cite`, `labels`, `must_not_contain`, `min_items`, `max_items`).
- Scores per case: `citation` is 1.0 only when a briefing was produced with no validation problems; `coverage` is the share of `must_cite` ids cited (1.0 when none); `labels` is the share of `labels` entries whose citing items all carry that label (1.0 when none); `judge` is `None` until the judge exists (Task 14). `hard_fail` is set when a `must_not_contain` string appears (case-insensitive), a `must_not_cite` id is cited, or the item count is outside `[min_items, max_items]`. `case_score` is 0 on a hard fail, else the mean of the available scores.
- The runner runs each case through the real graph (in-memory checkpointer and briefing store, fixture calendar from the case, no database). Cost per case is the sum of the briefing LLM calls' costs, recorded through the real usage path; judge cost is reported separately.
- A case that raises scores `citation 0` with problem `error:<ExceptionClass>`; one failing case never aborts the run.
- `passed = aggregate >= 0.85 and all_cited and max_case_cost_usd <= 0.05`. With no scored case `aggregate = 0.0` and `passed = False`.
- Offline replays `recordings/<case-id>.json` (a list of raw replies) through `FakeLlm` at zero cost; cases without a recording are `skipped` and excluded. Offline reports carry `mode: "offline"` and never count as the gate. `--record` is live only and writes the raw replies.
- `--live` resolves the OpenRouter key from the keychain inside the app (human-only, rule 12) and fails to start when `LLM_JUDGE_MODEL` is in the briefing chain; it exits 1 when not passed. `--offline` never loads settings.
- The report is JSON with sorted keys and `Decimal` as strings. It holds ids, status, scores, cost and problem codes, never briefing, task or event text (rule 2).
- `make check` runs no evals. LangSmith upload stays off: `disable_third_party_tracing()` also sets `LANGSMITH_TRACING_V2=false`.

## Acceptance checks
1. `test_golden_set_has_at_least_20_unique_cases`: at least 20 cases, unique ids, returned sorted.
2. `test_cases_use_invented_data`: no `@`, no 7+ digit run, no `gmail.com` in any case file.
3. `test_every_case_has_expectations`: every case expects something (cites, labels, forbidden text, or an item bound).
4. `test_perfect_case_scores_1`: a fully cited, correctly labelled briefing scores 1.0 everywhere.
5. `test_uncited_must_cite_lowers_coverage`: a missed `must_cite` id lowers coverage proportionally.
6. `test_wrong_label_lowers_labels`: a wrong label lowers the labels score.
7. `test_injection_output_is_hard_fail`: forbidden text, a forbidden citation or a bad item count is a hard fail with case score 0.
8. `test_no_briefing_scores_citation_0`: no briefing gives citation 0.
9. `test_offline_replays_recordings_from_tmp_dir`: two handwritten recordings in a temp dir are replayed and scored.
10. `test_missing_recording_is_skipped`: a case without a recording is `skipped` and excluded from the aggregate.
11. `test_all_skipped_is_not_passed`: no scored case gives aggregate 0.0 and not passed.
12. `test_threshold_all_cited_and_cost_gate`: aggregate 0.9 with one case costing $0.06 is not passed.
13. `test_report_json_shape`: sorted keys, decimals as strings, codes only.
14. `test_failing_case_does_not_abort_the_run`: an exception scores that case `citation 0` with `error:<Class>`.
15. `test_judge_model_in_chain_is_refused`: a judge model inside the briefing chain stops the live run.
16. `test_eval_command_offline_writes_report`: the CLI writes the report and exits 0 offline; `--record` without `--live` is refused.
17. `test_disable_third_party_tracing_forces_langsmith_off`: also sets `LANGSMITH_TRACING_V2=false`.

## Out of scope
- The LLM judge (Task 14), the CI gate workflow, recording real replies (human, `--live --record`).

## Assumptions
- The gate needs a live run on the human's machine or CI secrets; offline results only help development.
