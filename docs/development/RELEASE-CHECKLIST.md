# 发布检查清单

本页面向维护者。用户安装、升级见[VPS 指南](../VPS-INSTALL.md)、[内网指南](../LAN-INSTALL.md)和[Compose 教程](../COMPOSE.md)。版本唯一来源为 `src/tg2cloud/version.py`；文档整理本身不提升版本。当前正式版的发布事实见[v1.6.9 记录](V169-ACCEPTANCE.md)，以下步骤供后续维护复用。

## 1. 本地准备

- 确认分支、HEAD 和已有修改；保护私有配置、本地归档和用户数据。
- 描述本版实际改动、兼容边界、数据库迁移及回退；没有迁移就不宣称需要重建数据库。
- 核对前一正式版的可信升级基线、两 Edition 资源和递归清单。
- 更新 CHANGELOG、RELEASE_NOTES、安装入口版本和网站元数据；未实际发布时网站保持待发布状态。
- 新增能力补齐异常回归，运行[开发检查](DEVELOPMENT.md)，记录通过、失败、条件跳过与未执行项。

可生成审阅计划，下面的目标版本仅为示例，须高于当前版本：

```bash
python -B .github/scripts/prepare_release.py --version 1.6.10 --directory build/release-plan-1610
python -B .github/scripts/maintenance_preflight.py --previous-tag v1.6.8 --json
```

工具不提交、不推送、不创建 Tag，也不安装到 VPS。候选目录必须全新，不为了通过预检放宽规则。

获得发布授权后，首次准备的提交可统一使用 `release: TG2Cloud vX.Y.Z`，正文写明 A、B 和发布记录各自的改动。

## 2. 辅助 A 与入口 B

1. 审阅并在授权后公开 helper 提交 A，使用真实不可变 SHA，记录其 CI 结果。
2. `prepare_bootstrap.py` 校验 `packaging/bootstrap-manifest.json`、`runtime-manifest.json`；新增模块时先审阅，再显式重新生成清单。
3. 生成入口候选，把公开入口 B 的 helper pin 指向经核验的 A；不可自指、伪造 SHA 或改为 moving main。
4. 检查两个入口的 helper 清单、字节内容和版本标识。过渡提交有失败时保留原结果，修复后使 B 全部适用 CI 通过，再建立正式 Tag。

```bash
python -B .github/scripts/prepare_bootstrap.py --directory build/bootstrap-candidate
python -B .github/scripts/release_metadata.py --tag v1.6.9
```

只生成候选或检查元数据不代表已经发布。当前 helper 身份及实际 A/B 结果见[当前发布记录](V169-ACCEPTANCE.md)。

## 3. 源码发布

- 明确授权后创建唯一版本 Tag，不移动已有 Tag；发布只从不可变 Tag 取源码。
- `release.yml` 等待同标签原生双架构的测试、依赖审计、两 Edition Docker／网关／FUSE 和隔离代理验证。
- 源码只打包一次，发布任务下载同一 artifact，核验后上传 `TG2Cloud-vX.Y.Z-source.tar.gz` 与 `SHA256SUMS.txt`。
- 不用本机重打包产物替换 Actions 资产，不覆盖历史 Release。

## 4. Compose 镜像与部署包

源码 Release 完整成功后，明确选择该正式稳定 Tag，人工触发 `compose-images.yml`：

- 同 Tag 分别原生构建两种架构，检查实际版本、revision、平台和非 root 运行。
- 发布／核验共享 GHCR index，确认可匿名读取；两 Edition 包固定同一真实镜像 digest。
- 附加两份 Compose 包与 `COMPOSE-SHA256SUMS.txt`，不替换源码原资产。
- 下载实际资产，比对清单、GitHub 资产 digest、Tag 源码、包内 helper 和镜像身份；校验和不是数字签名。
- Compose format 3 同时核验 `manage.sh`／`https.sh`、全部 helper 和两版模板；原生测试确认 Bot 环境不包含 OpenList 管理员密码，Docker 实际内存／CPU／进程数限制匹配配置。
- 回归 format 1／2 的静态格式校验、完整 format 2 旧实例升级，以及无 helper 的 format 1 安全停止；保留数据库／Session 原路径，验证升级失败前后两种回退边界、外部 WebDAV 共存和单 Edition 清理。在真实网关验收前不把模拟写成实机通过。
- 共享代码变更须分别复验公网／内网一键脚本和 Compose：安装、保留配置升级、管理菜单、监听终端、备份／回退及卸载归属；任一容器或目录混入另一模式标记时拒绝操作。完整离线 CLI 在无 Bot 依赖、非项目工作目录仍须能打开各入口帮助。

## 5. 文档与安装目标复核

资产验证后才把网站 `publishedVersion`、`releaseStatus`、下载链接和摘要改为实际发布状态；同步 README、docs 与网站，并运行网站构建和全部测试。每次新稳定版验收就绪后，主分支 `docs/development/V*-ACCEPTANCE.md` 仅保留最近三个正式稳定版：将超出的最老一版移出主分支文件树，并在 `CHANGELOG.md` 与 `website/docs/changelog.md` 中改为归档前不可变提交 SHA 链接，同步精简 `docs/README.md` 索引。

核对公开入口实际解析的新稳定 Release、Bot 与离线 CLI 版本，以及 Tag 和资产没有被移动或替换。历史下载随三版保留规则清理后不再保留官方附件，但全部历史版本事实留在 CHANGELOG；旧验收记录使用固定历史提交链接，不在现行教程中累积旧 pin。

## 6. 发布后实机验收

使用独立测试实例，分别验证新装、保留配置升级、CLI／Bot 实际版本、手动转存、监听、家庭共享、磁盘保护、两种网关及公网／内网入口。Compose 单独验收默认访问、HTTPS、已有代理导出、共享路由保护和移除。

真实 DNS／ACME、手机 Range、证书长期续期与生产恢复不能由 CI 推定通过。恢复演练使用隔离目录；未经授权不连接 VPS、不删除云端文件、不覆盖生产数据库。失败先保留现场、备份和脱敏日志，再按匹配版本制定恢复措施。

## 7. Actions 记录自动维护

[Actions history cleanup](../../.github/workflows/actions-cleanup.yml) 在主分支的 `Compose images and bundles` 成功完成后运行；源码、共享镜像及两版部署包已走完原发布验证。源码刚创建 Release 时、发布失败或取消时不执行自动清理，不改变现有发布步骤。

- 全局保留最新 50 条；额外保留成功的 `release`／Compose 发布记录、当前受跟踪 Markdown 文档引用的 CI，以及本次清理与触发它的发布记录。因此总量可以超过 50 条。
- 所有运行中、排队、等待审批或未知状态均保留；只删除其他已完成旧记录，删除前重新检查状态、修订与重跑次数。状态变化或服务端拒绝时保留，不强制删除。
- 清理读取所有分页后先保存计划，再记录逐项结果并重新核对保护集合。遇 API 异常或限流无法完成时保留审计并报告失败；不会回退已发布版本。手动重跑会重新读取现状，不依赖上次未完成的删除计划。
- 在 Actions 选择本工作流可手动运行，默认 `dry_run=true` 只预览；只有显式关闭预览才删除。审计清单和结果作为 `actions-cleanup-audit` 产物保留 30 天，不包含凭据、个人 Session 或完整运行环境。

工作流只从自身可信主分支修订读取维护代码，不执行触发事件分支或下载产物中的代码。Token 仅需 `contents: read` 和 `actions: write`，删除接口仅允许本仓库单个 Actions run；不修改代码、Tag、Release 文件、GHCR 镜像或仓库保留期限，也不操作 VPS。此维护不需要提升 TG2Cloud 版本。GitHub 自身的过期策略仍然有效，保留规则不代表永久保存历史日志。

## 8. 正式 Release 三版自动保留

[Release retention cleanup](../../.github/workflows/release-cleanup.yml) 与 Actions 清理同源，在主分支的 `Compose images and bundles` 成功完成后触发，由主分支 `.github/scripts/cleanup_releases.py` 维护正式 Release 数量，同样不提升 TG2Cloud 版本：

- 按数值语义版本 `vMAJOR.MINOR.PATCH` 保留最近三个正式稳定版 Release 及其 5 个官方附件；草稿（`draft`）、预发布（`prerelease`）及非稳定格式标签既不计入三版名额、也不列入删除。
- 只调用显式正整数 ID 的 `DELETE /repos/{owner}/{repo}/releases/{id}` 删除旧 Release 页面与附件，**绝不删除 Git Tag、Git 提交历史、GHCR 镜像、可信升级基线目录（`baselines.py`）或 Actions 历史记录**；删前如仍存在依赖未录入 `baselines.CATALOG` 的极早版本直接下载场景，先在预览中复核。
- 仅在同时确认“当前主分支工作流、无并发发布（`release.yml` / `compose-images.yml` 无运行或排队中）、本次触发版本确为最新稳定版、`/releases/latest` 对齐、5 个官方附件齐全、对应 Tag 可解析出 commit、共享双架构 GHCR 镜像可用、`install.sh` / `install-lan.sh` 版本一致”后才允许自动删除；后台重跑旧标签、发布失败或缺少任意产物时自动安全跳过。
- 每次串行删除前都会重新全量拉取当前 Release 列表核对最新保留集合并单独复检目标状态；遇并发变动或限流立即保留或停止，不重试过时删除。
- 自动触发默认只生成预览。维护者确认首次预览的清理清单、文档链接和旧版附件下载依赖后，可在仓库 Actions 变量中将 `TG2CLOUD_RELEASE_AUTO_DELETE` 设为 `true`，启用以后每次完整发布后的自动清理。变量缺省或为其他值时保持预览。
- 手动触发默认 `dry_run=true`。只有维护者明确选择 `dry_run=false` 才请求本次执行。每次运行生成保留 30 天的 `release-cleanup-audit` 产物，草稿仅计数。拒删或库存变化造成保留目标未达成时记录剩余候选，部分完成的执行以失败状态退出。
