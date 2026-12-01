# v1.6.3 发布与兼容记录

发布状态为待发布。本版保留数据库 schema 3，新增 v1.6.2 的两种网关可信升级基线。升级前备份配置、数据库和 Session。

## 适用条件

CloudDrive2 和 OpenList 已有 Docker、可复用外部 Docker Nginx 和有效证书，且安装目录、镜像及构建缓存位于同一文件系统时，一键首次安装共用 3 GiB 安装余量和 3 GiB 磁盘安全线。向导根据可用空间计算预算，安装过程中复查余量。CloudDrive2 需提供 `/dev/fuse`。

## 验证范围

本地全量检查 1,737 项，1,702 通过、35 项条件跳过。在系统可见内存符合 900 MiB 门槛、18.1 GiB 总盘和 13.5 GiB 可用的合成场景中，两种网关均推荐流式 3 GiB，均衡 4 GiB。两种方案均保留 3 GiB。双网关容量、架构、部署与 VPS 规划的 56 项定向回归和 ShellCheck 通过。

## 辅助代码与在线入口

辅助提交 A 为 `6c4e9de0f3bc26635e4cac29c75a2921ac17dd35`。公开 Git 对象中的 80 个 helper 文件与本地一致，5 个匿名下载样本逐字节一致。仓库、文档、站点与 VPS 安装器检查通过。A 保持原公开入口版本，原生测试中的四项发布元数据测试在两架构上因入口版本仍为 v1.6.2 拒绝通过。入口提交同步两个固定 pin 与 VPS 入口版本后，重新完成全部适用检查才创建 Tag。

- [辅助提交测试记录](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46557994902)
- [VPS 安装器检查](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46557994741)

## 发布资源

同标签原生双架构检查与资产当前未生成。待核验 `TG2Cloud-v1.6.3-source.tar.gz`、`TG2Cloud-v1.6.3-compose-clouddrive2.tar.gz`、`TG2Cloud-v1.6.3-compose-openlist.tar.gz`、SHA256 清单与共享镜像，不填写虚构摘要。

## 低配 VPS 实机验收

真实用户 VPS 验收尚未执行。使用满足条件的宿主，分别用没有 TG2Cloud 镜像缓存的独立实例验证两种网关。记录执行前与安装期间的可用空间、镜像拉取及构建时的最低剩余空间、实际 Bot 与 CLI 版本、容器健康和 HTTPS。确认网关配置后，用自有小文件验证实际转存。若业务就绪提示内存不足，记录启动后的实际可用内存和等待原因。
