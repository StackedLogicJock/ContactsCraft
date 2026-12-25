#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained Linux bundle and .tar.gz in dist/linux/.
# Usage: ./packaging/linux/package.sh [version]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${1:-${VERSION:-0.1.0}}"
OUT_DIR="${ROOT_DIR}/dist/linux"
BUNDLE_DIR="${OUT_DIR}/ContactsCraft"
TAR_PATH="${OUT_DIR}/ContactsCraft-${VERSION}-linux.tar.gz"

echo "==> Building frontend (app/dist)..."
(cd "${ROOT_DIR}/app" && npm ci --no-audit --no-fund && npm run build)

echo "==> Staging ${BUNDLE_DIR}..."
rm -rf "${BUNDLE_DIR}" "${TAR_PATH}"
mkdir -p "${BUNDLE_DIR}/app" "${BUNDLE_DIR}/bridge" "${BUNDLE_DIR}/share/applications" "${BUNDLE_DIR}/share/metainfo"

cp -R "${ROOT_DIR}/app/dist/"* "${BUNDLE_DIR}/app/"
rsync -a \
  --exclude '.state' \
  --exclude '.venv' \
  --exclude '__pycache__' \
  --exclude 'tests' \
  --exclude '*.pyc' \
  "${ROOT_DIR}/bridge/" "${BUNDLE_DIR}/bridge/"

cp "${ROOT_DIR}/LICENSE-MIT" "${ROOT_DIR}/LICENSE-APACHE" "${ROOT_DIR}/NOTICE" "${BUNDLE_DIR}/"
cp "${ROOT_DIR}/packaging/linux/contactscraft.desktop" "${BUNDLE_DIR}/share/applications/"
cp "${ROOT_DIR}/packaging/linux/io.contactscraft.ContactsCraft.metainfo.xml" "${BUNDLE_DIR}/share/metainfo/"

cat > "${BUNDLE_DIR}/contactscraft" <<'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail

BUNDLE_DIR="$(cd "$(dirname "$0")" && pwd)"
STATE_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/ContactsCraft"
VENV_DIR="${STATE_HOME}/venv"
mkdir -p "${STATE_HOME}"

if [[ ! -x "${VENV_DIR}/bin/uvicorn" ]]; then
  python3 -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --quiet --upgrade pip
  "${VENV_DIR}/bin/pip" install --quiet -r "${BUNDLE_DIR}/bridge/requirements.txt"
fi

export PYTHONPATH="${BUNDLE_DIR}:${PYTHONPATH:-}"
export CONTACTSCRAFT_FRONTEND_DIR="${BUNDLE_DIR}/app"
"${VENV_DIR}/bin/uvicorn" bridge.server:app --host 127.0.0.1 --port 8765 &
BRIDGE_PID=$!
trap 'kill "${BRIDGE_PID}" 2>/dev/null || true' EXIT

sleep 1
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://127.0.0.1:8765" >/dev/null 2>&1 || true
fi
wait "${BRIDGE_PID}"
LAUNCHER
chmod +x "${BUNDLE_DIR}/contactscraft"

tar -C "${OUT_DIR}" -czf "${TAR_PATH}" "ContactsCraft"
echo "==> Packaged ${TAR_PATH}"
