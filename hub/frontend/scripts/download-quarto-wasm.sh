#!/usr/bin/env bash
# Fetch Quarto 2's WebAssembly build into frontend/src/vendor/quarto/, which
# the Quarto editor renders previews with in the browser.
#
# The .wasm is large (~45 MB), so it's git-ignored and pulled from the pinned
# quarto-dev/q2 release at build time (see frontend/Dockerfile). Its JavaScript
# glue, which must come from the same release, IS committed beside it, as are
# the bridge modules it imports from src/wasm-js-bridge/. All are MIT; see
# src/vendor/quarto/LICENSE.
#
# Uses curl only, against public release assets, and skips the download when
# the .wasm already there matches, so local builds are a no-op.
set -euo pipefail

VERSION="2.0.52"
TARBALL="quarto-hub-client-wasm-${VERSION}.tar.gz"
TARBALL_SHA256="bb894ef287bb6222e93c7a187efdebe0f718414b95866d26372f5c36dcfda2a3"
WASM_SHA256="2d8dc04b3639603d991145a005107007baced0556729a728ea93f54c5f2c99b2"
URL="https://github.com/quarto-dev/q2/releases/download/v${VERSION}/${TARBALL}"

DIR="$(cd "$(dirname "$0")/.." && pwd)/src/vendor/quarto"
WASM="$DIR/wasm_quarto_hub_client_bg.wasm"

sha256() {
  if command -v sha256sum >/dev/null; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

if [ -s "$WASM" ] && [ "$(sha256 "$WASM")" = "$WASM_SHA256" ]; then
  echo "Quarto ${VERSION} WebAssembly build present"
  exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "Quarto ${VERSION} WebAssembly build <- ${URL}"
curl -fSL --retry 5 --retry-delay 2 --retry-all-errors -o "$TMP/$TARBALL" "$URL"
if [ "$(sha256 "$TMP/$TARBALL")" != "$TARBALL_SHA256" ]; then
  echo "Checksum mismatch for $TARBALL" >&2
  exit 1
fi
tar -xzf "$TMP/$TARBALL" -C "$TMP" \
  crates/wasm-quarto-hub-client/pkg/wasm_quarto_hub_client_bg.wasm
mkdir -p "$DIR"
mv "$TMP/crates/wasm-quarto-hub-client/pkg/wasm_quarto_hub_client_bg.wasm" "$WASM"
echo "Done -> $WASM"
