# v1.6.2 发布与兼容记录

当前状态：待发布。同标签原生双架构核验安排在正式发布流程。真实用户 VPS 验收尚未执行。

计划发布 TG2Cloud-v1.6.2-source.tar.gz、TG2Cloud-v1.6.2-compose-clouddrive2.tar.gz、TG2Cloud-v1.6.2-compose-openlist.tar.gz 及各自校验清单。当前未生成发布资产，SHA256 以实际下载核验为准，不填写虚构摘要。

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

入口 B 与同标签发布的结果按实际完成进度记录。

## 1 GiB VPS 验收

1. 在隔离测试机核对 Linux 实际识别的总内存与 /dev/fuse。900 MiB 是安装门槛。检查安装目录和 Docker 数据目录的实际可用空间。
2. 按公网或内网指南安装 CloudDrive2。看安装摘要中的 Bot／CLI 版本、容器健康和业务就绪。
3. 配置网关和专用 WebDAV 账户，向测试 Bot 发送一个自有小文件。查看 WebDAV 大小复验和存储端结果，再测一个常用大小的文件。
4. 重启实例后复查业务就绪、转存和内存观察，保留脱敏诊断。发生资源等待时记录有效可用内存、磁盘及队列原因。发布前尚未执行真实 Telegram、网关转存、DNS 或 ACME。
