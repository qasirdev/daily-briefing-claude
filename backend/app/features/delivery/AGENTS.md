# delivery

## Purpose
Sends the published briefing (or a held briefing's content-free notice) to the one email address and/or Slack webhook the owner configured. Off by default. Spec: `specs/017-delivery.md`.

## Owns
- `render.py`: `render_email(view, kind)` (text/plain), `render_slack(view, kind)`, `escape_slack`, `SLACK_FLAGS`.
- `channels.py`: `Channel` protocol, `SmtpChannel`, `SlackChannel`, `DeliveryError(code, handed_over, retriable, retry_after)`, `channels_from_settings`, `delivery_secrets`; importing it raises the `httpx`/`httpcore` loggers to WARNING (the webhook URL is a secret).
- `store.py`: `claim`, `lock_pending`, `reconcile_orphans`, `reclaim_for_retry`, `for_run`, `summaries`, `DeliveryView` over table `deliveries` (migration `0007_deliveries`; model in `db.models`).
- `service.py`: `deliver_for_run`, `send_claimed`, `send_with_retries`, `DeliveryResult`, `DeliveryService` (`app.state.deliveries`).
- `routes.py`: `POST /deliveries/{id}/retry`. The deliveries table and Retry live in `web/templates/run.html`; the summary column in `runs.html`.

## Contracts
- One row per `(run_id, channel, kind)`; `pending -> sent | failed | unknown`. `sent`, `failed` and `unknown` rows are never sent again automatically; only the Retry route resends (`failed`/`unknown`, or a claimed `pending` row whose SKIP LOCKED lock succeeds; a held lock is 409).
- Carry C2: the claim (`attempts = 1`) is committed before the send; the sender re-locks with `FOR UPDATE SKIP LOCKED` and holds the lock for the whole send. A locked row is `in_flight`. An unlocked `pending` row with `attempts > 0` becomes `unknown` (`sender_lost`) and is not sent; `reconcile_orphans` settles all of them at app start and before CLI delivery, never on `/runs/<id>` (Retry's 303 lands there before its send locks the row). Render before the claim, so a render error claims nothing.
- At most 3 attempts, only before the handover and only for retriable errors (backoff 1 s, 2 s; Retry-After capped at 10 s). After the handover: `unknown`.
- `deliver_for_run` never raises; it delivers only the current run's briefing (`replaced` otherwise) and records one `deliver` step per channel with `code=delivery:<channel>:<status>`.
- `delivery_secrets(settings)` names only the enabled channels' secret fields (rule 12).

## Never
- Send a real email or Slack message from a test: use fake channels, a patched `smtplib.SMTP`/`SMTP_SSL` and `httpx.MockTransport`.
- Put message text, an address, server text or the webhook URL in an error code, a log, a step detail or a response (rules 2 and 12). Raise channel errors `from None`.
- Add an HTML part to the email, or drop the Slack payload flags or escaping.
- Let a delivery failure change the briefing, the run status, the verdict, the CLI exit code or the Publish redirect.
- Import `openai`, `llm.client` or `calendar.google` here: the web process loads this feature.

## Test command
`uv run pytest backend/app/features/delivery` (db tests need `TEST_DATABASE_URL`)

## Learnings
- None yet.
