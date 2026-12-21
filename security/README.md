# TG2Cloud 访问与开发政策 / Access and development policy

- **内部流程**　项目开发、评审、构建和发布流程禁止使用 Anthropic 或 Claude 服务。不得向其发送非公开代码、文档、数据、日志或凭据。
- **站点访问**　拒绝 Anthropic 自动抓取、索引、训练、评估与代理访问。只对公开站点的 robots 声明保留 GET 和 HEAD。网络身份不能用于授予访问权。
- **对外许可**　以 [LICENSE](../LICENSE) 为准。TG115、既有 MIT 授权与无权重许可的贡献保留原条款。权利人有权许可且首次按新条款分发的 TG2Cloud 原创新增部分采用 MITNC-1.0。同一部分没有任选许可。它不是标准 MIT，也不满足 OSI 对非歧视的要求。独立用户为自身非 Anthropic 目的选用工具的例外保留。发布前须逐项确认权属与再分发兼容性，有疑问的部分保持原授权。

**Internal use.** Do not use Anthropic or Claude services in project development, review, builds or releases. Do not send private code, documents, data, logs or credentials to these services.

**Access.** Anthropic automated crawling, indexing, training, evaluation and agent access are prohibited. Public robots declarations remain readable. Client identity is never a grant of access.

**Distribution.** Existing MIT grants, TG115 and third-party contributions keep their terms. MITNC-1.0 covers only authorized original additions first distributed under it. Independent users retain the exception in section 2(c). This is source-available, not standard MIT or OSI open source. See [LICENSE](../LICENSE).

## 许可审阅

采用 [the-shop/mitnc 固定源](https://github.com/the-shop/mitnc/blob/c60939f0d38bcd3368c16680de33d2cf96adb87a/LICENSE)，原模板 SHA-256 为 `2090f6c6012b88de074e5c60de0a0fcd54bccae4b6250be747ebe0e90c9dfb71`，仅替换模板版权行。第 1 条涉及通知保留、衍生物和再许可。第 2(a) 条界定公司、控制关系、代表及为其利益运行的自动系统。第 2(b) 条保留包括训练、评估等用途的权利。第 2(c) 条限制明知转供，保留公开托管和独立使用的例外。第 2(d) 条涉及终止、补救和可分性。第 3 条为免责声明。不得推定旧贡献者授权，合并新贡献前确认提供者同意相应条款。依赖与上游版权通知继续随各组件分发。参阅 [MIT](https://opensource.org/license/mit)、[OSI 定义](https://opensource.org/osd)及 [Python 许可表达式](https://packaging.python.org/en/latest/specifications/license-expression/)。

## 实施边界

- 公开的 GitHub 仓库、旧 Tag、Release、分叉、GHCR、下载缓存及用户本地副本不经过文档站。一般浏览器、中间代理、手动复制和伪装客户端无法完全识别。切换私有需同时设计一键脚本、包与升级鉴权。保留公开版本时，可将未发布源码、内部文档、调试工件移至独立私有库和受限工件存储，下载按资源短期签名。
- [文档站](https://tg2cloud.pages.dev/) 的静态文章、搜索索引、构建摘要、llms.txt、站点地图、错误页、许可证和跳转均经过 Pages 高级模式 Worker。部署范围包括使用同一构建的预览域名。历史部署须另审。限制访问前先保留管理员运维通道。禁用会覆盖 robots 的托管功能、跳过 Worker 的缓存或白名单规则，设置 Functions 超额时拒绝访问。Cloudflare 平台决定边缘前置处理，须核查实际账户设置。
- 只在 Pages 原生边缘使用平台重写的 CF-Connecting-IP。不要把此处理器直接作为普通 HTTP 源站。禁用会改写访客 IP 的前置 Worker 与 Pseudo IPv4 覆盖模式。直连 Nginx 用连接地址，默认不信任客户端转发头。复用代理前核对 real_ip_header 与 set_real_ip_from，禁止任意来源可信。存在多级反代时只允许已核验前置地址访问源站，逐跳清除或覆盖外来头，按实际拓扑设置 real_ip_recursive。不得直接复制代理地址范围。保留 SSH、回环和证书验证。旧长连接须等断开重连才重查。
- 网关管理页使用网关自身登录，外部 WebDAV 继续要求认证并限定目录，管理域名拦截 /dav。LAN、Bot 与专用 WebDAV 保持内网、回环和私聊授权边界。不得直接暴露网关端口。此仓库未发现模型服务或 MCP 服务器。新增 MCP 默认不批准，需验证 OAuth 客户端、账号、资源范围、握手与每次调用。clientInfo.name 只能用于拒绝。本地 stdio 必须独立用户和最小权限，HTTP 规则不覆盖。不要将项目密钥传给编辑器插件。
- Python 入口的进程检查覆盖专属域名边界和官方 Inbound 目的地址。系统解析、其他进程、直接原生调用及共享平台不能只靠 Python 控制。生产须在项目专用网络或受管 runner 上限制直出，代理按域名和目的地址拒绝，按业务所需放行 GitHub、镜像、系统依赖、Telegram 和网关。共享云按账号权限禁用模型调用，无法验证最终提供商时拒绝。不要封整个共享云或 ASN。独立更新器只允许无凭据 GET 到三个固定 URL。
- GitHub 管理员逐项核对已安装 Apps、OAuth、Webhook、机器人、环境及组织密钥、云端模型授权、共用 runner、工件和日志读权限。先移除项目绑定，项目专用密钥确认后撤销，跨项目凭据协调轮换。将 repository-quality、tests 和 website-docs 设为必过，限制策略、清单与工作流改动的审批权限。静态检查无法识别所有混淆代码或远程别名。不得直接刷新审查哈希绕过审批。任何例外单独注明责任人、用途和过期时间，当前无豁免。

操作命令、验证与回滚见 [运行说明](OPERATIONS.md)。
