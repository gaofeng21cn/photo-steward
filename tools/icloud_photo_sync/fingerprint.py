from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .native_scan import native_hash_batch
from .state import StateStore
from .utils import file_state_token, sha256_file


@dataclass(frozen=True)
class FingerprintResult:
    sha256: str
    bytes_count: int
    state_token: str


class FingerprintService:
    def __init__(
        self,
        store: StateStore,
        hasher: Callable[[Path], str] | None = None,
    ) -> None:
        self.store = store
        self.hasher = hasher or sha256_file

    def prewarm_batch(self, source_kind: str, entries: list[tuple[str, Path]]) -> int:
        """Batch-hash uncached paths in parallel via native opl-fs-scan when using default sha256_file."""
        if self.hasher is not sha256_file or len(entries) < 2:
            return 0
        uncached: list[tuple[str, Path, str]] = []
        for resource_key, path in entries:
            try:
                token = file_state_token(path)
            except OSError:
                continue
            if self.store.get_cached_fingerprint(source_kind, resource_key, token) is None:
                uncached.append((resource_key, path, token))
        if len(uncached) < 2:
            return 0
        batch_hashes = native_hash_batch([p for _, p, _ in uncached])
        if not batch_hashes:
            return 0
        warmed = 0
        for resource_key, path, token in uncached:
            hit = batch_hashes.get(str(path))
            if hit is None:
                continue
            digest, bytes_count = hit
            self.store.upsert_cached_fingerprint(
                source_kind=source_kind,
                resource_key=resource_key,
                state_token=token,
                sha256=digest,
                bytes_count=bytes_count,
            )
            warmed += 1
        return warmed

    def fingerprint_path(self, source_kind: str, resource_key: str, path: Path) -> FingerprintResult:
        token = file_state_token(path)
        cached = self.store.get_cached_fingerprint(source_kind, resource_key, token)
        if cached is not None:
            return FingerprintResult(
                sha256=cached.sha256,
                bytes_count=cached.bytes_count,
                state_token=token,
            )

        sha256 = self.hasher(path)
        bytes_count = path.stat().st_size
        self.store.upsert_cached_fingerprint(
            source_kind=source_kind,
            resource_key=resource_key,
            state_token=token,
            sha256=sha256,
            bytes_count=bytes_count,
        )
        return FingerprintResult(sha256=sha256, bytes_count=bytes_count, state_token=token)
