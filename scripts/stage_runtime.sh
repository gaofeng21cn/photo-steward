#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUTPUT_DIR="${1:-$ROOT_DIR/tmp/photo-steward-runtime}"
BUILD_SCRATCH="$ROOT_DIR/tmp/photo-steward-native-stage"
/bin/rm -rf "$OUTPUT_DIR"
mkdir -p \
  "$OUTPUT_DIR/bin" \
  "$OUTPUT_DIR/scripts/lib" \
  "$OUTPUT_DIR/scripts/nas" \
  "$OUTPUT_DIR/skills/photo-steward" \
  "$BUILD_SCRATCH"

/usr/bin/rsync -a --exclude '__pycache__' --exclude '*.pyc' "$ROOT_DIR/tools/" "$OUTPUT_DIR/tools/"
/usr/bin/ditto "$ROOT_DIR/skills/photo-steward" "$OUTPUT_DIR/skills/photo-steward"
/usr/bin/ditto "$ROOT_DIR/opl-package.json" "$OUTPUT_DIR/opl-package.json"
/usr/bin/ditto "$ROOT_DIR/config/python-runtime.json" "$OUTPUT_DIR/python-runtime.json"
/usr/bin/ditto "$ROOT_DIR/scripts/lib/automation_common.sh" "$OUTPUT_DIR/scripts/lib/automation_common.sh"
for script_name in \
  icloud-photo-sync \
  manage_installation.py \
  run_plan.sh \
  run_apply_latest.sh \
  run_deleted_pool_retention.sh \
  run_onedrive_backup.sh \
  run_todo_plan.sh \
  retire_launchd_agents.sh; do
  /usr/bin/ditto "$ROOT_DIR/scripts/$script_name" "$OUTPUT_DIR/scripts/$script_name"
done
/usr/bin/ditto "$ROOT_DIR/scripts/nas/photo_steward_nas_worker.py" "$OUTPUT_DIR/scripts/nas/photo_steward_nas_worker.py"
/usr/bin/ditto "$ROOT_DIR/scripts/nas/install_synology_worker.sh" "$OUTPUT_DIR/scripts/nas/install_synology_worker.sh"

# 1. Build native Rust universal2 binaries (`opl-fs-scan` and `photo-steward-python` -> `bin/python3`),
# replacing the 127.35 MB bundled Python.framework + 63.93 MB osxphotos/PyObjC wheels.
CARGO_MANIFEST="$ROOT_DIR/native/opl-fs-scan/Cargo.toml"
CARGO_TARGET_DIR="$BUILD_SCRATCH/cargo"
typeset -a rust_triples
if [[ "${PHOTO_STEWARD_SINGLE_ARCH:-0}" == "1" ]]; then
  if [[ "$(uname -m)" == "arm64" ]]; then
    rust_triples=("aarch64-apple-darwin")
  else
    rust_triples=("x86_64-apple-darwin")
  fi
else
  rust_triples=("aarch64-apple-darwin" "x86_64-apple-darwin")
fi

for triple in "${rust_triples[@]}"; do
  cargo build \
    --manifest-path "$CARGO_MANIFEST" \
    --target-dir "$CARGO_TARGET_DIR" \
    --release \
    --target "$triple" \
    --quiet
done

stage_rust_bin() {
  local bin_name="$1"
  local dest_name="$2"
  local -a inputs=()
  for triple in "${rust_triples[@]}"; do
    local p="$CARGO_TARGET_DIR/$triple/release/$bin_name"
    [[ -x "$p" ]] || { echo "Missing Rust binary: $p" >&2; exit 1; }
    inputs+=("$p")
  done
  if (( ${#inputs[@]} == 1 )); then
    /bin/cp "${inputs[1]}" "$OUTPUT_DIR/bin/$dest_name"
  else
    /usr/bin/lipo "${inputs[@]}" -create -output "$OUTPUT_DIR/bin/$dest_name"
  fi
  /usr/bin/strip -x "$OUTPUT_DIR/bin/$dest_name" 2>/dev/null || true
  /bin/chmod 755 "$OUTPUT_DIR/bin/$dest_name"
}

stage_rust_bin "opl-fs-scan" "opl-fs-scan"
stage_rust_bin "photo-steward-python" "python3"

# 2. Build native Swift PhotoKit helper (`photo-steward-photokit`) using macOS Photos.framework (0 MB wheel bloat).
PHOTOKIT_SRC="$ROOT_DIR/app/PhotoCenterMenuBar/Sources/PhotoStewardPhotoKit/main.swift"
PHOTOKIT_PLIST="$ROOT_DIR/app/PhotoCenterMenuBar/Sources/PhotoStewardPhotoKit/Info.plist"
typeset -a swift_archs
if [[ "${PHOTO_STEWARD_SINGLE_ARCH:-0}" == "1" ]]; then
  swift_archs=("$(uname -m)")
else
  swift_archs=("arm64" "x86_64")
fi
typeset -a photokit_bins
for arch in "${swift_archs[@]}"; do
  triple="${arch}-apple-macosx13.0"
  bin_path="$BUILD_SCRATCH/photo-steward-photokit-$arch"
  /usr/bin/xcrun swiftc -O -target "$triple" \
    -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$PHOTOKIT_PLIST" \
    "$PHOTOKIT_SRC" -o "$bin_path"
  [[ -x "$bin_path" ]] || { echo "Missing PhotoKit helper ($arch): $bin_path" >&2; exit 1; }
  photokit_bins+=("$bin_path")
done
if (( ${#photokit_bins[@]} == 1 )); then
  /bin/cp "${photokit_bins[1]}" "$OUTPUT_DIR/bin/photo-steward-photokit"
else
  /usr/bin/lipo "${photokit_bins[@]}" -create -output "$OUTPUT_DIR/bin/photo-steward-photokit"
fi
/usr/bin/strip -S "$OUTPUT_DIR/bin/photo-steward-photokit"
/bin/chmod 755 "$OUTPUT_DIR/bin/photo-steward-photokit"

cat > "$OUTPUT_DIR/THIRD-PARTY-NOTICES.txt" <<'NOTICES'
Photo Steward bundles native Rust and Swift helper binaries (`opl-fs-scan`,
`photo-steward-python`, and `photo-steward-photokit`) linked against macOS
system frameworks (`Photos.framework`, `Foundation`) and open-source Rust
crates (`rayon`, `regex`, `serde`, `serde_json`, `sha2`, `unicode-normalization`,
`libc`) licensed under Apache-2.0 / MIT.

No Python.framework or osxphotos wheels are embedded in the application bundle.
NOTICES

(
  cd "$OUTPUT_DIR"
  find bin scripts skills tools opl-package.json python-runtime.json THIRD-PARTY-NOTICES.txt -type f | LC_ALL=C sort | while IFS= read -r file_path; do
    /usr/bin/shasum -a 256 "$file_path"
  done
) | /usr/bin/shasum -a 256 | /usr/bin/awk '{print $1}' > "$OUTPUT_DIR/.runtime-manifest"

print -r -- "$OUTPUT_DIR"
