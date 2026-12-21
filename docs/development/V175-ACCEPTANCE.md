# v1.7.5 发布与兼容记录

修复公网 NAT 复用外部 Nginx 时的升级预检，区分待确认地址与 HTTPS 故障。新增站点访问限制、出站检查和维护政策。

## 发布验证

提交 A 206eaeabbdcf2c5f0046a56cec37e476133b6738 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670738)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670793)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670829)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670789)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50769670756)。公网与内网安装入口均固定到此提交。

本地全量 1,954 项，1,923 通过、31 条件跳过。另通过安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 及安装清单检查。

提交 B 1598c426463c6ff2f08ba74ff48ceb5bdadfe149 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50770764282)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50770764362)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50770764342)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50770764272)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50770764387)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50771555767)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50772364763)通过。已核对 Linux AMD64、ARM64 镜像版本与提交，两套部署包固定同一镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:54b870eca16511d04df5df82d6100d51c09b0ee1c381f4c1f18e3762618a5df0`。发布源码和部署包逐文件比对通过。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` 3df87fea00d84e892c37368cff2fce8fb9e66fe0738947ccdc232077cd44ec91
- `SHA256SUMS.txt` e7482dceb7302f67885a46ccb5bced829b670929ecbaf9c27037107bed7cb8fb
- `TG2Cloud-v1.7.5-compose-clouddrive2.tar.gz` 6923c0fc3f31f468736076c319e241518650e8068aca3403d2d3e7b995c32d52
- `TG2Cloud-v1.7.5-compose-openlist.tar.gz` 3d630b71bd7e351a1d82627f761f6cfeeed9b2f0bef44b76f2d4f7dcd8b6bf32
- `TG2Cloud-v1.7.5-source.tar.gz` c8870db27621312260ad10bd5e00297b5d9598cc593ab52dc6f0322cc751c7b2

## 兼容与回退

沿用 schema 3，增加 v1.7.4 双网关升级基线。先备份配置、数据库、Session 与网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
