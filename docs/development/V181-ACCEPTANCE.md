# v1.8.1 发布与兼容记录

本版完善 TG2Cloud Media 的网页首次设置和 HTTPS 反向代理。CloudDrive2 与 OpenList 的既有安装、升级、监听、转存、队列、失败保留和回退路径保持不变，现有业务数据库继续使用 schema 3。

## 发布前本地检查

- Media systemd/Compose 部署与生命周期回归 33/33 通过，覆盖 Nginx 配置生成、证书副本、续期重载、失败回退、卸载保留数据和端口冲突保护。
- Media 网页首次设置、Bot 配置、个人监听授权和反代同源校验均有回归覆盖。
- Python 全量测试 1976 项通过，36 项按平台条件跳过。仓库检查、compileall、Ruff 和 diff 检查通过。

## 同标签 CI 与发布资产

v1.8.1 正式 Tag 和 Release 已发布。主 Release 工作流（同标签原生双架构）[52963135680](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/52963135680) 的准备、Linux AMD64/ARM64 验证、Media 双架构验证、Media 发布和 Release 资产校验全部通过。Compose 工作流[52965020925](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/52965020925)也已通过，并向同一 Release 追加 CloudDrive2/OpenList 部署包。

发布资源与 SHA256 如下：

- 源码包 `TG2Cloud-v1.8.1-source.tar.gz`：`13aaf114de41c899904634b83b97b78c35fbbb73b7413478ff25d50962f207ee`
- CloudDrive2 Compose 资源：`TG2Cloud-v1.8.1-compose-clouddrive2.tar.gz`
- OpenList Compose 资源：`TG2Cloud-v1.8.1-compose-openlist.tar.gz`
- CloudDrive2 Compose 包：`08ae18e6cf204e85774b79d16481b446532fe031f519d97c29f1a26b4852c25c`
- OpenList Compose 包：`3d53669b7855b954202680254769ed40ab768d5bea41751b69811eb40f5dd0fe`
- Media Compose 包：`affd018ba8e138b1ee72156637d1c1656fa29f208a565c7e3a56897459529cf2`
- Media Linux AMD64 包：`eb78c4b9f8c059376f5eb9c9b3ce40a5ac22504521989163d993500b1f568bdd`
- Media Linux ARM64 包：`8ae6c3503cc09c4ddab7242dee5f3f1485d9aa2af398b3ef0cab738893a6dd1a`
- Compose Bot 多架构镜像：`ghcr.io/luopojunzi/tg2cloud@sha256:92f6469a51759a01619aa0c1ecbe7fbba8a0c76f93fc500f3dcad07ef7092c5b`

当前正式入口为 [v1.8.1 Release](https://github.com/LuoPoJunZi/TG2Cloud/releases/tag/v1.8.1)。以上记录均来自同一版本 Tag、发布资产和 Actions 结果，不以 main 后续变化替代正式版本事实。

当前工作区尚未执行 Go 编译、Docker Compose 实机、Linux Nginx/Certbot、真实域名或真实用户 VPS 验收。Windows 本地通过的 Python 回归和 GitHub CI 不替代真实网关、Telegram、网盘和公网验收。

## 兼容与回退

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、SQLite 数据库、Bot Session 和 WebDAV 配置。Media 使用独立目录、服务、数据库和 Compose 项目。Media 域名模式的后端仅监听回环地址的 `17880` 端口，由专属 Nginx 提供 HTTPS；端口冲突时停止安装，不接管共享代理。

升级失败时保留原程序、配置、数据库和媒体数据，回退使用与实例匹配的备份。真实 Telegram、网盘最终入库、公网 DNS、ACME 续期、外部网络播放和长期稳定性仍需单独验收。
