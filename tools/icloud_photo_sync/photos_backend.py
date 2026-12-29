from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable


MEDIA_TYPE_IMAGE = 1
MEDIA_TYPE_VIDEO = 2
MEDIA_SUBTYPE_PHOTO_LIVE = 8

RESOURCE_TYPE_PHOTO = 1
RESOURCE_TYPE_VIDEO = 2
RESOURCE_TYPE_PAIRED_VIDEO = 9

COREDATA_EPOCH_OFFSET = 978307200.0
_IMAGE_RENDER_EXTS = {".jpeg", ".jpg", ".heic", ".png", ".tif", ".tiff", ".webp"}
_VIDEO_RENDER_EXTS = {".mov", ".mp4", ".m4v"}


@dataclass(frozen=True)
class PhotosResourceDescriptor:
    asset_local_identifier: str
    asset_uuid: str
    media_type: int
    media_subtypes: int
    creation_date: str | None
    modification_date: str | None
    resource_index: int
    resource_type: int
    original_filename: str
    uniform_type_identifier: str | None
    file_size: int | None
    local_path: str | None = None

    @property
    def resource_key(self) -> str:
        return f"{self.asset_uuid}:{self.resource_index}:{self.original_filename}"


class PhotosAuthorizationError(RuntimeError):
    """Raised when macOS Photos / PhotoKit access is denied or unavailable."""


def _is_authorization_error(exc: BaseException) -> bool:
    if isinstance(exc, (PermissionError, PhotosAuthorizationError)):
        return True
    if type(exc).__name__ == "PhotoKitAuthError":
        return True
    message = str(exc).lower()
    markers = (
        "authorization denied",
        "authorization unavailable",
        "not authorized",
        "operation not permitted",
        "permission denied",
        "could not get authoriz",
    )
    return any(marker in message for marker in markers)


def _normalize_authorization_error(exc: BaseException) -> RuntimeError:
    if isinstance(exc, PhotosAuthorizationError):
        return exc
    if _is_authorization_error(exc):
        return PhotosAuthorizationError(f"photos authorization unavailable: {exc}")
    if isinstance(exc, RuntimeError):
        return exc
    return RuntimeError(str(exc))


def _iso_datetime(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if value.tzinfo is not None:
        return value.astimezone().isoformat()
    return value.isoformat()


def _existing_file(raw_path: str | Path | None) -> str | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    try:
        if candidate.is_file():
            return str(candidate)
    except OSError:
        return None
    return None


def _resolve_file_size(local_path: str | None, reported_size: int | None) -> int | None:
    if local_path:
        try:
            return Path(local_path).stat().st_size
        except OSError:
            pass
    if isinstance(reported_size, int) and reported_size >= 0:
        return reported_size
    return None


def _live_video_filename(still_original_filename: str) -> str:
    stem = Path(still_original_filename).stem or still_original_filename
    return f"{stem}.MOV"


def _is_video_path(path: Path) -> bool:
    return path.suffix.lower() in {".mov", ".mp4", ".m4v"}


def resolve_photokit_helper_bin() -> str | None:
    if os.environ.get("PHOTO_STEWARD_PHOTOKIT_DISABLE", "").strip().lower() in {"1", "true", "yes"}:
        return None
    repo_root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    explicit = os.environ.get("PHOTO_STEWARD_PHOTOKIT_BIN", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    runtime_root = os.environ.get("PHOTO_STEWARD_RUNTIME_ROOT", "").strip()
    if runtime_root:
        candidates.append(Path(runtime_root).expanduser() / "bin" / "photo-steward-photokit")
    candidates.extend(
        [
            repo_root / "bin" / "photo-steward-photokit",
            repo_root / "app" / "PhotoCenterMenuBar" / ".build" / "release" / "photo-steward-photokit",
            repo_root / "app" / "PhotoCenterMenuBar" / ".build" / "debug" / "photo-steward-photokit",
        ]
    )
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


class NativePhotoKitBackend:
    """Zero-wheel macOS Photos backend powered by native Swift PhotoKit helper."""

    def __init__(self, helper_bin: str | Path) -> None:
        self.helper_bin = str(helper_bin)

    def list_resources(self) -> list[PhotosResourceDescriptor]:
        try:
            proc = subprocess.run(
                [self.helper_bin, "list"],
                check=False,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise _normalize_authorization_error(RuntimeError(f"photo-steward-photokit list failed: {exc}")) from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            raise _normalize_authorization_error(RuntimeError(detail))

        try:
            rows = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSON from photo-steward-photokit list: {exc}") from exc

        descriptors: list[PhotosResourceDescriptor] = []
        for row in rows:
            local_path = _existing_file(row.get("local_path"))
            reported_size = row.get("file_size")
            size_int = int(reported_size) if isinstance(reported_size, int) else None
            descriptors.append(
                PhotosResourceDescriptor(
                    asset_local_identifier=str(row["asset_local_identifier"]),
                    asset_uuid=str(row["asset_uuid"]),
                    media_type=int(row["media_type"]),
                    media_subtypes=int(row["media_subtypes"]),
                    creation_date=row.get("creation_date"),
                    modification_date=row.get("modification_date"),
                    resource_index=int(row["resource_index"]),
                    resource_type=int(row["resource_type"]),
                    original_filename=str(row["original_filename"]),
                    uniform_type_identifier=row.get("uniform_type_identifier"),
                    file_size=_resolve_file_size(local_path, size_int),
                    local_path=local_path,
                )
            )
        return descriptors

    def export_resources_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        payload = json.dumps(
            [
                {
                    "request_id": str(req["request_id"]),
                    "asset_local_identifier": str(req["asset_local_identifier"]),
                    "resource_index": int(req["resource_index"]),
                    "output_path": str(req["output_path"]),
                }
                for req in requests
            ],
            ensure_ascii=False,
        )
        timeout_secs = max(300, min(3600, 120 * len(requests)))
        try:
            proc = subprocess.run(
                [self.helper_bin, "export-batch"],
                input=payload,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_secs,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise _normalize_authorization_error(RuntimeError(f"photo-steward-photokit export-batch failed: {exc}")) from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            raise _normalize_authorization_error(RuntimeError(detail))

        try:
            parsed = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSON from photo-steward-photokit export-batch: {exc}") from exc

        results: dict[str, dict] = {}
        for req in requests:
            rid = str(req["request_id"])
            item = parsed.get(rid) or {}
            err = item.get("error")
            if isinstance(err, str) and _is_authorization_error(RuntimeError(err)):
                raise _normalize_authorization_error(RuntimeError(err))
            results[rid] = {
                "request_id": rid,
                "output_path": item.get("output_path"),
                "error": err,
            }
        return results

    def export_resource(self, asset_local_identifier: str, resource_index: int, output_path: Path) -> Path:
        if resource_index not in (0, 1):
            raise RuntimeError(f"resource index out of range: {resource_index}")
        output_path = Path(output_path)
        batch = self.export_resources_batch(
            [
                {
                    "request_id": "single",
                    "asset_local_identifier": asset_local_identifier,
                    "resource_index": resource_index,
                    "output_path": str(output_path),
                }
            ]
        )
        outcome = batch.get("single") or {}
        if outcome.get("error"):
            raise _normalize_authorization_error(RuntimeError(str(outcome["error"])))
        resolved = Path(outcome.get("output_path") or output_path)
        if not resolved.is_file():
            raise RuntimeError(f"exported file missing: {resolved}")
        return resolved

    def list_metadata(self) -> dict[str, Any]:
        try:
            proc = subprocess.run(
                [self.helper_bin, "list-metadata"],
                check=False,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise _normalize_authorization_error(RuntimeError(f"photo-steward-photokit list-metadata failed: {exc}")) from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            raise _normalize_authorization_error(RuntimeError(detail))

        try:
            parsed = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSON from photo-steward-photokit list-metadata: {exc}") from exc
        if not isinstance(parsed, dict):
            return {"assets": {}, "albums": []}
        return {
            "assets": parsed.get("assets") if isinstance(parsed.get("assets"), dict) else {},
            "albums": parsed.get("albums") if isinstance(parsed.get("albums"), list) else [],
        }

    def export_edited_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        payload = json.dumps(
            [
                {
                    "request_id": str(req["request_id"]),
                    "asset_local_identifier": str(req["asset_local_identifier"]),
                    "output_path": str(req["output_path"]),
                }
                for req in requests
            ],
            ensure_ascii=False,
        )
        timeout_secs = max(300, min(3600, 120 * len(requests)))
        try:
            proc = subprocess.run(
                [self.helper_bin, "export-edited-batch"],
                input=payload,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_secs,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise _normalize_authorization_error(
                RuntimeError(f"photo-steward-photokit export-edited-batch failed: {exc}")
            ) from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            raise _normalize_authorization_error(RuntimeError(detail))

        try:
            parsed = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSON from photo-steward-photokit export-edited-batch: {exc}") from exc

        results: dict[str, dict] = {}
        for req in requests:
            rid = str(req["request_id"])
            item = parsed.get(rid) or {}
            err = item.get("error")
            if isinstance(err, str) and _is_authorization_error(RuntimeError(err)):
                raise _normalize_authorization_error(RuntimeError(err))
            results[rid] = {
                "request_id": rid,
                "output_path": item.get("output_path"),
                "error": err,
            }
        return results


def _coredata_ts_to_iso(value: float | int | None) -> str | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if numeric == 0.0:
        return None
    try:
        dt = datetime.fromtimestamp(numeric + COREDATA_EPOCH_OFFSET, tz=timezone.utc).astimezone()
        return dt.replace(microsecond=0).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _atomic_copy_file(source: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(source, tmp)
        with tmp.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, destination)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return destination


class SQLitePhotosBackend:
    """Zero-wheel read-only Photos.sqlite + originals/ + resources/renders/ backend.

    Avoids macOS TCC PhotoKit prompts when files are already materialized locally,
    while delegating cloud-only assets or missing renders to an optional PhotoKit fallback.
    """

    def __init__(
        self,
        library_path: Path,
        db_path: Path | None = None,
        *,
        fallback_exporter: NativePhotoKitBackend | None = None,
    ) -> None:
        self.library_path = Path(library_path).expanduser()
        self.db_path = (
            Path(db_path).expanduser()
            if db_path is not None
            else self.library_path / "database" / "Photos.sqlite"
        )
        self.originals_root = self.library_path / "originals"
        self.renders_root = self.library_path / "resources" / "renders"
        self.fallback_exporter = fallback_exporter

    def _connect(self) -> sqlite3.Connection:
        resolved = self.db_path.resolve(strict=False)
        return sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True, timeout=5.0)

    def _fetch_asset_rows(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            asset_table = "ZASSET" if "ZASSET" in tables else ("ZGENERICASSET" if "ZGENERICASSET" in tables else "")
            if not asset_table:
                return []
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({asset_table})").fetchall()}
            if not {"Z_PK", "ZUUID"}.issubset(cols):
                return []

            def col_or(name: str, default_sql: str) -> str:
                return f"a.{name}" if name in cols else default_sql

            attr_join = ""
            orig_fn_expr = "NULL"
            orig_size_expr = "NULL"
            if "ZADDITIONALASSETATTRIBUTES" in tables:
                attr_cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(ZADDITIONALASSETATTRIBUTES)").fetchall()
                }
                if "ZASSET" in attr_cols:
                    attr_join = "LEFT JOIN ZADDITIONALASSETATTRIBUTES aa ON aa.ZASSET = a.Z_PK"
                    if "ZORIGINALFILENAME" in attr_cols:
                        orig_fn_expr = "aa.ZORIGINALFILENAME"
                    if "ZORIGINALFILESIZE" in attr_cols:
                        orig_size_expr = "aa.ZORIGINALFILESIZE"

            where_parts = ["a.ZUUID IS NOT NULL"]
            if "ZTRASHEDSTATE" in cols:
                where_parts.append("COALESCE(a.ZTRASHEDSTATE, 0) = 0")
            if "ZHIDDEN" in cols:
                where_parts.append("COALESCE(a.ZHIDDEN, 0) = 0")
            if "ZVISIBILITYSTATE" in cols:
                where_parts.append("COALESCE(a.ZVISIBILITYSTATE, 0) = 0")
            if "ZBUNDLESCOPE" in cols:
                where_parts.append("COALESCE(a.ZBUNDLESCOPE, 0) = 0")
            if "ZKIND" in cols:
                where_parts.append("a.ZKIND IN (0, 1)")

            sql = f"""
                SELECT
                    a.ZUUID,
                    {col_or('ZDIRECTORY', 'NULL')},
                    {col_or('ZFILENAME', 'NULL')},
                    {col_or('ZKIND', '0')},
                    {col_or('ZKINDSUBTYPE', '0')},
                    {col_or('ZDATECREATED', 'NULL')},
                    {col_or('ZMODIFICATIONDATE', 'NULL')},
                    {col_or('ZADJUSTMENTSSTATE', '0')},
                    {col_or('ZFAVORITE', '0')},
                    {col_or('ZLATITUDE', 'NULL')},
                    {col_or('ZLONGITUDE', 'NULL')},
                    {orig_fn_expr},
                    {orig_size_expr}
                FROM {asset_table} a
                {attr_join}
                WHERE {' AND '.join(where_parts)}
                ORDER BY a.ZUUID
            """
            rows: list[dict[str, Any]] = []
            for row in conn.execute(sql).fetchall():
                rows.append(
                    {
                        "uuid": str(row[0]),
                        "zdir": str(row[1]) if row[1] is not None else "",
                        "zfilename": str(row[2]) if row[2] is not None else "",
                        "zkind": int(row[3] or 0),
                        "zkindsubtype": int(row[4] or 0),
                        "date_created": row[5],
                        "date_modified": row[6],
                        "adjustments_state": int(row[7] or 0),
                        "is_favorite": bool(row[8]),
                        "latitude": float(row[9]) if isinstance(row[9], (int, float)) and abs(float(row[9])) <= 90.0 and float(row[9]) != -180.0 else None,
                        "longitude": float(row[10]) if isinstance(row[10], (int, float)) and abs(float(row[10])) <= 180.0 and float(row[10]) != -180.0 else None,
                        "original_filename": str(row[11]) if row[11] else "",
                        "original_filesize": int(row[12]) if isinstance(row[12], int) and row[12] >= 0 else None,
                    }
                )
            return rows
        finally:
            conn.close()

    def _find_original_path(self, zdir: str, zfilename: str) -> str | None:
        if not zdir or not zfilename:
            return None
        return _existing_file(self.originals_root / zdir / zfilename)

    def _find_paired_live_video(self, zdir: str, uuid: str, zfilename: str) -> str | None:
        if not zdir:
            return None
        bucket = self.originals_root / zdir
        if not bucket.is_dir():
            return None
        stem = Path(zfilename).stem if zfilename else uuid
        candidates = [
            f"{uuid}_3.mov",
            f"{uuid}_3.MOV",
            f"{stem}_3.mov",
            f"{stem}_3.MOV",
            f"{stem}.mov",
            f"{stem}.MOV",
        ]
        for name in candidates:
            hit = _existing_file(bucket / name)
            if hit is not None:
                return hit
        return None

    def _find_local_render(self, zdir: str, uuid: str, zkind: int) -> str | None:
        if not zdir or not uuid:
            return None
        bucket = self.renders_root / zdir
        if not bucket.is_dir():
            return None
        is_video = zkind == 1
        allowed_exts = _VIDEO_RENDER_EXTS if is_video else _IMAGE_RENDER_EXTS
        preferred_prefix = f"{uuid}_2_0_a." if is_video else f"{uuid}_1_201_a."
        fallback_prefix = f"{uuid}_2_" if is_video else f"{uuid}_1_"
        matches = sorted(
            p for p in bucket.iterdir()
            if p.is_file()
            and p.name.startswith(uuid)
            and p.suffix.lower() in allowed_exts
        )
        for p in matches:
            if p.name.startswith(preferred_prefix):
                return str(p)
        for p in matches:
            if p.name.startswith(fallback_prefix):
                return str(p)
        return None

    def list_resources(self) -> list[PhotosResourceDescriptor]:
        descriptors: list[PhotosResourceDescriptor] = []
        for row in self._fetch_asset_rows():
            uuid = row["uuid"]
            local_id = f"{uuid}/L0/001"
            zdir = row["zdir"]
            zfilename = row["zfilename"]
            orig_filename = row["original_filename"] or zfilename or f"{uuid}.bin"
            creation_date = _coredata_ts_to_iso(row["date_created"])
            modification_date = _coredata_ts_to_iso(row["date_modified"])
            local_primary = self._find_original_path(zdir, zfilename)
            primary_size = _resolve_file_size(local_primary, row["original_filesize"])

            if row["zkind"] == 1:
                descriptors.append(
                    PhotosResourceDescriptor(
                        asset_local_identifier=local_id,
                        asset_uuid=uuid,
                        media_type=MEDIA_TYPE_VIDEO,
                        media_subtypes=0,
                        creation_date=creation_date,
                        modification_date=modification_date,
                        resource_index=0,
                        resource_type=RESOURCE_TYPE_VIDEO,
                        original_filename=orig_filename,
                        uniform_type_identifier=None,
                        file_size=primary_size,
                        local_path=local_primary,
                    )
                )
                continue

            is_live = row["zkindsubtype"] == 2
            subtypes = MEDIA_SUBTYPE_PHOTO_LIVE if is_live else 0
            descriptors.append(
                PhotosResourceDescriptor(
                    asset_local_identifier=local_id,
                    asset_uuid=uuid,
                    media_type=MEDIA_TYPE_IMAGE,
                    media_subtypes=subtypes,
                    creation_date=creation_date,
                    modification_date=modification_date,
                    resource_index=0,
                    resource_type=RESOURCE_TYPE_PHOTO,
                    original_filename=orig_filename,
                    uniform_type_identifier=None,
                    file_size=primary_size,
                    local_path=local_primary,
                )
            )
            if is_live:
                paired_path = self._find_paired_live_video(zdir, uuid, zfilename)
                if paired_path is not None:
                    descriptors.append(
                        PhotosResourceDescriptor(
                            asset_local_identifier=local_id,
                            asset_uuid=uuid,
                            media_type=MEDIA_TYPE_IMAGE,
                            media_subtypes=MEDIA_SUBTYPE_PHOTO_LIVE,
                            creation_date=creation_date,
                            modification_date=modification_date,
                            resource_index=1,
                            resource_type=RESOURCE_TYPE_PAIRED_VIDEO,
                            original_filename=_live_video_filename(orig_filename),
                            uniform_type_identifier="com.apple.quicktime-movie",
                            file_size=_resolve_file_size(paired_path, None),
                            local_path=paired_path,
                        )
                    )
        return descriptors

    def _build_local_path_index(self) -> dict[tuple[str, int], str]:
        index: dict[tuple[str, int], str] = {}
        for row in self._fetch_asset_rows():
            uuid = row["uuid"]
            primary = self._find_original_path(row["zdir"], row["zfilename"])
            if primary is not None:
                index[(uuid, 0)] = primary
            if row["zkind"] == 0 and row["zkindsubtype"] == 2:
                paired = self._find_paired_live_video(row["zdir"], uuid, row["zfilename"])
                if paired is not None:
                    index[(uuid, 1)] = paired
        return index

    def export_resources_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        path_index = self._build_local_path_index()
        results: dict[str, dict] = {}
        fallback_reqs: list[dict] = []
        for req in requests:
            rid = str(req["request_id"])
            uuid = str(req["asset_local_identifier"]).split("/", 1)[0]
            ridx = int(req["resource_index"])
            local_src = path_index.get((uuid, ridx))
            if local_src is not None:
                dest = _atomic_copy_file(Path(local_src), Path(req["output_path"]))
                results[rid] = {"request_id": rid, "output_path": str(dest), "error": None}
            else:
                fallback_reqs.append(req)
        if fallback_reqs:
            if self.fallback_exporter is not None:
                try:
                    results.update(self.fallback_exporter.export_resources_batch(fallback_reqs))
                except PhotosAuthorizationError as exc:
                    for req in fallback_reqs:
                        rid = str(req["request_id"])
                        results[rid] = {"request_id": rid, "output_path": None, "error": str(exc)}
            else:
                for req in fallback_reqs:
                    rid = str(req["request_id"])
                    results[rid] = {
                        "request_id": rid,
                        "output_path": None,
                        "error": "original not downloaded locally and PhotoKit unavailable",
                    }
        return results

    def export_resource(self, asset_local_identifier: str, resource_index: int, output_path: Path) -> Path:
        batch = self.export_resources_batch(
            [
                {
                    "request_id": "single",
                    "asset_local_identifier": asset_local_identifier,
                    "resource_index": resource_index,
                    "output_path": str(output_path),
                }
            ]
        )
        outcome = batch.get("single") or {}
        if outcome.get("error"):
            raise RuntimeError(str(outcome["error"]))
        resolved = Path(outcome.get("output_path") or output_path)
        if not resolved.is_file():
            raise RuntimeError(f"exported file missing: {resolved}")
        return resolved

    def list_metadata(self) -> dict[str, Any]:
        from .metadata_sync import read_sqlite_metadata

        sq_meta = read_sqlite_metadata(self.db_path)
        sq_assets = sq_meta.get("assets") or {}
        assets_out: dict[str, dict[str, Any]] = {}
        for row in self._fetch_asset_rows():
            uuid = row["uuid"]
            extra = sq_assets.get(uuid) or {}
            has_edited = row["adjustments_state"] != 0
            render_path = self._find_local_render(row["zdir"], uuid, row["zkind"]) if has_edited else None
            edited_filename = Path(render_path).name if render_path else None
            edited_size = _resolve_file_size(render_path, None) if render_path else None
            assets_out[uuid] = {
                "local_identifier": f"{uuid}/L0/001",
                "is_favorite": bool(row["is_favorite"] or extra.get("is_favorite")),
                "has_edited": bool(render_path is not None or (has_edited and self.fallback_exporter is not None)),
                "edited_filename": edited_filename,
                "edited_file_size": edited_size,
                "edited_local_path": render_path,
                "creation_date": _coredata_ts_to_iso(row["date_created"]),
                "modification_date": _coredata_ts_to_iso(row["date_modified"]),
                "latitude": row["latitude"],
                "longitude": row["longitude"],
                "albums": list(extra.get("albums") or []),
            }
        return {
            "assets": assets_out,
            "albums": list(sq_meta.get("albums") or []),
        }

    def export_edited_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        render_by_uuid: dict[str, str] = {}
        for row in self._fetch_asset_rows():
            if row["adjustments_state"] == 0:
                continue
            render_path = self._find_local_render(row["zdir"], row["uuid"], row["zkind"])
            if render_path is not None:
                render_by_uuid[row["uuid"]] = render_path

        results: dict[str, dict] = {}
        fallback_reqs: list[dict] = []
        for req in requests:
            rid = str(req["request_id"])
            uuid = str(req["asset_local_identifier"]).split("/", 1)[0]
            local_render = render_by_uuid.get(uuid)
            if local_render is not None:
                dest = _atomic_copy_file(Path(local_render), Path(req["output_path"]))
                results[rid] = {"request_id": rid, "output_path": str(dest), "error": None}
            else:
                fallback_reqs.append(req)
        if fallback_reqs:
            if self.fallback_exporter is not None:
                try:
                    results.update(self.fallback_exporter.export_edited_batch(fallback_reqs))
                except PhotosAuthorizationError as exc:
                    for req in fallback_reqs:
                        rid = str(req["request_id"])
                        results[rid] = {"request_id": rid, "output_path": None, "error": str(exc)}
            else:
                for req in fallback_reqs:
                    rid = str(req["request_id"])
                    results[rid] = {
                        "request_id": rid,
                        "output_path": None,
                        "error": "edited render not cached locally and PhotoKit unavailable",
                    }
        return results


def _import_osxphotos():
    try:
        import osxphotos  # type: ignore[import-not-found]
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            " neither native photo-steward-photokit helper nor optional osxphotos package is available; "
            "build PhotoCenterMenuBar (photo-steward-photokit) or install photo-steward[osxphotos]"
        ) from exc
    return osxphotos


class OSXPhotosBackend:
    """Authoritative local macOS Photos library reader and iCloud original exporter.

    Uses the bundled zero-wheel native Swift PhotoKit helper (`photo-steward-photokit`)
    by default on live macOS libraries, while preserving optional `osxphotos` and
    dependency-injected mock factories for unit tests and offline SQLite inspection.
    """

    def __init__(
        self,
        library_path: Path | None = None,
        db_path: Path | None = None,
        *,
        db_factory: Callable[..., Any] | None = None,
        exporter_factory: Callable[[Any], Any] | None = None,
        photokit_factory: Callable[[], Any] | None = None,
        helper_bin: str | Path | None = None,
    ) -> None:
        self.library_path = Path(library_path) if library_path is not None else None
        self.db_path = Path(db_path) if db_path is not None else None
        self._db_factory = db_factory
        self._exporter_factory = exporter_factory
        self._photokit_factory = photokit_factory
        self._explicit_helper_bin = str(helper_bin) if helper_bin is not None else None
        self._db: Any | None = None
        self._photokit_lib: Any | None = None

    def _resolve_sqlite_backend(self) -> SQLitePhotosBackend | None:
        if (
            self._db_factory is not None
            or self._exporter_factory is not None
            or self._photokit_factory is not None
            or self._explicit_helper_bin is not None
        ):
            return None
        pref = os.environ.get("PHOTO_STEWARD_PHOTOS_BACKEND", "").strip().lower()
        if pref in {"photokit", "osxphotos"}:
            return None
        if self.library_path is None:
            return None
        candidate_db = (
            self.db_path
            if self.db_path is not None
            else self.library_path / "database" / "Photos.sqlite"
        )
        originals_dir = self.library_path / "originals"
        if candidate_db.is_file() and originals_dir.is_dir():
            helper = resolve_photokit_helper_bin()
            fallback = NativePhotoKitBackend(helper) if (helper is not None and pref != "sqlite") else None
            return SQLitePhotosBackend(self.library_path, candidate_db, fallback_exporter=fallback)
        return None

    def _resolve_native_backend(self) -> NativePhotoKitBackend | None:
        if (
            self._db_factory is not None
            or self._exporter_factory is not None
            or self._photokit_factory is not None
        ):
            return None
        if self._explicit_helper_bin is not None:
            return NativePhotoKitBackend(self._explicit_helper_bin)
        if self.db_path is not None and (
            self.library_path is None
            or self.db_path.expanduser().resolve(strict=False)
            != (self.library_path / "database" / "Photos.sqlite").expanduser().resolve(strict=False)
        ):
            return None
        pref = os.environ.get("PHOTO_STEWARD_PHOTOS_BACKEND", "").strip().lower()
        if pref in {"osxphotos", "sqlite"}:
            return None
        helper = resolve_photokit_helper_bin()
        if helper is not None:
            return NativePhotoKitBackend(helper)
        return None

    def _open_db(self) -> Any:
        if self._db is not None:
            return self._db

        kwargs: dict[str, str] = {}
        if self.db_path is not None and self.db_path.exists():
            kwargs["dbfile"] = str(self.db_path)
            if self.library_path is not None:
                kwargs["library_path"] = str(self.library_path)
        elif self.library_path is not None:
            kwargs["dbfile"] = str(self.library_path)
        elif self.db_path is not None:
            kwargs["dbfile"] = str(self.db_path)

        try:
            if self._db_factory is not None:
                self._db = self._db_factory(**kwargs)
            else:
                osxphotos = _import_osxphotos()
                self._db = osxphotos.PhotosDB(**kwargs)
        except Exception as exc:  # noqa: BLE001
            raise _normalize_authorization_error(exc) from exc
        return self._db

    def _get_photokit_library(self) -> Any:
        if self._photokit_lib is not None:
            return self._photokit_lib
        try:
            if self._photokit_factory is not None:
                self._photokit_lib = self._photokit_factory()
            else:
                from osxphotos import photokit  # type: ignore[import-not-found]

                self._photokit_lib = photokit.PhotoLibrary()
        except Exception as exc:  # noqa: BLE001
            raise _normalize_authorization_error(exc) from exc
        return self._photokit_lib

    def list_resources(self) -> list[PhotosResourceDescriptor]:
        sqlite_backend = self._resolve_sqlite_backend()
        if sqlite_backend is not None:
            return sqlite_backend.list_resources()
        native = self._resolve_native_backend()
        if native is not None:
            return native.list_resources()

        db = self._open_db()
        try:
            photos = db.photos(images=True, movies=True, intrash=False)
        except Exception as exc:  # noqa: BLE001
            raise _normalize_authorization_error(exc) from exc

        descriptors: list[PhotosResourceDescriptor] = []
        for photo in sorted(photos, key=lambda item: str(getattr(item, "uuid", ""))):
            if getattr(photo, "intrash", False):
                continue
            if getattr(photo, "shared", False):
                continue
            if getattr(photo, "syndicated", False) and not getattr(photo, "saved_to_library", True):
                continue

            asset_uuid = str(photo.uuid)
            asset_local_identifier = f"{asset_uuid}/L0/001"
            original_filename = getattr(photo, "original_filename", None) or getattr(photo, "filename", None) or f"{asset_uuid}.bin"
            creation_date = _iso_datetime(getattr(photo, "date", None))
            modification_date = _iso_datetime(getattr(photo, "date_modified", None))
            uti = getattr(photo, "uti_original", None) or getattr(photo, "uti", None)
            is_missing = bool(getattr(photo, "ismissing", False))
            local_primary = None if is_missing else _existing_file(getattr(photo, "path", None))
            primary_size = _resolve_file_size(local_primary, getattr(photo, "original_filesize", None))

            if getattr(photo, "ismovie", False):
                descriptors.append(
                    PhotosResourceDescriptor(
                        asset_local_identifier=asset_local_identifier,
                        asset_uuid=asset_uuid,
                        media_type=MEDIA_TYPE_VIDEO,
                        media_subtypes=0,
                        creation_date=creation_date,
                        modification_date=modification_date,
                        resource_index=0,
                        resource_type=RESOURCE_TYPE_VIDEO,
                        original_filename=original_filename,
                        uniform_type_identifier=uti,
                        file_size=primary_size,
                        local_path=local_primary,
                    )
                )
                continue

            is_live = bool(getattr(photo, "live_photo", False))
            descriptors.append(
                PhotosResourceDescriptor(
                    asset_local_identifier=asset_local_identifier,
                    asset_uuid=asset_uuid,
                    media_type=MEDIA_TYPE_IMAGE,
                    media_subtypes=MEDIA_SUBTYPE_PHOTO_LIVE if is_live else 0,
                    creation_date=creation_date,
                    modification_date=modification_date,
                    resource_index=0,
                    resource_type=RESOURCE_TYPE_PHOTO,
                    original_filename=original_filename,
                    uniform_type_identifier=uti,
                    file_size=primary_size,
                    local_path=local_primary,
                )
            )
            if is_live:
                local_live = _existing_file(getattr(photo, "path_live_photo", None))
                descriptors.append(
                    PhotosResourceDescriptor(
                        asset_local_identifier=asset_local_identifier,
                        asset_uuid=asset_uuid,
                        media_type=MEDIA_TYPE_IMAGE,
                        media_subtypes=MEDIA_SUBTYPE_PHOTO_LIVE,
                        creation_date=creation_date,
                        modification_date=modification_date,
                        resource_index=1,
                        resource_type=RESOURCE_TYPE_PAIRED_VIDEO,
                        original_filename=_live_video_filename(original_filename),
                        uniform_type_identifier="com.apple.quicktime-movie",
                        file_size=_resolve_file_size(local_live, None),
                        local_path=local_live,
                    )
                )

        return descriptors

    def _export_live_video_via_photokit(self, photo: Any, temp_dir: Path, filename: str) -> Path | None:
        photolib = self._get_photokit_library()
        asset_uuid = str(photo.uuid)
        asset = None
        try:
            asset = photolib.fetch_uuid(asset_uuid)
        except Exception as exc:  # noqa: BLE001
            if _is_authorization_error(exc):
                raise _normalize_authorization_error(exc) from exc
            burst_uuid = getattr(photo, "_info", {}).get("burstUUID") if getattr(photo, "burst", False) else None
            if burst_uuid and hasattr(photolib, "fetch_burst_uuid"):
                bursts = photolib.fetch_burst_uuid(burst_uuid, all=True)
                matches = [item for item in bursts if str(getattr(item, "uuid", "")).startswith(asset_uuid)]
                asset = matches[0] if matches else None
        if asset is None:
            return None

        if not getattr(asset, "live", False):
            return None

        version_original = 2
        if self._photokit_factory is None:
            from osxphotos import photokit  # type: ignore[import-not-found]

            version_original = photokit.PHOTOS_VERSION_ORIGINAL

        exported = asset.export(
            str(temp_dir),
            filename=filename,
            version=version_original,
            overwrite=True,
            photo=False,
            video=True,
        )
        for candidate in exported:
            path = Path(candidate)
            if path.is_file() and _is_video_path(path):
                return path
        return Path(exported[0]) if exported and Path(exported[0]).is_file() else None

    def _export_via_photo_exporter(self, photo: Any, resource_index: int, temp_dir: Path, filename: str) -> Path:
        want_live_video = resource_index == 1
        if self._exporter_factory is not None:
            exporter = self._exporter_factory(photo)
            results = exporter.export(
                str(temp_dir),
                filename=filename,
                download_missing=True,
                use_photokit=True,
                live_photo=want_live_video,
                overwrite=True,
                increment=False,
            )
        else:
            osxphotos = _import_osxphotos()
            options = osxphotos.ExportOptions(
                download_missing=True,
                use_photokit=True,
                live_photo=want_live_video,
                overwrite=True,
                increment=False,
                location=False,
                persons=False,
                face_regions=False,
            )
            exporter = osxphotos.PhotoExporter(photo)
            results = exporter.export(str(temp_dir), filename=filename, options=options)

        exported_paths = [Path(item) for item in getattr(results, "exported", []) if Path(item).is_file()]
        errors = list(getattr(results, "error", []) or [])

        if want_live_video:
            for candidate in exported_paths:
                if _is_video_path(candidate):
                    return candidate
        elif exported_paths:
            for candidate in exported_paths:
                if not _is_video_path(candidate) or getattr(photo, "ismovie", False):
                    return candidate
            return exported_paths[0]

        if errors:
            error_text = "; ".join(str(err[1] if isinstance(err, tuple) and len(err) > 1 else err) for err in errors)
            exc = RuntimeError(error_text)
            raise _normalize_authorization_error(exc)

        raise RuntimeError(f"osxphotos export produced no output for {photo.uuid}:{resource_index}")

    def export_resource(self, asset_local_identifier: str, resource_index: int, output_path: Path) -> Path:
        sqlite_backend = self._resolve_sqlite_backend()
        if sqlite_backend is not None:
            return sqlite_backend.export_resource(asset_local_identifier, resource_index, Path(output_path))
        native = self._resolve_native_backend()
        if native is not None:
            return native.export_resource(asset_local_identifier, resource_index, Path(output_path))

        if resource_index not in (0, 1):
            raise RuntimeError(f"resource index out of range: {resource_index}")

        db = self._open_db()
        asset_uuid = asset_local_identifier.split("/", 1)[0]
        try:
            photo = db.get_photo(asset_uuid)
        except Exception as exc:  # noqa: BLE001
            raise _normalize_authorization_error(exc) from exc
        if photo is None:
            raise RuntimeError(f"asset not found: {asset_local_identifier}")

        if resource_index == 1 and not getattr(photo, "live_photo", False):
            raise RuntimeError(f"resource index out of range for non-live asset: {asset_local_identifier}")

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        if resource_index == 0 and not getattr(photo, "ismissing", False):
            local_primary = _existing_file(getattr(photo, "path", None))
            if local_primary is not None:
                shutil.copy2(local_primary, output_path)
                return output_path
        elif resource_index == 1:
            local_live = _existing_file(getattr(photo, "path_live_photo", None))
            if local_live is not None:
                shutil.copy2(local_live, output_path)
                return output_path

        original_filename = getattr(photo, "original_filename", None) or getattr(photo, "filename", None) or output_path.name
        with TemporaryDirectory(prefix="osxphotos-export-", dir=output_path.parent) as temp_root:
            temp_dir = Path(temp_root)
            exported: Path | None = None
            try:
                if resource_index == 1:
                    exported = self._export_live_video_via_photokit(
                        photo,
                        temp_dir,
                        _live_video_filename(original_filename),
                    )
                if exported is None:
                    exported = self._export_via_photo_exporter(
                        photo,
                        resource_index,
                        temp_dir,
                        original_filename,
                    )
            except Exception as exc:  # noqa: BLE001
                raise _normalize_authorization_error(exc) from exc

            if not exported.is_file():
                raise RuntimeError(f"exported file missing: {exported}")
            output_path.unlink(missing_ok=True)
            shutil.move(str(exported), str(output_path))

        if not output_path.is_file():
            raise RuntimeError(f"exported file missing: {output_path}")
        return output_path

    def export_resources_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        sqlite_backend = self._resolve_sqlite_backend()
        if sqlite_backend is not None:
            return sqlite_backend.export_resources_batch(requests)
        native = self._resolve_native_backend()
        if native is not None:
            return native.export_resources_batch(requests)

        results: dict[str, dict] = {}
        for request in requests:
            request_id = request["request_id"]
            try:
                exported = self.export_resource(
                    asset_local_identifier=request["asset_local_identifier"],
                    resource_index=int(request["resource_index"]),
                    output_path=Path(request["output_path"]),
                )
                results[request_id] = {
                    "request_id": request_id,
                    "output_path": str(exported),
                    "error": None,
                }
            except PhotosAuthorizationError:
                raise
            except Exception as exc:  # noqa: BLE001
                results[request_id] = {
                    "request_id": request_id,
                    "output_path": None,
                    "error": str(exc),
                }
        return results

    def list_metadata(self) -> dict[str, Any]:
        sqlite_backend = self._resolve_sqlite_backend()
        if sqlite_backend is not None:
            return sqlite_backend.list_metadata()
        native = self._resolve_native_backend()
        if native is not None:
            return native.list_metadata()
        return {"assets": {}, "albums": []}

    def export_edited_batch(self, requests: list[dict]) -> dict[str, dict]:
        if not requests:
            return {}
        sqlite_backend = self._resolve_sqlite_backend()
        if sqlite_backend is not None:
            return sqlite_backend.export_edited_batch(requests)
        native = self._resolve_native_backend()
        if native is not None:
            return native.export_edited_batch(requests)
        return {
            str(req["request_id"]): {
                "request_id": str(req["request_id"]),
                "output_path": None,
                "error": "native PhotoKit helper unavailable for edited export",
            }
            for req in requests
        }
