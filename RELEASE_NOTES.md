## TG2Cloud v1.6.2

本版降低 CloudDrive2 的一键部署资源门槛，便于在小 VPS 上安装和验收。

## 主要变更

- 公网和内网一键部署对 CloudDrive2 与 OpenList 均要求至少 **900 MiB** 系统可见总内存。
- CloudDrive2 的推荐磁盘总容量提示调整为 **20 GB**。两种脚本的独立 Docker 数据盘复检门槛一致。向导仍按任务预算、磁盘保留线及各文件系统的可用空间放行。
- CloudDrive2 挂载需要 `/dev/fuse`。运行时按实际可用内存和磁盘空间控制任务放行。独立 Compose 继续使用两版共用的容量检查。

## 升级与验收

已有实例按原部署方式升级。加入 v1.6.1 的两种网关可信升级基线，数据库 schema 仍为 3。升级前请备份配置、数据库和 Session。

本地全量回归、入口与辅助代码的 CI、同标签 Linux 原生双架构验证均通过。源码、两种 Compose 包和共享镜像已核验。1 GiB VPS 的冷启动、真实 Telegram 转存和持续运行安排在发布后验收。检查与资源摘要见[本版记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V162-ACCEPTANCE.md)。
