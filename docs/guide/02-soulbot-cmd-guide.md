# 02 — SOULBOT CMD 使用说明

## 概述

SOULBOT CMD 是嵌入在 LLM 文本响应中的系统级命令机制。LLM 在回复中嵌入 `<!--SOULBOT_CMD:{...}-->`，框架解析并执行命令，将结果作为 `function_response` 反馈给 LLM。

Function Call 通过结构化字段传递。CMD 嵌入模型回复文本，只有配置了 `cmd_executor` 且成功解析命令时，框架才会处理相应标记。未闭合、超预算或未被处理的标记可能随原文显示。请勿在标记里放入凭据或私密信息。

CMD 只调用宿主注册的服务。请显式限制可用的 `actions`，由服务校验参数、资源归属和操作权限。
`before_tool_callback`、`authorize_host_tools` 和原生 ACP 权限处理器都不为 CMD 把关。
[Codex 的受限 SoulRun 同步调用](03-acp-native-tool-bridge.md#codex-soulrun-command)也不接受 CMD 标记。

## 执行流程

```text
LLM 返回文本（含 <!--SOULBOT_CMD:...-->）
    ↓
检查结构化 function_calls — 无
    ↓
检查 SOULBOT_CMD
    ↓
parse_commands(text) → commands[], cleaned_text
    ↓
yield cleaned_text（用户看到的干净文本）
    ↓
_inject_cmd_routing() — 自动注入 from_agent 等路由信息
    ↓
cmd_executor.execute_all(commands, context)
  └─ 逐条执行 → execute(cmd) → service.action(**params)
    ↓
构建 function_response event（格式同 Function Call）
    ↓
yield function_response → continue（回到 while 循环）
    ↓
LLM 看到结果，继续推理
```

> 同一模型 Event 中，结构化 Function Call 优先于文本 CMD；只有不存在
> Function Call 时才解析 CMD。不要依赖源码行号或历史步骤编号判断优先级。

## CMD 格式

```text
<!--SOULBOT_CMD:{"service":"math","action":"add","a":2,"b":3}-->
```

CMD 嵌入 LLM 回复文本中。解析器清除在扫描范围内匹配到的 CMD 标记。

## 解析器

**文件：** `src/soulbot/commands/parser.py`

```python
from soulbot.commands.parser import parse_commands

raw_text = '示例<!--SOULBOT_CMD:{"service":"math","action":"add","a":2,"b":3}-->'
commands, cleaned_text = parse_commands(raw_text)
assert len(commands) == 1 and cleaned_text.strip() == "示例"
# commands: list[ParsedCommand]
# cleaned_text: 清除匹配的 CMD 标记后的文本，超出扫描预算时保留原文
```

**检查上一段返回的 ParsedCommand：**

```python
from soulbot.commands.parser import ParsedCommand

cmd = commands[0]
assert isinstance(cmd, ParsedCommand)
assert (cmd.service, cmd.action) == ("math", "add")
assert cmd.params == {"a": 2, "b": 3}
assert cmd.raw in raw_text
assert cmd.otel_headers == {}
```

`raw` 保留完整命令，可能含私密参数，不应直接记录。`otel_headers` 是由框架填充的追踪信息，不能由模型参数指定。

**解析特性：**
- 括号平衡扫描（`_find_json_end`）— JSON 字符串内的 `-->` 不会干扰
- 支持一段文本中的多个 CMD
- 解析器可清除扫描范围内匹配的完整标记。未匹配的文本或超出预算的原文可能保留。
- 三个以上连续换行合并为两个
- 每次响应最多接收 32 条 CMD。响应超过 1,048,576 个字符时，解析器返回空命令列表和原文。
- 单条 JSON 命令的扫描预算按字符计量（`MAX_COMMAND_JSON_CHARS = 64 * 1024`）。`service` 和 `action` 须匹配 `[A-Za-z][A-Za-z0-9_.-]{0,63}`。
- JSON 根节点必须是对象；重复 key、`NaN`/`Infinity`、递归过深、非对象、
  超预算或非法标识符均按无效命令处理

## 执行器

**文件：** `src/soulbot/commands/executor.py`

### 服务注册

以下示例可独立运行，不需要模型、账号或调度服务。两个方法都真实存在，但只有 `add` 获准执行。

```python
import asyncio

from soulbot.commands.executor import CommandExecutor
from soulbot.commands.parser import parse_commands


class MathService:
    def add(self, a: int, b: int) -> int:
        return a + b

    def multiply(self, a: int, b: int) -> int:
        raise AssertionError("Unregistered action was called")


async def main():
    executor = CommandExecutor()
    executor.register_service("math", MathService(), actions={"add"})
    commands, _ = parse_commands(
        '<!--SOULBOT_CMD:{"service":"math","action":"add","a":2,"b":3}-->\n'
        '<!--SOULBOT_CMD:{"service":"math","action":"multiply","a":2,"b":3}-->'
    )
    assert len(commands) == 2
    assert await executor.execute(commands[0]) == {"success": True, "data": 5}
    assert await executor.execute(commands[1]) == {
        "success": False, "error": "Unknown action: math.multiply"
    }


asyncio.run(main())
```

服务是普通 Python 对象，支持 sync 和 async 方法。应始终显式传入最小 action allowlist；省略 `actions` 时可调用 public callable 仅用于向后兼容，private/dunder 属性始终禁止。

### 注入到 Runner

以下是接线片段。应用需先创建 `my_agent`、`session_service` 和已完成服务注册的 `executor`，不要依赖上例函数内的局部变量。

```python
from soulbot.runners import Runner

runner = Runner(
    agent=my_agent,
    app_name="my_app",
    session_service=session_service,
    cmd_executor=executor,  # 注入
)
```

`Runner` → `InvocationContext.cmd_executor` → `LlmAgent` 读取。
`cmd_executor` 为 `None` 时 CMD 处理完全跳过。

### 单条命令执行流程

```python
# 伪代码，演示显式 actions 白名单的处理顺序
async def execute(self, cmd, context=None):
    service = self._services.get(cmd.service)
    if service is None or cmd.action not in action_allowlist:
        return {"success": False, "error": "Unknown action"}
    method = getattr(service, cmd.action)

    params = dict(cmd.params)
    timeout = validate_positive_finite_timeout(params.pop("timeout", None))
    params.pop("otel_headers", None)  # host-owned; never trust model payload
    invocation = invoke_async_or_worker_thread(method, params)
    result = await asyncio.wait_for(invocation, timeout) if timeout else await invocation

    return {"success": True, "data": result}
```

上段是合同级伪代码。实际实现还负责 W3C trace carrier、异常脱敏、同步 callable
在线程池执行，以及“同步 wrapper 返回 awaitable”的兼容路径。不要把同步 service
方法直接放到事件循环线程运行。

`execute_all()` 在调用 `execute()` 前检查[嵌套调度](#嵌套调度阻止)和消息路由。
它按声明顺序逐条执行并收集结果。单条命令被阻止时，批次中的其他命令仍可继续。

### 返回值格式

| 情况 | 返回 |
|------|------|
| 成功 | `{"success": True, "data": <方法返回值>}` |
| 服务未找到 | `{"success": False, "error": "Unknown service: xxx"}` |
| 方法未找到 | `{"success": False, "error": "Unknown action: xxx.yyy"}` |
| 执行异常 | `{"success": False, "error": "<脱敏后的公共摘要>"}` |
| 框架 deadline 超时 | `{"success": False, "error": "Timed out after Xs", "outcome_unknown": True}` |

service 自身抛出的 `TimeoutError` 属于普通 service 失败，不会伪装成框架 deadline。
错误正文经公共异常摘要处理，不应依赖原始异常文本出现在模型反馈或日志中。

## 结果反馈

上表列出的是 `CommandExecutor` 给应用的返回值。`LlmAgent` 会去掉外层 `success`，
再按命令顺序生成 `FunctionResponse`。以 `schedule.add` 成功为例，模型收到以下内容。

```python
from soulbot.events.event import FunctionResponse, Part

Part(function_response=FunctionResponse(
    name="schedule.add",          # service.action
    response={"entry_id": "...", "status": "active"},
))
```

成功时直接使用 `data` 中的字典。非字典值会包装为 `{"result": 值}`，例如上例中的
`math.add` 会返回 `{"result": 5}`。失败时保留 `error` 及可能出现的 `outcome_unknown`。
单条反馈受 `RunConfig.max_tool_result_chars` 限制，默认上限为 40,000 个紧凑 JSON 字符。
请核对服务状态。`active` 表示任务已经登记，`pending` 表示消息已被接纳，两者都不能证明工作已完成。

## 路由自动注入

**文件：** `src/soulbot/agents/llm_agent.py` 的 `_inject_cmd_routing()`

对 `schedule.add` 命令，框架自动注入：
- `from_agent` — 当前 agent 名
- `to_agent` — 默认为 `from_agent`（如果未指定）
- `origin_channel` — 来自 Host `RunConfig.context` 的 `channel` / `origin_channel`
- `origin_user` — 来自 Host `RunConfig.context` 的 `user_id` / `origin_user`

LLM 不需要在 CMD 中写 `from_agent`，框架自动处理。

对 `message.send`，框架同样覆盖 `from_agent`、`origin_channel` 和
`origin_user`，防止模型把任务重定向到另一个用户上下文。模型提供的同名字段不具有
更高优先级。

路由注入仅修改命令参数。模板正文中的 `{current_time}`、`{fire_time}`、`{yourbotid}`
等占位符需要在发出命令前填入实际值。框架会按原样保存 AISOP 内容。

## Timeout 机制

### 两层 timeout

| 层级 | 设置方式 | 作用范围 |
|------|----------|----------|
| Per-CMD | CMD payload 中 `"timeout": 5` | 单条命令 |
| 全局 | `RunConfig(cmd_timeout=10.0)` | `execute_all` 整体 |

### Per-CMD timeout

下例为查询调度列表设置 5 秒等待上限。

```text
<!--SOULBOT_CMD:{"service":"schedule","action":"list","timeout":5}-->
```

`executor.execute()` 从参数中取出 `timeout`，不会传给服务方法。指定秒数时应使用有限正数，
省略或传 `null` 表示不设单条等待上限。该参数不改变日后触发的调度任务执行时限。

### 全局 timeout

```python
from contextlib import aclosing
from soulbot.agents import RunConfig

async def run_turn(runner):
    async with aclosing(runner.run(
        user_id="u1", session_id="s1", message="hello",
        run_config=RunConfig(cmd_timeout=10.0),
    )) as events:
        async for event in events:
            pass  # 在实际应用中处理每个事件
```

`cmd_timeout` 默认是 `None`。设置后限制整个 `execute_all()` 批次的等待时间。
如果该批次超时，`LlmAgent` 会为每条命令生成以下内部结果，即使部分命令已经执行。

```python
{"success": False, "error": "Timed out after 10.0s", "outcome_unknown": True}
```

### 两层共存

Per-CMD timeout 对单条命令生效；`RunConfig.cmd_timeout` 对整个顺序批次生效。
任一 deadline 都不能证明已经启动的同步线程或外部副作用被撤销。非幂等 action
必须使用幂等键或可核验的完成状态，不能看到 timeout 就自动重试。

## 安全机制

### 嵌套调度阻止

普通定时任务运行期间，`execute_all()` 默认阻止所有 `schedule` 命令。以下是判断逻辑的简化写法。

```python
def blocks_schedule(cmd, context):
    context = context or {}
    return (
        context.get("type") == "scheduled"
        and cmd.service == "schedule"
        and not context.get("allow_nested_schedule", False)
    )
```

只有可信宿主可以通过执行上下文设置 `allow_nested_schedule`。标准调度服务会为
Heartbeat 设置这一例外，以便创建后续任务。模型向 CMD 参数添加同名字段无法打开例外。

### 上下文传递

`ScheduleService` 执行时通过 runner factory 传递 Host 上下文：

```python
context = {
    "type": "scheduled",
    "entry_id": entry.id,
    "origin_channel": entry.origin_channel,
    "origin_user": entry.origin_user,
    "to_agent": entry.to_agent,
}
```

官方 factory 通过 `run_config_from_host_context()` 保留 typed Host 输入来源，
再经 `RunConfig.context` → `execute_all(context=...)` 传递上述公开字段。这里的
普通字典只示意命令路由；自行构造同样的dict不等于取得可信的 `Event.input_origin`。

Message dispatch 使用 `type="message"` 上下文覆盖下游发送者身份；LLM 发起的新
`message.send` 默认是新 root，而不是自动继承 callback 的 `parent_id`/`depth`。

## 创建自定义服务

下面注册一个同步计算服务和一个异步目录查询服务。示例使用固定数据，无需联网。

```python
from soulbot.commands.executor import CommandExecutor


class MathService:
    """同步方法示例"""
    def add(self, a: int, b: int) -> int:
        return a + b

    def multiply(self, a: int, b: int) -> int:
        return a * b

class CatalogService:
    async def count(self, category: str) -> dict:
        counts = {"books": 12, "games": 7}
        if not isinstance(category, str) or category not in counts:
            raise ValueError("Unknown category")
        return {"category": category, "count": counts[category]}


executor = CommandExecutor()
executor.register_service("math", MathService(), actions={"add", "multiply"})
executor.register_service("catalog", CatalogService(), actions={"count"})
```

对应的 CMD：

```text
<!--SOULBOT_CMD:{"service":"math","action":"add","a":3,"b":4}-->
<!--SOULBOT_CMD:{"service":"catalog","action":"count","timeout":5,"category":"books"}-->
```

## CMD vs Function Call 对比

| 方面 | Function Call | SOULBOT CMD |
|------|-------------|-------------|
| 载体 | LLM API 结构化字段 | 文本中的 HTML 注释标记 |
| 发现方式 | LLM 通过工具 schema 知道有哪些工具 | LLM 通过 system prompt/guide 学习格式 |
| 解析 | LLM API / SDK 处理 | `parse_commands()` 应用层解析 |
| 执行方式 | 仅 `parallel_safe=True` 的工具进入有界并行波次，其余形成顺序屏障 | `execute_all` **顺序** |
| 结果关联 | `FunctionResponse.id` 匹配 `FunctionCall.id` | 无 call ID |
| Callbacks | `before_tool_callback` / `after_tool_callback` | 无 |
| Timeout | `tool.timeout` 或 `RunConfig.tool_timeout` | CMD payload `timeout` 或 `RunConfig.cmd_timeout` |
| 安全规则 | Host 回调和工具参数校验 | 解析预算、禁止 private/dunder、显式注册的 actions 限制、嵌套调度阻止 |
| 优先级 | **优先** | 仅在无 function_call 时检查 |
| 对用户 | 可显示工具活动 | 已处理的标记可被剥离，原文仍可能显示 |
| 反馈格式 | `FunctionResponse`（role="user"） | **相同** `FunctionResponse`（role="user"） |

> 表中的两条路径都用 `FunctionResponse` 表示框架内的结果。通过 MCP 调用 Python 工具时，另有客户端、会话和调用 ID 关联要求，见[原生工具桥](03-acp-native-tool-bridge.md)。

## EventBus 事件

| 事件 | 时机 | 数据 |
|------|------|------|
| `cmd.executed` | 每条 CMD 执行后 | `{"service": "...", "action": "...", "success": bool}` |

## 现有服务

| 服务 | 文件 | Actions |
|------|------|---------|
| `schedule` | `scheduler/schedule_service.py` | `add`, `list`, `get`, `cancel`, `pause`, `resume`, `modify` |
| `message` | `messaging/message_service.py` | `send`, `list`, `get`, `cancel`（可由 `SOULBOT_ENABLE_MESSAGING=false` 禁用） |
| `flow` | `commands/flow_service.py` | `load_functions` |

> Schedule 与 Message 的精确模型模板见 `src/soulbot/docs/schedule_guide.md`
> 和 `src/soulbot/docs/message_guide.md`。
