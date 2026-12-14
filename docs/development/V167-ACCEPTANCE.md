# v1.6.7 发布与兼容记录

[正式版 v1.6.7](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.7) 已发布。两种部署方式共用失败保留管理，默认为手动清理。定时与智能清理须由管理员确认启用，已有失败副本也适用。操作见[Bot 使用指南](../BOT-USAGE.md#失败保留管理)。

## 检查与发布提交

本地全量检查 1,806 项，1,771 通过、35 条件跳过。入口回归 81 项，80 通过、1 条件跳过。仓库检查、Ruff、编译、ShellCheck、安装清单、升级预检及文档站 40 项测试通过。

辅助提交 A `8bc24fdd5d7cd1fe9100c3c8107fe03f3b26765e` 通过 [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49214364283)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49214360339)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49214355891)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49214352154)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49214348394)。公网与局域网安装脚本均固定到该提交。

正式标签指向入口提交 B `3c6703942f436fd8096214d7213e69173fcc63b9`，通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215041681)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215041589)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215041601)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215041645)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215041616)。

## 发布资源

同标签原生双架构检查与发布见 [release](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215425903)、[Compose images and bundles (v1.6.7)](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/49215976819)。已从公开链接下载并核对以下五份文件。源码包内 418 个文件与标签归档一致，两套 Compose 部署包均与同一提交的构建内容逐文件一致。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `fe61102c6198438f58a6358354abf30e02a22b874daa5ef2eb00ad3ab3f91b34` |
| `SHA256SUMS.txt` | `5931c16c176f49de1c1376e9a6c2226e015fdc2ff3fe0f8fbe976cec5b0e1b1b` |
| `TG2Cloud-v1.6.7-compose-clouddrive2.tar.gz` | `b71d74bfc02d2e5f62d976e0cac46491ae04a13899622d53dee5002564ee3ba2` |
| `TG2Cloud-v1.6.7-compose-openlist.tar.gz` | `e88881abe1a3443a09741b83e5fbf2329efc4f2e7abd04ef7becb6922e250445` |
| `TG2Cloud-v1.6.7-source.tar.gz` | `898effeb27fd6ba663bb4f864532fadf8ce10097fc0997eb4e9e39cdb060618e` |

两套部署包固定共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:706f6ad65f5e0e3fe491b7e8cc525d6fa6ac1cb46dd944323e9bf5a488383d3d`。已核对 Linux AMD64 和 ARM64 镜像的版本、提交与非 root 运行身份。

## 兼容与恢复

数据库沿用 schema 3，新增 v1.6.6 的 CloudDrive2 与 OpenList 可信升级基线。按原部署方式升级，事先备份配置、数据库、Bot 与个人监听 Session。回退时使用匹配的程序和升级前备份。失败保留默认手动清理，启用自动清理前请固定仍需重试的副本。已清理的本地文件无法通过恢复数据库找回。

## 实机验收

真实用户 VPS 验收尚未执行。分别验证一键脚本和独立 Compose 的升级与重启恢复，检查真实 Telegram 手动转存、监听补拉、两网关 WebDAV 写入与云端文件。用可丢弃的测试副本核对定时清理、低空间提前清理、固定副本保护及清理记录。确认家庭成员的副本不受影响。
