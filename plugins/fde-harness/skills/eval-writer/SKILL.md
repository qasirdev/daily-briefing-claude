---
name: eval-writer
description: Write a draft eval case into the git-ignored evals drafts dir from the shape of item feedback (a `*.shape.jsonl` export file or text the human types), using invented data only; the human finishes it and moves it into the golden set.
---

# Eval writer

Argument: the path of one `*.shape.jsonl` file, or nothing if the human will type the case in. Ask if the input is unclear.

## What it reads

Only these three, nothing else:

- one file whose name ends in `.shape.jsonl` (codes only, no text);
- text the human types in this conversation;
- existing golden cases in the repo's evals golden dir (this repo: `backend/app/features/evals/golden/`), which hold invented data, to copy the schema.

Never any other file under `~/.daily-briefing/`, including `<date>.jsonl` (it holds real item text), `.env`, and the memory file. If the human names one, refuse, say why, and ask for the `.shape.jsonl` file instead.

## Never

- Never run `cli feedback export` or any other app command; the human runs the export.
- Never query the database, in any way.
- Never open the app or its pages, or call its HTTP endpoints.
- Never read any other file under `~/.daily-briefing/`.

## Steps

1. Read the `.shape.jsonl` file. Each line has `label`, `source_kinds`, `start_offset_min` and `vote`. There is no text in it, by design.
2. Pick the pattern worth testing (for example, a `suggested` item with only `task` sources that was voted `down`). Ask the human which pattern, one question at a time, if more than one stands out.
3. Pick a slug: lowercase, words joined by hyphens, only `a-z`, `0-9` and `-`.
4. Read one existing golden case to copy the schema and field names exactly.
5. Write `<slug>.yaml` in the evals drafts dir (this repo: `backend/app/features/evals/drafts/`). It is git-ignored and never loaded by `make check` or `make eval`. Create it if it is missing.
   - First line: `# draft: human to finish`.
   - Invented content only: names start with `Example ` (for example `Example Review`), URLs use `example.com`, and no text comes from a real briefing.
   - Mirror only the shape: label, source kinds and the time offset.
6. Tell the human the path, that they must finish and review the draft, and that they move it into the golden dir themselves when it is done.

## Rules

- Write only to `backend/app/features/evals/drafts/<slug>.yaml` (the evals drafts dir).
- Never write into the golden dir; the human moves a finished draft into `golden/` and removes the first line.
- Never copy real item, task or event text into a draft, and never ask the human to paste it.
- Never commit or push; the draft stays uncommitted until the human has finished it.
