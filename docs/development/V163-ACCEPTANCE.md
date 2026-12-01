# v1.6.3 发布与兼容记录

2026-12-01，[v1.6.3 正式版](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.3)已发布。本版保留数据库 schema 3，新增 v1.6.2 的两种网关可信升级基线。升级前备份配置、数据库和 Session。

## 适用条件

CloudDrive2 和 OpenList 已有 Docker、可复用外部 Docker Nginx 和有效证书，且安装目录、镜像及构建缓存位于同一文件系统时，一键首次安装共用 3 GiB 安装余量和 3 GiB 磁盘安全线。向导根据可用空间计算预算，安装过程中复查余量。CloudDrive2 需提供 `/dev/fuse`。

## 验证范围

本地全量检查 1,737 项，1,702 通过、35 项条件跳过。在系统可见内存符合 900 MiB 门槛、18.1 GiB 总盘和 13.5 GiB 可用的合成场景中，两种网关均推荐流式 3 GiB，均衡 4 GiB。两种方案均保留 3 GiB。双网关容量、架构、部署与 VPS 规划的 56 项定向回归和 ShellCheck 通过。

## 辅助代码与在线入口

辅助提交 A 为 `6c4e9de0f3bc26635e4cac29c75a2921ac17dd35`。公开 Git 对象中的 80 个 helper 文件与本地一致，5 个匿名下载样本逐字节一致。仓库、文档、站点与 VPS 安装器检查通过。A 保持原公开入口版本，原生测试中的四项发布元数据测试在两架构上因入口版本仍为 v1.6.2 拒绝通过。入口提交 B 为 `7a793ec32e5bb816ab0f1097034bdc4ed5fa0c38`。同步两个固定 pin 与 VPS 入口版本后，全部五组检查通过，正式 Tag 指向 B。

- [辅助提交测试记录](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46557994902)
- [VPS 安装器检查](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46557994741)

## 发布资源

入口 B 的[原生测试](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46558799412)与[VPS 安装器检查](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46558799499)通过。[同标签原生双架构源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46559431847)与[镜像和 Compose 部署包](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46560000822)均通过。

匿名下载校验全部五个资产。源码包的 416 个文件逐字节与 Tag 一致。两套 Compose 部署包和同标签源码及镜像摘要重建的包内容一致。

| 资产 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `4c3487c93e2c55b6c040e98925e161b246fac2a343682d28a3a6b69f1bf6bece` |
| `SHA256SUMS.txt` | `860e4884e69ded29cc12853d1984d7be361000c2e7fc907ff934a2eb42a8ab77` |
| `TG2Cloud-v1.6.3-compose-clouddrive2.tar.gz` | `d3f9f6463bf1d6fadf939f2155a8cc05026987769016cbfa78bcf4507bad6875` |
| `TG2Cloud-v1.6.3-compose-openlist.tar.gz` | `575231613a07737648004daacf1dd807dbdfdc445f8d590e496b069a2923b058` |
| `TG2Cloud-v1.6.3-source.tar.gz` | `f58965ef3d275a3f2593617c2e24881a1942aa090afd6984e0cb22b7aa2e84f3` |

共享镜像为 `ghcr.io/luopojunzi/tg2cloud@sha256:a5496155e7397daf4417f42e12053723748034e4527709b22062450f187cbb70`。匿名核验两架构、非 root 用户、版本和提交标签。

| 平台 | 镜像摘要 |
| --- | --- |
| Linux AMD64 | `sha256:545c6f0b409601e3c499ca195a63ae79ef609f8c765b38444101e94aea7a85e8` |
| Linux ARM64 | `sha256:f63304c420d2d0cc0bba66de5614e8b942a342f68b185a1243228c4f20d190ef` |

## 低配 VPS 实机验收

真实用户 VPS 验收尚未执行。使用满足条件的宿主，分别用没有 TG2Cloud 镜像缓存的独立实例验证两种网关。记录执行前与安装期间的可用空间、镜像拉取及构建时的最低剩余空间、实际 Bot 与 CLI 版本、容器健康和 HTTPS。确认网关配置后，用自有小文件验证实际转存。若业务就绪提示内存不足，记录启动后的实际可用内存和等待原因。
