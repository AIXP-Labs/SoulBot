# 03 - Claude 与 Codex ACP 原生 Host 工具桥

## 问题

先确认 Host 实际为本轮注册了哪些工具。两种调用都使用带认证的回环 MCP，授权和交付方式各有区别。

| 本轮工具 | 执行与结果 | 核验重点 |
|---|---|---|
| Claude 或 Codex AISP Host 的 Python 工具 | `LlmAgent` 执行，模型在原注册项领取缓存结果 | `FunctionCall`、Host 授权、函数实际执行次数和 `FunctionResponse` |
| [Codex 受限 SoulRun 调用](#codex-soulrun-command) | `soulrun_command` 在本次 MCP 调用中直接返回结果 | 单次权限决定、当前运行与节点、实际命令结果和引擎状态 |

ACP `session/prompt` 只发送普通内容，不能把 OpenAI 风格的 Python Function Schema
直接变成 Claude Code 的受信任工具。旧实现把 Schema 和自定义 `function_call` JSON
格式写进用户 prompt。Claude Code 会把这种“外部文本声称自己拥有工具”的内容识别为
潜在 prompt injection；模型可能直接拒绝，而旧 live 测试又允许“有最终文本”通过，
因此形成假阳性。

## Claude 运行时契约

`claude-acp/*` 且 Agent 声明工具时，执行路径如下：

1. `ACPLlm` 把 Function Schema 转换为 MCP Tool Schema。
2. SoulBot 启动仅绑定 `127.0.0.1` 的 Streamable HTTP MCP 服务。
3. 每个 ACP 物理客户端获得独立随机 bearer token；无 token 或失效 token 返回 401。
4. Agent 与工具 Schema 的稳定指纹成为 ACP 池隔离维度。动态 system instruction 是
   每轮 Session 元数据，不进入 pool key，避免每个策略文本创建一个新池和 keepalive 任务。
5. Claude 通过 Client MCP 调用工具；MCP 首次调用只捕获名称和参数。
6. `ACPLlm` 把捕获内容转换成正常 `FunctionCall`，交回 `LlmAgent`。
7. `LlmAgent` 按既有规则执行 Python 工具并生成 `FunctionResponse`。
8. 完成结果缓存到对应 MCP 注册项；Claude 再调用同一 MCP 工具领取结果并生成最终回答。
   每个有 id 的 `tools/call` JSON-RPC body 经严格解析后生成 24 个十六进制字符的请求摘要。
   同一请求命中本轮缓存时复用先前响应。同名同参有多份待领取结果时按先进先出顺序领取，
   全部领取后再次匹配可重放最近一次结果。
9. FunctionCall ID 绑定原 ACP Session，结果轮精确回访，不放宽跨 Session 复用。

普通文本 instruction 通过 ACP `session/new|load|resume` 的受信任
`_meta.systemPrompt` 传递；没有工具的 Claude Agent 也使用这条路径，但不启动MCP注册。
显式 `prompt_format="aisp_host"` 则将稳定Host规则投影到可信metadata，当前时间、
SoulRun原始opening/blocks和typed用户内容进入引用该策略的单个AISP current-turn query。
SDK块可能包含用户输入，因此不把这些原始块提升为可信system策略。

这区分了Prompt资产格式与原生消息权限：AISP JSON中的`role`仍是程序数据，
不会自动变成两个ACP原生消息，也不是R3或模型必定遵守策略的认证。

system instruction 通过 task-local `ContextVar` 绑定到当前异步请求，不能被同一池上的
并发 Agent 覆盖。Claude Agent ACP 虽接受在 `session/resume` 中再次发送
`_meta.systemPrompt`，但不会把变化后的 append 策略应用到既有 conversation。SoulBot
因此记录不可逆策略引用：普通轮检测到变化时清除旧 provider Session 映射、退役该次
acquire 的旧连接并创建新 Session，物理池本身保持一个。普通文本路径仍发送最新
真实用户消息。Claude 的新 `aisp_host` Session 在当前请求没有待领取的缓存工具结果、
且历史能纳入最终预算时，可通过 AISP 附带有明确角色的有界文本历史。历史从当前
会话请求提取，保持与当前用户轮分开。

工具调用与结果领取构成同一协议亲和单元，不是可回滚的数据库或跨故障业务事务。
若动态 instruction 恰好在两者之间变化，
结果轮仍保留原 FunctionCall 所属 Session 和原策略，先完成缓存结果领取；
下一普通用户轮再执行策略轮换。标准 CLI/Web/Telegram 入口会注入
`ProviderSessionStore`以保持跨轮provider记忆。直接库调用未配置该存储时仍遵守最新
用户轮的文本/AISP投影，可能失去跨轮记忆，但不会发送伪造角色历史。

流式请求继续使用 ACP `query_stream()`。在 Claude 尚未选择工具时，文本 chunk 正常作为
partial Event 输出；一旦 MCP 已捕获工具调用，只抑制该轮后续的桥接确认文本，结构化
FunctionCall 不受影响。工具结果轮仍正常流式生成最终答案。

在这条 Python 工具路径上，MCP 负责可信声明、调用捕获和结果领取。参数校验、
`before_tool_callback`、`after_tool_callback`、timeout、并行屏障、State 事务、Artifact、
Event 持久化和 OTel 工具审计仍由 `LlmAgent` 唯一负责。

## Codex AISP Host 工具路径

`codex-acp/*` 在 `prompt_format="aisp_host"` 且本轮已有工具声明时启用 Python 工具桥。
工具经带认证的回环 MCP 声明，捕获后由 `LlmAgent` 执行，随后在原注册项领取缓存结果。
原生活动通知、消息中的 JSON、裸参数对象或推理文本都不能单独触发这条路径上的 Python 调用。
普通文本 instruction 不启用此桥。没有工具声明时，Host 还会检查下节的 SoulRun 条件。

稳定 Host 策略经 Codex 声明支持的顶层 `systemPrompt` append 发送到
`session/new|load|resume`，不借用 Claude 的 `_meta.systemPrompt`。当前用户材料仍在
引用该策略的 AISP current-turn query 中，不提升为稳定策略。缺少 `systemPrompt` 或
HTTP MCP 能力时拒绝，未成功绑定策略的 Session 不发送 prompt。

Codex 原生 Host 池保留 Session 配置与凭据环境 mixin，并按 provider、工具集、Agent
及稳定策略指纹隔离；策略变化不会复用旧策略的池。结果领取前精确检查注册项所属
物理客户端、原 Session 与 FunctionCall ID，拒绝跨客户端、跨 Session 或重复 ID，
不回退到文本伪工具。这是当前协议亲和与内存缓存边界，不是跨重启业务去重保证。

在其余池身份相同时，相同稳定策略复用同一Codex池，不同稳定策略会创建不同池。
SDK的idle timeout/max age回收客户端，不等于清除SoulBot池登记或后台keepalive任务；
池登记的最终释放仍由框架的显式池清理完成。不能把Claude的动态策略不增池合同
套用到 Codex，也不能把空池登记直接认定为 Native 进程泄漏。

官方 SoulACP 0.2.7 提供类型化权限请求和 `PermissionContext`。只有该请求所属
客户端的 `validate_permission_context(request)` 能确认关联。应用按目标和本次
请求制定授权策略，Host 独立执行回调与参数检查。历史隔离验收使用的本地 wheel
`0.2.6+codex259` 未公开发行，其固定包授权策略和验收证据只适用于当时的场地。

<a id="codex-soulrun-command"></a>

## Codex 的受限 SoulRun 同步调用

Host 可为当前 Web 运行临时注册 `soulbot_host_tools` 服务的 `soulrun_command`。
它使用独立的连接池标识，在同一次 MCP 调用中返回命令输出。此路径不经过
`LlmAgent` 的 Python 工具回调、`FunctionResponse` 或下一轮缓存领取。

**何时可用**

- 请求使用 Codex 和 `prompt_format="aisp_host"`，并且最终工具声明为空。
  `soulbot web` 通常会注入 `search_history`，直接子 Agent 也可能带来 `transfer_to_agent`。
  这些声明会让请求走上一节的 Python 工具桥。仅查看 `agent.py` 中的 `tools` 不足以判断。
- 当前 Host 模式为 `soulrun`，有 Web 执行入口和已绑定的 `.soulrun_cache`。
  Host 核对 Agent、应用、用户、会话、模型、运行目录、轮次及 trace 等归属信息。
  绑定校验失败时请核查原会话和运行记录，勿自行替换目录或重发任务。
- 应用没有注入 `native_permission_handler`，连接配置没有其他 MCP 服务，并且
  `ACP_AUTO_APPROVE=false` 和 `ACP_ENABLE_FALLBACK=false` 均已生效。
  缺少前提时，Host 可跳过这条路径。开启全局自动批准不会启用它。

**每次调用如何获准**

1. Host 安装专用处理器。它只接受当前客户端已校验的 Codex MCP 权限上下文，
   并将当前轮、会话、工具调用 ID、服务名、工具名及完整参数与实际工具活动核对。
2. 请求必须恰好提供一个 `allow_once` 选项。处理器先检查操作和节点，待选中该选项的
   决定成功发回后，才允许一次匹配的调用。每轮至多发放 64 次许可，同一时刻只处理一项。
3. 执行前消耗许可并复核活动、参数、节点和索引快照。缺失或重复的请求摘要、过期或
   已撤销的许可都会导致拒绝。结束时先撤销许可，再等待已启动的工作收尾。
   取消无法回滚已发生的副作用，重试前应核实执行记录。

**操作顺序**

首次调用只提交 `{"op":"next-node"}`。根据返回的计划读取已授权的输入或合约，
按需使用 `program` 或 `engine-node`。若输出提示还有下一页，先按提示的 `sha256` 和
`offset` 调用 `page`，读完再执行下一条命令。用 `node-commit` 将当前节点的完整
`payload` 经标准输入提交给 SoulRun。按 `next_plan` 继续，遇到人工门或终态即停止。

这五种基本操作不提供通用 shell 或任意文件访问。子进程使用临时工作目录和精简环境，
仍受宿主操作系统权限约束。包专用操作需要可信 Host 另行注册策略，并通过当前包、节点与
计划的检查。一次许可只覆盖本条命令，不能代替用户的业务确认、
SoulRun 的人工门或 [Python 工具授权](01-function-call-guide.md#host-tool-authorization)。

## 应用显式注入原生权限策略

ACP Agent 可在构造 `LlmAgent` 时传入异步 `native_permission_handler`，以及
`permission_handler_timeout`（有限数，单位秒，范围大于 0 且不超过 300，默认 30）。
回调使用 SoulACP 提供的原生权限请求与决定类型；协议解析、决定交付和连接清理由
SoulACP 负责，应用负责按目标和本次请求制定授权策略。SoulBot 绑定并转交回调。
Python 工具是否已执行由独立的 Host 执行链确认。

这两个参数只能在构造时设置，不进入 Agent 的 repr 或公开模型导出。显式策略按
独立身份隔离连接池，复制 Agent 或请求时保留同一个绑定；请求丢失或换入其它绑定、
模型或 provider 时拒绝继续。Python 工具实际执行时仍独立经过
`before_tool_callback`；原生权限回调不会代替或提前触发该 Host 检查。

有显式处理器时，SoulACP 优先使用该处理器。上节的同步调用会安装专用处理器，
因此 `ACP_AUTO_APPROVE=false` 时仍可能逐次获准。没有处理器时，由 SoulACP 按生效的
`ACP_AUTO_APPROVE` 处理兼容的原生授权选项。1.0.1 源码在该配置缺失或为空时默认
使用 `false`，保留显式设置的优先级。已发布的 1.0.0 需显式设置
`ACP_AUTO_APPROVE=false`。显式策略要求所安装的 SoulACP 同时提供
`permission_handler` 和 `permission_handler_timeout` 公共配置接口。
官方 SoulACP 0.2.7 提供这两个接口。运行时按实际连接器能力校验，缺少所需接口时
明确报错，保留应用的显式授权要求。

不可并行的同步 FunctionTool 超时后若真实线程尚未结束，Host 会保留未完成屏障，
不再启动后续调用；见[工具超时合同](01-function-call-guide.md#超时行为)。相同请求的
内存去重不证明进程重启、服务端副作用或人工续跑具有跨故障 exactly-once 保证。

## 安全边界

- MCP 服务不监听局域网或公网地址。
- bearer token 不进入日志、诊断 API、OTel 或 pool key。
- Python 工具桥每轮最多缓存 128 份按请求摘要索引的响应。受限同步调用拒绝重复请求，
  不重放以上缓存。工具参数和结果可能进入框架 Event、会话或订阅者，请勿传入凭据。
- 只有 bearer token 校验通过后才读取 POST body；声明或实际 body 超过 2 MiB、分块消息
  超过 1024 个时返回 413；非法 `Content-Length`、duplicate key、非有限数、非法 UTF-8
  或其他 malformed JSON 返回 400，非法或超限请求不进入 FastMCP。
- Python 工具桥每轮最多捕获 64 次调用，每个客户端最多声明 256 个工具，
  Schema 序列化为紧凑 JSON 后合计不超过 2,097,152 个字符。
- 工具参数必须是严格 JSON；名称必须属于该 ACP 客户端注册的工具集。
- 框架拥有的可选 `wait_for_previous` 只参与执行调度，不参与缓存结果匹配；业务工具原生
  声明同名参数时仍按普通业务参数精确匹配。
- 原生MCP工具结果不伪装成普通用户文本或旧角色历史。Claude 的普通instruction及AISP稳定Host
  策略走可信metadata；Codex AISP Host工具路径使用上述顶层systemPrompt。AISP动态材料按
  current-turn query交付，不把整份动态JSON升权。
- ACP Session 恢复失败时沿用既有池错误语义，不把结果交给无关 Session。
- 带工具或 system instruction 的请求不执行跨 provider fallback。跨提供方重放可能丢失
  可信策略、原生 MCP 身份、FunctionCall ID 和会话绑定，也可能重复执行工具。

## 宿主流预算与清理

SoulBot 对 message/thought 共用的原始 typed 通知设置累计上限：65,536 个文本片段和 10 MiB UTF-8 文本；尚未消费的队列另有相同数量/文本预算。关闭思考显示仍执行原始缓冲预算。超限报告 `ACP_RESPONSE_BUDGET_EXCEEDED`，保留已交付 partial 和请求已开始的真实阶段，不静默丢字或切换 provider 重放。该宿主消费预算独立于 SoulACP 自己的 message 协议限制。

关闭失败的 pool 以 `cleanup_pending` 留在宿主清理登记中，后续清理可再次调用 SoulACP 公共关闭方法。它不会重新用于借用；同连接配置仍有未清资源时，新请求明确报 `ACP_POOL_CLEANUP_PENDING`。诊断仅保留安全的异常类别，不返回原始敏感错误文本。SoulACP 仍负责 transport 的实际回收。

## 验证

从源码仓根目录运行以下离线用例。它们核对工具桥、连接约定和错误脱敏，不验证本机登录状态、实际选中的模型或供应商返回的权限事件。

```bash
python -m pytest -q -m "not live" tests/test_models/test_acp_tool_bridge.py tests/test_models/test_acp_codex_host_bridge.py tests/test_models/test_acp_runtime_contract.py tests/test_models/test_acp_error_classification.py tests/test_models/test_acp_error_privacy.py
python -m pytest -q -m "not live" tests/test_models/test_native_permission_binding180.py tests/test_callbacks/test_tool_authorization.py
```

这些用例分别检查 Python 工具桥、显式原生处理器绑定和 Host 工具授权。
验收 `soulrun_command` 时，另需在同一次隔离运行中核对实际注册、单次授权决定、
命令结果和对应节点状态。只看到工具名称、权限请求、最终文本或 Python 测试通过，均不足以确认这条路径。

不要为让验收通过而开启全局自动批准。分别记录工具是否对模型可见、调用是否获准、函数是否进入、结果是否回到同一轮。宿主拒绝不等于连接器发出过原生拒绝事件；无法取得事件证据时注明未验证。

以下命令会调用真实 Claude。请先取得授权，在独立环境中完成 Claude Code 登录，并确认可用的 ACP 配置。只检查 Claude 的工具用例时运行

```bash
python -m pytest -q -m live tests/e2e/test_e2e_live.py::TestToolCalling --timeout=300
```

该套件使用 `claude-acp/opus` 别名。指定模型验收还要核对连接器实际选中的模型。
`tests/e2e/test_e2e_codex_live.py` 覆盖 Codex 通用会话行为，不能单凭这些测试确认 AISP Host 工具闭环。普通 PR CI 排除 live 测试。

`tests/e2e/test_host_tool_authorization_codex_live.py` 使用普通文本模式验证 Python 工具的允许与拒绝。它要求在测试进程中显式设置 `ACP_AUTO_APPROVE=false`，默认模型为 `codex-acp/default`，可用 `SOULBOT_CODEX_LIVE_MODEL` 指定。它不验证原生权限事件或 `soulrun_command`。

验收原生 Python 工具桥时，应核对同一次调用的结构化 FunctionCall、Python 函数执行次数、FunctionResponse 和最终答案使用的不可猜测工具结果。只有最终文本不足以证明调用成功。Claude 还需确认动态 system instruction 在同一 SoulBot Session 的下一轮生效且未增加池数量。Codex 应分别核对稳定策略复用、变更策略分池和显式清理。
