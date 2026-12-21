# Config: settings and keychain references

## What
A typed `Settings` model for the daily-briefing app (database, OpenRouter model chain, Google
Calendar, schedule, access token, session secret) and a resolver that turns `keychain:<service>`
references into real secrets inside the app process. It is for me, the single user: secrets
never sit in plain text in `.env`, in the repo or in Claude's context.

## Constraints
- Real secrets only as `keychain:<service>` references, resolved in the app process via
  `/usr/bin/security` with a list argv (no shell) and a 5 s timeout. Standing rule 12.
- Service names must match `^[A-Za-z0-9._-]{1,128}$` and not start with `-`; anything else is a
  `ValueError` and no subprocess runs.
- Errors name the service only: never the secret, never the subprocess stderr.
- Secret fields are `SecretStr`; `repr(settings)` never shows a secret.
- `LLM_OPENROUTER_MODELS` is comma-separated, at most 3 entries; empty falls back to
  `LLM_PRIMARY_MODEL`.
- `load_settings(resolver=None, resolve=None, **overrides)`: with `resolve` (field names, or a function of the
  built settings) only those `keychain:` references are looked up (least privilege, rule 12). An
  unrequested reference on an optional field becomes `None`; on a non-nullable field (`DATABASE_URL`)
  the raw reference string stays and the command must not use it. An unknown field name is a
  `ValueError`. `load_database_url` resolves only `DATABASE_URL` (migrations).
- Tests never touch the real keychain or a developer's `.env`.
- Per-run limits (spec 009): `RUN_MAX_LLM_CALLS` (default 10, ≥ 1), `RUN_MAX_COST_USD` (default
  `0.05`, > 0), `RUN_TIMEOUT_S` (default 300, > 0); `LLM_MAX_OUTPUT_TOKENS` (default 1500, ≥ 1)
  caps each model reply.
- Delivery (spec 017): `DELIVERY_CHANNELS` (comma list of `email`, `slack`, trimmed and
  de-duplicated; default empty, so delivery is off), `SMTP_HOST`, `SMTP_PORT` (`465` default or
  `587`), `SMTP_USERNAME`, `SMTP_PASSWORD` (secret), `DELIVERY_EMAIL_FROM` and `DELIVERY_EMAIL_TO`
  (exactly one address each), `SLACK_WEBHOOK_URL` (secret; a plain value must start with
  `https://hooks.slack.com/`). An empty value for any of these six strings is unset (`None`), so an uncommented `.env.example` block with empty values loads and does not count as configured. Only enabled channels must be complete. Settings errors hide input
  values (`model_config` sets `hide_input_in_errors=True` for every field, so a mistyped
  webhook URL or password never appears in a validation error or a log). `.env.example` lists them commented out, with the secrets only
  as `keychain:daily-briefing-smtp` and `keychain:daily-briefing-slack-webhook`.
- Demo (spec 019): `DEMO_MODE` (default `false`). With it set, `memory_path()` returns the constant
  `DEMO_MEMORY_DIR` (`/var/lib/briefing-demo/memory`) and ignores `MEMORY_DIR`; the demo database
  name `briefing_demo` is a code constant in `demo.guard`, never a setting. Demo commands pass the
  guard as the `resolve` function, so it inspects the raw values and nothing is resolved.

## Acceptance checks
1. `test_resolve_calls_security_with_list_argv`: `KeychainResolver` runs
   `["/usr/bin/security", "find-generic-password", "-s", <service>, "-w"]` with `timeout=5.0` and
   returns the stripped stdout.
2. `test_missing_item_raises_without_output`: a non-zero exit (44) raises `SecretNotFoundError`
   whose message has the service and not stderr text.
3. `test_rejects_service_names_that_look_like_options`: `"-a"`, `"x y"` and `""` raise
   `ValueError` and never call `subprocess.run`.
4. `test_timeout_maps_to_secret_not_found`: a subprocess timeout raises `SecretNotFoundError`.
5. `test_defaults`: `briefing_at` is 09:00, `briefing_tz` is `Europe/London`, the chain is
   `["openai/gpt-oss-120b", "openai/gpt-4o-mini"]`.
6. `test_models_csv_parsed_and_capped`: four models raise `ValidationError`.
7. `test_empty_models_uses_primary`: an empty list gives `[llm_primary_model]`.
8. `test_keychain_refs_resolved`: `OPENROUTER_API_KEY=keychain:k1` resolves through the resolver.
9. `test_plain_values_untouched`: values that are not references pass through unchanged.
10. `test_repr_hides_secrets`: a secret value does not appear in `repr(settings)`.
11. `test_empty_secret_is_not_found`: empty or whitespace-only output raises `SecretNotFoundError`.
12. `test_missing_ref_names_the_field`: an unresolvable reference raises an error naming the
    setting field and the service, never a secret.
13. `test_plain_str_field_resolved_via_ref`: a plain `str` field such as `DATABASE_URL` also
    resolves a reference.
14. `test_allowed_hosts_csv_parsed`: `ALLOWED_HOSTS` is split on commas and trimmed; the default is
    `127.0.0.1` and `localhost`.
15. `test_resolve_subset_looks_up_only_requested_services`: with `resolve=["google_client_secret"]` the
    resolver sees only that service and the other secret fields are `None`.
16. `test_resolve_none_resolves_everything`: without `resolve` every reference is resolved.
17. `test_unknown_resolve_name_is_refused`: an unknown name raises `ValueError` naming it.
18. `test_resolve_may_depend_on_the_built_settings`: a function `resolve` sees the unresolved settings.
19. `test_load_database_url_resolves_only_the_database`: only the database service is looked up.
20. `test_run_limit_defaults`: `run_max_llm_calls == 10`, `run_max_cost_usd == Decimal("0.05")`,
    `run_timeout_s == 300.0`, `llm_max_output_tokens == 1500`.
21. `test_classifier_default_and_model_checks`: `LLM_CLASSIFIER_MODEL` defaults to
    `google/gemini-2.5-flash-lite`; `in_briefing_chain` and `same_model` ignore a `:free` suffix on
    both sides.
22. `test_default_memory_dir_outside_repo`: `memory_dir` defaults to `~/.daily-briefing/memory`; `memory_path()` expands `~` and lies outside the repo (spec 015).
23. `test_delivery_off_by_default`: no channels, port 465, no delivery secrets; the channel list is
    parsed, trimmed and de-duplicated; an unknown channel or port is a `ValidationError`.
24. `test_delivery_email_requires_single_recipient`: a comma, semicolon, whitespace, newline, a
    missing or second `@` is rejected without echoing the value; an enabled channel names its
    missing settings; a non-Slack webhook is rejected; settings load with delivery off.
25. `test_delivery_secrets_are_keychain_refs_in_example`: `.env.example` has the delivery settings,
    `DELIVERY_CHANNELS` empty, and the two secrets only as `keychain:` references.
26. `test_empty_delivery_values_count_as_unset`: the `.env.example` delivery block, uncommented into a
    `tmp_path` env file, loads with every empty value `None` and no delivery secret; with every delivery
    string empty in the environment, enabled channels still name their missing settings.

## Out of scope
- Writing to the keychain (the human does that), token refresh, startup checks that require
  `APP_ACCESS_TOKEN` and `SESSION_SECRET` (the app task), the judge-not-in-chain check (eval runner).

## Assumptions
- macOS only for the keychain resolver; CI and tests use `DictResolver`.
- Retries are not needed for the local keychain call; the single timeout bounds it.
