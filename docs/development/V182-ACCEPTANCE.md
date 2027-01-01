# v1.8.2 发布与兼容记录

本版优化 TG2Cloud Media 的首次访问、管理员登录和网页视觉。CloudDrive2 与 OpenList 的既有安装、升级、监听、转存、队列、失败保留和回退路径保持不变，继续使用 schema 3。

## 本版改动

- 首次访问网站根地址显示居中的浅色管理员创建页，管理员名称和密码由网页设置。
- 管理员创建后统一进入网页登录，未登录访问 `/setup` 会跳转登录入口，不能直接写入首次设置。
- Media 的 Nginx 反向代理、本机回环 HTTP、健康检查、旧版环境密码认证和 Bot 内部交接保持兼容。
- Media 首页、管理页、网盘页和监听页改为浅色背景，播放器和视频预览保留深色区域。
- 部署教程同步说明根地址首次设置，不再要求直接打开 `/setup`。

## 本地验证

- Go 定向回归通过：`TestWebSetupOnboarding`、`TestWebAdminPasswordOnboarding`、`TestWebLocalHTTPOnboarding`、`TestPrivateViews`、`TestTelegramLinkAfterLogin`。
- Go 源码通过 `gofmt` 检查，`git diff --check` 通过。
- 仓库检查通过，网站入口和 Media 部署文档已更新。
- Windows 本地完整 Python 检查受到 FFmpeg、Git Bash 进程映射权限、构建缓存权限和 Linux/Docker 条件影响，不能替代 Linux CI。

## 同标签 CI 与发布资产

v1.8.2 待发布。正式 Tag `v1.8.2` 创建后补充同标签原生双架构 CI 链接、源码包、两份 Compose 包、Media 包及 SHA256。预计资产名称包括 `TG2Cloud-v1.8.2-source.tar.gz`、`TG2Cloud-v1.8.2-compose-clouddrive2.tar.gz` 和 `TG2Cloud-v1.8.2-compose-openlist.tar.gz`。当前未生成正式资产，SHA256 不填写虚构摘要。未完成这些核验前，不把本地检查写成发布资产或实机验收通过。

## 兼容与边界

CloudDrive2 和 OpenList 继续使用原有容器名、网络名、数据目录、数据库、Bot Session 和 WebDAV 配置。Media 继续使用独立目录、服务、数据库和 Compose 项目。真实用户 VPS 尚未执行，未进行真实 Telegram、网盘、公网 DNS、ACME 或长期稳定性验收。
