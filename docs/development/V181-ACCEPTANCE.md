# v1.8.1 发布与兼容记录

本版完善 TG2Cloud Media 的网页首次设置和 HTTPS 反向代理。CloudDrive2 与 OpenList 的既有安装、升级、监听、转存、队列、失败保留和回退路径保持不变，现有业务数据库继续使用 schema 3。

## 发布前本地检查

- Media systemd/Compose 部署与生命周期回归 33/33 通过，覆盖 Nginx 配置生成、证书副本、续期重载、失败回退、卸载保留数据和端口冲突保护。
- Media 网页首次设置、Bot 配置、个人监听授权和反代同源校验均有回归覆盖。
- Python 全量测试 1976 项通过，36 项按平台条件跳过。仓库检查、compileall、Ruff 和 diff 检查通过。

## 同标签 CI 与发布资产

同标签原生双架构 CI 将生成源码包、CloudDrive2/OpenList Compose 包和 Media 双架构资源。对应文件名包括 `TG2Cloud-v1.8.1-source.tar.gz`、`TG2Cloud-v1.8.1-compose-clouddrive2.tar.gz` 和 `TG2Cloud-v1.8.1-compose-openlist.tar.gz`。当前尚未执行正式发布，CI 运行编号、资产 SHA256 和镜像摘要待发布后补入，不填写虚构摘要。

状态：待发布，当前未生成正式 Release 资产。

当前工作区未执行 Go 编译、Docker Compose 实机、Linux Nginx/Certbot、真实域名或真实用户 VPS 验收。Windows 本地通过的 Python 回归不替代 Linux、Docker 和真实网关验证。

## 兼容与回退

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、SQLite 数据库、Bot Session 和 WebDAV 配置。Media 使用独立目录、服务、数据库和 Compose 项目。Media 域名模式的后端仅监听回环地址的 `17880` 端口，由专属 Nginx 提供 HTTPS；端口冲突时停止安装，不接管共享代理。

升级失败时保留原程序、配置、数据库和媒体数据，回退使用与实例匹配的备份。真实 Telegram、网盘最终入库、公网 DNS、ACME 续期、外部网络播放和长期稳定性仍需单独验收。
