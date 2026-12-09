#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TMP_HOME="$(mktemp -d)"
trap 'rm -rf "$TMP_HOME"' EXIT

HOME="$TMP_HOME" CODEX_HOME="$TMP_HOME/.codex" "$ROOT_DIR/scripts/install_local.sh" >/dev/null

[[ -x "$TMP_HOME/.local/bin/photo-steward" ]]
[[ -x "$TMP_HOME/.local/bin/icloud-photo-sync" ]]
[[ "$(readlink "$TMP_HOME/Library/Application Support/Photo Steward/runtime/current")" == "$ROOT_DIR" ]]
[[ -L "$TMP_HOME/.codex/skills/photo-steward" ]]
[[ "$(readlink "$TMP_HOME/.codex/skills/photo-steward")" == "$TMP_HOME/Library/Application Support/Photo Steward/runtime/current/skills/photo-steward" ]]
[[ ! -e "$TMP_HOME/.codex/skills/icloud-photo-center" ]]

CONFIG_PATH="$TMP_HOME/Library/Application Support/OPL/config/photo-steward/config.toml"
[[ -f "$CONFIG_PATH" ]]
[[ "$(stat -f '%Lp' "$CONFIG_PATH")" == "600" ]]
[[ -f "$TMP_HOME/Library/Application Support/OPL/config/photo-steward/active-config-path" ]]
print -r -- "# existing-config-sentinel" >> "$CONFIG_PATH"
HOME="$TMP_HOME" CODEX_HOME="$TMP_HOME/.codex" "$ROOT_DIR/scripts/install_local.sh" >/dev/null
grep -Fq '# existing-config-sentinel' "$CONFIG_PATH"

print "install_local: primary CLI, legacy CLI wrapper, Skill, and private config installed"
