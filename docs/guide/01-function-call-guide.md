# 01 — Function Call (Tool) 使用说明

## 概述

Function Call 是 LLM 调用外部工具的标准机制。LLM 在响应中返回结构化的 `function_call`，框架执行对应的工具函数，将结果作为 `function_response` 反馈给 LLM，LLM 根据结果继续推理。

## 执行流程

```text
用户消息
    ↓
LlmAgent._run_async_impl() while 循环
    ↓
1. _build_request() — 构建 LlmRequest（含工具 schema）
    ↓
2. before_model_callback — 可返回 LlmResponse 并跳过 provider
    ↓
3. 未短路时调用 llm.generate_content_async()
    ↓
4. provider 普通异常时运行 on_model_error_callback（可恢复，不自动重试）
    ↓
5. provider 正常返回或异常已恢复后运行 after_model_callback
    ↓
6. 统一分类 error / partial / FunctionCall / CMD / final text
    ↓
7. 检查 function_calls
   ├── 有 → _handle_function_calls() → yield function_response
   │        ├── invocation 仍可继续 → 回到 1
   │        └── 已终局/转移/未完成同步屏障 → 按控制状态停止，不自动再调用模型
   └── 无 → 有已解析的 CMD 时执行并继续，否则进入最终响应
    ↓
8. yield 最终文本响应 → break
```

## 定义工具

### 方式 A：普通函数（自动包装为 FunctionTool）

下面的函数只返回固定的示例网址，不发网络请求。将普通函数传入 Agent 后，框架可以从类型标注和文档字符串推断参数。

```python
from soulbot.agents import LlmAgent

async def search_web(query: str, max_results: int = 5) -> list[str]:
    """Search the web and return URLs.

    :param query: The search query string
    :param max_results: Maximum number of results to return
    """
    return ["https://example.com"]

agent = LlmAgent(
    name="researcher",
    model="claude-acp/claude-opus-5-5",
    tools=[search_web],  # 自动包装为 FunctionTool
)
```

先在本机核对工具声明。接在上例后运行，无需调用模型。这里检查的是函数本身的声明；框架在发给模型时可能另加调度参数 `wait_for_previous`。

```python
from soulbot.tools.function_tool import FunctionTool

declaration = FunctionTool(search_web).get_declaration()
assert declaration["parameters"]["required"] == ["query"]
assert declaration["parameters"]["properties"]["max_results"]["type"] == "integer"
```

自动生成的 schema：

```json
{
  "name": "search_web",
  "description": "Search the web and return URLs.",
  "parameters": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "description": "The search query string"},
      "max_results": {"type": "integer", "description": "Maximum number of results to return"}
    },
    "required": ["query"]
  }
}
```

**支持的类型映射：**

| Python 类型 | JSON Schema 类型 |
|-------------|-----------------|
| `str` | `string` |
| `int` | `integer` |
| `float` | `number` |
| `bool` | `boolean` |
| `list[T]` | `array` (items: T) |
| `dict` | `object` |
| `Optional[T]` / `T \| None` | `anyOf` 包含 T 与 `null`；是否必填由默认值决定 |
| `Literal[...]` | 公开合法枚举值 |
| Pydantic `BaseModel` | object schema；输入按严格类型校验，不自动转换字符串数字 |

允许 `null` 不等于可以省略参数：`def choose(value: int | None)` 中 `value` 仍是
required；`def choose(value: int | None = None)` 才允许省略。普通联合类型会公开
实际候选类型。任意应用类型不因此获得未经实现的自动转换或完整 schema 支持。

**Docstring 参数描述支持：**
- Sphinx 格式：`:param name: desc`
- Google 格式：`name: desc`

### 方式 B：继承 BaseTool（完全控制）

需要自定义 schema 或限制可读数据时，可让模型只选择公开目录中的条目。服务端在执行前再次检查参数和范围。

```python
from soulbot.agents import LlmAgent
from soulbot.tools.base_tool import BaseTool

class CatalogTool(BaseTool):
    _counts = {"books": 12, "games": 7}

    def __init__(self):
        super().__init__(
            name="catalog_count",
            description="Count items in one public catalog.",
            timeout=10.0,
        )

    def get_declaration(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": list(self._counts)},
                },
                "required": ["category"],
                "additionalProperties": False,
            },
        }

    async def run_async(self, *, args: dict, tool_context) -> dict:
        category = args.get("category")
        if set(args) != {"category"} or not isinstance(category, str) or category not in self._counts:
            raise ValueError("Invalid catalog selection")
        return {"count": self._counts[category]}

agent = LlmAgent(
    name="analyst",
    model="claude-acp/claude-opus-5-5",
    tools=[CatalogTool()],
)
```

## 注册工具

`LlmAgent.tools` 接受混合列表 — `BaseTool` 子类、普通函数、async 函数均可：

```python
def double(value: int) -> int:
    """Double the input."""
    return value * 2

agent = LlmAgent(
    name="assistant",
    model="claude-acp/claude-opus-5-5",
    tools=[search_web, CatalogTool(), double],
)
```

`model_post_init` 自动调用 `_ensure_tool()` 将 callable 包装为 `FunctionTool`。

当 agent 有 `sub_agents` 时，`_resolve_tools()` 自动注入框架保留的 `TransferToAgentTool`。因此同一个 `LlmAgent` 不能再声明名为 `transfer_to_agent` 的用户工具，其直接子 Agent 名称也必须唯一。工具 schema 与实际执行共享同一组目标：仅限名称匹配、已归属于当前 Agent 的直接子 Agent，不通过全树 DFS 猜测同名对象。

## 工具执行

### 有界并行与顺序屏障

只有 `parallel_safe=True` 的工具才可进入并行波次。`BaseTool` 与 `FunctionTool` 默认值都是 `True`，因此只有并发安全的工具才应保留默认值；有状态、共享非线程安全句柄或要求严格顺序的工具必须显式设置 `parallel_safe=False`。`TransferToAgentTool` 已设置为 `False`，这些调用会形成顺序屏障。每个波次还受 `RunConfig.max_parallel_tool_calls` 限制。模型可为支持该控制参数的工具传入 `wait_for_previous=True`，要求它等待前序波次完成。无效的非布尔控制值会在任何后续副作用发生前被拒绝。

并行完成顺序不决定提交顺序。LlmAgent 收集每个隔离结果后，始终按模型给出的 FunctionCall 声明顺序生成 internal State/Artifact Event 和公开 FunctionResponse。

### 单个工具执行流程

```python
async def _run_single_tool(self, ctx, llm_request, fc):
    # 1. 查找工具
    tool = llm_request.tools_dict.get(fc.name)

    # 2. 创建隔离状态及工具能力 facade（合同级伪代码）
    tool_ctx = Context(
        invocation_context=isolated_ctx,
        agent_name=self.name,
        function_call_id=fc.id,
        state=isolated_state,
    )
    callback_ctx = CallbackContext(isolated_ctx, agent_name=self.name)

    # 3. before_tool_callback（可提供结果并跳过工具本体）
    if self.before_tool_callback:
        result = await maybe_await(
            self.before_tool_callback(callback_ctx, fc.name, args)
        )

    # 4. 未短路时执行工具（含 per-tool / RunConfig timeout）
    if result is None:
        result = await run_tool_with_timeout(tool, args, tool_ctx)

    # 5. 无论结果来自 callback 还是工具，均运行 after callback
    if self.after_tool_callback:
        override = await maybe_await(
            self.after_tool_callback(callback_ctx, fc.name, result)
        )
        if override is not None:
            result = override

    # 6. 整条成功路径完成后才提交 delta
    tool_ctx.commit_state_delta()
    return result, tool_ctx.actions
```

before callback、工具本体或 after callback 抛错/取消时，隔离 State 不会进入 live Session。普通错误会转换为不包含异常正文的有界 FunctionResponse；`CancelledError`、`KeyboardInterrupt` 和 `SystemExit` 继续作为控制流传播。Artifact 保存属于已经发生的外部副作用，保存成功后即使后续失败也保留对应版本 outcome。

框架在内部为每个工具建立独立RunConfig快照，公开的`tool_context.run_config`则是只读视图，不能通过它修改`max_llm_calls`、timeout或普通嵌套context。普通JSON-like值递归复制，`agents_registry`只以只读成员视图暴露；Host显式放入context且无法复制的外部对象仍由应用负责安全使用，不因此取得原始InvocationContext服务权限。

### 结果反馈格式

工具结果作为 `FunctionResponse` 反馈，role 为 `"user"`：

```python
from soulbot.events.event import FunctionResponse, Part

Part(function_response=FunctionResponse(
    name="search_web",            # 匹配 FunctionCall.name
    response={"result": ["https://example.com"]},  # 非 dict 返回值自动包装
    id="fc-xxx",                  # 匹配 FunctionCall.id
))
```

`FunctionResponse` 是框架内的结果表示。使用[原生 Python 工具桥](03-acp-native-tool-bridge.md)时，模型通过 MCP 领取缓存结果。检查执行状态时应核对函数实际进入次数和返回值。[Codex 的受限 SoulRun 同步调用](03-acp-native-tool-bridge.md#codex-soulrun-command)会在同一次 MCP 调用中直接返回结果。

## ToolContext

工具函数可以通过 `tool_context` 参数访问运行时上下文：

```python
from soulbot.agents import ToolContext


async def my_tool(query: str, tool_context: ToolContext) -> dict:
    previous = tool_context.state.get("last_query")
    tool_context.state["last_query"] = query
    return {"repeated": previous == query}
```

> `tool_context` 参数自动注入，不会出现在 LLM 的工具 schema 中。

| 能力 | 用法 |
|------|------|
| 读写 session state | `tool_context.state["key"] = value` |
| 触发 agent 转移 | `tool_context.actions.transfer_to_agent = "name"` |
| 信号循环退出 | `tool_context.actions.escalate = True` |
| 当前 agent 名 | `tool_context.agent_name` |
| 当前 session | `tool_context.session` |
| 本次运行的 ID | `tool_context.invocation_id` |
| 本次工具调用的 ID（如有） | `tool_context.function_call_id` |
| 兼容上下文 facade（不是原始 InvocationContext） | `tool_context.invocation_context` |

`ToolContext` 的公开名称是 `Context` 的兼容别名。工具通过上述 State、actions、
Artifact 与有界嵌套 Event API 使用授权能力；`invocation_context` 返回同一个
facade，不提供原始 SessionService、EventBus、CommandExecutor 等运行时句柄。

自定义工具只有在目标是当前 `LlmAgent` 唯一、已归属的直接子 Agent 时，才能写入 `transfer_to_agent`。无效目标会从 FunctionResponse Event 的控制动作中清除，并产生 `INVALID_AGENT_TRANSFER` Event；错误元数据只记录拒绝原因和目标类型，不持久化任意目标字符串。需要父级或同级路由时，应在 Agent 树中显式建立路由节点，而不是依赖全局名称查找。

## Timeout 机制

### 优先级

```text
tool.timeout（per-tool）> RunConfig.tool_timeout（全局）> None（无限制）
```

### 设置方式

**全局（RunConfig）：**

```python
from contextlib import aclosing
from soulbot.agents import RunConfig

async def run_turn(runner):
    async with aclosing(runner.run(
        user_id="u1", session_id="s1", message="hello",
        run_config=RunConfig(tool_timeout=10.0),
    )) as events:
        async for event in events:
            pass  # 在实际应用中处理每个事件
```

**单个工具**

以下示例仅构造工具，不执行等待。自定义 `BaseTool` 也可在构造时传入 `timeout`，见前面的 `CatalogTool`。

```python
import asyncio
from soulbot.tools.function_tool import FunctionTool


async def slow_tool() -> dict:
    await asyncio.sleep(10)
    return {"ready": True}


tool = FunctionTool(slow_tool, timeout=5.0)
assert tool.timeout == 5.0
```

### 超时行为

框架等待工具超时会返回含 `outcome_unknown` 的错误对象。如果本轮仍可继续，LLM 会在下一次请求中看到该结果。

```text
{"error": "Tool 'slow_tool' timed out after 5.0s", "outcome_unknown": true}
```

超时只能证明等待预算耗尽，不能证明进程外副作用没有完成。只有工具具有幂等键或已确认
没有发生副作用时才应重试；否则应先查询真实状态、换一个方案或告知用户。

同步 `FunctionTool(parallel_safe=False)` 的工作线程不能被 Python 超时强制终止。
如果线程仍在运行，本轮停止继续调用模型和后续工具；尚未调用的工具得到
`not_executed: true`，原超时仍保留 `outcome_unknown: true`。同一已注册工具实例
在真实线程完成前不能重入；新回合遇到该未完成工作会返回 `TOOL_EXECUTION_PENDING`。
这不是线程回滚、自动重试或人工授权门。完成后可以重新发起回合，但执行者仍须核实
前次实际结果，不能把屏障解除当作前次失败或副作用未发生的证明。

工具声明中的 `Literal` 会公开合法枚举，`Optional`/联合类型会公开包括 `null` 的
实际候选类型；运行时仍使用严格校验，不把字符串数字或非法枚举自动转换成合法值。

## Callbacks

| Callback | 位置 | 作用 |
|----------|------|------|
| `before_model_callback` | LLM 调用前 | 返回 `LlmResponse` 时跳过 provider，并进入统一响应分类 |
| `after_model_callback` | provider 正常返回或异常恢复后 | 返回 `LlmResponse` 时覆盖并重新分类 |
| `on_model_error_callback` | provider 抛出普通异常后 | 返回 `LlmResponse` 时恢复本次调用；返回 `None` 时重新抛出原异常 |
| `before_tool_callback` | 工具执行前 | 返回固定结果时跳过工具本体 |
| `after_tool_callback` | before 覆盖或工具结果产生后 | 统一审计或修改工具结果 |

<a id="host-tool-authorization"></a>

### 按名称授权 Python 工具

要限制某个 Agent 可执行的工具，可显式安装 `authorize_host_tools`。它在构造时复制策略，
仅放行名称精确匹配且值为布尔 `True` 的工具。以下示例直接检查回调，无需登录或调用模型。

```python
import asyncio

from soulbot.agents import LlmAgent
from soulbot.callbacks.tool_authorization import (
    HostToolAuthorizationDenied,
    authorize_host_tools,
)


def catalog_size() -> int:
    """Return the size of a sample catalog."""
    return 2


def list_titles() -> list[str]:
    """Return the titles in a sample catalog."""
    return ["Atlas", "Maps"]


policy = authorize_host_tools({"catalog_size": True, "list_titles": False})
agent = LlmAgent(
    name="catalog",
    model="claude-acp/claude-opus-5-5",
    tools=[catalog_size, list_titles],
    before_tool_callback=policy,
)


async def check_policy():
    # 该静态策略不读取上下文，离线检查可传入占位对象。
    context = object()
    assert await policy(context, "catalog_size", {}) is None
    for name in ("list_titles", "unlisted"):
        try:
            await policy(context, name, {})
        except HostToolAuthorizationDenied:
            continue
        raise AssertionError(f"Unexpected approval for {name}")


asyncio.run(check_policy())
```

此检查只证明策略的决定。实际运行时，拒绝发生在目标函数执行之前，模型会收到
`{"error":"HostToolAuthorizationDenied"}`。未列出的 `search_history`、`transfer_to_agent`
等自动注入工具也会被拒绝。策略控制执行，工具声明仍可能对模型可见。

要保留现有回调，请用 `authorize_host_tools(decisions, before_tool_callback=existing)`
组合，只有获准的调用才交给 `existing`。请在应用中另行校验参数、资源归属和用户同意。
这项策略不控制 [SOULBOT CMD](02-soulbot-cmd-guide.md)、原生 ACP 权限或 SoulRun 的人工门。

### 模型异常恢复

模型异常恢复 callback 的签名为
`on_model_error_callback(ctx, llm_request, error)`。它不是 retry hook：provider
请求只执行一次，恢复结果会继续经过 `after_model_callback`、结构化错误、
FunctionCall、CMD 和最终文本的统一流程。callback 返回 `None` 时，其 State 与
`end_invocation` 修改会回滚，原 provider 异常保持不变地传播；partial 或空恢复
响应会形成 `INVALID_CALLBACK_RESPONSE`。

`asyncio.TimeoutError`（包括框架 `llm_timeout`）、任务取消、
`KeyboardInterrupt` 和 `SystemExit` 不进入该 callback，避免业务回调覆盖执行
预算或进程控制流。callback 是受信任的应用代码，
可以读取原始异常；EventBus 的 `llm.error` 只记录异常类型，不记录可能包含凭据、
路径或 provider 输出的异常正文。

Model callback 返回 FunctionCall、结构化 error 或最终文本都使用正常下游流程；partial/空 callback 响应会产生 `INVALID_CALLBACK_RESPONSE`。失败、取消和非法返回会回滚 callback 的 State 与 `end_invocation`。成功 callback 的 State delta 在继续调用 provider 前进入 internal Event，避免后续取消把 pending delta 泄漏到下一次 invocation。Agent before/after callback 的状态 Event 也只在 SessionService 接受后推进 owner；持久化拒绝会恢复 State 与 `end_invocation`。每个 callback-only FunctionCall 周期仍消耗一次 `max_llm_calls`，防止不经过 provider 的无限工具循环。

Agent/model/tool callback 接收窄 `CallbackContext`：只读的 Agent 身份、Session/history、RunConfig 与调用身份，以及事务内可写的 `state` 和布尔 `end_invocation`。只读视图不能写回 live Session/Event/Agent；原始 `session_service`、`artifact_service`、`bus` 和 `cmd_executor` 不属于该公开能力，访问会抛出 `CapabilityUnavailableError`。兼容属性 `invocation_context` 仍返回 facade。工具本体额外具有 `ToolContext` 的 actions/Artifact/有界嵌套 Event 能力，callback 不自动取得它们。这是稳定扩展API的能力边界，不是恶意同进程Python代码的沙箱。

`LlmRequest` 对 Session `Content`（包括嵌套 FunctionCall/FunctionResponse）和 Agent `GenerateContentConfig` 做深层复制。before-model callback 或 adapter 可以修改本次 request，但不能反向改写历史 Event 或后续 turn 的默认生成参数。provider/model callback 的响应与 Agent callback 返回的 `Content` 在形成 Event 时再次深拷贝，扩展方后续复用原对象不会篡改审计历史。动态 `instruction` 可为同步或异步函数，接收脱离 live runtime 的 `ReadonlyContext`，且必须返回 `str`。

Provider 输出采用显式状态机：非 streaming 只能返回一个 final；streaming 可返回若干 partial，随后必须且只能返回一个 final。partial-only 使用 `INCOMPLETE_STREAM`；错误类型、非流式 partial、final 后 partial 和多个 final 使用 `INVALID_MODEL_RESPONSE`，并作为非 partial 错误 Event 持久化。

State 不再要求“修改嵌套值后重新赋回顶层 key”。对 `tool_context.state["profile"]["tags"].append(...)` 这类原地修改，提交边界会与已提交快照比较并生成完整顶层 key delta。构造输入、`to_dict()`、commit 结果和 apply 输入均做防御性复制，避免 live State 与历史 Event 共享嵌套对象。该机制按 State 大小线性扫描，因此大内容应存入 ArtifactService。

通过 Runner 执行自定义 `BaseAgent` 时，每个已被 SessionService 接受的非 partial Event 都是确认边界。最后一次 `yield` 之后的正常 State 写入会形成不对用户输出的 internal 状态 Event；异常、取消或该事件持久化失败只回滚边界后的写入，已提交进度不回滚。直接遍历 `agent.run_async()` 没有持久化 owner，不等同于 Runner 契约；业务代码也不应直接调用 State 的内部 commit/peek 方法。

## 内置工具

| 工具 | 文件 | 说明 |
|------|------|------|
| `FunctionTool` | `tools/function_tool.py` | 自动包装普通函数 |
| `AgentTool` | `tools/agent_tool.py` | 将 agent 包装为工具（单参数 `request`） |
| `TransferToAgentTool` | `tools/transfer_to_agent_tool.py` | 自动注入，用于 agent 转移 |
| `history_tool` | `tools/history_tool.py` | 搜索历史记录工具（工厂函数） |

`AgentTool` 的每次调用、普通工具 Context 和 Parallel 分支都使用独立 State 与深层脱离的 Event 历史。隔离代码修改本地 Event/content/actions 或追加 Event 时，不会改写父 Session 或兄弟分支；父 Session 收到的是深复制、`internal=True` 的 AgentTool 审计 Event。受管调用由 LlmAgent 按模型声明的 function-call 顺序上送，经过 Parallel 等协调器后只由 Runner 持久化一次；internal Event 不进入用户响应、聊天展示、AGENT_RESPONSE 或父 LLM prompt。直接调用 `AgentTool.run_async()` 仍使用 SessionService 兼容路径。

Event 深复制为 O(history) 时间和瞬时内存，并按并行工具/分支数放大。超长 Session 需考虑轮换或压缩，`max_history_events` 只约束模型 prompt，不是完整 Session retention 上限。该值是 turn-safe 目标而非破坏协议的硬截断：窗口不会从孤立 FunctionResponse 开始，也不会切掉当前 turn 的用户请求；必要时会少取一个旧 turn 或超过目标以保留完整当前 turn。嵌套 branch 读取 global、祖先和本分支 Event，兄弟与后代 Event 不进入 prompt。

Agent 名称也是 branch 协议的一部分。运行时名称允许英文字母、数字、下划线和兼容性连字符，但不允许层级分隔符 `.`、重复分支后缀分隔符 `@`，也不能使用终端用户保留作者名 `user`；名称歧义会在 `BaseAgent` 构造时失败，而不是等到并行执行后错误串读历史。

所有委派共享 invocation 级 `max_nested_events`（默认 1000）和 `max_nested_event_bytes`（默认 16 MiB）。数量包括 delegated request；字节按严格 Event JSON 的 UTF-8 长度计算。超限只把当前 AgentTool 变成有界 error FunctionResponse，已接受审计 Event 仍提交；`0` 或 `None` 可关闭对应限制。

普通异常或 timeout 前已经形成 child Event 的 State 会提交，尚未附着到 Event 的写入会回滚。正常结束但发生在最后一次 `yield` 之后的写入，由无 content 的 internal 状态 Event 提交；这一规则现在同时覆盖 AgentTool、Parallel 和 Runner 管理的自定义根 Agent。整个 invocation 取消时，尚未送达 Runner 的工具波次回滚。因此，需要保留的进度必须先产生明确 Event，且不能把进程外副作用误认为 State 事务的一部分。

需要直接采用 child 结果时，可构造 `AgentTool(child, skip_summarization=True)`。框架只展示已经过严格 JSON 归一化与 `max_tool_result_chars` 限制的结果，把 FunctionResponse Event 视为 final response，并停止下一次父 LLM 调用；默认 `False` 仍由父 LLM 总结。普通自定义工具也可设置 `tool_context.actions.skip_summarization = True` 使用同一契约。

## Artifact 工具 API

向 Runner 注入 `artifact_service=InMemoryArtifactService()` 后，工具可以调用 `tool_context.save_artifact()`、`load_artifact()`、`get_artifact_metadata()`、`list_artifacts()` 和 `list_artifact_versions()`。首版编号为 0，后续保存单调递增；读取可指定历史版本，默认取最新保留版本。保存成功会自动把版本写入当前 Event 的 `artifact_delta`。

Artifact 是已经发生的外部副作用：若工具在保存后普通失败或 timeout，版本与 artifact delta 保留，未提交 State 回滚。若整个 invocation 在波次交给 Runner 前被取消，仍需要业务幂等键或事务型后端处理可能的孤立版本。未注入 ArtifactService 时 API 明确报错。

## EventBus 事件

| 事件 | 时机 | 数据 |
|------|------|------|
| `tool.call` | 工具调用前 | `{"tool": name, "args": {...}}` |
| `tool.result` | 工具返回后 | `{"tool": name, "response": {...}}` |

这两个 EventBus 事件会把实时参数/结果交给已注册订阅者。Event replay 与 dead-letter
默认不保留 payload，并不意味着 live subscriber 看不到 payload。只向受信任 Plugin
开放 EventBus；工具参数、结果和 baggage 中不得放置不必要的凭据或个人信息。
