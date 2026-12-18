# screening

## Purpose
Cleans untrusted calendar and task text, flags instruction-like content and wraps it as data before any model call.
Spec: `specs/008-screening.md`.

## Owns
- `screen.py`: `Screened`, `screen_text`, `defang_angles`, `render_untrusted`, `LIMITS`, `JOINERS` (translate map that drops ZWNJ/ZWJ; for matching only). No tables, no endpoints.

## Contracts
- `screen_text(raw, *, max_len) -> Screened(text, flags)`; flags are a sorted tuple from `control_chars`, `instruction_like`, `truncated`. Text is never dropped because of a flag.
- `defang_angles(text) -> str` turns `<`, `＜` and `﹤` into `‹` (also used for `<user_preferences>`).
- `render_untrusted(data) -> str` wraps JSON in `<untrusted_data>` tags; `<`, fullwidth `＜` and small `﹤` anywhere in the dumped body (keys, sets, `str()` of objects) become `‹`.
- `LIMITS` holds per-field max lengths (title, notes, description, location).

## Never
- Log or trace any screened text (standing rule 2).
- Add I/O or third-party imports; keep it pure stdlib.
- Put untrusted text in a prompt without `render_untrusted`.

## Test command
`uv run pytest backend/app/features/screening`

## Learnings
