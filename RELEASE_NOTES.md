## TG2Cloud v1.8.4

本版本修复 Media 子安装器在脚本输入流或非交互外层会话中读取 EOF 的问题。Media 菜单、安装参数、执行确认、卸载确认和监听登录统一从控制终端读取，普通终端、`/dev/tty` 和自动化测试输入保持兼容。CloudDrive2、OpenList、Bot、监听、转存、队列和 Docker Compose 路径不变。

发布资产、同标签 CI 结果和兼容范围见[本版记录](docs/development/V184-ACCEPTANCE.md)。

## TG2Cloud v1.8.3

本版本完善 TG2Cloud Media 网页后台，并将 Media 加入公开一键安装向导的第 3 项。

- Media 后台采用响应式管理壳层，包含运行概览、视频管理、归档任务、网盘管理、Telegram 监听、媒体处理和配置中心。
- 网盘目录支持直接选择、取消选择和稳定的内部目标别名，不要求用户重复填写目录名称。
- 归档任务显示任务详情、封面、阶段进度和上传速度，桌面端与手机端共用同一权限边界。
- Media HTTPS 健康检查兼容网页首次设置状态，证书副本保持 Nginx 可读且私钥权限受控。
- CloudDrive2、OpenList、一键安装、Docker Compose 和既有 Bot 功能继续独立运行。

发布资产、同标签 CI 结果和兼容范围见[本版记录](docs/development/V183-ACCEPTANCE.md)。

## TG2Cloud v1.8.2

本版本优化 TG2Cloud Media 的网站入口和视觉体验。

- 首次访问根地址显示居中的浅色管理员创建页，管理员名称和密码由网页设置。
- 创建管理员后统一进入网页登录，未登录访问 `/setup` 不再直接打开设置写入页面。
- Nginx 反向代理、本机回环访问、旧版环境密码认证和健康检查保持兼容。
- Media 首页、管理页、网盘页和监听页采用浅色背景，播放器区域保留深色视觉。
- CloudDrive2、OpenList、一键安装和 Docker Compose 的既有部署边界保持不变。

发布资产、同标签 CI 结果和正式验收记录见 [v1.8.2 发布与兼容记录](docs/development/V182-ACCEPTANCE.md)。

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

CloudDrive2 与 OpenList 沿用原有 schema 3 和升级回退边界。Media 当前 schema 13，升级前会备份配置、数据库、Session 和媒体数据。SG 已完成 1 GiB 隔离容器的低内存、升级、回退和卸载模拟，真实 1GB 宿主长期稳定性仍需发布后单独验收。见[发布记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/b6fdb422431b5746b7875891a5a74b507de8112c/docs/development/V181-ACCEPTANCE.md)。
## TG2Cloud v1.8.4

本版本修复 Media 子安装器在脚本输入流或非交互外层会话中读取 EOF 的问题。Media 菜单、安装参数、执行确认、卸载确认和监听登录统一从控制终端读取，普通终端、`/dev/tty` 和自动化测试输入保持兼容。CloudDrive2、OpenList、Bot、监听、转存、队列和 Docker Compose 路径不变。

发布资产、同标签 CI 结果和兼容范围见[本版记录](docs/development/V184-ACCEPTANCE.md)。

