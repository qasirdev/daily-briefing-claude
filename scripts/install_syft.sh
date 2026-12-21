#!/usr/bin/env bash
# Install a pinned, checksum-verified syft for SBOMs (spec 020, carry F1). Used by CI and release.
# Usage: scripts/install_syft.sh (no arguments). Prints the installed binary's absolute path on
# the last line of stdout; progress and errors go to stderr. Linux amd64 only (CI runners).
# The version is a release at least 14 days old when pinned (standing rule 9); the digest is the
# one published in that release's syft_<version>_checksums.txt.
set -euo pipefail

# syft 1.57.2 (released 2026-11-16)
SYFT_VERSION="1.57.2"
SYFT_SHA256="ad92bd3ec1b94a3df01d4d0aec199afa9c42b72e86da436ff5f837914d32706b"

if [[ $# -ne 0 ]]; then
  echo "install_syft: takes no arguments" >&2
  exit 2
fi

os="$(uname -s)"
arch="$(uname -m)"
if [[ "$os" != "Linux" || "$arch" != "x86_64" ]]; then
  echo "install_syft: linux amd64 only (this machine is ${os} ${arch})" >&2
  exit 2
fi

if command -v sha256sum >/dev/null 2>&1; then
  hash_check=(sha256sum -c -)
elif command -v shasum >/dev/null 2>&1; then
  hash_check=(shasum -a 256 -c -)
else
  echo "install_syft: no sha256 tool (need sha256sum or shasum)" >&2
  exit 1
fi

dest="${RUNNER_TEMP:-$(mktemp -d)}/bin"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tarball="syft_${SYFT_VERSION}_linux_amd64.tar.gz"
url="https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/${tarball}"

echo "install_syft: downloading syft ${SYFT_VERSION}" >&2
curl --fail --silent --show-error --location --retry 5 --retry-all-errors --retry-delay 3 \
  --connect-timeout 20 --max-time 300 -o "${work}/${tarball}" "$url"

if ! (cd "$work" && echo "${SYFT_SHA256}  ${tarball}" | "${hash_check[@]}" >&2); then
  echo "install_syft: checksum mismatch for ${tarball}; nothing installed" >&2
  exit 1
fi

tar -xzf "${work}/${tarball}" -C "$work" syft
mkdir -p "$dest"
install -m 0755 "${work}/syft" "${dest}/syft"
echo "${dest}/syft"
