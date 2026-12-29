"""XMP metadata sidecars, edited rendition mirror, and zero-space hardlink album projection."""

from __future__ import annotations

from datetime import date, datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from .photos_backend import OSXPhotosBackend
from .state import StateStore
from .utils import normalize_filename, sha256_file

MANAGED_XMP_MARKER = "<!-- photo-steward-managed-xmp -->"
_UNSAFE_SEGMENT_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _resolve_photos_sqlite(library_or_db: Path) -> Path:
    target = library_or_db.expanduser().resolve(strict=False)
    if target.is_file():
        return target
    candidate = target / "database" / "Photos.sqlite"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"Photos.sqlite not found at {target}")


def _table_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]


def _find_join_table(
    conn: sqlite3.Connection,
    tables: list[str],
    *,
    prefix: str,
    left_hints: tuple[str, ...],
    right_hints: tuple[str, ...],
    exclude_substrings: tuple[str, ...] = (),
) -> tuple[str, str, str] | None:
    for table in sorted(tables):
        if not table.startswith(prefix):
            continue
        if any(ex in table for ex in exclude_substrings):
            continue
        cols = _table_columns(conn, table)
        left_col = next((c for c in cols if any(h in c for h in left_hints) and not any(ex in c for ex in exclude_substrings)), None)
        right_col = next(
            (c for c in cols if any(h in c for h in right_hints) and c != left_col and not any(ex in c for ex in exclude_substrings)),
            None,
        )
        if left_col and right_col:
            return table, left_col, right_col
    return None


def read_sqlite_metadata(library_or_db: Path) -> dict[str, Any]:
    """Read favorites, titles, descriptions, keywords, and user albums read-only from Photos.sqlite."""
    db_file = _resolve_photos_sqlite(library_or_db)
    conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5.0)
    try:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        table_set = set(tables)
        asset_table = "ZASSET" if "ZASSET" in table_set else ("ZGENERICASSET" if "ZGENERICASSET" in table_set else "")
        if not asset_table:
            return {"assets": {}, "albums": []}

        asset_cols = set(_table_columns(conn, asset_table))
        if "ZUUID" not in asset_cols or "Z_PK" not in asset_cols:
            return {"assets": {}, "albums": []}

        where_parts = ["ZUUID IS NOT NULL"]
        if "ZTRASHEDSTATE" in asset_cols:
            where_parts.append("COALESCE(ZTRASHEDSTATE, 0) = 0")
        fav_expr = "COALESCE(ZFAVORITE, 0)" if "ZFAVORITE" in asset_cols else "0"
        rows = conn.execute(
            f"SELECT Z_PK, ZUUID, {fav_expr} FROM {asset_table} WHERE {' AND '.join(where_parts)}"
        ).fetchall()

        pk_to_uuid: dict[int, str] = {}
        assets: dict[str, dict[str, Any]] = {}
        for pk, uuid, fav in rows:
            if not uuid:
                continue
            uuid_str = str(uuid)
            pk_to_uuid[int(pk)] = uuid_str
            assets[uuid_str] = {
                "is_favorite": bool(fav),
                "title": None,
                "description": None,
                "keywords": [],
                "albums": [],
            }

        attr_pk_to_uuid: dict[int, str] = {}
        if "ZADDITIONALASSETATTRIBUTES" in table_set:
            attr_cols = set(_table_columns(conn, "ZADDITIONALASSETATTRIBUTES"))
            if "Z_PK" in attr_cols and "ZASSET" in attr_cols:
                title_expr = "ZTITLE" if "ZTITLE" in attr_cols else "NULL"
                desc_fk_expr = "ZASSETDESCRIPTION" if "ZASSETDESCRIPTION" in attr_cols else "NULL"
                desc_map: dict[int, str] = {}
                if "ZASSETDESCRIPTION" in table_set:
                    desc_cols = set(_table_columns(conn, "ZASSETDESCRIPTION"))
                    if "Z_PK" in desc_cols and "ZLONGDESCRIPTION" in desc_cols:
                        for dpk, long_desc in conn.execute(
                            "SELECT Z_PK, ZLONGDESCRIPTION FROM ZASSETDESCRIPTION WHERE ZLONGDESCRIPTION IS NOT NULL"
                        ).fetchall():
                            text = str(long_desc).strip()
                            if text:
                                desc_map[int(dpk)] = text

                for attr_pk, asset_pk, title, desc_fk in conn.execute(
                    f"SELECT Z_PK, ZASSET, {title_expr}, {desc_fk_expr} FROM ZADDITIONALASSETATTRIBUTES"
                ).fetchall():
                    if asset_pk is None:
                        continue
                    uuid_str = pk_to_uuid.get(int(asset_pk))
                    if not uuid_str:
                        continue
                    attr_pk_to_uuid[int(attr_pk)] = uuid_str
                    if title is not None and str(title).strip():
                        assets[uuid_str]["title"] = str(title).strip()
                    if desc_fk is not None and int(desc_fk) in desc_map:
                        assets[uuid_str]["description"] = desc_map[int(desc_fk)]

        if "ZKEYWORD" in table_set and attr_pk_to_uuid:
            kw_cols = set(_table_columns(conn, "ZKEYWORD"))
            kw_join = _find_join_table(
                conn,
                tables,
                prefix="Z_",
                left_hints=("ASSETATTRIBUTES",),
                right_hints=("KEYWORDS",),
            )
            if kw_join and "Z_PK" in kw_cols and "ZTITLE" in kw_cols:
                join_table, attr_col, kw_col = kw_join
                kw_map = {
                    int(kpk): str(title).strip()
                    for kpk, title in conn.execute(
                        "SELECT Z_PK, ZTITLE FROM ZKEYWORD WHERE ZTITLE IS NOT NULL"
                    ).fetchall()
                    if str(title).strip()
                }
                for attr_pk, kw_pk in conn.execute(f"SELECT {attr_col}, {kw_col} FROM {join_table}").fetchall():
                    if attr_pk is None or kw_pk is None:
                        continue
                    uuid_str = attr_pk_to_uuid.get(int(attr_pk))
                    kw_title = kw_map.get(int(kw_pk))
                    if uuid_str and kw_title and kw_title not in assets[uuid_str]["keywords"]:
                        assets[uuid_str]["keywords"].append(kw_title)

        albums_out: list[dict[str, Any]] = []
        if "ZGENERICALBUM" in table_set:
            alb_cols = set(_table_columns(conn, "ZGENERICALBUM"))
            alb_join = _find_join_table(
                conn,
                tables,
                prefix="Z_",
                left_hints=("ALBUMS",),
                right_hints=("ASSETS",),
                exclude_substrings=("KEYASSETS", "MEMORIES", "SUGGESTIONS"),
            )
            if alb_join and {"Z_PK", "ZTITLE", "ZKIND"}.issubset(alb_cols):
                join_table, alb_col, asset_col = alb_join
                alb_where = ["ZKIND = 2", "ZTITLE IS NOT NULL"]
                if "ZTRASHEDSTATE" in alb_cols:
                    alb_where.append("COALESCE(ZTRASHEDSTATE, 0) = 0")
                alb_uuid_expr = "ZUUID" if "ZUUID" in alb_cols else "CAST(Z_PK AS TEXT)"
                album_rows = conn.execute(
                    f"SELECT Z_PK, {alb_uuid_expr}, ZTITLE FROM ZGENERICALBUM WHERE {' AND '.join(alb_where)}"
                ).fetchall()
                album_by_pk: dict[int, tuple[str, str]] = {}
                album_assets: dict[int, list[str]] = {}
                for apk, auuid, atitle in album_rows:
                    title_str = str(atitle).strip()
                    if not title_str:
                        continue
                    album_by_pk[int(apk)] = (str(auuid or apk), title_str)
                    album_assets[int(apk)] = []

                for alb_pk, asset_pk in conn.execute(f"SELECT {alb_col}, {asset_col} FROM {join_table}").fetchall():
                    if alb_pk is None or asset_pk is None:
                        continue
                    info = album_by_pk.get(int(alb_pk))
                    uuid_str = pk_to_uuid.get(int(asset_pk))
                    if not info or not uuid_str:
                        continue
                    album_assets[int(alb_pk)].append(uuid_str)
                    if info[1] not in assets[uuid_str]["albums"]:
                        assets[uuid_str]["albums"].append(info[1])

                for apk, (auuid, title_str) in sorted(album_by_pk.items(), key=lambda kv: (kv[1][1], kv[1][0])):
                    uuids = sorted(set(album_assets.get(apk, ())))
                    if uuids:
                        albums_out.append({"album_id": auuid, "title": title_str, "asset_uuids": uuids})

        for meta in assets.values():
            meta["keywords"] = sorted(set(meta["keywords"]))
            meta["albums"] = sorted(set(meta["albums"]))

        return {"assets": assets, "albums": albums_out}
    finally:
        conn.close()


def merge_library_metadata(
    photokit_meta: dict[str, Any] | None,
    sqlite_meta: dict[str, Any] | None,
) -> dict[str, Any]:
    """Combine live PhotoKit metadata (edits, albums, GPS) with SQLite metadata (titles, descriptions, keywords)."""
    pk_assets = (photokit_meta or {}).get("assets") or {}
    sq_assets = (sqlite_meta or {}).get("assets") or {}
    all_uuids = sorted(set(pk_assets) | set(sq_assets))
    merged_assets: dict[str, dict[str, Any]] = {}
    for uuid in all_uuids:
        pk = pk_assets.get(uuid) or {}
        sq = sq_assets.get(uuid) or {}
        albums = sorted(set(pk.get("albums") or []) | set(sq.get("albums") or []))
        keywords = sorted(set(sq.get("keywords") or []))
        merged_assets[uuid] = {
            "local_identifier": pk.get("local_identifier") or f"{uuid}/L0/001",
            "is_favorite": bool(pk.get("is_favorite") or sq.get("is_favorite")),
            "has_edited": bool(pk.get("has_edited", False)),
            "edited_filename": pk.get("edited_filename"),
            "edited_file_size": pk.get("edited_file_size"),
            "creation_date": pk.get("creation_date"),
            "modification_date": pk.get("modification_date"),
            "latitude": pk.get("latitude"),
            "longitude": pk.get("longitude"),
            "title": sq.get("title"),
            "description": sq.get("description"),
            "keywords": keywords,
            "albums": albums,
        }
    albums = (photokit_meta or {}).get("albums") or (sqlite_meta or {}).get("albums") or []
    return {"assets": merged_assets, "albums": albums}


def has_meaningful_xmp_metadata(meta: dict[str, Any]) -> bool:
    return bool(
        meta.get("is_favorite")
        or (meta.get("title") or "").strip()
        or (meta.get("description") or "").strip()
        or meta.get("keywords")
        or meta.get("albums")
    )


def render_xmp_sidecar(meta: dict[str, Any]) -> str:
    """Render standard UTF-8 Adobe XMP sidecar XML for Immich/Lightroom/DigiKam."""
    attrs: list[str] = []
    if meta.get("is_favorite"):
        attrs.append('xmp:Rating="5"')
    if meta.get("creation_date"):
        attrs.append(f'photoshop:DateCreated="{xml_escape(str(meta["creation_date"]))}"')

    body: list[str] = []
    title = (meta.get("title") or "").strip()
    if title:
        body.append(
            "      <dc:title><rdf:Alt>"
            f'<rdf:li xml:lang="x-default">{xml_escape(title)}</rdf:li>'
            "</rdf:Alt></dc:title>"
        )
    desc = (meta.get("description") or "").strip()
    if desc:
        body.append(
            "      <dc:description><rdf:Alt>"
            f'<rdf:li xml:lang="x-default">{xml_escape(desc)}</rdf:li>'
            "</rdf:Alt></dc:description>"
        )
    subjects = sorted(
        {str(s).strip() for s in (*(meta.get("keywords") or []), *(meta.get("albums") or [])) if str(s).strip()}
    )
    if subjects:
        li_items = "".join(f"<rdf:li>{xml_escape(item)}</rdf:li>" for item in subjects)
        body.append(f"      <dc:subject><rdf:Bag>{li_items}</rdf:Bag></dc:subject>")

    attr_str = (" " + " ".join(attrs)) if attrs else ""
    body_str = ("\n" + "\n".join(body) + "\n    ") if body else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"{MANAGED_XMP_MARKER}\n"
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description rdf:about=""\n'
        '      xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
        '      xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
        '      xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"'
        f"{attr_str}>{body_str}</rdf:Description>\n"
        "  </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )


def _bindings_by_asset_uuid(bindings: dict[str, str]) -> dict[str, list[tuple[int, str]]]:
    grouped: dict[str, list[tuple[int, str]]] = {}
    for resource_key, rel_path in bindings.items():
        parts = resource_key.split(":", 2)
        if len(parts) < 2:
            continue
        asset_uuid = parts[0]
        try:
            res_idx = int(parts[1])
        except ValueError:
            res_idx = 0
        grouped.setdefault(asset_uuid, []).append((res_idx, rel_path))
    for entries in grouped.values():
        entries.sort(key=lambda item: (item[0], item[1]))
    return grouped


def sync_xmp_sidecars(
    *,
    nas_root: Path,
    bindings: dict[str, str],
    merged_assets: dict[str, dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, int]:
    """Write idempotent XMP sidecars beside bound media files that carry meaningful metadata."""
    by_uuid = _bindings_by_asset_uuid(bindings)
    written = 0
    unchanged = 0
    removed = 0
    missing_media = 0

    for asset_uuid, entries in sorted(by_uuid.items()):
        meta = merged_assets.get(asset_uuid) or {}
        primary_rel = entries[0][1]
        media_path = nas_root / primary_rel
        sidecar_path = media_path.with_name(f"{media_path.name}.xmp")

        if not has_meaningful_xmp_metadata(meta):
            if sidecar_path.is_file():
                try:
                    existing = sidecar_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    existing = ""
                if MANAGED_XMP_MARKER in existing:
                    if not dry_run:
                        sidecar_path.unlink(missing_ok=True)
                    removed += 1
            continue

        if not media_path.is_file():
            missing_media += 1
            continue

        content = render_xmp_sidecar(meta)
        if sidecar_path.is_file():
            try:
                if sidecar_path.read_text(encoding="utf-8") == content:
                    unchanged += 1
                    continue
            except OSError:
                pass
        if not dry_run:
            _atomic_write_text(sidecar_path, content)
        written += 1

    return {
        "written": written,
        "unchanged": unchanged,
        "removed": removed,
        "missing_media": missing_media,
    }


def _edited_target_relative_path(primary_rel_path: str, edited_filename: str | None) -> str:
    orig = Path(primary_rel_path)
    ext = Path(edited_filename).suffix if edited_filename else orig.suffix
    if not ext:
        ext = orig.suffix or ".jpg"
    return str(orig.parent / f"{orig.stem}__edited{ext}")


def _edited_state_token(meta: dict[str, Any]) -> str:
    raw = json.dumps(
        {
            "modification_date": meta.get("modification_date"),
            "edited_file_size": meta.get("edited_file_size"),
            "edited_filename": meta.get("edited_filename"),
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_edited_state(state_file: Path) -> dict[str, dict[str, Any]]:
    if not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data["entries"]
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _quarantine_edited_file(source: Path, quarantine_root: Path, rel_path: str) -> None:
    dest = quarantine_root / "edited" / date.today().isoformat() / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(dest))


def sync_edited_renditions(
    *,
    edited_root: Path,
    quarantine_root: Path,
    bindings: dict[str, str],
    merged_assets: dict[str, dict[str, Any]],
    backend: OSXPhotosBackend,
    state_file: Path,
    stage_dir: Path,
    dry_run: bool = False,
) -> dict[str, int]:
    """Mirror edited PhotoKit renditions into edited_root and quarantine stale ones."""
    edited_root.mkdir(parents=True, exist_ok=True)
    by_uuid = _bindings_by_asset_uuid(bindings)
    previous_entries = _load_edited_state(state_file)
    next_entries: dict[str, dict[str, Any]] = {}
    expected_rels: set[str] = set()
    pending_exports: list[dict[str, Any]] = []

    skipped_unchanged = 0
    exported = 0
    failed = 0
    quarantined = 0

    for asset_uuid, entries in sorted(by_uuid.items()):
        meta = merged_assets.get(asset_uuid) or {}
        if not meta.get("has_edited"):
            continue
        primary_rel = entries[0][1]
        target_rel = _edited_target_relative_path(primary_rel, meta.get("edited_filename"))
        expected_rels.add(target_rel)
        target_path = edited_root / target_rel
        token = _edited_state_token(meta)
        prev = previous_entries.get(asset_uuid)

        if (
            prev
            and prev.get("state_token") == token
            and prev.get("relative_path") == target_rel
            and target_path.is_file()
        ):
            next_entries[asset_uuid] = prev
            skipped_unchanged += 1
            continue

        pending_exports.append(
            {
                "asset_uuid": asset_uuid,
                "request_id": asset_uuid,
                "asset_local_identifier": meta.get("local_identifier") or f"{asset_uuid}/L0/001",
                "target_rel": target_rel,
                "target_path": target_path,
                "state_token": token,
                "filename": normalize_filename(meta.get("edited_filename") or target_path.name),
            }
        )

    if dry_run:
        exported = len(pending_exports)
    elif pending_exports:
        stage_dir.mkdir(parents=True, exist_ok=True)
        batch_size = 25
        with TemporaryDirectory(prefix="photo-steward-edited-", dir=stage_dir) as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx in range(0, len(pending_exports), batch_size):
                batch = pending_exports[idx : idx + batch_size]
                req_items = [
                    {
                        "request_id": item["request_id"],
                        "asset_local_identifier": item["asset_local_identifier"],
                        "output_path": str(tmp_root / f"{item['asset_uuid']}__{item['filename']}"),
                    }
                    for item in batch
                ]
                responses = backend.export_edited_batch(req_items)
                for item in batch:
                    resp = responses.get(item["request_id"]) or {}
                    out_raw = resp.get("output_path")
                    if resp.get("error") or not out_raw:
                        failed += 1
                        prev = previous_entries.get(item["asset_uuid"])
                        if prev and prev.get("relative_path") == item["target_rel"]:
                            next_entries[item["asset_uuid"]] = prev
                        continue
                    src = Path(out_raw)
                    if not src.is_file():
                        failed += 1
                        continue
                    digest = sha256_file(src)
                    dst: Path = item["target_path"]
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    tmp_dst = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
                    shutil.copy2(src, tmp_dst)
                    if sha256_file(tmp_dst) != digest:
                        tmp_dst.unlink(missing_ok=True)
                        failed += 1
                        continue
                    os.replace(tmp_dst, dst)
                    src.unlink(missing_ok=True)
                    next_entries[item["asset_uuid"]] = {
                        "state_token": item["state_token"],
                        "relative_path": item["target_rel"],
                        "sha256": digest,
                    }
                    exported += 1

    # Quarantine stale edited files whose asset was deleted or reverted to unedited.
    for dirpath, dirnames, filenames in os.walk(edited_root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "@eaDir")
        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            file_path = Path(dirpath) / filename
            if not file_path.is_file():
                continue
            rel_posix = file_path.relative_to(edited_root).as_posix()
            if rel_posix not in expected_rels:
                if not dry_run:
                    _quarantine_edited_file(file_path, quarantine_root, rel_posix)
                quarantined += 1

    if not dry_run:
        _atomic_write_json(state_file, {"updated_at": _utc_now_iso(), "entries": next_entries})

    return {
        "total_edited": len(expected_rels),
        "exported": exported,
        "skipped_unchanged": skipped_unchanged,
        "quarantined": quarantined,
        "failed": failed,
    }


def sanitize_album_dir_name(title: str) -> str:
    cleaned = _UNSAFE_SEGMENT_RE.sub("_", title.strip())
    cleaned = cleaned.strip(". ").replace("..", "_")
    return cleaned or "Untitled_Album"


def build_albums_manifest(
    *,
    albums: list[dict[str, Any]],
    bindings: dict[str, str],
) -> dict[str, Any]:
    """Build a deterministic album -> relative NAS paths manifest (including Live Photo MOV)."""
    by_uuid = _bindings_by_asset_uuid(bindings)
    used_names: dict[str, int] = {}
    out_albums: list[dict[str, Any]] = []

    for album in sorted(albums, key=lambda item: (str(item.get("title", "")), str(item.get("album_id", "")))):
        title = str(album.get("title") or "").strip()
        if not title:
            continue
        base_name = sanitize_album_dir_name(title)
        suffix = used_names.get(base_name, 0)
        used_names[base_name] = suffix + 1
        dir_name = base_name if suffix == 0 else f"{base_name}__{suffix + 1}"

        paths: list[str] = []
        seen_paths: set[str] = set()
        for uuid in album.get("asset_uuids") or []:
            for _res_idx, rel_path in by_uuid.get(str(uuid), ()):
                norm_rel = Path(rel_path).as_posix()
                if norm_rel not in seen_paths:
                    seen_paths.add(norm_rel)
                    paths.append(norm_rel)
        if paths:
            out_albums.append(
                {
                    "album_id": str(album.get("album_id") or dir_name),
                    "title": title,
                    "dir_name": dir_name,
                    "relative_paths": sorted(paths),
                }
            )

    return {
        "schema_version": 1,
        "generated_at": _utc_now_iso(),
        "albums": out_albums,
    }


def _allocate_album_filename(rel_path: str, used: set[str]) -> str:
    p = Path(rel_path)
    candidate = p.name
    if candidate not in used:
        used.add(candidate)
        return candidate
    stem, suffix = p.stem, p.suffix
    idx = 2
    while True:
        alt = f"{stem}__{idx}{suffix}"
        if alt not in used:
            used.add(alt)
            return alt
        idx += 1


def project_albums_hardlinks(
    *,
    photos_root: Path,
    albums_root: Path,
    manifest_path: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Project album folders as zero-space hard links into photos_root (never copies or mutates source)."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    albums = manifest.get("albums") if isinstance(manifest, dict) else []
    if not isinstance(albums, list):
        raise ValueError("albums manifest missing albums list")

    albums_root.mkdir(parents=True, exist_ok=True)
    linked = 0
    unchanged = 0
    removed = 0
    missing_source = 0
    expected_targets: set[Path] = set()

    for album in albums:
        dir_name = sanitize_album_dir_name(str(album.get("dir_name") or album.get("title") or "Untitled"))
        album_dir = albums_root / dir_name
        used_names: set[str] = set()
        for rel_str in sorted(album.get("relative_paths") or []):
            rel = Path(str(rel_str))
            if rel.is_absolute() or ".." in rel.parts:
                continue
            src = photos_root / rel
            if not src.is_file():
                missing_source += 1
                continue
            dst_name = _allocate_album_filename(rel.as_posix(), used_names)
            dst = album_dir / dst_name
            expected_targets.add(dst)

            try:
                src_stat = src.stat()
            except OSError:
                missing_source += 1
                continue

            if dst.exists() or dst.is_symlink():
                try:
                    dst_stat = dst.lstat()
                    if dst_stat.st_ino == src_stat.st_ino and dst_stat.st_dev == src_stat.st_dev:
                        unchanged += 1
                        continue
                except OSError:
                    pass
                if not dry_run:
                    dst.unlink(missing_ok=True)

            if dry_run:
                linked += 1
                continue

            album_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
                linked += 1
            except OSError as exc:
                if exc.errno in (errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM, errno.EMLINK):
                    return {
                        "status": "hardlink_unsupported",
                        "reason": str(exc),
                        "linked": linked,
                        "unchanged": unchanged,
                        "removed": removed,
                        "missing_source": missing_source,
                    }
                raise

    # Remove stale files inside albums_root that are no longer in manifest.
    for dirpath, dirnames, filenames in os.walk(albums_root, topdown=False):
        cur = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "@eaDir"]
        for filename in filenames:
            if filename.startswith("."):
                continue
            fpath = cur / filename
            if fpath not in expected_targets:
                if not dry_run:
                    fpath.unlink(missing_ok=True)
                removed += 1
        if cur != albums_root and not dry_run:
            try:
                if not any(cur.iterdir()):
                    cur.rmdir()
            except OSError:
                pass

    return {
        "status": "success",
        "albums_count": len(albums),
        "linked": linked,
        "unchanged": unchanged,
        "removed": removed,
        "missing_source": missing_source,
    }


def trigger_nas_album_projection(
    *,
    nas_ssh_host: str,
    nas_home_path: str,
    manifest_remote_path: str,
    albums_remote_path: str | None = None,
    dry_run: bool = False,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    """Run hardlink album projection directly on Synology Btrfs over SSH."""
    remote_worker = f"{nas_home_path.rstrip('/')}/bin/photo_steward_nas_worker.py"
    remote_cmd = [
        "python3",
        remote_worker,
        "--nas-home",
        nas_home_path,
        "--project-albums-only",
        "--albums-manifest",
        manifest_remote_path,
    ]
    if albums_remote_path:
        remote_cmd.extend(["--albums-root", albums_remote_path])
    if dry_run:
        remote_cmd.append("--dry-run")
    ssh_cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        nas_ssh_host,
        " ".join(remote_cmd),
    ]
    try:
        proc = subprocess.run(
            ssh_cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "failed", "error": str(exc)}
    if proc.returncode != 0:
        return {
            "status": "failed",
            "exit_code": proc.returncode,
            "stderr": (proc.stderr or proc.stdout).strip()[:1000],
        }
    try:
        parsed = json.loads((proc.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return {"status": "success", "raw": (proc.stdout or "").strip()[:500]}
    return parsed


def _load_all_bindings(state_db: Path) -> dict[str, str]:
    store = StateStore(state_db)
    try:
        return store.list_bindings()
    finally:
        store.close()


def run_metadata_sync(
    *,
    library_path: Path,
    db_path: Path | None,
    nas_root: Path,
    quarantine_root: Path,
    receipts_root: Path,
    state_db: Path,
    status_dir: Path,
    stage_dir: Path,
    edited_root: Path | None = None,
    albums_root: Path | None = None,
    nas_ssh_host: str | None = None,
    nas_home_path: str | None = None,
    enable_xmp: bool = True,
    enable_edited: bool = True,
    enable_albums: bool = True,
    dry_run: bool = False,
    photos_backend: OSXPhotosBackend | None = None,
) -> dict[str, Any]:
    """Run XMP sidecars, edited renditions mirror, and album manifest/hardlink projection."""
    backend = photos_backend or OSXPhotosBackend(library_path=library_path, db_path=db_path)
    bindings = _load_all_bindings(state_db)

    photokit_meta: dict[str, Any] = {"assets": {}, "albums": []}
    photokit_warning: str | None = None
    try:
        photokit_meta = backend.list_metadata()
    except Exception as exc:  # noqa: BLE001
        photokit_warning = str(exc)

    sqlite_meta: dict[str, Any] = {"assets": {}, "albums": []}
    sqlite_warning: str | None = None
    try:
        sqlite_meta = read_sqlite_metadata(db_path or library_path)
    except Exception as exc:  # noqa: BLE001
        sqlite_warning = str(exc)

    merged = merge_library_metadata(photokit_meta, sqlite_meta)
    summary: dict[str, Any] = {
        "checked_at": _utc_now_iso(),
        "dry_run": dry_run,
        "binding_count": len(bindings),
        "metadata_asset_count": len(merged["assets"]),
        "album_count": len(merged["albums"]),
        "photokit_warning": photokit_warning,
        "sqlite_warning": sqlite_warning,
    }

    if enable_xmp:
        summary["xmp"] = sync_xmp_sidecars(
            nas_root=nas_root,
            bindings=bindings,
            merged_assets=merged["assets"],
            dry_run=dry_run,
        )

    if enable_edited and edited_root is not None:
        summary["edited"] = sync_edited_renditions(
            edited_root=edited_root,
            quarantine_root=quarantine_root,
            bindings=bindings,
            merged_assets=merged["assets"],
            backend=backend,
            state_file=state_db.parent / "edited_state.json",
            stage_dir=stage_dir,
            dry_run=dry_run,
        )

    if enable_albums:
        manifest = build_albums_manifest(albums=merged["albums"], bindings=bindings)
        manifest_path = receipts_root / "latest_albums_manifest.json"
        if not dry_run:
            _atomic_write_json(manifest_path, manifest)
        album_result: dict[str, Any] = {
            "manifest_path": str(manifest_path),
            "manifest_albums_count": len(manifest["albums"]),
        }
        if nas_ssh_host and nas_home_path and not dry_run:
            remote_manifest = f"{nas_home_path.rstrip('/')}/{receipts_root.name}/latest_albums_manifest.json"
            remote_albums = (
                f"{nas_home_path.rstrip('/')}/{albums_root.name}"
                if albums_root is not None
                else f"{nas_home_path.rstrip('/')}/Photos_Albums"
            )
            album_result["projection"] = trigger_nas_album_projection(
                nas_ssh_host=nas_ssh_host,
                nas_home_path=nas_home_path,
                manifest_remote_path=remote_manifest,
                albums_remote_path=remote_albums,
                dry_run=dry_run,
            )
        elif albums_root is not None and not dry_run:
            album_result["projection"] = project_albums_hardlinks(
                photos_root=nas_root,
                albums_root=albums_root,
                manifest_path=manifest_path,
                dry_run=dry_run,
            )
        summary["albums"] = album_result

    status_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(status_dir / "latest_metadata_sync.json", summary)
    return summary
