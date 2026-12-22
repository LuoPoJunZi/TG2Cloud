# v1.7.6 发布与兼容记录

新增按用户保存的转存通知设置。默认开启手动成功通知，关闭监听成功通知和定时汇总。失败提醒和已有回执更新保留。

## 发布验证

提交 A ec550dbe94960a3b2adc4f716cdcd5b21b7faf67 通过 [docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970153436)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970148793)、[repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970144247)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970138059)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970132017)。公网与内网安装入口均固定到此提交，82 个辅助文件已逐一核对。

本地全量 1,957 项，1,926 通过、31 条件跳过。安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.6-source.tar.gz`
- `TG2Cloud-v1.7.6-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.6-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，通知偏好和汇总进度保存在原数据库 service_meta 中。已有用户无需迁移。升级前备份配置、数据库、Session 和网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
