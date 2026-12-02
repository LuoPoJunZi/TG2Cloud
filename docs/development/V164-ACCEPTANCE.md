# v1.6.4 发布与兼容记录

[v1.6.4 正式版](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.4)已发布。业务数据库继续使用 schema 3，加入 v1.6.3 的双网关可信升级基线。升级前备份配置、数据库和 Session，已有实例按原部署方式升级。

## 升级与极小盘模式

CloudDrive2 的原网络端点会在探测或别名检查失败时保留。CloudDrive2 和 OpenList 的升级回退使用 Docker Compose 支持的停止超时参数，确认 Bot 停止后再验证升级后数据库快照。

独立 Compose 向导在部署目录可用空间为 2 至不足 9 GiB 时提供显式的极小盘选项。确认后按实际可用空间推荐预算和保留量，二者最低各 1 GiB。常规模式仍使用 20 GB 默认预算和 8 GB 最低保留量。启动前仍要核对镜像、日志、备份及网关缓存所需余量。

## 本地验证

本地全量 Python 检查 1,757 项，1,722 通过、35 条件跳过。ShellCheck、仓库检查、Ruff、字节码编译和文档站 40 项测试通过。已有回归覆盖 CloudDrive2 端点保留、Docker 连网失败、两 Edition 停止后快照、极小盘交互和 Release 只读预览保护。

## 发布提交与 CI

辅助提交 A `bb83c50e717627aa38cf31feb9cc1cf3efc54ee3` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46823798095)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46823812424)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46823830443)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46823787865)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46823846549)。两个公开入口固定同一个 A SHA，VPS 与局域网入口的公开脚本已和 Tag 内文件核对一致。

入口提交 B `ff74f92b39e80374bf1c4ceb7e14f7fcefd0b0ec` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46824388726)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46824388654)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46824388598)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46824388580)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46824388688)。正式 Tag 指向该提交。

## 发布资源

[v1.6.4 Release](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.4)已核验。同标签原生双架构验证与[源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46825053756)通过，[Compose 双架构发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46826310736)通过。下载的五份资产均与 GitHub 记录及对应 SHA256 清单核对一致。源码与 Tag 归档一致，两个 Compose 部署包使用同一个固定镜像，并与该 Tag 的模板、管理工具和 HTTPS 工具核对一致。ARM64 首轮遇到 Ubuntu 软件源同步期间的索引大小不匹配，原 Tag 重跑该作业后通过。

| 资产 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `384fffe32013211db836c165c7933cff76e0aa3d3b20343be0fb5735ee976412` |
| `SHA256SUMS.txt` | `e8687ed01be52b69421cd589468f7d1ecf58b00e0c94fa21fb7aadf59043e66e` |
| `TG2Cloud-v1.6.4-compose-clouddrive2.tar.gz` | `8eef9fb5516e72bf441ff83be95b475d43ceb87469d3618ec0b31931c912f696` |
| `TG2Cloud-v1.6.4-compose-openlist.tar.gz` | `2b1fa3488d1e695478e9f776bf0cf0361af07bb8258321e1b974144fe520bd2e` |
| `TG2Cloud-v1.6.4-source.tar.gz` | `d02883409b67ce740db6a910b2d36ca84002c2bf3a0b32cd7aa05c0af153bb61` |

共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:a597375ac718efa50478779cdc3855113777a120f4b1d108135bfb5698f310bf`。已核验 Linux AMD64 和 ARM64 两个镜像的提交、版本和非 root 运行标识。

## 实机验收范围

真实用户 VPS 验收尚未执行。分别验证两种网关的保留配置升级、实际网络故障与恢复，以及约 10 GB 总盘的 Compose 冷安装、镜像拉取后的可用空间、网关启动、WebDAV 和实际转存。
