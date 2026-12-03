## TG2Cloud v1.6.5

本版改进失败转存的恢复与暂存调度，适用于 CloudDrive2 和 OpenList。

## 主要变更

- CloudDrive2 普通上传在重试前识别自身不完整的远端暂存对象。符合条件时换用新临时名重传，旧对象保留供核对。
- 失败保留文件按实际大小计入暂存额度。暂存额度不足且真实磁盘仍有余量时，符合条件的新任务可自动改走流式。
- 批量重试优先处理有本地保留文件的任务。可以经确认放弃单个本地副本，或批量归档无本地、无远端记录的下载失败。远端待核对对象继续受保护。

## 升级和验收

业务数据库维持 schema 3。加入 v1.6.4 双网关可信升级基线。升级前备份配置、数据库和 Session，并沿用现有部署方式。真实用户 VPS、WebDAV 和 Telegram 转存验收尚未执行。见[发布与兼容记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V165-ACCEPTANCE.md)。
