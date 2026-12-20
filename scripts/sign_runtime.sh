#!/bin/zsh
set -euo pipefail

RUNTIME_ROOT="${1:?runtime root is required}"
SIGNING_IDENTITY="${2:?signing identity is required}"
ENTITLEMENTS="${3:?entitlements path is required}"
typeset -a runtime_args
if [[ "$SIGNING_IDENTITY" != "-" ]]; then
  runtime_args=(--options runtime --timestamp)
fi

for native_bin in \
  "$RUNTIME_ROOT/bin/opl-fs-scan" \
  "$RUNTIME_ROOT/bin/python3" \
  "$RUNTIME_ROOT/bin/photo-steward-photokit"; do
  [[ -x "$native_bin" ]] || { echo "runtime binary is missing: $native_bin" >&2; exit 1; }
  /usr/bin/codesign \
    --force \
    "${runtime_args[@]}" \
    --entitlements "$ENTITLEMENTS" \
    --sign "$SIGNING_IDENTITY" \
    "$native_bin"
done
