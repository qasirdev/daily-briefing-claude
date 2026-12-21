# 0003. Keychain references and least-privilege secrets

Date: 2026-12-12

## Status
Accepted

## Context
Standing rule 12 ([specs/000-standing-rules.md](../../specs/000-standing-rules.md)) says no agent, whether
Claude Code while developing or the briefing agent at runtime, holds more access than the user who asked or
keeps it longer than the task. Real credentials never sit in plain text where an agent can read them, and tokens
stay in the tool layer and out of the model's context. The Phase 1 design
([secrets section](../superpowers/specs/2026-12-12-phase-1-thin-briefing-design.md)) turned this into a
configuration scheme. It lists no alternatives table for it.

## Decision
We will keep only references in `.env` and resolve them inside the app process, per command.
- A secret is written `keychain:<service>`. `KeychainResolver` runs `/usr/bin/security` with a list argv (no
  shell) and a 5 s timeout (`test_resolve_calls_security_with_list_argv`). Service names are validated first, and errors name the
  service, never the secret or stderr ([spec 002](../../specs/002-config.md)).
- Secret fields are `SecretStr`, and `repr(settings)` never shows them (`test_repr_hides_secrets`).
- `load_settings(resolve=...)` looks up only the secrets a command names (`test_resolve_subset_looks_up_only_requested_services`).
  The web process never resolves the OpenRouter or Google secrets.
- Delivery secrets follow the same rule: `delivery_secrets(settings)` returns `smtp_password` only when `email`
  is enabled and `slack_webhook_url` only when `slack` is enabled ([spec 017](../../specs/017-delivery.md);
  `test_delivery_secrets_resolved_only_for_enabled_channels`). With delivery off the secret sets are unchanged.
- Demo mode resolves nothing. Its commands load settings with the guard as the `resolve` function, so it sees raw
  values, and any `keychain:` reference refuses to start (`test_demo_commands_resolve_no_secrets`, [spec 019](../../specs/019-demo.md)).
- Agents never read `.env` or query the keychain; the human runs commands that resolve references
  ([AGENTS.md](../../AGENTS.md)).

Alternatives considered:
- **Plain secrets in `.env`.** Ruled out by rule 12: an agent could read them.
- **Resolving every secret in every process.** Rejected by the per-command `resolve=` sets, so the web process
  never holds the model or Google credentials.
- **Real secrets in the demo.** Rejected: demo mode refuses any real secret setting (spec 019).

## Consequences
- A leaked `.env` exposes only service names, and the web process never resolves the OpenRouter or Google secrets (`test_create_app_resolves_no_model_or_google_secret`).
- The keychain resolver is macOS only. CI and tests use a dict resolver, and a secret an unrequested command needs
  becomes `None` or, for `DATABASE_URL`, stays a raw reference that the command must not use (spec 002).
- Commands that resolve references (`run`, `serve`, `migrate`, live evals) are human-only, so an agent cannot run them.
- Each new secret needs a decision about which commands may resolve it, and a test.

## References
- Merged: PR #5 (settings with keychain references), PR #24 (approvals keep the web process off the model key),
  PR #34 (delivery secrets), PR #35 (demo guard).
- Specs: [002](../../specs/002-config.md), [017](../../specs/017-delivery.md), [019](../../specs/019-demo.md).
