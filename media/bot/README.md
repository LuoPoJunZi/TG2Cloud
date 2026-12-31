# 第四阶段 · Telegram 视频入库

这是独立运行的 Media 测试入口，复用仓库里的 Telegram Bot 和监听代码。现有 CloudDrive2、OpenList 保持原样。请新建专用 Bot，勿复用正在运行的 Bot Token、数据库或 Session。仅管理员私聊和该管理员授权的来源可以入库。[独立部署及 HTTPS 账号](../deploy/README.md)中的网站成员不获得 Bot 权限。

## Linux 本机准备

1. 按[媒体库说明](../backend/README.md)编译 `media`，放入独立的私有目录。升级前停服务，完整备份旧库。两个进程用同一普通用户、本地文件系统和根目录。仅限可信主机，禁止共享写权限、反代内部接口或公开 HTTP 端口。
2. 在仓库根目录用独立 Python 3.12 虚拟环境安装 `python -m pip install --require-hashes -r requirements/bot.lock.txt`。准备 FFmpeg 和 FFprobe。
3. 在两个终端分别用本机凭据管理工具注入环境变量。两端都需要 `TG2CLOUD_MEDIA_ROOT`（例为下方目录）和 `TG2CLOUD_MEDIA_HANDOFF_KEY`（相同的随机密钥，建议 32 随机字节的十六进制编码）。仅服务端需要 `TG2CLOUD_MEDIA_PASSWORD`（独立的网页登录密码，至少 16 字节）。仅 Bot 需要以下四项。

| 变量 | 内容 |
| --- | --- |
| TG2CLOUD_MEDIA_API_ID | Telegram 应用 API ID |
| TG2CLOUD_MEDIA_API_HASH | 对应 API Hash |
| TG2CLOUD_MEDIA_BOT_TOKEN | Media 专属 Bot Token |
| TG2CLOUD_MEDIA_ADMIN_ID | 管理员个人 Telegram 数字 ID |

不要把密钥放进命令参数或仓库。两端在仓库根目录执行下列环境设置。

```bash
export TG2CLOUD_MEDIA_ROOT="$HOME/tg2cloud-media-test"
export PYTHONPATH="$PWD/src"
umask 077
```

## 启动与验收

先在 Bot 终端执行 `python -B -m media.bot init` 创建目录。需要频道或群组监听时，再运行 `python -B -m media.bot listener-login`，仅在 Linux 交互终端输入个人账号验证码。登录后监听仍停用。

在服务端终端启动媒体库。省略 `-bot-inbox` 时不启用交接接口。交接双方都要使用支持请求与回执签名的同一版程序。旧版 Bearer 协议不再接受，升级和回退须同时处理网站与 Bot。双方继续使用同一个专用交接密钥。详见[安全审核](../SECURITY.md)。

```bash
"$TG2CLOUD_MEDIA_ROOT/media" -data "$TG2CLOUD_MEDIA_ROOT" \
  -bot-inbox "$TG2CLOUD_MEDIA_ROOT/bot/downloads" serve
```

在 Bot 终端启动 `python -B -m media.bot run`。默认只连接本机 17880 端口。改端口时同时调整服务端的 `-port` 和 Bot 的 `TG2CLOUD_MEDIA_PORT`。

- 私聊发送自有 MP4 小视频，打开 `/status` → 最近任务。完成后在 `http://127.0.0.1:17880/` 用 admin 登录，按文件名搜索并播放。
- 在 `/status` → 监听管理启用账号，添加已加入的频道或群组。检查筛选规则、命名、确认模式后启用来源，用符合规则的新视频测试。小视频可能低于默认门槛。选择确认模式时先在待确认列表提交。按来源名称或分类目录搜索。
- 仅处理 MP4、M4V、MOV、MKV、WebM，仍须通过视频探测。建议监听只选视频。Bot 需要完整落盘，默认暂存 2048 MiB，磁盘保留 3072 MiB，可用 `TG2CLOUD_MEDIA_BUDGET_MIB` 和 `TG2CLOUD_MEDIA_RESERVE_MIB` 调整。超过暂存预算的单个文件要调大预算后重试。
- Bot 的目录用作检索信息。实际网盘和目标目录由[归档策略](../backend/README.md#多网盘与归档)决定。相同内容复用首个视频和归档任务，保留不同交接记录供检索。新库归档默认关闭，媒体库长期占用独立于 Bot 暂存额度。
- Bot 仅在本地媒体库核对 SHA-256 并提交回执后移除下载目录的文件名。硬链接使媒体库仍保有原件。禁止直接改写下载文件。若交接失败，先检查服务、目录、密钥和空间。网络错误可重试，冲突时保留现场核对。只有独立归档任务核验网盘后才按配置释放媒体库原件。

停用时先停止 Bot，再停止媒体库。保留整个数据根目录。仅关闭 Telegram 接入时去掉服务端的 `-bot-inbox` 重启即可。若需回退到旧程序，请恢复升级前完整快照，并单独保存此后新增的数据。

## 网站端监听管理

1. 先按上文完成配对，启动同一版本的网站和 Media Bot。首次登录个人 Telegram 账号仍在 Linux 终端完成。用网站管理员账号打开 **管理 → Telegram 监听**，编辑和只读成员没有该权限。
2. 点「启用监听账号」，等待 Bot 执行。若显示等待连接，稍后点「刷新状态」。输入已加入的频道或群组的用户名、聊天 ID 或链接，点「添加来源」。Bot 会核实访问权限，不会自动加入陌生来源。
3. 展开「来源设置」。默认只收至少 50 MiB 的视频，排除广告、内部群、搜索引擎。可单独保存文件大小下限、上限和排除词。大小按整数 MiB 填写，0 取消对应限制。排除词每行一个，清空后保存可取消排除。组合规则、命名和历史缺口仍在 Bot 的 `/status` 中管理。
4. **新来源默认暂停且需确认**。要自动入库，先勾选允许符合条件的新视频直接排队，点「开启自动入库」，等 Bot 回报后再启用来源。也可以保留确认模式，到 Bot 的待确认列表提交。更改模式不会替你提交旧计划。
5. 勾选启用确认，选择「从现在开始」跳过暂停期间的消息，或「接续上次进度」最多回看 6 小时。暂停来源或停用账号只阻止新的接收，已排队任务保留。
6. 在「最近入库」查看最近 8 条交接记录，点片名播放。多条消息可以指向同一个视频。网站分别统计成功交接次数和去重后的视频数，网盘上传结果到「归档任务」核对。

### 在网站处理待确认计划

在「Telegram 监听」展开 **待确认入库**。网站只显示配对 Bot 管理员的手动计划和当前监听账号的有效计划，每次显示最早 12 项。核对片名、来源和大小，勾选「确认本项」，再点「确认入库」或「忽略」。忽略不删除原件。查看其余计划可使用 Bot 的待确认列表。

确认监听计划时 Bot 会重新核对读取权限和附件。连接未就绪、限流或计划变化时请稍后刷新。确认成功只表示进入队列或命中去重。等待下载完成后，在「最近入库」核对视频和归档状态。

### 在 Bot 管理网站归档

管理员私聊发送 `/media`，选择 **最近入库**。Bot 从最近 20 条已完成的交接任务中选取最多 5 部不同视频，用原交接回执核对网站记录。按任务状态可暂停、恢复或重试归档。在原消息中点「刷新」查看结果。操作按钮 5 分钟有效，刷新后请使用最新按钮。执行中的归档、需核对的冲突和限流冷却不能强制重试。重复入库的同一视频共用归档状态。

配置 HTTPS 后还可打开网站、监听管理、归档任务和对应播放页。单条入库成功通知开启时，回执附带播放链接。没有 HTTPS 地址时不发送本机地址。网站仍要求登录，链接本身不授予权限。Bot 不提供删除视频或更换网盘目标的按钮。

面板使用签名的本机通信。Bot 空闲时约每 4 秒同步一次，不需要额外开放端口。每次只接收一项网页操作，等待确认时页面会自动刷新。状态过期、来源配置改变或账号切换时，请刷新后核对。未收到回执时不会自动重发指令。不要在网站填写验证码、密码或 Session。

统计方式参考 [91 的 Telegram 导入统计](https://github.com/nianzhibai/91/blob/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/catalog/telegram_stats.go)，任务归属与操作按钮参考 [91 的 Bot 命令](https://github.com/nianzhibai/91/blob/2aeceecb168892596025fbfe17f2dfb5de2bddb0/backend/internal/telegram/commands.go)，保留 [MIT 许可](../backend/internal/drivelogin/LICENSE)。监听仍使用 TG2Cloud 的来源校验、规则、去重和队列。

## 离线回归

在仓库根目录，指定编译出的测试程序，模拟 Telegram 收发，使用合成视频和临时库。

```bash
PYTHONPATH=src:tests:. MEDIA_TEST_BINARY="$TG2CLOUD_MEDIA_ROOT/media" \
  python -B -m unittest discover -s media/tests -v
```
