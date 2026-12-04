# 02 — SOULBOT CMD 使用说明

## 概述

SOULBOT CMD 是嵌入在 LLM 文本响应中的系统级命令机制。LLM 在回复中嵌入 `<!--SOULBOT_CMD:{...}-->`，框架解析并执行命令，将结果作为 `function_response` 反馈给 LLM。

与 Function Call 的核心区别：Function Call 是 LLM API 的结构化字段；CMD 是**文本内容中的隐藏标记**，对用户不可见。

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
<!--SOULBOT_CMD:{"service":"<service>","action":"<action>", ...params}-->
```

CMD 嵌入 LLM 回复文本中。解析器清除在扫描范围内匹配到的 CMD 标记。

## 解析器

**文件：** `src/soulbot/commands/parser.py`

```python
from soulbot.commands.parser import parse_commands

commands, cleaned_text = parse_commands(raw_text)
# commands: list[ParsedCommand]
# cleaned_text: 清除匹配的 CMD 标记后的文本，超出扫描预算时保留原文
```

**ParsedCommand 结构：**

```python
@dataclass
class ParsedCommand:
    service: str   # "service" 字段（pop 出）
    action: str    # "action" 字段（pop 出）
    params: dict   # 剩余所有字段
    raw: str       # 原始 <!--SOULBOT_CMD:...--> 文本
    otel_headers: dict  # 框架拥有的延迟 trace carrier；模型不能注入
```

**解析特性：**
- 括号平衡扫描（`_find_json_end`）— JSON 字符串内的 `-->` 不会干扰
- 支持一段文本中的多个 CMD
- 解析失败的 CMD 被 regex 兜底清除
- 三个以上连续换行合并为两个
- 每次响应最多接收 32 条 CMD。响应超过 1,048,576 个字符时，解析器返回空命令列表和原文。
- 单条 JSON 命令的扫描预算按字符计量（`MAX_COMMAND_JSON_CHARS = 64 * 1024`）。`service` 和 `action` 使用最长 64 字符的合法标识符。
- JSON 根节点必须是对象；重复 key、`NaN`/`Infinity`、递归过深、非对象、
  超预算或非法标识符均按无效命令处理

## 执行器

**文件：** `src/soulbot/commands/executor.py`

### 服务注册

```python
from soulbot.commands.executor import CommandExecutor

executor = CommandExecutor()
executor.register_service(
    "schedule",
    ScheduleService(...),
    actions={"add", "list", "get", "cancel", "pause", "resume", "modify"},
)
executor.register_service(
    "math",
    MathService(),
    actions={"add", "multiply"},
)
```

服务是普通 Python 对象，支持 sync 和 async 方法。应始终显式传入最小 action allowlist；省略 `actions` 时可调用 public callable 仅用于向后兼容，private/dunder 属性始终禁止。

### 注入到 Runner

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
# execute() 单条命令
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

```text
# execute_all() 批量顺序执行
async def execute_all(self, commands, context=None):
    for cmd in commands:
        # 安全检查：阻止嵌套调度
        if context.get("type") == "scheduled" and cmd.service == "schedule":
            → {"success": False, "error": "Nested scheduling blocked"}
        result = await self.execute(cmd, context)
```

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

CMD 结果以 `FunctionResponse` 格式反馈给 LLM（与 Function Call 相同格式）：

```python
Part(function_response=FunctionResponse(
    name="schedule.add",          # service.action
    response={"entry_id": "...", "status": "active"},
))
```

LLM 在下一轮看到：`Tool result (schedule.add): {"entry_id": "...", "status": "active"}`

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

## Timeout 机制

### 两层 timeout

| 层级 | 设置方式 | 作用范围 |
|------|----------|----------|
| Per-CMD | CMD payload 中 `"timeout": 5` | 单条命令 |
| 全局 | `RunConfig(cmd_timeout=10.0)` | `execute_all` 整体 |

### Per-CMD timeout

LLM 在 CMD JSON 中写 `"timeout": 5`：

```text
<!--SOULBOT_CMD:{"service":"schedule","action":"add","timeout":5,"trigger":{...}}-->
```

`executor.execute()` 自动 pop `timeout`（不传给 service 方法），用 `asyncio.wait_for` 包装。

### 全局 timeout

```python
runner.run(
    user_id="u1", session_id="s1", message="hello",
    run_config=RunConfig(cmd_timeout=10.0),
)
```

包装 `execute_all()` 整体。超时时所有命令返回：

```python
{"success": False, "error": "Timed out after 10.0s", "outcome_unknown": True}
```

### 两层共存

Per-CMD timeout 对单条命令生效；`RunConfig.cmd_timeout` 对整个顺序批次生效。
任一 deadline 都不能证明已经启动的同步线程或外部副作用被撤销。非幂等 action
必须使用幂等键或可核验的完成状态，不能看到 timeout 就自动重试。

## 安全机制

### 嵌套调度阻止

当任务处于 scheduled 执行上下文中时，`schedule` 服务的 CMD 被阻止：

```python
# execute_all() 中
if context.get("type") == "scheduled" and cmd.service == "schedule":
    return {"success": False, "error": "Nested scheduling blocked"}
```

防止定时任务无限创建新的定时任务。只有受信任运行时上下文可设置内部
`allow_nested_schedule` 例外；模型 CMD 参数不能打开该例外。

### 上下文传递

`ScheduleService` 执行时通过 runner factory 传递 Host 上下文：

```python
context = {
    "type": "scheduled",
    "entry_id": entry.id,
    "origin_channel": entry.origin_channel,
    "origin_user": entry.origin_user,
}
```

官方 factory 通过 `run_config_from_host_context()` 保留 typed Host 输入来源，
再经 `RunConfig.context` → `execute_all(context=...)` 传递上述公开字段。这里的
普通字典只示意命令路由；自行构造同样的dict不等于取得可信的 `Event.input_origin`。

Message dispatch 使用 `type="message"` 上下文覆盖下游发送者身份；LLM 发起的新
`message.send` 默认是新 root，而不是自动继承 callback 的 `parent_id`/`depth`。

## 创建自定义服务

```python
class MathService:
    """同步方法示例"""
    def add(self, a: int, b: int) -> int:
        return a + b

    def multiply(self, a: int, b: int) -> int:
        return a * b

class WeatherService:
    """异步方法示例"""
    async def fetch(self, city: str) -> dict:
        data = await http_client.get(f"/weather/{city}")
        return {"city": city, "temp": data["temp"]}

executor = CommandExecutor()
executor.register_service("math", MathService(), actions={"add", "multiply"})
executor.register_service("weather", WeatherService(), actions={"fetch"})
```

对应的 CMD：

```text
<!--SOULBOT_CMD:{"service":"math","action":"add","a":3,"b":4}-->
<!--SOULBOT_CMD:{"service":"weather","action":"fetch","timeout":5,"city":"Tokyo"}-->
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
| 安全规则 | 应用层自行处理 | 解析预算、private/dunder 禁止、显式 action allowlist、嵌套调度阻止 |
| 优先级 | **优先** | 仅在无 function_call 时检查 |
| 对用户 | 不可见（直到最终文本） | CMD 标记剥离后用户看到干净文本 |
| 反馈格式 | `FunctionResponse`（role="user"） | **相同** `FunctionResponse`（role="user"） |

> 两者反馈格式相同，LLM 看到的都是 `Tool result (name): {...}`，处理逻辑一致。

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
