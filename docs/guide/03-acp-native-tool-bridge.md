# 03 - Claude 与 Codex ACP 原生 Host 工具桥

## 问题

本文描述 `claude-acp/*` 的 SoulBot Python 工具桥，以及 `codex-acp/*` 的 AISP Host
工具路径，不代表所有 ACP provider 都具备相同工具能力。ACP `session/prompt` 只发送普通内容，不能把 OpenAI 风格的 Python Function Schema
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
   每个有 id 的 `tools/call` JSON-RPC body 先严格解析并生成 24 位不可逆请求引用；同一
   请求重试返回相同 payload，不会重新触发 Python。不同 request id 的同名同参真实
   调用仍按 FIFO 逐个领取，全部领取后，无请求引用的兼容调用才重放最近一次结果。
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
acquire 的旧连接并创建新 Session；物理池本身保持一个。新 Session 只收到最新真实
用户消息，不会把旧 `User:/Assistant:` 历史伪装为当前用户文本。

工具调用与结果领取构成同一协议亲和单元，不是可回滚的数据库或跨故障业务事务。
若动态 instruction 恰好在两者之间变化，
结果轮仍保留原 FunctionCall 所属 Session 和原策略，先完成 exactly-once 结果领取；
下一普通用户轮再执行策略轮换。标准 CLI/Web/Telegram 入口会注入
`ProviderSessionStore`以保持跨轮provider记忆。直接库调用未配置该存储时仍遵守最新
用户轮的文本/AISP投影，可能失去跨轮记忆，但不会发送伪造角色历史。

流式请求继续使用 ACP `query_stream()`。在 Claude 尚未选择工具时，文本 chunk 正常作为
partial Event 输出；一旦 MCP 已捕获工具调用，只抑制该轮后续的桥接确认文本，结构化
FunctionCall 不受影响。工具结果轮仍正常流式生成最终答案。

MCP 不是第二个工具执行器。它只承担可信声明、调用捕获和结果领取；参数校验、
`before_tool_callback`、`after_tool_callback`、timeout、并行屏障、State 事务、Artifact、
Event 持久化和 OTel 工具审计仍由 `LlmAgent` 唯一负责。

## Codex AISP Host 工具路径

`codex-acp/*` 仅在 `prompt_format="aisp_host"` 且 Agent 声明 Host 工具时启用原生桥。
工具经同一带认证回环 MCP 声明，捕获后由 `LlmAgent` 执行，随后在原注册项领取缓存结果；
不执行 Native activity、消息 JSON、裸参数对象或 reasoning 中声称的 Python 调用。
传统文本 instruction 和无 Host 工具的 Codex 路径保持原有行为。

稳定 Host 策略经 Codex 广告支持的顶层 `systemPrompt` append 发送到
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
套用到Codex，也不能把空池登记直接认定为Native进程泄漏。本轮不增加LRU、自动
rotate或跨策略复用。

官方 SoulACP 0.2.7 提供类型化权限请求和 `PermissionContext`。只有该请求所属
客户端的 `validate_permission_context(request)` 能确认关联。应用按目标和本次
请求制定授权策略，Host 独立执行回调与参数检查。历史隔离验收使用未发布的
`soulacp==0.2.6+codex259` wheel，固定包授权策略及其验收证据仅适用于当时的场地。

## 应用显式注入原生权限策略

ACP Agent 可在构造 `LlmAgent` 时传入异步 `native_permission_handler`，以及
`permission_handler_timeout`（有限数，单位秒，范围大于 0 且不超过 300，默认 30）。
回调使用 SoulACP 提供的原生权限请求与决定类型；协议解析、决定交付和连接清理由
SoulACP 负责，应用负责按目标和本次请求制定授权策略。SoulBot 只绑定和转交回调，
不自动批准原生工具，也不把原生批准当作 Python 工具已执行的证据。

这两个参数只能在构造时设置，不进入 Agent 的 repr 或公开模型导出。显式策略按
独立身份隔离连接池，复制 Agent 或请求时保留同一个绑定；请求丢失或换入其它绑定、
模型或 provider 时拒绝继续。Python 工具实际执行时仍独立经过
`before_tool_callback`；原生权限回调不会代替或提前触发该 Host 检查。

默认 `native_permission_handler=None` 保留既有连接器行为。显式策略要求所安装的
SoulACP 同时提供 `permission_handler` 和 `permission_handler_timeout` 公共配置接口；
官方 SoulACP 0.2.7 提供这两个接口。运行时按实际连接器能力校验，缺少所需接口时
明确报错，保留应用的显式授权要求。

不可并行的同步 FunctionTool 超时后若真实线程尚未结束，Host 会保留未完成屏障，
不再启动后续调用；见[工具超时合同](01-function-call-guide.md#超时行为)。相同请求的
内存去重不证明进程重启、服务端副作用或人工续跑具有跨故障 exactly-once 保证。

## 安全边界

- MCP 服务不监听局域网或公网地址。
- bearer token 不进入日志、诊断 API、OTel 或 pool key。
- JSON-RPC 请求引用只在当前物理客户端的当前 turn 内存活，每轮最多保留 128 个；原始
  request id、参数和请求引用均不写入日志、OTel 或持久化。
- 只有 bearer token 校验通过后才读取 POST body；声明或实际 body 超过 2 MiB、分块消息
  超过 1024 个时返回 413；非法 `Content-Length`、duplicate key、非有限数、非法 UTF-8
  或其他 malformed JSON 返回 400，非法或超限请求不进入 FastMCP。
- 每轮最多捕获 64 次调用，每个客户端最多声明 256 个工具，Schema 总量最多 2 MiB。
- 工具参数必须是严格 JSON；名称必须属于该 ACP 客户端注册的工具集。
- 框架拥有的可选 `wait_for_previous` 只参与执行调度，不参与缓存结果匹配；业务工具原生
  声明同名参数时仍按普通业务参数精确匹配。
- 原生MCP工具结果不伪装成普通用户文本或旧角色历史。Claude 的普通instruction及AISP稳定Host
  策略走可信metadata；Codex AISP Host工具路径使用上述顶层systemPrompt。AISP动态材料按
  current-turn query交付，不把整份动态JSON升权。
- ACP Session 恢复失败时沿用既有池错误语义，不把结果交给无关 Session。
- 带工具或 system instruction 的请求不执行跨 provider fallback。该重放无法同时保持
  受信任 system 角色、原生 MCP 身份、FunctionCall ID、原 Session 亲和性和 Python
  工具 exactly-once 语义，因此失败时明确报错而不是静默降低策略或退回伪工具 prompt。

## 宿主流预算与清理

SoulBot 对 message/thought 共用的原始 typed 通知设置累计上限：65,536 个文本片段和 10 MiB UTF-8 文本；尚未消费的队列另有相同数量/文本预算。关闭思考显示仍执行原始缓冲预算。超限报告 `ACP_RESPONSE_BUDGET_EXCEEDED`，保留已交付 partial 和请求已开始的真实阶段，不静默丢字或切换 provider 重放。该宿主消费预算独立于 SoulACP 自己的 message 协议限制。

关闭失败的 pool 以 `cleanup_pending` 留在宿主清理登记中，后续清理可再次调用 SoulACP 公共关闭方法。它不会重新用于借用；同连接配置仍有未清资源时，新请求明确报 `ACP_POOL_CLEANUP_PENDING`。诊断仅保留安全的异常类别，不返回原始敏感错误文本。SoulACP 仍负责 transport 的实际回收。

## 验证

常规测试：

```bash
python -m pytest -q tests/test_models/test_acp_tool_bridge.py tests/test_models/test_acp_runtime_contract.py tests/test_models/test_acp_error_classification.py tests/test_models/test_acp_error_privacy.py
```

真实 Claude 工具测试需要已登录的 Claude Code：

```bash
python -m pytest -q -m live tests/e2e/test_e2e_live.py --timeout=300
```

Codex live 测试同样带 `live`，但它验证另一条 provider 链路，不是本桥的替代证据。
普通 PR CI 不执行任何 live 测试；运行者必须明确授权并确认本机 CLI 已认证。

测试必须同时证明：Python 函数恰好执行一次、出现结构化 FunctionCall 和
FunctionResponse、最终答案使用不可猜测的工具结果。Claude还应验证动态system
instruction在同一SoulBot Session的下一轮生效且不增加pool数量；Codex则分别验证
稳定策略复用、变更策略分池和显式清理，不宣称动态策略永不增加池数量。
只出现最终文本不再算通过。
