# v1.8.0 发布与兼容记录

本版把 TG2Cloud Media 纳入统一源码、镜像和部署包发布链路。CloudDrive2 与 OpenList 的既有安装、升级、监听、转存、队列、失败保留和回退路径保持不变，数据库沿用 schema 3。

## 发布前本地检查

- Media 生命周期与部署定向回归通过，覆盖安装、升级、HTTPS 失败保护、回退、卸载保留数据、Compose 预检和低资源预检。
- Media 低资源测试通过。安装诊断以只读方式显示数据盘可用空间和可用内存，不增加硬性门槛。
- Python、Ruff、compileall、仓库结构和安全策略检查按交接记录完成。当前 Windows 环境复跑全量测试时缺少 `psutil`、`telethon` 等依赖，完整结果以 Linux CI 为准。

## 同标签 CI 与发布资产

v1.8.0 正式 Tag 和 Release 已发布。主 Release 工作流（同标签原生双架构） [52927155061](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/52927155061) 的准备、Linux 原生 AMD64／ARM64 验证、Media 双架构验证、Media 发布和 Release 资产校验全部通过。标准 Compose 工作流 [52928753258](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/52928753258) 也已通过，并向同一 Release 追加 CloudDrive2／OpenList 部署包。

发布资源与 SHA256 如下：

- `TG2Cloud-v1.8.0-source.tar.gz` `67f61e1d8dffe07c7618108b6a9391de61674990e969b0f083c08c3a18539af2`
- `TG2Cloud-v1.8.0-compose-clouddrive2.tar.gz` `21eabcc7f73dec88bb2ffd00e3a1bf7f4203b641f9636ebbc36e27402dd27434`
- `TG2Cloud-v1.8.0-compose-openlist.tar.gz` `bb4c380b73697ecfd23de6b32c36e04a20a761c5f683a99342fea52ff7939068`
- `TG2Cloud-v1.8.0-media-compose.tar.gz` `8edb4d197eb64b457db4ae36bed59de65e9b48ba06497e4afbdad2020d43fcf7`
- `TG2Cloud-v1.8.0-media-linux-amd64.tar.gz` `e7cde5f7dfe493fd867cc82ac3733d16cd9d61dd75bbe015c27f9272d1c79843`
- `TG2Cloud-v1.8.0-media-linux-arm64.tar.gz` `ab2b51f6c9e2fd7f7572f38e8e85ef11f324436e4b2b970a01ad666e92136624`
- Compose Bot 多架构镜像：`ghcr.io/luopojunzi/tg2cloud@sha256:ec3f32c9da44cf6ac31c4b9712b4db08f14a94e23855c33761b85a6a27f393f7`

当前正式入口为 [v1.8.0 Release](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.8.0)。以上记录均来自同一版本 Tag、发布资产和 Actions 结果，不以 main 后续变化替代正式版本事实。

## SG 隔离实机记录

甲骨文云 SG 宿主实际为 12.5 GiB 内存和约 80 GiB 可用磁盘，因此没有把宿主机宣称为 1GB VPS。使用独立 ARM64 Media 容器施加 1 GiB 内存上限，旧 schema 12 数据升级到 schema 13，SQLite `quick_check` 通过。

约 5 分钟、60 次采样中，容器始终运行，OOM 为 false，重启次数为 0，内存约 4.7–5.8 MiB。旧程序 → 当前程序 → 恢复旧数据库和旧程序的隔离回退演练通过。测试容器已停止并移除，数据库和回退备份保留。

生产 CloudDrive2 Bot、Media 隔离站点和 Bot 均未修改，暂停中的真实视频未恢复或删除。

## 验收边界

- 真实用户 VPS 验收尚未执行。真实 Telegram 新文件、真实 115 最终入库、公开 DNS、ACME 续期和外部网络播放仍需按发布后的实际环境单独验收。
- 1 GiB 结果来自隔离容器限额，不代表真实 1GB 宿主长期运行。
- 本轮未执行真实 systemd 卸载，未进行 24–48 小时稳定性观察。
- 发布检查通过不等于真实网盘最终入库、真实网络吞吐或长期稳定性已确认。

## 兼容与回退

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、SQLite 数据库、Bot Session 和 WebDAV 配置。Media 使用独立目录、服务、数据库和 Compose 项目。升级失败时保留原程序、配置、数据库和媒体数据，回退使用与实例匹配的备份。
