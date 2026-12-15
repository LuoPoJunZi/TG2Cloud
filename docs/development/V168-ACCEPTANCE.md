# v1.6.8 发布与兼容记录

[正式版 v1.6.8](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.8) 已发布。菜单操作见[Linux 管理指南](../OPERATIONS.md#本地管理菜单)，监听与批量管理见[监听指南](../LISTENING.md#在-bot-中添加来源)。

## 检查与发布提交

本地全量测试 1,859 项，1,824 通过、35 条件跳过。入口回归 81 项，80 通过、1 条件跳过。仓库检查、Ruff、编译、ShellCheck、运行清单、升级预检及文档站 40 项测试通过。

辅助提交 A `2290d99c003f33cbdd9cc9c2284c3fee94da7f73` 通过 [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49458336538)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49458341338)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49458327912)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49458332402)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49458345460)。公网与局域网安装脚本均固定到该提交，下载清单含新的管理页面与失败保留工具。

正式标签指向入口提交 B `e2d63a291176f6707345ebd8871ccf7391f1c5da`，通过 [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459176696)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459176755)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459176699)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459176666)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459176684)。

## 发布资源

同标签原生双架构检查与发布见 [release](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49459779708)、[Compose images and bundles](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49460378704)。已从公开链接下载并核对五份文件。源码包内 425 个文件与标签归档一致，两套 Compose 部署包均与同一提交的构建内容逐文件一致。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `932ec36662d5b24eb70a284b8d6c3f974a4db67361d80db0c6f19c470c1c2cc0` |
| `SHA256SUMS.txt` | `2a1335f19d3abe8b4c45f682379129a589011d8743e6d721fe32a280629ecef3` |
| `TG2Cloud-v1.6.8-compose-clouddrive2.tar.gz` | `aadcc3cebb4232b709fc1b3e98806e437847eafb1b59366b1b370e6e2265ec7e` |
| `TG2Cloud-v1.6.8-compose-openlist.tar.gz` | `baa26206aa6e90951c33b70b1718f23b7e69f652140a0391fc45eb95918c8e4e` |
| `TG2Cloud-v1.6.8-source.tar.gz` | `aac49be45d3ea345d4d1b92ac84304ca77edf67ea7e9f8fd7a50ed33f4d5f64d` |

两套部署包固定共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:7213e6660cdc547f8d7ba8b8f5ff761a8777e7945f7c2c396a66c2bcfb2372ef`。已核对 Linux AMD64 和 ARM64 镜像的版本、提交与非 root 运行身份。

## 兼容与恢复

数据库沿用 schema 3，新增 v1.6.7 双网关可信升级基线。升级前备份配置、数据库、Bot 和个人监听 Session。回退时使用匹配的旧版程序和升级前备份。一键脚本和独立 Compose 分别沿用原部署方式，升级后重开管理菜单并核对工具与运行版本。

**请按菜单名称操作。** 旧版 14 是卸载，新版 14 为 WebDAV 验收，卸载移至 99。新版 17 在一键脚本中用于切换网关，在 Compose 中用于资源安全管理。外部 WebDAV 旧工具的编号也可能不同。

## 实机验收

真实用户 VPS 验收尚未执行。建议使用隔离实例和测试 Bot，分别验证两种部署的升级、重启恢复、服务调度和 WebDAV 写入。核对监听来源批量登记、筛选与分页、失败副本保护、用户隔离和实际 Telegram 媒体组回执。两种网关均需在云端核对最终文件。回执关联在进程中有界保存，重启或无法编辑原消息时可能收到新通知。
