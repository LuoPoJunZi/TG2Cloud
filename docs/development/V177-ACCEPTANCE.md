# v1.7.7 发布与兼容记录

新增网关保护。持续上传失败或 CloudDrive2 缓存异常增长时自动暂停新转存并提醒管理员，保留排队任务和在途传输。

## 发布验证

提交 A f1262fc7a224c730c17ad8ea36186ef0100a217f 通过 [docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241630989)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241625987)、[repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241622086)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241618070)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241613718)。公网与内网安装入口均固定到此提交，82 个辅助文件已逐一核对。

本地全量 1,966 项，1,935 通过、31 条件跳过。安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.7-source.tar.gz`
- `TG2Cloud-v1.7.7-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.7-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，增加 v1.7.6 双网关升级基线。升级前备份配置、数据库、Session 和网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
