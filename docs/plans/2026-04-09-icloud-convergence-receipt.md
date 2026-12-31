# 2026-04-09 iCloud Photos 与 NAS 镜像收敛验收回执（历史归档）

> **定位**：本文档归档 `2026-04-08..09` 初次完成 `NAS -> iCloud` 缺项回补、`44` 组双版本冲突裁决及 `plan4 -> plan7` 四轮回归对账的迁移回执。当前现役长期执行的照片管理工作流见 [../icloud-photo-authoritative-workflow.md](../icloud-photo-authoritative-workflow.md)。

## 1. 初次收敛完成项（2026-04-09）

- **NAS 缺失于 iCloud 补充导入**：正式相册 `ImportFromNAS_2026-04-08_v2`（`1,873` 项媒体），并修正 `4` 张 `2000-01-01` 误日期照片为 `2025-09-20`。
- **遗留候删相册降级保护**：旧 `DeleteCandidates_NASAuthoritative_2026-04-08_v2_LEGACY_UNSAFE` 因含至少 `44` 条“同名异内容”双版本冲突，永久降级为只读历史记录，不再作为删除依据。
- **`44` 组双版本冲突裁决与回灌**：按“统一保留旧 iCloud 原件”规则，将 NAS 导入滤镜版 `44` 份迁入 `<nas-mount>/Photos_DeletedFromICloud/2026-04-09/DualVersionConflict_NASImported`，旧 iCloud 原件补回 NAS 原路径并通过 `44/44` SHA-256 校验。
- **工程化同步实现**：原始设计见 [../specs/2026-04-09-icloud-photo-sync-design.md](../specs/2026-04-09-icloud-photo-sync-design.md)，实施计划见 [2026-04-09-icloud-photo-sync.md](2026-04-09-icloud-photo-sync.md) 与独立建仓计划 [2026-04-09-icloud-photo-sync-repo-extract.md](2026-04-09-icloud-photo-sync-repo-extract.md)。

## 2. `plan4 -> plan7` 四轮实盘回归对账回执

1. **`plan4` 首次全量收敛与 `apply_receipt`**：
   - `mirror_count = 778`（`mirrored.copied = 778`、`guard_failed = 0`）
   - `delete_count = 918`（全部安全移入 `Photos_DeletedFromICloud/2026-04-09/icloud-sync-20260409T-plan4`，零硬删、`guard_failed = 0`）
   - `unresolved_count = 18`（`16` 条 Live Photo 未联网拉取配对 `MOV` + `2` 条视频误选 `FullSizeRender.jpeg`）
2. **`plan5 -> plan6 -> plan7` 脚本修复与零残差闭环**：
   - 修复原始媒体拉取与视频主资源选择后，`plan6` 处理 `mirror_count = 19`、`delete_count = 6`、`unresolved_count = 0`；
   - `plan7` 最终回归实现 **`mirror_count = 0`、`delete_count = 0`、`unresolved_count = 0`**，`iCloud Photos` 与 `NAS/Photos` 正式达成确定性收敛。
