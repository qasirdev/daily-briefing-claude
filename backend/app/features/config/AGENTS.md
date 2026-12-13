# config

## Purpose
Typed app settings and `keychain:<service>` secret resolution for the daily-briefing app.
Spec: `specs/002-config.md`.

## Owns
- `settings.py`: `Settings`, `load_settings`. `keychain.py`: resolvers and `is_ref`.
- No tables, no endpoints.

## Contracts
- `load_settings(resolver=None, resolve=None, **overrides) -> Settings`: builds settings, then resolves
  `str`/`SecretStr` values that start with `keychain:`; with `resolve` (names, or a function of the
  settings) only those, others become `None` (optional) or stay raw (non-nullable: never use them);
  unknown names raise `ValueError`. Each CLI command passes the least set it needs.
- `Settings.models_chain() -> list[str]`: the OpenRouter models, or `[llm_primary_model]`.
- `SecretResolver.resolve(service) -> str`; `DictResolver` for tests; `SecretNotFoundError`.

## Never
- Run `security find-generic-password` or call `load_settings()` without a fake resolver in
  tests or agent sessions; never read `.env`.
- Use a shell, or pass a service name that fails the pattern, to `subprocess.run`.
- Put secrets, subprocess stderr or env values in exceptions, logs or span attributes.
- Store secrets as plain `str`; use `SecretStr`.
- Build `Settings` in tests without `_env_file=None`.

## Test command
`uv run pytest backend/app/features/config`

## Learnings
