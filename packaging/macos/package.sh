#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained ContactsCraft.app bundle in dist/macos/ using PyInstaller.
# Usage: ./packaging/macos/package.sh [version]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_ID="${APP_ID:-io.contactscraft.ContactsCraft}"
VERSION="${1:-${VERSION:-0.1.0}}"
SHORT_VERSION="${VERSION%%-*}"
BUILD_SHA="$(git -C "${ROOT_DIR}" rev-parse --short HEAD 2>/dev/null || echo 'dev')"
MIN_MACOS="${MIN_MACOS:-13.0}"

OUT_DIR="${ROOT_DIR}/dist/macos"
BUILD_VENV="${OUT_DIR}/.build-venv"
PYI_WORK="${OUT_DIR}/.pyi-work"
APP_BUNDLE="${OUT_DIR}/ContactsCraft.app"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"

echo "==> Building frontend (app/dist)..."
(cd "${ROOT_DIR}/app" && npm ci --no-audit --no-fund && npm run build)

echo "==> Preparing Python build environment..."
if [[ ! -x "${BUILD_VENV}/bin/pyinstaller" ]]; then
  python3 -m venv "${BUILD_VENV}"
  "${BUILD_VENV}/bin/pip" install --quiet --upgrade pip
  "${BUILD_VENV}/bin/pip" install --quiet -r "${ROOT_DIR}/bridge/requirements.txt" pyinstaller pywebview pyobjc-framework-Contacts
fi

echo "==> Freezing ContactsCraft.app with PyInstaller..."
rm -rf "${APP_BUNDLE}" "${PYI_WORK}"
mkdir -p "${OUT_DIR}"

EXTRA_DATA=()
if [[ -f "${ROOT_DIR}/assets/app-icon/hicolor/64x64/apps/contactscraft.png" ]]; then
  EXTRA_DATA+=(--add-data "${ROOT_DIR}/assets/app-icon/hicolor/64x64/apps/contactscraft.png:assets")
fi
if [[ "${CONTACTSCRAFT_BUNDLE_ENV:-0}" == "1" && -s "${ROOT_DIR}/.env" ]]; then
  EXTRA_DATA+=(--add-data "${ROOT_DIR}/.env:.")
fi

PYTHONPATH="${ROOT_DIR}" "${BUILD_VENV}/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "ContactsCraft" \
  --osx-bundle-identifier "${APP_ID}" \
  --distpath "${OUT_DIR}" \
  --workpath "${PYI_WORK}" \
  --specpath "${PYI_WORK}" \
  --paths "${ROOT_DIR}" \
  --add-data "${ROOT_DIR}/app/dist:app" \
  ${EXTRA_DATA[@]+"${EXTRA_DATA[@]}"} \
  --hidden-import "bridge.server" \
  --hidden-import "bridge.tray" \
  --hidden-import "pystray" \
  --hidden-import "bridge.sync_engine" \
  --hidden-import "bridge.providers.macos_contacts" \
  --hidden-import "bridge.providers.google" \
  --hidden-import "bridge.providers.m365" \
  --hidden-import "bridge.providers.icloud" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.lifespan.on" \
  "${ROOT_DIR}/bridge/desktop.py"

cp "${ROOT_DIR}/LICENSE-MIT" "${ROOT_DIR}/LICENSE-APACHE" "${ROOT_DIR}/NOTICE" "${RESOURCES_DIR}/"
if [[ -f "${ROOT_DIR}/assets/app-icon/contactscraft.icns" ]]; then
  cp "${ROOT_DIR}/assets/app-icon/contactscraft.icns" "${RESOURCES_DIR}/contactscraft.icns"
fi

sed \
  -e "s|@APP_ID@|${APP_ID}|g" \
  -e "s|@VERSION@|${VERSION}|g" \
  -e "s|@SHORT_VERSION@|${SHORT_VERSION}|g" \
  -e "s|@BUILD_SHA@|${BUILD_SHA}|g" \
  -e "s|@MIN_MACOS@|${MIN_MACOS}|g" \
  "${ROOT_DIR}/packaging/macos/Info.plist.in" > "${CONTENTS_DIR}/Info.plist"

SIGN_IDENTITY="${APPLE_SIGN_IDENTITY:--}"
SIGN_ARGS=(--force --sign "${SIGN_IDENTITY}")
if [[ "${SIGN_IDENTITY}" != "-" ]]; then
  SIGN_ARGS+=(--options runtime --timestamp)
fi

echo "==> Stripping extended attributes from ${APP_BUNDLE}..."
xattr -cr "${APP_BUNDLE}"

echo "==> Signing ${APP_BUNDLE} inside-out (identity=${SIGN_IDENTITY})..."
if [[ -d "${CONTENTS_DIR}/Frameworks" ]]; then
  while IFS= read -r -d '' bin; do
    codesign "${SIGN_ARGS[@]}" "${bin}"
  done < <(find "${CONTENTS_DIR}/Frameworks" -type f \( -name "*.dylib" -o -name "*.so" -o -perm -111 \) -print0)

  while IFS= read -r -d '' fw; do
    codesign "${SIGN_ARGS[@]}" "${fw}"
  done < <(find "${CONTENTS_DIR}/Frameworks" -maxdepth 2 -type d -name "*.framework" -print0)
fi

codesign "${SIGN_ARGS[@]}" \
  --entitlements "${ROOT_DIR}/packaging/macos/entitlements.plist" \
  "${APP_BUNDLE}"

echo "==> Packaged ${APP_BUNDLE}"
