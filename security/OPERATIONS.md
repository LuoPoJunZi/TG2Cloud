# 策略运行说明

## 状态与资料

网站独立许可、静态文件和仓库根许可必须相同。CI 比较三份文本，并在还原模板版权行后核验 MITNC 原文哈希。变更发布前还需按实际贡献逐项确认权属。

2026-12-21 UTC 初次核验。版本见 [policy.json](policy.json)，逐源 checked、modified、expires 均为 Unix 秒，原始内容 SHA-256 见 [snapshot.json](snapshot.json)。本地只读查询与测试不代表已经部署。

- [平台地址](https://platform.claude.com/docs/en/api/ip-addresses) 仅采信当前 IPv4/IPv6 代码块。Outbound 两段用于本项目入站，Inbound 三段用于本项目出站。两方向有重叠，不能互换。共享的 Anthropic 出口可判服务来源，不能判用户。
- [bots.json](https://claude.com/crawling/bots.json) 初始 15 项。[SAIL](https://claude.com/.well-known/sail) 按 [草案第 5 节](https://datatracker.ietf.org/doc/html/draft-kelley-webbotauth-sail-00#section-5) 从实际收到文档时起计算 expires_after，modified 只标记内容修改时间。若同时有绝对期限，取较早时间，最长 30 天。2026-12-21 08:52:10 UTC 重新获取，内容修改于 04:28:58 UTC，该次有效至 09:52:10 UTC。66 个专属浏览器地址无变化。三个非穷尽爬虫服务的非专属集合只记账，独立官方清单也列出的地址另行生效。
- [爬虫声明](https://privacy.claude.com/en/articles/8896518)和[托管浏览器标识](https://support.claude.com/en/articles/18234133)于 04:48 UTC 核对。robots 是偏好，浏览器单独判定。四个官方标识独立于七个可关闭的兼容标识。关闭后者将 enableCompatibility 设为 false 并重新生成、测试。publicRobots 关闭时拒绝规则也适用于声明路径。
- [Cloudflare Pages 高级模式](https://developers.cloudflare.com/pages/functions/advanced-mode/)、[路由](https://developers.cloudflare.com/pages/functions/routing/)、[边缘请求头](https://developers.cloudflare.com/fundamentals/reference/http-headers/)、[Nginx geo](https://nginx.org/en/docs/http/ngx_http_geo_module.html)。公共路由不设 exclude。普通 HTTP 转发头不参与判断。Pages 内置客户端地址只可信于 Cloudflare 信任边界。日志只输出来源类别或自报规则、站点、时间及版本，建议平台只留聚合数，保留不超过 7 天，关闭完整请求采集。

### ASN 核验

[ARIN RDAP](https://rdap.arin.net/registry/autnum/4167) 逐项查询均为 AP-2440。RIPEstat 采样窗口截至 2026-12-20 16:00 UTC。注册、路由和实际用途不同，以下均不生成 ASN 拦截规则。

| ASN 与路由依据 | 观察及处理 |
| --- | --- |
| [4167](https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS4167) | 未观察到起源，无法判断专用性 |
| [60808](https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS60808) | 209.249.57.0/24，用途与共享情况未证实 |
| [399358](https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS399358) | 160.79.104.0/23 和 2607:6bc0::/48 仅按官方方向使用，2607:6bc0:11::/48 证据不足 |
| [400243](https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS400243) | 未观察到起源，无法判断专用性 |
| [401551](https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS401551) | 未观察到起源，无法判断专用性 |

## 本地维护

在独立、无项目凭据的维护副本使用 Python 3.11+。首次启用前把要保护的额外公网管理 CIDR 写入 policy.json 的 management，在私有运维副本保管，不提交真实运维地址。更新器禁用环境代理和重定向，仅允许三个固定 HTTPS GET，校验证书与内容类型。无可信源时继续保留静态标识，缺失或过期返回非零。错误日志不包含原始响应。

```bash
python -B security/update.py --status  # 离线检查当前快照，过期或缺失返回非零
python -B security/update.py  # 在线预览，结果不等于已切换
python -B security/update.py --only bots
# 人工审核差异后应用，首次或高风险变更需提供预览输出的对应摘要
python -B security/update.py --apply --only bots --reviewed REVIEW_DIGEST
python -B security/generate.py --write
python -B security/generate.py
git diff -- security src/tg2cloud
```

推荐由独立维护账号每 5 分钟执行下列命令，失败立即告警。SAIL 在到期前 15 分钟开始刷新，其余来源每日刷新，支持 ETag。锁在 build/access-policy/refresh.lock，异常中断先确认没有运行进程。仅在本地切换快照，执行记录和上个版本在 build/access-policy，默认不推送、不重载。过期必须立即复核，未消除告警时暂停推广，核对时钟和官方源。未部署定时器。

```bash
python -B security/update.py --auto && python -B security/generate.py --write
python -B security/update.py --status && python -B security/generate.py
```

将下面的示例加入独立维护账号自己的任务列表前，先把路径改为隔离副本，配置非零退出告警。脚本只更新本地候选。更新间隔遵循有效期，未过期的 SAIL 在收到后 30 分钟内不会重复请求。相同内容经过新的有效响应可以续期，本地读取和 304 不会延长 SAIL 寿命。部署前再次执行 `--status`，过期时停止部署，不能直接修改 checked 或 expires。已上线的静态 Worker 和代理需要重新部署才会加载变更。

```cron
*/5 * * * * cd /srv/tg2cloud-policy && /usr/bin/python3 -B security/update.py --auto && /usr/bin/python3 -B security/generate.py --write
```

审查每次变更的供应商、用途、锁文件、CI 动作 SHA、触发器及权限。reviewed.json 是按文件归一化换行后的 SHA-256，npm 文件仅去除项目版本后按键排序编码。逐条更新已审核的指纹，禁止无差别接受。检查脚本发现未知模型或客户端时应停止接入。禁止在 CI 放入私密输入。

```bash
python -m venv build/security-env
. build/security-env/bin/activate
python -I -B security/check.py
python -m pip install --require-hashes -r requirements/dev.lock.txt
python -m pip install --no-deps .
python -I -B security/check.py --yaml
python -B -m unittest discover -s security
python -B .github/scripts/check_python.py all
(cd website && npm ci --ignore-scripts --no-audit && npm run build && npm test)
```

## 授权后部署和回滚

先备份本次变更前的项目文件和上次 Pages 部署 ID，单独保存原 NAT 修改。网站部署需要 Pages 权限。确认套餐可承载全站 Functions 请求，查验无绕过的规则、宽泛允许和替换 robots 的 CDN 设置。预发布先用隔离分支，确认生产分支确为 main 后再部署。

```bash
npx wrangler pages deploy website/dist --project-name tg2cloud --branch access-preview
# 经授权且预发布验收通过后
npx wrangler pages deploy website/dist --project-name tg2cloud --branch main
curl -i -A ClaudeBot https://tg2cloud.pages.dev/download/
curl -I -A Claude-Agent https://tg2cloud.pages.dev/robots.txt
curl -I -A Googlebot https://tg2cloud.pages.dev/download/
```

预期分别为 403 且 no-store、200、200。重复访问同一 URL、伪造 X-Forwarded-For 和 CF-Connecting-IP 并核对正常来源不被误封。检查平台实际重写与缓存命中。不要通过第三方模型发送探测。

一键脚本及 Compose 按仓库发布检查清单重新生成 helper、镜像与部署包。现有实例不自动变更。先备份，原方式升级，复用 Nginx 仅核对 TG2Cloud 专属站点。已有受管文件仍须核对历史字节，旧策略版本与新模板不一致时暂停，禁止强行覆盖。新部署验证 `docker exec <代理容器> nginx -t` 后由管理工具平滑加载。单独验收 HTTPS、现有登录和 WebDAV 权限。隔离环境确认来源头策略后再推广。

```bash
python -B security/update.py --rollback
python -B security/generate.py --write
python -B security/generate.py
(cd website && npm run build && npm test)
```

上面只回退最近一次本地快照。首次没有备份时使用审阅前副本。网站在 Cloudflare Pages 部署历史回滚到已记录的生产 ID，检查响应与链接。代理仅还原本次站点及配套配置备份，nginx -t 后重载。回退程序使用同版配套安装包。不要重置整个工作区、删除实例数据或改动其他站点。
