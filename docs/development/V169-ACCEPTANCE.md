# v1.6.9 发布与兼容记录

状态：待发布。监听列表分开显示当前状态和历史缺口，支持接续进度、分页补拉。CloudDrive2 增加暂存复验和中断恢复。失败副本按风险分组清理，待核对副本自动清理默认关闭。

## 发布验证

同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.6.9-source.tar.gz`
- `TG2Cloud-v1.6.9-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.6.9-compose-openlist.tar.gz`

## 兼容与回退

数据库沿用 schema 3。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
