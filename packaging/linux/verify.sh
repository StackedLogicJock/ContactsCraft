#!/usr/bin/env bash
set -euo pipefail

# Verify staged Linux bundle contents and metadata.
# Usage: ./packaging/linux/verify.sh [path/to/ContactsCraft]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BUNDLE_DIR="${1:-${ROOT_DIR}/dist/linux/ContactsCraft}"

for required_path in \
  "${BUNDLE_DIR}/contactscraft" \
  "${BUNDLE_DIR}/app/index.html" \
  "${BUNDLE_DIR}/bridge/server.py" \
  "${BUNDLE_DIR}/share/applications/contactscraft.desktop" \
  "${BUNDLE_DIR}/share/metainfo/io.contactscraft.ContactsCraft.metainfo.xml" \
  "${BUNDLE_DIR}/LICENSE-MIT" \
  "${BUNDLE_DIR}/LICENSE-APACHE" \
  "${BUNDLE_DIR}/NOTICE"; do
  if [[ ! -e "${required_path}" ]]; then
    echo "Missing required Linux bundle file: ${required_path}" >&2
    exit 1
  fi
done

echo "==> Verified ${BUNDLE_DIR}"
