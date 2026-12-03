# Photo Steward

macOS 个人照片治理管家（`opl.package.v2`，`identity.id=photo-steward`），统一协调 iCloud Photos、本地库、Google Photos 审核与 NAS 镜像同步。

## 核心边界与安全底线
- **NAS 与删除安全不可妥协**：严禁绕过 `mounts.py` 挂载核验或 `deleted_pool.py` 软删除保护池直接物理抹除用户照片。
- **本地自由度**：允许本地开发目录或已装 Skill 在本机调试微调，不以 `.runtime-manifest` 自哈希或字节指纹阻断激活。
- **验证入口**：修改同步、规划或安装逻辑后运行 `pytest -q`。
