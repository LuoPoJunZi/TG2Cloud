# v1.6.5 发布与兼容记录

[正式版 v1.6.5](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.5) 已发布。业务数据库沿用 schema 3，加入 v1.6.4 的 CloudDrive2 和 OpenList 可信升级基线。升级前备份配置、数据库和 Session，已有实例沿用原部署方式。

## 转存恢复与本地预算

CloudDrive2 普通上传满足恢复条件时换用新临时名重传，保留旧远端对象供核对。失败保留文件按实际大小计入预算，满足条件的新任务可自动改走流式。批量重试优先处理本地保留副本。清理命令在确认后可放弃单个本地副本或归档纯下载失败，远端待核对文件继续受保护。

## 检查与发布提交

本地全量复验 1,766 项，1,731 通过、35 条件跳过。仓库检查、Ruff、编译、ShellCheck、Bootstrap 清单及文档站 40 项测试通过。入口 B 的针对性复验 80 项，79 通过、1 条件跳过。

双网关跨页回归覆盖翻页时上传转为失败保留，后续任务重新计算预算。同页 25 个候选对 20 个保留文件仅检查 20 次，显式流式零检查。转存恢复、场景、Telegram 兼容和性能相关 133 项测试独立通过。

辅助提交 A `39847331e677a97d4482b831657c4811490c62f1` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47063893387)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47063904862)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47063899126)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47063885907)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47063911082)。入口提交 B `82d867abe6ad3aeb1e97526d12a8af5ccdace1d4` 通过 [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065250624)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065250606)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065250601)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065250700)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065250540)。两个在线入口均固定 A，正式 Tag 指向 B。

## 发布资源

同标签原生双架构验证与[源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47065878236)通过，[Compose 双架构发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/47066646328)通过。实际下载资产与 GitHub 摘要、SHA256 清单、Tag 源码和固定镜像一致。

| 文件 | SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `ae337b27ccc3e81c7e90f14edc6259feb40edbfa91894f3872bdd6a8fda2b74d` |
| `SHA256SUMS.txt` | `a4958ce1c0851825958b47bfccb59a2ac12b9df06b67d3995cb1400cb4e505a8` |
| `TG2Cloud-v1.6.5-compose-clouddrive2.tar.gz` | `4550fb45ae09f8888b1cce191df3917ddf86f0deda6040cf82edb1def98f37d9` |
| `TG2Cloud-v1.6.5-compose-openlist.tar.gz` | `4b4b19635378e8473a36ac1fdf9e9c09815f947fbdecd61a2c355d7ee38f57f5` |
| `TG2Cloud-v1.6.5-source.tar.gz` | `6a96e9e84b01edb42897f4d12d4dd9508381b03ab9d44138173a8799e5848b6d` |

CloudDrive2 与 OpenList 部署包使用共享镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:368c1c03a349ca756ec4f9ceaf51981b162a954ab53ba53676c6dcc13ba75a30`。Linux AMD64 和 ARM64 镜像均核对了版本、Git 提交和非 root 运行身份。

## 实机验收范围

真实用户 VPS 安装与保留数据升级、用户网关 WebDAV 写入、Telegram 端到端转存和生产回退尚未执行。
