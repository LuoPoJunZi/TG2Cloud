# v1.6.2 发布与兼容记录

2026-11-30，[v1.6.2 正式版](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.6.2)已发布。同标签原生双架构验证通过，源码、镜像和两种 Compose 部署包已核验。真实用户 VPS 验收尚未执行。

## 范围和兼容

- CloudDrive2 的宿主总内存门槛为 900 MiB，与 OpenList 一致。总盘容量低于推荐的 20 GB 时显示提示。独立 Docker 盘的脚本复检沿用 OpenList 的新装与升级限值。
- 公网／可信内网使用相同预检。CloudDrive2 挂载需要 /dev/fuse。两种 Edition 的安装余量、暂存预算、运行时的资源保护及既有目录按部署方式计算。
- 增加 v1.6.1 的两种网关可信升级基线。业务数据库 schema 3。按原部署方式升级，先备份数据库、配置和 Session。回退时匹配原版本与对应快照。

## 提交和资产核验

辅助提交 A 为 `2ad8411d6e15d5c98071bf2cce3b982f71b56eaa`。两条入口均固定该提交。80 个公开 helper 文件的 Git 对象及 5 个匿名下载样本一致。A 的五组 GitHub Actions 已通过。

- [tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46374306722)
- [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46374312570)
- [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46374318945)
- [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46374326065)
- [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46374332145)

入口 B 为 `77b7cbbebca477ead3d90234401528ee3c763b5f`，五组检查均通过。[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375239528) · [VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375244773) · [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375251285) · [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375256480) · [website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375261618)

正式标签对象为 `2faadb8fb69adaadf5ba28c40d6efa1aafd8c8f4`，指向 B。[原生双架构源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46375730226)和[镜像与 Compose 部署包](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/46376263459)均通过。本地 Python 回归 1,728 项中 1,693 项通过、35 项条件跳过、0 失败。网站 39 项测试通过。

下载并核对五个发布资产。源码包的 415 个文件与正式标签一致，两套 Compose 部署包与使用同标签源码和实际镜像重新组装的文件一致。

| 发布资产 | 实际 SHA256 |
| --- | --- |
| `COMPOSE-SHA256SUMS.txt` | `f193fd7fb68e9bae93d2bb8f88d1df9b555b60650b098372abc16b311153029e` |
| `SHA256SUMS.txt` | `b3444fb44b1cee2bc44d6d4341e5a32089f32dc05b5809255bd6f64fab59377a` |
| `TG2Cloud-v1.6.2-compose-clouddrive2.tar.gz` | `ebcd21f5be959df591d8bcf15578dc4b5c6d6879547824203811633554fc8ee3` |
| `TG2Cloud-v1.6.2-compose-openlist.tar.gz` | `760403a0699f38901591fa1e9b9d6c8dc8386be142b0c0ab2d31c6adf0d31fab` |
| `TG2Cloud-v1.6.2-source.tar.gz` | `c5aa441045f2d4dbc78874d41aca0a40ef820721b705f080ff51c63e9b61d18c` |

共享镜像为 `ghcr.io/luopojunzi/tg2cloud@sha256:15b614fed6520a5b72f3e7ead4669d8b1d6fb17ab0ca3cf60b6071ed84ee80bb`。匿名核对两平台清单和配置摘要。版本与提交对应 v1.6.2，镜像用户为 `10001`。

| 平台 | 镜像摘要 |
| --- | --- |
| `linux/amd64` | `sha256:7c321c414d6f1e4f3909fe134ee5604dd8e2023fb80f0eaecedcd3d29ca7e6be` |
| `linux/arm64` | `sha256:fe9732f87d35f8e274d527f3fc750a852bb4bede3bb4bc80f6d26c64ac67b30c` |

## 1 GiB VPS 验收

1. 在隔离测试机核对 Linux 实际识别的总内存与 /dev/fuse。900 MiB 是安装门槛。检查安装目录和 Docker 数据目录的实际可用空间。
2. 按公网或内网指南安装 CloudDrive2。看安装摘要中的 Bot／CLI 版本、容器健康和业务就绪。
3. 配置网关和专用 WebDAV 账户，向测试 Bot 发送一个自有小文件。查看 WebDAV 大小复验和存储端结果，再测一个常用大小的文件。
4. 重启实例后复查业务就绪、转存和内存观察，保留脱敏诊断。发生资源等待时记录有效可用内存、磁盘及队列原因。发布前尚未执行真实 Telegram、网关转存、DNS 或 ACME。
