# v1.7.4 发布与兼容记录

删除监听来源时可以保留任务或取消尚未开始的排队任务。新增已删除来源队列管理，减少来源失权和 Telegram 限流时的重复调度，改进 WebDAV 诊断、失败副本提示与 HTTPS 安装。

## 发布验证

本地全量 1,948 项，1,917 通过、31 条件跳过。修正更新日志索引后重新运行通过。网站 41 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.4-source.tar.gz`
- `TG2Cloud-v1.7.4-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.4-compose-openlist.tar.gz`

## 兼容与验收

沿用 schema 3，新增 v1.7.3 双网关可信升级基线。按原部署方式升级，更新前备份配置、数据库、Session 和网关数据。回退需配套旧程序和备份。真实用户 VPS、Telegram 实号、ACME 与双网关上传尚未执行。
