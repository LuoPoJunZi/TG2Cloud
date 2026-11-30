# v1.6.1 发布与兼容记录

[v1.6.1 正式版](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.1)于 2026-11-29 发布源码，2026-11-30 完成镜像和两套 Compose 包核验。同标签原生双架构验证通过。真实用户 VPS 验收尚未执行。

## 升级范围

- 公网与内网入口采用现有 helper A／入口 B 流程。已有 v1.6.0 两种 Edition 均有固定载荷基线。
- 旧 CloudDrive2 的 CRLF 配置可在升级时转为等价 LF。预检核对原始配置，任意其他变化仍须满足现有检查。
- 继续按原部署方式升级，各自管理一键脚本与独立 Compose 实例。数据库 schema 3 和既有存储路径保持兼容。

## helper A

辅助提交 A 为 `90c46b4c8145fa27b9f24cf9ebaeda9c14307369`。bootstrap 清单中的 80 个文件均与公开 Git 对象相同，3 个匿名 raw 样本逐字节核验通过。A 的五组检查全部通过。

| 检查 | GitHub Actions |
| --- | --- |
| 原生 AMD64／ARM64 | [tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46248686257) |
| CLI Python 3.10／3.13 | [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46248689506) |
| 仓库 | [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46248692997) |
| 文档 | [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46248696244) |
| 网站 | [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46248699352) |

## 入口 B 与正式标签

入口 B 为 `c8f4f405d419f601393ce2c9b02aa7a381823c29`，公网和内网入口均固定 helper A。正式标签对象为 `83b78802ab1897753746bca8bd645d820e5d3ba6`，指向 B。入口 B 的五组检查均通过。

| 检查 | GitHub Actions |
| --- | --- |
| 原生 AMD64／ARM64 | [tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249174307) |
| CLI Python 3.10／3.13 | [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249177875) |
| 仓库 | [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249181312) |
| 文档 | [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249184107) |
| 网站 | [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249186961) |

## 同标签发布与资产核验

[原生双架构源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249513339)和[镜像与 Compose 部署包](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46340281994)均通过。[首次 Compose 发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46249838174)因 Docker 清单不接受索引注解而停止。发布工具提交 `1cb41349db26cff0f311156b6cd6ce7968389d28` 修正创建参数，其五组 CI 已通过。重试沿用正式标签，并核对两个原生镜像的摘要、架构、版本和提交标签。[发布工具回归](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46250154945)

已下载五个发布资产并核对 GitHub 资产摘要与两份校验清单。源码包的 414 个文件与标签归档的文件一致。两种 Compose 包与使用同标签源码及正式镜像重新打包的文件一致。

| 发布资产 | 实际 SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `23400844e91d1d11e004a5d18419ff2d2defa4814c638397566e4c4fa78f3fbd` |
| `SHA256SUMS.txt` | `f9d1679de576487cc92eb4040e99962627d4c9a509c1d774f277df54ff5ae54c` |
| `TG2Cloud-v1.6.1-compose-clouddrive2.tar.gz` | `d9851449f20d4963439edccfc6ca0adb4e0a9bdeab7a3ffab4d5fdd8ad81464d` |
| `TG2Cloud-v1.6.1-compose-openlist.tar.gz` | `11264fe0a7eed681af8627a8ce4e9766c4bd6cc318ff41b8f2f6db7c8aadb53c` |
| `TG2Cloud-v1.6.1-source.tar.gz` | `ba9e3956d101512a3c123fa494287d09e5ed4100ae8fae40a7e4d7d3f811f7bf` |

共享 Bot 镜像为 `ghcr.io/luopojunzi/tg2cloud@sha256:cd58e320c3c23af4de93ab24201d85d7dd587c906bd8e11f3dc6c2480e321748`。匿名核验了镜像索引、两个平台的镜像清单及配置摘要。版本和提交对应本次正式标签，容器用户为 `10001`。

| 平台 | 镜像摘要 |
| --- | --- |
| `linux/amd64` | `sha256:503e87c7bd99c0d0acc28c77fbaa8a4a776e15073db7207b96f216f1d08c4af2` |
| `linux/arm64` | `sha256:a796d8248e17a5fb73d6192de1531c4d0416dca447a35f306b71184cbfbefcdb` |

使用[公网一键入口](../VPS-INSTALL.md)、[内网一键入口](../LAN-INSTALL.md)或[同版 Compose 包](../COMPOSE.md)按原部署方式安装或升级。

## 验收范围

本地 Python 回归共 1,725 项，1,690 项通过、35 项按环境条件跳过、0 失败。覆盖 CRLF 配置发现与升级验证、取消保护、SQLite 快照、失败与中断清理、监听及外部代理。ShellCheck、Bandit 和网站 39 项测试均通过。真实用户 VPS、真实 Telegram、云存储转存、DNS 与 ACME 尚未执行。
