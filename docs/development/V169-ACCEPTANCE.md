# v1.6.9 发布与兼容记录

状态：待发布。监听列表分开显示当前状态和历史缺口，支持接续进度、分页补拉。CloudDrive2 增加暂存复验和中断恢复。失败副本按风险分组清理，待核对副本自动清理默认关闭。

## 发布验证

本地全量 1,895 项，1,860 通过、35 条件跳过。

提交 A `d48773eeac939cb31840ed7f7223aca9cb1d603d` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253459)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754255092)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253507)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253795)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253510)。公网和内网入口均固定到该提交。

同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.6.9-source.tar.gz`
- `TG2Cloud-v1.6.9-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.6.9-compose-openlist.tar.gz`

## 兼容与回退

数据库沿用 schema 3。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
