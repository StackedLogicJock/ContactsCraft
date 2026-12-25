#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained ContactsCraft.app bundle in dist/macos/.
# Usage: ./packaging/macos/package.sh [version]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_ID="${APP_ID:-io.contactscraft.ContactsCraft}"
VERSION="${1:-${VERSION:-0.1.0}}"
SHORT_VERSION="${VERSION%%-*}"
BUILD_SHA="$(git -C "${ROOT_DIR}" rev-parse --short HEAD 2>/dev/null || echo 'dev')"
MIN_MACOS="${MIN_MACOS:-13.0}"

OUT_DIR="${ROOT_DIR}/dist/macos"
APP_BUNDLE="${OUT_DIR}/ContactsCraft.app"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"

echo "==> Building frontend (app/dist)..."
(cd "${ROOT_DIR}/app" && npm ci --no-audit --no-fund && npm run build)

echo "==> Assembling ${APP_BUNDLE}..."
rm -rf "${APP_BUNDLE}"
mkdir -p "${MACOS_DIR}" "${RESOURCES_DIR}/app" "${RESOURCES_DIR}/bridge"

cp -R "${ROOT_DIR}/app/dist/"* "${RESOURCES_DIR}/app/"
rsync -a \
  --exclude '.state' \
  --exclude '.venv' \
  --exclude '__pycache__' \
  --exclude 'tests' \
  --exclude '*.pyc' \
  "${ROOT_DIR}/bridge/" "${RESOURCES_DIR}/bridge/"

cp "${ROOT_DIR}/LICENSE-MIT" "${ROOT_DIR}/LICENSE-APACHE" "${ROOT_DIR}/NOTICE" "${RESOURCES_DIR}/"

sed \
  -e "s|@APP_ID@|${APP_ID}|g" \
  -e "s|@VERSION@|${VERSION}|g" \
  -e "s|@SHORT_VERSION@|${SHORT_VERSION}|g" \
  -e "s|@BUILD_SHA@|${BUILD_SHA}|g" \
  -e "s|@MIN_MACOS@|${MIN_MACOS}|g" \
  "${ROOT_DIR}/packaging/macos/Info.plist.in" > "${CONTENTS_DIR}/Info.plist"

cat > "${MACOS_DIR}/ContactsCraft" <<'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail

BUNDLE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RES_DIR="${BUNDLE_DIR}/Resources"
STATE_HOME="${HOME}/Library/Application Support/ContactsCraft"
VENV_DIR="${STATE_HOME}/venv"
mkdir -p "${STATE_HOME}"

if [[ ! -x "${VENV_DIR}/bin/uvicorn" ]]; then
  python3 -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --quiet --upgrade pip
  "${VENV_DIR}/bin/pip" install --quiet -r "${RES_DIR}/bridge/requirements.txt"
fi

export PYTHONPATH="${RES_DIR}:${PYTHONPATH:-}"
export CONTACTSCRAFT_FRONTEND_DIR="${RES_DIR}/app"
"${VENV_DIR}/bin/uvicorn" bridge.server:app --host 127.0.0.1 --port 8765 &
BRIDGE_PID=$!
trap 'kill "${BRIDGE_PID}" 2>/dev/null || true' EXIT

sleep 1
open "http://127.0.0.1:8765"
wait "${BRIDGE_PID}"
LAUNCHER
chmod +x "${MACOS_DIR}/ContactsCraft"

SIGN_IDENTITY="${APPLE_SIGN_IDENTITY:--}"
echo "==> Signing ${APP_BUNDLE} (identity=${SIGN_IDENTITY})..."
codesign --force --deep --options runtime \
  --entitlements "${ROOT_DIR}/packaging/macos/entitlements.plist" \
  --sign "${SIGN_IDENTITY}" \
  "${APP_BUNDLE}"

echo "==> Packaged ${APP_BUNDLE}"
