# Changelog

Each release has a `## vMAJOR.MINOR.PATCH` section, renamed from `## Unreleased` before the tag is pushed. Its `Plugin:` line names the `fde-harness` version the release ships, which must equal `version` in `plugins/fde-harness/.claude-plugin/plugin.json` (the `release-check` skill checks it).

## Unreleased

- Plugin: fde-harness 0.2.0
- `fde-harness` 0.2.0 is installable from the `qasirdev-tools` marketplace and portable to any git repo, with a `/fde-harness:setup` skill; CI validates it with a pinned Claude Code CLI (spec 021, `plugins/fde-harness/CHANGELOG.md`).
- Release workflow (`.github/workflows/release.yml`, spec 020): on a `v*` tag it builds the demo image, the source archive and the plugin archive, each with a CycloneDX SBOM, SLSA provenance and an SBOM attestation.
- CI and release install syft from a pinned, checksum-verified release with retries (`scripts/install_syft.sh`).
- Accessible pages and run history (specs 004, 011): a token-based stylesheet with light and dark themes, a skip link and landmarks, no JavaScript, layouts from 360 px, and a tested subset of WCAG 2.2 AA (template checks and token contrast); `/runs` lists the runs newest first, 20 per page, with status, verdict, cost, model calls, duration, delivery and feedback columns.
- Item feedback and export (spec 018): `Useful` and `Not useful` buttons on each item of today's published briefing (migration `0006_feedback`), counts on `/runs` and `/runs/<id>`, and `feedback export`, which writes `<date>.jsonl` and a codes-only `<date>.shape.jsonl` outside the repo for the `eval-writer` skill.
- Delivery by email and Slack (spec 017): off by default; when the owner sets `DELIVERY_CHANNELS`, the published briefing goes to one fixed address or webhook, a held run sends only a content-free notice, and `/runs/<id>` offers Retry (migration `0007_deliveries`). The rule 5 amendment is draft PR #33, pending the owner's decision.
- Offline demo (spec 019): `make demo` runs Postgres and the app in Docker Compose with invented data and a replayed recording, no accounts or keys; the CI `stranger` job runs the README's demo block on every pull request.
- Architecture decision records 0001 to 0009 in `docs/adr/`, each citing the specs that back it; 0009, delivery as owner-configured output (spec 017), is Proposed.
