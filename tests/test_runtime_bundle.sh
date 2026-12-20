#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME_DIR="$ROOT_DIR/tmp/test-runtime-bundle"

"$ROOT_DIR/scripts/stage_runtime.sh" "$RUNTIME_DIR" >/dev/null
[[ -x "$RUNTIME_DIR/bin/python3" ]]
[[ -x "$RUNTIME_DIR/bin/opl-fs-scan" ]]
[[ -x "$RUNTIME_DIR/bin/photo-steward-photokit" ]]
[[ ! -e "$RUNTIME_DIR/Python.framework" ]]
[[ ! -e "$RUNTIME_DIR/bin/photos_bridge" ]]
[[ ! -e "$RUNTIME_DIR/bin/PhotoStewardPhotosBridge.app" ]]
[[ -f "$RUNTIME_DIR/tools/icloud_photo_sync/cli.py" ]]
[[ -f "$RUNTIME_DIR/python-runtime.json" ]]
[[ -f "$RUNTIME_DIR/.runtime-manifest" ]]
[[ -f "$RUNTIME_DIR/skills/photo-steward/SKILL.md" ]]
[[ ! -e "$RUNTIME_DIR/skills/icloud-photo-center" ]]
[[ -x "$RUNTIME_DIR/scripts/retire_launchd_agents.sh" ]]
[[ ! -e "$RUNTIME_DIR/scripts/install_launchd_agents.sh" ]]
[[ ! -e "$RUNTIME_DIR/scripts/run_weekly_orchestrator.sh" ]]
[[ ! -e "$RUNTIME_DIR/scripts/run_nas_maintenance.sh" ]]
[[ -x "$RUNTIME_DIR/scripts/nas/photo_steward_nas_worker.py" ]]
[[ -x "$RUNTIME_DIR/scripts/nas/install_synology_worker.sh" ]]

for universal_bin in \
  "$RUNTIME_DIR/bin/python3" \
  "$RUNTIME_DIR/bin/opl-fs-scan" \
  "$RUNTIME_DIR/bin/photo-steward-photokit"; do
  file "$universal_bin" | grep -Fq 'universal binary'
  /usr/bin/lipo "$universal_bin" -verify_arch arm64
  /usr/bin/lipo "$universal_bin" -verify_arch x86_64
done

# Enforce strict runtime bundle size budget (< 12 MB uncompressed vs legacy 127.35 MB Python.framework).
runtime_kb="$(du -sk "$RUNTIME_DIR" | awk '{print $1}')"
(( runtime_kb < 12288 )) || {
  print -u2 "PhotoStewardRuntime exceeded 12 MB budget: ${runtime_kb} KB"
  exit 1
}

"$RUNTIME_DIR/bin/opl-fs-scan" --help >/dev/null 2>&1 || true
"$RUNTIME_DIR/bin/photo-steward-photokit" --help >/dev/null
"$RUNTIME_DIR/bin/python3" -c 'import sqlite3, tomllib; assert tomllib.loads("ok = true")["ok"]; print(sqlite3.sqlite_version)' >/dev/null
"$RUNTIME_DIR/bin/python3" -m tools.icloud_photo_sync.cli --help >/dev/null
PYTHON_BIN=/usr/bin/false "$RUNTIME_DIR/scripts/icloud-photo-sync" --help >/dev/null

mv "$RUNTIME_DIR/bin/python3" "$RUNTIME_DIR/bin/python3.saved"
if PHOTO_STEWARD_RUNTIME_ROOT="$RUNTIME_DIR" "$RUNTIME_DIR/scripts/icloud-photo-sync" --help >/dev/null 2>&1; then
  mv "$RUNTIME_DIR/bin/python3.saved" "$RUNTIME_DIR/bin/python3"
  print -u2 'missing bundled runtime unexpectedly fell back to system Python'
  exit 1
fi
mv "$RUNTIME_DIR/bin/python3.saved" "$RUNTIME_DIR/bin/python3"
[[ -z "$(find "$RUNTIME_DIR/tools" -name '__pycache__' -print -quit)" ]]

print "runtime_bundle: zero-Python.framework universal2 Rust + PhotoKit runtime (${runtime_kb} KB) verified"
