# memory

## Purpose
Reads the user's `preferences.md` (outside the repo) so the briefing prompt can show it in a `<user_preferences>` block. Read only for now.
Spec: `specs/015-memory.md`.

## Owns
- `store.py`: `MAX_BYTES`, `PREFERENCES_FILE`, `MARKER_RE` (tail only), `strip_marker`, `MemoryRead`, `MemoryFile(directory).read()`, `clean_text`.
- The `MEMORY_DIR` setting is in `config`; the block rendering is in `briefing/prompt.py`.

## Contracts
- `read()` never raises: missing file `absent`; `OSError` or non-UTF-8 `unavailable` (the run degrades with `memory`); else `ok`.
- At most 4096 bytes are read; a longer file is cut at the last newline within the cap and `truncated=True` (not degraded).
- Control and format (Cc, Cf) characters except newline and tab are removed, then a trailing `<!-- k:<12 hex> -->` marker is stripped per line, in linear time (the marker is matched only in the last 23 characters).
- Pure stdlib; `briefing/graph.py` depends on `MemoryRead` through the `PreferencesSource` protocol.

## Never
- Commit, log, trace or put in an error code or step detail any preferences text (standing rule 2).
- Write outside `MEMORY_DIR`. Tests use `tmp_path`; never read or list `~/.daily-briefing`.
- Add a regex with nested or leading unbounded quantifiers over file text (keep it linear).

## Test command
`uv run pytest backend/app/features/memory`

## Learnings
- `\s*<marker>$` with `re.search` is quadratic on a long run of blanks; match it against a fixed-size tail instead.
