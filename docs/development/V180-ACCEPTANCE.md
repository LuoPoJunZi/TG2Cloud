# v1.8.0 发布与兼容记录

本版把 TG2Cloud Media 纳入统一源码、镜像和部署包发布链路。CloudDrive2 与 OpenList 的既有安装、升级、监听、转存、队列、失败保留和回退路径保持不变，数据库沿用 schema 3。

## 发布前本地检查

- Media 生命周期与部署定向回归通过，覆盖安装、升级、HTTPS 失败保护、回退、卸载保留数据、Compose 预检和低资源预检。
- Media 低资源测试通过。安装诊断以只读方式显示数据盘可用空间和可用内存，不增加硬性门槛。
- Python、Ruff、compileall、仓库结构和安全策略检查按交接记录完成。当前 Windows 环境复跑全量测试时缺少 `psutil`、`telethon` 等依赖，完整结果以 Linux CI 为准。

## SG 隔离实机记录

甲骨文云 SG 宿主实际为 12.5 GiB 内存和约 80 GiB 可用磁盘，因此没有把宿主机宣称为 1GB VPS。使用独立 ARM64 Media 容器施加 1 GiB 内存上限，旧 schema 12 数据升级到 schema 13，SQLite `quick_check` 通过。

约 5 分钟、60 次采样中，容器始终运行，OOM 为 false，重启次数为 0，内存约 4.7–5.8 MiB。旧程序 → 当前程序 → 恢复旧数据库和旧程序的隔离回退演练通过。测试容器已停止并移除，数据库和回退备份保留。

生产 CloudDrive2 Bot、Media 隔离站点和 Bot 均未修改，暂停中的真实视频未恢复或删除。

## 发布边界

- 当前尚未创建正式 Tag 或 Release，版本状态为待发布。计划资产包括 `TG2Cloud-v1.8.0-source.tar.gz`、`TG2Cloud-v1.8.0-compose-clouddrive2.tar.gz` 和 `TG2Cloud-v1.8.0-compose-openlist.tar.gz`，它们以及 Media 资产均为当前未生成状态，不填写虚构摘要。真实用户 VPS 验收尚未执行。待同标签原生双架构 CI、镜像构建和发布校验完成后再补录实际 Actions 运行链接与 SHA256。
- 1 GiB 结果来自隔离容器限额，不代表真实 1GB 宿主长期运行。
- 本轮未执行真实 systemd 卸载，未进行 24–48 小时稳定性观察。
- 真实用户 VPS、真实 Telegram 新文件、真实 115 最终入库、公开 DNS、ACME 续期和外部网络播放仍需发布后验收。
- Tag、CI、源码包、Media 包、镜像摘要和公开下载链接将在正式发布后补录。

## 兼容与回退

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、SQLite 数据库、Bot Session 和 WebDAV 配置。Media 使用独立目录、服务、数据库和 Compose 项目。升级失败时保留原程序、配置、数据库和媒体数据，回退使用与实例匹配的备份。
