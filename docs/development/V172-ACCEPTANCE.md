# v1.7.2 发布与兼容记录

监听队列满时减少重复请求并保留进度。运行诊断新增手动暂停与恢复记录、长时间无传输提示、并发试探结果和排队时间估算。任务详情可查询自动重试安排。

## 发布验证

本地全量 1,927 项，1,892 通过、35 条件跳过。

提交 A 577b98d609e8365e9d273f82d1f7eabb893309bc 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644959)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471645005)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644960)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644967)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644989)。公网与内网安装入口均固定至此提交。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.2-source.tar.gz`
- `TG2Cloud-v1.7.2-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.2-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，增加 v1.7.1 双网关升级基线。调度与重试记录使用现有 service_meta，无法还原旧版操作时间。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
