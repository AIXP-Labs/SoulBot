# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability, please report it privately through GitHub Security Advisory:

**[Report a vulnerability](https://github.com/AIXP-Labs/SoulBot/security/advisories/new)**

Please do not disclose the issue publicly until a fix is available. Include a
minimal synthetic reproduction, affected versions and impact; do not attach live
credentials, private session contents or unsanitized logs. If the private form is
unavailable, request a private reporting route without publishing the evidence.
The link is a reporting route, not a promise of account access or a response SLA.

## Scope

This software is **experimental** and provided **as-is** for research and educational purposes. There is no guaranteed response time, no SLA, and no bug bounty. The authors will review reports on a best-effort basis.

For full terms, see [LICENSE](LICENSE) (Apache 2.0).

The basic template provides the Host scaffold and internal assets. Review the
license and distribution rights of each separately installed AIAP program or
AISP skill. See the component boundary in [INSTALL.md](INSTALL.md).

## Handling a Suspected Disclosure

1. Stop sharing the affected output and preserve only the minimum private
   evidence needed to investigate. Use synthetic canaries for a public report.
2. Revoke or rotate the credential at its issuer. Deleting a file, masking a
   response, changing Git history or quarantining a local copy does not revoke it.
3. Review the relevant tracked files, refs/reflogs and unreachable Git objects,
   artifacts, caches, logs, backups and provider sessions. Scope any cleanup
   explicitly; do not destroy unrelated evidence or claim remote copies vanished.
4. Record what was checked, changed and left unresolved. Local cleanup does not
   establish that the credential was unused or never published elsewhere.

## Supported Versions

Security fixes target the current `main` branch and latest published release
unless a release note explicitly says otherwise. Older releases do not receive
guaranteed backports. Confirm the installed version with
`python -c "import soulbot; print(soulbot.__version__)"` and review
[CHANGELOG.md](CHANGELOG.md) before reporting or deploying a fix.

## Before sharing a workspace or package

- Keep the Agent's private `.env`, login files and session data outside shared
  packages. Use empty values or placeholders in public templates, including
  `SOULBOT_API_KEY` and `TELEGRAM_BOT_TOKEN`. Inspect business data before
  sharing it. A directory named `data/` can contain legitimate resources.
- Local Store imports check the source and the staging copy for recognized
  credentials and package-specific private state. A match rejects the whole
  import. Prepare a clean copy with only reviewed files and keep the original
  private. Manual copies bypass this check. The Web acceptance workspace
  builder skips known private paths and checks the content it copies.
- In a source checkout, `python -B -m tools.check_release_privacy --tree HEAD`
  checks the committed tree. Review staged and working files separately. Check
  the actual wheel and source archive as described in the
  [contribution guide](CONTRIBUTING.md). These targeted checks cannot identify
  every private value. If a secret was shared, follow the disclosure steps above.

## Deployment Baseline

- Keep Web/API binding on loopback unless remote access is required.
- Remote `web` and `api-server` binding requires a `SOULBOT_API_KEY` of 32 to 4096 characters without whitespace or control characters. Browsers use HTTP Basic with username `soulbot`; API clients may use Bearer or `X-SoulBot-API-Key` authentication. HTTP request bodies are capped at 1 MiB.
- A loopback address restricts network reach, not which local processes can access a service. Use a separate key per environment, protect remote connections with TLS, and keep keys out of URLs, transcripts and screenshots. Ignore rules do not remove previously tracked files. If a secret was exposed, revoke or rotate it before sharing a redacted report.
- Remote authentication does not provide transport encryption. Terminate TLS
  at a reviewed reverse proxy or private network boundary; never send the API
  key over untrusted plaintext HTTP.
- The supported profile is local or trusted single-tenant. The service API
  key authenticates one trust domain; it is not per-object authorization for
  mutually untrusted tenants. Do not expose one instance as a shared
  multi-tenant service without an external identity and authorization layer.
- On a loopback listener, all HTTP methods check the Host name and port.
  Setting `SOULBOT_ALLOWED_HOSTS` replaces the defaults. List each required
  authority, including its port, such as `127.0.0.1:2026`. A bare name allows
  any port for that name. For a request with no port in Host, the scheme
  supplies 80 or 443. Configure the proxy's forwarded Host separately from
  the browser origins allowed to write.
- Keep `SOULBOT_CORS_ORIGINS` restricted to explicitly trusted origins. It also
  identifies trusted cross-origin writers; `*` does not disable unsafe-method
  Origin checks.
- Browser POST/PUT/PATCH/DELETE requests must come from the actual same-origin
  transport endpoint or an explicitly trusted origin. Host/authority alone is
  not a trust assertion. Null/opaque or conflicting origins are refused; a
  reverse-proxy UI domain must be configured explicitly. API credentials do not
  bypass these checks.
- Ordinary CLI/API clients without Origin/Fetch-Metadata still follow the API
  key contract. Browser cross-site/same-site Fetch-Metadata is not treated as a
  CLI exemption when Origin is missing. GET/HEAD/OPTIONS keep their existing
  authentication/CORS behavior. This Host HTTP boundary is neither an Engine
  business-confirmation gate nor multi-tenant authorization.
- Agent-controlled Markdown is DOMPurify-sanitized and responses carry CSP, `nosniff`, frame-denial, referrer, and browser permission headers. Do not remove these controls when embedding the UI.
- AIAP/AISP packages, Python tools, Store downloads, and plugins are executable trust boundaries. Review their source and origin before installation; process-level sandboxing is outside SoulBot's guarantees.
- GitHub Store installs pin one commit and verify each downloaded Git blob.
  Expanded Git LFS content must match its verified pointer's SHA-256 and size.
  These checks establish byte consistency, not publisher trust or code safety.
- Public callbacks receive capability-bounded `CallbackContext` views rather
  than the raw invocation services. This limits accidental API misuse; it
  cannot contain malicious Python running in the SoulBot process. Untrusted
  extensions still require a subprocess or container boundary.
- Telegram rejects requests by default when `TELEGRAM_ALLOWED_USER_IDS` is empty. An intentionally public bot can set `TELEGRAM_ALLOW_ALL_USERS=true`. A nonempty allowlist always takes precedence. `SOULBOT_TELEGRAM_SHARED_USER=true` maps Telegram to the Web identity and therefore requires exactly one allowlisted owner; never use it for a multi-user bot. Shared sessions remain Agent-scoped. Per-user transient routing state is LRU-bounded by `SOULBOT_TELEGRAM_MAX_TRACKED_USERS`; this is a memory bound, not an authorization control.
- For Web integration, an Agent's `.env` overrides shared values even when
  a field is empty. Check the effective allowlist for every Agent in a token
  group before enabling Telegram. Keep access, proxy and timeout settings
  consistent within the group.
- In the 1.0.1 source, a Telegram heartbeat goes only to a bridge that has the
  exact target Agent registered. The bridge sends it to its cached chats,
  which can include groups. Keep private data out of heartbeat content.
  Ordinary scheduled results use the originating user's cached chat.
- Dotenv files may contain provider, Telegram and server credentials. Repository
  ignore rules and explicit Hatch exclusions cover named dotenv variants and
  common private-key/authentication files. Exact `.env.example`, `.env.sample`
  and `.env.template` files are allowed only as public placeholder examples.
  Path rules alone cannot detect secret values, encrypt files or remove
  tracked files, Git objects, backups or old distributions.
- The Web env editor returns literal values only for recognized public settings.
  It uses placeholders for other assigned values and local records, including
  comments and unsupported field names. Keep these placeholders when saving.
  Edit local-only records in the Agent's `.env` directly and reload the editor
  if the file changes or the server restarts.
- API JSON responses use `Cache-Control: no-store`. The Web and API CLI modes
  suppress HTTP access logs that could include session identifiers or query strings.
- Schedule creation logs omit trigger bodies; SQLite integrity warnings use an
  opaque database reference and safe exception category. These local safeguards
  do not sanitize every tool result, third-party logger or historical log.
- SQLite databases, local span JSONL, execution caches, message/schedule
  payloads, and generated artifacts are not encrypted by SoulBot. Restrict
  filesystem access, define retention, and use encrypted storage where the data
  classification requires it. Message `list`/`get` includes stored AISOP and
  routing identity. Installations do not automatically apply operating-system
  ACLs, encrypt private files or configure issuer-side credential rotation.
  Operators must protect Agent directories, runtime data, credential stores,
  logs and backups, including files created by later atomic replacements.
- Event replay history is disabled by default, and dead-letter records omit event payloads by default. Enabling either retention option changes the privacy boundary.
- Live EventBus subscribers still receive tool arguments/results and other
  event payloads. Treat Plugins and subscribers as trusted in-process code;
  payload-retention defaults are not a subscriber redaction boundary.
- OTel uses opaque runtime references and strips free-form status/exception fields by default. `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`, `ACP_LOG_SENSITIVE_DATA=1`, and sensitive diagnostic formatters are controlled debugging facilities; do not enable them in exported telemetry or shared logs.
- Local OTel JSONL retention is disabled by default. Enabling
  `SOULBOT_OTEL_RETENTION_ENABLED` rotates, compresses, and eventually deletes
  local telemetry under the configured age and byte limits. Use one file per
  process or an OTel Collector; automatic retention is not a multiprocess file
  lock and does not encrypt retained data.
- ACP pool diagnostics contain opaque configuration and authentication-source
  references only. Immutable snapshots retain launch values in process so old
  Agents do not drift with later environment changes; never serialize private
  snapshot internals or log the resulting subprocess configuration.
- In the 1.0.1 source, SoulBot defaults `ACP_AUTO_APPROVE` to `false` when the
  effective value is absent or empty. Explicit values keep their configuration
  precedence and SoulACP interprets them. Set `ACP_AUTO_APPROVE=false` explicitly
  when using the published 1.0.0 package.
- The 1.0.1 source removes `SOULBOT_API_KEY` and `TELEGRAM_BOT_TOKEN` from SoulBot-managed
  ACP subprocess environments, including inherited or explicitly supplied values.
  Provider credentials follow their existing configuration and storage policy.
- Model prompts, provider CLI sessions, MCP servers, and tool outputs may leave
  the SoulBot process under the selected provider's policy. Minimize submitted
  data and review provider retention, approval, sandbox, and network settings.
- Dependency scans report known advisories in the resolved environment; they
  do not prove that a package, model-generated action, or external MCP server is
  safe. Keep locks and constraints aligned with qualified matrices. Explicit
  min-only requirements include `soulacp>=0.2.7`, `soulrun>=1.0.4` and
  `certifi>=2026.10.18`; certifi avoids a calendar-year ceiling so later CA
  trust-store updates remain eligible. These are not exemptions from
  compatibility testing.
- Activity metadata omits raw payloads, but ordinary ACP text and independent
  verified Host publications are not a universal privacy-redaction boundary.
  Review retained text before exporting it.
- Unsafe synchronous tools may outlive a wait timeout and block the invocation;
  timeout is not thread termination or rollback. See
  [tool timeout behavior](docs/guide/01-function-call-guide.md#超时行为).

---

# 安全政策

## 报告漏洞

如发现安全漏洞，请通过 GitHub Security Advisory 私下报告：

**[报告漏洞](https://github.com/AIXP-Labs/SoulBot/security/advisories/new)**

在修复发布之前请勿公开披露问题。报告应包含最小合成复现、受影响版本及影响范围，
不得附真实凭据、私有会话正文或未脱敏日志。私密表单不可用时，只请求维护者提供私密
报告渠道，不公开证据。该链接是报告入口，不承诺账号可用性或响应时限。

## 范围

本软件为**实验性**软件，按"现状"提供，仅供研究和教育用途。无响应时限承诺、无 SLA、无 Bug Bounty。作者将尽力审阅报告。

完整条款见 [LICENSE](LICENSE)（Apache 2.0）。

basic 模板提供 Host 骨架与内部资产。分别安装 AIAP 程序或 AISP 技能时，应逐项核对其许可和分发权利。组件边界见 [INSTALL.md](INSTALL.md)。

## 疑似泄露的处置

1. 停止共享受影响输出，只私下保留调查所需的最少证据；公开报告使用合成 canary。
2. 到凭据发行方撤销或轮换。删除文件、掩码响应、改写 Git 历史或隔离本机副本都不等于撤销。
3. 核查相关受跟踪文件、refs/reflog、不可达 Git 对象、制品、缓存、日志、备份及 provider
   会话。清理必须明确范围，不破坏无关证据，也不声称远程副本已消失。
4. 记录已检查、已变更及尚未解决的事项；本机清理不能证明凭据未被使用或从未外泄。

## 支持版本

除非发布说明另有声明，安全修复面向当前 `main` 分支和最新正式版本；旧版本不保证
回补。报告或部署修复前，使用
`python -c "import soulbot; print(soulbot.__version__)"` 确认安装版本，并检查
[CHANGELOG.md](CHANGELOG.md)。

## 共享工作区或软件包前

- Agent 私有的 `.env`、登录文件和会话数据应保留在共享包外。公开模板中的
  `SOULBOT_API_KEY`、`TELEGRAM_BOT_TOKEN` 等字段只用空值或占位符。
  `data/` 目录可以包含合法业务资源，共享前须核对实际内容。
- 本地 Store 会同时检查源目录和暂存副本，发现可识别的凭据或特定包的私有状态时
  拒绝整包导入。请保留私有原件，另建仅含已审文件的干净副本。手动复制不会触发此检查。
  网页验收工作区生成工具会跳过已知私有路径，并检查要复制的文件内容。
- 在源码仓运行 `python -B -m tools.check_release_privacy --tree HEAD` 只检查已提交的树。
  暂存区和工作树须另行检查。实际 wheel 和源码包的检查方法见[贡献指南](CONTRIBUTING_CN.md)。
  这些定向检查无法识别所有私有值。已披露的凭据须按上文步骤处置。

## 部署基线

- 除非确需远程访问，否则 Web/API 仅绑定本机回环地址。
- 远程启动 `web` 或 `api-server` 必须设置 32 至 4096 个字符且不含空白或控制字符的 `SOULBOT_API_KEY`。浏览器使用 HTTP Basic，用户名为 `soulbot`；API 客户端可使用 Bearer 或 `X-SoulBot-API-Key`。HTTP 请求体上限为 1 MiB。
- 回环地址限制网络可达范围，不能区分本机进程。不同环境使用独立密钥，远程连接使用 TLS，不要在 URL、会话记录或截图中传递密钥。忽略规则不能移除已跟踪文件。密钥泄露时先撤销或轮换，再分享脱敏报告。
- 远程认证不提供传输加密。必须在经过审查的反向代理或私有网络边界终止 TLS；
  不得通过不可信的明文 HTTP 发送 API Key。
- 当前支持本地或可信单租户部署。服务 API Key 只认证一个信任域，不提供面向互不信任
  租户的对象级授权；没有外部身份与授权层时，不得把同一实例作为共享多租户服务暴露。
- 回环监听时，所有 HTTP 方法都校验 Host 中的主机名和端口。显式设置
  `SOULBOT_ALLOWED_HOSTS` 会替换默认列表。逐个列出需要的主机和端口，例如
  `127.0.0.1:2026`。配置仅写主机名会允许它的任意端口。请求 Host 省略端口时，
  按协议推断为 80 或 443。反向代理转发的 Host 和允许写入的浏览器来源要分别配置。
- `SOULBOT_CORS_ORIGINS` 只应包含明确可信的来源。它也列出允许跨源写入的 UI；
  `*` 仅保留 CORS 读策略，不关闭 unsafe-method 的 Origin 检查。
- 浏览器的 POST/PUT/PATCH/DELETE 等写请求必须来自同源传输端点，或上述明确来源。
  同源依据实际 ASGI server/bind 地址、端口、scheme 与请求 authority 核对，不能仅凭 Host
  自报信任；opaque/null Origin 和冲突 Origin 拒绝。反向代理后的域名 UI 应明确列入可信
  来源。有效 API Key/缓存 Basic 凭据不覆盖不可信 Origin 拒绝。
- 普通无 Origin/Fetch-Metadata 的 CLI/API 客户端仍遵守原 API Key 合同；浏览器缺少 Origin
  时不把 cross-site/same-site Fetch-Metadata 当 CLI 放行。GET/HEAD/OPTIONS 保持原 CORS
  与认证行为。此保护是 HTTP 宿主边界，不是 SoulRun 的业务确认门，也不构成多租户授权。
- Agent 控制的 Markdown 经 DOMPurify 清洗，响应带 CSP、`nosniff`、禁止嵌入、referrer 与浏览器权限头；嵌入 UI 时不得移除这些控制。
- AIAP/AISP 包、Python 工具、Store 下载与 Plugin 都是可执行代码信任边界。安装前必须审查来源和源码；进程级沙箱不在 SoulBot 的保证范围内。
- GitHub Store 安装固定到同一提交，并核验每份下载文件的 Git blob 摘要。
  展开的 Git LFS 内容还必须匹配已核验指针的 SHA-256 和大小。
  这些检查证明字节一致性，不证明发布者可信或代码安全。
- 公共 callback 接收能力受限的 `CallbackContext`，而不是原始 invocation service。这能减少扩展 API 的误用，但不能约束在 SoulBot 进程内运行的恶意 Python；不可信扩展仍需子进程或容器边界。
- Telegram 在 `TELEGRAM_ALLOWED_USER_IDS` 为空时默认拒绝请求。确需公开 Bot 时可显式设置 `TELEGRAM_ALLOW_ALL_USERS=true`。非空允许名单始终优先。`SOULBOT_TELEGRAM_SHARED_USER=true` 会把 Telegram 映射到 Web 用户身份，因此必须恰好只有一个白名单 owner，绝不能用于多用户 Bot；共享 Session 仍按 Agent 分类。每用户临时路由状态由 `SOULBOT_TELEGRAM_MAX_TRACKED_USERS` 设置 LRU 上限；它只是内存边界，不是授权机制。
- Web 集成时，Agent 自己的 `.env` 即使将字段留空，也会覆盖对应的共享设置。
  启用 Telegram 前逐个核对同一令牌组内各 Agent 的实际允许名单，保持组内访问策略、
  代理和超时设置一致。
- 1.0.1 源码只通过已注册精确目标 Agent 的 Telegram 桥投递心跳。该桥会发往自己的
  缓存聊天，其中可能包含群组。心跳内容应避免包含私密数据。普通定时任务结果发往
  发起用户的缓存聊天。
- Dotenv 文件可能包含模型提供商、Telegram 与服务端凭据。Git 忽略规则和显式 Hatch
  排除覆盖命名 dotenv 变体及常见私钥/认证文件；精确的 `.env.example`、`.env.sample`、
  `.env.template` 只用于公开占位示例。仅靠路径规则无法识别敏感值、加密文件或移除已跟踪
  文件、Git 对象、备份或旧分发包。
- 网页 env 编辑器仅返回已识别的公开配置字面值。其余赋值和本地记录以占位符表示，
  包括注释和不受支持的字段名。保存时保留占位符。本地记录需直接编辑 Agent 的
  `.env`。文件变化或服务重启后重新加载编辑器。
- API 的 JSON 响应使用 `Cache-Control: no-store`。Web 和 API CLI 关闭可能记录
  会话标识或查询字符串的 HTTP 访问日志。
- Schedule 创建日志不记录 trigger 正文；SQLite integrity 警告仅用不透明数据库引用及
  安全异常类别。这些局部防护不等于清洗所有工具结果、第三方日志或历史日志。
- SQLite 数据库、本地 span JSONL、执行缓存、Message/Schedule payload 与生成制品
  不由 SoulBot 加密。应限制文件系统权限、定义保留期，并在数据分级要求时使用加密存储。
  Message `list`/`get` 会返回已存 AISOP 与路由身份。安装不会自动设置操作系统 ACL、
  加密私密文件或在发行方轮换凭据；运维者须保护 Agent 目录、运行数据、认证库、日志和
  备份，包括后续原子替换新建文件的权限边界。
- Event replay history 默认关闭，dead-letter 默认不保留事件 payload；启用任一保留选项都会改变隐私边界。
- live EventBus subscriber 仍会收到工具参数/结果和其他事件 payload。Plugin 与
  subscriber 是受信任的进程内代码；默认不持久化 payload 不等于对 subscriber 脱敏。
- OTel 默认使用不透明运行时引用，并剥离自由文本状态/异常字段。`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`、`ACP_LOG_SENSITIVE_DATA=1` 与敏感诊断格式化器仅用于受控调试，不得进入共享日志或外发遥测。
- 本地 OTel JSONL 自动保留默认关闭。启用 `SOULBOT_OTEL_RETENTION_ENABLED` 后会按配置的时间与字节上限轮换、压缩并最终删除本地遥测。多进程应每进程使用独立文件或 OTel Collector；自动保留不是跨进程文件锁，也不提供加密。
- ACP 池诊断只包含不透明配置引用与认证来源。不可变快照会在进程内保留启动值，避免旧 Agent 随后续环境变化漂移；不得序列化其私有字段，也不得记录生成的子进程配置。
- 1.0.1 源码中，生效的 `ACP_AUTO_APPROVE` 缺失或为空时，SoulBot 默认使用
  `false`。显式值按原配置优先级由 SoulACP 解析。使用已发布的 1.0.0 时，请显式
  设置 `ACP_AUTO_APPROVE=false`。
- 1.0.1 源码会从 SoulBot 管理的 ACP 子进程环境中移除 `SOULBOT_API_KEY` 和
  `TELEGRAM_BOT_TOKEN`，覆盖继承和显式传入两种情况。提供商凭据遵循原配置和
  存储规则。
- 模型 prompt、provider CLI Session、MCP server 与工具输出可能按所选 provider
  政策离开 SoulBot 进程。应最小化提交数据，并审查 provider 的保留、审批、sandbox
  与网络设置。
- 依赖扫描只报告已解析环境中的已知公告，不能证明包、模型生成操作或外部 MCP server
  安全。锁与约束须匹配合格矩阵；明确仅下限的要求包括 `soulacp>=0.2.7`、`soulrun>=1.0.4`
  和 `certifi>=2026.10.18`。certifi 不设日历年份上界，以允许后续 CA 信任库更新；这些要求并非免于兼容性验收。
- activity 元数据不含原始负载，不代表普通 ACP 正文或独立 Host 核验投影经过全面隐私清洗，导出前仍须审阅。
- 非并发安全同步工具可能在等待超时后继续运行并阻断 invocation；超时不等于线程终止或回滚。见[工具超时边界](docs/guide/01-function-call-guide.md#超时行为)。

---

Align Axiom 0: Human Sovereignty and Wellbeing. www.soulbot.dev
