#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../clef-text"
scratch=${CLEF_BUILD_PATH:-.build}
swift build --disable-keychain --disable-automatic-resolution -j 5 -c release --scratch-path "$scratch" --product ClefShadow
if [[ "${1:-}" == --build-only ]]; then exit 0; fi
exec "$scratch/release/ClefShadow" "$@"
