# TG2Cloud Media 安全审核

本次本地审核覆盖独立网站、Bot 交接、存储与归档、部署工具和构建输入。测试使用合成视频、临时数据库和本机模拟服务，无真实网盘、Telegram 或生产 VPS 数据。

## 2026-12-30 本地复核

| 优先级 | 复现条件与影响 | 修复与回归 |
| --- | --- | --- |
| P1 | [挂载索引](backend/internal/library/scan.go)接收重复视频标识后仍会发布不完整结果。合成库中 99 条可见记录只剩 1 条，未删除远端视频。 | 拒绝重复索引标识，保留上次完整快照。索引写入与预览清理共用事务。见 `TestScanDelta`。 |
| P2 | [Bot 面板](backend/internal/library/telegram.go)收到签名有效但时间更早的轮询时，旧状态会覆盖新状态，还可能取走待发指令。 | 在同一把锁内检查时间顺序，再处理状态与指令。同秒轮询仍允许，重复请求仍按随机标识拒绝。见 `TestBotPanelExchange`。 |
| P2 | [WebDAV 续播](backend/internal/library/playback.go)在响应中断后，可能拼接未返回 ETag 的后半段，无法核对版本。 | 要求补读时返回相同的强 ETag。缺失或改变即停止拼接，不改变 115 直连路径。见 `TestPlaybackResume`。 |
| P3 | 未变化的挂载目录每次重扫都会在单连接上重写全部索引。 | 比较元数据后只写入变化部分，不读取封面。见 `BenchmarkUnchangedScan` 和 `TestScanDelta`。 |

本轮仅离线校验模块和已审核输入，未查询新的漏洞公告。部署检查提示 SAIL 快照过期，开放公网前须另行复核。

## 播放线路

115 开放平台和符合条件的扫码视频会向已授权浏览器返回临时直链。扫码方式仅允许经账号目录、文件 ID、名称、大小及下载域名校验的 HTTPS 免 Cookie 115cdn.net 子域名地址直连。需要附加凭据的请求继续由服务端处理。直链可能在用户退出后短期有效，不记录、转发或公开分享链接。播放器不接受用户提供的上游地址。手动中转仍受同一套访问和来源检查约束。

## 挂载视频预览

后台任务用[临时读取器](backend/internal/library/art_reader.go)向 FFprobe 和 FFmpeg 提供单个视频。它仅监听 IPv4 回环地址的随机端口，路径随机，任务结束即关闭。网盘凭据和直链不传给外部命令。能读取同机进程命令行的用户可能在任务期间获取该临时路径，请勿公开转发回环端口或与不受信任的租户共享进程空间。

自动预览仅适用于允许全部网站成员观看的挂载目录。关闭预览、停止挂载或完整扫描发现原件缺失后清理对应缓存，不撤回已发送给浏览器的内容。预览的数据库副本和备份也应按原片敏感度保护。详见[额度与缓存](backend/README.md#挂载视频的自动预览)。

## 需要优先处理的风险

| 等级 | 触发条件与影响 | 已实施的修复与回归 |
| --- | --- | --- |
| 高 | [本机交接](bot/bridge.py)原来会向占用端口的进程发送共享密钥。模拟接收方仅回显请求中的三个字段，Bot 即删除了暂存文件。 | [服务端](backend/internal/library/handoff.go)与 Bot 使用同一交接密钥分别认证请求和成功响应。签名绑定方向、随机数、路径和原始消息，密钥不随请求发送。未签名响应不再触发清理。见 `test_unsigned_echo_cannot_authorize_cleanup`。 |
| 高 | [媒体发布](backend/internal/library/library.go)在视频探测及生成封面后未复核新链接。模拟交接摘要与实际内容不同仍写入回执。[归档](backend/internal/library/worker.go)先核验再重新打开上传文件，也存在文件替换窗口。 | 提交前重新核对内容与文件身份，上传使用已核验的同一文件句柄。见 `TestReceiptAfterChangedStage` 和归档失败保留测试。仍须使用可信、独占的数据目录，不支持其他程序原地改写硬链接。 |
| 高 | [数据库打开](backend/internal/library/library.go)在主库缺失但存在 WAL 时仍会创建空库，可能破坏恢复现场。 | 媒体数据库及服务锁打开前核验主文件与旁文件。旁文件异常时停止，保留原件。备份入口也核对数据库和 Session 的旁文件。见 `TestOrphanedDatabaseSidecar`、`test_config_and_snapshot_protection`。 |

## 其他已修复问题

- **Telegram 监听管理**　配对后，网站管理员可以控制已登录的个人监听账号和来源。普通成员和编辑不能操作。Bot 主动经本机签名接口同步，公网拒绝内部路径。网页操作只在内存中等待一次投递，Bot 按账号、来源修订和已加入权限检查。保护网站管理员密码、交接密钥与数据目录。管理员页面含来源名称、排除词和入库片名，不要公开页面截图。播放链接需登录，登录后只允许跳转至本站指定的播放页或监听页。

- **远端读写**　[115 API](backend/internal/p115/drive.go) 原先可能将超长响应截断后当作空目录。现在超过 2 MiB 直接拒绝。[WebDAV 播放](backend/internal/library/remote.go) 原先只核对总长度，实测会接受偏移不符的 206。现在校验单段起止位置、长度和总大小，并限制回传字节数。见 `TestResponseLimit`、`TestTargetBindingAndPlayback`。
- **网络策略**　[Media 出站](backend/internal/library/egress.go) 同时检查域名边界、Unicode 句点、映射地址和拨号器实际选择的 IP。直接连接归档目标，不继承环境代理。HTTPS 入口拒绝异常宽泛和映射形式的网段。策略一致性由 `TestPolicyDestinations` 等测试检查。
- **部署**　[安装与备份](deploy/lifecycle.py) 拒绝异常安装记录和非 root 独占的受管凭据文件。配置 chmod 600，所有者 root。Docker 构建只接收生成的 image 目录，配合 [.dockerignore](deploy/.dockerignore) 与显式 COPY 限定输入。容器按非 root 身份运行，默认只读根目录，未挂载 Docker 套接字。host 网络不隔离宿主回环服务，须限制主机登录权限。
- **仓库检查**　[检查脚本](../security/check.py) 增加 Go 源文件策略检查及 Media 锁文件、安装和 Compose 生成程序指纹。防御性规则只豁免精确匹配的声明。静态规则不能替代一切动态路由审查。

## 供应链核验

- 第十二阶段适配 [91 上传逻辑](https://github.com/nianzhibai/91/blob/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/drives/p115/upload.go) 和 [分片规划](https://github.com/nianzhibai/91/blob/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/drives/p115/multipart.go)，复用同一提交的 MIT 许可。引入 115driver v1.3.5 的协议编解码包，保留本项目 HTTP 传输与 OSS 客户端。新增间接依赖 aead/ecdh v0.2.0、crypt2go v1.1.0、lz4/v4 v4.1.17、x/crypto v0.58.0。二进制发布时须包含相关版权及许可。
- 上传核对账号与目标，临时 OSS 凭据仅用于对象传输。115 网页上传的提取码可能在提交时变化。仅在最终回执包含有效文件 ID，且目录、文件名、大小及 SHA-1 都匹配时接受变化。仍需复查远端并完整回读后才能释放本地副本。
- 远端回读及播放只使用 HTTPS 和受限下载域名，禁用自动重定向，不向播放器或下载域名转发账号登录 Cookie。115 网页模式对 `115cdn.net` 的子域名不发送任何 Cookie。回读断点续传要求同一文件、精确的 206 响应和全文件哈希一致。隔离诊断构建曾通过真实网盘验证，正式源码构建需另行复验。
- 第十二阶段 Linux AMD64、ARM64 二进制扫描未报告受影响的调用或导入包。模块级提示 GO-2026-5932 涉及未导入的 OpenPGP，构建清单中的外部 x/crypto 包为 curve25519。

- 第十一阶段基于 [91 扫码适配器](https://github.com/nianzhibai/91/blob/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/drives/p115/qr.go) 和该提交内的 [115driver v1.3.5](https://github.com/nianzhibai/91/tree/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/vendor/github.com/SheltonZhu/115driver/pkg/driver) 适配网页登录和目录操作。沿用 Media HTTP 客户端，不引入完整 SDK 或 HTTP 备用接口。分发时保留 [91 许可](backend/internal/drivelogin/LICENSE) 和 [115driver 许可与声明](backend/internal/p115/LICENSE.115driver)。
- 网页登录仅向管理员开放。网页登录会话可具有超出所选目录的权限，目录绑定仅限定 Media 的目标。登录确认后核对网盘账号，Cookie 仅在服务器端加密保存，不通过管理表单返回。浏览目录、归档或取播放地址时如确认登录失效，需用原账号重新扫码。开放平台授权与网页会话各自独立。回退前先停服并备份完整数据目录，旧版不支持网页目标。

- [Go 模块](backend/go.mod) 与 [校验和](backend/go.sum) 保留 OSS SDK 和 SQLite 原版本。第十阶段新增 MIT 许可的 [go-qrcode](https://github.com/skip2/go-qrcode/tree/da1b6568686e)，固定到 91 使用的版本，二维码在进程内生成。复用 [91 的扫码会话管理及测试](https://github.com/nianzhibai/91/tree/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/drivelogin)，[保留上游 MIT 许可](backend/internal/drivelogin/LICENSE)。发布时须携带相应许可与版权声明。
- 115 开放平台按 [官方文档](https://open.115.com/doc/) 使用 PKCE 设备码。授权保存在服务端，密钥与数据库同机，无法抵御获得整个数据目录的攻击者。续期在账号级加锁，并通过数据库预约和条件更新避免重复轮换。若换发后、持久化前异常断电，可能需要再次扫码。
- 使用 Go 1.27.5 和 [govulncheck](https://go.dev/security/vuln/) v1.11.0 验证 Linux AMD64、ARM64 源码和程序，未报告已知漏洞。扫描器报告漏洞库更新时间为 2026-12-16 21:59 UTC。结论仅覆盖该数据库和本次构建。
- [Dockerfile](deploy/Dockerfile) 的固定摘要已与 Docker 官方 Python 清单比对，包含 3.12.16-slim-trixie 两种 Linux 架构。Bot 复用原有哈希锁。Compose v2.39.4 解析及 Moby 文件过滤夹具通过。未构建实际镜像，尚需针对最终 Debian 软件包、FFmpeg、Python 环境和运行容器做实机复核。
- [安全快照](../security/snapshot.json) 通过官方源复核，三个来源的拒绝清单、方向和共享属性不变。有效期以 `python -B security/update.py --status` 为准。部署后副本不会自动跟随源码更新，须按[运行说明](../security/OPERATIONS.md)维护。

## 上线前

同时更新 Media 服务与专用 Bot，不能混用旧的 Bearer 交接协议。切换时先停 Bot，再停网站。保留配置和完整数据备份，先启网站再启 Bot。用新视频检查入库、重复提交、播放和保留副本，核验真实网盘后再启用远端核验后的自动释放。回退也须同时回退两端。仅网站成员没有 Telegram 管理权限，所有已启用成员可访问全库。停用账号不会收回已交付的数据或未过期的网盘直链。
