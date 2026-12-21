# 0009. Delivery as owner-configured output, not an agent send

Date: 2026-12-19

## Status
Proposed

Acceptance depends on the owner's decision on draft PR #33, the amendment to standing rule 5. The
delivery code ships off by default until then.

## Context
Rule 5 says the agent proposes and the owner approves; any write or send goes through a confirm card. Phase 3
adds email and Slack delivery of the published briefing. Read literally, a send needs a card for each message. The
design reads it differently: the destination is fixed by the owner in settings and the content is the
already-validated briefing, so the model can never choose a recipient or add content
([Phase 3 design section 3](../superpowers/specs/2026-12-19-phase-3-polish-demo-design.md)).

## Decision
We will treat delivery to an owner-configured destination as output, not an agent send, and ship it off by default
([spec 017](../../specs/017-delivery.md)). Configuring a channel is the approval. The one-sentence amendment to rule 5
is in its own draft PR (#33), which only the owner merges. The code gate is `DELIVERY_CHANNELS`, empty by default, so nothing is sent until a channel is configured. Waiting
for #33 before configuring one is the owner's process commitment, not a code gate.
- Settings fix one address and one webhook. `DELIVERY_CHANNELS` is empty by default (`test_delivery_off_by_default`).
- Email is `text/plain` only. Every string from the briefing goes through `screening.screen_text`, then escaping.
  Slack text escapes `&`, `<` and `>`, and the payload sets `link_names: false`, `parse: "none"` and both unfurl flags to false
  (`test_slack_payload_disables_link_names_parse_and_unfurl`).
- A held briefing sends a content-free notice; a blocked one sends nothing. A failed delivery never changes the
  briefing, the run status or the verdict (`test_delivery_failure_leaves_briefing_and_verdict_unchanged`).
- One `deliveries` row per run, channel and kind, following the executor's pattern ([ADR 0005](0005-confirm-cards-idempotent-execute-and-undo.md)).
  Retries (10 s timeout, 2 retries) happen only before the server accepted the message. After handover a failure is `unknown`
  and is never resent automatically (`test_timeout_after_handover_is_unknown_not_retried`).
- Secrets are resolved only for enabled channels ([ADR 0003](0003-keychain-references-and-least-privilege.md)).

Alternatives considered (design section 4):
- **A transactional email API.** Rejected: another vendor and key, no gain for one recipient.
- **A Slack bot app with interactive buttons.** Rejected: it would let actions happen outside the app, and needs OAuth scopes.
- **A confirm card per message.** Not adopted; the design reads configuring the channel as the approval (design section 3).

## Consequences
- The briefing reaches the owner without opening the app, and the model has no way to choose a recipient.
- Until the owner decides on PR #33 this ADR stays Proposed. The code is off only while `DELIVERY_CHANNELS` stays empty.
- Delivery adds secrets and a send path, so it carries its own failure rows, Retry and warnings.
- An `unknown` row means a message may or may not have arrived. Retry warns that it can arrive twice.
- A sender that crashes after its claim leaves a `pending` row. That row is made `unknown` whatever its age and
  never resent (spec 017). A consequence of the spec 017 claim and re-lock rules (carry C2), recorded in the PR #34 review: a reconcile that runs between a live sender's committed claim and
  its re-lock can mark the row `unknown` and show a "may already have been delivered" warning that is false; the sender then
  finds the row no longer `pending` and sends nothing.
- A bare URL already in a cited source may still be auto-linked by a client; the guarantee is no disguised links, mentions or markup (design section 11.7).

## References
- Merged: PR #30 (Phase 3 design), PR #34 (owner-configured email and Slack delivery). Open: PR #33 (rule 5 amendment, owner only).
- Specs: [017](../../specs/017-delivery.md), [002](../../specs/002-config.md), [000 standing rules](../../specs/000-standing-rules.md) (rule 5).
