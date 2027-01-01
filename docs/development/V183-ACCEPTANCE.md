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
- Windows 本地未安装 Go 工具链，Linux、Docker、ShellCheck 和真实 VPS 验收以 GitHub Actions 与发布后验收为准。

## 发布状态

本文件在候选提交阶段记录改动范围。当前状态为待发布，沿用 CloudDrive2/OpenList schema 3。同标签原生双架构 CI、真实用户 VPS 和公网服务尚未执行或完成。当前未生成 `TG2Cloud-v1.8.3-source.tar.gz`、`TG2Cloud-v1.8.3-compose-clouddrive2.tar.gz` 和 `TG2Cloud-v1.8.3-compose-openlist.tar.gz` 等官方资产。这里不填写虚构 SHA256、镜像摘要或 Actions 编号，不填写虚构摘要，正式 Release 完成后再补充实际结果。

## 兼容边界

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、数据库、Bot Session 和 WebDAV 配置。Media 继续使用独立目录、服务、数据库和 Compose 项目。本版不执行 VPS 部署、云端删除或真实 Telegram/网盘转存。
