# briefing

## Purpose
Defines the briefing output contract, the versioned model prompt and the validation of replies before they are saved.
Spec: `specs/010-briefing.md`.

## Owns
- `schema.py`: `Source`, `BriefingItem`, `Briefing`, input models, `BRIEFING_JSON_SCHEMA`.
- `validate.py`: `parse_reply`, `validate_briefing`.
- `prompt.py` and `prompts/briefing_v1.md`: `PROMPT_VERSION`, `build_messages`, `build_repair_messages`. No tables, no endpoints.

## Contracts
- `parse_reply(text) -> Briefing | str`; the string is `invalid_json` or `schema:<loc>` and never contains reply text or model-chosen strings (unknown loc parts become `?`).
- `validate_briefing(b, inputs) -> list[str]` with `wrong_date`, `unknown_source:<kind>:<pos>`, `duplicate_item:<pos>`, `time_mismatch:<pos>` (0-based).
- `build_messages(inputs) -> (system, user)`; inputs only ever appear inside `render_untrusted`.
- Models use `extra="forbid"`. Schema max 15 items; the prompt asks for at most 10.

## Never
- Log or trace task or event text (standing rule 2).
- Put model or task text in a prompt outside `render_untrusted`.
- Change the prompt without bumping `PROMPT_VERSION` and adding a new `prompts/briefing_vN.md`.

## Test command
`uv run pytest backend/app/features/briefing`

## Learnings
- Problem codes are recorded and shown to the model: never put model-chosen strings in them. Repair problems go inside `render_untrusted`.
