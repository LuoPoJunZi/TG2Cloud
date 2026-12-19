# v1.7.2 发布与兼容记录

监听队列满时减少重复请求并保留进度。运行诊断新增手动暂停与恢复记录、长时间无传输提示、并发试探结果和排队时间估算。任务详情可查询自动重试安排。

## 发布验证

本地全量 1,927 项，1,892 通过、35 条件跳过。

提交 A 577b98d609e8365e9d273f82d1f7eabb893309bc 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644959)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471645005)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644960)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644967)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50471644989)。公网与内网安装入口均固定至此提交。

提交 B ed28c321e3c352f328cb10ee645cdecc456dbc82 通过 [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472286296)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472286330)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472286306)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472286337)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472286291)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50472659268)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50473087784)通过。已核对 Linux AMD64、ARM64 镜像版本与提交，两个部署包共用镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:a3d33028e494bbb22e3a39cbbbfd0f81a86e673ac79331350b71598a061ba547`。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` b033a47e58ccc535fda8abc48a3a2ff9f2d3d90a6be936843d254e1aeee61bf5
- `SHA256SUMS.txt` e13aeaa3e07410cf65d791f9ec71ce820131bfd2a5a8a97e80b6fab494f52f29
- `TG2Cloud-v1.7.2-compose-clouddrive2.tar.gz` 185c49345313ae16c2841d6bf761b0c1e9fd8e811454e6b26940330871561c41
- `TG2Cloud-v1.7.2-compose-openlist.tar.gz` eeaed52f5e893af5c14fc95081edfc4d81b1e96ecbf016dbedd9d40d81c10493
- `TG2Cloud-v1.7.2-source.tar.gz` 8462ef6ee5c60745357f045baab7fd51dff1eb197d6fc22e33e1d28d0e301dc3

## 兼容与回退

沿用 schema 3，增加 v1.7.1 双网关升级基线。调度与重试记录使用现有 service_meta，无法还原旧版操作时间。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
