# v1.7.0 发布与兼容记录

[正式版 v1.7.0](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.7.0) 已发布。监听队列提供三档选择，默认接收上限为 300 项。区分文件分块等待和账号冷却，优化来源轮换、并发恢复、失败保护与运行诊断。

## 发布验证

本地全量 1,916 项，1,881 通过、35 条件跳过。

提交 A `a1fe207117fac5a949eddebda062bdd7660d4647` 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50013216386)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50013216324)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50013216445)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50013216398)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50013216557)。公网和内网入口均固定到该提交。

提交 B `4f0a27b30c7e9b74539f65366074c008bb131583` 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50015218759)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50015218747)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50015218656)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50015218937)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50015218578)。两个入口、升级基线及源码清单预检通过。

## 发布资产

同标签原生双架构检查与发布见 [release](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50016009999)、[Compose images and bundles](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50016895644)。下载后核对 GitHub 资产摘要及 SHA256 清单，源码包 425 个文件与标签一致，两套 Compose 部署包各 90 个文件与标签构建内容一致。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `446540e53ac55393c99bee92649c5aab5c2c49bf1ba317c20f5f4711ec47a171` |
| `SHA256SUMS.txt` | `fceb0873eed9529cad262455cf99ac1f3b8bc1ae3c7b1c076c515ffc83f94729` |
| `TG2Cloud-v1.7.0-compose-clouddrive2.tar.gz` | `d0b173fa2818a3089db1a6f725b9c16439d5d91060db11827631cf6e8be2eebd` |
| `TG2Cloud-v1.7.0-compose-openlist.tar.gz` | `425bfb7ba939a3409d6e9c8dd5739f35885db6d73d70606017899d1e17f92b36` |
| `TG2Cloud-v1.7.0-source.tar.gz` | `379fb4b92cb578d125479cabeb9c520cca6bcf7412b6c19e1b3a77e93c63db5f` |

共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:791c891d586ae2d1c74c7f7a97c3f344ecd1110292cb7efbfa7638f4cb897eca`，已核对 Linux AMD64 和 ARM64 镜像版本及提交身份。

## 兼容与回退

沿用 schema 3，监听队列档位和分块等待期限保存在现有 service_meta 中。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
