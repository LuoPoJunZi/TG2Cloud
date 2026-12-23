## TG2Cloud v1.7.7

新增网关保护。持续上传失败或 CloudDrive2 缓存异常增长时自动暂停新转存并提醒管理员，保留排队任务和在途传输。

## 使用说明

- 两种网关均监测连续上传失败。CloudDrive2 另只读采集本实例的缓存占用和新增上传错误。
- 暂停后通过 /doctor 查看原因。先核实网关和网盘实际上传状态，确认恢复后由管理员发送 /resume。保护功能不会删除缓存，也不会自动解除暂停。
- 用旧版独立 Compose 工具升级 CloudDrive2 后，若监测未启用，请按[Compose 教程](https://github.com/LuoPoJunZi/TG2Cloud/blob/v1.7.7/docs/COMPOSE.md)执行挂载启用步骤。

## 升级与验收

沿用 schema 3，增加 v1.7.6 双网关升级基线。升级前备份配置、数据库、Session 和网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。见[发布记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V177-ACCEPTANCE.md)。
