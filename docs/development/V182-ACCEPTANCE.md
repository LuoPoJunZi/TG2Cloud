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

同标签原生双架构发布工作流 [53078569404](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53078569404) 已通过，Compose 双架构工作流 [53079600223](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53079600223) 已通过。正式 Release 为 [v1.8.2](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.8.2)，包含源码、两份 Compose 包和 Media 包。GHCR 多架构 manifest 为 `ghcr.io/luopojunzi/tg2cloud@sha256:5cd32529d2006b3afe53dfe82264a9a3ebe4a2aca72a5ca68c889ba31044c9d6`。

实际校验摘要如下，均来自 Release 下载的校验清单：

| 资产 | SHA256 |
| --- | --- |
| `TG2Cloud-v1.8.2-source.tar.gz` | `2c2ab635716ea008ad6267d21867c0bdd5fd2505d3007ee97612f4dec20a800a` |
| `TG2Cloud-v1.8.2-compose-clouddrive2.tar.gz` | `c584cd7511f9111be82d119839bd883e96e6248dee1daeef53dd6b9202f88254` |
| `TG2Cloud-v1.8.2-compose-openlist.tar.gz` | `e0d9dff75fc5d72e0109fabe06b7ff3da62caea2157d6567e46ad7528eee35ef` |
| `TG2Cloud-v1.8.2-media-compose.tar.gz` | `0e95a74e42cdd79886fc87ad9327b8f8f44d7602e047c66f3ced31e2eac0b854` |
| `TG2Cloud-v1.8.2-media-linux-amd64.tar.gz` | `16d52c1d565517ae9c5a2d88f42c606343446871dad8788ffb19a77f06d6e61e` |
| `TG2Cloud-v1.8.2-media-linux-arm64.tar.gz` | `c92e5a55159e85c3436351fe5d3802d654b062a948cef758b238c29379910ca0` |

## 兼容与边界

CloudDrive2 和 OpenList 继续使用原有容器名、网络名、数据目录、数据库、Bot Session 和 WebDAV 配置。Media 继续使用独立目录、服务、数据库和 Compose 项目。真实用户 VPS 尚未执行，未进行真实 Telegram、网盘、公网 DNS、ACME 或长期稳定性验收。CI 和发布资产通过不等于实机全链路验收通过。
