# v1.8.3 发布与兼容记录

本版完善 TG2Cloud Media 网页后台，并把 Media 加入公开一键安装向导的第 3 项。CloudDrive2 与 OpenList 的既有部署、转存、监听、队列、失败保留和回退路径保持独立。

## 本版改动

- Media 后台采用响应式管理壳层，运行概览、视频管理、归档任务、网盘管理、Telegram 监听、媒体处理和配置中心沿用现有 Go 路由、认证和权限。
- 网盘目录按稳定远端目录 ID 直接选择或取消选择，内部目标别名由程序生成，网盘文件不因取消选择而删除。
- 归档任务补充任务详情、封面、阶段进度和上传速度展示，桌面端与手机端保持同一服务端权限校验。
- Media HTTPS 健康检查兼容网页首次设置返回的 JSON 就绪状态，证书副本保持 Nginx 可读，私钥保持受控权限。
- 公开一键安装向导显示 `1. CloudDrive2`、`2. OpenList`、`3. Media`。选择 Media 后进入独立 Media 安装器，受管旧实例不会被 Media 接管。

## 本地验证

- Media Go 定向回归、网页模板回归、任务与网盘回归已在交接记录中通过。
- Media 生命周期回归覆盖 HTTPS 健康响应和证书权限。
- Python 菜单回归确认序号 3 返回 `media`，仓库结构检查通过。
- Windows 本地未安装 Go 工具链，Linux、Docker、ShellCheck 和真实 VPS 验收以 GitHub Actions 与发布后验收为准。发布前主分支的 tests、VPS installer checks、repository-quality、docs-quality 和 website-docs 工作流均通过。

## 发布状态

正式 Release [v1.8.3](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.8.3) 已发布，沿用 CloudDrive2/OpenList schema 3。同标签原生双架构 CI [53128381149](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53128381149) 通过，Compose 双架构打包与镜像摘要 [53129718450](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53129718450) 通过。主分支发布前的 tests [53127924654](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53127924654)、VPS installer checks [53127928190](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53127928190)、repository-quality [53127814159](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53127814159)、docs-quality [53127814162](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53127814162) 和 website-docs [53127814193](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/53127814193) 均通过。Compose 多架构镜像为 `ghcr.io/luopojunzi/tg2cloud@sha256:d2a634a380f58b2c75724eb2be273df54c0e51f0916d2cc66c9fa90d60ae1e65`。

正式资产 SHA256 如下：

| 资产 | SHA256 |
| --- | --- |
| `TG2Cloud-v1.8.3-source.tar.gz` | `0729d59bf068e5e75598bff85d2b13ff82a86d687f06bc3bbb630a2699e5d14e` |
| `TG2Cloud-v1.8.3-compose-clouddrive2.tar.gz` | `320995630842a514786cc10733eebacd707cb44228f63df2edc80ad296c6e0dd` |
| `TG2Cloud-v1.8.3-compose-openlist.tar.gz` | `7c7b85caa4812df07d9508da1dad9284ea0d715ae99a8a704117b831615280ab` |
| `TG2Cloud-v1.8.3-media-compose.tar.gz` | `9e4001e2c906cf62c3581304fae52ab3a6196aa91111ae2ce8a04f07393534e1` |
| `TG2Cloud-v1.8.3-media-linux-amd64.tar.gz` | `5ef371acbabc99c4cb95c4cbf8635d83274b769c50902d0a2e485d4e09395379` |
| `TG2Cloud-v1.8.3-media-linux-arm64.tar.gz` | `c5f9a604727fbd059c23b9cf08378b93951cd3d8f4275643e717bfa4433c372f` |

真实用户 VPS、Telegram、115/其他网盘和公网服务人工验收尚未执行。本记录不把 CI、隔离测试或发布包核验当作真实用户 VPS 验收。

## 兼容边界

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、数据库、Bot Session 和 WebDAV 配置。Media 继续使用独立目录、服务、数据库和 Compose 项目。本版不执行 VPS 部署、云端删除或真实 Telegram/网盘转存。
