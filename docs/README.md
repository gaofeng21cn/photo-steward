# Photo Steward Documentation Index

This directory separates **active operational & architectural documentation** from **historical design specs and migration receipts** so day-to-day usage always reflects the current `photo-steward` production baseline.

## 1. Active Operational & Architecture Docs

| Document | Scope |
| :--- | :--- |
| [architecture.md](architecture.md) | System boundaries across the macOS desktop app, unified `photo-steward` CLI (`icloud-photo-sync` alias), local Photos library reader, and NAS mirror |
| [configuration.md](configuration.md) | Configuration schema, precedence, paths, and safe migration settings |
| [automation.md](automation.md) | Manual `plan -> review -> apply` operations, NAS worker, OneDrive backup handoff, and quarantine audit |
| [icloud-photo-authoritative-workflow.md](icloud-photo-authoritative-workflow.md) | Authoritative three-tier ownership rules (`iCloud Photos -> NAS Mirror -> OneDrive Backup`), `sha256` + Live Photo matching, and 30-day quarantine |
| [immich-readonly-external-library.md](immich-readonly-external-library.md) | Exposing the converged NAS mirror to Immich strictly as a read-only external library |
| [installation-management.md](installation-management.md) | Offline `installation inspect`, Sparkle 2 signed desktop updates, and `~/.local/bin` CLI / Codex Skill activation |
| [release.md](release.md) | Packaging, notarization, Ed25519 Sparkle appcast signing, and release verification checklist |

## 2. Historical Design Specs & Migration Receipts (`specs/` & `plans/`)

Point-in-time design proposals, initial repository extraction plans, and initial cutover verification logs preserved for engineering provenance:

- [specs/2026-04-09-icloud-photo-sync-design.md](specs/2026-04-09-icloud-photo-sync-design.md) — Initial content-addressed iCloud-to-NAS sync design specification
- [specs/2026-04-10-icloud-todo-onedrive-design.md](specs/2026-04-10-icloud-todo-onedrive-design.md) — Follow-up manual review queue & OneDrive backup boundary specification
- [plans/2026-04-09-icloud-photo-sync.md](plans/2026-04-09-icloud-photo-sync.md) — Initial sync CLI implementation plan
- [plans/2026-04-09-icloud-photo-sync-repo-extract.md](plans/2026-04-09-icloud-photo-sync-repo-extract.md) — Standalone repository extraction plan
- [plans/2026-04-09-icloud-convergence-receipt.md](plans/2026-04-09-icloud-convergence-receipt.md) — Initial `NAS -> iCloud` backfill, 44 dual-version conflict resolution, and `plan4..plan7` zero-residual convergence receipt
- [plans/2026-04-10-icloud-todo-onedrive.md](plans/2026-04-10-icloud-todo-onedrive.md) — Implementation plan for OneDrive handoff & review queue
