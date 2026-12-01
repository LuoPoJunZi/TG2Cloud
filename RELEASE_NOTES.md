## TG2Cloud v1.6.3

本版改进两种网关的一键首次安装，重点覆盖已有 Docker 与外部 HTTPS 入口的小容量主机。

## 主要变更

- 已有 Docker、可复用 Docker Nginx 和有效证书，且安装目录与镜像及构建存储同盘时，CloudDrive2 与 OpenList 共用 3 GiB 安装余量和 3 GiB 磁盘安全线。
- 流式和均衡方案按可用空间计算。1 GB 内存、13.5 GiB 可用空间的模拟中，两种网关均推荐流式优先，暂存 3 GiB。均衡预算为 4 GiB。拉取、构建和启动阶段会复检容量。
- 复用 Docker Nginx 时将配置正文与诊断输出分开读取，保留命令失败检查和原有站点归属校验。

## 升级与验收

加入 v1.6.2 双网关可信升级基线，数据库仍为 schema 3。已有实例按原部署方式升级，并先备份配置、数据库和 Session。CloudDrive2 需要 `/dev/fuse`。

本地全量检查 1,702 项通过、35 项条件跳过。同标签原生双架构检查通过，源码、共享镜像与两版 Compose 部署包均已核验。两种网关在 1 GB VPS 上的真实镜像冷拉取、构建峰值和转存尚待验收。发布资产及验收记录见[本版记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V163-ACCEPTANCE.md)。
