## TG2Cloud v1.6.6

本次维护更新改进任务失败提示和 Docker Compose 的数据库维护。

## 主要变更

- Bot 任务详情显示下载停滞、监听附件不可读、Telegram 限流和重试耗尽等具体原因。
- 清理本地副本失败时，日志保留任务号、异常类型和系统错误码，新增错误记录隐藏本地路径。大小校验失败时仍可查看实际和预期字节数。
- 独立 Compose 在检查暂停状态时，即使查询失败，也会尝试恢复 SQLite 旁文件属主，避免影响 Bot 后续读写。
- 更新开发依赖 filelock，同步两种 Linux 架构的基础镜像文档和安装检查触发范围。

## 升级与验收

数据库沿用 schema 3，新增 v1.6.5 双网关可信升级基线。升级前备份配置、数据库和 Session，按原部署方式升级。历史日志与错误记录保留原内容。真实用户 VPS、Telegram 与网关转存待实机验收。见[发布记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V166-ACCEPTANCE.md)。
