# Changelog

Each release has a `## vMAJOR.MINOR.PATCH` section, renamed from `## Unreleased` before the tag is pushed. Its `Plugin:` line names the `fde-harness` version the release ships, which must equal `version` in `plugins/fde-harness/.claude-plugin/plugin.json` (the `release-check` skill checks it).

## Unreleased

- Plugin: fde-harness 0.1.0
- Release workflow (`.github/workflows/release.yml`, spec 020): on a `v*` tag it builds the demo image, the source archive and the plugin archive, each with a CycloneDX SBOM, SLSA provenance and an SBOM attestation.
- CI and release install syft from a pinned, checksum-verified release with retries (`scripts/install_syft.sh`).
