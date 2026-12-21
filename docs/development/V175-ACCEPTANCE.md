# v1.7.5 发布与兼容记录

修复公网 NAT 复用外部 Nginx 时的升级预检，区分待确认地址与 HTTPS 故障。新增站点访问限制、出站检查和维护政策。

## 发布验证

提交 A 206eaeabbdcf2c5f0046a56cec37e476133b6738 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670738)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670793)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670829)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670789)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670756)。公网与内网安装入口均固定到此提交。

本地全量 1,954 项，1,923 通过、31 条件跳过。另通过安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 及安装清单检查。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.5-source.tar.gz`
- `TG2Cloud-v1.7.5-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.5-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，增加 v1.7.4 双网关升级基线。先备份配置、数据库、Session 与网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
