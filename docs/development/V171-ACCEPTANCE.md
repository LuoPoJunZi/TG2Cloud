# TG2Cloud v1.7.1 发布与兼容记录

优化监听下载并发恢复，按实际吞吐调整下载名额。短限流恢复和网络重试分别计数。上传前遇到临时网关异常时保留完整副本，等待网关恢复。新增队列积压提醒和分阶段耗时诊断。

## 发布验证

待发布。

提交 A d537ecd7a6f7c505dac6d51d6e941efcfa0dc4ad 通过 [tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156108)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156028)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156064)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156132)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156027)。公网与内网安装入口固定至此提交。

实机吞吐改善幅度尚未测量。

同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.1-source.tar.gz`
- `TG2Cloud-v1.7.1-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.1-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，增加 v1.7.0 双网关升级基线。升级前备份配置、数据库及 Session，沿用原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
