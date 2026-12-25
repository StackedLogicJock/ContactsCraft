#!/usr/bin/env bash
set -euo pipefail

# Create a distributable .dmg from dist/macos/ContactsCraft.app.
# Usage: ./packaging/macos/dmg.sh [version]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${1:-${VERSION:-0.1.0}}"
OUT_DIR="${ROOT_DIR}/dist/macos"
APP_BUNDLE="${OUT_DIR}/ContactsCraft.app"
DMG_PATH="${OUT_DIR}/ContactsCraft-${VERSION}-macos.dmg"
STAGE_DIR="${OUT_DIR}/dmg-stage"

if [[ ! -d "${APP_BUNDLE}" ]]; then
  echo "Missing ${APP_BUNDLE}; run packaging/macos/package.sh first." >&2
  exit 1
fi

rm -rf "${STAGE_DIR}" "${DMG_PATH}"
mkdir -p "${STAGE_DIR}"
cp -R "${APP_BUNDLE}" "${STAGE_DIR}/"
ln -s /Applications "${STAGE_DIR}/Applications"

hdiutil create \
  -volname "ContactsCraft" \
  -srcfolder "${STAGE_DIR}" \
  -ov \
  -format UDZO \
  "${DMG_PATH}"

rm -rf "${STAGE_DIR}"
echo "==> Created ${DMG_PATH}"
