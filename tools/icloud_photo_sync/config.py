from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility
    import tomli as tomllib

from .mounts import inspect_mount


APP_NAME = "Photo Steward"
OPL_SLUG = "photo-steward"
OPL_CACHE_BUNDLE_ID = "com.onepersonlab.photo-steward"
CONFIG_ENV_VAR = "PHOTO_STEWARD_CONFIG"
LEGACY_CONFIG_ENV_VAR = "ICLOUD_PHOTO_SYNC_CONFIG"
SCHEMA_VERSION = 1
SENSITIVE_KEYWORDS = {"api_key", "credential", "password", "secret", "token"}
TOP_LEVEL_KEYS = {"schema_version", "photos", "mirror", "runtime", "backup", "auto_sync", "extensions"}
TABLE_KEYS = {
    "photos": {"library_path", "database_path"},
    "mirror": {"mount_root", "photos_root", "quarantine_root", "receipts_root", "expected_filesystem"},
    "runtime": {"state_dir", "cache_dir", "state_db", "status_dir", "stage_dir"},
    "backup": {"onedrive_root"},
    "auto_sync": {
        "max_auto_delete_count",
        "max_auto_delete_bytes",
        "smb_url",
        "nas_ssh_host",
        "nas_home_path",
        "edited_root",
        "albums_root",
        "export_metadata",
        "include_edited",
        "project_albums",
    },
    "extensions": {"todo"},
    "extensions.todo": {"source_root", "target_root", "review_root"},
}

DEFAULT_CONFIG_TEMPLATE = """# Photo Steward local configuration.
#
# This file is private. Keep real paths, NAS names, user names, and all runtime
# state outside the repository. Do not put passwords, cloud tokens, or photos
# in this file; use macOS Keychain or the relevant backup tool instead.
schema_version = 1

[photos]
library_path = "~/Pictures/Photos Library.photoslibrary"
# database_path is optional. By default Photo Steward uses
# <library_path>/database/Photos.sqlite.

[mirror]
mount_root = "/Volumes/your-nas"
photos_root = "/Volumes/your-nas/Photos"
quarantine_root = "/Volumes/your-nas/PhotoSteward_Quarantine"
receipts_root = "/Volumes/your-nas/PhotoSteward_Receipts"
expected_filesystem = "smbfs"

[runtime]
state_dir = "~/Library/Application Support/OPL/state/photo-steward"
cache_dir = "~/Library/Caches/com.onepersonlab.photo-steward"
# Optional compatibility overrides for a pre-existing state layout:
# state_db = "~/Library/Application Support/Photo Steward/state/state.sqlite3"
# status_dir = "~/Library/Application Support/Photo Steward/status"
# stage_dir = "~/Library/Caches/Photo Steward/stage"

# Optional off-site backup adapter. Leave this section out when unused.
# [backup]
# onedrive_root = "~/OneDrive/Backup/PhotoSteward"

# Optional advanced extension. It is intentionally not part of the photo
# quick-start path.
# [extensions.todo]
# source_root = "~/Documents/ToDo"
# target_root = "~/Library/CloudStorage/OneDrive-Personal/ToDo"
# review_root = "~/Library/CloudStorage/OneDrive-Personal/ToDo_Review"
"""


class ConfigError(ValueError):
    """Raised when a local configuration is missing or violates the schema."""


@dataclass(frozen=True)
class PhotoStewardConfig:
    path: Path
    library_path: Path
    database_path: Path
    mount_root: Path
    photos_root: Path
    quarantine_root: Path
    receipts_root: Path
    expected_filesystem: str
    state_dir: Path
    cache_dir: Path
    state_db: Path
    status_dir: Path
    stage_dir: Path
    onedrive_root: Path | None
    todo_source_root: Path | None
    todo_target_root: Path | None
    todo_review_root: Path | None
    max_auto_delete_count: int = 30
    max_auto_delete_bytes: int = 2_147_483_648
    smb_url: str | None = None
    nas_ssh_host: str | None = None
    nas_home_path: str | None = None
    edited_root: Path | None = None
    albums_root: Path | None = None
    export_metadata: bool = True
    include_edited: bool = True
    project_albums: bool = True

    def cli_defaults(self) -> dict[str, Path | str | int | bool | None]:
        return {
            "library_path": self.library_path,
            "db_path": self.database_path,
            "nas_mount_root": self.mount_root,
            "nas_root": self.photos_root,
            "deleted_root": self.quarantine_root,
            "logs_root": self.receipts_root,
            "state_db": self.state_db,
            "status_dir": self.status_dir,
            "stage_dir": self.stage_dir,
            "folder_logs_root": self.state_dir / "folder_sync_logs",
            "google_review_logs_root": self.state_dir / "google_review_logs",
            "expected_nas_filesystem": self.expected_filesystem,
            "onedrive_root": self.onedrive_root,
            "source_root": self.todo_source_root,
            "target_root": self.todo_target_root,
            "review_root": self.todo_review_root,
            "max_auto_delete_count": self.max_auto_delete_count,
            "max_auto_delete_bytes": self.max_auto_delete_bytes,
            "smb_url": self.smb_url,
            "nas_ssh_host": self.nas_ssh_host,
            "nas_home_path": self.nas_home_path,
            "edited_root": self.edited_root,
            "albums_root": self.albums_root,
            "export_metadata": self.export_metadata,
            "include_edited": self.include_edited,
            "project_albums": self.project_albums,
        }

    def summary(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "config_path": str(self.path),
            "photos_library": str(self.library_path),
            "mirror_mount_root": str(self.mount_root),
            "mirror_photos_root": str(self.photos_root),
            "runtime_state_dir": str(self.state_dir),
            "backup_configured": self.onedrive_root is not None,
            "auto_sync_configured": self.smb_url is not None or self.edited_root is not None or self.albums_root is not None,
            "todo_extension_configured": self.todo_source_root is not None,
        }


def _opl_family_root(user_home: Path) -> Path:
    override = os.environ.get("OPL_HOME", "").strip()
    if override and user_home == Path.home():
        return Path(os.path.expanduser(override))
    return user_home / "Library" / "Application Support" / "OPL"


def opl_config_dir(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    override = os.environ.get("OPL_CONFIG_HOME", "").strip()
    if override and user_home == Path.home():
        return Path(os.path.expanduser(override)) / OPL_SLUG
    return _opl_family_root(user_home) / "config" / OPL_SLUG


def opl_state_dir(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    override = os.environ.get("OPL_STATE_HOME", "").strip()
    if override and user_home == Path.home():
        return Path(os.path.expanduser(override)) / OPL_SLUG
    return _opl_family_root(user_home) / "state" / OPL_SLUG


def opl_cache_dir(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    override = os.environ.get("OPL_CACHE_HOME", "").strip()
    if override and user_home == Path.home():
        return Path(os.path.expanduser(override)) / OPL_SLUG
    return user_home / "Library" / "Caches" / OPL_CACHE_BUNDLE_ID


def opl_logs_dir(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    override = os.environ.get("OPL_LOG_HOME", "").strip()
    if override and user_home == Path.home():
        return Path(os.path.expanduser(override)) / OPL_SLUG
    return user_home / "Library" / "Logs" / "OPL" / OPL_SLUG


def legacy_config_path(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    return user_home / "Library" / "Application Support" / APP_NAME / "config.toml"


def default_config_path(home: Path | None = None) -> Path:
    return opl_config_dir(home) / "config.toml"


def active_config_path_file(home: Path | None = None) -> Path:
    return default_config_path(home).with_name("active-config-path")


def adopt_legacy_config(home: Path | None = None) -> Path | None:
    """Losslessly migrate legacy Photo Steward/config.toml to OPL/config/photo-steward while leaving runtime/ intact."""
    canonical = default_config_path(home)
    legacy = legacy_config_path(home)
    if canonical.exists() or not legacy.is_file():
        return None
    try:
        canonical.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copy2(legacy, canonical)
        canonical.chmod(0o600)
        legacy_pointer = legacy.with_name("active-config-path")
        canonical_pointer = canonical.with_name("active-config-path")
        if legacy_pointer.is_file() and not canonical_pointer.exists():
            raw_target = legacy_pointer.read_text(encoding="utf-8").strip()
            target_str = str(canonical) if raw_target == str(legacy) else raw_target
            canonical_pointer.write_text(f"{target_str}\n", encoding="utf-8")
            canonical_pointer.chmod(0o600)
        receipt_path = canonical.with_name("migration-receipt.json")
        receipt = {
            "schemaVersion": 1,
            "slug": OPL_SLUG,
            "kind": "config",
            "sourcePaths": [str(legacy)],
            "destinationPath": str(canonical.parent),
            "migratedEntries": 1,
            "migratedBytes": canonical.stat().st_size,
            "compatibilitySymlinkCreated": False,
            "adoptedAt": datetime.now(timezone.utc).isoformat(),
        }
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        receipt_path.chmod(0o600)
        return canonical
    except OSError:
        return None


def resolve_config_path(explicit_path: Path | None = None, *, home: Path | None = None) -> Path:
    if explicit_path is not None:
        return _expand_path(explicit_path, "--config")
    for environment_name in (CONFIG_ENV_VAR, LEGACY_CONFIG_ENV_VAR):
        environment_path = os.environ.get(environment_name)
        if environment_path:
            return _expand_path(environment_path, environment_name)
    adopt_legacy_config(home)
    active_path_file = active_config_path_file(home) if home is not None else active_config_path_file()
    if active_path_file.exists():
        try:
            return _expand_path(active_path_file.read_text(encoding="utf-8"), str(active_path_file))
        except OSError as exc:
            raise ConfigError(f"cannot read active configuration path {active_path_file}: {exc}") from exc
    legacy_pointer = legacy_config_path(home).with_name("active-config-path")
    if legacy_pointer.exists():
        try:
            return _expand_path(legacy_pointer.read_text(encoding="utf-8"), str(legacy_pointer))
        except OSError as exc:
            raise ConfigError(f"cannot read active configuration path {legacy_pointer}: {exc}") from exc
    canonical = default_config_path(home) if home is not None else default_config_path()
    if canonical.exists():
        return canonical
    legacy = legacy_config_path(home)
    if legacy.exists():
        return legacy
    return canonical


def activate_config(path: Path) -> Path:
    resolved_config_path = _expand_path(path, "config path")
    pointer_path = active_config_path_file()
    pointer_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pointer_path.write_text(f"{resolved_config_path}\n", encoding="utf-8")
    pointer_path.chmod(0o600)
    return pointer_path


def write_default_config(path: Path, *, force: bool = False) -> Path:
    resolved_path = _expand_path(path, "config path")
    if resolved_path.exists() and not force:
        raise ConfigError(f"configuration already exists: {resolved_path}; use --force to replace it")
    resolved_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    resolved_path.write_text(DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")
    resolved_path.chmod(0o600)
    return resolved_path


def write_setup_config(
    path: Path,
    *,
    library_path: Path,
    nas_photos_path: Path,
    force: bool = False,
    mount_probe=None,
) -> Path:
    """Create the minimal private profile used by the first-run App wizard."""
    resolved_path = _expand_path(path, "config path")
    library = _expand_path(library_path, "photos library")
    nas_photos = _expand_path(nas_photos_path, "NAS photos directory")
    if not library.exists() or not library.is_dir():
        raise ConfigError(f"Photos library is not a readable directory: {library}")
    if not nas_photos.exists() or not nas_photos.is_dir():
        raise ConfigError(f"NAS photos directory is not a readable directory: {nas_photos}")

    probe = mount_probe or inspect_mount
    try:
        mount = probe(
            nas_photos,
            expected_filesystems=(),
            require_writable=True,
        )
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"NAS directory setup check failed: {exc}") from exc

    mount_root = Path(mount["mount_point"])
    expected_filesystem = str(mount["filesystem"])
    _ensure_within_mount(nas_photos, mount_root, "mirror.photos_root")
    quarantine_root = mount_root / "PhotoSteward_Quarantine"
    receipts_root = mount_root / "PhotoSteward_Receipts"
    canonical_default = default_config_path()
    if resolved_path == canonical_default:
        state_dir = opl_state_dir()
        cache_dir = opl_cache_dir()
    else:
        state_dir = resolved_path.parent / "state"
        cache_dir = opl_cache_dir()
    payload = f"""# Photo Steward local configuration.
# Generated by the Photo Steward first-run setup wizard.
schema_version = 1

[photos]
library_path = {_toml_string(library)}

[mirror]
mount_root = {_toml_string(mount_root)}
photos_root = {_toml_string(nas_photos)}
quarantine_root = {_toml_string(quarantine_root)}
receipts_root = {_toml_string(receipts_root)}
expected_filesystem = {_toml_string(expected_filesystem)}

[runtime]
state_dir = {_toml_string(state_dir)}
cache_dir = {_toml_string(cache_dir)}
"""
    if resolved_path.exists() and not force:
        raise ConfigError(f"configuration already exists: {resolved_path}; use --force to replace it")
    resolved_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    resolved_path.write_text(payload, encoding="utf-8")
    resolved_path.chmod(0o600)
    activate_config(resolved_path)
    return resolved_path


def _toml_string(value: Path | str) -> str:
    # JSON string escaping is valid for the basic TOML string form.
    import json

    return json.dumps(str(value), ensure_ascii=False)


def load_config(path: Path) -> PhotoStewardConfig:
    resolved_path = _expand_path(path, "config path")
    if not resolved_path.exists():
        raise ConfigError(
            f"configuration not found: {resolved_path}; run 'icloud-photo-sync config init' first"
        )
    if not resolved_path.is_file():
        raise ConfigError(f"configuration is not a file: {resolved_path}")

    try:
        payload = tomllib.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read configuration {resolved_path}: {exc}") from exc

    _validate_no_secrets(payload)
    _validate_known_keys(payload, TOP_LEVEL_KEYS, "root")
    schema_version = payload.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        raise ConfigError(f"unsupported schema_version {schema_version!r}; expected {SCHEMA_VERSION}")

    photos = _table(payload, "photos")
    mirror = _table(payload, "mirror")
    runtime = _table(payload, "runtime")
    backup = _optional_table(payload, "backup")
    auto_sync = _optional_table(payload, "auto_sync")
    extensions = _optional_table(payload, "extensions")
    todo = _optional_table(extensions, "todo") if extensions is not None else None
    _validate_known_keys(photos, TABLE_KEYS["photos"], "photos")
    _validate_known_keys(mirror, TABLE_KEYS["mirror"], "mirror")
    _validate_known_keys(runtime, TABLE_KEYS["runtime"], "runtime")
    if backup is not None:
        _validate_known_keys(backup, TABLE_KEYS["backup"], "backup")
    if auto_sync is not None:
        _validate_known_keys(auto_sync, TABLE_KEYS["auto_sync"], "auto_sync")
    if extensions is not None:
        _validate_known_keys(extensions, TABLE_KEYS["extensions"], "extensions")
    if todo is not None:
        _validate_known_keys(todo, TABLE_KEYS["extensions.todo"], "extensions.todo")

    library_path = _path_value(photos, "library_path", "photos.library_path")
    database_path = _optional_path_value(photos, "database_path", "photos.database_path")
    if database_path is None:
        database_path = library_path / "database" / "Photos.sqlite"

    mount_root = _path_value(mirror, "mount_root", "mirror.mount_root")
    photos_root = _path_value(mirror, "photos_root", "mirror.photos_root")
    quarantine_root = _path_value(mirror, "quarantine_root", "mirror.quarantine_root")
    receipts_root = _path_value(mirror, "receipts_root", "mirror.receipts_root")
    expected_filesystem = _string_value(mirror, "expected_filesystem", "mirror.expected_filesystem")
    _ensure_within_mount(photos_root, mount_root, "mirror.photos_root")
    _ensure_within_mount(quarantine_root, mount_root, "mirror.quarantine_root")
    _ensure_within_mount(receipts_root, mount_root, "mirror.receipts_root")

    state_dir = _path_value(runtime, "state_dir", "runtime.state_dir")
    cache_dir = _path_value(runtime, "cache_dir", "runtime.cache_dir")
    state_db = _optional_path_value(runtime, "state_db", "runtime.state_db") or state_dir / "state.sqlite3"
    status_dir = _optional_path_value(runtime, "status_dir", "runtime.status_dir") or state_dir / "status"
    stage_dir = _optional_path_value(runtime, "stage_dir", "runtime.stage_dir") or cache_dir / "stage"

    onedrive_root = None
    if backup is not None and "onedrive_root" in backup:
        onedrive_root = _path_value(backup, "onedrive_root", "backup.onedrive_root")

    todo_source_root = todo_target_root = todo_review_root = None
    if todo is not None:
        todo_source_root = _path_value(todo, "source_root", "extensions.todo.source_root")
        todo_target_root = _path_value(todo, "target_root", "extensions.todo.target_root")
        todo_review_root = _path_value(todo, "review_root", "extensions.todo.review_root")

    max_auto_delete_count = 30
    max_auto_delete_bytes = 2_147_483_648
    smb_url: str | None = None
    nas_ssh_host: str | None = None
    nas_home_path: str | None = None
    edited_root: Path | None = None
    albums_root: Path | None = None
    export_metadata = True
    include_edited = True
    project_albums = True
    if auto_sync is not None:
        if "max_auto_delete_count" in auto_sync:
            val = auto_sync["max_auto_delete_count"]
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise ConfigError("auto_sync.max_auto_delete_count must be a non-negative integer")
            max_auto_delete_count = val
        if "max_auto_delete_bytes" in auto_sync:
            val = auto_sync["max_auto_delete_bytes"]
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise ConfigError("auto_sync.max_auto_delete_bytes must be a non-negative integer")
            max_auto_delete_bytes = val
        if "smb_url" in auto_sync:
            smb_url = _validate_smb_url(_string_value(auto_sync, "smb_url", "auto_sync.smb_url"))
        if "nas_ssh_host" in auto_sync:
            nas_ssh_host = _string_value(auto_sync, "nas_ssh_host", "auto_sync.nas_ssh_host")
        if "nas_home_path" in auto_sync:
            nas_home_path = _string_value(auto_sync, "nas_home_path", "auto_sync.nas_home_path")
        if "edited_root" in auto_sync:
            edited_root = _path_value(auto_sync, "edited_root", "auto_sync.edited_root")
            _ensure_within_mount(edited_root, mount_root, "auto_sync.edited_root")
        if "albums_root" in auto_sync:
            albums_root = _path_value(auto_sync, "albums_root", "auto_sync.albums_root")
            _ensure_within_mount(albums_root, mount_root, "auto_sync.albums_root")
        for bool_key in ("export_metadata", "include_edited", "project_albums"):
            if bool_key in auto_sync and not isinstance(auto_sync[bool_key], bool):
                raise ConfigError(f"auto_sync.{bool_key} must be a boolean")
        export_metadata = bool(auto_sync.get("export_metadata", True))
        include_edited = bool(auto_sync.get("include_edited", True))
        project_albums = bool(auto_sync.get("project_albums", True))

    return PhotoStewardConfig(
        path=resolved_path,
        library_path=library_path,
        database_path=database_path,
        mount_root=mount_root,
        photos_root=photos_root,
        quarantine_root=quarantine_root,
        receipts_root=receipts_root,
        expected_filesystem=expected_filesystem,
        state_dir=state_dir,
        cache_dir=cache_dir,
        state_db=state_db,
        status_dir=status_dir,
        stage_dir=stage_dir,
        onedrive_root=onedrive_root,
        todo_source_root=todo_source_root,
        todo_target_root=todo_target_root,
        todo_review_root=todo_review_root,
        max_auto_delete_count=max_auto_delete_count,
        max_auto_delete_bytes=max_auto_delete_bytes,
        smb_url=smb_url,
        nas_ssh_host=nas_ssh_host,
        nas_home_path=nas_home_path,
        edited_root=edited_root,
        albums_root=albums_root,
        export_metadata=export_metadata,
        include_edited=include_edited,
        project_albums=project_albums,
    )


def _table(payload: dict[str, Any], name: str) -> dict[str, Any]:
    value = payload.get(name)
    if not isinstance(value, dict):
        raise ConfigError(f"missing table [{name}]")
    return value


def _optional_table(payload: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    if payload is None:
        return None
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _string_value(table: dict[str, Any], key: str, label: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} must be a non-empty string")
    return value.strip()


def _path_value(table: dict[str, Any], key: str, label: str) -> Path:
    return _expand_path(_string_value(table, key, label), label)


def _optional_path_value(table: dict[str, Any], key: str, label: str) -> Path | None:
    if key not in table:
        return None
    return _path_value(table, key, label)


def _expand_path(value: str | Path, label: str) -> Path:
    raw_value = str(value).strip()
    if not raw_value:
        raise ConfigError(f"{label} must not be empty")
    if "<" in raw_value or ">" in raw_value:
        raise ConfigError(f"{label} still contains a template placeholder")
    expanded = os.path.expandvars(os.path.expanduser(raw_value))
    path = Path(expanded)
    if not path.is_absolute():
        raise ConfigError(f"{label} must be an absolute path")
    return path


def _ensure_within_mount(path: Path, mount_root: Path, label: str) -> None:
    try:
        path.relative_to(mount_root)
    except ValueError as exc:
        raise ConfigError(f"{label} must be below mirror.mount_root ({mount_root})") from exc


def _validate_no_secrets(value: Any, path: tuple[str, ...] = ()) -> None:
    if isinstance(value, dict):
        for key, nested_value in value.items():
            normalized_key = key.lower()
            if normalized_key in SENSITIVE_KEYWORDS:
                raise ConfigError(
                    f"{'.'.join((*path, key))} must not be stored in config.toml; use Keychain or the adapter's own store"
                )
            _validate_no_secrets(nested_value, (*path, key))


def _validate_smb_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url)
    if parsed.scheme.lower() != "smb" or not parsed.hostname:
        raise ConfigError("auto_sync.smb_url must start with smb:// and include a host")
    if parsed.password is not None:
        raise ConfigError("auto_sync.smb_url must not contain a password; store SMB credentials in Keychain")
    return raw_url


def _validate_known_keys(table: dict[str, Any], allowed_keys: set[str], label: str) -> None:
    unknown_keys = sorted(set(table) - allowed_keys)
    if unknown_keys:
        raise ConfigError(f"unknown key(s) in [{label}]: {', '.join(unknown_keys)}")
