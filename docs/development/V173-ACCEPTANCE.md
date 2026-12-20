# v1.7.3 发布与兼容记录

监听队列标准档接收上限提高到 2,000 项，优化来源轮换、限流后错峰恢复和下载并发试探。新增吞吐、等待占比、每日容量与积压趋势诊断。

## 发布验证

[首次安装器检查](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576217667)发现等待占比测试导入了仅 Bot 使用的 Telethon。已将该用例移至监听传输测试组，保留全部断言，宿主 CLI 依赖不变。

本地全量 1,938 项，1,903 通过、35 条件跳过。调整测试分组后，纯标准库定向检查 30 项和传输相关检查 33 项通过。

提交 A 54204af8d3272467cde5618d084560c064c727e1 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477183)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477177)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477133)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477184)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50576477181)。公网与内网安装入口均固定至此提交。

待发布。同标签原生双架构检查待执行。当前未生成发布文件，不填写虚构摘要。待核对 SHA256 清单及以下文件。

- `TG2Cloud-v1.7.3-source.tar.gz`
- `TG2Cloud-v1.7.3-compose-clouddrive2.tar.gz`
- `TG2Cloud-v1.7.3-compose-openlist.tar.gz`

## 兼容与回退

沿用 schema 3，增加 v1.7.2 双网关升级基线。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
