#!/usr/bin/env python3
"""Synchronize or check Photo Steward version surfaces and TCC/Sparkle contracts."""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import plistlib
import re
import sys

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[1]
PYPROJECT_PATH = ROOT / "pyproject.toml"
OPL_PACKAGE_PATH = ROOT / "opl-package.json"
INFO_PLIST_PATH = ROOT / "app/PhotoCenterMenuBar/Info.plist"
UV_LOCK_PATH = ROOT / "uv.lock"

EXPECTED_BUNDLE_ID = "com.photosteward.photo-center"
EXPECTED_EXECUTABLE = "PhotoCenterMenuBar"
EXPECTED_FEED_URL = "/".join([
    "https:",
    "",
    "github.com",
    "gaofeng21cn",
    "photo-steward",
    "releases",
    "latest",
    "download",
    "appcast.xml",
])
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def read_canonical_version() -> str:
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    version = str(data.get("project", {}).get("version", "")).strip()
    if not SEMVER_RE.match(version):
        raise SystemExit(f"Invalid canonical version {version!r} in pyproject.toml")
    return version


def sync_or_check(*, target_version: str | None, check_only: bool) -> int:
    version = target_version.strip() if target_version else read_canonical_version()
    if not SEMVER_RE.match(version):
        print(f"Invalid version {version!r}; expected X.Y.Z", file=sys.stderr)
        return 1

    mismatches: list[str] = []
    updated: list[str] = []

    # 1. pyproject.toml
    pyproject_text = PYPROJECT_PATH.read_text(encoding="utf-8")
    next_pyproject, count = re.subn(
        r'(?m)^(version\s*=\s*")([^"]+)(")',
        rf"\g<1>{version}\g<3>",
        pyproject_text,
        count=1,
    )
    if count != 1:
        raise SystemExit("pyproject.toml missing project.version")
    if next_pyproject != pyproject_text:
        if check_only:
            mismatches.append("pyproject.toml")
        else:
            PYPROJECT_PATH.write_text(next_pyproject, encoding="utf-8")
            updated.append("pyproject.toml")

    # 2. opl-package.json
    pkg_text = OPL_PACKAGE_PATH.read_text(encoding="utf-8")
    pkg_doc = json.loads(pkg_text)
    if pkg_doc.get("identity", {}).get("version") != version:
        if check_only:
            mismatches.append("opl-package.json")
        else:
            pkg_doc["identity"]["version"] = version
            OPL_PACKAGE_PATH.write_text(
                json.dumps(pkg_doc, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            updated.append("opl-package.json")

    # 3. app/PhotoCenterMenuBar/Info.plist + TCC & Sparkle redlines
    plist_text = INFO_PLIST_PATH.read_text(encoding="utf-8")
    plist_doc = plistlib.loads(plist_text.encode("utf-8"))
    if plist_doc.get("CFBundleIdentifier") != EXPECTED_BUNDLE_ID:
        print(
            f"TCC REDLINE VIOLATION: Info.plist CFBundleIdentifier must stay {EXPECTED_BUNDLE_ID!r}",
            file=sys.stderr,
        )
        return 1
    if plist_doc.get("CFBundleExecutable") != EXPECTED_EXECUTABLE:
        print(
            f"Info.plist CFBundleExecutable must stay {EXPECTED_EXECUTABLE!r}",
            file=sys.stderr,
        )
        return 1
    if plist_doc.get("SUFeedURL") != EXPECTED_FEED_URL:
        print(f"Info.plist SUFeedURL must equal {EXPECTED_FEED_URL!r}", file=sys.stderr)
        return 1
    pub_key = str(plist_doc.get("SUPublicEDKey", "")).strip()
    if len(base64.b64decode(pub_key, validate=True)) != 32:
        print("Info.plist SUPublicEDKey must decode to 32 bytes", file=sys.stderr)
        return 1

    if plist_doc.get("CFBundleShortVersionString") != version:
        if check_only:
            mismatches.append("app/PhotoCenterMenuBar/Info.plist")
        else:
            next_plist = re.sub(
                r"(<key>CFBundleShortVersionString</key>\s*<string>)([^<]*)(</string>)",
                rf"\g<1>{version}\g<3>",
                plist_text,
                count=1,
            )
            INFO_PLIST_PATH.write_text(next_plist, encoding="utf-8")
            updated.append("app/PhotoCenterMenuBar/Info.plist")

    # 4. uv.lock (if present)
    if UV_LOCK_PATH.is_file():
        lock_text = UV_LOCK_PATH.read_text(encoding="utf-8")
        next_lock = re.sub(
            r'(name\s*=\s*"photo-steward"\nversion\s*=\s*")([^"]+)(")',
            rf"\g<1>{version}\g<3>",
            lock_text,
            count=1,
        )
        if next_lock != lock_text:
            if check_only:
                mismatches.append("uv.lock")
            else:
                UV_LOCK_PATH.write_text(next_lock, encoding="utf-8")
                updated.append("uv.lock")

    if check_only:
        if mismatches:
            print(
                f"Version drift detected against {version}: {', '.join(mismatches)}",
                file=sys.stderr,
            )
            return 1
        print(f"Photo Steward version & contract check passed ({version}, bundle={EXPECTED_BUNDLE_ID}).")
        return 0

    if updated:
        print(f"Synchronized Photo Steward {version} across: {', '.join(updated)}")
    else:
        print(f"All Photo Steward surfaces already synchronized to {version}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify all version surfaces match without writing")
    parser.add_argument("--set", dest="target_version", help="Explicitly set version X.Y.Z across all surfaces")
    args = parser.parse_args(argv)
    return sync_or_check(target_version=args.target_version, check_only=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
