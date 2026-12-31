## TG2Cloud v1.8.1

本版本完善 TG2Cloud Media 的网页首次设置流程，并使用 Media 专属 Nginx 反向代理承载 HTTPS。CloudDrive2 与 OpenList 的既有部署路径保持不变。

- Media 后端默认只监听回环 17880，systemd 和 Docker Compose 均提供独立 Nginx 反代
- 网页完成管理员、Bot、个人监听账号和网盘配置，减少 Linux 终端手工输入
- 证书副本、续期重载、同源校验和失败回退补齐回归测试

## TG2Cloud v1.8.0

TG2Cloud Media 正式纳入统一 Release，原有 CloudDrive2 与 OpenList 部署方式继续保留。

## 本版内容

- 新增独立 TG2Cloud Media 部署包，支持 Linux AMD64、ARM64 和 Docker Compose。
- Media 提供本地资源入库、SQLite 媒体索引、视频信息提取、封面、预览、分类、搜索、播放、收藏、观看历史和断点续播。
- Media 支持多网盘账号、指定上传目录、远端核验、断点续传、上传速度监测、失败恢复和本地空间自动释放。
- Media 安装、升级、HTTPS、备份、回退和卸载沿用隔离生命周期检查，不接管原有 CloudDrive2 或 OpenList 实例。
- 原有 Bot 手动转存、频道与群组监听、筛选、命名、去重、队列、失败保留和资源保护保持兼容。

## 升级与验收

CloudDrive2 与 OpenList 沿用原有 schema 3 和升级回退边界。Media 当前 schema 13，升级前会备份配置、数据库、Session 和媒体数据。SG 已完成 1 GiB 隔离容器的低内存、升级、回退和卸载模拟，真实 1GB 宿主长期稳定性仍需发布后单独验收。见[发布记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/development/V181-ACCEPTANCE.md)。
