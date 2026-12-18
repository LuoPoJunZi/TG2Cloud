# TG2Cloud v1.7.1 发布与兼容记录

优化监听下载并发恢复，按实际吞吐调整下载名额。短限流恢复和网络重试分别计数。上传前遇到临时网关异常时保留完整副本，等待网关恢复。新增队列积压提醒和分阶段耗时诊断。

## 发布验证

提交 A d537ecd7a6f7c505dac6d51d6e941efcfa0dc4ad 通过 [tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156108)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156028)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156064)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156132)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50269156027)。公网与内网安装入口固定至此提交。

实机吞吐改善幅度尚未测量。

提交 B 98c994802e787bdc3ab35ecfcf3a730cc3cd82c7 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270347466)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270347515)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270347620)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270347644)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270347506)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50270997339)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50271779275)通过。已核对 Linux AMD64、ARM64 镜像版本与提交，两个部署包共用镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:a1918ba3843c63005c7b413ea068daa7780a57f720d75ce7248ff5554b52a4be`。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` `de0ae28294d44bae31b8e6e84e2f629b1d525648fea770a706158bce64e064b8`
- `SHA256SUMS.txt` `99c58bd413242f76580a9c46ff3bc1ea88af1a8f3e6b4049e1d9b789809356db`
- `TG2Cloud-v1.7.1-compose-clouddrive2.tar.gz` `2f2793230df13d6f523ba8e47c501876571fcf4a2c7f48bb5081fffdf62d5c43`
- `TG2Cloud-v1.7.1-compose-openlist.tar.gz` `87148ee45767ded1db02be41501b1143e91a68bb8060521e36054af597434f6f`
- `TG2Cloud-v1.7.1-source.tar.gz` `53b2a0a743bff6c33084eccefd895fd68cefcb9617fbc441a417fee5edfc9410`

## 兼容与回退

沿用 schema 3，增加 v1.7.0 双网关升级基线。升级前备份配置、数据库及 Session，沿用原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
