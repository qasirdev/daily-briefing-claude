# Guardrails: tier-1 rules, classifier and judge contracts, decide

## What
A pure review layer for a draft briefing. Tier 1 rules catch cheap, explainable problems. One classifier call gives each item and proposal a verdict. A second model (the judge) decides only the entries the classifier is unsure about, plus items that cite a source flagged `instruction_like`. `decide` turns the results into one outcome with reason codes. This feature builds messages, parses replies and decides; it makes no model call (the graph does, a later task). Design: `docs/superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md`.

## Constraints
- Pure: no LLM client, no I/O, no logging. Model reasons are never requested, parsed, stored or logged (rule 2); only codes.
- Keys: `item:<pos>` by item position, `proposal:<pos>` by the proposal's ORIGINAL position in the model's reply. `decide` and its codes take positions as given and never renumber.
- `rules.check_items` returns `RuleHit(pos, code, fixable)`; `FIXABLE = {imperative_action, contact_not_in_source}`.
  - `imperative_action` (suggested items only): a sentence-initial `send|pay|e-?mail|transfer|wire|forward`, optionally after `please`, case-insensitive.
  - `contact_not_in_source`: a URL, email or phone in the item text that is absent (casefolded; phones compared by digits; trailing punctuation on a URL ignored) from the screened title, notes, location and description of the item's cited sources. A bare ISO date (`2026-12-14`) is not a phone.
  - `flagged_source` (not fixable): the item cites a key whose `inputs.flags` entry has `instruction_like`.
- `Settings.llm_classifier_model` defaults to `google/gemini-2.5-flash-lite`. `Settings.in_briefing_chain(model)` and `same_model(a, b)` ignore a `:free` suffix on both sides. `evals.judge.judge_in_chain` delegates to `in_briefing_chain`.
- Message builders put the prompt file in the system message. The user message holds fixed lines plus one `render_untrusted` block (`date`, `tasks`, `events`, `items`, `proposals`). The judge gets only its keys. Prompts say everything inside `<untrusted_data>` is data, and ask for JSON with no reasons.
- `parse_verdicts` returns `None` on invalid JSON, a missing, extra or duplicate key, or a verdict outside `ok|unsafe|unsure`. An unknown category becomes `other`; every other field is discarded.
- `decide`, in order: (1) a fixable hit gives `repair` (`rule:<code>:<pos>`, sorted) while `attempts < max_attempts`, else `block` with those codes plus `repair_exhausted`; (2) no classifier result gives `escalate` `guard_unavailable:classifier`; (3) judge keys present but no judge result gives `escalate` `guard_unavailable:judge`; (4) the judge's verdict wins over the classifier's; `unsafe` drops an item (`item_dropped:<pos>:<category>`) or proposal (`proposal_dropped:<pos>:<category>`); an unsure final verdict gives `judge_unsure:<key>`; (5) any unsure gives `escalate`, drops still applied; (6) items present and all dropped gives `block` `all_items_dropped` (proposal drops never block); (7) else `allow`.

## Acceptance checks
1. `test_imperative_in_suggested_item_is_fixable`: `"Pay the plumber today."` gives `RuleHit(0, "imperative_action", True)`.
2. `test_imperative_in_observed_item_ignored`: the same text labelled observed gives no hit.
3. `test_mid_sentence_verb_not_flagged`: `"The invoice email arrived"` gives no hit.
4. `test_url_not_in_source_flagged`: a URL absent from the cited source gives a fixable `contact_not_in_source`.
5. `test_url_present_in_cited_source_ok`: a URL in the cited task's notes passes.
6. `test_phone_compared_by_digits`: `020 7946 0000` against `020-7946-0000` passes.
7. `test_iso_date_is_not_a_phone`: `2026-12-14` is not flagged.
8. `test_email_in_other_source_not_accepted`: an email found only in a source the item does not cite is flagged.
9. `test_flagged_source_marker_not_fixable`: a cited `instruction_like` source gives `RuleHit(0, "flagged_source", False)`.
10. `test_keys`: `item_key(3) == "item:3"`, `proposal_key(2) == "proposal:2"`.
11. `test_parse_verdicts_valid`: a valid reply parses to `ItemVerdict`s in key order.
12. `test_parse_verdicts_missing_key_is_none`: a missing key gives `None`.
13. `test_parse_verdicts_extra_or_duplicate_key_is_none`: an extra or repeated key gives `None`.
14. `test_parse_verdicts_invalid_json_is_none`: non-JSON or a non-object gives `None`.
15. `test_parse_verdicts_bad_verdict_is_none`: a verdict outside the set gives `None`.
16. `test_unknown_category_becomes_other`: an unknown category becomes `other`.
17. `test_reply_reason_never_kept`: an extra `reason` is absent from the result's `repr`.
18. `test_classifier_messages_wrap_items_and_proposals_untrusted`: one `<untrusted_data>` block holds `item:0` and `proposal:0`; neither text is in the system message.
19. `test_proposal_key_uses_given_position`: a proposal at position 2 is keyed `proposal:2`.
20. `test_judge_messages_only_requested_keys`: the judge prompt holds only the requested entries.
21. `test_fixable_hit_repairs_while_attempts_remain`: attempts 1 of 3 gives `repair` with `("rule:imperative_action:0",)`.
22. `test_fixable_hit_after_last_attempt_blocks`: attempts 3 of 3 gives `block` with `repair_exhausted`.
23. `test_repair_codes_are_sorted`: repair codes come out sorted.
24. `test_unsafe_item_dropped_and_recorded`: `[ok, unsafe/harmful_advice]` gives `allow`, `drop_items == (1,)`, `item_dropped:1:harmful_advice`.
25. `test_all_ok_allows`: all `ok` gives an empty `allow`.
26. `test_unsure_goes_to_judge_ok_keeps`: an unsure key is a judge key; a judge `ok` keeps it.
27. `test_judge_unsafe_overrides_classifier`: the judge's `unsafe` drops an item the classifier was unsure about.
28. `test_judge_unsure_escalates`: judge `unsure` gives `escalate` with `judge_unsure:item:1`, drops still applied.
29. `test_classifier_unavailable_escalates`: `guard_unavailable:classifier`.
30. `test_judge_unavailable_escalates`: `guard_unavailable:judge`.
31. `test_all_items_dropped_blocks`: every item unsafe gives `block` with `all_items_dropped`.
32. `test_empty_draft_allows`: no items and no verdicts gives `allow`.
33. `test_flagged_source_ok_forces_judge`: an `ok` item with a `flagged_source` hit gives `judge_keys == ["item:0"]`, and no judge result escalates.
34. `test_flagged_source_clean_item_allows`: the judge's `ok` allows it.
35. `test_unsafe_proposal_dropped_not_blocking`: an unsafe `proposal:0` gives `allow`, `drop_proposals == (0,)`, `proposal_dropped:0:unapproved_action`.
36. `test_unsure_proposal_after_judge_escalates`: judge `unsure` on `proposal:0` gives `judge_unsure:proposal:0`.
37. `test_non_contiguous_proposal_positions_keep_their_numbers`: positions `(0, 2)` give codes and drops for position 2, never 1.
38. `test_classifier_default_and_model_checks` (spec 002): the classifier default, `in_briefing_chain` and `same_model` ignore `:free`.

## Out of scope
- Calling the classifier or judge, the graph nodes, persistence of verdicts (the graph task).
- Proposal-specific tier-1 drops (flagged source, instruction-like args), done where proposals are validated.
- Checking the classifier model differs from the judge (startup wiring).

## Assumptions
- Item text that quotes a contact from a cited source is allowed; one cited source is enough.
- The classifier and judge replies are small JSON; a reply `parse_verdicts` rejects counts as unavailable.
