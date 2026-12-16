# v1.6.9 发布与兼容记录

[正式版 v1.6.9](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.9) 已发布。监听列表分开显示当前状态和历史缺口，支持接续进度、分页补拉。CloudDrive2 增加暂存复验和中断恢复。失败副本按风险分组清理，待核对副本自动清理默认关闭。

## 发布验证

本地全量 1,895 项，1,860 通过、35 条件跳过。

提交 A `d48773eeac939cb31840ed7f7223aca9cb1d603d` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253459)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754255092)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253507)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253795)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49754253510)。公网和内网入口均固定到该提交。

提交 B `2e2f3bc6e536fddc860e66dbbbd055d6eecb1446` 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49755474030)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49755473727)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49755473802)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49755473911)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49755473943)。入口专项 91 项通过，两个入口、升级基线及源码清单预检通过。

## 发布资产

同标签原生双架构检查与发布见 [release](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49756202450)、[Compose images and bundles](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49757023565)。下载后核对 GitHub 资产摘要及 SHA256 清单，源码包 425 个文件与标签一致，两套 Compose 部署包各 90 个文件与标签构建内容一致。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `26be703fd6eb4c2577d663b1ea0c3a5dc7cff9bf25c06ecdfbdb8076cd8315e4` |
| `SHA256SUMS.txt` | `82e347832ca6527397d66706d1a1fe88086ac44d78824e80f22df8463ed8ec51` |
| `TG2Cloud-v1.6.9-compose-clouddrive2.tar.gz` | `e3e30af3d018e9137d63a0a75ead9fc9705c1ba03662e52eaaf80ffcbd4ab7c9` |
| `TG2Cloud-v1.6.9-compose-openlist.tar.gz` | `ee34ab779719cb679c93dd3ca75543093f588a296f39f4ba081a6fabed95ff8e` |
| `TG2Cloud-v1.6.9-source.tar.gz` | `bea06d00fa581b3f08167aceb5d4fe66679f6b638ffcd1aba47b7633a5f51a93` |

共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:ac34688252130d12fe5bd1d3e618870eea89a865378a123744bf38994ec3d60a`，已核对 Linux AMD64 和 ARM64 镜像版本及提交身份。

## 兼容与回退

数据库沿用 schema 3。升级前备份配置、数据库及 Session，按原部署方式升级。回退时使用旧版程序与升级前备份。真实用户 VPS、Telegram 实号和两种网关实际转存尚未执行。
