#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_BUNDLE="${ROOT_DIR}/dist/macos/ContactsCraft.app"
BIN_SRC="${ROOT_DIR}/target/release/contactscraft"
ICON_SRC="${ROOT_DIR}/assets/app-icon/contactscraft.icns"
PLIST_SRC="${ROOT_DIR}/apps/contactscraft/Info.plist"

echo "Building release binary..."
(cd "${ROOT_DIR}" && cargo build --release --bin contactscraft)

echo "Assembling ${APP_BUNDLE}..."
rm -rf "${APP_BUNDLE}"
mkdir -p "${APP_BUNDLE}/Contents/MacOS" "${APP_BUNDLE}/Contents/Resources"
cp "${BIN_SRC}" "${APP_BUNDLE}/Contents/MacOS/contactscraft"
chmod +x "${APP_BUNDLE}/Contents/MacOS/contactscraft"
cp "${ICON_SRC}" "${APP_BUNDLE}/Contents/Resources/contactscraft.icns"
cp "${PLIST_SRC}" "${APP_BUNDLE}/Contents/Info.plist"

SIGN_ID="${CODESIGN_IDENTITY:-}"
if [[ -z "${SIGN_ID}" ]]; then
  SIGN_ID="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Developer ID Application:[^"]*\)".*/\1/p' | head -n 1 || true)"
fi
if [[ -z "${SIGN_ID}" ]]; then
  SIGN_ID="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Apple Development:[^"]*\)".*/\1/p' | head -n 1 || true)"
fi

if [[ -n "${SIGN_ID}" ]]; then
  echo "Signing with identity: ${SIGN_ID}"
  if [[ "${SIGN_ID}" == "Developer ID Application:"* ]]; then
    codesign --force --deep --options runtime --timestamp --sign "${SIGN_ID}" "${APP_BUNDLE}"
  else
    codesign --force --deep --sign "${SIGN_ID}" "${APP_BUNDLE}"
  fi
else
  echo "No valid Developer ID / Apple Development identity found; applying ad-hoc signature (-)."
  codesign --force --deep --sign - "${APP_BUNDLE}"
fi

echo "Verifying bundle signature..."
codesign --verify --verbose=2 "${APP_BUNDLE}"
echo "Packaged successfully: ${APP_BUNDLE}"
