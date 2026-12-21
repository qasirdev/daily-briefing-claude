# CLI, briefing page and run page

## What
The scheduled `run` command that produces the day's briefing exactly once, the local web pages that show it (`/`, the run history `/runs` and `/runs/{id}`; the app's other pages are `/login` (spec 004), `/tasks` (spec 005) and `/memory` (spec 015)), and the `serve`, `migrate`, `google-auth`, `demo seed` and `demo run` commands. Invoked as `uv run python -m backend.app.cli <cmd>` (Makefile: `run`, `serve`, `migrate`).

## Constraints
- `run [--date YYYY-MM-DD] [--resume RUN_ID] [--force]`: today is `datetime.now(ZoneInfo(BRIEFING_TZ)).date()`. Any `succeeded`, non-degraded run for the date (`RunStore.has_succeeded_run`, even if a later run failed; a degraded run does not count) without `--force` prints `already done`, exit 0. These lookups run before dependencies are built, so a no-op day never builds the LLM client or calendar source. If the latest run for the date is `in_progress`, or `failed` with `error_code == "run_timeout"`, it is resumed; otherwise (including a `budget_calls`/`budget_cost` failure) a new run starts. `build_deps` passes `RunLimits.from_settings(settings)`. `--resume` resumes that id directly. On a resume of a known run it first prints `resuming after: <last_confirmed_step or "start">` from the run record (an unknown id prints no such line, only `error: unknown_run`). Exit 0 on succeeded, 1 on failed.
- The whole command holds `pg_try_advisory_lock(0x6461696C79627269)` on its own unpooled connection (NullPool, autocommit), released with a shielded `pg_advisory_unlock` in `finally` (also on cancellation). If taken: print `another run is in progress`, exit 0. Production `DATABASE_URL` must be a direct or session-mode connection: a transaction-mode pooler breaks session locks.
- Calendar is `GoogleCalendarSource` when `CALENDAR_SOURCE=google` (closed after the run), else `load_fixture(CALENDAR_FIXTURE_PATH)`.
- `run` prints only run id, status, item count, error code, problem codes, `degraded: <codes>` (when set), cost (from the run record) and `next run: <next_run_at(now, tz, briefing_at)>`. Never task or event text (rule 2). The CLI opens no span itself; `run_briefing` wraps the run.
- Logging: `httpx` and `httpcore` loggers are set to WARNING so request URLs (they hold the calendar id) never reach INFO logs.
- `serve [--port 8000] [--host 127.0.0.1]` runs uvicorn on `127.0.0.1` and disposes its engine on shutdown. Any other host is refused (`serve refused: non_loopback_host` on stderr, exit 2, before any secret is resolved) unless `DEMO_MODE=true` and the demo guard passes (spec 019; the intended use is the demo container, which serves on `0.0.0.0` while Compose publishes `127.0.0.1:8000` only). Outside demo mode `serve` also refuses the public demo token (`serve refused: demo_token_outside_demo`, exit 2). `migrate` is `alembic upgrade head`. `google-auth` runs the consent helper.
- Demo commands (spec 019): `demo seed` replaces the demo data, `demo run` replays today's run offline through the real graph (`build_deps` with the recorded roles and the re-dated fixture; no model, Google client or delivery; exit 0 only for `succeeded` + `allow`; before any write it checks `SELECT current_database()` is `briefing_demo`). They, and `serve`/`migrate` with `DEMO_MODE=true`, load settings with the demo guard as the `resolve` function: the guard sees the raw values and nothing is resolved. A refusal prints `demo refused: <code>` on stderr and exits 2; `demo seed`/`demo run` without `DEMO_MODE=true` print `demo refused: demo_mode_off`, checked before the guard.
- `GET /` shows today's briefing, else the latest marked `from <date>`, else `No briefing yet`. Each item: priority, an `observed`/`suggested` badge, text, source chips (task: link `/tasks#task-<id>`; event: `event <first 8 chars>`), and a link to the run page. A degraded briefing (`BriefingView.degraded`, joined from `runs.degraded`) shows the banner `Some inputs could not be read; this briefing may be incomplete.` with a link to the run. Autoescape stays on.
- `GET /` for a `needs_review` briefing of today shows the banner `Held for review`, the `codes` of the run's latest `decide` step (plain escaped text), the items, and a form with hidden `run_id` and Publish / Discard buttons. A `discarded` briefing of today shows `Today's briefing was discarded.` (no items, no degraded banner) with no fallback to an older one.
- `POST /briefings/{briefing_id}/review` (login and same-origin) takes form fields `run_id` and `action` (`publish`|`discard`). One conditional UPDATE needs the id, the run, status `needs_review` and `briefing_date` equal to today in `BRIEFING_TZ`; a read then picks the outcome. A malformed briefing id (checked first) or an unknown one gives 404; a malformed `run_id` or other action gives 422. `changed` gives 303 `/`. 409 `conflict.html`: `already_reviewed` (`This briefing was already reviewed.`, also a briefing never held), `replaced` (`This briefing changed; reload the page.`), `expired` (`This briefing is from an earlier day; it can no longer be reviewed.`). Nothing changes on any non-303 outcome.
- `GET /runs/{id}`: status, verdict, models, tokens, cost, `LLM calls`, `Degraded`, `Last confirmed step`, and steps with status (`ok`/`error`/`timeout`/`unknown`), duration in ms and detail as sorted `key=value` codes (e.g. `attempts`, `fallback`). A failed run whose final step is not `ok` shows `Stopped at: <that step>`; earlier non-`ok` steps followed by a resume do not count, and it is omitted when the final step is `ok`. Unknown or malformed id gives a small HTML 404 page. Both pages require login.
- LangSmith upload is forced off in `main()` and `create_app` via `disable_third_party_tracing()` (sets `LANGSMITH_TRACING` and `LANGCHAIN_TRACING_V2` to `false`, removes `LANGSMITH_API_KEY`/`LANGCHAIN_API_KEY`), because graph state holds raw task and event text (rules 2, 12).
- Web hardening: session cookie `daily_briefing_session`; every response, 500s included, carries `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`; a non-integer `priority` on `POST /tasks` re-renders the tasks page with 422. Logout clears the cookie, but a stolen signed cookie stays valid until it expires (residual risk, documented in `web/AGENTS.md`).
- `GET /runs` lists runs newest first, 20 per page (it fetches 21 to know whether a next page exists). Columns: date (linking to `/runs/<id>`), status, verdict, cost, LLM calls, duration, delivery (`<channel> <kind> <status>` per delivery row, from one delivery `summaries` query for the page's runs; spec 017) and feedback counts (`n useful`, `n not useful`, from one `counts_for_runs` query for the page's runs). The cursor is `?before=<iso started_at>&before_id=<uuid>`: a naive `before` is read as UTC and is converted to UTC inside the same `try` that parses it, so a malformed value, a bad `before_id`, a `before_id` without `before`, or an overflowing value such as `0001-01-01T00:00:00+01:00` gives 400 (`bad_request.html`). The "Older" link shows only when another page exists; an empty first page says `No runs yet.`, an empty later page `No older runs.`.
- `GET /` also shows, for today's `published` briefing only, two submit buttons per item (`Useful`, `Not useful`, `aria-pressed` for the current vote); `POST /runs/{run_id}/items/{position}/feedback` is specified in `specs/018-feedback.md`. `feedback export [--date D] [--out DIR]` writes the local export files; it resolves only `database_url`.
- `GET /runs/{id}` also shows the run's feedback counts and the voted item positions (never item text).
- Delivery (spec 017): after the graph finishes, `run` delivers a `succeeded` run (allow: the briefing, escalate: a notice, block: nothing) and prints `delivery: <channel> <kind> <status>`; a delivery error is logged as a code and never changes the exit code. `run` and `serve` also resolve the enabled channels' secrets (`run_secrets`, `serve_secrets`). A successful Publish schedules the briefing delivery as a background task; the 303 never waits for it or changes. `GET /runs/{id}` lists the deliveries (it never reconciles them, which would race a Retry's redirect) with `Retry delivery` for `failed`, `unknown` and claimed `pending` rows (and the may-send-twice warning for `unknown` and claimed `pending`), posting to `POST /deliveries/{id}/retry`; `GET /runs` has a Delivery column. A `deliver` step is recorded after the graph and never counts as the last confirmed step, so `resuming after:` always names a graph step.

## Acceptance checks
1. `test_second_run_same_day_is_noop`: a succeeded run for the date gives exit 0, `already done`, no `run_briefing` call and `build_deps` never called.
1a. `test_succeeded_then_failed_force_still_noop`: a succeeded run followed by a failed forced one is still a no-op.
2. `test_in_progress_run_is_resumed`: the latest run in progress is passed as `resume_run_id`.
2a. `test_run_timeout_run_is_auto_resumed`: the latest run `failed` with `run_timeout` is passed as `resume_run_id`.
2b. `test_budget_failed_run_is_not_resumed`: the latest run `failed` with `budget_calls` → a new run (`resume_run_id is None`).
2c. `test_build_deps_passes_run_limits_from_settings`: custom `RUN_*` settings reach `GraphDeps.limits` (checkpointer patched, no database).
3. `test_force_starts_new_run`: `--force` starts a new run despite a succeeded one.
4. `test_explicit_resume_passes_the_id`: `--resume ID` resumes that id.
5. `test_run_prints_ids_counts_cost_and_next_run`: output has run id, status, items, cost and next run; the calendar context is closed.
6. `test_failed_run_exits_1`: a failed result exits 1 and prints the error code.
7. `test_concurrent_run_exits_when_lock_held` (db): with the lock held on a second connection, exit 0, `run_briefing` not called; the lock is free again after a normal run.
8. `test_serve_binds_localhost`: uvicorn is called with `host="127.0.0.1"` and the port.
8a. `test_serve_disposes_engine_on_shutdown`: the engine is disposed after uvicorn returns.
8b. `test_lock_released_when_run_is_cancelled`: unlock, connection close and engine dispose run when the command is cancelled.
9. `test_migrate_upgrades_to_head`: `migrate` calls alembic upgrade to `head`.
10. `test_http_client_loggers_quiet_below_warning`: after logging setup `httpx` and `httpcore` do not emit INFO.
11. `test_briefing_page_shows_labels_and_sources` (db): labels, source chips, links and run link.
12. `test_older_briefing_is_marked_with_its_date` (db): the latest older briefing shows `from <date>`.
13. `test_briefing_text_escaped` (db): HTML in item text is escaped.
14. `test_no_briefing_message` (db): `No briefing yet` when none exists.
15. `test_run_page_shows_cost_and_steps` (db): status, verdict, models, tokens, cost and step durations in ms.
16. `test_run_page_404` (db): unknown and malformed ids give an HTML 404 page.
17. `test_pages_require_login`: `/` and `/runs/{id}` redirect (303, `Location: /login`) when anonymous.
18. `test_security_headers_on_every_response`: both headers on 200, 404, 400 and 403 responses.
19. `test_session_cookie_name`: the cookie is `daily_briefing_session`.
20. `test_non_integer_priority_rerenders_page_with_422` (db): HTML page with status 422.
21. `test_security_headers_on_unhandled_error`: a route that raises gets 500, both headers and no exception text.
22. `test_disable_third_party_tracing_forces_langsmith_off` (runs): env flags set to `false`, API keys removed.
23. `test_main_disables_langsmith_upload` and `test_create_app_disables_langsmith_upload`: `main()` and `create_app` call it.
24. `test_default_calendar_is_the_fixture_source`, `test_google_calendar_source_is_built_and_closed`, `test_google_calendar_needs_its_settings`: the real `_open_calendar` choice, with no network.
25. `test_cli_resume_prints_last_confirmed_step`: an auto-resume prints `resuming after: screen`; an explicit resume with no confirmed step prints `resuming after: start`; an unknown `--resume` id and a new run print neither.
26. `test_run_prints_degraded`: a result with `degraded=["calendar"]` prints `degraded: calendar`; a full run prints no `degraded` line.
27. `test_degraded_banner_shown` (db): the banner appears, with a link to the run, only once the briefing's run is marked degraded.
28. `test_run_page_shows_limits_status_and_detail` (db): `LLM calls: 2`, `Degraded: yes`, a `timeout` step, `calendar=degraded`, `attempts=3`, `fallback=local`, `Last confirmed step: screen`, `Stopped at: generate`.
29. `test_stopped_at_names_only_a_final_failed_step`: a run resumed after a `timeout` that then failed validation (final steps `ok`) shows no `Stopped at`; final `unknown` then `error` `generate` shows `Stopped at: generate`; a succeeded run shows none.
30. `test_run_exits_1_when_database_unavailable`: an unreachable database prints `error: database_unavailable` to stderr (no traceback, host or password) and exits 1 without building the dependencies.
31. `test_missing_fixture_is_not_reported_as_database_unavailable`: a missing calendar fixture still raises `FileNotFoundError`; only the driver-level `DB_CONNECTION_ERRORS` tuple (`OperationalError`/`InterfaceError`) maps to `database_unavailable`. That tuple can also catch a non-connection failure such as a deadlock or cancelled query (see the comment in `db/session.py`).
32. `test_escalated_run_prints_held_for_review_and_exits_0`: a result with verdict `escalate` prints `held for review` and exits 0.
33. `test_allowed_run_does_not_print_held_for_review`: an `allow` result prints no `held for review` line.
34. `test_run_refused_when_classifier_in_chain`: a classifier model in the briefing chain (`:free`-insensitive) prints `run refused: LLM_CLASSIFIER_MODEL must not be in the briefing model chain` to stderr and exits 1; `build_deps` is never called.
35. `test_run_refused_when_judge_in_chain`: the same for `LLM_JUDGE_MODEL`.
36. `test_run_refused_when_classifier_equals_judge`: equal models (`:free`-insensitive) print `run refused: LLM_CLASSIFIER_MODEL must differ from LLM_JUDGE_MODEL`, exit 1, no `build_deps`.
37. `test_build_deps_builds_classifier_and_judge_clients`: the classifier and judge clients are built from their own model with no local fallback.
38. `test_held_briefing_not_shown_as_published` (db): today's `needs_review` briefing shows `Held for review` and its items, and no older published briefing.
39. `test_discarded_briefing_shows_discarded_message_without_fallback` (db): today's `discarded` briefing shows `Today's briefing was discarded.`, none of its items and no older published briefing.
40. `test_held_briefing_shows_banner_codes_and_buttons` (db): the `Held for review` banner, the `decide` step's reason codes (plain text, escaped), the items, and a form with the hidden `run_id` and Publish / Discard buttons.
41. `test_publish_makes_briefing_normal` (db): Publish gives 303 to `/`; the briefing shows as normal with no buttons.
42. `test_discard_shows_discarded_message` (db): Discard gives 303 to `/`, which shows `Today's briefing was discarded.`.
43. `test_second_review_is_409` (db): a second review of the same briefing gives 409 `This briefing was already reviewed.`.
44. `test_review_of_replaced_briefing_is_409` (db): posting run A's `run_id` after run B took the date gives 409 `This briefing changed; reload the page.`; B stays `needs_review`.
45. `test_force_after_discard_publishes` (db): after Discard, a later published run shows its items with no discarded message.
46. `test_review_requires_login_and_same_origin`: anonymous gives 303 to `/login`; a missing or foreign Origin gives 403.
47. `test_review_unknown_id_404` (db): an unknown or malformed briefing id gives 404.
48. `test_review_bad_action_rejected` (db): `action=delete` or a malformed `run_id` gives 422 and changes nothing.
49. `test_malformed_id_with_bad_action_is_404` (db): a malformed briefing id gives 404 even with a bad `action` and `run_id`.
50. `test_reason_codes_are_escaped` (db): a reason code containing `<` and `&` is rendered escaped.
51. `test_review_after_midnight_refused` (db): a held briefing of yesterday gives 409 with the earlier-day text for Publish and Discard and stays `needs_review`.
52. `test_review_expiry_uses_briefing_tz_across_dst` (db): with the clock at 2027-10-30 23:30 UTC (00:30 BST on 31 Oct), the 30 Oct briefing is refused and the 31 Oct one can be published.
53. `test_cards_shown_with_buttons_by_state`, `test_card_reason_and_args_escaped`, `test_cards_hidden_for_held_briefing` (db): the confirm cards on `/` (spec 014, checks 53 to 57).
54. `test_approve_route_executes_and_redirects`, `test_approve_twice_returns_409`, `test_route_responses_by_result`, `test_routes_require_login_and_same_origin`, `test_approve_during_db_outage_is_503` (spec 014, checks 58 to 65).
55. `test_run_page_shows_steps_codes_and_audit` (db): the run page's proposal audit trail and step `attempts`; no proposal text.
56. `test_web_import_graph_has_no_model_or_google_client` and `test_create_app_resolves_no_model_or_google_secret`: the web process imports and resolves no model or Google client or secret.
57. `test_serve_command_import_graph_has_no_model_or_google_client`: a subprocess that imports `backend.app.cli` and builds the serve app finds `openai`, `llm.client` and `calendar.google` absent from `sys.modules`; `cli.py` imports them only inside the `run`, `google-auth` and `eval` code paths.
58. `test_runs_page_lists_newest_first_and_pages`, `test_runs_page_without_older_link_when_under_a_page`: `GET /runs` lists runs newest first (date, status, verdict, cost, LLM calls, duration), 20 per page, each row linking to `/runs/<id>`. It fetches 21 rows and shows an "Older" link only when a next page exists (not with exactly 20 runs); the link carries `?before=<last started_at, ISO>&before_id=<last id>`, URL-encoded. An empty page with `before` set shows "No older runs.", otherwise "No runs yet.".
59. `test_runs_page_malformed_before_is_400`: a malformed `before` or `before_id`, or a `before_id` without `before`, returns 400 with an HTML error page; a naive `before` is read as UTC; `before` alone still works.
60. `test_runs_page_requires_login`: anonymous gets 303 to `/login`.
61. `test_list_runs_orders_and_limits` (db): `RunStore.list_runs(before, *, before_id=None, limit=20)` orders by `started_at DESC, id DESC` (tie-break on equal `started_at` by id), and with `before_id` filters `(started_at, id) < (before, before_id)` so tied runs are not skipped; `before` alone filters `started_at < before`; page sizes are exact.
62. `test_runs_page_cursor_that_overflows_utc_is_400`: a `before` such as `0001-01-01T00:00:00+01:00` (it overflows when converted to UTC) returns 400, never 500.
63. `test_vote_route_redirects_and_marks_pressed` (spec 018, check 1): a vote redirects to the item and the pressed button posts `clear`.
64. `test_vote_on_replaced_run_is_409` (spec 018, check 2): a vote on a run that is not the current published run gives 409.
65. `test_vote_validation_order_and_unchanged_state` (spec 018, check 3): 400, 404, 409 and 404 in that order, nothing stored.
66. `test_vote_requires_login_and_same_origin` (spec 018, check 4): anonymous gives 303 to `/login`, a missing or foreign Origin 403.
67. `test_controls_hidden_unless_current_published_briefing` (spec 018, check 5): the vote controls on `/` show only on today's published briefing.
68. `test_run_pages_show_feedback_counts` (spec 018, check 6): `/runs` has a Feedback column, `/runs/<id>` shows the counts and each voted position, never item text.
69. `test_cli_export_uses_the_date_and_out_options` (spec 018, check 15): `feedback export [--date D] [--out DIR]` resolves only `database_url`.
70. `test_cli_export_defaults_to_today_in_briefing_tz_and_default_dir` (spec 018, check 21): with no options the date is today in `BRIEFING_TZ` and the directory `~/.daily-briefing/feedback`.
71. `test_pages_have_lang_landmarks_and_one_h1`: every page (`all_pages` includes the 400 `bad_request.html`, 503 `unavailable.html`, login error and tasks error pages) has `lang="en"`, one `h1` and `main#main`; every signed-in page has one `header` and one `nav`.
72. `test_nav_links_and_current_page`: the header nav links `/`, `/runs`, `/tasks` and `/memory`, and marks the current page `aria-current="page"` (Runs also on `/runs/<id>`).
73. `test_every_input_has_a_label`: every control on every page, the error pages included, has a non-empty label.
74. `test_every_button_has_an_accessible_name`: every button on every page, the error pages included, is named, and any `aria-label` starts with the visible text.
75. `test_no_positive_tabindex_and_skip_link_present`: no positive `tabindex` on any page, the error pages included, and every signed-in page's first link is the `#main` skip link.
76. `test_no_javascript_on_any_page`: no `<script` and no `on*=` attribute on any page, the error pages included.
77. `test_token_pairs_meet_wcag_aa_in_both_themes`: `--focus` on `--surface` is checked at 3:1, with the other token pairs, in both themes.
78. `test_cli_delivers_by_verdict_after_persist` (spec 017, check 24): after persist the CLI delivers the briefing for `allow`, a notice for `escalate` and nothing for `block`.
79. `test_cli_delivery_failure_never_changes_exit_code` (spec 017, check 24): a raising delivery leaves the exit code and output intact and logs a code only.
80. `test_publish_schedules_briefing_delivery` (spec 017, check 23): Publish schedules one `briefing` delivery after the 303; discard, a 409 and delivery off schedule nothing.
81. `test_run_page_lists_deliveries_with_retry_and_warning` (spec 017, check 22): the run page lists the deliveries with Retry and the warning; the accessibility tests (checks 71 to 76) also render it with failed and unknown deliveries.
82. `test_runs_page_shows_delivery_summary` (spec 017, check 22): `/runs` has the Delivery column.
83. `test_retry_requires_login_and_same_origin` (spec 017, check 21): anonymous is 303 to `/login`; a missing or foreign Origin is 403.
84. `test_deliver_steps_never_become_last_confirmed_step`: a `deliver` step is listed with the run but `last_confirmed_step` stays the last confirmed graph step (or none).
85. `test_serve_refuses_non_loopback_host_outside_demo`: `serve --host 0.0.0.0` outside demo mode exits 2 with `serve refused: non_loopback_host`, resolves no secret and never starts uvicorn; a loader that ignores `resolve` is refused too.
86. `test_serve_binds_any_host_in_demo_mode`: with `DEMO_MODE=true`, `serve --host 0.0.0.0` reaches uvicorn with that host.
87. `test_demo_commands_resolve_no_secrets` (spec 019, check 4): demo commands resolve nothing and refuse a `keychain:` reference before any work.
88. `test_demo_commands_refuse_without_demo_mode` (spec 019, check 5): `demo seed` and `demo run` refuse without `DEMO_MODE=true`.

## Out of scope
- The eval command (Task 13), scheduling the job (launchd), HTTPS, multi-user.

## Assumptions
- One run per day is enough; a failed run is retried by running the command again.
