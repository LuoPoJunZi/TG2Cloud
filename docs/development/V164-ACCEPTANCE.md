# v1.6.4 发布与兼容记录

本版待发布。业务数据库继续使用 schema 3，加入 v1.6.3 的双网关可信升级基线。升级前备份配置、数据库和 Session，已有实例按原部署方式升级。

## 升级与极小盘模式

CloudDrive2 的原网络端点会在探测或别名检查失败时保留。CloudDrive2 和 OpenList 的升级回退使用 Docker Compose 支持的停止超时参数，确认 Bot 停止后再验证升级后数据库快照。

独立 Compose 向导在部署目录可用空间为 2 至不足 9 GiB 时提供显式的极小盘选项。确认后按实际可用空间推荐预算和保留量，二者最低各 1 GiB。常规模式仍使用 20 GB 默认预算和 8 GB 最低保留量。启动前仍要核对镜像、日志、备份及网关缓存所需余量。

## 本地验证

发布前全量回归和 GitHub 检查按实际结果补录。已有回归覆盖 CloudDrive2 端点保留、Docker 连网失败、两 Edition 停止后快照、极小盘交互和 Release 只读预览保护。

## 发布资源

同标签原生双架构检查与资产当前未生成。待核验 `TG2Cloud-v1.6.4-source.tar.gz`、`TG2Cloud-v1.6.4-compose-clouddrive2.tar.gz`、`TG2Cloud-v1.6.4-compose-openlist.tar.gz`、两份 SHA256 清单与共享镜像，不填写虚构摘要。

## 实机验收范围

真实用户 VPS 验收尚未执行。分别验证两种网关的保留配置升级、实际网络故障与恢复，以及约 10 GB 总盘的 Compose 冷安装、镜像拉取后的可用空间、网关启动、WebDAV 和实际转存。
