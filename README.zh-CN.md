<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/photo-steward-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/photo-steward-logo.webp" />
    <img src="assets/branding/photo-steward-logo.webp" alt="Photo Steward logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><a href="./README.md">English</a> | <strong>中文</strong></p>

<p align="center">
  <a href="https://github.com/gaofeng21cn/photo-steward/releases/latest"><img src="https://img.shields.io/github/v/release/gaofeng21cn/photo-steward?label=Latest%20release" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/macOS-13%2B-blue?logo=apple&logoColor=white" alt="macOS 13+">
</p>

<h1 align="center">Photo Steward</h1>

<p align="center"><strong>面向 macOS 的受控照片镜像与备份协调器</strong></p>
<p align="center">iCloud Photos 作为唯一权威来源 · 先审计划再变更 · 数据始终留在本机和 NAS</p>

> **一体化安装版本。** Photo Steward 是独立的 macOS 应用，采用
> [Apache-2.0 许可证](./LICENSE)公开发布。发布包内置同步运行时、
> osxphotos 图库后端、CLI、Codex Skill 和首次配置向导。

Photo Steward 用来协调本机 macOS Photos 图库、iCloud Photos 与 NAS 镜像。它先生成可审计的计划，解释差异，再在用户明确确认后变更镜像端。它不是云端相册、反向同步工具，也不是通用的照片资产管理系统。

`photo-steward` 是 CLI 与 Codex Skill 的唯一标识。为避免破坏已有脚本，仍保留 CLI `icloud-photo-sync` 作为兼容名称。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/photo-steward-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/photo-steward-overview.webp" />
    <img src="assets/branding/photo-steward-overview.webp" alt="Photo Steward 受控照片镜像流程总览" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## 面向用户

### 它解决什么问题

- **iCloud Photos 始终是唯一权威来源。** NAS 和异地备份只是镜像或备份，不会反过来判定图库里什么才是最新版本。
- **任何变更先有计划。** 只有用户手动要求时才生成计划，后台不会自动扫描或执行照片镜像。
- **只存在于镜像端的文件进入待删池。** 系统将它们移入带日期、可复核的隔离位置，而不是直接永久删除。
- **必须有成功回执。** 只有精确计划通过安全校验并完成目标端回读后，状态才会更新为成功。

### 日常怎么用

1. 从菜单栏打开 **Photo Steward**，或在 Codex 中要求检查照片中心。
2. 刷新状态；需要时生成一份新的同步计划。
3. 查看数量、数据量、未解决项目，以及准备移入待删池的文件。
4. 只有当计划完全符合预期时，才确认执行这一个精确计划。
5. 执行后读取回执和状态总览。

菜单栏 App 是控制台，不是第二套同步逻辑。它和 Codex Skill 调用的都是同一个确定性 CLI。

### 隐私与数据

仓库只包含源代码、测试、公共示例和文档。以下内容只应保留在用户自己的 Mac 或 NAS，绝不能提交到 Git：

- 真实 Photos 图库、导出的照片、清单、SHA-256 索引、计划、执行回执、SQLite 状态库和日志；
- NAS 主机名、挂载路径、账号名称和本机绝对路径；
- 云端令牌、密码、签名证书和开发者凭据。

私有配置文件默认位于：

```text
~/Library/Application Support/OPL/config/photo-steward/config.toml
```

该文件会以 `0600` 权限创建。密码和令牌应交给 macOS Keychain、NAS 挂载机制或备份工具自己的凭据存储，而不是写进配置文件。可提交的脱敏示例见 [`config/photo-steward.example.toml`](./config/photo-steward.example.toml)。

### 快速开始

Photo Steward 提供两种初次安装方式。

**方式 A：Homebrew（推荐）**

```bash
brew tap gaofeng21cn/one-person-lab
brew install --cask photo-steward
open -a "Photo Steward"
```

**方式 B：固定直链下载 DMG**

从
[`releases/latest/download/Photo-Steward.dmg`](https://github.com/gaofeng21cn/photo-steward/releases/latest/download/Photo-Steward.dmg)
下载通用架构、已签名并完成公证的磁盘镜像，同时下载
[`Photo-Steward.dmg.sha256`](https://github.com/gaofeng21cn/photo-steward/releases/latest/download/Photo-Steward.dmg.sha256)；
也可以前往[最新发布页](https://github.com/gaofeng21cn/photo-steward/releases/latest)下载。
校验下载文件：

```bash
shasum -a 256 -c Photo-Steward.dmg.sha256
```

校验通过后，将 `Photo Steward.app` 拖入 `/Applications` 并打开，完成首次向导。
之后可在应用内通过 Sparkle 2 的“检查更新…”升级，或在使用 Homebrew 安装时运行
`brew upgrade --cask photo-steward`。

无论选择哪种方式，首次向导中都需要选择：

首次启动时，App 会先自动查找 `~/Pictures` 下的 Photos 图库；如果本机有多个图库，
可以点击“更改”。你只需选择已经挂载的 NAS 照片镜像目录。完成初始化后，仍可在
控制台左侧的“设置”中查看实际生效的配置文件、挂载点和照片目录，或重新选择 NAS 目录；
App 会再次校验挂载并更新私有配置。

随后 App 会自动安装内置运行环境、`~/.local/bin` 下的 CLI、`~/.codex/skills`
下的 `photo-steward` Skill，生成并校验私有配置，并请求 Photos 访问权限。它不会安装
Mac 或 NAS 定时任务；如果已有配置损坏，重新完成向导会安全地重建这份
私有配置。不需要安装 Python、Swift，不需要 clone 仓库，也不需要手工编辑 TOML。

仓库中的安装脚本只面向开发和测试：

```bash
./scripts/install_local.sh
./scripts/install_menu_bar_app.sh
```

正式 App 的用户不需要执行这些脚本。

字段解释、配置优先级和迁移说明见 [`docs/configuration.md`](./docs/configuration.md)。

## 它如何工作

```text
iCloud Photos / 本机 Photos 图库
              |
              v
       确定性清单与 SHA-256 匹配
              |
              v
          生成受控计划
              |
              +--> 在 Codex 或 macOS 控制台中审阅
              |
              v
       明确确认后执行，并回读目标端
              |
              v
      NAS 镜像、待删池与执行回执
```

只要存在未解决项目，`apply` 就会被阻止。日期修正会被视为一次重定位：系统先在新日期目录生成镜像项，再在同一份受控计划中把旧位置移入待删池。直接复制文件或凭肉眼判断重复，不能替代这个流程。

## 面向 Agent

Codex Skill 是对话入口；确定性的 CLI 才拥有配置解析、计划、安全校验、执行和回执。不要在提示词、Skill 脚本或 GUI 中另写一套同步逻辑。

```bash
photo-steward config validate
photo-steward preflight
photo-steward status --scope photo --format json
photo-steward plan-job
```

执行计划前，Agent 必须读取 `plan_summary.json` 与相关清单，解释 `mirror_count`、`delete_count`、`unresolved_count`、总数据量和待删池影响，并取得用户对精确计划目录的明确同意。随后只能执行：

```bash
photo-steward apply-job --plan-dir <精确计划目录>
```

只有读取执行回执和最新 JSON 状态后，才能宣称任务完成。

App 安装的是本地 Skill，不会静默安装远程 Codex 插件，不会替用户授予 Codex
权限，也不会上传照片。安装完成后，新建 Codex 任务即可发现该 Skill。

配置优先级依次为：操作命令中的显式参数、全局 `--config`、`PHOTO_STEWARD_CONFIG`、兼容变量 `ICLOUD_PHOTO_SYNC_CONFIG`、私有活动配置指针、默认私有路径。`config activate` 会更新该私有指针，使 macOS App 与手动 CLI 始终使用同一份配置。全局参数必须写在子命令之前：

```bash
photo-steward --config /绝对路径/config.toml preflight
```

macOS App 读取默认私有路径，手动 CLI 可以用全局 `--config` 明确选择其他配置。

### 手动运行

Photo Steward 不安装或恢复后台计划任务。需要检查差异时，在 App 中点击“生成新计划”，或手动运行：

```bash
photo-steward preflight
photo-steward plan-job
```

计划必须在 App 或 Codex 中完整审阅后，针对精确计划目录手动确认执行。NAS worker、OneDrive 备份和待删池审计也只保留手动入口。详细操作见 [`docs/automation.md`](./docs/automation.md)。

## 架构

- **CLI：** 可测试、可脚本化的命令契约，也是同步语义的唯一所有者。
- **Codex Skill：** 负责检查状态、解释计划和组织审批。
- **macOS 控制台：** 显示健康状态、进度、待审计划并获取确认。

手动 wrapper 和 App 都调用同一个 CLI。详细边界见 [`docs/architecture.md`](./docs/architecture.md)。

## 当前版本

Photo Steward 的 Python 包与通用架构 macOS App 使用同一产品版本号。App 归档与
OCI Package 是同一版本的两种安装形式，均由同一标签的源码构建。通用架构 App 已内置 CLI 运行环境、
内置通用架构 `osxphotos` 图库后端、Codex Skill、首次启动向导、App 内 NAS 配置和可逐项查看的
照片计划。公开下载包已使用 Apple Developer ID 签名，完成 Apple 公证并附加票据，
可通过 Gatekeeper 验证。普通用户只需要从最新发布页安装 App；源码仓库和 checkout
软链接安装器保留给贡献者。

文档中出现 iCloud 和 Photos 只是为了说明支持的 Apple 平台能力；Photo Steward
是独立软件，与 Apple 无隶属关系。Apache-2.0 许可证不授予使用 Apple、iCloud
或 Photos 商标的权利。

发布验证流程见 [`docs/release.md`](./docs/release.md)，完整文档目录与历史设计归档索引见 [`docs/README.md`](./docs/README.md)。

## 许可证

Photo Steward 采用 [Apache License 2.0](./LICENSE) 发布。以后加入第三方组件时，必须保留其原有许可证和归属声明。

## 验证

运行 `python3 scripts/materialize_package.py --check` 核对根 `opl-package.json`（`opl.package.v2`）清单与 owner 入口，并用 Framework `opl pack inspect . --json` 与 `opl pack build . --no-write-lock --json` 校验发布打包。

```bash
python3 -m pytest tests -q
swift build --package-path app/PhotoCenterMenuBar -c release
zsh tests/test_menu_bar_app.sh
zsh tests/test_launchd_job.sh
zsh tests/test_install_local.sh
zsh tests/test_automation_common.sh
zsh tests/test_release_packaging.sh
zsh tests/test_runtime_bundle.sh
```

## Agent 与共享审阅界面

Package 的状态和计划视图由 Photo CLI 直接输出：`status --view`、`pending-plan --view`。后者可加 `--plan-dir <精确目录>` 重开已完成或中断的计划，不依赖待办指针。`review-view --plan-dir` 返回同一共享视图，`plan-details --plan-dir` 返回对应机器数据。计划 revision 绑定计划文件字节及镜像/隔离目录。

共享执行调用 `apply-reviewed-plan`，绑定 `plan_dir`、`plan_revision`、`request_id`，仍由原 `run_apply_job` 执行并保留原文件状态/内容守卫。Agent 与 UI 都可回读同一 operation/receipt；旧计划或目标变化在执行前拒绝，领域执行始终消费同一份已校验计划字节；旧目标/版本的回执显示冲突，不能冒充当前成功。重复请求不重复执行。部分完成或结果未知时先检查原回执和目标，再生成并审核剩余工作的新计划。没有 UI 也可直接使用这些 JSON 命令。

新 descriptor 需要匹配版本 CLI；本次源码改动不替换已安装 App。合成测试验证领域交接与本地文件操作，真实 Photos/NAS 权限、安装及跨宿主 UI 分别验收。

## OPL 软件中心

Photo Steward 是一个 OPL MiniApp，桌面、CLI、Skill 和共享 MCP 审阅界面属于同一产品。正式安装与开发源码可以并存；软件中心选定唯一激活实例后，桌面、Agent 和 CLI 共用其运行时。

`photo-steward installation inspect --json` 离线回读真实版本、路径、激活状态及可用操作。正式版桌面应用内置 Sparkle 2 自动检查与 Ed25519 签名更新（通过 `Photo-Steward.dmg` 与 `appcast.xml`）；`installation` 仅负责轻量级 `~/.local/bin` CLI、Codex Skill 激活与开发源码软链接管理，不触碰照片、配置、计划与回执。详见[安装管理](docs/installation-management.md)。
