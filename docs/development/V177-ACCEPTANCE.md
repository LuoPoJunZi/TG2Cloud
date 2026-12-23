# v1.7.7 发布与兼容记录

新增网关保护。持续上传失败或 CloudDrive2 缓存异常增长时自动暂停新转存并提醒管理员，保留排队任务和在途传输。

## 发布验证

提交 A f1262fc7a224c730c17ad8ea36186ef0100a217f 通过 [docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241630989)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241625987)、[repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241622086)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241618070)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51241613718)。公网与内网安装入口均固定到此提交，82 个辅助文件已逐一核对。

本地全量 1,966 项，1,935 通过、31 条件跳过。安全策略 11 项、网站 47 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

提交 B 0a58a2016aaa8440964969f2c74688f61550487b 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51242639025)、[docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51242639108)、[repository](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51242638984)、[vps-installer](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51242639127)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51242638958)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51243570526)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/51244516755)通过。已核对 Linux AMD64、ARM64 镜像版本与提交。两套部署包固定同一镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:f07c6fa0995b94fb5e5d1bd69808d2d079323d2a9783aad23a8440af63a680e5`。源码与标签、部署包与同版模板均已逐文件比对。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` 05a815b7a47d9590ca4ef2f2f39424b5b80abb1f2e603efe5a29a364b02fed43
- `SHA256SUMS.txt` fc50aaff810942e201ce92eb9669612af38f2a63b6e1ee72706acd5da9f50737
- `TG2Cloud-v1.7.7-compose-clouddrive2.tar.gz` fb8162ae8450497017d1047dbbe36deec7d890e163ab72f84d8c504a62e74c50
- `TG2Cloud-v1.7.7-compose-openlist.tar.gz` 031ce63fca45abbc4f6874b1cc1bc32bdd8492e0cee6bec8d5c03fd638ceb52c
- `TG2Cloud-v1.7.7-source.tar.gz` b2256558a79fc9c4b34f36f7c336cea7936c272de858e3a95e56b3fca10ddf90

## 兼容与回退

沿用 schema 3，增加 v1.7.6 双网关升级基线。升级前备份配置、数据库、Session 和网关数据，按原部署方式升级，回退使用旧程序和配套备份。真实用户 VPS、Telegram 实号、ACME 和双网关实际转存尚未执行。
