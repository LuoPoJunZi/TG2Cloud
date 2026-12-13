# v1.6.6 发布与兼容记录

[正式版 v1.6.6](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.6) 已发布。加入 v1.6.5 双网关可信升级基线，数据库沿用 schema 3。请在升级前备份配置、数据库和 Session，并沿用原部署方式。

## 维护范围

任务详情保留安全的中文失败原因。两种网关的合成任务已验证清理失败时的控制台、日志文件、数据库错误字段和 Bot 消息。历史记录保留，恢复所需的本地路径仍由任务管理。Compose 调度检查异常路径已验证会调用旁文件属主恢复。

## 检查与发布提交

本地全量复验 1,771 项，1,736 通过、35 条件跳过。入口 B 的定向复验 81 项，80 通过、1 条件跳过。仓库、Ruff、编译、ShellCheck、Bootstrap 清单及文档站 40 项测试通过。

辅助提交 A `667f06cc3362feeaa47ab6f52830434feb5de556` 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48965773010)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48965775511)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48965778001)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48965767223)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48965770163)。公网和局域网安装入口均固定该提交。

正式 Tag 指向入口提交 B `191a3ee677da439a28a354fc9f271f73013ae362`，通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48966785361)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48966785308)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48966785340)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48966785310)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48966785381)。

## 发布资源

同标签原生双架构验证与[源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/48967135767)、[Compose 发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49058247566)均通过。五份实际下载附件与 GitHub 摘要及对应 SHA256 清单一致。源码文件与 Tag 归档一致，两套 Compose 包内模板与辅助工具均已核对。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `314cd7352b29a11f59aff35e8228c231d59ec0a0e2d0783b367519ce23aa4b2f` |
| `SHA256SUMS.txt` | `1fa9c1eb3ac2d446c7d31198ab8a82b433c35e49d2573d014c2755ec6027b020` |
| `TG2Cloud-v1.6.6-compose-clouddrive2.tar.gz` | `cc5353cab882513fd55509ad837cebb3ce63a51de99aa089de902d7be0244b1b` |
| `TG2Cloud-v1.6.6-compose-openlist.tar.gz` | `39c5d776f3ea0ba365b853f6e24c8063a5e57e85e702693df6d845574895b918` |
| `TG2Cloud-v1.6.6-source.tar.gz` | `006b13832be574a437940a31d7084a5808461dd8c8a31a703b143e3cfbaf3b90` |

两套部署包固定共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:21d9e3b41ab9fecf615f63330813f1563576d2c577e897960ca094a1a91625f6`。已核对 Linux AMD64 与 ARM64 的版本、提交及非 root 身份。

## 实机范围

真实用户 VPS 安装、升级、Telegram 转存、两种网关真实 WebDAV 写入和生产回退尚未执行。
