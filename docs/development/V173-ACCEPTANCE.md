# v1.7.3 发布与兼容记录

监听队列标准档接收上限提高到 2,000 项，优化来源轮换、限流后错峰恢复和下载并发试探。新增吞吐、等待占比、每日容量与积压趋势诊断。

## 发布验证

[首次安装器检查](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576217667)发现等待占比测试导入了仅 Bot 使用的 Telethon。已将该用例移至监听传输测试组，保留全部断言，宿主 CLI 依赖不变。

本地全量 1,938 项，1,903 通过、35 条件跳过。调整测试分组后，纯标准库定向检查 30 项和传输相关检查 33 项通过。

提交 A 54204af8d3272467cde5618d084560c064c727e1 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477183)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477177)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477133)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477184)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477181)。公网与内网安装入口均固定至此提交。

提交 B 0878e22fc2bbf14b98927ffb8566da17d2815f95 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577099297)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577099329)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577099334)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577099349)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577099336)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577451632)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50577774295)通过。已核对 Linux AMD64、ARM64 镜像版本与提交，两个部署包共用镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:e0e2f4c4854aa1b8d3e281003d500c9377aab4e201ad57f3d732c69cf8a4ec25`。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` c06fccf06c3787843683f7387b47115a02118096140b28823af39f06eeedd3ec
- `SHA256SUMS.txt` 04c66e6b6f25a83649ca5b299a01929f4eb84efd06d010da82e093707c519cd0
- `TG2Cloud-v1.7.3-compose-clouddrive2.tar.gz` f9a94cd25dc95fd478cc24dde851d8dd156968122a61f9e6befeac25213037c2
- `TG2Cloud-v1.7.3-compose-openlist.tar.gz` a8bbb080b77acb6ae34916dd047bad37e0f4e85c2f3bcf8b421315ad8e78145a
- `TG2Cloud-v1.7.3-source.tar.gz` f77a3635feab623bf96914b2fdb390f34d6c8af0122402e71d3c6d8313c532da

## 兼容与回退

沿用 schema 3，增加 v1.7.2 双网关升级基线。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
