# SoulBot AI Agent Framework 使用指南

> Python 3.11+ | 通过 ACP CLI 子进程接入 LLM | 由 SoulRun 执行 AISOP、AIAP、AISP

本指南对应 1.0.1 源码候选。软件源提供该版本后，在 Python 3.11+ 独立环境中安装并创建代理。

```bash
python -m pip install "soulbot[sqlite]>=1.0.1"
mkdir soulbot-agents
cd soulbot-agents
soulbot create my_agent
python -B my_agent/aiap/aiap_list.py --check
python -B my_agent/aisp/aisp_list.py --check
```

按[安装说明](INSTALL.md)安装并登录选定的 ACP 后端，在 `my_agent/.env` 中选择模型并核对 `ACP_AUTO_APPROVE=false`。从 `soulbot-agents` 目录启动网页。

```bash
soulbot web --agents-dir . --no-telegram
```

下文涉及 `start.py`、`examples/`、`frontend/` 或 `tools/` 的命令需在独立源码副本中执行。

---

## 一、简介

SoulBot 是一个 Python AI Agent 框架。它既可以运行普通 `LlmAgent`，也可以通过 AISOP 蓝图、AIAP 程序包和 AISP 技能构建可审计的执行流程。

核心能力：

- **CLI 接入 LLM**：通过 Claude Code、Codex CLI 或 OpenCode 子进程接入，由 [soulacp](https://soulacp.dev) 管理 ACP 会话
- **多后端切换**：在 `.env` 中选择 Claude、Codex 或 OpenCode provider
- **AISOP 蓝图**：使用 `.aisop.json` 和 Mermaid 描述显式、可版本控制的执行路径
- **AIAP 程序包**：以 `*_aiap/main.aisop.json` 为入口扩展 Agent 功能
- **AISP 技能**：目录式包，以 `*_aisp/aisp.aisop.json` 为权威入口，声明契约和人审要求；实际执行门以SoulRun支持及执行证据为准
- **Agent 组合**：支持单 Agent、多 Agent 路由、Sequential、Parallel 和 Loop 工作流
- **工具系统**：将带类型标注的 Python 函数自动包装为 LLM 工具
- **多通道接入**：终端 CLI、Web Dev UI、API Server 和 Telegram Bot
- **流式输出**：Web 使用 SSE，Telegram 使用增量消息更新
- **持久化与可观测性**：SQLite 会话、定时任务、消息和历史存储，可选 OpenTelemetry 导出

AISOP 让控制流与治理约束更明确、更可审计，并提高可复现性；LLM 输出本身仍取决于 CLI、模型、provider 和会话状态，不应描述为完全确定性。

### Agent总提示资产

basic模板与示例Agent把宿主提示放在`agent.py`同目录的
`prompt.aisp.aisop.json`。Python读取已验证快照，绑定本轮时间、目录和执行材料，
通过显式`prompt_format="aisp_host"`生成交给SoulACP的结构化总Prompt。
修改规则后用已有Agent重载功能生效；资产加载失败时保留已服务的旧Agent。

静态文件目标不超过8 KiB，硬上限12 KiB；同一对象的紧凑JSON不得超过8 KiB，
静态容器深度不得超过16。动态SoulRun块、工具事务与当前用户消息不套这个文件
上限，而是在最终请求发送前核输入预算；超限明确失败，不截断门或执行器原文。
guide正文继续按需读取，不复制进静态资产。

该根文件采用AISP两角色结构作为Host提示配置，没有登记到业务`aisp/`索引，
也不是M2固定布局的原生技能包。JSON内的role不等同provider的原生权限：
SoulBot负责资产/身份/组装，SoulRun仍负责执行，SoulACP负责连接和传输。
心跳继续直接读取`heartbeat.aisp.aisop.json`，不启动SoulRun准备流程。
未启用新格式的普通LlmAgent保留原有字符串instruction行为。

---

## 二、项目结构

```text
SoulBot/
├── .github/workflows/        # CI 与手动触发验证
├── frontend/                 # Vue Web Dev UI
├── src/soulbot/              # 框架源码
│   ├── agents/               # LlmAgent 与工作流 Agent
│   ├── aisop/                # AISOP 加载、校验与 prompt 构建
│   ├── tools/                # FunctionTool、AgentTool、TransferToAgentTool
│   ├── models/               # ACPLlm 与 ModelRegistry
│   ├── runners/              # Agent 执行与流式事件驱动
│   ├── sessions/             # InMemory / SQLite Session 与 State
│   ├── events/               # Event 数据模型
│   ├── bus/                  # EventBus
│   ├── server/               # FastAPI、SSE、Store 与 Dev UI
│   ├── connect/              # Telegram 连接器
│   ├── commands/             # SOULBOT_CMD 解析与执行
│   ├── scheduler/            # Cron、Heartbeat 与 SQLite 调度存储
│   ├── messaging/            # Agent 间消息
│   ├── observability/        # OpenTelemetry 与本地 span 读取
│   ├── plugins/              # Plugin 生命周期与注册表
│   └── templates/            # Agent 脚手架
├── examples/simple/
│   ├── Soul_Agent/           # 完整示例 Agent
│   ├── aiap_store/           # 本地 AIAP 库
│   ├── aisp_store/           # 本地 AISP 库
│   ├── ainp_store/           # 本地 AINP 库
│   └── data/                 # 运行时 SQLite 与 span 数据
├── tests/                    # SoulBot 核心回归测试
├── tools/                    # 维护与运维工具
├── DEPENDENCIES.md           # 依赖基线与升级策略
├── DEPENDENCIES_CN.md        # 中文依赖文档
├── start.py                  # 示例项目快捷启动器
└── pyproject.toml            # 构建、依赖与测试配置
```

ACP provider 客户端与连接池由独立上游库 `soulacp` 提供，SoulBot 源码中不再维护 `src/soulbot/acp/`。

---

## 三、安装

### 3.1 基础安装

先确认批准来源可解析 `soulacp>=0.2.7` 和 `soulrun>=1.0.4`。任一必需发行包不可用时应停止安装。公开索引的可用性和本地 wheel 的资格分别核实。

仓库根 `uv.lock` 用于开发和测试，解析公开的 SoulACP 0.2.7 与 SoulRun 1.0.4。pip 源码安装按 `pyproject.toml` 解析。归档锁保留对应历史快照。生产维护依据正式发行证明、对应恢复工件及运维记录。见[依赖及锁政策](DEPENDENCIES_CN.md)。

以下两个安装命令按用途选一个。仅用于开发和测试时再装开发依赖。

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot

# CLI/Web/API 默认持久化需要 SQLite extra
python -m pip install -e ".[sqlite]"

# 开发与 SQLite 测试
python -m pip install -e ".[dev,sqlite]"

soulbot --help
```

包已经可导入、但 console script 不在 `PATH` 时，可以使用 `python -m soulbot`
替代 `soulbot`。`src/` 布局下仍需先安装，或显式设置 `PYTHONPATH=src`。

`aiosqlite`属于可选的`sqlite` extra。只有明确采用InMemory后端的SDK用法才可只装
基础包；默认持久化CLI/Web/API不能把“能import soulbot”当成SQLite依赖已经齐全。

### 3.2 可选依赖

| Extra | 用途 | 安装命令 |
|---|---|---|
| `dev` | pytest、ruff、coverage、httpx2 | `python -m pip install -e ".[dev]"` |
| `telegram` | Telegram Bot | `python -m pip install -e ".[telegram]"` |
| `sqlite` | SQLite Session | `python -m pip install -e ".[sqlite]"` |
| `observability` | OpenTelemetry SDK 与 OTLP exporter | `python -m pip install -e ".[observability]"` |
| `security` | Bandit 与 pip-audit | `python -m pip install -e ".[security]"` |
| `release` | build 与 twine | `python -m pip install -e ".[release]"` |

完整开发与运行功能集：

```bash
python -m pip install -e ".[dev,telegram,sqlite,observability]"
python -m pip check
```

依赖版本、锁文件、平台矩阵和兼容性例外见 [DEPENDENCIES.md](DEPENDENCIES.md) 与 [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md)。发布流程见 [INSTALL.md](INSTALL.md)。

### 3.3 LLM CLI 工具

至少安装并认证一个 CLI：

| 工具 | 安装命令 | 认证方式 |
|---|---|---|
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code/getting-started)（可选覆盖） | 使用 `CLAUDE_CODE_EXECUTABLE` 指定兼容 CLI | 为实际选中的 CLI 登录 |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp)（Claude 后端必需） | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login`，取决于 provider |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [个人 Gemini CLI 访问](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals)已退役，使用受支持的 [Gemini API Key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key)或 [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai)凭据 |

Claude 和 Codex 的适配器经 SoulACP 启动，各自内嵌 CLI。只升级全局 `claude` 或 `codex` 不会升级适配器；详见 [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md)。

启动器使用 SoulACP 公共 Provider 探测函数确认连接器入口；Claude 的 `claude-agent-acp` / `claude-code-acp` 别名规则由 SoulACP 维护，SoulBot 不另建一份规则。

使用账号认证的 CLI 时，无需在 SoulBot 中保存模型提供商 API Key。OpenCode 等多 provider CLI 的认证要求由所选 provider 决定，不能统一描述为“免费且无需登录”。

---

## 四、快速开始

### 4.1 运行仓库示例

首次克隆后，将示例配置复制为 `.env`，不要移动或删除 `.env.example`。

PowerShell：

```powershell
$envFile = 'examples\simple\Soul_Agent\.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath examples\simple\Soul_Agent\.env.example -Destination $envFile -ErrorAction Stop
}
python start.py --check
```

macOS/Linux：

```bash
if [ ! -e examples/simple/Soul_Agent/.env ]; then
  cp examples/simple/Soul_Agent/.env.example examples/simple/Soul_Agent/.env
fi
python start.py --check
```

`--check` 验证当前仓库包来源、核心运行时、CLI 与 Agent 发现，并以进程退出码表达结果。默认 Web 地址为 <http://127.0.0.1:2026>。 检查不发模型请求，不能验证登录、用量或真实任务。确认配置和检查结果后再启动；打开既有 Agent 可能恢复定时任务、心跳或已有状态。仅关闭 Telegram 不会禁用这些后台行为。

默认端口被占用时，交互式 `start.py` 会显示占用者分类并提供三项选择：建议空闲端口、
替换受管理 SoulBot、安全退出（默认）。只试用网页时，不接管或自动换用端口；检查通过后执行：

```bash
python start.py --no-telegram --on-port-conflict exit
```

`replace` 只接受由同一启动器登记、带随机实例令牌的 SoulBot Web 进程，并先通过控制文件
请求 Uvicorn 优雅退出。`--force-replace` 也不会放宽身份校验；PID、端口、命令或令牌变化
都会拒绝强杀。未知端口占用者必须由操作者在系统层另行核验。
`--on-port-conflict next` 只换端口；使用同一 `agents-dir` 仍会共享 Session、调度和运行数据。
只有占用方已核实是受管 SoulBot、选择下一端口且未显式指定 `--telegram` 时，启动器才自动关闭第二个 Telegram 轮询。
并行验证要另用独立的 Agent 目录、配置和存储。

### 4.2 创建 Agent

```bash
soulbot create my_agent
```

基础模板会生成：

```text
my_agent/
├── __init__.py                      # Python 包入口
├── agent.py                         # 普通轮委托 SoulRun；Host heartbeat 独立分支
├── .env                             # 本地运行配置，不应提交密钥
├── .env.example                     # 可跟踪的配置模板
├── aiap/                            # 初始零 AIAP 包；空索引与注册表生成器
├── aisp/                            # 初始零 AISP 技能；空索引、注册表生成器与 _shared/
├── prompt.aisp.aisop.json            # Host 内部总提示词资产
└── heartbeat.aisp.aisop.json         # Host 内部 Heartbeat 蓝图
```

生成的 AIAP/AISP 索引分别为 `packages: []` 和 `skills: []`，不附带意图分类器或其他业务包。prompt/heartbeat 是 Host 内部资产，不登记为业务包或技能；新增业务能力需显式安装经过独立审查的完整包，空索引不证明业务可执行或成功。

脚手架通过 `engine_backend='soulrun'` 显式进入已安装的 SoulRun，首次使用时创建 `.soulrun_cache/`。普通 `LlmAgent` 默认不隐式执行 AISOP。SoulBot 管宿主与呈现，SoulRun 管匹配、工作流状态及门，SoulACP 管客户端传输，provider CLI 管原生执行能力；四层资格不能相互冒充。
一个进程只能有一份引擎：还带着自己引擎目录的旧代理不能和 SoulRun 代理同时加载，宿主启动时跳过它并在
`GET /agents/load-errors` 里说明原因（`ENGINE_NAME_CLASH`），其余代理照常启动。

加载次序按可验证的目录执行器来源分组，携带旧执行器目录的Agent延后；不依赖入口两文件的文本能否识别完整Python定义。不携带旧执行器目录、通过包相对模块转导入或计算值声明的SoulRun Agent仍可先加载，实际执行器绑定继续由原SDK校验，不能放宽模块所有权冲突。

脚手架目录名必须匹配 `[A-Za-z][A-Za-z0-9_]{0,55}`，且不能使用保留名 `user`。目标目录已存在时，脚手架会拒绝覆盖。

模板标识以 `GET /templates` 列表为准，创建接口仅使用模板根目录中的真实直接子目录。实际复制的文件树必须由普通文件和目录组成；符号链接及 Windows junction/reparse 项不会作为模板材料。`.env` 和 `.env.*` 实例配置变体均不复制，生成的 `.env` 与 `.env.example` 使用公共默认模板。定制模板的普通资源和合法治理归档仍可保留。任意层级的 `.version_history/archive` 原始字节与摘要保持，不替换其中的历史 Agent 占位词；当前文件仍按新 Agent 名称实例化。

### 4.3 选择 LLM 后端

生成的 `.env` 默认启用 Claude，公开模板的 Claude 和 Codex 模型分别为 `claude-acp/claude-opus-5-5` 和 `codex-acp/gpt-6.2-sol`。当前入口在所选后端的模型变量缺失、为空或只含空白时使用对应的模板默认值。显式指定的模型 ID 优先。更新模板不会改写既有 Agent 配置。下例将后端切换到 Codex。

```env
# 仅允许一个后端为 true
CLAUDE_CLI=false
CODEX_CLI=true
OPENCODE_CLI=false
GEMINI_CLI=false

CODEX_MODEL=codex-acp/gpt-6.2-sol
```

其他示例模型：

```env
CLAUDE_MODEL=claude-acp/claude-opus-5-5
OPENCODE_MODEL=opencode-acp/opencode/claude-opus-5
GEMINI_MODEL=gemini-acp/gemini-3-flash-preview
```

模型是否可用由实际 CLI 与账号决定。公开模板不预设 Codex 沙箱、审批和网络权限。配置前请阅读第 10.2 节，并核对连接器实际接受的设置。

### 4.4 运行 Agent

以下入口按需选一个。Telegram 另需相应依赖、凭据与访问限制。

```bash
# 终端交互
soulbot run my_agent

# Web Dev UI；父目录中可放置多个 Agent
soulbot web --agents-dir . --no-telegram

# Telegram Bot
soulbot telegram my_agent
```

---

## 五、CLI 命令

| 命令 | 说明 |
|---|---|
| `soulbot run <agent_path>` | 终端交互模式 |
| `soulbot web --agents-dir <dir>` | Web Dev UI、API Server，可选 Telegram |
| `soulbot api-server --agents-dir <dir>` | 仅启动 API Server；后端能力与 Web 模式一致，不挂载 Dev UI |
| `soulbot telegram <agent_path>` | 单独启动 Telegram Bot |
| `soulbot create <name>` | 从模板创建 Agent |

查看子命令的真实参数：

```bash
soulbot web --help
soulbot create --help
```

本机自定义端口：

```bash
soulbot web --agents-dir examples/simple --host 127.0.0.1 --port 8080 --no-telegram
```

普通 `soulbot web` 默认提供已构建的静态 UI，且不会安装 npm 依赖。仅在独立开发副本中启用 `--frontend-watch` 或 `SOULBOT_FRONTEND_WATCH`。在独立 Python 环境中为该副本做 editable 安装，并使用独立的 Agent 目录、运行数据和端口。先运行 `npm --prefix frontend ci`，watcher 会使用本地 Vite，重建该副本的 `src/soulbot/server/static/`。需要显式关闭时使用 `--no-frontend-watch`。 以下以隔离副本自己的 `examples/simple` 为例，先确认端口 8081 空闲。

```bash
npm --prefix frontend ci
soulbot web --agents-dir examples/simple --port 8081 --frontend-watch --no-telegram
```

缺少前端依赖时 CLI 会提示，继续提供现有静态 UI。

Web UI 将请求型 `/run_sse`、持久 Run EventSource、历史和列表/detail GET 绑定到完整 `app_name + user_id + session_id` 与页面代际。切换只分离订阅者，后台任务仍由 `SessionRunManager` 拥有。完成内容直接读取已保存历史；活跃 Run 使用有界持久快照再接实时 SSE；特定缺失/失败历史才使用 Journal 恢复。显示不会重新执行模型或节点。迟到读取结果被身份及 epoch 复核丢弃；已发出的创建、删除、安装不因切页自动撤销，已提交 Event 仍归原 Session。

Session store 对列表、创建、单删和批量删除使用独立的单调 operation epoch，并同时校验当前 Agent。只比较 Agent 名称不足以处理 A -> B -> A；代际可以证明第一个 A 已失去提交权。Agent 被清空时 `clearSessions()` 也会递增代际，阻止在途列表重新填回无归属状态。批量删除通过全部结算后重新读取服务端列表，因此部分成功、部分失败不会把旧列表伪装成真实状态。所有动态路径段都先执行 `encodeURIComponent`。

会话侧栏和会话管理页首屏读取100项摘要，使用 Load more 继续加载。`GET /apps/{app_name}/users/{user_id}/sessions?limit=100&cursor=...` 返回 `{items, next_cursor}`，limit范围1–500；cursor只表示同App/user/Agent作用域的排序位置，不是授权令牌。按 `last_update_time/created_at/id` 稳定降序翻页，并发更新期间不提供快照一致性，UI按ID去重。不带分页参数仍返回原数组，兼容旧客户端；官方数据库摘要查询不加载/解码state或events。旧 `BaseSessionService.list_sessions` 仍返回完整state，自定义后端若只实现旧接口会使用兼容fallback，需实现摘要查询才能获得同等数据库读成本收益。

Telegram 控制：

```bash
# 有 TELEGRAM_BOT_TOKEN 时默认自动启动
soulbot web --agents-dir examples/simple --telegram
soulbot web --agents-dir examples/simple --no-telegram
```

绑定非回环地址前须先配置 `SOULBOT_API_KEY`。限制和示例见第九节。

`web` 与 `api-server` 使用同一套后端装配：Agent registry、SQLite Session/History、Schedule、Message、Heartbeat、EventBus、CommandExecutor 和 provider Session store。`api-server` 不是功能削减版，只是不挂载 Dev UI，也不会自动启动 Telegram。

---

## 六、Agent 开发

### 6.1 最简 Agent

```python
from soulbot.agents import LlmAgent

root_agent = LlmAgent(
    name="my_agent",
    model="codex-acp/gpt-6.2-sol",
    instruction="你是一个友好的助手。",
    include_contents="current_turn",
)
```

ACP CLI 通常维护自身会话记忆，因此推荐 `include_contents="current_turn"`，避免把完整历史重复发送给 CLI。需要完全由 SoulBot 管理上下文时，可使用默认值 `"default"`；无历史模式使用 `"none"`。该字段只接受这三个值，拼写错误会在 Agent 构造时失败，不会静默退化为无历史模式。

### 6.2 带工具的 Agent

工具参数的 nullable、required 和严格类型校验是三个独立概念；Pydantic 输入不承诺自动转换字符串数字。同步 worker 未结束时，非并发安全工具进入 `TOOL_EXECUTION_PENDING` 会停止 invocation，不继续调用模型、重试业务或宣称线程已被杀死。完整合同见[工具指南](docs/guide/01-function-call-guide.md#超时行为)。

下面的 Python 工具示例选用 Claude。Codex 的 AISP Host 路径还要求 `prompt_format="aisp_host"`、已核验的策略资产及工具声明，并由适配器报告所需的 HTTP MCP 和 `systemPrompt` 支持。切换前请核对[原生工具桥合同](docs/guide/03-acp-native-tool-bridge.md)。

还有一条独立的 [Codex 受限 SoulRun 调用路径](docs/guide/03-acp-native-tool-bridge.md#codex-soulrun-command)。
它要求网页请求已进入 SoulRun 执行流程，且最终没有工具声明。请先核对运行时注入的
`search_history` 和 Agent 转移工具。仅看 Agent 源码中有没有传 `tools` 无法判断走哪条路径。
不要为了切换路径而移除工具或放宽权限。

```python
from soulbot.agents import LlmAgent


def get_weather(city: str) -> dict:
    """获取城市天气。"""
    return {"city": city, "temp_c": 25, "condition": "sunny"}


def add(left: float, right: float) -> dict:
    """计算两个数字之和。"""
    return {"result": left + right}


root_agent = LlmAgent(
    name="tool_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="你可以查询天气和执行加法。",
    tools=[get_weather, add],
    include_contents="current_turn",
)
```

`FunctionTool` 自动推断：

- 函数名作为工具名
- docstring 第一行作为工具说明
- 普通、延迟求值和 `T | None` 类型标注转换为 JSON Schema
- 所有可解析的类型标注在调用前执行严格校验和构造
- `tool_context` 参数不会暴露给模型，而是由框架注入
- 同步函数在线程中执行，避免阻塞 Agent 所在的事件循环

`claude-acp/*` 的 Python 工具声明使用原生 Client MCP 通道。SoulBot 启动仅绑定
`127.0.0.1` 的进程内 MCP 服务，每个 ACP 物理连接使用独立随机 bearer token；
MCP 只捕获 Claude 选择的名称和参数，真正的函数执行仍回到上述 `LlmAgent` 工具循环。
因此 tool callback、严格参数校验、timeout、State 事务、Event 持久化和审计不会被
Claude Code 内部工具执行旁路。普通文本instruction通过受信任的ACP session metadata
追加到Claude Code system prompt；`prompt_format="aisp_host"`则只把稳定Host规则投影到
可信metadata，当前时间、SDK原始opening/blocks和typed用户内容留在单个AISP query。
JSON中的role不是原生ACP角色，SDK块中的用户内容不会因此升为system权限。没有声明
Python工具的Claude Agent同样使用对应策略路径，但不启动MCP注册。

Claude 的 `session/prompt` 是单条用户内容通道，不是可安全重放旧角色的多消息 API。
因此普通文本路径每轮只发送最新真实用户文本，AISP路径在current-turn query中保留
相应typed用户内容；不把旧`User:/Assistant:`标签历史冒充当前输入。跨轮记忆由provider
Session保存。动态instruction不
参与 pool key；同一物理池用 task-local 元数据隔离并发请求。Claude 不会把 resume 时
变化后的 append 策略应用到既有 conversation，所以策略变化会轮换 provider Session，
但不会创建另一套池。新 Session 不接收伪造的 `User:/Assistant:` 历史。工具结果轮先
保持原 Session 完成缓存结果领取，下一普通轮再轮换策略。

类型校验是调用前硬边界：标量、集合、字典、Pydantic 嵌套对象和可选值都按解析后的标注严格验证；例如字符串 `"3"` 不会静默转换成整数 `3`。不匹配的输入返回精简校验错误，目标函数不会被调用，原始敏感输入也不会写入错误结果。无法解析的应用自定义类型保持向后兼容，由目标函数自行处理。Agent 的 model/tool 前后回调可以是同步函数或异步函数；取消会继续向上传播，不能被并行工具的普通失败路径吞掉。

运行入口启用History service时，框架会为没有同名自定义工具的Agent幂等注入`search_history`。官方工具从当前`tool_context.session`绑定App和user，默认检索当前Agent；显式`agent`参数可选择同App、同用户的另一Agent历史，不限于当前Session。它不回退到其它App或Web/Telegram用户。第三方History缺少所需App能力时受控拒绝；Agent自定义同名工具仍优先，其授权边界由应用负责。

同一模型响应中的独立工具默认并行。框架会在工具 schema 中为没有同名业务参数的工具加入 `wait_for_previous: boolean`；模型把它设为 `true` 时，该调用等待此前波次全部完成，后续调用再进入新波次。`RunConfig.max_tool_calls_per_response=32` 与 invocation 共享的 `max_tool_calls=200` 会在创建协程前拒绝过大波次，`max_parallel_tool_calls=8` 再限制已接受调用的同时执行数，超出的调用留在当前波次等待执行槽。状态型或非并发安全工具应显式包装为 `FunctionTool(fn, parallel_safe=False)`，形成不可被模型绕过的硬屏障；`TransferToAgentTool` 已采用该策略。若业务函数本来就声明了 `wait_for_previous`，该参数仍归业务所有，不会被框架截获。

每个并行工具使用独立的 State 和事件列表快照。普通工具成功后的 delta 通过 internal 状态 Event 按 function-call 声明顺序提交；普通工具失败或超时前尚未形成 Event 的 State/actions 会被丢弃。`AgentTool` 已形成 child Event 的状态按下述委派契约处理。工具与 SOULBOT_CMD 返回值在进入 Event、Session 和下一轮模型上下文前先转换为严格 JSON；默认的 `RunConfig.max_tool_result_chars=40000` 限制单个结果的紧凑 JSON 字符数，超限时只保留有界首尾预览与原始长度，不把完整输出额外写入磁盘。设为 `0` 或 `None` 可关闭截断，但不关闭 JSON 安全归一化。

工具 deadline 超时会停止等待，并返回 `outcome_unknown: true`；这表示调用可能已开始，调用方不得据此自动重试非幂等工具。Python 无法安全强杀已启动的工作线程，该线程仍可能完成外部 I/O。SoulBot 会继续观察脱离调用方的同步 worker，隐私安全地记录迟到异常；若同步 wrapper 在调用方离开后才返回 coroutine/awaitable，该 awaitable 会被关闭或取消，不会在超时后启动第二阶段异步副作用，也不会产生未 await 警告。工具自身主动抛出的 `TimeoutError` 仍按普通工具失败处理，不会伪装成框架 deadline。同步工具仍应自行设置网络、文件和子进程超时，并设计幂等键或可核验的完成状态。

不要使用 `eval()` 实现面向模型输入的计算工具。即使删除 `__builtins__`，仍可能产生资源耗尽或复杂表达式风险；应使用显式运算、受限解析器或经过审查的计算库。

### 6.3 AISOP、AIAP 与 AISP 模板

`soulbot create` 生成的是可配置的 SoulRun Agent 框架骨架，初始 AIAP/AISP 索引为空；不需要手写或复制一段不完整的 `_dynamic_instruction()`，也不代表已经安装业务方案。

模板中的关键入口：

| 路径 | 作用 |
|---|---|
| `agent.py` | 解析 provider，把这一轮的事实交给 `soulrun(...)`，创建 `root_agent`（`engine_backend='soulrun'`） |
| `soulrun(...)`（已安装的 SoulRun 包） | 匹配程序或技能，准备执行引擎的这一轮；执行引擎 `soulrun_aiap` 在包里 |
| `prompt.aisp.aisop.json` | Host 内部总提示词；由 Python 读取、组装，不作为业务技能发现 |
| `aiap/*_aiap/main.aisop.json` | AIAP 包入口 |
| `aisp/*_aisp/aisp.aisop.json` | AISP 技能入口与 `aisp_contract` |
| `heartbeat.aisp.aisop.json` | Host 内部 Heartbeat 程序；默认 `recurring_tasks` 为空 |

`aiap/aiap_list.py` 与 `aisp/aisp_list.py` 默认扫描并输出清单，`--check` 只读核验生成文件，`--json` 写入索引。扫描跳过缺少入口文件的目录。现有入口的 JSON 若含重复键、非有限数值或语法错误，扫描会报错并保留已有索引。索引一致只说明发现信息匹配，请另行核对技能声明的资源。SoulRun 加载对应 Agent 的注册表且目录可写时会尝试刷新缺失的索引。安装包或技能时请复制完整目录。

SoulRun 执行 AISOP，并按已安装执行器的合同校验流程状态、节点转换和已绑定的人类待答门。只有执行器实际支持并绑定的机制才能执行相应的门或红线。请依据运行回执确认实际执行的检查、停止和人类处置结果，并单独核对原生工具的系统权限。多个专用候选同时匹配且用户未明确指定时，路由会列出候选并询问用户。

### 6.4 多 Agent 路由

```python
from soulbot.agents import LlmAgent

MODEL = "claude-acp/claude-opus-5-5"

billing = LlmAgent(
    name="billing",
    model=MODEL,
    description="处理账单问题",
    instruction="你是账单专员。",
    include_contents="current_turn",
)

tech = LlmAgent(
    name="tech",
    model=MODEL,
    description="处理技术问题",
    instruction="你是技术支持。",
    include_contents="current_turn",
)

root_agent = LlmAgent(
    name="router",
    model=MODEL,
    instruction="根据用户问题转移到合适的专员。",
    sub_agents=[billing, tech],
    include_contents="current_turn",
)
```

`sub_agents` 会自动注入框架保留的 `TransferToAgentTool`。`LlmAgent` 只允许转移到名称唯一、且 `parent_agent` 确认归属于当前 Agent 的直接子 Agent；深层同名 Agent、父 Agent、同级 Agent、自身和动态挂入但未归属的对象都不是合法目标。自定义工具写入无效 `transfer_to_agent` 时，框架会清除该控制动作，并生成不回显目标值的 `INVALID_AGENT_TRANSFER` Event，而不是静默结束或执行全树第一个同名对象。子 Agent 的 `description` 应具体到足以支持路由判断。

每个 Agent 实例只能出现在一棵 Agent 树的一个位置，`parent_agent` 由 `sub_agents` 构造过程管理，调用方不能直接注入。同一实例被重复使用、被第二个父级复用、子树包含环或已有不一致父指针时，整个父 Agent 构造会在挂接前原子失败，不会留下半挂接状态。工作流若要重复执行相同逻辑，应创建多个实例。`ParallelAgent` 与 `SequentialAgent` 为兼容既有工作流允许不同实例同层重名；`ParallelAgent` 只在内部 branch 段追加稳定的 `@1`、`@2` 后缀。树导航保留声明顺序 DFS 语义，并在后置错误修改形成环或共享实例时显式报错，不再递归溢出或无限追溯父链。

`sub_agents` 与 `parent_agent` 在构造完成后是只读树边，不支持运行中原地增删。每个实例的 `agent_path` 是从根开始的稳定路径；同级重名使用 `worker@1`、`worker@2` 等段。已知路径时使用 `find_agent_by_path(path)`；按名称审计全部候选时使用 `find_agents(name)`；要求唯一时使用 `resolve_agent(name)`，歧义会抛出包含安全候选路径的 `AmbiguousAgentNameError`。兼容 API `find_agent(name)` 仍返回声明顺序中的首个匹配，但重复名称会发出 `FutureWarning`，新代码不应依赖该行为。

运行时 Agent 名称必须以英文字母开头，最长 56 个字符，只能包含英文字母、数字、下划线和连字符；`.` 与 `@` 由层级 branch 编码保留，`user` 由终端用户 Event 作者保留。Web/API 创建的目录名规则更严格，不允许连字符。所有构造路径都会尽早拒绝歧义名称，避免 branch 祖先判断、事件作者和转移路由出现同名异义。

### 6.5 工作流 Agent

```python
from soulbot.agents import LlmAgent, SequentialAgent

MODEL = "codex-acp/gpt-6.2-sol"

analyzer = LlmAgent(
    name="analyzer",
    model=MODEL,
    instruction="分析用户输入并输出摘要。",
    output_key="analysis",
    include_contents="current_turn",
)

responder = LlmAgent(
    name="responder",
    model=MODEL,
    instruction="根据分析回复用户。\n分析：{analysis}",
    include_contents="current_turn",
)

root_agent = SequentialAgent(
    name="pipeline",
    sub_agents=[analyzer, responder],
)
```

其他工作流：

- `ParallelAgent`：并发执行子 Agent，并按分支实际产出顺序流式返回 Event。每个分支最多保留一个尚未被下游消费的 Event；快分支不等待慢分支结束。branch 会在父 branch 后追加，嵌套 Parallel 保留完整层级，同层重名子 Agent 使用稳定的 `@1`、`@2` 后缀。每个分支从进入 Parallel 时的 State 快照开始，兄弟分支看不到彼此尚未提交的写入；非 partial Event 携带该分支自上次提交后的 delta，Runner 按实际 Event 顺序提交。同一 key 因此采用可重放的后提交覆盖，失败分支在错误前尚未通过 Event 提交的写入会回滚。不要依赖 Parallel 内 Event 的固定声明顺序，应按 `event.branch` 或 `event.author` 归类。
- `LoopAgent`：循环执行，直到正整数 `max_iterations` 或子 Agent 发出 escalation。布尔值、字符串、浮点数、零和负数会在构造时失败；构造后的错误改写也会在第一个子 Agent 运行前失败。

Parallel 除了隔离 State 和 Event 历史，也为每个分支脱离复制 `RunConfig` 及其可变 `context`；分支不能改写兄弟分支或父调用的限制，但 invocation 内部 LLM 计数器仍按设计共享。分支产生的 `end_invocation` 会在对应 Event 被下游接受后传播到父 context，escalation 也会停止 Parallel；两者都会关闭尚未完成的兄弟分支。若直接消费者在 Event 处关闭生成器，父 State 与 `end_invocation` 会恢复到交付前，避免未接受 Event 留下提交假象。

每次顶层 Agent 进入运行前，框架会用对象 identity 验证整棵已挂接树；嵌套调用还会检查直接子边。构造后 `append` 未归属子 Agent、重复共享实例、父指针不一致或形成环时，工作流在任何子 Agent 或 callback 执行前 fail closed。动态改树不是受支持的热更新方式，应构造一棵完整新树并通过 Runner 原子替换。

`RunConfig.max_llm_calls=50`、`max_tool_calls=200` 是整次 invocation 的共享预算，不是每个 Parallel branch 或 AgentTool 各自重新获得的额度。单个模型响应最多通过 `max_tool_calls_per_response=32` 请求工具，单次 Parallel 最多通过 `max_parallel_branches=32` 建立分支；检查发生在创建协程或 task 之前。`max_parallel_tool_calls=8` 只限制已接受工具的同时执行数，不能替代前述总量上限。超限会抛出 `InvocationBudgetExceededError`，错误只包含资源类型、请求量、已消费量和上限，不包含工具参数。LLM 计数统计尝试次数；工具调用在调度前预留并按 consumed 记账，取消或 callback 短路不会重新获得一套预算。

`output_key` 会在最终事件交给调用方之前，把文本写入 live Session State 和该事件的 `state_delta`。因此 SQLite 等持久后端会在事件落库时同步保存它，后续 instruction 可通过 `{analysis}` 引用；即使流式消费者收到最终事件后立刻关闭生成器，也不会跳过这次状态更新。`before_agent_callback` 以最终文本短路时遵循同一契约；`after_agent_callback` 的附加内容不会覆盖已经保存的模型输出。

`instruction` 也可以是同步或异步 `InstructionProvider`。provider 接收 `ReadonlyContext`，可读取 `agent_name`、`session`、`state`、`run_config`、`user_id`、`branch` 和 `invocation_id`。框架提供的是深层脱离的 Session/Event/State、RunConfig 和 Agent 结构视图；对该视图的修改不会写回 live invocation。provider 必须返回 `str`，其他类型会产生明确 `TypeError`。

### 6.6 Callbacks

```python
from soulbot.agents import LlmAgent


def before_model(ctx, request):
    print("调用模型", request.model)
    return None


def after_model(ctx, response):
    print("模型返回")
    return None


root_agent = LlmAgent(
    name="agent",
    model="codex-acp/gpt-6.2-sol",
    instruction="你是一个助手。",
    before_model_callback=before_model,
    after_model_callback=after_model,
)
```

还支持 `before_agent_callback`、`after_agent_callback`、`on_model_error_callback`、`before_tool_callback` 和 `after_tool_callback`。这些 callback 可以是同步函数或异步函数。Agent callback 必须返回 `Content | None`，model callback 必须返回 `LlmResponse | None`，tool callback 的非 `None` 返回值作为工具结果；仅用于日志的 callback 不要意外返回表达式值。

`before_model_callback` 返回 `LlmResponse` 时跳过 provider，并把该响应送入与真实模型最终响应相同的 error、FunctionCall、SOULBOT CMD 和 final-text 分类流程。这个短路周期不会再运行 `after_model_callback`。provider 正常返回后，`after_model_callback` 的覆盖也进入同一分类流程。因此 callback 可以返回工具调用或结构化错误，不再限于终止文本。每个逻辑模型周期都会占用一次 invocation 级 `max_llm_calls`，包括完全由 before callback 生成 FunctionCall 的周期，以阻断 callback-only 无限循环。

Model callback 返回 partial 或空响应会产生 `INVALID_CALLBACK_RESPONSE`；返回错误类型会抛出明确 `TypeError`。callback 抛错、被取消或返回无效值时，框架会恢复 callback 进入前的 Session State、既有 pending delta 和 `end_invocation`，避免失败副作用附着到后续 Event。callback 返回结构化 error `LlmResponse` 则属于有效结果，会保留其 error code/message/details。成功 model callback 的 State 写入会先转移到带当前 invocation/branch 的 internal Event，再进入 provider 或响应分类；即使随后取消，也不会把无归属 pending delta 留给下一次调用。

每次模型请求都拥有深层脱离的 `Content/Part/FunctionCall/FunctionResponse` 和 `GenerateContentConfig`。before-model callback 与 adapter 可以按契约修改 request，但不能借共享引用改写 Session 历史 Event、嵌套工具参数或 Agent 的默认生成配置。provider/model callback 响应和 Agent callback 返回的 `Content` 在转成 Event 时也会再次深拷贝；扩展方随后复用或修改原响应对象，不会重写已经交付或持久化的 Event。

模型适配器必须遵守 `BaseLlm` 输出契约：非流式调用恰好产生一个 final `LlmResponse`；流式调用可先产生多个 `partial=True` 响应，但最终恰好产生一个 `partial=False` 响应。流式输出只有 partial 而没有 final 时产生 `INCOMPLETE_STREAM`；返回错误类型、非流式返回 partial、final 后再返回 partial，或返回多个 final 时产生并持久化 `INVALID_MODEL_RESPONSE`。框架不会静默采用“最后一个 final”掩盖适配器错误。

Agent、model 和 tool callback 接收窄 `CallbackContext`，而不是原始 `InvocationContext`。它只公开脱离的 Agent/Session/RunConfig/identity 视图、事务内可写 `state` 与布尔 `end_invocation`；访问 `session_service`、`artifact_service`、`event_bus`、`command_executor` 或其他未授予运行时句柄会抛出 `CapabilityUnavailableError`。兼容属性 `ctx.invocation_context` 只返回同一 facade，不会泄露原始 context。若 callback 只写 State 而返回 `None`，框架会生成无 content 的状态 Event，使 delta 仍能进入 Session 持久化；`before_agent_callback` 可设置 `ctx.end_invocation = True` 终止后续执行。State owner 只在该 Event 被 SessionService 接受后推进；若持久化被拒绝，live State 与 control 恢复到 callback 前。

每个工具调用及其 before/after callback 使用独立的 Session State 与 RunConfig 控制快照，并按 FunctionCall 声明顺序提交 delta。工具函数本体通过 `ToolContext` 获得 state、Event actions、Artifact 读写和受预算约束的嵌套 Event 能力；callback 不自动继承这些能力。`RunConfig.context` 中普通 JSON-like 值会递归复制，`agents_registry` 以只读成员快照暴露。`before_tool_callback` 返回固定结果时只跳过工具本体，`after_tool_callback` 仍会收到该结果并可统一审计或修改。工具或 after callback 失败时，未提交的工具与 callback State 一起回滚；已经保存成功的 Artifact 是外部事实，仍按 Artifact 契约保留版本记录。能力收窄只减少稳定扩展 API 的误用面，不是恶意 Python 代码的进程沙箱。

### 6.7 State 持久化与前缀

工具需要写入持久 State 时，声明 `tool_context` 参数：

```python
from soulbot.agents import LlmAgent, ToolContext


def remember_preference(value: str, tool_context: ToolContext) -> dict:
    """保存当前 Session 的偏好。"""
    tool_context.state["preference"] = value
    return {"saved": True}


root_agent = LlmAgent(
    name="memory_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="用户偏好：{preference}",
    tools=[remember_preference],
)
```

State key 前缀：

| 前缀 | 当前实现 |
|---|---|
| 无前缀 | 持久化到当前 Session |
| `user:` | 保留的作用域标签；内置后端仍只持久化到当前 Session，不提供跨 Session 共享 |
| `app:` | 保留的作用域标签；内置后端仍只持久化到当前 Session，不提供跨用户或跨 Session 共享 |
| `temp:` | 仅保留在当前进程中的 live `Session` 对象；不会写入 SQLite state 或事件 delta，重新加载或重启后消失 |

对 `session.state[...]` 或 `tool_context.state[...]` 的顶层赋值、删除以及嵌套 dict/list 原地修改都会在下一个非 partial 提交边界生成 State delta。`State` 构造输入、`to_dict()` 快照、提交结果和外部 Event delta 均断开可变引用，后续修改 live State 不会反向改写历史 Event。工具调用会为每个工具生成按 function-call 声明顺序排列的 internal 状态 Event，因此并行任务的完成先后不会改变同 key 的最终覆盖顺序。若调用方已为同一 key 显式提供 `event.actions.state_delta`，显式事件值优先；`temp:` key 在两条路径中都会从持久化数据移除。partial 流式片段不会单独冲刷 State，以免把尚未完成的轮次持久化为完成状态。

通过 `Runner` 执行自定义 `BaseAgent` 时，正常事件交给 SessionService 后即成为一个确认边界；Agent 在最后一次 `yield` 之后正常写入的 State 会进入额外的 `internal=True`、无 content 状态 Event。该事件会持久化和参与重放，但不会进入 `/run`、`/run_sse`、聊天历史或 `AGENT_RESPONSE`。Agent 抛错、被取消或尾部事件落库失败时，只回滚最近确认边界之后的写入；已经成功交付的事件状态保留。直接消费 `agent.run_async()` 而不提供 SessionService 不构成持久化协议，生产入口应使用 Runner。框架拥有 delta 的提交时机，业务代码不要直接调用内部 `State.commit_delta()` / `_peek_delta()`。

嵌套检测需要把已提交 State 保留为独立快照，并在提交边界按 key 比较，时间和内存成本随 State 大小线性增长。State 应保存小型、可序列化的控制数据；大文本、二进制数据和长期版本应使用 ArtifactService。本轮基准中，10,000 个顶层 key 的无变更检查约 2.2 ms、一次含嵌套变化的提交约 18.5 ms，具体结果随机器和数据形状变化。

`AgentTool`、普通工具 Context 和 Parallel 分支都获得独立 State 与深层脱离的 Event 历史。隔离代码可以修改自己的 Event/content/actions 或追加本地 Event，但不能改写父 Session 或兄弟分支；交给父 Session 的 AgentTool 审计 Event 仍是深复制且标记 `internal=True`。受 Runner 管理的调用会先经过 LlmAgent 与 Parallel/Sequential 等工作流协调器，最终只由 Runner 持久化一次；internal Event 不会进入 `/run`、`/run_sse`、CLI、AGENT_RESPONSE、聊天历史展示或父 LLM prompt，但仍保留在 Session 事件日志供审计与重放。直接调用 `AgentTool.run_async()` 时保留 SessionService 兼容提交路径。

工具和并行分支的隔离快照仍会按其可见 Event 数量产生复制成本，因此无限增长的 Session 账本不是低成本工具参数。模型 prompt 投影与审计账本已经分离：投影从账本尾部反向扫描，只保留预算内的完整 Turn，临时选择内存主要随所选窗口增长；原始 Event 继续追加并可用于审计和重放。长期运行仍应为持久 Session、Artifact 与本地数据库制定独立保留策略，prompt token 预算不等于磁盘 retention。

模型历史投影会先排除 internal、兄弟/后代 branch、partial 和空内容 Event；嵌套 branch 可读取 unbranched、祖先和本分支历史。`max_history_events=100` 是完整 user Turn 的目标值：若左边界切入较老 Turn，框架从下一个 user Event 开始；若切入当前 Turn，则向前扩到发起请求。随后 `max_history_tokens=256000` 对 system instruction、工具 schema 与所选历史应用保守估算硬预算。旧 Turn 按完整边界继续丢弃；当前 Turn 或固定输入本身超限时产生 `INVOCATION_BUDGET_EXCEEDED` Event，不静默截断 FunctionCall/FunctionResponse，也不修改持久历史；直接调用请求构建 API 时仍会抛出 `HistoryTokenBudgetExceededError`。provider/model estimator 不可用、返回非法值或抛错时自动使用确定性的保守 JSON/text estimator。两个设置均可用 `0`/`None` 显式禁用对应维度，但长会话不建议同时禁用。`synthetic` resume Event 有意保留给模型和执行引擎。

同一 invocation 的所有 AgentTool collector 共享 `RunConfig.max_nested_events=1000` 与 `max_nested_event_bytes=16777216` 两个硬预算。数量包括 delegated request 和 child 产生的每个非 partial 审计 Event；字节数按 Event 严格 JSON 的 UTF-8 长度计算，不可序列化值会拒绝。任一预算超限时只终止对应工具调用并向父 LLM返回有界错误，已接受 Event 仍按声明顺序提交。设为 `0` 或 `None` 可关闭对应限制。OTel 指标 `soulbot.agent_tool.internal_event.count`、`.bytes` 和 `.limit_exceeded` 只记录聚合数字和布尔结果，不记录名称、ID 或内容。

被委派 Agent 已经产出的非 partial Event 按 function-call 声明顺序提交；普通异常或工具 timeout 前已跨过 child Event 边界的 State 保留，尚未通过 Event 产出的写入回滚。若 Agent 在最后一次 `yield` 之后正常写入 State，框架追加无 content 的 internal 状态 Event。整个上层 invocation 被取消时，尚未交给 Runner 的工具波次作为未提交事务回滚。

`AgentTool(child, skip_summarization=True)` 会把经过 JSON 归一化和 `max_tool_result_chars` 限制的 child 结果直接作为父 Agent 的 final Event，不再发起一次父 LLM 总结调用。该 Event 同时保留 FunctionResponse 供审计，并附加可显示文本；`output_key`、Runner、历史服务和 EventBus 都按 final response 处理。默认值为 `False`，保持“child 结果回送父 LLM 再总结”的既有流程。

### 6.8 Artifact 版本与工具上下文

Runner 可注入一个 ArtifactService；未注入时 Context 的 Artifact 方法明确报错，不会静默把文件塞进 State：

```python
from soulbot.artifacts import InMemoryArtifactService

artifacts = InMemoryArtifactService()
runner = Runner(
    agent=agent,
    app_name="my_app",
    session_service=session_service,
    artifact_service=artifacts,
)

async def write_report(tool_context):
    version = await tool_context.save_artifact(
        "report.txt",
        b"result",
        content_type="text/plain",
        metadata={"kind": "report"},
    )
    previous = await tool_context.load_artifact("report.txt", version=version)
    return {"version": version, "size": len(previous or b"")}
```

`InMemoryArtifactService` 的首个版本为 `0`，后续保存单调递增；不带 `version` 的读取返回最新保留版本，`list_artifact_versions()` 返回当前仍在 LRU 中的版本。保存时 bytes-like 输入会复制为不可变 `bytes`，调用方后续修改原 bytearray 不会改变已保存内容。`save_artifact()` 成功后，Context 自动把 `name -> version` 写入 Event 的 `artifact_delta`。

Artifact 保存属于进程外或服务级副作用，不等同于 State 内存事务。工具在保存成功后普通报错或 timeout，已产生的版本及其 `artifact_delta` 会保留，而尚未成功提交的 State 与 transfer/escalate 等控制 action 回滚。整个 invocation 在该工具波次送达 Runner 前被取消时，仍可能留下无 Event 的 Artifact 版本；生产副作用需要业务幂等键或事务型 Artifact 后端，不能把 in-memory 版本记录误认为完整 resumability。

不要把 `user:` 或 `app:` 当作已经实现的共享存储。真正的跨 Session 共享需要独立的数据模型、所有者主键、并发控制、迁移和删除接口；在这些契约落地前，业务应使用显式数据库或服务。

---

## 七、Telegram Bot

### 7.1 安装与配置

```bash
python -m pip install -e ".[telegram,sqlite]"
```

1. 在 Telegram 中打开 `@BotFather`。
2. 发送 `/newbot` 并创建 Bot。
3. 将 Token 和允许使用 Bot 的用户 ID 写入该代理的私有 `.env`。单独运行 `soulbot telegram` 时，启动检查从进程环境或该代理目录读取 Token。若已单独轮询同一 Bot，启动 Web 时加 `--no-telegram`，避免两个进程争用。

```env
TELEGRAM_BOT_TOKEN=your-token

# 填写逗号分隔的正整数用户 ID 允许名单
TELEGRAM_ALLOWED_USER_IDS=123456789

# 单用户私有 Bot 可与 Web 共享身份；要求白名单恰好只有一个 ID
SOULBOT_TELEGRAM_SHARED_USER=true

# 临时路由缓存上限；持久 Session 不受驱逐影响
SOULBOT_TELEGRAM_MAX_TRACKED_USERS=10000
```

请将真实 Token 保存在私有配置中。允许名单为空时，Bot 默认拒绝请求。确需提供公开 Bot 时，可显式设置 `TELEGRAM_ALLOW_ALL_USERS=true`。非空允许名单始终优先。共享用户模式只适用于单一 owner：Web 与 Telegram 共享用户身份，但 Session 列表、编号切换和自动恢复仍按当前 Agent 分类；切换 Agent 不会携带上一 Agent 的当前 Session。

### 7.2 运行

```bash
# 单独运行
soulbot telegram examples/simple/Soul_Agent

# Web 与 Telegram 同时运行
soulbot web --agents-dir examples/simple
```

### 7.3 Bot 命令

| 命令 | 说明 |
|---|---|
| `/start` | 显示当前 Agent 信息 |
| `/help` | 显示当前模式下的全部可用命令 |
| `/clear` | 保留旧 Session 并开始新 Session |
| `/history` | 查看当前 Session 历史 |
| `/sessions [page]` | 列出当前 Agent 的会话，每页 20 条 |
| `/new` | 创建新 Session |
| `/session <number>` | 切换 Session |
| `/load_history` | 将近期历史导入当前 Session |
| `/agents` | 多 Agent 模式下显示选择按钮 |
| `/agent <name>` | 多 Agent 模式下切换到指定 Agent |

### 7.4 行为说明

- 使用长轮询接收消息，由 `SessionRunManager` 以 `RunConfig(streaming=True)` 发起流式运行。
- ACP 内容按原始顺序增量投递，不过滤、不重排；命令与管理回复使用 Telegram HTML
- 使用编辑消息实现约 5 秒粒度的增量输出，遇到 Telegram rate limit 时按服务端完整 `retry_after` 退避，不截短后提前重试
- 长内容按保守阈值切分，避免超过 Telegram 的 4096 字符限制
- 长 Agent 执行由共享 `SessionRunManager` 的后台 task 承载；PTB 只是按 durable cursor 订阅和编辑消息，因此 Telegram 断开或 Flood Control 不会取消 Runner，也不会阻塞 Web 订阅者
- `/history` 只读取当前 Session 的正式 Session Event；正在生成的公开内容由 Run Journal 保存，Web 可在切回该 Session 后继续重放，但不会伪装成已完成历史
- 多 Agent 模式支持 InlineKeyboard 切换，并在重启后恢复上次活动 Agent
- 后台模式在 PTB `post_init`（包含 Bot API 初始化）完成后才报告启动成功；构建、认证或 polling 初始化失败会同步返回启动方
- 流式生产与 Telegram 投递使用结构化并发；普通编辑、发送或限流故障只重试投递，不取消 Runner/ACP，应用关闭和用户取消仍会停止两侧
- Telegram 报 `Conflict` 表示同一 Bot Token 正被另一个进程或服务长轮询；当前 bridge 只记录一次可操作错误并停止 Telegram 子服务，Web 继续运行。停止重复轮询者后重启 SoulBot；并行测试实例应使用 `--no-telegram`
- Web 热重载会在下一 turn 使用共享 registry 中的新 Agent；当前正在执行的 turn 保持原实例不变

默认 SoulBot 身份按 Telegram **用户**隔离（`telegram:<user-id>`），不是按 chat 隔离；同一账号在私聊与群组之间会延续同一 Session 选择，并把计划结果投递到该用户最近活动的 chat。需要 chat 级隔离的部署应在引入明确迁移和投递契约后再改变身份键，不能只改缓存字段。

---

## 八、定时任务与 Heartbeat

SoulBot 解析模型输出中的调度指令，如 `<!--SOULBOT_CMD:{"service":"schedule","action":"list"}-->`。指令仍属于消息文本，不要写入密钥。详见 [CMD 指南](docs/guide/02-soulbot-cmd-guide.md)。

命令体必须是严格 JSON：重复 object key、`NaN`、`Infinity` 和 `-Infinity` 都会被拒绝，不能依赖 Python JSON 解析器的宽松扩展。标准入口为内置服务限制可调用的 action。注册自定义服务时应显式传入最小 `actions` 集合，省略时兼容路径可调用服务的公开方法。`timeout` 只接受大于零的有限数字，且在创建 action coroutine 之前完成校验。同步 action 会在线程池中运行，异步 action 直接 await，二者受同一调用超时约束；但线程超时不能强制终止已经运行的同步函数，因此 deadline 超时结果包含 `outcome_unknown: true`，调用方不得自动重试非幂等 action。同步 action 的迟到异常和 awaitable 使用与 FunctionTool 相同的观察、脱敏和处置路径；action 自身抛出的 `TimeoutError` 保留为普通 action 失败，不与 CommandExecutor deadline 混淆。具有外部副作用的 action 仍应自行设置 I/O 超时并设计幂等键或可核验的完成状态。

- `OnceTrigger`：执行一次
- `IntervalTrigger`：注册后首次立即执行，之后按 `seconds`/`minutes`/`hours` 间隔执行
- `CronTrigger` 支持 `minute`、`hour`、`day_of_week` 字段。默认或指定 `timezone="local"` 时按服务器本地时间执行。需固定业务时区时，显式设置 IANA 名称，如 `timezone="America/New_York"`。不接受任意 crontab 表达式。
- 支持 `from_agent` 与 `to_agent` 跨 Agent 调度
- 调度结果通过 `schedule.executed` EventBus 事件回传
- `heartbeat.aisp.aisop.json` 定义 Agent 的 Heartbeat 蓝图

标准心跳文件位于 Agent 根目录，使用 AISP 两角色结构、实际 `aisp_contract`、流程和 functions；它是 Host 私有资产，不加入 `aisp/*_aisp/aisp.aisop.json` 业务索引。心跳仍直接读取这份程序，不准备 SoulRun 执行轮，也不增加执行器或第二次模型调用。返回值继续使用原来的 `[heartbeat:skip]` 或任务结果文本，不是新的 JSON 结果信封。

每次心跳都活读文件。新文件 `heartbeat.aisp.aisop.json` 优先；只有新文件确实不存在时，才完整兼容旧 `heartbeat.aisop.json`。新文件损坏、不可读或是断链时不会回退旧文件。两文件同时存在时只用新文件，不合并任务；不要把空的新模板直接放到已有自定义旧文件旁，否则会遮蔽旧任务。已有自定义旧程序应继续使用兼容路径，或另做保全全部任务、functions、system_prompt 及扩展字段的显式迁移，不能只抽取任务数组。

新 Scaffold 只生成新标准文件。仅完整匹配已审计标准文档的空心跳，才由 Host 快跳为0模型调用；任务、规则、函数、未知字段或 JSON 流程入口顺序发生改变，均不享受这项快跳。改名不会改变 `hb_<agent>` 种子、`aisop="heartbeat"` 逻辑名、cron、暂停/取消状态或已有数据库记录。

Heartbeat 使用内部机器身份 `__soulbot_heartbeat__` 和 `heartbeat_<agent>` 专属 Session。它不会查找最近活跃的 Web、Telegram 或 CLI 用户 Session；由于 ACP provider session 同时按 Agent 与用户身份分区，这一边界也阻止每日唤醒恢复普通用户尚未完成的 CLI 对话。用户创建的普通 schedule 和 Agent Message 仍按 `origin_user` 返回目标 Agent 的最近 Session。Heartbeat 如果没有产生非空 final response 会记为 `HeartbeatNoFinalResponseError`，不会再把空结果写成一次成功的心跳历史。

`CronScheduler` 的 job 默认总时限是 300 秒。它约束的是任务触发后的完整 callback，包括 Session 查找、Agent/ACP 调用、工具执行和收尾；`SOULBOT_CMD` 中的 `timeout` 只约束“创建/修改调度命令”本身，不会扩大未来 job 的 300 秒执行时限。单纯放大该阈值不能修复会话串用，反而会让误恢复的旧任务运行更久。

异步 cron job 超时会取消其 coroutine；同步 job 在线程中运行，Python 无法强制终止已经开始的线程。同步 job 超时时，SoulBot 会报告失败并在 `cron.job.failed` 中标记 `outcome_unknown: true`。无论等待方因超时、scheduler 停止、删除或替换而结束，SoulBot 都会继续保留该 job ID 的并发保护，直到真实 worker 退出；重新添加同 ID job 也不能绕过这层保护。`CronScheduler.get_stats()` 的 `sync_workers` 与 `detached_sync_workers` 可用于观察仍在执行和已脱离原调用方的同步 worker。非幂等任务仍必须使用幂等键和可核验的完成状态；该保护防止并发重入，不等于强制取消外部副作用。

Web/Telegram 运行时的数据默认写入：

```text
<agents-dir>/data/soulbot_schedules.db  # 调度任务
<agents-dir>/data/heartbeat.db          # Heartbeat 执行历史
<agents-dir>/data/soulbot_runs.db       # Web/Telegram Session Run Event 日志
```

旧版 `.soulbot_schedules.json` 会迁移到 SQLite，迁移完成后保留备份。Schedule 的 trigger、AISOP 和 task 使用严格 JSON 持久化，组合负载上限为 1 MiB；ID 只接受有界 URL-safe 字符。恢复列表会隔离单条损坏记录，避免一条坏数据阻止其余任务恢复。不要在服务运行时直接修改 SQLite 文件；应通过命令、API 或 Web UI 管理任务。

Schedule 与 Agent Message 会在创建时提取并持久化一个内部 W3C trace carrier，使延迟执行继续原始 trace。carrier 仅允许 `traceparent`、`tracestate`、`baggage` 三个 ASCII 字符串字段，总上限 8 KiB；它不出现在 list/get/API 的公共结果中。不要把个人信息、凭据或业务正文写入 baggage。

---

## 九、Web Dev UI 与 API

```bash
soulbot web --agents-dir examples/simple --no-telegram
# 浏览器打开 http://127.0.0.1:2026
```

主要功能：

- 经过 DOMPurify 清洗的 Markdown/HTML 渲染与限制性 CSP
- SSE 流式输出、Agent 切换和 Session 管理
- AIAP/AISP Store 浏览、下载、版本比较、安装与卸载
- Schedule、Message、Heartbeat 与 Observability 视图
- Agent 创建、环境配置与热重载

### 9.1 远程绑定

默认只在本机试用。绑定 `0.0.0.0` 或其他非回环地址须先设置 `SOULBOT_API_KEY`（32 至 4096 个字符，不含空白或控制字符）。下例只为当前终端生成临时密钥，不在已配置的服务终端执行。远程访问还需限制来源并保护传输，不要在 URL 或日志中传递密钥。

PowerShell：

```powershell
$env:SOULBOT_API_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(32))")
soulbot web --agents-dir examples/simple --host 0.0.0.0 --no-telegram
```

macOS/Linux：

```bash
export SOULBOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
soulbot web --agents-dir examples/simple --host 0.0.0.0 --no-telegram
```

在本机生成随机密钥，将需要留存的值保存在私有密钥管理位置。请勿把实际值写入公开示例或版本控制。浏览器 HTTP Basic 用户名为 `soulbot`，密码为该密钥。API 客户端可发送以下请求头。

```text
Authorization: Bearer <key>
X-SoulBot-API-Key: <key>
```

默认 CORS 只允许回环来源。仅为明确可信的来源设置 `SOULBOT_CORS_ORIGINS`。HTTP 请求体上限为 1 MiB。

已知回环监听对所有 HTTP 方法校验 `Host`：默认接受绑定地址或 `localhost`，端口必须与监听一致（IPv6 地址使用方括号）。反向代理若保留公开域名，应显式设置 `SOULBOT_ALLOWED_HOSTS=bot.example.com:443`；多个 authority 以逗号分隔，只接受精确名称，不接受 URL、通配符或转发头。请求 Host 缺少端口时按 ASGI scheme 解释为 HTTP 80 / HTTPS 443，代理需正确配置服务器信任的 scheme（Host 校验本身不读取转发头）。配置名单省略端口则表示信任该明确主机名的任意端口，建议写完整端口。显式列表会替换默认本机名单，需同时允许直接本机访问时应一并列出。非回环绑定在未配置该列表时保留原 API key/CORS 合同；该深防不替代认证，也不把 CORS 来源自动当成服务 Host。
API Key、Basic和Bearer是认证方式，不是传输加密。跨不可信网络应在受控TLS入口后部署，
不要把明文HTTP上的强Key等同于凭据传输安全。

### 9.2 主要 API 端点

启用鉴权时，请用已授权的客户端读取 `/openapi.json`，不要把密钥写进地址。
`/docs` 的交互界面依赖脚本，可能被默认的内容安全策略拦截。遇到空白页面时先检查
`/openapi.json` 的响应和浏览器控制台。下面列出常用入口。

| 路由 | 方法 | 说明 |
|---|---|---|
| `/health` | GET | 健康检查 |
| `/version` | GET | SoulBot 版本 |
| `/list-apps` | GET | 列出 Agent |
| `/apps/{name}` | GET | Agent 详情 |
| `/run` | POST | 同步执行 |
| `/run_sse` | POST | SSE 流式执行 |
| `/runs` | POST | 创建持久 Session Run（`202`） |
| `/apps/{app}/users/{user}/sessions/{session}/active-run` | GET | 查询 Session 活跃 Run |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/snapshot` | GET | 有界持久快照及本次提交高水位 |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/events` | GET | 按游标重放/跟随 Run Event |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/cancel` | POST | 显式取消 Run |
| `/apps/{app}/users/{user}/sessions/{session}/events/stream` | GET | 按完整会话身份订阅事件流 |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs` | GET | 查看该会话的引擎记录 |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs/{cache}/view` | GET | 按所选记录查看引擎进度 |
| `/aiap-store/programs` | GET | 远程 AIAP 清单与本地版本 |
| `/aisp-store/skills` | GET | 远程 AISP 清单与本地版本 |
| `/agents/{name}/aisops` | GET | Agent 本地 AISOP 清单 |
| `/aisop-library` | GET | 本地 AIAP/AISOP 库清单 |
| `/agents/{name}/aisps` | GET | Agent 已挂载的 AISP |
| `/aisp-library` | GET | 本地 AISP 库清单 |
| `/schedule/list` | GET | 调度任务 |
| `/message/health` | GET | Agent 消息队列状态快照 |
| `/observability/health` | GET | 不暴露绝对路径的遥测状态 |
| `/observability/traces` | GET | 隐私过滤后的 trace 摘要 |
| `/observability/acp-pools` | GET | 白名单过滤后的 ACP 池状态与策略 |
| `/observability/session-runs` | GET | 不含 Session 身份或内容的 Run Journal 指标 |

<a id="engine-history"></a>

**网页上看不到执行进度时**

1. 先查 `/health` 和 `/version`，再核对 `/list-apps` 和 `/agents/load-errors`。服务能响应不等于 Agent 已加载，也不能证明模型已登录。
2. 聊天请求是否完成，看对应的 Session Run 快照和事件。查看程序执行步骤才用 `engine/runs`。两套标识不能互换，一条聊天也不一定运行程序。
3. 引擎列表默认返回最近 20 条。已核实归属的新会话尚无引擎目录时，返回 `200` 和 `[]` 是正常结果，查询不会替它创建目录。空列表不能说明任务成功或失败。
4. 用所选行的 `cache_name` 填写路径，随查询带上该行提供的 `source_id` 和 `trace_id`。详情 `404` 表示没有匹配项，`409` 表示不能唯一确定记录。回到原会话刷新列表；不要猜目录、改用其他用户或重发原业务。

Store 内容、Python 工具和 Plugin 可能以 SoulBot 进程权限执行本地代码，只应安装经过审查的可信内容。

四个本地 AISOP/AISP 列表端点继续返回兼容的 JSON 数组，同时通过响应头报告扫描完整性：`X-SoulBot-Scan-Metadata-Version: 1`、`X-SoulBot-Scan-Truncated: true|false`，以及发生截断时的 `X-SoulBot-Scan-Truncation-Reasons`。原因可能包括 `entry-count-limit`、`file-count-limit`、`file-size-limit` 或 `cumulative-byte-limit`。跨源浏览器客户端可读取这些已暴露的 CORS 响应头；自动化安装或审计不得把 `truncated: true` 的列表当成完整库存。

Session 不是仅由 `session_id` 标识，而是由持久化的 `cli_name（app_name）+ user_id + session_id` 共同标识。读取、删除和订阅事件时必须携带完整身份；`agent_name/last_agent` 不是数据库主键，但 Web 与 Telegram 的正常列表和选择入口按当前 Agent 分类。Telegram 切换 Agent 时会释放上一 Agent 的当前 Session 选择，再恢复目标 Agent 自己最近的 Session，避免把一个 Session 隐式带到另一个 Agent。HTTP 写入口会在持久化或执行前拒绝 user/session ID 中的 `/`；其他合法可打印字符仍可在百分号编码后读取和删除，避免用过宽字符白名单破坏已有兼容性。

HTTP请求体的`app_name`和上述路由的`{app}`通常填写已注册Agent名（如`Soul_Agent`）；
服务先选择该Runner，再用`cli_name`解析实际持久App。不要把内部`default_cli`直接当作
已注册Agent调用。直接SDK使用`Runner.app_name`/`Session.app_name`时则指实际持久化命名空间。

同一进程内，指向同一SQLite路径的多个Session service按完整身份共享跨事件循环的轮次锁。提交Session Event时，后端在`BEGIN IMMEDIATE`中重读durable state并只合并当前事件delta，避免旧快照相互覆盖。`SessionRunManager`另用短生命周期fence及数据库唯一约束协调Run注册/Session删除，不占用Runner的长任务锁。文件SQLite的fence以已打开数据库身份和OS条带锁跨Manager、loop及进程协调；内存Store只有本进程协调。它不提供跨进程实时通知：另一存活runtime的活跃Run只允许读已提交快照，实时订阅和取消返回`RUN_OWNED_BY_OTHER_INSTANCE`。重复活跃Run注册返回`409 SESSION_RUN_ACTIVE`；不得把跨进程fence理解为完整模型轮次的分布式锁。

`/run`、`/run_sse` 与 `/runs` 都把 Runner 生命周期交给 `SessionRunManager`；HTTP/Telegram 订阅断开不会关闭 Runner。Manager 先提交 `STARTING`，进入 Runner 后标记 `RUNNING`，每个公开 Event 以原始 `model_dump_json()` 字节提交后才通知订阅者，最后按真实 final Event 收束终态。`RunConfig` 的 LLM/工具总数、单响应工具数、并行分支/工具数、nested Event 数量/字节、历史事件/token、消息长度、工具结果上限和 timeout 只接受有限、合法的数值，布尔值、数字字符串、`NaN` 与无穷值会在执行前拒绝；非零 `max_tool_result_chars` 至少为 256。Agent 已被热删除或输入超过限制时，不会留下空 Session。

ACP 自动续跑不会重建 InvocationContext，因此不能重置 `max_llm_calls` 或更换 invocation ID。每次 `ACP_CRASH` 以去除原始错误详情的 internal Event 留在 Session；达到零进度熔断、自动续跑上限或 LLM 调用上限时，Runner 生成的终止 Event 也会持久化并按普通 final response 进入 EventBus 与历史。内部注入的“继续执行任务”标记为 `synthetic=True`：模型和执行引擎可见，但 Web、Telegram、AGENT_RESPONSE 和人类历史不会把它冒充成用户输入。`synthetic` 是展示来源标记，不是权限或保密边界。

ACP `session/update` 中的非文本活动以前只用于 soulacp 的 stream inactivity 计时，Web UI 无法区分“正在执行工具”和“完全失联”。现在 ACPLlm 只把 allowlist 内的 `tool_call[_update]`、`plan[_update]`、`thought/reasoning[_update]` 以及标准 `agent_thought_chunk` 映射为 `ExecutionActivity`，每个类别各自最多每 5 秒向下游发出一次，交替类别不能绕过限流。活动事件只含 `kind + update_type`，不携带命令、路径、参数、计划正文、thought 正文或完整 Provider payload；Runner 不持久化 partial activity。typed message、typed thought 和脱敏 activity 进入同一个按接收顺序写入的请求级 FIFO，SoulACP 的请求/响应上限负责总体边界；取消时 query stream 仍先于 pool 释放关闭。

`SHOW_THOUGHTS` 是 Agent 构造时冻结的本地披露策略，运行时和新 Agent 模板均默认 `true`。兼容的近期 Claude Session 在 Provider 策略允许时独立请求 `thinking.display=summarized`，该获取策略不再随本地显示值切换，因此 `true` 与 `false` 可以安全复用相同的 reasoning-summary pool discriminator。Codex 是否产生标准 thought 由其 ACP 实现决定。该参数不改变 reasoning effort，也不保证降低计算成本；`MAX_THINKING_TOKENS=0` 或明确关闭 adaptive thinking 时仍优先禁止对应推理请求。

`SHOW_THOUGHTS=true` 时，标准 `agent_message_chunk`、`agent_thought_chunk` 与兼容 message 更新仍按同一个 callback/FIFO 接收顺序进入普通 `Content` partial 流。`false` 时，SoulBot 只根据协议来源标签丢弃严格解析成功的 `agent_thought_chunk`，并且必须在公开 partial、最终累计 `Content` 和新 Session SQLite 之前完成；message 文本不执行 `strip`、翻译、摘要、标签注入、重新分段、截断、L2 删除或 Markdown 重写。没有 typed callback 的兼容客户端全部视为 message，禁止通过 `Thinking:`、语言、Markdown 或正则猜测。内容为空的 `reasoning` activity 仍可显示运行状态。旧版 `ProviderReasoningDelta` Event 结构仅为已有 Session 和自定义非 ACP Model 的兼容类型；当前 ACP 主链不再生成它。

Web 在请求开始时创建唯一回复对象，随后仅执行原文追加；切回 Session 时使用同一 reducer 重放 Run Journal，Session History 中已由同一 invocation 固化的 Agent Event 会被排除，避免双份内容。final 累计快照只做传输级重复前缀消除，不产生第二个回复框。Telegram 使用纯文本持续编辑同一条消息，不插入 Agent 名称、工具摘要或错误的 HTML 转换；只有超过 Telegram 单条消息硬限制时才固定切片，拼接所有物理消息可无损还原 ACP 原文。非文本 tool/plan/activity 是控制数据，不被 Python 伪造成聊天文字。

Web UI 状态条显示当前活动、轮次已用时间和距离最近活动的时间，并提供 **Stop**。已知 Run ID 的 Stop 请求失败后，页面保留正文及错误提示并断开本地观察，提供显式“重试停止”，只再次取消原 Run。切换 Agent/Session、离开页面或新 Send 会使该入口失效；没有自动重试、自动重新观察或执行重放。页面切换或 SSE 断开只 detach；Stop 才调用 Run cancel API，Manager 再取消 Runner/模型生成器并触发 soulacp 的取消流程。取消是 best-effort 终止，不是事务回滚：已经落盘或已经到达外部系统的副作用仍可能存在。前端按后端 `Event.is_final_response()` 的公开响应语义判断回复的最终呈现，不用它代替 Run 终态；partial activity、partial text 和 non-partial tool 中间事件都不算 final。Runner 若没有 final Event 就结束，Manager 会持久化 `RUN_ENDED_WITHOUT_FINAL` 失败 Event，不把“有活动”或“调用过工具”误判为“已完成”。

观察流中断不等于 Run 已结束。状态查询不可用时，页面保留已收到正文及原 Run 控制目标，显示“运行状态未确认”，保留 Stop 并禁用 Send。“恢复观察”只显式查询并附着原 Run，不启动新执行；可靠终态才退休控制目标。切换 Agent/Session 或离页仍使旧观察归属失效，有界自动重连不扩大为无限重试。隐藏 Chat 页的延迟初始化不会创建或选择 Session；重新进入尚未完成初始化的页面时，由新激活继续。

`ACP_OUTCOME_UNKNOWN` 表示请求可能已开始或产生部分写入，禁止自动重放及跨 Provider fallback；应先检查持久状态，再在同一 Session 继续。`ACP_CRASH` 才进入 Runner 有界恢复。活动和模型自报不证明业务完成。ACP 文本按原始 chunk 顺序转发；Host 可独立发布已核验而漏发的 Engine canonical 引用，不生成业务内容、不改写或清空 ACP 缓冲。两种来源须分开核验，见[前端交付边界](frontend/README.md)。

Provider Session映射按`App + Agent + user + SoulBot Session`分区；官方新Session还带独立`lifecycle_id` UUID形成v3 owner，删除后同ID重建不会恢复旧代Provider上下文。旧持久行空代次保持v2，不猜测迁移；明确带App的新请求不降级到无App的v1或更旧`Agent:user`键。Store owner是无原始身份文本的版本化摘要，不是对低熵身份的匿名性保证；直接ACP旧调用省略App/代次仍属兼容边界，自定义Session service须持久化代次。连接池可共享，同一Provider session_id的并发访问仍串行，不能把物理pool相同当成会话共享。`ACP_POOL_ACQUIRE_TIMEOUT`保留兼容错误码，结构化详情将争用标为`wait_reason=session_contention`，硬上限耗尽标为`wait_reason=physical_capacity`，均为`request_may_have_started=false`。有空闲容量仍超时时先核归属与争用，而非直接放大池或timeout。

通用瘦身工具默认不会删除 `.execution_cache`、`.pipeline_cache`、`.version_history` 或 `.evolution_snapshot`。这些目录分别可能包含未完成流水线的恢复状态、阶段证据、版本治理历史和审计快照，不能仅凭“被 Git 忽略”推断为可再生缓存。唯一的受控例外是显式 `--include-execution-temp`：它只选择 `_index.status=completed`、`current_node=null` 的执行缓存直属 `_tmp_*`/`*.tmp` 文件，仍保留 `_index.json`、节点 JSON 和全部进行中缓存。需要缩减正式证据目录时，必须由理解引用关系、完成状态和保留策略的专用归档流程处理。

Agent 创建、删除与热重载在进程内串行执行。磁盘 scaffold/load 和模块构造在线程中完成，只有新 Runner 构造成功后才原子发布 registry；请求取消也会等待磁盘与 registry 收敛到一致状态再释放变更锁。创建失败会同时回滚 scaffold、Agent 环境缓存与私有导入模块；删除和重载只清理该 Agent 的精确模块命名空间，相似名称不会互相驱逐。Agent 目录及其 `.env` 不得是符号链接。当前模块导入仍会短暂覆盖进程级环境变量，因此互不信任或需要强环境隔离的 Agent 应分进程部署。

Web UI 的 Agent 列表、CLI identity 和详情缓存具有独立请求代际。旧列表或旧 CLI 响应不能覆盖新请求，删除会使同名详情的在途响应失效，空列表会同时清除 `soulbot:lastAgent`。Agent 设置页把 AIAP/AISP、`.env` 保存、重新读取和热重载绑定到捕获的 Agent 名称与页面代际；切换路由或卸载页面后，旧响应可以完成网络 I/O，但不能写入新 Agent 的界面。单个 Agent 详情在列表与读取之间消失时，页面保留其余可用 Agent 并显示警告，不会永久停留在 Loading。

Message 与 Schedule 页面同样使用 latest-start-wins 请求代际：较早开始、较晚结束的刷新不能覆盖新列表，页面卸载会使全部在途结果失去提交权。取消接口返回的确定状态会先写入当前列表，再执行可选刷新；若刷新失败，页面保留“已取消/已完成”的服务端已知事实并显示非破坏性错误，而不是清空整张表。重复取消会被同一条目级 in-flight 集合阻止。

Observability 页面分别管理 trace 列表代际和 span 选择代际。快速选择 trace A 后再选择 B 时，A 的迟到 spans 会被丢弃；筛选、手动刷新和自动刷新也不能互相回写旧列表。trace 与 health 请求独立结算，health 暂时失败不会丢弃成功返回的 traces；选中 trace 从新列表消失时，界面会选择仍存在的第一项或清空详情。5 秒轮询在已有列表请求运行时跳过该 tick，页面卸载会同时失效列表、详情和计时器。

AIAP/AISP Store 目录结果属于 `protocol + repository + generation`。切换仓库或协议会使旧目录立即失去提交权，并为当前组合重新读取服务端；因此 repo A 的迟到 programs/skills 不能出现在 repo B 下，从 AISP 切回 AIAP 也不会复用另一仓库的旧列表。下载和安装状态使用 `protocol + repository + package` 组合键，同名包在不同仓库之间不会共享“下载中”“完成”或“已安装”状态；页面卸载会清除临时状态计时器并失效全部目录请求。

所有 Web UI JSON 请求经过统一 API helper。调用方 header 与默认 `Content-Type` 合并，带 body 的请求不会因 `Authorization` 等自定义 header 丢失 JSON 类型；成功的空 body、HTTP 204/205 返回 `undefined`，错误正文最多保留 2 KiB，成功但非 JSON 的响应转换为稳定错误。业务调用仍应按返回类型判断是否允许空值，不能把空响应自动解释为业务成功对象。

Web `.env` 编辑接口最多读取或写入 10,000 bytes，只接受 UTF-8 普通文件。读取使用不跟随最终链接的受限打开，并在打开后复核文件身份与 Agent root 归属；超限、非法 UTF-8、symlink、Windows reparse point 或检查期换文件都会被拒绝。返回内容会脱敏，但这不是多租户密钥保险库；生产密钥仍应由进程环境或专用 secret manager 注入。

---

## 十、环境变量参考

Web/API 宿主保留进程环境中已有的值，再从 `--agents-dir` 下的共享 `.env` 和可验证的
SoulBot 仓库根 `.env` 依次补齐。会话 Run 保留和遥测按宿主设置。Agent 加载器合并共享配置与
各自的 `.env`，导入时应用覆盖，完成后恢复宿主环境。后端和模型放在 Agent 目录。
终端单 Agent 入口先读取 Agent 目录再读取父目录的 `.env`，保留已有进程环境值。

Telegram 令牌的查找顺序取决于入口。

- `soulbot web` 从共享及各 Agent 的 `.env` 发现令牌和策略。Agent 的同名字段会覆盖共享值，
  包括留空的 `TELEGRAM_ALLOWED_USER_IDS`。共用令牌时，合并后的访问策略、代理和超时设置须一致。
- `soulbot telegram` 在加载父目录配置前就检查令牌。请在进程环境或该 Agent 的私有 `.env` 中设置
  `TELEGRAM_BOT_TOKEN`。不要把凭据写入公开的 `.env.example`。

### 10.1 最小配置

Web 集成 Telegram 时，在共享或 Agent 自己的 `.env` 中配置下列字段。只给指定用户开放时，
填写他们的数值 ID 并保持 `TELEGRAM_ALLOW_ALL_USERS=false`。

```env
# Telegram（可选）
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_USER_IDS=
TELEGRAM_ALLOW_ALL_USERS=false
SOULBOT_TELEGRAM_SHARED_USER=false
SOULBOT_TELEGRAM_MAX_TRACKED_USERS=10000
```

宿主进程环境或共享 `.env` 中的会话 Run 保留策略。

```env
SOULBOT_RUN_RETENTION_DAYS=30
```

Agent 的 `.env`：

```env
# LLM 后端：仅选择一个为 true
CLAUDE_CLI=true
CODEX_CLI=false
OPENCODE_CLI=false
GEMINI_CLI=false

# 各后端默认模型 ID，请确认账号可用
CLAUDE_MODEL=claude-acp/claude-opus-5-5
CODEX_MODEL=codex-acp/gpt-6.2-sol
OPENCODE_MODEL=opencode-acp/opencode/claude-opus-5
GEMINI_MODEL=gemini-acp/gemini-3-flash-preview

# 行为
ACP_ENABLE_FALLBACK=false
ACP_AUTO_APPROVE=false
SHOW_THOUGHTS=true
```

`SOULBOT_RUN_RETENTION_DAYS` 控制 `COMPLETED/FAILED/CANCELLED` 的按龄清理，默认30天，`0`关闭按龄清理。`RUNNING/INTERRUPTED` 不因此删除；显式删 Session 会级联删其 Run/Event。完成历史直接展示，活跃 Run 使用快照和实时流，特定不完整历史才恢复 Journal；这是显示恢复而非业务重执。中断/失败/取消状态独立呈报，不拼进 ACP 原文。`GET /observability/session-runs` 只含数量、总字节数、耗时及订阅者计数，不含路径、Session身份或 Event 内容。

`ACP_ENABLE_FALLBACK=false` 关闭连接器回退请求。设为 `true` 时，Host 对已开始请求、原生工具和可信策略的重放限制仍生效。旧写法 `ENABLE_FALLBACK`、`AUTO_APPROVE_PERMISSIONS` 不是当前 `ACPConfig.from_env()` 读取的键。

当前检出源码中，生效的 `ACP_AUTO_APPROVE` 缺失或为空字符串时，SoulBot 将原生自动批准设为 `false`。显式设置仍按原配置优先级，由 SoulACP 解析。使用已发布的 1.0.0 时，请显式设置 `ACP_AUTO_APPROVE=false`。未配置显式权限处理器时，设置为 `true` 允许 SoulACP 自动选择兼容的批准选项。显式权限处理器、原生权限校验、CLI 的沙箱和操作系统权限仍各自生效。

保持 `ACP_AUTO_APPROVE=false` 仍允许已绑定的权限处理器逐次核对精确调用。受限的
`soulrun_command` 只在满足接入条件时启用。它不授予通用命令执行权限，也不能代替用户确认。

当前源码从受管 ACP 子进程环境移除 `SOULBOT_API_KEY` 和 `TELEGRAM_BOT_TOKEN` 两个宿主凭据，包括通过继承或显式配置传入的值。提供方凭据继续按原配置规则处理。

`SHOW_THOUGHTS=true`是默认值，只适用于接受Provider公开reasoning summary的环境；需要最小披露时设为false并重载Agent，SoulBot会在唯一后端边界隐藏未来新请求中的标准typed thought，同时原样保留全部message。它不控制reasoning effort、费用或执行器语义；旧Session已混入普通Content的thought不做不可靠的追溯清洗。

### 10.2 Codex 控制项

`CODEX_REASONING_EFFORT` 是请求值，必须由当前模型会话公布并确认；可用值随 provider/模型变化，未设置时保留 provider 默认值。

旧权限变量仅支持明确的完整组合 `CODEX_SANDBOX_MODE=danger-full-access`、`CODEX_APPROVAL_POLICY=never`，以及 `CODEX_NETWORK_ACCESS=true`（或未设置网络限制）。连接器必须公布并确认 `agent-full-access` 才算应用成功。请只在明确需要该权限时设置。

其他显式旧权限组合，包括 `read-only`、`workspace-write` 或禁网请求，无法由当前接线准确确认时会在模型请求前以 `CODEX_PERMISSION_SETTINGS_UNSUPPORTED` 拒绝；不会只写警告后继续，也不会近似成更宽权限。已支持组合若未获确认则返回 `CODEX_PERMISSION_UNCONFIRMED`。两者均不自动 fallback 或重放。

新scaffold不预设这三个权限变量。未设置使用provider默认模式，不表示已施加只读或禁网沙箱。保存env或重载Agent表示请求配置已加载，实际选项在建立/恢复连接时确认。Host的配置状态区分 `provider_default`、`requested`、`confirmed`、`unsupported`、`unconfirmed`；确认preset不等于操作系统执行隔离证明。权限预设和传输由SoulACP提供，SoulBot只消费确认事实。

### 10.3 OpenCode 控制项

| 变量 | 说明 |
|---|---|
| `OPENCODE_MODEL_OVERRIDE` | 历史变量；当前 SoulBot/SoulACP 接线未实现此开关，模型配置使用 `OPENCODE_MODEL` |
| `OPENCODE_AGENT_MODE` | 历史变量；不是当前 Host 的 `plan`/`build` 控制，也不提供禁工具保证 |
| `OPENCODE_CONFIG_CONTENT` | 注入 OpenCode 配置 JSON |
| `OPENCODE_USE_ACP` | 强制使用 ACP 模式 |

迁移时用 `OPENCODE_MODEL` 配置模型。原生模式由实际 CLI/Session 的能力与原生配置决定；Host 工具授权仍按框架授权合同单独管理，不能由历史模式变量推断。

### 10.4 Web 与可观测性

| 变量 | 说明 |
|---|---|
| `SOULBOT_API_KEY` | 非回环绑定必需，32 至 4096 个字符，不含空白或控制字符 |
| `SOULBOT_CORS_ORIGINS` | 显式可信的跨域来源 |
| `SOULBOT_ALLOWED_HOSTS` | 可选精确 HTTP Host authority 列表；回环默认校验本机绑定与端口，代理部署显式列出公开主机；无通配符 |
| `SOULBOT_SPANS_FILE` | 本地 JSONL span 路径 |
| `SOULBOT_SAMPLE_RATE` | trace head sampling 比率，默认 `1.0`，必须是有限的 `0..1` |
| `SOULBOT_OTEL_RETENTION_ENABLED` | 是否启用本地 JSONL 自动保留；默认 `false` |
| `SOULBOT_OTEL_COMPRESS_AFTER_DAYS` | 启用后压缩 detached JSONL 的天数，默认 `7` |
| `SOULBOT_OTEL_RETENTION_DAYS` | 启用后删除 archive 的天数，默认 `30` |
| `SOULBOT_OTEL_RETENTION_MAX_BYTES` | live 文件与 archive 的总字节预算，默认 `1073741824`（1 GiB） |
| `SOULBOT_QUOTA_CAPTURE_FILE` | 单次 ACP prompt 失败诊断文件；默认不启用 |
| `OTEL_SERVICE_INSTANCE_ID` | traces/metrics 共用的部署实例 ID；默认每进程随机生成 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 可选 OTLP exporter 地址 |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` 或 `http/protobuf` |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` | 是否采集 prompt/response 内容，默认关闭 |
| `OTEL_BSP_MAX_QUEUE_SIZE` | span 队列，默认 `16384`，范围 `1..100000` |
| `OTEL_BSP_SCHEDULE_DELAY` | 批量调度延迟，默认 `2000` ms，范围 `1..3600000` |
| `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` | 每批上限，默认 `2048`，范围 `1..10000` 且不能大于队列 |
| `OTEL_BSP_EXPORT_TIMEOUT` | 单批导出超时，默认 `30000` ms，范围 `1..600000` |

ACP 连接池和 timeout 变量默认不写入 `.env`，以继承 `soulacp` 的已审查默认值。只有在明确需要偏离默认策略时才设置 `ACP_*`，并记录原因。

ACP CLI 子进程池至少按 `event loop + provider + model + config_ref` 隔离。Agent/model
构造时会捕获不可变 `ACPSettingsSnapshot`，覆盖 timeout、pool 策略、工作目录、MCP/额外
环境身份和凭据来源；请求 acquire 不重新解析 `ACP_*`。带 SoulBot 工具的 Claude 池再按
Agent与工具Schema的稳定能力指纹隔离；Claude的可信策略由每轮task-local Session
metadata交付，不进入pool key，AISP动态材料仍留在query。Claude 的低基数 pool discriminator 区分
`plain` 和 `reasoning-summary` 两种获取策略。同一获取策略可复用池，`SHOW_THOUGHTS` 按 §9.2 在请求内控制披露。工具结果轮通过 FunctionCall ID 精确回访原 ACP Session，不启用
跨Session任意复用。标准入口注入`ProviderSessionStore`；直接库调用未配置它时不保证跨轮
provider记忆，Claude仍遵守上述最新用户/单query投影，而非伪造旧角色历史。Uvicorn、Telegram线程和交互
CLI 在各自 shutdown 中只关闭本循环创建的池；诊断接口只返回 allowlist policy、
`config_ref`、`config_source` 与 `auth_source`，不包含 loop/Session ID、credential、MCP
bearer token 或 subprocess environment。旧 Agent 实例保留旧快照；配置变更应构造并原子
发布新 Agent，旧池按有界关闭策略退役。

---

## 十一、模型名格式

| 格式 | 适配器 | 示例 |
|---|---|---|
| `claude-acp/<model>` | Claude Code | `claude-acp/claude-opus-5-5` |
| `codex-acp/<model>` | Codex CLI | `codex-acp/gpt-6.2-sol` |
| `opencode-acp/<provider>/<model>` | OpenCode | `opencode-acp/opencode/claude-opus-5` |
| `gemini-acp/<model>` | Gemini CLI | `gemini-acp/gemini-3-flash-preview` |

`ModelRegistry` 根据模型名前缀解析到统一的 `ACPLlm`，再由 `soulacp` 管理对应 CLI 子进程。

模型字符串不是跨版本稳定 API。CLI 不支持 `session/set_model` 时，可能拒绝动态设置并继续使用 provider 默认模型。因此：

1. 先在目标 CLI 中确认模型可用。
2. 不把 `.env.example` 中的别名描述成无条件“已验证”。
3. 观察启动日志中的模型回退或方法拒绝信息。

---

## 十二、测试与 CI

先安装开发依赖：

```bash
python -m pip install -e ".[dev,sqlite,telegram,observability]"
```

核心验证：

```bash
# 核心非 live 回归测试；pyproject.toml 默认也会排除 live
python -m pytest -q -m "not live"

# Python 静态检查
python -m ruff check src tests tools start.py

# 文档相对链接、锚点、本机路径和高风险凭据形态
python -m tools.check_docs

# 检查已提交的 Git 树，不含未提交改动
python -B -m tools.check_release_privacy --tree HEAD

# 可选的本地体积报告，不属于 CI
python -m tools.repo_size_report --tracked-only --check

# 指定模块
python -m pytest tests/test_agents/ -q
python -m pytest tests/test_connect/ -q
```

以下命令会向真实服务发送请求。取得授权、完成登录并确认额度后，在独立环境中按范围选一条。
Codex Runner 测试和 Host 工具授权测试都可用 `SOULBOT_CODEX_LIVE_MODEL` 选模，
各自默认值为 `codex-acp/gpt-5.6` 和 `codex-acp/default`。后者还要求 pytest 进程显式设置
`ACP_AUTO_APPROVE=false`。Claude 通用测试使用 `claude-acp/opus`。以上选择独立于 Agent 模板。
要确认网页会话实际使用的模型及工具，还须核对对应会话的请求和结果。

```bash
# 仅 Codex live
python -m pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v --timeout=300

# 全部真实用例，包含上面的 Codex 测试。以下为 Bash 写法。
ACP_AUTO_APPROVE=false python -m pytest -m live tests/e2e/ -v --timeout=300
```

仅在独立开发副本中运行前端构建。Vite 会清空输出目录。请为下列命令预留可覆盖的
`build/web-ui-check/`。省略 `--outDir` 会重建 `src/soulbot/server/static/` 并清掉旧页仍可能需要的兼容资源。

```bash
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

仓库根 `tests/` 是 SoulBot 核心套件，不代表 `examples/` 下所有独立工具测试。GitHub [CI 工作流](https://github.com/AIXP-Labs/SoulBot/actions/workflows/ci.yml) 还验证：

- Ubuntu 和 Windows 都运行完整的非 live 测试套件，另设 Windows 原生符号链接检查。三项均使用 Python 3.11–3.15。
- Ubuntu 前端验证使用 Node.js 22.23.1、24.18.0 和 26.5.0
- AIBP 示例工具的独立依赖与测试
- Bandit、pip-audit、前端 npm audit
- Markdown 文档链接、锚点和发布隐私形态
- wheel/sdist 构建、路径安全和隐私模式检查
- 核对新构建产物与已提交的当前静态文件。`frontend/static-compatibility.sha256` 所列的历史资源另按摘要验证。

工作流支持 `workflow_dispatch`，维护者可在 GitHub Actions 页面手动启动。普通
PR CI 明确排除 `live`；`live_codex` 同时带 `live`，不得因细分 marker 而绕过隔离。
本指南不硬编码测试数量；带日期的最近实测基线见 README，避免把一次测量误写成永久保证。
文档权威源、镜像与生成记录边界见 [docs/README.md](docs/README.md)。

---

## 十三、AISOP、AIAP 与 AISP 架构

### 13.1 核心概念

| 概念 | 说明 |
|---|---|
| **AISOP V1.0.0** | JSON 蓝图协议，使用 Mermaid 字符串或结构化 JSON flow 对象表达控制流 |
| **AIAP** | AI Application Package，可插拔程序包，入口为 `main.aisop.json` |
| **AISP** | AI Skill Protocol，入口为 `aisp.aisop.json`，包含 `aisp_contract` |
| **AISOP 执行引擎** | 读取蓝图、选择加载模式、执行节点并记录审计状态 |
| **注册表** | 从 `aiap/` 与 `aisp/` 目录生成的可用能力清单 |

### 13.2 执行流程

以下是标准`engine_backend="soulrun"`入口的逻辑流程：SoulBot读取和组装Host材料，
SoulRun负责Router、节点、门及执行状态，SoulACP负责向Provider交付请求。普通未启用
引擎的LlmAgent不因提示中出现AISOP文字而自动执行该流程。

```text
用户消息
    ↓
agent.py 构建动态 instruction
    ├── 运行时身份与治理约束
    ├── 已安装 SoulRun 提供的本轮材料（opening/blocks）
    ├── 由 SoulRun 准备的 AIAP/AISP 信息（可能为空）
    └── 当前 execution context
    ↓
SoulRun Router 匹配实际候选
    ├── AIAP → 读取 *_aiap/main.aisop.json
    └── AISP → 读取 *_aisp/aisp.aisop.json + aisp_contract
    ↓
执行节点、工具调用、红线校验与审计
    ↓
更新 conversation context 并返回结果
```

上图是普通轮的委托流程，不表示模板自带分类器或业务能力。Host heartbeat 使用内部资产的独立分支，不经过普通轮的 SoulRun 准备；SoulACP 负责请求交付，不代判业务执行成功。

Mermaid 描述的是显式控制路径，不保证 LLM 输出逐字符一致。真正的可重复性还依赖模型版本、CLI 版本、provider 会话、工具副作用和外部数据。

### 13.3 安装与创建技能

`examples/simple/aisp_store/` 是库存目录，库存不等于已挂载。安装技能时，将完整 `*_aisp/` 目录复制到 `Soul_Agent/aisp/`，或使用 Web Store。注册表会在下一轮重建。

使用 Creator 生成新技能时，产物默认进入 store。若多个 Creator 都能处理同一意图且用户未点名，系统应列出候选并停止等待选择。

### 13.4 AISOP 单协议迁移

AISOP is the only blueprint execution protocol. Both Mermaid strings and structured
JSON flow objects belong in `user.content.aisop.main` inside `.aisop.json` files.
Legacy AISIP inputs are rejected with migration guidance; existing records are not rewritten.

框架只发现并加载 `.aisop.json`。Mermaid 与 JSON flow 是同一协议的两种表示，
不是两套派发协议。原有 flat object 蓝图仍可使用 `workflow` 或 `flow`，其
`protocol` 只能为 `aisop`，缺省也是该值；V1 消息格式使用下列结构：

```json
[
  {"role": "system", "content": {"protocol": "AISOP V1.0.0"}},
  {"role": "user", "content": {
    "aisop": {"main": {"Start": {"next": ["End"]}, "End": {}}},
    "functions": {"Start": {"step1": "Perform the declared work"}}
  }}
]
```

将上例的 `main` 对象改为 Mermaid 字符串也受支持。AIAP、AISP 的治理声明是
另一层身份，继续遵守各自契约，不应将其协议字段批量改成 AISOP。

对自有旧程序，在获准的新副本中手动迁移：将 `.aisip.json` 改为 `.aisop.json`，
把 `user.content.aisip` 的控制流对象移入 `user.content.aisop.main`，并移除旧键；
原执行协议声明改为 AISOP，flat 格式的 `protocol` 改为 `aisop`。保留全部
函数、工具限制、扩展、红线和人类门，复核控制流后再启用。只改扩展名而保留
旧内容键或 AISIP 声明仍会被拒绝；框架不再尝试旧扩展名回退。

这次统一会停止接受旧 AISIP 输入，并非旧 API 兼容承诺。不会自动迁移已安装
业务包、缓存、旧报告、ACP 原文或历史证据，也不授权越过原有人类裁决。
模板分类器的新合同仅有自动化结构验收，不代表新的模型路由质量评估已通过。

---

## 十四、安全、隐私与可观测性

### 14.1 OpenTelemetry

核心依赖包含 `opentelemetry-api>=1.45.2,<2`。SDK 和 OTLP exporter 由可选的 `observability` extra 提供。安装该扩展后，Web 模式默认使用以下本地文件。

```text
<agents-dir>/data/_spans.jsonl
```

本地文件和可选 OTLP（HTTP/gRPC）遵循同一导出策略：默认删除标准 gen_ai 消息正文属性，只有显式启用 `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` 才保留这些字段；启用前应评估隐私、合规和日志保留策略。自由 exception 消息/堆栈、status description 与主机/用户资源标识始终去除，内容开关不解除该保护。OTLP 接收独立的 ReadableSpan 投影，不改写共享原 span；自定义扩展仍须避免把隐私放入 span 名称或未声明的自定义字段，这不是任意自由文本的自动识别器。

Trace 与 metric provider 使用同一个 OTel `Resource`，因此同一进程的 `service.instance.id` 一致。未设置 `OTEL_SERVICE_INSTANCE_ID` 时会生成随机的进程实例 ID，不再默认持久化主机名、进程命令行、可执行文件路径或操作系统用户。BSP 的采样率、队列、调度延迟、批大小和导出超时在安装任何 provider 前完成范围与关系校验；非法配置会使 CLI 以 `Invalid observability configuration` 明确退出。

本地 `FileSpanExporter` 对单个 exporter 实例的完整批次加锁，避免 Simple/Batch processor 并发写入时交错 JSONL。该锁不协调不同进程或不同 exporter 实例；多进程部署应使用独立文件或 OTLP Collector，不能把同一 JSONL 文件当作跨进程事务日志。

本地自动保留默认关闭。显式设置 `SOULBOT_OTEL_RETENTION_ENABLED=true` 后，每个数据目录每天最多执行一次：先原子 detach 非空 live 文件，再对超过 `SOULBOT_OTEL_COMPRESS_AFTER_DAYS` 的 archive 使用系统 `zstd` 或 gzip，超过 `SOULBOT_OTEL_RETENTION_DAYS` 后删除，并从最旧 archive 开始执行 `SOULBOT_OTEL_RETENTION_MAX_BYTES` 总量预算。日志只记录文件数与字节数，不记录 span 正文或绝对路径；Windows 文件占用、压缩失败或删除失败只跳过该项，不阻断 Agent。live 文件超过总预算时不会被截断，`over_budget_bytes` 会保留为诊断信号。多进程必须为每个进程配置不同文件，或改用 OTel Collector。

每次本地工具执行生成一个 `execute_tool` span，只记录有界的 Agent/工具名、匿名化 call-id、`parallel_safe`、timeout 与终态。参数、返回内容、异常消息和堆栈不会进入该 span；失败事件只保留异常类型。工具取消保持控制流语义，不会被观测层转换成普通失败。

延迟任务只保留有界 W3C 上下文字段。损坏、超限或 OTel provider 自身异常会使该次传播降级为空上下文，但不会阻止业务任务执行；SQLite 旧库通过增量列迁移保持可读。

`/observability/health`、`/observability/traces`、`/observability/spans/{trace_id}` 与 `/observability/acp-pools` 返回经过约束的数据，不应作为读取任意本地文件的通道。

Span API 每次先取得文件大小快照，再只读取该边界内的完整窗口。若 exporter 在读取期间继续追加，新记录留到下一次读取，不会突破 8 MiB/10,000 span 的 API 上限。布尔值、浮点数和非正整数不能作为 reader limit。

### 14.2 受控 ACP 额度诊断

默认情况下，provider 异常文本会被隐私摘要化。只有在无法判断某个 `session/prompt` 失败是否由额度触发、且需要一次结构化证据时，才临时设置：

```dotenv
SOULBOT_QUOTA_CAPTURE_FILE=quota-capture.json
```

相对文件名会落在 `<agents-dir>/data/`，绝对路径按运维人员指定的位置使用。捕获只消费第一个尚未分类的 prompt RPC 失败；已识别的上下文溢出不会浪费该名额。同进程的多个运行时线程会串行竞争该事务，失败 writer 清理后下一调用仍可捕获。已有目标文件就是跨重启的“已解除武装”状态，创建使用 exclusive 文件，并在操作系统支持 POSIX mode 时请求 owner-only `0600`；Windows 仍依赖目标目录 ACL。完整写入后执行 fsync，短写会继续补齐，写入失败会删除不完整文件。

持久化前会删除 Session ID，只记录 stderr 行数，并清洗 message、对象键、provider/model、异常/动态类型名。容器最多遍历 4 层、每层 30 项、全局 256 个节点，最终 UTF-8 JSON 不超过 64 KiB；非有限数和超范围整数不会原样进入文件。超长键按敏感字段处理，其值直接隐藏。

这个文件仍应按敏感诊断物管理：只核对字段形状，不把原文件提交到 Git；完成调查后删除文件并取消环境变量。一次捕获只能证明“这是首个未分类 prompt RPC 失败”，不能单凭文件名断言它一定是额度错误。

### 14.3 运行权限

- AIAP、AISP、Python 工具和 Plugin 可能执行本地代码
- Codex、Claude 和 OpenCode 的 sandbox/approval 行为不同，SoulBot 配置不能替代 CLI 自身安全边界
- 不要为未审查的 Store 内容开放 `danger-full-access`
- 非回环 Web 服务必须使用强 API Key，并限制 CORS 与网络入口
- `.env`、Telegram Token、provider credential、OTLP header 和数据库备份不得提交
- Plugin 被替换、删除或进入 `ERROR` 状态时仍会取消并等待其 active/retiring 后台任务；插件实现的 `on_stop()` 和 `cleanup()` 仍应幂等且自行关闭外部资源

### 14.4 依赖与发布

依赖范围见 `pyproject.toml`。其中 `soulacp>=0.2.7` 和 `soulrun>=1.0.4` 仅设下限。支持目标不是每次修订都已重验的证明。发布前至少运行 CI、构建 `wheel`/`sdist`、`twine check` 和隐私扫描；保留旧产物，使用专属新输出目录。见 [SECURITY.md](SECURITY.md)、[DEPENDENCIES.md](DEPENDENCIES.md) 和 [INSTALL.md](INSTALL.md)。

### 14.5 AIAP/AISP Store 目录合同

从本地 Store 安装时，框架检查源包并复核暂存副本。发现私有路径或已识别的凭据内容时整包拒绝，例如 `.env`、AIBP 的 `python_tools/token.json`、`data/aibp.db` 或改名后的 OAuth 凭据。请保留私有原件，在独立发布副本中剔除这些文件。普通业务数据和只含占位符的公开模板仍可随包交付。

准备网页验收副本时，`tools/web_acceptance_workspace.py` 先排除私有路径，再检查保留文件的内容。`--include-evolution-state` 只允许纳入 `.evolution_snapshot` 和 `.version_history`，仍需通过内容检查。将验收目录建在源码树外，含本地路径的 `web-acceptance-workspace.json` 仅留在隔离场。

Store 列表是远端不可信输入，不只是普通页面数据。安装时固定解析出的 commit，并核验实际 blob SHA；展开 Git LFS 时还须匹配已核验指针的 SHA-256 和大小，不能把指针当成程序正文或跳过校验。字节一致不证明代码可信。详见 [SECURITY.md](SECURITY.md)。服务端对 GitHub host、仓库名、包名、响应字节、目录项、并发和缓存同时设限：

- 同一 `protocol + repository` 的缓存缺失只创建一个共享拉取任务；单个 HTTP 调用取消不会取消其他调用者仍在等待的共享任务；
- 每个 API 进程最多保留 16 个 LRU 目录快照，同时最多接受 16 个不同目录键处于加载状态；超限返回 `503`；
- 单次目录构建包含共享的 120 秒端到端 deadline；到期立即向所有 waiter 返回 `504`，底层不可终止的活动线程继续持有 fetch slot，且 listing registry 占位会保留到取消真正收敛，不能通过超时请求绕过在途上限；
- 下载、安装或仓库删除会推进缓存 generation。旧 generation 的在途结果可以返回给原调用者，但不能重新写回缓存；
- 远端 name、version、summary、protocol、risk/trust、tools 和 `when_to_use` 在响应前统一做类型与长度收敛，容器值不会被任意 `str()` 成超大文本；
- 本地版本文件最多读取 1 MiB，拒绝 symlink，使用严格 JSON 或 YAML frontmatter 解析；损坏结构降级为空版本，不使整个 Store 目录失败；
- 本地版本读取和远端元数据处理都在受限工作线程中执行，不阻塞 FastAPI event loop。

这些上限是 API 进程的防放大边界，不是 AIAP/AISP 包安装大小合同。实际安装仍由 `store_client` 的文件数、目录深度、单文件、总字节、总时限、路径与原子替换约束负责。

---

### 14.6 消息恢复与服务交接

多个受管Service共享消息库时，恢复程序和关闭后的旧send不得覆盖已经确认的delivered、cancelled或typed unknown。接纳和执行claim由框架记录在现有消息运维锁表，区别于原restore租约；活跃或无法确认已死亡的执行者不被直接当作崩溃回收。关闭清理只处理仍未被接管的本次pending接纳，不替另一个Service取消其活执行。

直接使用Store的集成方应保留`save_entry`返回的opaque接纳token；忽略返回值的原单参调用仍可使用。token用于框架接纳/交接身份，不进入AgentMessageEntry公开DTO或模型指令。包装私有保存钩子时应转发原返回值；claim与元数据收尾应沿正式Service/Store合同，不直接删除运维行来强抢执行。

pre75遗留processing行没有execution claim时，仍沿既有shutdown_or_crash恢复策略处理。该兼容路径用于正常单版本升级留下的旧孤儿，不认证混跑pre75活worker或绕过owned claim合同的自定义执行器。仅直接调用旧`claim_entry(id)`仍是低层状态转换，不等于登记受管执行所有权；外部执行集成应沿正式Service或owned claim合同。升级前应按正式流程停止旧worker并核对在途执行。未知结果保持未知，不通过自动重发模型确认副作用。

### 14.7 最近会话历史

`get_session_history`保留原默认升序窗口。需要最近N条时使用可选能力`get_recent_session_history`：按当前App/user/Agent/Session过滤，取最近N条后以时间和稳定ID正序返回。官方SQLite/Memory都支持，Telegram `/history`使用最近20条，不混入其它会话。SQLite在SQL中筛选和LIMIT；Memory延续原子全成员快照，再用有限选择堆取N条，不承诺整个内存查询的工作空间只有N条。

第三方History后端不必为保持可实例化而实现该新能力；未支持时给受控的`HistoryRecentSessionUnsupportedError`，不默默退回全Agent或最早窗口。App绑定、NULL旧行和显式裸API的原合同保持。

### 14.8 Once取消与停止后启动

Once已进入receiver、尚未正常返回执行结果时被取消，框架会把这次计时任务终结，并保留`SCHEDULE_CANCELLED_OUTCOME_UNKNOWN`或已取得的typed错误事实。同一Cron/Service对象再次`start()`，或该Service恢复自身待结算元数据，不把它重新派发给receiver。`completed`在这里表示计时任务已终结；应同时检查`last_error`，不能据此声称业务成功或副作用已经撤销。

未进入receiver或本次被推迟的任务不因该规则被误判为已经执行。取消继续传播，receiver、iterator.finally及已经开始的存储worker按原所有权协议收尾；Interval/Cron保留正常未来触发。已开始Once的终态落盘失败时，本Service只对同entry/definition重试元数据，不为修复账簿重发receiver；get/list仅对该代待落盘结果附加`persistence_pending: true`，确认持久化后移除；显式新代任务不会继承旧代的待写入事实。若receiver已正常返回、取消只发生在终态存储期间，保留已有result/error，不把晚取消伪造成新的业务结果不明。

这属于SoulBot的派发和结算责任。SoulRun仍决定业务节点与原functional结果；SoulACP取消仍为best effort，不能撤销已落盘或已到达外部系统的副作用。上述同对象保护和内存待写入fence不是持久outbox，也不是任意进程崩溃下的全局业务exactly-once保证。

### 14.9 同ID消息接纳及恢复租约

同Service中，一个ID的接纳、执行或退役还未结清时，新`send`先作短预约/拒绝检查，再保存新admission。合法清理旧终态后复用ID，也不能先保存新pending、再因旧本地task报确定duplicate。保存后的关闭或登记交接按本次admission确认真实赢家或仅撤销仍pending的本次接纳，不盲删另一Service已经claim的请求。

预约只持短状态锁，按精确调用身份释放，不能被旧done回调清掉新代。调用方取消导致保存结果未确认时，仍不能声称数据库已经回滚；既有pending首次恢复不等于重发已经开始的执行。75的nonce、活owner、终态事实和旧版本兼容边界继续保持。

`reset_restore_guard()`只改变恢复扫描的幂等资格，不丢失本Service实际持有的lease。恢复重扫、取消和`close()`按精确Service owner结算；同PID不等于同Service，获取/释放回执未确认时保留待收尾事实，后续只重试元数据。已有Store裸方法签名保留；legacy无owner租约仍沿既有规则，升级后的Store裸release不能释放受管Service的owned lease。运维或第三方包装应保留新版owned wrapper并转发真实Store操作，不能把一个空返回当作已释放的证明。

正常升级应先完整停止旧Service，再使用新版Store/Service启动。混用pre78活Service或旧Store实现不享有新的restore-owner保证；这与75已披露的旧执行claim兼容边界分别记录，不推定同PID旧对象可安全接管。

### 14.10 调度恢复快照的发布

`ScheduleService.restore()`在短状态锁内捕获恢复资格，在锁外读取Store，再逐阶段核对同一entry、definition和执行事实。恢复读取期间已经确认的cancel、add、modify、pause，以及正在执行的receiver，优先于旧快照；旧恢复不能重新安装已取消的timer，也不能用旧completed覆盖新任务。同一Service仍持有、尚未消费的实际timer保留原trigger及deadline，包含已经due但receiver尚未接纳的窗口；相对delay不会因restore重新起算。新Service或缺少可证明原时钟的相对Once继续保守不重建，已开始及retiring的Once不能借此重放。

过期Once及已开始Once的待结算元数据使用Store的`save_entry_if_unchanged`能力：短SQLite写事务只更新预期框架字段与原程序payload仍匹配的现有记录，不插入或复活已删除ID。仅框架自有trigger配置和otel headers忽略字典键顺序，AISOP及task保守按原payload顺序比较，不由SoulBot解释程序入口。第三方Store未支持该能力时，仍可恢复普通timer，但这两类终态写入会明确报告能力限制，不退回无条件保存。该合同限定同Service生命周期，不扩展为多进程调度所有权；78号已开始Once不重放、typed/unknown事实和`persistence_pending`约定保持。

### 14.11 Session详情的一致读取

官方SQLite Session读取包含events时，以一个短只读事务取得metadata和events，随后释放快照再解码DTO。并发append或同App/user/ID删除重建不会把旧state/标题与新events拼成一次详情；原App/user/Agent过滤和同时间事件的稳定顺序保持。仅metadata读取继续单查询，不为此锁住Runner、模型执行或整个Session业务周期。

### 14.12 页面取消操作的清理

消息及调度页面在KeepAlive失活时继续等待原取消请求结算，并在finally清理该请求的进行中标记。列表刷新和提示仍受当前页面及读取所有权约束；离开页面不清掉仍在途的请求来允许重复POST。返回页面后可以正常刷新和再次显式操作，旧组件的结算不会修改新组件实例。

### 14.13 输入来源与历史展示

Event的可选`input_origin`记录框架证明的输入来源，当前格式为`format: soulbot.input_origin.v1`、`kind: scheduled`及有界的可选entry_id。author、content.role及正文保持原值；调度输入仍是模型对话中的user输入，来源不变成system权限，也不进入业务AISP或执行器协议。

官方调度及CLI factory使用typed Host context传递来源，公共context键及JSON保持；RunConfig私有快照由Runner写入原user Event。直接传普通dict、context.type=scheduled、输入正文或自报同名JSON不能取得该来源。第三方factory若把typed context降为普通dict，安全退化为来源未记录；应沿正式Host helper转接，而非从文本猜回来源。官方BackgroundRunnerFactory跨loop路径保留这一接纳事实。

网页只凭已记录的当前格式来源显示调度行。旧历史缺证据或未知来源格式保留普通输入/中性展示，原文仍可展开；可编辑程序name或AISOP/AISP字样不再决定来源。该字段服务于宿主审计和显示，不是新的独立多租户认证系统。

### 14.14 Run日志维护与终态确认

公开终态prune在同一事务内为实际选中的日志保存有界、精确的维护删除凭据，再删除记录。原Run owner可据匹配的Session/terminal签名结清提交后丢回执的元数据，不重放Event、Agent或模型。维护者不取得原执行所有权，NotFound本身不是成功证明；未知marker、错owner或错签名继续拒绝。

维护凭据逻辑上为TERMINAL_PRUNE；为保持已有SQLite schema，物理复用既有运维记录载体并以精确版本marker及独立签名domain区分，不能把它解释为Session被删除。原Session删除记录和签名保持。活跃DELETE_RESERVED目标不被抢删，其它合格目标继续清理；容量或凭据保存失败时整批不删并给明确诊断。默认30天保留和0禁自动prune的合同不变。

受管回收先取得有界、冻结的本owner候选凭据，再以当前tasks/intents筛选，最终只按候选全部身份字段CAS删除；旧保护快照不能授权后来创建或替换的凭据。producer仍登记并确认无intent后才可排除自身，收尾worker在原任务所有权内drain。旧裸Store负保护方法保留其调用约定，外部调用者须自行协调保护快照生命周期；受管wrapper明确正向资格，空候选只删0，不回退为全owner扫描。关闭、死亡owner沿原规则处理；仍活但无心跳且不再操作的外部owner须显式清理或stop，维护方不按年龄猜它已无pending。不能仅为释放容量抹掉未确认凭据。只要库中仍含新版维护marker，旧runtime的schema校验就会拒绝启动，不限于owner仍活；应完整停止旧Service后单版本启动。回退前须由支持该协议的版本正式结清并精确回收凭据，不能手删marker来声称兼容。

### 14.15 会话删除确认的目标

网页在接纳删除时保存同一route App、用户、SID及操作身份。停止运行409所需的升级确认仍属于原操作；切换App、失活或卸载使旧确认失效，旧响应不能在新App重开对话框，也不能把当前Agent与旧SID拼成第二个删除请求。原首DELETE已发送的事实保持，不将切页描述为撤销请求。

进行中请求按实际Session存储App/user/SID去重；独立App正常操作互不阻塞，CLI不同route Agent指向同provider Session时仍避免同一物理目标重复DELETE。原已确认App保持时的“结束停止运行并删除”继续可用，用户需对新目标重新确认。该规则是界面操作归属，后端仍按收到的合法目标及原执行所有权协议处理，不让执行器猜网页意图。

### 14.16 调度提交与观察通知

Cron与ScheduleService的普通观察通知排队失败会给出脱敏诊断，不使已经完成的timer/定义操作仅回滚一半。CRUD确认以真实提交状态为准，缺少观察事件不等于业务未执行，也不是自动重发任务的理由。

这只隔离两处非关键通知的普通Exception。EventBus直接调用的原错误/未排队coroutine关闭语义保持；BaseException/取消及真正timer校验、Store或receiver失败继续按原合同处理。81的恢复代次/CAS、78的已开始Once不重放和84的真实clock保护保持，不将任意执行错误吞成成功。

### 14.17 Stop与自然完成的交接

Stop发现本地执行Task已经退出时，会重新核对持久终态、当前待结算intent及owner。已自然完成的Run保留真实COMPLETED/FAILED等结果，不由旧RUNNING读取创建新的冲突中断intent；确实仍活跃但Task缺失的孤儿继续按原规则结算。未确认或冲突状态仍拒绝，不能把任意终态当作任意旧intent的确认，更不重放Agent/Event修元数据。

### 14.18 环境编辑的赋值语法

网页脱敏和占位符回填使用与Loader相同的dotenv键/值解析语义，支持bare、单引号及export键；双引号键按dotenv实际字面键处理。多行值、重复赋值、注释和换行保留原始RHS，不展开进程变量。占位符只回填同一真实键的对应敏感赋值位置；没有匹配原值或指向公开值的哨兵会被拒绝。混合公开/凭据URL同名赋值也按完整出现顺序定位。

除敏感键名和URL userinfo外，URL query/参数式fragment中的非空敏感字段（如`access_token`、
`api_key`及其大小写/percent字段编码）也会使整条配置值掩码。普通URL和无凭据路由片段保持，
不据此承诺识别任意自定义秘密或自然语言中的个人信息。仅隐藏显示不等于撤销已泄漏凭据，
应在签发端轮换，并另行保护`.env`/运行数据的本机权限；API认证不替代文件ACL。

同键仍含保留哨兵而赋值数量变化时，保存返回400并保留原文件，避免把剩余行静默回填成另一条旧凭证。请保留该键原有赋值结构，或明确提供替换值；删除整个键仍可用。数量不变仍按同键出现顺序回填，不承诺辨别没有独立身份的同数重排。不能通过复制/移动同样的哨兵来选择不同旧值。

无效或编辑器不能安全处理的赋值使GET/PUT返回不含正文的400，文件保持。修正文件语法后再编辑；这不修改Loader层级、认证配置，也不回显未能脱敏的原文。

### 14.19 页面正文的会话归属

网页为当前消息投影保留独立App/SID身份。切换到B、其首次历史尚未加载就发送时，A的旧正文不能与B的新请求/回复混合；B的状态刷新失败仍只保留B所属内容。相同会话的KeepAlive刷新允许保留原合法正文和当前通知，取消旧GET、流owner和迟到响应保护继续保持。此规则不改变后端Session路由或向模型补送旧页面正文。

### 14.20 调度定义的接纳快照

ScheduleService.add按实际JSON预算文本取得框架自有值快照，ID、校验、时钟、长期定义和SQLite使用同一份值；调用者在ACK后复用自己的task/AISOP/trigger模板不会改变已接纳任务。修改继续通过modify或明确新add；get/list仍返回副本。opaque AISOP键序和内容保持，SoulBot不解释其业务图。调用期间并发修改同一入参不属于原子快照保证，请调用者自行协调。

### 14.21 保存确认与本地草稿

Agent设置页分别跟踪提交版本、服务器已存基线和当前草稿。保存等待时继续编辑的新稿会保留为未保存状态，原请求的成功回读不能覆盖它，也不会自动补发。页面区分保存确认、回读校准和Agent重载结果；正常没有后续编辑时仍用服务端脱敏内容刷新并隐藏敏感值。切换Agent、停用/卸载和迟到回执沿原页面归属规则处理。

### 14.22 调度已知结果与通知失败

调度仍使用整体执行时限。receiver完整结束并通过typed outcome/heartbeat非空检查后，已知final会独立保留；后续结果通知超时/失败会标明通知阶段，不能把这个结果改成未产生。receiver未完成时仍是未知；订阅取得文本也不证明外部用户收信。通知失败不改写为成功，不重发已开始的任务。原取消标记与传播规则保持，重复caller取消由同一receiver任务owner负责取消和drain，不能打断已进入的清理等待。

### 14.23 SDK关闭和Session存储输入

公开Manager Stop按生命周期准入参与关闭协调。关闭开始后新操作会拒绝；已接纳Stop可按关闭策略被受控取消并等待收尾，真实业务终态保留，不承诺Stop必须先于shutdown返回成功。调用方应处理CancelledError，不能把它当成业务回滚或自动重发依据。

DatabaseSessionService用于文件SQLite。特殊路径`:memory:`明确拒绝，请使用InMemorySessionService；这不新增SQLite共享内存后端，也不改变文件库schema、跨loop协调或History提交合同。

## 十五、总体架构图

```text
用户入口
├── CLI Terminal     → soulbot run <agent_dir>
├── Web Dev UI       → soulbot web --agents-dir <dir>
├── API Server       → soulbot api-server --agents-dir <dir>
└── Telegram Bot     → soulbot telegram <agent_dir>

         ↓

Runner
├── Agent Tree       → LlmAgent / SequentialAgent / ParallelAgent / LoopAgent
├── AISOP Engine     → Router → AIAP/AISP → 节点执行与硬门
├── Tool Calls       → FunctionTool / AgentTool / TransferToAgentTool
├── Commands         → SOULBOT_CMD / Schedule / Messaging
├── Sessions         → InMemory / SQLite + State delta
├── EventBus         → 发布/订阅、过滤、优先级
└── Streaming        → partial Event → SSE / Telegram 增量更新

         ↓

模型层
├── ModelRegistry    → 根据模型名前缀选择适配器
└── ACPLlm           → soulacp → ACP JSON-RPC CLI 子进程
     ├── Claude Code  (claude-acp/*)
     ├── Codex CLI    (codex-acp/*)
     └── OpenCode     (opencode-acp/*)

         ↓

持久化与可观测性
├── Session / History / Message SQLite
├── Schedule / Heartbeat SQLite
├── 本地 JSONL spans
└── 可选 OTLP exporter
```

SoulBot 负责 Agent 框架、通道、持久化、宿主生命周期与治理；SoulRun 负责 AISOP 程序的图、节点、门与原生执行状态；SoulACP 负责 ACP CLI 连接、协议、会话复用和 transport。框架使用下层公共合同协调资源，不复制执行器或连接器状态机。

原生 Engine 会话 ID 保持原值，并由宿主绑定到已证明的用户归属。同一物理 Engine 下把相同 ID 用于另一用户会收到 `ENGINE_SESSION_OWNERSHIP_CONFLICT`；请使用新的会话 ID。历史缓存缺少用户且无法唯一证明归属时会拒绝操作，不根据最新缓存猜测，也不自动迁移旧账本。此归属检查不是独立的多租户认证系统。

Run 执行结束而日志结算尚未完成时，`pending_terminal_reconciliations` 会显示待结算数量；`journal_write_failures_by_phase` 区分事件写入和终态阶段。存储恢复后框架只重试元数据，不能把它当成业务未执行并自动重发请求；真实工具副作用是否发生应按原执行证据核对。

新会话的归属元数据目录创建、锁文件或完整发布I/O失败时，请求会在注册和执行前返回 `ENGINE_OWNER_PUBLICATION_FAILED`（503）；先恢复存储条件，再手动重试。已有其他用户或无法证明归属的记录仍返回归属冲突，不会自动覆盖。删除或结束会话遇到 `RUN_TERMINAL_RECONCILIATION_PENDING`，删除预约清理尚未确认遇到 `RUN_DELETION_RECONCILIATION_PENDING`，删除容量不足遇到 `RUN_DELETION_RECEIPT_CAPACITY` 时，均为503；应处理待结算或存储容量，不通过重发模型修复元数据。预约恢复只确认/释放已结束的精确自有操作，不重放Session/history回调，也不清理其他活owner或在途预约。

消息总线和历史记录中的Engine引用展开受同一Host归属及来源身份校验；无法核对的引用保持原文，不以模型自带的source声明取得读取权限。canonical事件及原生报告不因此改写。读取或附着过程中Run转为FAILED/ACP_PROMPT_INTERRUPTED时，网页同样从完整journal恢复缺失回复，保留已保存的完整终答、Child/Owner身份和当前会话请求保护。

Agent热重载先暂存新对象及Host注册，装载、准备或Runner构造失败时保留旧Agent/Runner和Engine注册；成功后在当前框架提交中替换。此保证仅覆盖框架账簿，不使任意Agent Python导入的外部副作用变为可回滚事务；正在执行的turn继续使用原实例。

中断会话的历史恢复按各回复的author、branch和reply身份去重。子Agent已有终答不代表主Agent完整；网页会只读补回该Run已提交的过程，保留已经收到的正文和原失败/业务状态。读取失败时先保留已存历史，切换页面不会自动重开执行。

heartbeat 的 receiver 已结束时，框架仍须持有历史写入和必要调度结算的责任。取消会等待这些受管善后得到真实结论后再传播；不能因历史写入等待而把已执行 Once 重新派发。已知结果不等于执行器 functional 成功，存储失败应按诊断处理，不通过重发模型补账。

配置 Save 按提交身份确认已保存内容。保存等待期间真正的新稿继续保留；若编辑后撤回至本次已确认的完整提交文本，页面可以接纳服务器脱敏基线并显示 Saved，而非将 raw/脱敏表示差异当作未保存修改。

发布验收应将运行 stdout 放在活动日志位置，使用 `tools/release_evidence.py` 导出独立固定快照，再封存快照及其 SHA。活动日志后续追加不会改变该快照；按需验证当前日志前缀与验证固定证据是两项明确操作。不要直接对持续写入的日志作永久整文件哈希承诺，也不要为消除差异覆盖旧封存。

正式Host退出将停止新的调度执行接纳，并把有界Cron stop与已登记的终态metadata交接分开。额外交接只面向框架自己的结算I/O，不等待任意尚未结束的receiver；未结算数量应明确报告，不能把stop返回当成所有任务已结清。普通Cron stop/start复用保持原约定，Host显式关闭后的新执行接纳受控拒绝。此协调归SoulBot，不改变SoulRun功能状态或SoulACP取消事实。

Message观察通知排队的普通异常由Message层安全诊断，不遮蔽已接纳消息的ACK，也不阻断已确认父终态后的持久callback。真实Store/receiver失败和调用者取消继续按原合同处理；EventBus的直接调用仍可以拒绝排队，父消息不会因观察通知故障被重写或重派。

Session删除在已有执行与历史协调锁内重新决定stopped许可；等待期间出现新的停止状态而拒绝删除时，保留同代Provider绑定。获准继续删除后仍须先退役绑定再移除Session。该顺序由SoulBot接纳层协调，继续使用SoulRun结束API与SoulACP绑定API；它不使多库和原生文件操作成为可整体回滚的事务。

资源商店下载或安装仍在运行时，离开并返回页面不会自动重发或解除同包在途保护。请求已经结束后，框架会释放其pending，即使结束时页面不活动；提示和目录展示仍按当前页面所有权更新，不从客户端页面变化推断服务器作业停止。

创建Agent时，按钮与输入框Enter共享同一个在途提交保护；创建尚未得到结果时不会再接纳第二次提交。完成事件沿用该次提交身份，期间编辑名称或模板不会给已发出的操作改名。失败后可以人工再次提交，后端同名409及串行化保护继续保持；这属于SoulBot界面接纳，不改变SoulRun或SoulACP的执行和连接合同。

Chat的Send后辅助Session列表刷新与初始化均绑定调用方激活代次；隐藏旧续体不能因晚到空集合自动建会话或改变共享选择。当前活跃页面的正常空集合创建和其他store调用者继续工作。显式恢复取得同RID、同观察范围的可靠终态snapshot后，控制身份独立退休；FAILED journal或随后历史读取失败属于正文投影诊断，不让已确认结束的Run继续占用Stop/禁Send。证据不足的unknown仍保留原RID，不能因此重发执行。

公开Session History准入先协调同App/SID成员关系，再暴露History锁，同task CRUD可按此顺序重入；继承到child task的上下文不授予锁所有权。该准入面向短提交，不能用于包住模型回合。自定义Session后端若覆写成员协调，应在其CRUD中参与同一准入规则，分布式协调范围由后端实现承担。

Windows普通路径与扩展长度路径指向同一Engine根时，Host使用统一归属和锁身份，文件访问仍保留长路径能力。已有旧Host归属有冲突或不能安全证明时拒绝，不覆盖原归属或迁移SoulRun状态；新旧Host版本不应同时共享写入。Host自己的metadata根、digest、owners和锁目录也拒绝预置链接，普通存储故障仍按可重试发布失败诊断。此为SoulBot授权及元数据协调，非对任意本地目录并发替换的OS沙箱保证。

SQLite Session服务使用同一框架文件身份规则协调普通与扩展Windows路径：同物理库同App/用户/SID的进程内turn互斥，以及History/membership准入和同task跨服务重入，不因该前缀拼写分裂。实际I/O路径和已有stripe inode保留；没有扩展为网络文件系统或hardlink别名的任意保证，也没有把整回合锁升级为跨进程模型执行租约。

Stop按下时尚无响应header，稍后该请求学到精确Run ID后，取消失败回执仍携带捕获的App/用户/Session/RID及请求epoch。网页可以在原scope/history/ABA保护下提供显式Retry Stop；未知ID超时继续不猜目标，离页或新Run的晚回执不能取消新运行。原boolean stopRun兼容语义保持，网页使用详细回执区分已知失败和未知不确定。失败detach继续允许，不以503推断SoulRun业务是否结束，不自动重试、重新附着或重发执行。

Web/API共享dotenv优先级为已设进程值、明确agents目录、经验证的源码checkout根后备。源码证明使用实际无链接的src/soulbot/cli.py布局及SoulBot项目标记，不绑定某个build backend。wheel不额外搜索安装祖先或CWD；agents目录本身可以由调用参数指定。Agent局部overlay、ACP配置快照与现有插值合同不因此扩大。

Host文本围栏按已知invocation、author及branch分别增量观察正文和提交边界，兄弟分支正文或工具调用不能交接当前分支的Explain；全turn统计可以汇总。累计文本只推进对应游标，未闭合内容仍保留字面值。最终快照的重放抑制只针对对应回复文本，仍独立观察FunctionCall与activity的node_commit边界；普通工具不授予提交含义，已交付Explain不重复写入。完整出站副本使用同一语义的线性扫描；不把围栏呈现结果当作SoulRun节点或功能终态。

Engine引用展开除原单文件8MiB和正文10MiB限制外，每次调用还共享32次引用尝试、192次读取尝试、2MiB元数据和16MiB总读取预留预算。预留包含增长探测字节，失败读取不退还；归属复核也使用同一strict reader与预算。另有250ms协作式工作期限，只在操作间检查，不是单次文件I/O超时。耗尽后完整保留余下locator；canonical Event、native报告和原有前后归属/inode校验保持。此预算约束呈现工作量，不是模型token预算。

Runner发布的后台回复携带原Session lifecycle，发布前和Session SSE入队/出队均校验当前代次。Session专属订阅固定它建立时的代次，删建同App/用户/SID后须新建订阅；用户总流逐条检查事件代次。没有代次字段的自定义Bus publisher保留旧合同，但已入队副本仍绑定入队观察到的代次；它们不能被宣称具有原始发布代次证明。迟到的Stop收尾也须持有原渲染代次与消息对象，不能靠相同Session字符串及旧索引接管新气泡。

Session/user SSE的订阅清理覆盖整个响应生命周期，包括首次body前的header发送取消或异常；body迭代器显式关闭仍可幂等回收，不依赖它曾经启动。断连后不应保留为不存在客户端执行的metadata读取。KeepAlive本地退出在退休render epoch前收尾当前拥有的原气泡；同App/Session已接收的正文和草稿在回页或显式恢复读取失败时保持，不依赖首次history曾成功。初始错误占位不冒充成功history，切换身份仍清除旧正文。原气泡不能残留本地进行中计时；该收尾不发送执行取消，也不推断Host Run或SoulRun已结束。

Agent加载/登记时，显式SoulRun backend必须有其所需的Host绑定。没有私有目录且没有合法显式绑定的单文件入口会提前得到布局诊断；create_app无agents_dir的预载入口也在登记前给出同一类型码，而非登记成功后才表现为Session归属冲突。普通单文件/预载入口与合法显式绑定扩展保持，同名全局注册不能替代逐实例绑定。reload校验失败保留旧Agent/Runner和注册，布局错误返回固定code/hint，不把失败的新对象作为可服务Agent，也不自动创建目录或迁移Engine数据。
