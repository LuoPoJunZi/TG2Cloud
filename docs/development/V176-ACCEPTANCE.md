# v1.7.6 发布与兼容记录

新增按用户保存的转存通知设置。默认开启手动成功通知，关闭监听成功通知和定时汇总。失败提醒和已有回执更新保留。

## 发布验证

提交 A ec550dbe94960a3b2adc4f716cdcd5b21b7faf67 通过 [docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970153436)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970148793)、[repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970144247)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970138059)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50970132017)。公网与内网安装入口均固定到此提交，82 个辅助文件已逐一核对。

本地全量 1,957 项，1,926 通过、31 条件跳过。安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

提交 B 7ac9a47678b482cfc1d8002ece250aa8e9138ad3 通过 [repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971205549)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971205409)、[docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971205522)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971205519)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971205454)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50971967183)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50973000879)通过。已核对 Linux AMD64、ARM64 镜像版本与提交。两套部署包固定同一镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:9b3fdf6ca1e1bfe05dba953f7d390a92ea1e7f8196ffb854d4b8b304269814ac`。源码与标签、部署包与同版模板均已逐文件比对。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` 9e1b7f96f28b8c634fbba9f1707c6d0ac45e4d8419559301524a9d1654f12239
- `SHA256SUMS.txt` ce7c06a897dd5bf8e3d317a340eea05a6c5713c886d9023434c9ff6df1e4bbed
- `TG2Cloud-v1.7.6-compose-clouddrive2.tar.gz` e3a04e014338d8ea1f98910537da4b71ebb021022448a239c536439040ba726c
- `TG2Cloud-v1.7.6-compose-openlist.tar.gz` 3ab4a983b17b5355fe52cdf88442c4d19c99afe1dca3914b10169685b23ec649
- `TG2Cloud-v1.7.6-source.tar.gz` d6e792c7c8bf814b43f0d5af36472c04fade1ba1fcf3bbeb6356d33d7a6ad54f

## 兼容与回退

沿用 schema 3，通知偏好和汇总进度保存在原数据库 service_meta 中。已有用户无需迁移。升级前备份配置、数据库、Session 和网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
