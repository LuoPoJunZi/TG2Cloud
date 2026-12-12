# v1.6.6 发布与兼容记录

状态：待发布。加入 v1.6.5 双网关可信升级基线，数据库沿用 schema 3。请在升级前备份配置、数据库和 Session，并沿用原部署方式。

## 维护范围

任务详情保留安全的中文失败原因。两种网关的合成任务已验证清理失败时的控制台、日志文件、数据库错误字段和 Bot 消息。历史记录保留，恢复所需的本地路径仍由任务管理。Compose 调度检查异常路径已验证会调用旁文件属主恢复。

## 发布验证

两个在线安装入口固定辅助提交 `667f06cc3362feeaa47ab6f52830434feb5de556`，已通过五组 CI。正式 Tag 创建前继续核对入口提交。

同标签原生双架构检查与发布待完成。SHA256 和镜像摘要当前未生成，不填写虚构摘要。

计划发布 TG2Cloud-v1.6.6-source.tar.gz、SHA256SUMS.txt、TG2Cloud-v1.6.6-compose-clouddrive2.tar.gz、TG2Cloud-v1.6.6-compose-openlist.tar.gz、COMPOSE-SHA256SUMS.txt。

## 实机范围

真实用户 VPS 安装、升级、Telegram 转存、两种网关真实 WebDAV 写入和生产回退尚未执行。
