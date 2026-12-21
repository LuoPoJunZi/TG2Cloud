## TG2Cloud v1.7.5

修复公网 NAT 复用外部 Nginx 时的升级预检，区分待确认地址与 HTTPS 故障。新增站点访问限制、出站检查和维护政策。

## 主要变化

- 复用外部 Docker Nginx 的公网 NAT 实例可以在升级向导中确认公网 IP。通过检查后保留现有域名与证书。旧管理工具遇到此问题时，请通过在线一键脚本升级。
- 新生成的管理入口、外部 WebDAV 和文档站增加访问规则。已有反代需单独核对生效状态。
- 增加项目进程出站检查及 CI 依赖审核。TG115 与既有 MIT 授权保留，有权授权的原创新增部分适用 MITNC-1.0，详见[许可范围](https://github.com/LuoPoJunZi/TG2Cloud/blob/v1.7.5/LICENSE)。

## 升级与验收

沿用 schema 3，增加 v1.7.4 双网关升级基线。先备份配置、数据库、Session 与网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。见[发布记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V175-ACCEPTANCE.md)。
