## TG2Cloud v1.6.4

本版改进两种 Edition 的升级故障处理，并为独立 Docker Compose 增加极小盘交互选项。

## 主要变更

- CloudDrive2 升级先检查现有 Docker 网络连接。别名缺失或探测失败时保留原网关端点，避免连网故障造成断连。
- 修正两 Edition 升级回退的 Docker Compose 停止超时参数。确认新 Bot 停止后再验证升级后快照，供人工选择回退路径。
- 独立 Compose 根据可用空间推荐极小盘方案，用户显式启用后可将暂存预算和保留空间下限分别设为 1 GiB。约 10 GB 总盘能否部署取决于系统、镜像和网关缓存占用。
- 仓库只保留最近三份详细验收记录，全部版本更新集中在 CHANGELOG。Release 自动清理默认预览，启用后才可删除旧发布。

## 升级和验收

数据库仍为 schema 3，加入 v1.6.3 双网关可信升级基线。按原部署方式升级并先备份数据库、配置和 Session。低配 VPS、真实网关和转存需要独立实机验收。验证和资产状态见[本版记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V164-ACCEPTANCE.md).
