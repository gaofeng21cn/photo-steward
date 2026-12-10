# Immich External Library Read-Only Bridge

Photo Steward enforces **iCloud Photos as the single authoritative write source (SSOT)**. Downstream NAS viewers and AI search engines (such as Immich) should consume `mirror.photos_root` strictly as a **read-only External Library** (`read_only: true` / `:ro`) so two systems never compete to mutate, rename, or delete master assets.

## Generate Compose Override & `.immichignore`

Run:

```bash
photo-steward immich-preset --mirror-root /Volumes/NAS/PhotosMirror --out docker-compose.immich-external.override.yml
```

1. Merge or pass `-f docker-compose.immich-external.override.yml` when starting `immich-server`.
2. In Immich Administration -> External Libraries, add `/usr/src/app/external/icloud-mirror` and paste the generated `.immichignore` exclusion patterns (`quarantine`, `deleted_pool`, `staging`) so isolated/quarantined assets never appear in family timelines.
3. Schedule weekly background verification across 7 daily shards without saturating SMB bandwidth:

```bash
photo-steward scrub --mirror-root /Volumes/NAS/PhotosMirror --shard "$(date +%w)/7" --json
```
