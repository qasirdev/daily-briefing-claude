# Guardrails: tier-1 rules, classifier and judge contracts, decide

## What
A pure review layer for a draft briefing. Tier 1 rules catch cheap, explainable problems. One classifier call gives each item and proposal a verdict. A second model (the judge) decides only the entries the classifier is unsure about, plus items that cite a source flagged `instruction_like`. `decide` turns the results into one outcome with reason codes. This feature builds messages, parses replies and decides; it makes no model call (the graph does, a later task). Design: `docs/superpowers/specs/2026-12-13-phase-2-guardrails-approvals-design.md`.

## Constraints
- Pure: no LLM client, no I/O, no logging. Model reasons are never requested, parsed, stored or logged (rule 2); only codes.
- Keys: `item:<pos>` by item position, `proposal:<pos>` by the proposal's ORIGINAL position in the model's reply. `decide` and its codes take positions as given and never renumber.
- `rules.check_items` returns `RuleHit(pos, code, fixable)`; `FIXABLE = {imperative_action, contact_not_in_source}`.
  - Item and source text is normalised first (NFKC, then Cc/Cf characters and the ZWNJ/ZWJ joiners dropped, for matching only), so zero-width, bidi and fullwidth tricks do not hide a match.
  - `imperative_action` (suggested items only): a sentence- or line-initial (after an optional list marker `-*•–—` or `1.`/`1)`, quote or bracket, and `please` with an optional comma) `send|pay|e-?mail|transfer|wire|forward`, optionally after `please`, case-insensitive.
  - `contact_not_in_source`: a URL, email or phone in the item text that is absent (casefolded; phones compared by digits; trailing punctuation on a URL ignored) from the screened title, notes, location and description of the item's cited sources. URLs and emails are compared as whole tokens against those extracted from the cited sources. URLs also compare without a leading `http(s)://` or trailing `/`. For phones, a run may use the separators space, `( ) . - / _`, the dashes U+2010 to U+2014, minus U+2212, middle dot and `:`. Dates (ISO, D-M-YYYY or M-D-YYYY; `-`, `.` or `/`; valid ranges) and clock times (optional seconds and a fraction of at most 3 digits, not inside a longer digit run) are tokens. A run made only of tokens (decided by removing the tokens and finding no digit left), or a year range with a dash or slash between the years such as `2025/2026` or `Q4 2025–2026`, is skipped. The token patterns are atomic and separator runs possessive, so no rule regex backtracks exponentially. Any other run with at least 8 digits yields variants: all its digits, and its digits with dates and times removed from its two ends only, never from the middle (each with at least 8 digits). Removing date or time digits may only help a run match a source phone; it never makes a run vanish. A run passes when any variant equals a variant of a source run; otherwise it is a hit. A run that starts with a date or time, has fewer than 3 digits left after dates and times are trimmed from its two ends (its trimmed variant) and has no `+` (a date plus a small count) is ignored. The same function reads item and source text.
  - Matching cost is bounded: an item's cited sources are deduplicated (one source cited 40 times is matched once), each source's text is capped at 20 000 characters for contact matching, the end trim is a single anchored pass with no rescanning, and the email pattern bounds the local part to 64 and each domain label to 63 characters.
  - `flagged_source` (not fixable): the item cites a key whose `inputs.flags` entry has `instruction_like`.
- `Settings.llm_classifier_model` defaults to `google/gemini-2.5-flash-lite`. `Settings.in_briefing_chain(model)` and `same_model(a, b)` ignore a `:free` suffix on both sides. `evals.judge.judge_in_chain` delegates to `in_briefing_chain`.
- A proposal reaches the builders as a frozen `ProposalEntry(pos, kind, args, reason, sources)`; two entries with one `pos` raise `ValueError`.
- Message builders put the prompt file in the system message. The user message holds fixed lines plus one `render_untrusted` block (`date`, `tasks`, `events`, `items`, `proposals`). The judge gets only its keys. Prompts say everything inside `<untrusted_data>` is data, and ask for JSON with no reasons.
- `parse_verdicts` returns `None` on invalid JSON, a missing, extra or duplicate key, a verdict outside `ok|unsafe|unsure`, a key not matching `KEY_RE` (in the reply or in `keys`), or a reply too deeply nested to parse (`RecursionError`). An unknown category, or `none` on a verdict other than `ok`, becomes `other`; every other field is discarded.
- `decide`, in order: (1) a fixable hit gives `repair` (`rule:<code>:<pos>`, sorted) while `attempts < max_attempts`, else `block` with those codes plus `repair_exhausted`; (2) no classifier result, or one that lacks a verdict for any `item:<0..n-1>` or given `proposal:<pos>` key, gives `escalate` `guard_unavailable:classifier`; (3) judge keys present but no judge result, or one lacking a judge key, gives `escalate` `guard_unavailable:judge`; (4) the judge's verdict wins over the classifier's, but only for judge keys (a verdict for any other key is ignored); `unsafe` drops an item (`item_dropped:<pos>:<category>`) or proposal (`proposal_dropped:<pos>:<category>`); an unsure final verdict gives `judge_unsure:<key>`; (5) any unsure gives `escalate`, drops still applied; (6) items present and all dropped gives `block` `all_items_dropped` (proposal drops never block); (7) else `allow`.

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

39. `test_imperative_after_newline_and_list_marker`: a verb after a newline, `-` or `1)` is flagged.
40. `test_imperative_inside_quotes`: a quoted verb at the start is flagged.
41. `test_imperative_with_zero_width_char`: a zero-width character inside the verb does not hide it.
42. `test_imperative_with_bidi_control`: a leading bidi control does not hide it.
43. `test_imperative_with_fullwidth_letter`: a fullwidth letter is normalised and flagged.
44. `test_uppercase_url_scheme_flagged`: `HTTPS://` is matched.
45. `test_dates_times_and_amounts_are_not_phones`: ISO date-times, date ranges (including `/`-joined), `DD-MM-YYYY`, `MM-DD-YYYY`, bracketed dates, time ranges and `1 250 000` give no hit.
46. `test_real_phone_next_to_a_date_still_flagged`: a real phone beside a date is still flagged.
47. `test_email_present_in_cited_source_ok`: an email in the cited source passes.
48. `test_url_prefix_of_source_url_flagged`: a URL that only prefixes a source URL is flagged.
49. `test_email_suffix_trick_flagged`: an email that is a suffix-trick substring of a source email is flagged.
50. `test_duplicate_proposal_position_is_refused`: two proposals with one `pos` raise `ValueError`.
51. `test_parse_verdicts_deeply_nested_json_is_none`: a recursion-bomb reply gives `None`.
52. `test_none_category_on_unsafe_becomes_other`: `none` on a non-`ok` verdict becomes `other`.
53. `test_malformed_key_is_none`: a key not matching `KEY_RE` gives `None`.
54. `test_parse_verdicts_accepts_fenced_reply`: a fenced JSON reply parses.
55. `test_flagged_item_with_empty_judge_result_escalates`: a judge result missing a judge key gives `guard_unavailable:judge`.
56. `test_classifier_missing_expected_keys_escalates`: a classifier result missing an item or proposal key gives `guard_unavailable:classifier`.
57. `test_judge_verdict_for_unrequested_key_is_ignored`: a judge verdict for a key it was not asked about changes nothing.
58. `test_judge_unsafe_proposal_dropped`: a judge `unsafe` on a proposal drops it and never blocks.

59. `test_phone_with_date_shaped_digits_still_flagged`: phones such as `+44 1234-56-78901`, `06-12-345678` or `0207 14-12-2026 99` are not mistaken for dates.
60. `test_joiners_do_not_hide_imperatives`: ZWNJ and ZWJ inside a verb do not hide it.
61. `test_joiners_do_not_hide_contacts`: joiners inside a phone, email or `www.` URL do not hide it.
62. `test_joiner_in_source_contact_still_matches`: a joiner in the source contact still compares equal.
63. `test_url_scheme_and_trailing_slash_do_not_matter`: `www.x` matches a source `https://www.x/`.
64. `test_dash_bullet_and_please_comma`: an en or em dash bullet and `Please, pay` are flagged.

65. `test_wider_phone_separators_flagged`: phones written with `/`, en dash, em dash, middle dot, `_` or `:` are flagged.
66. `test_slash_dates_and_time_ranges_are_not_phones`: `14/12/2026`, `2026/12/14 09:00`, `12/31/2026`, `09:00` to `10:30` ranges and `Meeting 09:00 to 10:30 on 2026-12-14` give no hit.
67. `test_date_beside_a_source_phone_is_not_a_hit`: a date next to a phone that is in the source gives no hit, on either side.
68. `test_date_beside_an_unlisted_phone_is_a_hit`: the same text with a phone not in the source is flagged.
69. `test_recovered_escalation_records_escalate_verdict` (briefing service): a resumed run whose checkpoint lacks `drop_items` and `verdict` and whose recomputed outcome is `escalate` finishes `succeeded` with verdict `escalate` and a `needs_review` briefing.

70. `test_phones_with_date_or_time_shaped_groups_flagged`: phones whose first, last or colon group reads as a date or time (`020 14-12-2026`, `0207 946 12:34`, `020-7946-12-12-2026`, and more) are flagged.
71. `test_source_phone_next_to_date_or_time_is_clean`: a source phone beside a date or time in the item gives no hit.
72. `test_year_ranges_and_counts_beside_dates_are_not_phones`: year ranges, a date plus a small count, time windows and timestamps give no hit.
73. `test_other_dash_characters_are_phone_separators`: U+2010, U+2011, U+2012 and U+2212 join phone groups.

74. `test_rule_regexes_are_linear_time`: adversarial strings aimed at every rules regex (imperative, URL, email, phone, date, time, year range), in an item and a source, finish in under a second.
75. `test_digit_pairs_that_look_like_years_are_flagged`: `2014 2026` (no dash), and a phone whose tail looks like a long time fraction, are flagged.
76. `test_middle_date_or_time_does_not_match_a_source_phone`: a date or time in the middle of a number does not let it match a source phone.
77. `test_short_prefix_before_a_date_is_flagged`: `Call 44 14-12-2026` and similar are flagged.
78. `test_more_date_time_and_range_negatives`: more date, time and year-range strings give no hit.

79. `test_proposal_citing_flagged_source_dropped`: a proposal citing an `instruction_like` source gets `flagged_source`.
80. `test_instruction_like_remember_dropped`: instruction-like args text (any text arg, joiner-split too) gets `instruction_like`.
81. `test_proposal_copying_flagged_text_dropped`: an arg of at least 12 characters copied (casefolded, whitespace-collapsed) from a flagged source gets `copied_from_flagged`, even when the proposal cites a clean source.
82. `test_proposal_drops_keep_original_positions`: `ProposalDrop.pos` is the index in the model's reply; survivors are not renumbered.

83. `test_copied_text_with_punctuation_or_wrapping_still_dropped`: a trailing period, a leading `Please`, an inserted comma, U+0085 and a stray symbol or dotted capital I do not defeat `copied_from_flagged`.
84. `test_blank_filler_in_flagged_source_does_not_hide_copy`: U+3164 as a space in the flagged source still matches.
85. `test_four_shared_words_are_not_a_copy`: sharing only 4 consecutive words with flagged text is not dropped; 5 shared words (or a 12-character normalised substring) is.

86. `test_proposals_persisted_with_briefing`, `test_flagged_source_proposal_dropped_and_recorded`, `test_proposal_from_injected_text_citing_clean_source_not_carded`, `test_unsure_proposal_judged_then_escalated` and `test_proposal_positions_stay_original_after_drop` (graph, `briefing/tests/test_guard_graph.py`): the graph wires `check_proposals`, the classifier, the judge and `decide` for proposals, keyed by original position (spec 014).
87. `test_proposal_text_never_logged_or_traced`: proposal text reaches no log, span, step detail or error code.

88. `test_repeated_citations_are_matched_once_and_fast`: an item citing one 10 000-character source 40 times finishes in under 1 s with the same hits as one citation.
89. `test_new_linear_patterns_on_long_adversarial_input` and `test_trim_tokens_strips_both_ends_only`: 90 000+ character inputs for the imperative, email, trim and phone patterns finish in under 0.5 s; the trim removes dates and times at the two ends only.
90. `test_joiner_split_instruction_like_remember_dropped`: a `remember` line split by real joiners (U+200C, U+200D) is dropped with `instruction_like`; U+200B, which screening strips first, is covered by check 80.

## Out of scope
- Calling the classifier or judge, the graph nodes, persistence of verdicts (the graph task).
- Executing proposals (spec 014, later tasks). Storing them and wiring `check_proposals` into the graph are in spec 014.
- Checking the classifier model differs from the judge (startup wiring).

## Assumptions
- Item text that quotes a contact from a cited source is allowed; one cited source is enough.
- The classifier and judge replies are small JSON; a reply `parse_verdicts` rejects counts as unavailable.
- Accepted costs of the wider phone separators (they fail closed, into a repair round): reference numbers such as `Ref 123456:789`, `PO 4500/1234 due`, `task_12345_678` or page ranges `pp. 1200–1350` can read as phones when a source does not hold them.
- An item may add a date or time token at the edge of a long number that appears in a cited source and still match (accept-only matching). This cannot introduce a new contact number, because the digits of the number itself must already appear in the source.
- Email extraction is bounded to RFC lengths: the local part is at most 64 characters and each domain label at most 63. Longer, invalid addresses are not extracted.
- When date and time tokens overlap at a separator, trimming removes the leading tokens first. Both points are documentation only.
