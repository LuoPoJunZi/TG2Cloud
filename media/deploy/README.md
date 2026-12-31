# TG2Cloud Media · 独立 Linux 部署

[查看 Linux ARM64 隔离验收记录和未验证范围](ACCEPTANCE.md)

Media 可以独立使用 systemd 或 Docker Compose。只安装网站即可导入本地视频，Telegram Bot 可选。无需安装 CloudDrive2 或 OpenList。请先在隔离环境验收。

<a id="第七阶段--一键管理"></a>

## 一键安装与管理

升级前阅读[安全审核与兼容说明](../SECURITY.md)。使用专用 Bot 时必须同步更新两端；自管 Compose 应同时重建并重启 web 与 bot。受管配置 site.env、bot.env 必须由 root 独占，权限 600。

正式 Release 提供 Linux AMD64、ARM64 安装包及摘要文件。通过 TG2Cloud 主安装入口选择 Media 时会按当前稳定 Tag 和本机架构下载并校验对应安装包。自管 Compose 使用独立的镜像摘要包。源码开发入口仍可在可信源码根目录执行，源码构建需准备 Go。

- **systemd** 需要 FFmpeg、FFprobe，启用 Bot 时还需要 Python 3.12 与 venv。静音预览需要 FFmpeg 的 libx264 编码器。
- **两种部署方式** 升级前备份完整数据目录，首次启动会将 Media 数据库升级至版本 13。保留[视频预览](../backend/README.md#视频预览和画面定位)、[个人收藏和观看记录](../backend/README.md#收藏观看历史与续播)和[归档任务](../backend/README.md#归档任务管理)的暂停状态。[挂载已有网盘视频](../backend/README.md#挂载已有网盘视频)需管理员在网站逐个开启，无需额外的系统挂载权限。
- **Docker Compose** 需要 Linux 本地 Docker Engine 和 Compose 插件，建议使用已通过配置解析测试的 v2.39.4 或兼容版本。构建镜像需要访问基础镜像和软件包源。管理工具只连接本机 Docker 套接字，不安装、重启或清理 Docker。
- **HTTPS** 可选。留空域名仅绑定本机 17880。指定域名默认使用 8443，需有 OpenSSL。请确认这两个端口不与现有服务冲突。两种模式共用 Media 专用目录，一台机器只安装其中一种。

在包含 `media/` 的完整源码根目录运行下面这条命令。若使用 `sudo bash install.sh` 的交互菜单，也可以选择 **3. Media 私人影视库**。这只适用于完整源码，已发布的旧版在线脚本仍按原有网关流程工作。

```bash
sudo bash install.sh --edition media
```

1. 选择 **1. 安装或恢复**。首次安装按回车选 Docker Compose，输入 2 选 systemd。
2. 填写独立域名，按下方表格选择证书方式。只想本机试用时直接回车，不开放公网端口。
3. 选择是否启用专用 Bot。有可信的同架构 Linux 程序就填写绝对路径，否则留空，由本机 Go 编译。
4. 核对部署方式、地址和目录后确认。输入管理员密码两次，或留空生成随机密码。启用 Bot 时在本机按提示输入四项凭据，输入不回显。
5. 记下网站地址，使用 `admin` 登录。若使用随机密码，在私有终端用 `sudoedit /etc/tg2cloud-media/site.env` 查看 `TG2CLOUD_MEDIA_PASSWORD`。请勿分享这个文件。随后按下文「4. 验收与账号」检查播放与转存。

### 域名与自动 HTTPS

先把域名的 A 记录指向服务器公网 IP。如配置 AAAA，IPv6 也必须能访问。云服务器使用 NAT 时，公网地址可能与网卡不同，请核对入站转发及安全组。安装向导不要求重复填写公网 IP。

| 向导选项 | 需要准备什么 |
| --- | --- |
| 1. 自动签发 | 本机有 Certbot 和 systemd，公网可访问 TCP 80，且此端口空闲。Certbot 临时使用 80 验证域名。 |
| 2. 已有 HTTP 站点 Webroot | 已有 Nginx 等服务占用 80 时，填写该域名实际提供 HTTP 文件的宿主机目录。Docker Nginx 需填写绑定挂载的宿主机路径。确保外部可读取 `/.well-known/acme-challenge/`，同样需要 Certbot 和 systemd。 |
| 3. 已有证书 | 在 `/etc/letsencrypt/live/域名/` 准备 `fullchain.pem` 和 `privkey.pem`。原工具负责续期，证书变更后执行 `sudo tg2cloud-media renew`。 |

前两项经确认后使用 Let's Encrypt，不登记邮箱。已有同名证书时选 3。Media 自己提供 HTTPS，默认访问 `https://域名:8443`，请在安全组和防火墙放行选定端口。443 空闲时可以选 443。**不会改写 Nginx 站点或停止其他服务**，不要代理本机 17880。公网访问仍需从外部网络验收。

自动签发成功后，`tg2cloud-media-renew.timer` 每天检查两次。证书不变时不重启，变化时只刷新 Media 网站，已停止的网站保持停止。签发失败请先检查域名、80 端口及站点目录。切换后本机证书核对失败时安装器尝试恢复旧服务。已由 Certbot 签发的证书不会随回退或卸载删除。

### 日常管理

安装后在任意目录执行 `sudo tg2cloud-media`。此命令只管理独立 Media 实例。网站内的网盘、分类、监听规则与任务操作仍可直接在网页完成。

| 选项 | 用途 |
| --- | --- |
| 1. 升级 | 指定已审核的新版本完整源码根目录，按需提供预编译文件。 |
| 2. 运行状态、3. 运行日志、4. 服务管理 | 查看网站与 Bot 的状态、最近日志，启动、停止或重启本实例。分享日志前请脱敏。 |
| 5. 管理密码 | 重置网站管理员密码。正在运行的网站会重启，需重新登录。 |
| 6. 域名证书 | 从本机访问切换到 HTTPS、修改域名或端口、同步证书或查看有效期。配置切换会短暂停止 Media。 |
| 7. Telegram | 登录监听账号，或更新原 Bot 凭据。登录时暂停个人监听，之后在网站或 Bot 核对再启用。不能借此切换 Bot 或管理员。 |
| 8. 数据备份 | 保存配置与数据库快照。**不含视频和 drives.key**，完整恢复还需要原数据目录，见下文恢复说明。 |
| 9. 故障诊断 | 检查服务归属、磁盘和本机访问。网站运行且启用 HTTPS 时核对实际提供的证书。 |
| 99. 卸载 | 需要单独输入确认词。卸载后本地命令也会移除，保留数据可从源码入口重新安装。 |

只想预览自动 HTTPS 时，先将示例域名改为自己的域名。去掉 `--check` 后才会进入执行确认。使用已有 HTTP 站点时另加 `--webroot /实际站点目录`。

```bash
sudo bash install.sh --edition media install --mode compose --domain media.example.org --auto-https --check
```

也可以直接指定操作。以下示例选择 Compose，使用 systemd 时将 `--mode compose` 换成 `--mode systemd`。需要域名和 Bot 时，在两条安装命令后都加 `--domain media.example.org --port 8443 --bot`。

```bash
sudo python3 -B media/install.py install --mode compose --check
sudo python3 -B media/install.py install --mode compose
```

**升级**　在已审核的新源码根目录执行。只读检查核对目录、服务、证书和项目归属，不试运行新包。执行时先构建，再短暂停服，保存配置、SQLite 和 Session 快照，最后切换并检查本机入口。已有 Bot、HTTPS、数据和部署方式保持不变。第六阶段按标准 systemd 单元手动安装的实例，首次使用 `upgrade --adopt` 并带上原来的域名、端口和 Bot 选项，先加 `--check` 核对。未识别的部署和手改的受管文件不会自动覆盖。

```bash
sudo python3 -B media/install.py upgrade --check
sudo python3 -B media/install.py upgrade
```

**卸载**　先预览，再输入确认词 `TG2Cloud-Media`。这会停止并移除受管单元或本项目容器，程序移入本机回退目录。保留配置、数据库、账号、Session、视频、系统用户、证书和 Docker 镜像。重新运行 `install` 沿用原配置。不会删除网盘文件。

```bash
sudo python3 -B media/install.py uninstall --check
sudo python3 -B media/install.py uninstall
```

**回退**　切换失败时尝试恢复旧程序、单元或镜像。不会自动覆盖业务数据库。安装器输出的 `/opt/.tg2cloud-media-backup-*` 是私有目录，含敏感配置，不包含视频原件。需要完整回退时请在升级前另做完整停机备份。如果回退也失败，保留现场，先检查服务、端口和磁盘，再按下文第 5 节恢复。旧镜像及备份需要自行管理空间。

### 受管 Compose 的日常操作

管理工具生成的项目名为 `tg2cloud-media`。以下命令适用于受管 Compose，**不要**执行下方 systemd 的安装和启动命令。网页和可选 Bot 使用 Linux host 网络，网站沿用 Go 程序的回环和 TLS 端口。Bot 仅挂载独立数据目录的 bot 子目录，不挂载证书。配置来自独立 env 文件，请使用不加引号的单行值。容器权限允许读取其环境的管理员也能读取该服务凭据。

```bash
cd /opt/tg2cloud-media
sudo docker compose -p tg2cloud-media -f compose.yaml ps
# 仅启用 Bot 后，首次在交互终端登录监听账号
sudo docker compose -p tg2cloud-media -f compose.yaml run --rm --no-deps bot python -B -m media.bot listener-login
```

网站使用专用证书副本。手动更新证书后可执行 `sudo tg2cloud-media renew` 同步副本。不要手改受管 compose.yaml，不要将配置、证书或数据库放入 image 目录。

### 自己管理 Compose

也可用普通 Linux 用户生成独立目录，不经过上述一键管理。两条路线只选一条。请使用有本地 Docker 访问权限的非 root 用户，目录需位于仓库外，文件系统需支持硬链接。下面示例只开本机网站。

```bash
python3 -B -m media.deploy.compose --binary /绝对路径/media-server --output "$HOME/tg2cloud-media-compose"
cd "$HOME/tg2cloud-media-compose"
docker compose config --quiet
docker compose build web
docker compose up -d --no-build --wait
docker compose ps
```

如需 Bot，生成时加 `--bot`，启动前填写 `config/bot.env`。HTTPS 加 `--domain media.example.org`，启动前将证书链和私钥分别放入 `config/fullchain.pem` 和 `config/privkey.pem`，仅运行用户可读。证书必须与域名匹配。更新前停止服务并完整备份，使用新目录生成新包、保留原 config 和 data，确认配置一致再构建启动。停用使用 `docker compose down`，保留 config 和 data。此路线不受一键管理器接管。

## 手动 systemd 部署参考

以下是原有手工方案。已经通过一键管理器安装的用户跳过第 2、3 节。

| 项目 | Media 专用位置 |
| --- | --- |
| 网站程序与可选 Bot | `/opt/tg2cloud-media` |
| 密码与配置 | `/etc/tg2cloud-media` |
| 独立数据库、视频、Session | `/var/lib/tg2cloud-media` |
| 服务 | `tg2cloud-media.service`、可选 `tg2cloud-media-bot.service` |
| 入口 | 回环 17880，可选独立 HTTPS 8443 |

## 1. 准备

使用有 systemd 凭据支持的 Linux，例如 Debian 12 或更新版。准备与仓库 `go.mod` 相符的 Go、Python 3.10+、FFmpeg 和 FFprobe。启用 Bot 时另备 Python 3.12、venv 和专用 Telegram 账号信息。以下在源码根目录使用 Bash 操作，勿粘贴任何密钥到聊天或工单。

- **仅本机试用**　不需要域名。浏览器在服务器本机访问，或经私人 SSH 隧道访问。不要对外转发 17880。
- **域名访问**　选择独立子域名，如 `media.example.org`，配置 A 记录和可用的 AAAA 记录，直指服务器公网地址。允许访问所选 TCP 端口。已有网站占用 443 时保留 8443，不要停掉旧代理。此方案由 Media 直接处理 TLS，不信任转发头，不接 CDN。
- 系统中需已有覆盖域名的受信任证书链和私钥，默认路径为 `/etc/letsencrypt/live/域名/{fullchain.pem,privkey.pem}`。可用已有 Certbot 与 DNS 服务商插件完成 DNS-01 签发。通过 `sudo certbot certificates` 在本机确认路径。若证书名带后缀，请在生成的单元中仅调整两个 `LoadCredential` 源路径。不要给服务用户放开整个证书目录。
- 发布前检查 [安全策略维护说明](../../security/OPERATIONS.md)。生成工具和服务启动时会提示过期快照。更新策略后，需重新复制核验过的 `security/snapshot.json` 并重启 Media。域名模式读取实际连接来源，沿用仓库来源地址与客户端限制。

## 2. 生成全新的私有部署目录

```bash
set -e
umask 077
work="$(mktemp -d)"
bundle="$work/bundle"
(cd media/backend && go mod verify && CGO_ENABLED=0 go build -mod=readonly -trimpath -o "$work/media" ./cmd/media)
python3 -B media/deploy/prepare.py --binary "$work/media" --output "$bundle" \
  --domain media.example.org --port 8443 --bot
```

把示例域名改为自己的。仅本机部署时去掉 `--domain media.example.org --port 8443`，只用网站则去掉 `--bot`。生成工具只写新目录，不启用服务。目录含自动生成的管理员密码和可选的 Bot 交接密钥，不可分享或上传。不要使用未经核验的二进制。对另一种 Linux 架构编译时设置匹配的 GOARCH。

## 3. 安装

以下命令只用于全新安装。先检查 `tg2media` 用户、同名服务、上表目录和端口均未占用，已有实例请走升级步骤。安装前可检查生成的服务单元。保持在上一步的终端里。

```bash
app=/opt/tg2cloud-media
conf=/etc/tg2cloud-media
for p in "$app" "$conf" /var/lib/tg2cloud-media /etc/systemd/system/tg2cloud-media{,-bot}.service; do
  if sudo test -e "$p" || sudo test -L "$p"; then echo "已有 $p，停止"; exit 1; fi
done
sudo useradd --system --user-group --home-dir /var/lib/tg2cloud-media --shell /usr/sbin/nologin tg2media
sudo install -d -m 755 "$app"
sudo install -d -m 700 "$conf"
sudo install -m 755 "$bundle/media-server" "$app/media-server"
sudo install -m 600 "$bundle/site.env" "$conf/site.env"
if test -f "$bundle/snapshot.json"; then
  sudo install -m 644 "$bundle/snapshot.json" "$app/snapshot.json"
fi
if test -f "$bundle/bot.env"; then
  sudo install -m 600 "$bundle/bot.env" "$conf/bot.env"
  sudo cp -R "$bundle/src" "$bundle/media" "$app/"
  sudo chmod -R a+rX "$app/src" "$app/media"
  sudo python3.12 -m venv "$app/venv"
  sudo "$app/venv/bin/python" -m pip install --require-hashes -r "$bundle/bot.lock.txt"
  sudo chmod -R a+rX "$app/venv"
  sudoedit "$conf/bot.env"
fi
sudo install -m 644 "$bundle"/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemd-analyze verify "$bundle"/*.service
sudo systemctl enable --now tg2cloud-media.service
sudo systemctl is-active tg2cloud-media.service
```

Bot 的四个空值按[Bot 说明](../bot/README.md)填写。保留网站与 Bot 已配对的交接密钥。系统凭据文件通过私有编辑器查看，勿复制日志。私下用 `sudoedit /etc/tg2cloud-media/site.env` 查看或更换管理员密码，修改后重启网站。安装完成后妥善保管或移除本次临时部署目录，尤其是两份配置副本。

## 4. 验收与账号

1. 域名模式用另一台电脑或手机访问 `https://media.example.org:8443/`，确认浏览器证书检查通过。账号 `admin`，密码取自 `site.env` 的 `TG2CLOUD_MEDIA_PASSWORD`。证书或域名错误时检查路径、系统时间和域名解析，不要关闭证书验证。仅本机模式使用 `http://127.0.0.1:17880/` 的管理员 Basic 认证。
2. 管理 → 账号管理 → 填写账号、初始密码 → 选择权限 → 添加账号。账号为 3–32 位，以小写英文字母开头，可含小写字母、数字、下划线和短横线。使用不同的随机长密码，16–256 字节。管理员由服务器配置，网页不能再创建管理员。
3. 在另一浏览器登录只读成员，播放已授权的视频并拖动进度条。尝试访问 `/admin` 应返回 403。编辑可修改片名和分类，不能管理账号、查看归档异常摘要或访问归档管理 API。**两类成员均能观看库内全部视频**，不适合不同成员有不同保密范围的情况。
4. 将测试成员设为停用并保存。修改权限或密码后旧登录会在下一次请求时失效。已返回的数据、已建立的传输及尚未到期的网盘直链无法撤回。HTTPS 会话最长 12 小时，退出或服务重启会失效。成员账号仅能通过 HTTPS 登录。
5. 可选 Bot 在网站就绪后执行 `sudo systemctl enable --now tg2cloud-media-bot.service`。个人监听首次授权在服务器终端运行下列命令，登录后到网站「管理 → Telegram 监听」或 Bot 内启用。网站和 Bot 请同步升级，沿用原本机端口与交接密钥，见[网站端监听管理](../bot/README.md#网站端监听管理)。

```bash
sudo systemd-run --pty --wait --collect --uid=tg2media \
  -p WorkingDirectory=/opt/tg2cloud-media \
  -p EnvironmentFile=/etc/tg2cloud-media/bot.env \
  -p Environment=PYTHONPATH=/opt/tg2cloud-media/src \
  /opt/tg2cloud-media/venv/bin/python -B -m media.bot listener-login
```

本地导入时将授权测试文件放在服务用户可读位置，再执行 `sudo -u tg2media /opt/tg2cloud-media/media-server -data /var/lib/tg2cloud-media import /实际路径/sample.mp4`。归档默认关闭。请从网站进入「管理 → 网盘管理」，按[网盘授权与归档](../backend/README.md#网页网盘管理)操作。旧环境变量仅写入 site.env。升级快照不含 drives.key，另行私密备份该密钥和整个媒体库。

## 5. 续期、升级与回退

证书仍由原签发工具续期。systemd 在服务启动时载入证书，成功换证后需执行 `sudo systemctl restart tg2cloud-media.service`。可在该证书的 Certbot deploy hook 中仅为对应的 RENEWED_LINEAGE 调用此命令。重启会中断播放并要求重新登录。需要排查时只在本机查看 `sudo journalctl -u tg2cloud-media.service -n 40`，对外反馈先脱敏。

升级前先停止可选 Bot，再停止网站。保留整个配置目录、数据目录、旧程序与服务单元的私有备份。更新二进制、已核验快照和对应版本的可选 Bot 代码，保留原有配置与交接密钥。旧 Media 数据迁入时连同 bot 与 tg2cloud-media-v1 一起迁移并核对专用用户的文件权限，绝不混用两个旧网关的目录。首次打开会在事务中把版本 1–11 的媒体库升级至 12。升级后可从[管理后台](../backend/README.md#管理后台与资源设置)调整预览资源。先启动网站，验证后再启动 Bot。

回退时停止两个独立服务，另存升级后的数据，恢复相同时间点的完整旧备份及旧程序，再启动原服务。切勿用旧程序直接打开新版库。仅停用时对实际安装的 Media 单元执行 `systemctl disable --now`，保留数据，不操作原网关、Docker 或其他站点。
