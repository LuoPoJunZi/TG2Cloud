# v1.6.5 发布与兼容记录

状态：待发布。数据库沿用 schema 3，加入 v1.6.4 的双网关可信升级基线。升级前备份配置、数据库和 Session，已有实例使用原部署方式升级。

## 本地复核

转存恢复、场景、Telegram 兼容和性能相关测试独立运行 133 项，全部通过。双网关跨页回归确认，上传在调度翻页时失败并保留副本后，后续任务会重新核算暂存额度。同页 25 个候选任务对 20 个保留文件共检查 20 次，显式流式跳过检查。

## 发布验证

辅助提交 A `39847331e677a97d4482b831657c4811490c62f1` 已通过五组 CI，两个在线入口固定该提交。正式 Tag 建立前继续验证入口 B。

同标签原生双架构验证、源码发布、Compose 镜像与部署包均待完成。SHA256 与镜像摘要当前未生成，不填写虚构摘要。

预期发布文件包括 `TG2Cloud-v1.6.5-source.tar.gz`、`SHA256SUMS.txt`、`TG2Cloud-v1.6.5-compose-clouddrive2.tar.gz`、`TG2Cloud-v1.6.5-compose-openlist.tar.gz` 和 `COMPOSE-SHA256SUMS.txt`。

## 实机验收范围

真实用户 VPS 安装与升级、CloudDrive2 和 OpenList 真实 WebDAV 写入、Telegram 端到端转存、生产回退尚未执行。
