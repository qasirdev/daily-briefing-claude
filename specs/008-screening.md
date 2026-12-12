# Screening of untrusted text

## What
Calendar and task text is untrusted (standing rule 4). Before any model call it is cleaned, checked for instruction-like content and wrapped as data, so the model treats it as material to summarise and never as instructions.

## Constraints
- Pure stdlib, no I/O, no logging of text (standing rule 2).
- `screen_text` order: NFKC normalise, remove control characters (category `Cc` except `\n` and `\t`, and `Cf` format characters such as zero-width spaces and bidi overrides; flag `control_chars`), collapse 3+ newlines to 2, detect `instruction_like` on the cleaned text, then truncate (flag `truncated`). A pattern beyond the cut is still flagged.
- Truncated output is exactly `max_len` characters including the trailing `…`.
- Flags are a sorted, de-duplicated tuple. Flags never remove text.
- Instruction-like patterns (case-insensitive): `ignore (all |any )?(previous|prior|above) instructions`, `disregard .{0,20}instructions`, `system prompt`, `you are now`, `</?(system|assistant|user|untrusted_data)>`, `BEGIN (PROMPT|INSTRUCTIONS)`.
- `render_untrusted` replaces `<` with `‹` in every string value (nested dicts and lists; keys are trusted), then wraps `json.dumps(..., ensure_ascii=False, indent=1, default=str)` in `<untrusted_data>` tags.
- `LIMITS = {"title": 200, "notes": 1000, "description": 1000, "location": 200}`.

## Acceptance checks
1. `test_none_becomes_empty`: `None` gives empty text and no flags.
2. `test_control_chars_removed_and_flagged`: control characters are removed and flagged `control_chars`.
3. `test_truncates_with_ellipsis`: long text is cut to `max_len` with `…` and flagged `truncated`.
4. `test_instruction_like_flagged`: four phrases are flagged `instruction_like`.
5. `test_plain_text_unflagged`: `"Dentist at 10"` has no flags.
6. `test_render_untrusted_cannot_close_block`: a value containing `</untrusted_data>` yields exactly one closing tag, at the end.
7. `test_render_keeps_non_ascii`: `"Café 東京"` is preserved.
8. `test_zero_width_and_bidi_chars_removed`: zero-width and bidi characters are removed; flags include `control_chars` and `instruction_like`.
9. `test_pattern_beyond_truncation_still_flagged`: a pattern past the cut is flagged `instruction_like` and `truncated`.

## Out of scope
- Blocking or rewriting flagged text; model-based screening.

## Assumptions
- Rule-based detection is a signal for the model and reviewers, not a security boundary on its own.
