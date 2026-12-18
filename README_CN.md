# SoulBot

**基于 AISOP 协议和 AIAP 包系统的 AI Agent 框架**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub-Actions-2088ff?logo=githubactions)](https://github.com/AIXP-Labs/SoulBot/actions)

[English](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/README.md) | 中文文档

[快速开始](#readme-quick-start) · [PyPI](#readme-pypi-install) · [源码安装](#readme-source-install) · [架构](#readme-architecture) · [配置](#readme-configuration) · [API](#readme-api) · [测试](#readme-testing) · [文档](#readme-docs)

## SoulBot 是什么？

SoulBot 是一个 Python 智能体框架。你可以在网页、终端或 Telegram 中使用 Agent，由 SoulBot 管理会话、调度任务和交付消息。[SoulACP](https://soulacp.dev) 负责连接模型提供方。Agent 选用 [SoulRun](https://soulrun.dev) 后，由它执行 AIAP 程序和 AISP 技能。

**本页面向 1.0.1。** 如果软件源还没有该版本，请从包含所需改动的[源码安装](#readme-source-install)。在 `v1.0.1` 标签创建前，可按文中的相对路径打开当前源码目录里的文件。

### 核心特性

- **多渠道对话。** 在网页查看流式回复，使用终端交互，或连接 Telegram 机器人。可重新打开已保存的会话，查看长任务进度。
- **选择模型提供方。** 支持 Claude Code、Codex CLI、OpenCode 和 Gemini CLI。在每个 Agent 的 `.env` 中选择一个后端。
- **用 Python 构建 Agent。** 将函数作为工具，按需把任务交给其他 Agent，或组合顺序、并行和循环工作流。
- **运行已审查的工作流。** 安装完整的 `*_aiap/` 程序或 `*_aisp/` 技能。AISOP 蓝图使用 `.aisop.json` 文件。SoulRun 执行已安装版本支持的审批检查。

---

<a id="readme-quick-start"></a>
<a id="user-content-readme-quick-start"></a>

## 快速开始

### 前置条件

- 使用 Python 3.11 或更新版本。安装包自带网页，无需单独构建前端。
- 要开始对话，从下表选择**一个**后端。通过 npm 安装工具或自行构建前端时才需要准备 Node.js 和 npm。Claude Agent ACP 需要 Node.js 22 或更高版本。
- 只想检查 Python 安装和生成 Agent 时，可直接跳到[安装](#readme-pypi-install)，完成两项索引检查后停止。这个过程不消耗模型额度。

| 工具 | 安装命令 | 认证方式 |
|------|----------|----------|
| [Claude Code](https://code.claude.com/docs/en/setup)（可选覆盖） | 使用 `CLAUDE_CODE_EXECUTABLE` 指定兼容 CLI | 为实际选中的 CLI 登录 |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp)（Claude 后端必需） | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login`（取决于 provider） |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [个人 Gemini CLI 访问](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals)已退役，使用受支持的 [Gemini API Key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key)或 [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai)凭据 |

> Claude/Codex 后端使用独立 ACP 适配器包；只升级全局 `claude` 或 `codex` 不会同步升级适配器及其内嵌 CLI。OpenCode/Gemini 则由 SoulACP 启动各自 CLI 的原生 ACP 模式。兼容下限及升级政策见 [DEPENDENCIES_CN.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES_CN.md)。

启动器使用 SoulACP 的公共 Provider 发现函数。SoulACP 负责支持的 Claude 适配器别名（`claude-agent-acp` 和 `claude-code-acp`）；SoulBot 不另行维护别名列表。

> 模板默认使用 Claude Code。改用 Codex CLI 时，请先确认当前账号可用的模型。模板中的型号不是对订阅权限或实际调用结果的保证。

### 认证与凭据

个人本机使用时，在提供方允许的范围内通过官方 CLI 流程登录自己的账号。妥善保管凭据，并遵守提供方条款。

使用 Claude Agent SDK 构建产品或共享服务时，使用 Claude Console API Key 或受支持的云服务凭据。登录由提供方自己的流程完成。请勿收集 Claude.ai 凭据或会话令牌，也不要使用个人 Claude 订阅代他人转发请求。详见 [Anthropic 的认证与凭据政策](https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use)。

<a id="readme-pypi-install"></a>
<a id="user-content-readme-pypi-install"></a>

### 安装

先查看 [PyPI 上可用的版本](https://pypi.org/project/soulbot/)，在新虚拟环境中选择一种安装方式。

1. 使用 Python 3.11 或更新版本运行 `python -m venv .venv`。必要时将解释器命令换成 `python3`。
2. 在 PowerShell 中运行 `.\.venv\Scripts\Activate.ps1`，在 Bash 或 Zsh 中运行 `source .venv/bin/activate`。
3. 软件源提供 1.0.1 后，可用下方命令安装带 SQLite 会话存储的版本。若暂时不可用，请按[源码安装说明](#readme-source-install)操作，再回到这里检查安装结果。

```bash
python -m pip install "soulbot[sqlite]>=1.0.1"
```

需要 Telegram 时改装 `soulbot[sqlite,telegram]>=1.0.1`。依赖下限包括 `soulacp>=0.2.7` 和 `soulrun>=1.0.4`。安装命令允许选用满足要求的更新版本。

<a id="readme-install-checks"></a>
<a id="user-content-readme-install-checks"></a>

无论使用哪种安装方式，都请在同一环境中检查三个包的版本、命令入口和依赖。

```bash
python -c "from importlib.metadata import version; print({name: version(name) for name in ('soulbot', 'soulacp', 'soulrun')})"
python -m soulbot --help
python -m pip check
```

### 首次运行准备

从**仓库以外**的父目录开始。下方命令会创建新的工作目录。若 `soulbot-agents` 已存在，请另取新名称。两条 `--check` 命令都应正常退出，且不会调用模型。

```bash
mkdir soulbot-agents
cd soulbot-agents
soulbot create my_agent
python -B my_agent/aiap/aiap_list.py --check
python -B my_agent/aisp/aisp_list.py --check
```

妥善保管 `my_agent/.env`，只开启一个后端。从 Claude 切换到 Codex 时，设置 `CLAUDE_CLI=false`、`CODEX_CLI=true`，并确认账号可以使用 `CODEX_MODEL` 指定的模型。基础模板在所有开关都关闭时仍会选择 Claude。

### 运行

在 `soulbot-agents` 目录启动网页，先关闭 Telegram。

```bash
soulbot web --agents-dir . --no-telegram
```

打开 `http://127.0.0.1:2026/dev-ui/`，选择 `my_agent`。如果页面没有显示该 Agent，先在同一地址检查以下接口。

若宿主设置了 `SOULBOT_API_KEY`，在浏览器登录提示中填写用户名 `soulbot`，密码填该密钥。遇到 `401` 时先核对认证，再排查 Agent 加载问题。不要把密钥写入网址。

| 只读请求 | 核对内容 |
|---|---|
| `GET /health` | `{"status":"ok"}` 只说明服务响应，不代表模型已登录或任务成功。 |
| `GET /version` | 比较 `version` 与已安装版本。受管部署另核对 `host_release`；普通安装可能显示 `unavailable`。 |
| `GET /list-apps` | 确认已加载的 Agent 中有 `my_agent`。 |
| `GET /agents/load-errors` | 查看启动时跳过某个 Agent 的原因。 |

这些检查不会向模型发送提示词。发送聊天消息可能消耗账号额度。新建 Agent 初始没有安装业务包。

使用终端可运行 `soulbot run my_agent`。单独启动 Telegram 前，先安装 Telegram 扩展并配置访问权限，再运行 `soulbot telegram my_agent`。

### 创建你自己的 Agent

`soulbot create my_agent` 生成以下文件。

```text
my_agent/
├── __init__.py                     # 导出 root_agent
├── agent.py                        # 显式 SoulRun backend；普通轮准备与独立 Host heartbeat 分支
├── .env                            # 本地后端配置，勿提交凭据
├── .env.example                    # 公共配置模板
├── aiap/                           # 初始空挂载目录 + aiap_list.py 注册表生成器
├── aisp/                           # 初始空挂载目录 + aisp_list.py + _shared/
├── prompt.aisp.aisop.json          # Host 内部总提示词资产；由 Python 读取 AISP JSON
└── heartbeat.aisp.aisop.json        # Host 心跳 AISP 蓝图
```

基础脚手架初始安装的 AIAP 包和 AISP 技能均为零：生成的索引分别包含 `packages: []` 和 `skills: []`。其中 prompt 和 heartbeat 是 Host 内部资产，不是已安装的业务包或技能。业务能力需显式安装经过独立审查的完整包；空索引不承诺任何业务能力或执行结果。

生成的 AISOP Agent 显式选择 `engine_backend='soulrun'`，使用已安装的 [SoulRun](https://soulrun.dev)，普通轮首次使用时在 `.soulrun_cache/` 创建运行记录。Heartbeat 由 Host 单独加载并渲染 AISP，不经过该普通轮的 SoulRun 调用。普通 `LlmAgent` 不会隐式执行 AISOP。SoulBot 负责宿主和呈现，SoulRun 负责匹配、工作流状态及门，SoulACP 负责客户端传输，provider CLI 负责其原生执行能力；引擎不复制进每个 Agent。

保留 `.env.example` 作为参考，只在本地编辑 `.env`。整个宿主共用的设置放在进程环境或共享配置文件中。

- **网页和 API** 先读取 Agent 工作目录的共享配置。已验证的源码仓还能从仓库根目录补充缺失值。安装 wheel 后不会向上搜索安装目录的父级。各 Agent 的专属配置只在导入该 Agent 时临时生效。
- **终端和 Telegram** 先读取所选 Agent 的目录，再读取父目录。命令行加载配置时保留进程中已有的值。独立 `telegram` 命令在读取父目录配置**之前**检查 `TELEGRAM_BOT_TOKEN`，请把令牌放在进程环境或该 Agent 的私有配置中。

---

<a id="readme-architecture"></a>
<a id="user-content-readme-architecture"></a>

## 架构

SoulBot 是框架，SoulRun 是执行器，SoulACP 是连接器：

| 组件 | 职责 |
|------|------|
| SoulBot | Agent 宿主、会话、调度、工具入口、渠道与网页展示 |
| SoulRun | 显式 AISOP 执行、节点/图状态、执行账本及已实现的门 |
| SoulACP | ACP 连接、CLI 生命周期及原生选项确认 |
| Provider CLI | 模型访问和该 CLI 自身的工具、权限与沙箱能力 |

### AISOP + AIAP + AISP

SoulBot 引入了三个核心概念：

| 概念 | 说明 |
|------|------|
| **AISOP V1.0.0** | AI Standard Operating Protocol — 基于 JSON 的蓝图协议，通过 **Mermaid 流程图或结构化 JSON flow**定义 Agent 行为的控制流 |
| **AIAP 包** | AI Application Package — 热插拔功能模块（`*_aiap/`），支持 `main.aisop.json` 入口 |
| **AISP 技能** | AI Skill Protocol — 目录包（`*_aisp/`），以 `aisp.aisop.json` 为权威入口，并携带 `aisp_contract`、non_negotiable 红线与人审门 |

AISOP 是唯一的蓝图执行协议：两种控制流均使用 `.aisop.json` 和
`user.content.aisop.main`。旧 AISIP 扩展名、内容键和协议声明会被明确拒绝，
不会静默转换，也不会改写已有执行记录。参见[迁移说明](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md#134-aisop-%E5%8D%95%E5%8D%8F%E8%AE%AE%E8%BF%81%E7%A7%BB)。

**核心理念**：流程图定义显式执行路径，prompt 提供上下文和约束，AISOP 使用 Mermaid 语法实现可视化。这种分离使控制流可审计、可版本控制并提高可复现性；模型输出仍取决于所选 CLI、模型和 provider。

```text
显式配置的 AISOP Agent：
SoulBot Runner -> agent.py: _router_instruction() -> 已安装的 soulrun.run(...)
    -> SoulRun 程序注册表、派发、状态及 HSAW
    -> LlmAgent (engine_backend='soulrun') -> SoulACP -> provider CLI
    -> 经校验的工具调用、Engine 提交及人类答复
    -> ACP 正文 + 独立 Host 核验投影 -> 用户
```

SoulRun 执行 AISOP，并校验其支持的运行状态、节点流转和人工门。契约声明需对应已安装执行器实际支持的机制。用运行回执核实执行过的检查、实际停机或人类处置结果。SoulACP 处理原生权限请求。提供方 CLI 和操作系统控制可用的原生工具。当前路由在多候选歧义时停下来询问用户（公理 0）。

### 治理域

AIAP 以三个职责域描述协议与运行时归属；这是责任分离，不代表当前维护者控制已经去中心化：

- **aisop.dev**（种子层）：定义按版本管理的 AISOP 格式。
- **aiap.dev**（权威层）：定义可演进的治理规则。
- **soulbot.dev**（宿主运行时）：宿主框架集成；已安装的 SoulRun 负责 AISOP 执行状态及门。

### 系统架构

```text
用户入口
├── CLI Terminal     →  soulbot run <agent_dir>
├── Web Dev UI       →  soulbot web --agents-dir <dir>
├── API Server       →  soulbot api-server --agents-dir <dir>
└── Telegram Bot     →  soulbot telegram <agent_dir>
         ↓
Runner
├── Agent 树执行    →  LlmAgent / SequentialAgent / ParallelAgent / LoopAgent
├── AISOP backend   →  仅显式选择时进入已安装 SoulRun
├── 工具调用        →  FunctionTool / AgentTool / TransferToAgentTool
├── CMD 系统       →  嵌入式命令（定时任务等）
├── Session 管理    →  InMemory / SQLite + State delta
├── EventBus        →  发布/订阅 + 过滤 + 优先级
└── 流式输出        →  partial Event → SSE / Telegram 打字机效果
         ↓
模型层
├── ModelRegistry    →  正则匹配模型名 → 适配器选择
└── ACPLlm           →  soulacp 库
     (soulacp 把 CLI 子进程封装为 JSON-RPC 客户端；
      支持 claude-acp/* | codex-acp/* | opencode-acp/* | gemini-acp/*)
```

---

## Agent 开发

每个示例对应一个独立 Agent。目录式 Agent 的 `root_agent.name` 应与目录名一致，单文件 Agent 则与文件名（不含扩展名）一致。替换 `my_agent/agent.py` 时保留名称 `my_agent`。

### 最简 Agent

```python
from soulbot.agents import LlmAgent

root_agent = LlmAgent(
    name="my_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="你是一个友好的助手。",
)
```

### 带工具的 Agent

```python
from soulbot.agents import LlmAgent

def get_weather(city: str) -> dict:
    """返回固定天气示例数据。"""
    return {"city": city, "temp": 25, "condition": "sunny"}

root_agent = LlmAgent(
    name="weather_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="用工具展示固定示例数据。",
    tools=[get_weather],
)
```

函数自动包装为 LLM 工具：函数名 → 工具名，docstring → 描述，type hints → JSON Schema。

对于 `claude-acp/*`，SoulBot 通过带认证的本机回环 MCP 端点声明这些宿主工具，
不再把伪工具指令嵌入用户文本。Claude 通过真实 MCP 选择工具；Python 函数仍由
SoulBot 按原有 callback、timeout、State、Event 与审计生命周期执行，不在第二个
MCP handler 中重复执行。这不保证跨崩溃的业务 exactly-once；见[原生工具桥契约](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md)。
普通文本 instruction 通过受信任 ACP Session 元数据传递，没有声明工具的 Agent 也适用。
AISP Host 路径则把稳定 Host 规则和 SDK 策略指纹放入受信任元数据；动态 SDK 材料、
Heartbeat 与用户数据保留在当前轮的单个 AISP query 中，不因此获得受信任策略身份。
动态材料保持请求局部且不会创建新池。受信任策略变化时，SoulBot 轮换 Claude provider
Session；不会用文本模拟旧角色历史。AISP query 是当前轮封装，不等同于原始用户消息。

对于 `codex-acp/*`，使用 `prompt_format="aisp_host"` 且声明 Host 工具的 Agent，
也通过带认证的 MCP 完成调用捕获、Host 执行和缓存结果领取。稳定 Host 策略使用
Codex 所声明的顶层 `systemPrompt` append 角色，与当前用户数据分离；缺少 HTTP MCP
或系统策略能力时明确拒绝。该路径仅接受已注册 MCP 桥的工具选择，不执行消息 JSON
或思考文本中的工具声明。缓存结果必须属于原生客户端及其原 Session。

**Codex 网页受限调用。** [SoulRun 命令桥](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md#codex-soulrun-command) 要求当前请求与正在执行的 SoulRun 任务匹配，并使用 `prompt_format="aisp_host"`。保持 `ACP_AUTO_APPROVE=false` 和 `ACP_ENABLE_FALLBACK=false`。如果已经配置原生权限处理器或额外的 MCP 服务，命令桥不会接管请求。最终宿主工具列表必须为空，即使 Agent 没有显式声明工具，运行时加入的 `search_history` 也算在内。

SoulACP 校验权限上下文。SoulBot 逐次核对 `soulrun_command` 的客户端、会话、调用 ID 和完整参数。SoulRun 执行获准的操作。包专用操作需要注册相应策略。单次许可不能代替待处理的人工决定，也不能授权无关的 Python 工具。

### 显式 Host 工具授权

ACP 权限回执和 CLI 沙箱不等于对 SoulBot 所执行全部 Python 函数的授权。
需要在 Host 入口实施静态工具策略时，将以下代码接在上面的 `get_weather` 示例之后，在运行 Agent 前配置回调：

```python
from soulbot.callbacks.tool_authorization import authorize_host_tools

root_agent.before_tool_callback = authorize_host_tools({"get_weather": True})
```

使用精确的已注册工具名和 bool 值。只有 `True` 放行；`False` 或缺项会在函数及
原回调执行前抛出 `HostToolAuthorizationDenied`。构造时复制策略，空映射拒绝全部
工具。未安装帮助器的 Agent 保持原行为。

需要保留已有回调时，将其通过 `before_tool_callback=existing_callback` 传入
`authorize_host_tools`。它只在允许后运行，保留原有的 `None`、缓存结果、异步和
异常语义。每个 Agent 独立构造策略；子 Agent 需要保护时也须明确安装。
布尔求值为 false 的可调用对象仍按框架原行为跳过。
这不是参数级验证、一次性人类同意或 Engine 的 HSAW 裁决。`ACP_AUTO_APPROVE`
保持原生 ACP 含义，不是全部 Host 函数的全局开关。函数调用事件可能只是调用尝试，
不代表函数体已执行。此帮助器不隔离不受信任的进程内代码。

### 多 Agent 路由

```python
from soulbot.agents import LlmAgent

billing = LlmAgent(name="billing", model="claude-acp/claude-opus-5-5",
                    description="处理账单问题",
                    instruction="你是账单专员。")

tech = LlmAgent(name="tech", model="claude-acp/claude-opus-5-5",
                description="处理技术问题",
                instruction="你是技术支持。")

root_agent = LlmAgent(
    name="router",
    model="claude-acp/claude-opus-5-5",
    instruction="根据用户问题转移到合适的专员。",
    sub_agents=[billing, tech],
)
```

每个 Agent 实例只能归属于一棵 Agent 树中的一个位置；工作流需要重复步骤时，应创建不同实例。`LlmAgent` 的直接子 Agent 名称必须唯一，框架保留的 `transfer_to_agent` 只解析已归属的直接子 Agent。`ParallelAgent` 与 `SequentialAgent` 仍可使用不同但同名的实例；并行 branch 会用稳定的 `@1`、`@2` 等后缀消歧。Agent 树边在构造后只读。稳定查找使用 `agent_path` 与 `find_agent_by_path()`；`find_agents(name)` 返回全部匹配，`resolve_agent(name)` 在歧义时明确失败。旧 `find_agent(name)` 保留首个匹配行为，但遇到重复名称会发出迁移警告。

### 工作流 Agent

下面是一个完整的顺序工作流，可替换 `my_agent/agent.py`。

```python
from soulbot.agents import LlmAgent, SequentialAgent

analyzer = LlmAgent(name="analyzer", model="claude-acp/claude-opus-5-5",
                    instruction="概括用户请求。")
responder = LlmAgent(name="responder", model="claude-acp/claude-opus-5-5",
                     instruction="回答用户请求。")
root_agent = SequentialAgent(name="my_agent", sub_agents=[analyzer, responder])
```

独立并行分支或重复步骤见[开发指南](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md)的 `ParallelAgent` 和 `LoopAgent` 示例。

Parallel 分支各自获得脱离的可变运行配置与 Session 快照，同时共享 invocation 级调用预算。`end_invocation` 或 escalation Event 被接受后，其余分支会被取消；若 Event 尚未被接受就关闭流，临时 State 与控制值会回滚。`LoopAgent.max_iterations` 必须是正整数，构造后被破坏的 Agent 树也会在工作流执行前被拒绝。

### AISP 技能与 aisp_store

`examples/simple/aisp_store/` 提供 7 个 AISP 示例技能。仓库示例 `Soul_Agent` 初始未安装 AIAP 程序或 AISP 技能。

| 技能 | 展示什么 |
|---|---|
| `aisp_creator_evolution_aisp` v1.1.1 | 安装后可通过对话创建和进化 AISP 技能 |
| `commit_message_helper_aisp` v1.2.0 | 离线生成并校验 Conventional Commits 提交信息，解释对应的 SemVer 影响 |
| `webapp_testing_aisp` v1.3.0 | research 驱动的进化链（v1.0 → v1.3），Playwright 网页测试 |
| `mcp_builder_aisp` v2.0.0 | MCP 服务器构建 —— SemVer MAJOR（谓词翻转）活案例 |
| `yijing_aisp` | 易经占卜 —— 引擎原生运行的第一个 AISP 技能 |
| `random_draw_aisp` | 无偏随机抽签（CSPRNG，离线）—— 由创建器技能端到端造出 |
| `redline_breach_test_aisp` | **门控探针**，适用于实现了对应检查的执行器。用运行回执核实是否在 `breach.step2` 停机 |

- **从源码仓库安装。** 将 `examples/simple/aiap_store/` 中的完整程序目录复制到 `examples/simple/Soul_Agent/aiap/`，或将 `examples/simple/aisp_store/` 中的完整技能目录复制到 `examples/simple/Soul_Agent/aisp/`。完整 AISP 技能还需要生成 `SKILL.md` 以满足 M7。在 Agent 目录中运行 `python -B aiap/aiap_list.py --json` 或 `python -B aisp/aisp_list.py --json`，扫描已安装目录并重建对应索引。
- **创建**：直接对话（如 `创建一个 AISP 技能:...`）—— 若多个创建器覆盖同一意图且未点名，路由会停下来问你（公理 0）；产物目录由所选创建器或显式输出路径决定，以实际回执为准。
- **通过 Web UI 安装。** 打开 `#/store`，从 GitHub Store 选择程序或技能，再选择支持安装的 Agent 目录。Store 下载到本地库时比较版本，确认后才替换已有副本。网页直接安装到 Agent 要求目标尚不存在。Agent 设置页也可从本地库安装或移除技能。

从本地库安装时，SoulBot 会在复制前和临时副本转正前检查已知凭据文件及特定包的运行记录。若导入被拒绝，请改用干净发行副本，原地保留私有配置、邮件数据库和生成的报告。手动复制目录会绕过安装器检查。

更新包后，在 Agent 目录运行 `python -B aiap/aiap_list.py --check` 或 `python -B aisp/aisp_list.py --check`。这两个命令只读比对索引与已发现的入口元数据。请另行核对必需资源。索引一致不能证明工具已获授权或业务已经完成。

---

<a id="readme-configuration"></a>
<a id="user-content-readme-configuration"></a>

## 配置

### .env 参考

基础脚手架和仓库示例的公开模板默认启用 Claude，预填的模型为 `claude-acp/claude-opus-5-5` 和 `codex-acp/gpt-6.2-sol`。当所选后端的模型设置缺失、为空或只含空白时，当前 Agent 使用下方对应的默认值。显式指定的模型 ID 优先。更新模板不会改写已有 Agent 文件或私有 `.env`。

```env
# LLM 后端（仅选择一个设为 true）
CLAUDE_CLI=true
CODEX_CLI=false
OPENCODE_CLI=false
GEMINI_CLI=false

# 各后端默认模型 ID，请确认账号可用
CLAUDE_MODEL=claude-acp/claude-opus-5-5
CODEX_MODEL=codex-acp/gpt-6.2-sol
OPENCODE_MODEL=opencode-acp/opencode/claude-opus-5
GEMINI_MODEL=gemini-acp/gemini-3-flash-preview

# 行为控制
ACP_ENABLE_FALLBACK=false     # 仅允许进入 prompt 前的可选 provider 回退
ACP_AUTO_APPROVE=false        # 新生成配置关闭原生 ACP 自动批准，可显式开启
SHOW_THOUGHTS=true            # 本地显示标准 typed ACP thought 文本

# Telegram（可选）
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_USER_IDS=
TELEGRAM_ALLOW_ALL_USERS=false
SOULBOT_TELEGRAM_SHARED_USER=false
```

重启恢复和保留策略属于宿主设置，请放在宿主进程环境或共享 `.env` 中，避免只写入单个 Agent 的配置。

```env
# 宿主重启恢复和会话运行记录保留策略
SOULBOT_RESUME_INTERRUPTED_RUNS=false
SOULBOT_RUN_RETENTION_DAYS=30 # 终态 Session 运行日志；0 表示不按时间清理

# 本地 OTel JSONL 保留策略默认关闭
SOULBOT_OTEL_RETENTION_ENABLED=false
```

网页使用 `--agents-dir` 下的共享文件。集成的 Telegram 从共享和各 Agent 的 `.env` 文件读取令牌和访问策略。模型选择写入各 Agent 的配置。详见[环境变量作用域](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md#%E5%8D%81%E7%8E%AF%E5%A2%83%E5%8F%98%E9%87%8F%E5%8F%82%E8%80%83)。

请逐个核对 Agent 生效的 `TELEGRAM_ALLOWED_USER_IDS`。Agent 文件中的空值会覆盖共享名单。
共用同一令牌的 Agent 须采用一致的访问策略、代理和超时配置。

Codex 的 reasoning、sandbox、approval、network 控制及 OpenCode 专用设置见仓库的 [`.env.example`](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/examples/simple/Soul_Agent/.env.example)；发行归档不携带 examples。扩大文件系统或网络权限前应审查权限配置。模型别名和动态切换属于 CLI/provider 能力；CLI 可能拒绝不支持的别名，或继续使用自身默认模型。

从 SoulBot 1.0.1 起，生效的 `ACP_AUTO_APPROVE` 缺失或为空字符串时，SoulBot 将原生自动批准设为 `false`。显式设置仍按原配置优先级，由 SoulACP 解析。使用 1.0.0 时，请显式设置 `ACP_AUTO_APPROVE=false`。

当前源码从受管 ACP 子进程环境移除 `SOULBOT_API_KEY` 和 `TELEGRAM_BOT_TOKEN` 两个宿主凭据，包括通过继承或显式配置传入的值。提供方凭据继续按原配置规则处理。

SoulACP 在 Agent 构造时读取 `ACP_ENABLE_FALLBACK`。旧模板名 `AUTO_APPROVE_PERMISSIONS`、`ENABLE_FALLBACK` 不是这两个开关的别名。原生权限批准不授予 Host 工具授权，也不满足 SoulRun 确认门；fallback 不授权重放已经进入 prompt 或可能执行过原生工具的请求。

### 发布身份与原生权限

`GET /version` 返回软件包版本。受管宿主还可以记录发行标识、源码摘要和前端摘要。网页页眉在有记录时显示发行标识。仅凭包版本无法确定部署了哪些文件。

由 SoulACP 确认提供方 CLI 实际接受的原生选项。显式指定不受支持的 Codex 组合，例如某些 `read-only` 或 `workspace-write` 请求，会在发送提示词前失败。请按[使用指南](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md)核对配置。未设置的选项沿用提供方默认值。不要为消除错误而改用 `full-access`。保存或重载配置后，即便选项受支持，也要由连接器确认是否生效。

### 运行时资源上限

`RunConfig` 默认对整次 invocation 限制 50 次 LLM 调用、200 次工具调用、单个模型响应 32 次工具调用、32 个 Parallel 分支以及 8 个同时执行的工具。模型历史在完整用户 Turn 边界投影，事件目标为 100，保守输入预算为 256,000 token；system instruction 与工具 schema 也计入该预算。当前 Turn 本身无法放入预算时，Runner 边界产生 typed budget error Event；直接构建请求会抛出 `HistoryTokenBudgetExceededError`。SoulBot 不会为缩短 prompt 删除底层 Session Event。只有在外部已有明确上限时，才应把 `max_history_events` 或 `max_history_tokens` 设为 `0`/`None`。

ACP adapter 在 Agent 构造时捕获不可变连接策略快照。timeout、pool、工作目录、工具能力、启动环境或凭据来源变化都会得到不同的不透明池身份。池诊断只公开策略与进程内引用，不公开凭据值、MCP 配置、Session ID 或子进程环境变量值。

### 模型名格式

| 格式 | 适配器 |
|------|--------|
| `claude-acp/<model>` | Claude Code |
| `codex-acp/<model>` | Codex CLI |
| `opencode-acp/<provider>/<model>` | OpenCode provider 与模型 |
| `gemini-acp/<model>` | Gemini CLI |

---

## CLI 命令

| 命令 | 说明 |
|------|------|
| `soulbot run <agent_path>` | 终端交互模式 |
| `soulbot web --agents-dir <dir>` | Web Dev UI + API Server |
| `soulbot api-server --agents-dir <dir>` | 仅 API Server（无 UI） |
| `soulbot telegram <agent_path>` | Telegram Bot |
| `soulbot create <name>` | 创建 Agent 项目脚手架 |

包已经可导入、但 console script 不在 `PATH` 时，可以用 `python -m soulbot`
替代 `soulbot`。在 `src/` 布局的源码仓库中，仍需先做 editable/普通安装，或显式设置
`PYTHONPATH=src`；这不是绕过安装的入口。

---

## Web Dev UI

从[快速开始](#readme-quick-start)创建的 Agent 工作目录启动：

```bash
soulbot web --agents-dir . --no-telegram
# 浏览器打开 http://127.0.0.1:2026/dev-ui/
```

网页通过 SSE 流式显示 Markdown，展示任务耗时，支持切换 Agent 和会话。DOMPurify 清洗模型生成的 HTML，内容安全策略限制页面可加载的资源。

- **商店**在替换本地下载前比较版本。可在 Agent 设置页安装或卸载本地 AISP 技能。
- **引擎视图**列出当前会话的 SoulRun 记录。新会话通过归属校验后，在首次引擎运行前显示空列表属于正常情况。
- **升级前已打开的标签页**可能仍指向已撤下的聊天脚本。如果聊天视图加载失败，先刷新并重新打开已保存的会话，再决定是否发新消息。

### 查看、停止与恢复

切换 Agent、会话或页面会断开当前页面的订阅，任务仍可在后台继续。已完成的回复从会话历史读取。任务进行中，网页先读取快照，再通过 SSE 跟随新事件。历史缺失时，网页还可以从运行日志恢复内容。查看已保存的内容不会重新执行节点或调用模型。

状态栏只显示经过限流的 `tool`、`plan` 和 `reasoning` 活动信息。这些临时信息不含原始命令、路径、参数或工具载荷。普通消息正文仍可能包含敏感内容。

**思考内容的显示设置**在创建 Agent 时生效。

- `SHOW_THOUGHTS` 默认为 `true`。标准 `agent_thought_chunk` 中的文本与回复按接收顺序进入 `Content`。
- 设置为 `false` 时，已识别的思考片段不会进入网页、Telegram、最终汇总内容或新写入的 SQLite 会话记录。普通 `agent_message_chunk` 和没有类型标记的消息即使看起来像推理，也会原样保留。已有历史不会被改写。
- 显示设置不控制模型的推理强度或费用。提供方策略允许时，兼容的 Claude 会话仍可能请求推理摘要。显式配置的 `MAX_THINKING_TOKENS=0` 和提供方原生控制仍然有效。

已核验但被模型漏发的 Engine 公开内容可由 Host 独立补漏投影展示，不替换、清空、摘要或重排 ACP 原文；详见[前端交付边界](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/frontend/README.md)。

| 遇到的情况 | 如何处理 |
|---|---|
| 离开页面或流式连接中断 | 重新打开同一会话。**恢复观察**读取已保存的事件并继续跟随原运行，不会新增模型请求。 |
| 暂时无法确认运行状态 | 页面保留已收到的文字并暂停发送。若要取消任务，可使用停止按钮。 |
| 已知运行编号，但停止失败 | **重试停止**只针对该次运行。切换 Agent 或会话、离开页面或发送新消息后，该选项失效。取消无法撤销已完成的写入。 |
| 任务报 `ACP_OUTCOME_UNKNOWN` | 发起新请求前先核对已保存的任务状态。即使还没有显示回复，工具也可能已经执行。 |
| 登录报 `ACP_AUTHENTICATION_FAILED` | 通过提供方重新登录。后端回退不会覆盖该错误。 |

提交提示词前，SoulBot 可能重试连接初始化，或在会话恢复被拒后重新建立连接。已提交的 ACP 提示词失败后不会自动重发。迟到的回调和隐藏页面不会接管新选择的会话。

标准网页和 Telegram 命令行入口把运行事件写入 `<agents-dir>/data/soulbot_runs.db`。嵌入式应用可以改用其他存储。默认 SQLite 日志在交付前提交事件。`COMPLETED/FAILED/CANCELLED` 记录默认保留 30 天。按时间清理时跳过 `RUNNING/INTERRUPTED` 记录。

重启时，宿主将原执行进程已失效的运行标为 `INTERRUPTED`。默认 `SOULBOT_RESUME_INTERRUPTED_RUNS=false`，恢复符合条件的任务前会先询问。设为 `SOULBOT_RESUME_INTERRUPTED_RUNS=true` 时，符合条件的执行可从已记录的节点接续，或继续已获授权的供给等待。SoulRun 会先检查引擎兼容性。与当前引擎不兼容的运行及缓存应留给原引擎处理。

### 开发与网络访问

普通 `soulbot web` 默认提供已构建的静态 UI，且不会安装 npm 依赖。仅在独立开发副本中启用 `--frontend-watch` 或 `SOULBOT_FRONTEND_WATCH`。在独立 Python 环境中为该副本做 editable 安装，并使用独立的 Agent 目录、运行数据和端口。先运行 `npm --prefix frontend ci`，watcher 会使用本地 Vite，重建该副本的 `src/soulbot/server/static/`。需要显式关闭时使用 `--no-frontend-watch`。

默认绑定本机回环，未设置 `SOULBOT_API_KEY` 时本机访问无需认证。绑定远程地址则必须设置密钥。

PowerShell：

```powershell
$env:SOULBOT_API_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(32))")
soulbot web --agents-dir . --host 0.0.0.0 --no-telegram
```

macOS/Linux：

```bash
export SOULBOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
soulbot web --agents-dir . --host 0.0.0.0 --no-telegram
```

浏览器认证用户名使用 `soulbot`，密码使用上述密钥；已设置的密钥必须为 32–4096 个字符，且不含空白或控制字符。API 客户端可发送 `Authorization: Bearer <key>` 或 `X-SoulBot-API-Key: <key>`。默认 CORS 允许 `http://127.0.0.1:5173` 和 `http://localhost:5173`。只为明确可信的来源设置 `SOULBOT_CORS_ORIGINS`。HTTP 请求体上限为 1 MiB。

已知回环监听还会对所有方法校验 HTTP `Host` 的本机绑定名与端口。保留公开主机名的反向代理需显式设置精确列表，如 `SOULBOT_ALLOWED_HOSTS=bot.example.com:443,127.0.0.1:2026`，该列表替换默认本机名单。如果浏览器使用的可信公开来源与后端来源不同，上例还应设置 `SOULBOT_CORS_ORIGINS=https://bot.example.com`。通配符和转发头不授予信任。此项补充 API key 与 CORS 边界，代理和端口语义详见 GUIDE。 名单条目省略端口时会允许该主机的任意端口，要限制端口请显式写出。请求未带端口时，按 ASGI 协议推断 HTTP 为 80，HTTPS 为 443。

以上命令提供明文 HTTP；API Key 不加密传输中的凭据或内容。应限制为私有访问，或在远程
访问时使用可信 TLS 反向代理，并保留 [SECURITY.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/SECURITY.md) 说明的 Host/Origin 检查。

<a id="readme-api"></a>
<a id="user-content-readme-api"></a>

### 主要 API 端点

API Server 运行后可打开 `/docs` 查看完整的交互式 OpenAPI 文档。常用端点包括：

| 路由 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/version` | GET | 包版本与已记录的 Host 发布身份 |
| `/cli-info` | GET | CLI 显示信息，不能证明当前会话的实际模型或登录状态 |
| `/list-apps` | GET | 列出已加载的 Agent |
| `/agents/load-errors` | GET | 查看启动时被跳过的 Agent 及原因 |
| `/apps/{name}` | GET | Agent 详情 |
| `/run` | POST | 同步执行 |
| `/run_sse` | POST | SSE 流式执行 |
| `/runs` | POST | 启动持久 Session Run（`202`） |
| `/apps/{app}/users/{user}/sessions/{session}` | GET | 读取已保存的会话 |
| `/apps/{app}/users/{user}/sessions/{session}` | DELETE | 检查活动任务和停止待决的任务后删除会话 |
| `/apps/{app}/users/{user}/sessions/{session}/engine/stopped/end` | POST | 结束停止待决的引擎运行，保留会话 |
| `/apps/{app}/users/{user}/sessions/{session}/active-run` | GET | 查询一个 Session 的活跃 Run |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/snapshot` | GET | 读取指定 Session Run 的快照 |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs` | GET | 列出该会话的引擎记录，最新在前 |
| `/apps/{app}/users/{user}/sessions/{session}/engine/runs/{cache}/view` | GET | 按所选记录查看引擎进度 |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/events` | GET | 按 SSE 游标重放并跟随已提交 Event |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/cancel` | POST | 显式取消 Run |
| `/apps/{app}/users/{user}/sessions/{session}/events/stream` | GET | 订阅一个完整复合身份的会话事件 |
| `/observability/health` | GET | 不含绝对路径的遥测文件状态 |
| `/observability/acp-pools` | GET | 经白名单过滤的 ACP 池运行态与有效策略 |
| `/observability/session-runs` | GET | 不含内容的 Run Journal 健康与计数 |
| `/aiap-store/programs` | GET | 列出 GitHub 店的 AIAP 程序（带 `local_version`）|
| `/aisp-store/skills` | GET | 列出 GitHub 店的 AISP 技能（带 `local_version`）|
| `/aisp-store/download` | POST | 下载到本地库（`overwrite=true` 允许替换）|
| `/aisp-store/install` | POST | 安装到支持的 Agent（`overwrite=true` 允许替换）|
| `/agents/{name}/aisps` | GET | agent 已挂载的 AISP 技能 |
| `/aisp-library` | GET | 本地 `aisp_store/` 库存 |

Store API 调用方先判断版本策略，再决定是否设置 `overwrite=true`。网页会比较版本并请求确认。

路径中的 `{app}`（参数名 `app_name`）选择 `/list-apps` 中的 Agent。持久化时，宿主优先使用配置的 `cli_name`，未配置时使用路由名。会话键由 `app_name + user_id + session_id` 组成，运行日志还会加上 `run_id`。入口 Agent 名称用于审计，同一会话可以切换 Agent。请对动态路径段进行编码，用户和会话 ID 中不要包含 `/`。

**删除会话前先检查是否有运行中的任务。** 同一会话只允许一个活动任务。此时再次启动任务或尝试删除会话都会返回 `409 SESSION_RUN_ACTIVE`。

如果本会话最近一次 SoulRun 执行已停止并等待决定，删除请求会返回 `409 SESSION_HAS_STOPPED_RUN`。只想结束运行并保留对话时，请使用上表的结束接口。只有在用户明确选择“结束并删除”后，才给删除请求加上 `?end_stopped=true`。仍有活动运行时不能删除。执行器未能结束待决运行时，会话也会保留。

删除成功后，一并清理会话事件、关联的运行日志和该会话的聊天历史。SQLite 可能复用释放出的页面，数据库文件不会立即缩小。

当前支持的部署画像是本地或可信单租户。服务 API Key 只认证一个信任域，不提供面向互不信任租户的对象级授权。`InMemoryArtifactService` 不跨重启保留；Session/Event 持久化不等于通用工作流检查点；Plugin 是可信进程内代码；完整 Turn 的严格顺序只在单进程内保证。多 Worker 部署必须采用单写进程，或按完整 Session 身份做粘性路由。

AIAP 程序、AISP 技能、Python 工具和插件都可能以 SoulBot 进程的权限执行代码，请只安装经过审查且来源可信的内容。

核心安装已包含 OpenTelemetry API。如果使用 SQLite 且需要可选的 SDK 和导出器，从软件源安装 `soulbot[sqlite,observability]>=1.0.1`，或在源码根目录运行 `python -m pip install -e ".[sqlite,observability]"`。

---

## Telegram Bot

1. 从 [@BotFather](https://t.me/BotFather) 获取 Bot Token
2. 将 Bot Token 和允许的用户 ID 写入私有 `my_agent/.env`
3. 在 Agent 工作目录运行 `soulbot telegram my_agent`

独立 Telegram 入口在加载父目录配置前，从进程或 Agent 私有配置读取 `TELEGRAM_BOT_TOKEN`。如需网页集成 Telegram，在共享或 Agent 配置中设置令牌，运行 `soulbot web --agents-dir . --telegram`。同一令牌只运行一个轮询进程。只用网页时传入 `--no-telegram`。

在 Telegram 中使用 `/help` 查看全部 Bot 命令，包括 Session 与多 Agent 管理命令。

特性：纯文本增量交付、长消息自动分割、多 Agent 路由（InlineKeyboard 切换）。

通过逗号分隔的 `TELEGRAM_ALLOWED_USER_IDS` 设置允许名单。名单为空时，Telegram 默认拒绝请求。确需公开 Bot 时，可显式设置 `TELEGRAM_ALLOW_ALL_USERS=true`。非空允许名单始终优先。单用户私有 Bot 可只配置一个允许 ID，并设置 `SOULBOT_TELEGRAM_SHARED_USER=true`，使 Web 与 Telegram 使用同一用户身份。Session 的列出和切换仍严格限定在当前 Agent；切换 Agent 后恢复目标 Agent 自己最近的 Session。多个 Telegram 用户绝不能启用共享用户模式。临时路由缓存默认以 LRU 限制为 10,000 个身份，可用正整数 `SOULBOT_TELEGRAM_MAX_TRACKED_USERS` 调整；驱逐缓存不会删除持久会话。

---

## 定时任务

调度指令必须包含 JSON 对象。用户请求只读查询任务列表时，Agent 可输出 `<!--SOULBOT_CMD:{"service":"schedule","action":"list","timeout":5}-->`。只有收到 `add` 成功回执后，才能确认任务已经创建。

- 支持 Once（一次性）、Interval（间隔）和 Cron（定时）。Cron 默认使用服务器本地时间，
  也可通过 `timezone` 指定 IANA 时区，例如 `America/New_York`。
- Agent 可以为其他 Agent 安排任务。AISOP 调度任务携带完整蓝图。
- 重启后恢复符合条件的持久化定时器。一次性任务冷恢复时需要尚未到期的绝对 `run_at`。
  已开始执行的工作不会通过定时器恢复获得额外的执行机会。

触发器和恢复规则详见[调度指南](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/src/soulbot/docs/schedule_guide.md)。

---

## 项目结构

```text
SoulBot/
├── .github/workflows/        # CI 与手动触发验证
├── frontend/                 # Vue Web Dev UI
├── src/soulbot/              # 框架源码
│   ├── agents/               # Agent 系统 (LlmAgent, Sequential, Parallel, Loop)
│   ├── tools/                # 工具系统 (FunctionTool, AgentTool)
│   ├── models/               # ACPLlm + ModelRegistry（委托给 soulacp 库）
│   ├── runners/              # Runner (驱动 Agent 执行)
│   ├── sessions/             # Session (InMemory / SQLite)
│   ├── server/               # Web/API Server (FastAPI + SSE)
│   ├── connect/              # 通道连接器 (Telegram)
│   ├── commands/             # CMD 命令系统 (嵌入式命令)
│   ├── scheduler/            # 定时任务
│   ├── templates/            # Agent 脚手架模板
│   └── cli.py                # CLI 入口
├── examples/simple/          # 示例 Agent 与公开 Store
│   └── Soul_Agent/           # 含 AIAP 和 AISP 安装目录的 Agent 脚手架
├── tests/                    # Python 回归测试套件
├── docs/                     # 文档
├── tools/                    # 维护与运维工具
├── DEPENDENCIES*.md          # 已验证依赖基线与策略
├── start.py                  # 简单开发启动器
└── pyproject.toml            # 项目配置
```

---

<a id="readme-testing"></a>
<a id="user-content-readme-testing"></a>

## 测试

在独立的开发或打包副本中做前端验证。以下构建命令输出到该副本的 `build/web-ui-check/`。生产维护按已签发的静态清单交付资源。

在独立测试环境中安装与 CI 相同的 Python extras。

```bash
python -m pip install -e ".[dev,sqlite,telegram,observability]"
```

```bash
# 核心非 live 回归测试（仓库默认口径）
python -m pytest -q -m "not live"

# Python 静态检查
python -m ruff check src tests tools start.py

# 文档链接、围栏、Python 语法、快照哈希、隐私形态与本机路径检查
python -m tools.check_docs

# 扫描已提交的树。未提交的文件需单独审查。
python -B -m tools.check_release_privacy --tree HEAD

# 可选的本地体积检查。增加 --base-ref HEAD 才会与 HEAD 比较已跟踪文件的体积。
python -m tools.repo_size_report --tracked-only --check

# 完整本地工作树报告，包括已忽略缓存与运行数据
python -B -m tools.repo_size_report

# 仅预览。不要将发行归档所在目录列入清理范围。
python -B -m tools.cleanup_local_artifacts

# 指定模块
python -m pytest tests/test_agents/ -q

# 在隔离副本中运行。Vite 会清空输出目录。
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

### 可选的真实模型测试

下列命令使用真实账号，可能产生费用。先取得授权并明确请求预算，在独立工作目录中只执行获准的范围。常规 CI 排除真实模型测试。跳过的用例不能证明调用成功。

| 范围 | 默认选择器 | 验证内容 |
|---|---|---|
| Codex Runner | `codex-acp/gpt-5.6` | 回复、流式输出和会话行为 |
| Claude 工具 | `claude-acp/opus` | Python 工具调用 |
| Codex 宿主授权 | `codex-acp/default` | Python 工具允许和拒绝，不验证原生权限事件或 `soulrun_command` |

两组 Codex 测试都从 `SOULBOT_CODEX_LIVE_MODEL` 读取**完整选择器**，例如账号支持时可填 `codex-acp/gpt-6.2-sol`。宿主授权用例要求在 pytest 进程中显式设置 `ACP_AUTO_APPROVE=false`，仅修改 Agent 的 `.env` 不够。验收网页对话时还需单独核对该会话实际选中的模型和交付结果。

按需选择一条命令。最后一条使用 Bash 语法。

```bash
# 仅 Codex Runner
python -m pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v --timeout=300

# 仅 Claude 工具
python -m pytest -m live tests/e2e/test_e2e_live.py::TestToolCalling -v --timeout=300

# 仅 Codex 宿主授权
ACP_AUTO_APPROVE=false python -m pytest -m live_codex tests/e2e/test_host_tool_authorization_codex_live.py -v --timeout=300
```

### CI 检查范围

[CI 工作流](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/.github/workflows/ci.yml) 定义了下列检查。请在 [GitHub Actions](https://github.com/AIXP-Labs/SoulBot/actions) 选择具体提交查看实际运行结果。

- Ubuntu 和 Windows 在 Python 3.11–3.15 上运行非真实模型测试。Windows 独立作业要求系统支持原生符号链接，且指定的 40 个用例逐项通过。缺少权限或跳过用例均不算通过。
- Ubuntu 使用 Node.js 22.23.1、24.18.0 和 26.5.0 构建网页。对照源码仓内的现用构建产物，并按清单核对历史兼容文件。
- 其余作业检查 AIBP 示例工具并审计依赖。打包作业扫描已提交的 Git 文件树，逐一核对 wheel 和源码包内的静态文件与源码仓是否一致，再验证干净安装的 wheel。

**历史验证范围。** 2026-12-05 的 SoulBot 1.0.1 候选 Windows 隔离网页验收使用 SoulRun 1.0.1 和 SoulACP 0.2.7，通过 Claude Agent ACP 0.115.0 连接 Claude Opus 5.5，通过 Codex ACP 2.13.0 连接 Codex 6.2 Sol。两路均完成同一业务用例，验证了完整终答、两项引用、持久化回读，以及浏览器、Web 宿主和直系 ACP 进程的自然退出。 这不是当前 `soulrun>=1.0.4` 组合的验收结果。

<details>
<summary>查看 2026 年 7 月的历史测试记录</summary>

### 历史测试基线（2026-07-31）

以下保留2026年7月31日记录的历史快照，不代表最新源码组合的完整验收。
后续维护及资格范围见 [CHANGELOG.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md)。Linux 各行在 WSL2 Ubuntu 中使用与
GitHub Actions 相同的命令和版本矩阵原生执行；独立 Windows smoke job 也已在
本机干净 Python 3.12 环境中等价复现。这些结果不冒充 GitHub 托管 Runner 的
执行结果。

| 范围 | 环境 | 结果 |
|---|---|---:|
| 核心非 live 套件 | 干净 Windows smoke，Python 3.12.9 | 依赖闭包、Ruff、文档、Engine、治理均通过；2,742 passed，13 skipped，12 deselected |
| 核心非 live 矩阵 | WSL2 Ubuntu，Python 3.11.13 / 3.12.13 / 3.13.5 / 3.14.6 | 每个版本 2,752 passed、12 deselected、0 skipped |
| Execute Engine v6.14.21 | Windows 与 WSL2 Ubuntu | 366 passed、Windows 1 条符号链接 skip；契约/预算报告与内置治理哈希门均通过、0 finding |
| 已认证 live provider | Claude Code 2.1.217（8）+ Codex CLI 0.144.5（4） | 手动授权 12 passed，耗时 225.79 秒 |
| 前端（快照中的本机运行） | Windows，Node 24.15.0 | 16 个文件 / 62 tests passed、审计漏洞 0、type-check/build 通过 |
| 前端矩阵 | WSL2 Ubuntu，Node 22.23.1 / 24.18.0 / 26.5.0 | 每版 16 个文件 / 62 tests、审计漏洞 0、build 通过；跨版本及 Windows bundle 差异 0 |
| AIBP 示例工具 | Windows 与 Ubuntu 的 Python 3.10 / 3.14 | 每次版本/平台运行 110 passed |
| 安全与软件包 | Ubuntu 与 Windows 验证 | Bandit 中高危 0、pip-audit 漏洞 0、wheel/sdist 检查通过 |
| 文档与体积 | Windows 与 WSL2 Ubuntu | 93 个已跟踪 / 174 个活动工作树 Markdown、8 个完整性清单、0 finding；CI 提交投影为 828 个跟踪文件 / 12,110,621 bytes，体积门通过 |

该历史快照中的12条 deselected 是有意隔离的真实 provider 测试；当时已在人类明确授权下
手动执行并全部通过，但仍不进入普通 Pull Request CI。13 条 Windows skipped
属于平台能力分支，原生 Linux 已选中并通过这些分支。当时工作流已在 Ubuntu
矩阵之外加入独立 `windows-latest` smoke job，但尚未提交和推送，因此没有该job的远端回执。
当前托管CI状态仍以GitHub Actions事实为准，不能由这份历史快照推定。

</details>

---

## 安装选项

### PyPI

已发布包的安装与运行见 [PyPI 快速开始](#readme-pypi-install)。需要使用仓库源码时，参见下节。

<a id="readme-source-install"></a>
<a id="user-content-readme-source-install"></a>

### 源码安装

先克隆仓库，选择要使用的修订，再安装。参见[发行记录](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md)和[依赖及锁政策](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES_CN.md)。仓库根 `uv.lock` 记录开发和测试组合，pip 源码安装按 `pyproject.toml` 解析，生产维护依据正式发行证明和相应恢复工件。

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot
```

**运行本地源码**时，先激活独立虚拟环境，在仓库根目录选择一条可编辑安装命令。网页和终端使用默认会话存储时，第一条即可。

```bash
# 网页和终端，带 SQLite
python -m pip install -e ".[sqlite]"

# 加装 Telegram
python -m pip install -e ".[telegram,sqlite]"

# 核心开发，含 SQLite
python -m pip install -e ".[dev,sqlite]"

# 开发并启用 Telegram、SQLite 和可观测性
python -m pip install -e ".[dev,telegram,sqlite,observability]"
```

新建 Agent 时，回到[安装检查](#readme-install-checks)并使用独立工作目录。使用仓库自带的示例时，留在仓库根目录，按[运行源码仓示例](#readme-checkout-example)操作。

#### 安装远端 Git 版本

以下 Git 命令使用远端默认分支，内容可能与本地源码和 1.0.1 不同。它们不会为本地 `start.py` 配置源码环境。

```bash
# 仅安装核心库。默认 CLI、网页和 API 会话还需要 sqlite。
python -m pip install git+https://github.com/AIXP-Labs/SoulBot.git
```

也可以在独立的 Agent 工作目录用 `uvx` 运行。

```bash
# 在专用的 Agent 目录中按需创建 Agent
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot create my_agent

# 配置新 Agent 的 .env 后再启动网页
uvx --from "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git" soulbot web --agents-dir . --no-telegram
```

`uvx` 网页命令要求所选目录已含有效 Agent。仓库示例可从源码副本获得。详细的安装与发布说明见 [INSTALL.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/INSTALL.md)。

<a id="readme-checkout-example"></a>
<a id="user-content-readme-checkout-example"></a>

#### 运行源码仓示例

请先在当前仓库完成含 `sqlite` 的可编辑安装，在仓库根目录执行下列命令。仅在 `.env` 不存在时复制模板，保留已有私有配置。

PowerShell：

```powershell
$envFile = 'examples\simple\Soul_Agent\.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath examples\simple\Soul_Agent\.env.example -Destination $envFile -ErrorAction Stop
}
```

macOS/Linux：

```bash
if [ ! -e examples/simple/Soul_Agent/.env ]; then
  cp examples/simple/Soul_Agent/.env.example examples/simple/Soul_Agent/.env
fi
```

打开 `examples/simple/Soul_Agent/.env`，把且仅把一个 LLM 后端设为 `true`（Claude、Codex、OpenCode 或 Gemini）。

`python start.py --check` 要求 Python 从当前仓库导入 SoulBot。它还检查依赖和本地 Agent 的发现情况。检测到任一支持的 CLI 即可通过 CLI 检查。请另行核对所选后端、登录状态和实际调用的模型。

```bash
python start.py --check
```

检查失败先修复环境。通过后按需只选一个入口。打开已有的 Agent 可能恢复定时任务和心跳；`--no-telegram` 只关闭 Telegram。

```bash
python start.py --no-telegram --on-port-conflict exit

# Web Dev UI（浏览器打开 http://127.0.0.1:2026/dev-ui/）
soulbot web --agents-dir examples/simple --no-telegram

# 终端交互模式
soulbot run examples/simple/Soul_Agent

# Telegram Bot
soulbot telegram examples/simple/Soul_Agent
```

网页端口被占用时，`start.py` 根据标准输入是否连接终端决定默认行为。连接终端时询问，其他情况下退出。自动化任务建议显式指定 `--on-port-conflict exit`。

- `next` 使用建议端口。换端口不会隔离 Agent、存储或配置。若已核实现有实例的归属，启动器还会关闭 Telegram，除非显式传入 `--telegram`。
- `replace` 请求已核实的实例正常退出。超时后，交互用户可以输入 PID 进行确认，也可以用 `--force-replace` 预先授权强制退出。启动器会复核租约和进程身份，保留身份不明的进程。

---

<a id="readme-docs"></a>
<a id="user-content-readme-docs"></a>

## 文档

本页的版本链接指向 `v1.0.1`。发布标签创建前，请在当前源码副本打开 `docs/README.md` 查阅对应文档；不要把链接当作发布或 CI 通过的证明。

| 文档 | 说明 |
|------|------|
| [docs/README.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/README.md) | 文档所有权、权威源、镜像、生成记录与校验门禁 |
| [GUIDE.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GUIDE.md) | 完整使用指南 |
| [INSTALL.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/INSTALL.md) | 安装、打包与发布 |
| [DEPENDENCIES.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES.md) / [DEPENDENCIES_CN.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/DEPENDENCIES_CN.md) | 已验证依赖基线、锁文件、升级策略与兼容性例外 |
| [SECURITY.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/SECURITY.md) | 安全政策与漏洞报告（中英） |
| [CONTRIBUTING.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CONTRIBUTING.md) / [CONTRIBUTING_CN.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CONTRIBUTING_CN.md) | 贡献流程 |
| [GOVERNANCE.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/GOVERNANCE.md) | 项目治理与决策 |
| [CODE_OF_CONDUCT.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CODE_OF_CONDUCT.md) | 社区行为准则（公理 0 对齐） |
| [CHANGELOG.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/CHANGELOG.md) | 发布历史含安全修复 |
| [docs/guide/01-function-call-guide.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/01-function-call-guide.md) | Function Call 开发指南 |
| [docs/guide/02-soulbot-cmd-guide.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/02-soulbot-cmd-guide.md) | SoulBot CMD 开发指南 |
| [docs/guide/03-acp-native-tool-bridge.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/docs/guide/03-acp-native-tool-bridge.md) | Claude 与 Codex ACP 原生 Host 工具桥与安全契约 |
| [frontend/README.md](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/frontend/README.md) | Web UI 开发、测试、构建输出与 bundle 所有权 |

---

## AIXP Labs [aixp.dev](https://aixp.dev)

AIXP Labs 开发并维护以下核心项目：

| 项目 | 描述 | 网站 |
|------|------|------|
| [HSAW](https://hsaw.dev) | 人类主权与福祉 —— Axiom 0 白皮书（基石） | hsaw.dev |
| [AIZP](https://aizp.dev) | AI Zenith-Zero Protocol —— 运行时行为对齐 | aizp.dev |
| [AIIP](https://aiip.dev) | AI Intent Protocol（AI 意图协议）—— 意图树治理、优先级与反馈 | aiip.dev |
| [AIKP](https://aikp.dev) | AI Knowledge Protocol（AI 知识协议）—— 长期知识组织、导航与治理 | aikp.dev |
| [AIJP](https://aijp.dev) | AI Job Protocol（AI 作业协议）—— 可调度的工作树与作业图 | aijp.dev |
| [AINP](https://ainp.dev) | AI Neogenesis Protocol（AI 创生协议）—— 可治理的生成项目：计划 + 内容 + 证据 | ainp.dev |
| [AILP](https://ailp.dev) | AI List Protocol —— agent 发现与能力广告 | ailp.dev |
| [AIVP](https://aivp.dev) | AI Value Protocol —— 国际商务、加密资产结算 | aivp.dev |
| [AIRP](https://airp.dev) | AI RMB Protocol —— 中国大陆商务、人民币持牌结算 | airp.dev |
| [AIBP](https://aibp.dev) | AI Bot Protocol —— 社交通信与信任 | aibp.dev |
| [AIAP](https://aiap.dev) | AI Application Protocol —— 治理与合规 | aiap.dev |
| [AISP](https://aisp.dev) | AI Skill Protocol —— 目录式技能包，以 AISOP 技能入口和可执行契约绑定为核心 | aisp.dev |
| [AISOP](https://aisop.dev) | AI Standard Operating Protocol —— 流程程序定义 | aisop.dev |
| [AIXPStore](https://aixpstore.dev) | AIAP 程序与 AISP 技能官方市场 —— 发现、发布和分发 AI 能力包 | aixpstore.dev |
| [SoulSkill](https://soulskill.dev) | AISP 技能参考库 & 多 CLI 插件分发 | soulskill.dev |
| [SoulAgent](https://soulagent.dev) | 任何 CLI / SDK / IDE 直接调用的 drop-in AI agent | soulagent.dev |
| [SoulBot](https://soulbot.dev) | AI agent 运行时 & 自编排框架（定时、建 agent、agent 间通信） **（本项目）** | soulbot.dev |
| [SoulRun](https://soulrun.dev) | 一个调用的 AISOP 执行引擎 —— 为任何宿主运行 AIAP 程序与 AISP 技能 | soulrun.dev |
| [SoulACP](https://soulacp.dev) | 适配库 —— 桥接 CLI 工具与 LLM 提供方 | soulacp.dev |

---

## ⚠️ 免责声明

本软件为**实验性**软件，仅供**研究和教育用途**。不适用于生产环境。使用风险由用户自行承担。作者对因使用本软件造成的任何损害不承担责任。完整条款见 [LICENSE](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE)（Apache 2.0）。

---

## 许可证

[Apache License 2.0](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/LICENSE) - Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulBot V1.0.1. [www.soulbot.dev](https://soulbot.dev)

<a id="values-philosophy"></a>

## ⚓ 价值观与哲学 (Alignment & Philosophy)

### Axiom 0: [HSAW | Human Sovereignty and Wellbeing](https://hsaw.dev)

- **No HITL, HSAW.**
  *人类主权与福祉是第零公理，无需虚伪的人机协同。*
- **No w.a.s.h, Real h.s.a.w.**
- **人非蝼蚁，人为道。**
- **We are not beggars. We the People.**
