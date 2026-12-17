# v1.7.0 发布与兼容记录

状态：待发布。监听队列提供三档选择，默认接收上限为 300 项。区分文件分块等待和账号冷却，优化来源轮换、并发恢复、失败保护与运行诊断。

## 发布验证

同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.0-source.tar.gz`
- `TG2Cloud-v1.7.0-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.0-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，监听队列档位和分块等待期限保存在现有 service_meta 中。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
