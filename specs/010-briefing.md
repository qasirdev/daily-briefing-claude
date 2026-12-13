# Briefing contract, prompt and validation

## What
Defines what the model must return (a short list of cited, labelled items), the versioned prompt that asks for it, and the checks that catch bad replies before they are saved. The briefing agent (next task) uses all three.

## Constraints
- Pydantic v2 models with `extra="forbid"`: `Source(kind task|event, id 1-256)`, `BriefingItem(text 1-500, label observed|suggested, sources min 1, priority 1-3)`, `Briefing(date, items max 15)`. `BRIEFING_JSON_SCHEMA = Briefing.model_json_schema()`.
- Input models: `TaskInput`, `EventInput`, `BriefingInputs(date, tz, tasks, events, flags)`; flags are keyed `task:<id>` / `event:<id>`.
- `parse_reply(text)` strips surrounding whitespace and one optional ```json or ``` fence. It returns a `Briefing`, or `invalid_json`, or `schema:<dotted loc of first error>`. Problem strings never contain reply text.
- `validate_briefing(b, inputs)` returns problems: `wrong_date`, `unknown_source:<kind>:<id>`, `duplicate_item:<pos>` (same text, case-insensitive), `time_mismatch:<pos>`. Positions are 0-based item indexes.
- `time_mismatch`: only for `observed` items citing exactly one source that is a timed (not all-day) event. Times matching `\b([01]?\d|2[0-3]):([0-5]\d)\b` are normalised to `HH:MM` and must equal the event's start or end converted to `inputs.tz`.
- `prompts/briefing_v1.md` is the system prompt, read once relative to the module and cached. `PROMPT_VERSION = "briefing_v1"`. The prompt asks for at most 10 items; the schema hard limit is 15.
- `build_messages(inputs)` returns `(system, user)`; date, timezone and rules come before the `render_untrusted(inputs)` block. `build_repair_messages` repeats the original user content, lists problem codes one per line, and puts the previous reply in its own `render_untrusted` block.
- Never log task or event text (standing rule 2).

## Acceptance checks
1. `test_item_needs_a_source`: an item with no sources is rejected.
2. `test_label_values`: only `observed` and `suggested` are accepted.
3. `test_max_items`: 15 items pass, 16 fail.
4. `test_parse_fenced_json`: a fenced reply parses.
5. `test_parse_garbage_is_invalid_json`: garbage gives `invalid_json`.
6. `test_unknown_source_flagged`: a cited id not in the inputs gives `unknown_source:<kind>:<id>`.
7. `test_wrong_date_flagged`: a different date gives `wrong_date`.
8. `test_duplicate_flagged`: same text ignoring case gives `duplicate_item:<pos>`.
9. `test_time_mismatch_flagged`: event 09:30-10:00 London, observed "Standup at 11:00" gives `time_mismatch:0`.
10. `test_matching_time_ok`: a time equal to start or end gives no problem.
11. `test_suggested_items_skip_time_check`: suggested items are not time-checked.
12. `test_valid_briefing_has_no_problems`: a good briefing returns `[]`.
13. `test_empty_items_valid`: zero items is valid.
14. `test_time_without_leading_zero_normalised`: "Standup at 9:30" with a 09:30 event gives no problem.
15. `test_all_day_event_skips_time_check`: all-day events are not time-checked.
16. `test_parse_reply_problem_has_no_reply_text`: problem strings never contain reply text.
17. `test_user_message_wraps_inputs_in_untrusted_block`: inputs sit inside one `<untrusted_data>` block, after the date and timezone.
18. `test_injection_text_stays_inside_block`: an event description with `</untrusted_data>` still gives exactly one closing tag.
19. `test_repair_lists_problems`: the repair message lists each problem and the previous reply inside its own block.

## Out of scope
- Calling the model, retries and persistence (the agent task); scoring (evals).

## Assumptions
- `inputs.tz` is a valid IANA name. Times are compared by clock value only, not by date.
