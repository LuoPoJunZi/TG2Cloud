# v1.6.1 发布与兼容记录

当前状态：待发布。v1.6.1 为稳定性维护版，按同标签原生双架构流程核验。真实用户 VPS 验收尚未执行。

计划发布 TG2Cloud-v1.6.1-source.tar.gz、TG2Cloud-v1.6.1-compose-clouddrive2.tar.gz、TG2Cloud-v1.6.1-compose-openlist.tar.gz 与各自校验清单。当前未生成发布资产，SHA256 以实际下载核验为准，不填写虚构摘要。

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

入口 B 固定这个已经验证的提交。B 与同版本标签的试验结果单独记录。

## 验收范围

本地回归覆盖 CRLF Discovery 与升级验证、取消保护、SQLite 快照、快照失败与中断清理、监听及外部代理的维护边界。Linux 原生 CI、发布资产检查和真实 VPS 验收分别记录。真实 Telegram、真实云存储、DNS 与 ACME 仍待实机验收。
