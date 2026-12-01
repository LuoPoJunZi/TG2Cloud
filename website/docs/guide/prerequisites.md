# 部署前准备

准备好一台自己控制的 Linux 主机、可用的 SSH 终端和浏览器、Telegram Bot 配置，以及一个可写的云存储目标。使用一键脚本或独立 Compose 部署。

## 推荐环境与硬门槛

| 项目 | 基础建议 | 说明 |
| --- | --- | --- |
| VPS | 轻量评估从 1 核 / 1 GiB 内存 / 20 GB SSD 起 | 按实际可用空间选择暂存预算，批量使用可考虑 4 核 / 8GB / 80～100GB |
| 系统 | Debian／Ubuntu、原生 64 位 AMD64／ARM64 用户态 | 支持原生两架构；NAS 还须满足系统与网关条件 |
| 登录权限 | 以 root 运行脚本 | 使用自己的 SSH 终端登录主机 |
| 本地设备 | 可用的终端和浏览器 | Windows、macOS、Linux 均可 |
| 网络 | VPS 可达 Telegram、镜像仓库及目的端 | 按实际文件量准备流量 |
| CloudDrive2 | 受管容器需要 `/dev/fuse` | OpenList Edition 产品配置不要求 FUSE |

公网 VPS 的受管 CloudDrive2/OpenList 还需要一个指向当前 VPS 的独立域名，并允许公网 TCP 80/443 入站。没有可用 IPv6 时不要配置 AAAA；Cloudflare 首次签发证书时使用“仅 DNS”。可信内网使用独立 LAN 入口、私有 IPv4 和 HTTP，不对公网开放。

## 原生 AMD64 / ARM64

:::warning 公网 NAT 的 HTTPS 前置检查
公网 NAT 主机可能只有私有网卡地址。满足严格 DNS、AAAA 和端口归属条件后，向导要求手动核对云控制台公网 IPv4，执行前再次复核；后续 ACME／TLS 自检仍须通过。旧工具缺少该步骤时先更新，不把公网 A 改成私有 IP，详见[VPS 指南](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/VPS-INSTALL.md#公网-nat-与域名检查)。
:::

新源码将 x86_64／amd64 统一为 `linux/amd64`，aarch64／arm64 统一为 `linux/arm64`，核对 64 位 Python、dpkg 用户态、本机 rootful Docker 及实际镜像；不安装 QEMU、不接受远端 daemon 或强制平台覆盖。两 Edition 和公网／内网／外部 WebDAV 共用规则，不增加 ARM 专用入口。

原生隔离 CI 与单机用户验收分别记录；不能据此推定所有 NAS、OpenList、手机外网或故障回退均已通过。历史证据见[完整更新记录](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/CHANGELOG.md)，平台限制见[架构说明](https://github.com/LuoPoJunZi/TG2Cloud/blob/main/docs/ARCHITECTURES.md)。

Oracle Ampere A1 的 Ubuntu 24.04／26.04、Debian ARM64 需确认 `uname -m` 为 aarch64／arm64、`getconf LONG_BIT` 为 64、`dpkg --print-architecture` 为 arm64。检查 Docker／Compose 与 `/dev/fuse`；CloudDrive2 仍需 FUSE 和原权限，OpenList 不要求 FUSE。脚本不会调整 Oracle 安全组或防火墙，真实挂载、HTTPS、转存和回退仍需独立验收。

当前源码的 CloudDrive2 和 OpenList 一键部署均要求至少 900 MiB 总内存。安装文件系统低于推荐的 20 GB 总容量会提示。实际放行还要满足暂存预算、磁盘保留线、Docker 数据盘和 inode 检查。已有 Docker、可复用 Docker Nginx 和有效证书，且安装目录与镜像、构建缓存同盘时，一键首次安装可用 3 GiB 安装余量和 3 GiB 磁盘安全线。暂存预算按可用空间计算。接近门槛时先验证真实转存。

## VPS 信息清单

准备服务器 IP 或域名、SSH 端口、用户名，以及密码或 SSH 私钥。私钥设有口令时同时准备口令。非 root 用户还需确认 sudo 可用。

首次 SSH 连接应能通过服务商控制台核对主机指纹。不要只因“这是自己的 IP”就忽略指纹变化。

## Telegram 信息清单

| 字段 | 获取或确认方式 |
| --- | --- |
| Bot Token | 从 Telegram 的 `@BotFather` 创建或管理自己的 Bot |
| API ID | 在 [my.telegram.org](https://my.telegram.org) 创建应用后获取 |
| API Hash | 与 API ID 配套的应用凭据 |
| Allowed User | 你本人的 Telegram 数字 ID，不是 `@用户名` |

详见 [Telegram 配置](/deploy/telegram/)。

## 云存储与 WebDAV

云存储的登录、授权和挂载在你自己的 CloudDrive2 或 OpenList 后台完成。准备独立 WebDAV 用户，不要把云盘登录密码当成 WebDAV 密码。

建议先选一个专门的测试文件夹，确认能列目录、上传并删除小文件，再作为正式目标。CloudDrive2 还需要验证改名能力。

:::danger 不要把真实配置发出来
本网站不收集任何配置。不要将 Bot Token、API Hash、密码、私钥、Cookie、OAuth 凭据或含真实信息的截图发到公开 Issue。
:::

## 完成准备后

先从[下载页选择安装入口](/download/)，再按 [完整部署流程](/guide/quick-start/) 操作。安装目录或网关管理方式变化后，需要重新探测资源。
