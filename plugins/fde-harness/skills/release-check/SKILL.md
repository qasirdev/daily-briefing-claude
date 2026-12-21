---
name: release-check
description: Walk the human through the checklist to run before pushing a release tag (main green, CHANGELOG entry, plugin version, public repo and GHCR package, tag commit on main), then the attestation checks to run after the release.
---

# Release check

Argument: the tag to release (`vMAJOR.MINOR.PATCH`) and the commit it will point at (default `origin/main`). Ask if the tag is missing.

This is a checklist for the human. Run only the read-only commands below, show each result, and tick an item only when its result proves it. If an item fails, stop and say which one and why.

## Before the tag

- [ ] `main` is green: `git fetch origin main`, then `gh run list --repo qasirdev/daily-briefing-claude --branch main --workflow ci --limit 1 --json headSha,status,conclusion` shows `completed` and `success` for the commit `git rev-parse origin/main` prints.
- [ ] The CHANGELOG entry exists: `CHANGELOG.md` on `origin/main` has a `## <tag>` section (the `## Unreleased` notes, renamed) that lists what the release changes.
- [ ] The plugin version matches: that entry's `Plugin: fde-harness <version>` line equals `version` in `plugins/fde-harness/.claude-plugin/plugin.json` (`jq -r .version plugins/fde-harness/.claude-plugin/plugin.json`).
- [ ] The repository is public: `gh repo view qasirdev/daily-briefing-claude --json visibility` says `PUBLIC`. Artifact attestations need a public repository (or GitHub Enterprise Cloud).
- [ ] The GHCR package `ghcr.io/qasirdev/daily-briefing-demo` is public: `gh api /users/qasirdev/packages/container/daily-briefing-demo --jq .visibility` says `public`. Before the first release the package does not exist yet; the human makes it public in the package settings right after the workflow first pushes it, then re-runs the image checks below.
- [ ] The tag's commit is on `main`: `git merge-base --is-ancestor <commit> origin/main` exits 0.

When every item is ticked, tell the human the checklist passed. The human creates and pushes the tag; that starts `.github/workflows/release.yml`.

## After the release

- [ ] The `release` run for the tag is green: `gh run list --repo qasirdev/daily-briefing-claude --workflow release --limit 1`.
- [ ] Every artifact verifies. Download the release into a new empty temporary directory with `gh release download <tag> --repo qasirdev/daily-briefing-claude --dir <tmp>`, then run:

  ```bash
  gh attestation verify <tmp>/daily-briefing-claude-<tag>-src.tar.gz --repo qasirdev/daily-briefing-claude
  gh attestation verify <tmp>/fde-harness-<plugin version>.tar.gz --repo qasirdev/daily-briefing-claude
  gh attestation verify oci://ghcr.io/qasirdev/daily-briefing-demo:<tag> --repo qasirdev/daily-briefing-claude
  ```

- [ ] Every SBOM attestation verifies: the same three commands with `--predicate-type https://cyclonedx.org/bom` added.

## Rules

- Never run `git tag`, `git push --tags` or any other push of a tag, `gh release` (create, edit, upload or delete) or `gh workflow run`. Tagging and releasing are the human's alone.
- Never change the repository's or the package's visibility; tell the human what to change.
- Only the read-only commands above. Never commit or push.
