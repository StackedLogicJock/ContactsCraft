#!/usr/bin/env bash
set -euo pipefail

# Verify macOS .app bundle structure, Info.plist keys, and code signature.
# Usage: ./packaging/macos/verify.sh [path/to/ContactsCraft.app]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_BUNDLE="${1:-${ROOT_DIR}/dist/macos/ContactsCraft.app}"
PLIST="${APP_BUNDLE}/Contents/Info.plist"

if [[ ! -d "${APP_BUNDLE}" ]]; then
  echo "Missing bundle: ${APP_BUNDLE}" >&2
  exit 1
fi

for required_path in \
  "${PLIST}" \
  "${APP_BUNDLE}/Contents/MacOS/ContactsCraft" \
  "${APP_BUNDLE}/Contents/Resources/app/index.html" \
  "${APP_BUNDLE}/Contents/Resources/bridge/server.py" \
  "${APP_BUNDLE}/Contents/Resources/LICENSE-MIT" \
  "${APP_BUNDLE}/Contents/Resources/LICENSE-APACHE" \
  "${APP_BUNDLE}/Contents/Resources/NOTICE"; do
  if [[ ! -e "${required_path}" ]]; then
    echo "Missing required bundle file: ${required_path}" >&2
    exit 1
  fi
done

/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" "${PLIST}" >/dev/null
/usr/libexec/PlistBuddy -c "Print :NSContactsUsageDescription" "${PLIST}" >/dev/null

codesign --verify --deep --strict --verbose=2 "${APP_BUNDLE}"
echo "==> Verified ${APP_BUNDLE}"
