# iCloud 主源的照片管理工作流

> **当前基线状态**：`iCloud Photos -> NAS 镜像 -> OneDrive 异地备份` 三端单向权威闭环已正式收敛运行（初次切源与 `plan4..plan7` 零残差对账回执归档于 [plans/2026-04-09-icloud-convergence-receipt.md](plans/2026-04-09-icloud-convergence-receipt.md)）。日常 CLI 与 macOS 桌面端操作详见 [automation.md](automation.md) 与 [architecture.md](architecture.md)。

## 1. 核心架构与三端职责边界

所有照片资产遵循严格的**单向权威流**，彻底杜绝三端各自手工编辑引发的双版本冲突或联动误删：

| 层级 | 角色定位 | 操作与变更纪律 |
| :--- | :--- | :--- |
| **`iCloud Photos`**（含共享图库） | **唯一权威主源（Authority）** | 日常新增、整理、删片、日期修正与共享图库协作统一在 `iCloud Photos` 完成；不再绕过 iCloud 直接向 NAS 主目录手工拷入正式照片 |
| **`NAS` (`<nas-mount>/Photos`)** | **受控文件级镜像（Auditable Mirror）** | 不作为人工整理入口；仅通过 `photo-steward`（兼容 `icloud-photo-sync`）经过审阅确认的 `apply` 同步接收 iCloud 新增与隔离移出 |
| **`OneDrive`** | **延迟异地备份（Off-Site Backup）** | 不直接与 iCloud 做双向或即时跟删同步；仅从已稳定的 NAS 镜像单向备份，保留跨周期历史回退能力 |

## 2. 标准日常工作流（`Plan -> Review -> Apply`）

### 2.1 日常新增与变更镜像
1. 新照片与编辑整理先在 `iCloud Photos` 自然产生并同步至本机 Photos Library。
2. 手动在 Photo Steward 桌面应用或 CLI 执行计划扫描，默认按**原始媒体优先（Original Media First）**生成不可变差异计划。
3. 审阅确认新增镜像清单、待隔离清单与未决冲突为零（或符合预期）后，针对精确 `plan_dir` 显式执行 `apply`。
4. NAS 镜像稳定后，由 NAS 侧按需向 OneDrive 执行异地增量备份。

### 2.2 日常删除与 30 天待删隔离池（零直接硬删）
1. 在 `iCloud Photos` 删除照片（Photos 自身“最近删除”仍按系统保留周期管理）。
2. `photo-steward plan` 将 iCloud 当前有效资产清单与 `NAS/Photos` 逐项比对。
3. 对 NAS 存在而 iCloud 已不存在的文件，`apply` **绝不直接硬删**，而是携带完整目录与回执原子移入待删隔离池 `<nas-mount>/Photos_DeletedFromICloud/YYYY-MM-DD/<plan_id>/`。
4. 待删隔离池默认保留至少 `30` 天，仅经独立待删池审计（`quarantine audit`）与人工批准后清理。

## 3. 内容寻址同步判定与冲突保护规则

同步对比严格基于确定性文件内容匹配，不使用仅靠文件名或时间戳的模糊启发式：

- **主判据**：文件全量 `sha256` 校验值。
- **辅助判据**：字节大小、Photos `stablehash`、原始文件名、Live Photo 静态图与配对 `MOV` 双分量映射关系。
- **双分量与冲突铁律**：
  1. 内容哈希完全一致才视为同一资产；Live Photo 的静态主图与配对 `MOV` 独立校验、完整导出。
  2. 若出现“同名但哈希不同，且两端当前库均存在”的双版本项，一律归入 `unresolved` 冲突复核，**既不自动覆盖 iCloud，也不自动隔离 NAS**。
  3. 历史遗留相册 `DeleteCandidates_NASAuthoritative_2026-04-08_v2_LEGACY_UNSAFE` 永久封存为历史参考，严禁作为删除输入。

## 4. NAS 目录契约与审计产物

- `<nas-mount>/Photos`：现役权威主镜像库（可只读挂载给外部浏览服务，详见 [immich-readonly-external-library.md](immich-readonly-external-library.md)）。
- `<nas-mount>/Photos_DeletedFromICloud`：来自主源删除的隔离待删池（按日期与 `plan_id` 分目录留存）。
- `<nas-mount>/Photos_SyncLogs`：每次 `plan` 与 `apply` 的不可变审计清单、媒体清单与执行回执（`apply_receipt.json`）。

标准手动执行入口（详见 [automation.md](automation.md)）：

```bash
photo-steward plan
photo-steward apply --plan-dir <nas-mount>/Photos_SyncLogs/YYYY-MM-DD/<plan_id>
```
