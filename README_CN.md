# SoulBot

**基于 AISOP 协议和 AIAP 包系统的 AI Agent 框架**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub-Actions-2088ff?logo=githubactions)](https://github.com/AIXP-Labs/SoulBot/actions)

[English](README.md) | 中文文档

[快速开始](#readme-quick-start) · [职责与架构](#readme-architecture) · [配置](#readme-configuration) · [API](#readme-api) · [测试](#readme-testing) · [文档](#readme-docs)

## SoulBot 是什么？

SoulBot 是一个基于 Python 的 AI Agent 框架，通过 CLI 子进程使用 ACP 协议（由 [soulacp](https://soulacp.dev) 驱动）连接 LLM。使用账号认证的 CLI 时，无需在 SoulBot 中保存模型提供商 API Key。显式选择 AISOP 的 Agent 以 **AISOP 蓝图**（`.aisop.json`，Mermaid 流程图或结构化 JSON flow）定义行为，并通过 **AIAP 包**（`*_aiap`）扩展能力，使执行结构与治理约束显式、可审计、可版本控制，同时提高可复现性。

### 核心特性

- **CLI 接入 LLM** — 通过 Claude Code、Codex CLI、OpenCode 或 Gemini CLI 子进程接入，由 [soulacp](https://soulacp.dev) 驱动
- **多后端切换** — 在 `.env` 中用一个设置选择 Claude、Codex、OpenCode 或 Gemini provider
- **AISOP 协议** — 显式启用的 Agent 使用 `.aisop.json`（Mermaid 流程图或结构化 JSON flow）蓝图
- **AIAP 包系统** — 热插拔功能包（`*_aiap`），支持 AISOP 入口，即插即用扩展 Agent 能力
- **AISP 技能** — 目录式 AI 技能包（`*_aisp/`）在 `aisp.aisop.json` 中声明契约红线和人工审批。SoulRun 执行技能，并强制执行已绑定到受支持机制的审批门。
- **Agent 组合** — 单 Agent、多 Agent 路由、Sequential / Parallel / Loop 工作流
- **工具系统** — Python 函数自动包装为 LLM 可调用工具
- **多通道接入** — 终端 CLI、Web Dev UI、Telegram Bot
- **流式输出** — Web UI 使用 SSE，Telegram 使用增量消息更新

SoulBot 提供 Agent 宿主，管理会话、调度、消息交付和网页恢复。SoulRun 执行
AIAP 程序和 AISP 技能，SoulACP 负责连接模型提供方。详见[职责与架构](#readme-architecture)。

---

<a id="readme-quick-start"></a>

## 快速开始

### 前置条件

- Python 3.11+。
- 按下表使用 npm 安装适配器或 CLI，或者自行构建网页界面时，需要 Node.js 和 npm。
- 至少安装并配置下表中的一个后端。

| 工具 | 安装命令 | 认证方式 |
|------|----------|----------|
| [Claude Code](https://code.claude.com/docs/en/setup)（可选覆盖） | 使用 `CLAUDE_CODE_EXECUTABLE` 指定兼容 CLI | 为实际选中的 CLI 登录 |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp)（Claude 后端必需） | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.114.0"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.13.0"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login`（取决于 provider） |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [个人 Gemini CLI 访问](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals)已退役，使用受支持的 [Gemini API Key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key)或 [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai)凭据 |

> Claude/Codex 后端使用独立 ACP 适配器包；只升级全局 `claude` 或 `codex` 不会同步升级适配器及其内嵌 CLI。OpenCode/Gemini 则由 SoulACP 启动各自 CLI 的原生 ACP 模式。安装命令沿用 SoulACP 0.2.7 的建议。兼容下限及升级政策见 [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md)。

启动器使用 SoulACP 的公共 Provider 发现函数。SoulACP 负责支持的 Claude 适配器别名（`claude-agent-acp` 和 `claude-code-acp`）；SoulBot 不另行维护别名列表。

> **推荐组合：** 使用账号认证的 Claude Code 搭配 **Claude Opus 5.5+**，或 Codex CLI 搭配 **Codex 6.2 Sol+**。可用模型及 CLI 侧模型切换能力取决于已安装的 CLI 版本、账号或订阅以及 provider。

### 安装

请使用 V1.0.0 的源码副本安装。若从 GitHub 克隆，请先确认当前检出的是目标提交。
发行日期见[发行记录](CHANGELOG.md)。从包索引安装 SoulBot 前，请先确认对应发行包已可用。

安装要求批准来源能够解析 `soulacp>=0.2.7` 和 `soulrun>=1.0.1`。任一必需发行包不可用时应停止安装。公开索引的可用性和本地 wheel 的资格分别核实。

仓库根 `uv.lock` 用于开发和测试，解析公开的 SoulACP 0.2.7 与 SoulRun 1.0.1。pip 源码安装按 `pyproject.toml` 解析。归档锁保留对应历史快照。生产维护依据正式发行证明、对应恢复工件及运维记录。 详见[依赖及锁政策](DEPENDENCIES_CN.md)。

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot
```

按 [INSTALL.md](INSTALL.md) 中的步骤创建并激活虚拟环境，再运行以下命令。

```bash
python -m pip install -e ".[sqlite]"
```

终端、Web 与 API 命令默认使用 SQLite Session 持久化，因此快速开始安装 `sqlite`
extra。Telegram 还需要 `telegram`：使用
`python -m pip install -e ".[sqlite,telegram]"`。仅作库使用并显式选择服务时，仍可仅安装核心包。

### 首次运行准备

首次运行时仅在 `.env` 尚不存在时复制示例，保留已有配置和受版本控制的模板文件。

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

打开 `.env`，把且仅把一个 LLM 后端设为 `true`（Claude、Codex、OpenCode 或 Gemini）。

### 运行

`python start.py --check` 检查当前仓库、Python 环境以及本机 CLI 和 Agent 的发现情况。模型登录和真实请求需另行验证。

```bash
# 核对本地启动前提
python start.py --check

# 简单模式（一键启动 Web Dev UI）
python start.py

# Web Dev UI（浏览器打开 http://127.0.0.1:2026）
soulbot web --agents-dir examples/simple

# 终端交互模式
soulbot run examples/simple/Soul_Agent

# Telegram Bot
soulbot telegram examples/simple/Soul_Agent
```

请求的 Web 端口被占用时，`start.py` 只在交互式终端提供三个选项：使用建议端口、
替换经过租约验证的 SoulBot 实例，或安全退出（默认）。后台任务、stdin 重定向和 CI
绝不等待输入，必须通过 `--on-port-conflict next|replace|exit` 明确选择策略。替换会先请求
Uvicorn 优雅退出；`--force-replace` 只有在 PID、端口、命令和随机实例令牌仍全部匹配时
才允许强制兜底，未知进程不会被终止。并行实例仍共享同一个 `agents-dir` 运行数据，且除非
显式传入 `--telegram`，否则会关闭第二个 Telegram polling。

### 创建你自己的 Agent

```bash
soulbot create my_agent
```

生成以下文件：

```text
my_agent/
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

脚手架已生成 `.env` 和 `.env.example`，编辑 `.env` 选择后端。Web/API 先加载 agents
目录的共享配置，再以经验证的 SoulBot 源码checkout根目录配置作后备；wheel安装不会搜索安装祖先，也不额外搜索CWD的dotenv。Agent 专属值只在导入该 Agent 时临时
覆盖。进程级设置应放在共享环境中。`run`/`telegram` 则加载所选 Agent 目录及其父目录；
这些 CLI dotenv 加载不会覆盖已经设置的进程变量。

然后运行：

```bash
soulbot run my_agent
```

---

<a id="readme-architecture"></a>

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
不会静默转换，也不会改写已有执行记录。参见[迁移说明](GUIDE.md#134-aisop-单协议迁移)。

**核心理念**：流程图定义显式执行路径，prompt 提供上下文和约束，AISOP 使用 Mermaid 语法实现可视化。这种分离使控制流可审计、可版本控制并提高可复现性；模型输出仍取决于所选 CLI、模型和 provider。

```text
显式配置的 AISOP Agent：
SoulBot Runner -> agent.py: _router_instruction() -> 已安装的 soulrun.run(...)
    -> SoulRun 程序注册表、派发、状态及 HSAW
    -> LlmAgent (engine_backend='soulrun') -> SoulACP -> provider CLI
    -> 经校验的工具调用、Engine 提交及人类答复
    -> ACP 正文 + 独立 Host 核验投影 -> 用户
```

SoulRun 是 AISOP 执行器。契约红线只有绑定到已安装执行器实际支持的 `enforced_by` 机制，才由该机制强制执行；仅有声明不证明全部门已执行，也不构成 OS 沙箱。应按实际运行回执确认停机和人类处置结果。当前路由在多候选歧义时停下来询问用户（公理 0）。

### 治理域

AIAP 以三个职责域描述协议与运行时归属；这是责任分离，不代表当前维护者控制已经去中心化：

- **aisop.dev**（种子层）：定义不可变的格式结构。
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
    """获取城市天气。"""
    return {"city": city, "temp": 25, "condition": "sunny"}

root_agent = LlmAgent(
    name="weather_agent",
    model="claude-acp/claude-opus-5-5",
    instruction="你可以查询任何城市的天气。",
    tools=[get_weather],
)
```

函数自动包装为 LLM 工具：函数名 → 工具名，docstring → 描述，type hints → JSON Schema。

对于 `claude-acp/*`，SoulBot 通过带认证的本机回环 MCP 端点声明这些宿主工具，
不再把伪工具指令嵌入用户文本。Claude 通过真实 MCP 选择工具；Python 函数仍由
SoulBot 按原有 callback、timeout、State、Event 与审计生命周期执行，不在第二个
MCP handler 中重复执行。这不保证跨崩溃的业务 exactly-once；见[原生工具桥契约](docs/guide/03-acp-native-tool-bridge.md)。
普通文本 instruction 通过受信任 ACP Session 元数据传递，没有声明工具的 Agent 也适用。
AISP Host 路径则把稳定 Host 规则和 SDK 策略指纹放入受信任元数据；动态 SDK 材料、
Heartbeat 与用户数据保留在当前轮的单个 AISP query 中，不因此获得受信任策略身份。
动态材料保持请求局部且不会创建新池。受信任策略变化时，SoulBot 轮换 Claude provider
Session；不会用文本模拟旧角色历史。AISP query 是当前轮封装，不等同于原始用户消息。

对于 `codex-acp/*`，使用 `prompt_format="aisp_host"` 且声明 Host 工具的 Agent，
也通过带认证的 MCP 完成调用捕获、Host 执行和缓存结果领取。稳定 Host 策略使用
Codex 所声明的顶层 `systemPrompt` append 角色，与当前用户数据分离；缺少 HTTP MCP
或系统策略能力时明确拒绝。该路径仅接受已注册 MCP 桥的工具选择，不执行消息 JSON
或思考文本中的工具声明。缓存结果必须属于原生客户端及其原 Session。传统 Codex
文本 instruction 和无 Host 工具 Agent 保持原路径。官方 SoulACP 0.2.7 提供类型化
权限请求和由客户端校验的权限上下文。工具授权依据应用权限策略和 SoulBot 独立的
Host 工具检查。未发布的 `soulacp==0.2.6+codex259` wheel 验收仅适用于当时的候选。

### 显式 Host 工具授权

ACP 权限回执和 CLI 沙箱不等于对 SoulBot 所执行全部 Python 函数的授权。
需要在 Host 入口强制执行静态整工具策略时，显式安装工具前置回调：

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

```python
from soulbot.agents import LlmAgent, SequentialAgent, ParallelAgent, LoopAgent

# 顺序执行
root_agent = SequentialAgent(name="pipeline", sub_agents=[analyzer, responder])

# 并行执行
root_agent = ParallelAgent(name="parallel", sub_agents=[search, summarize])

# 循环执行
root_agent = LoopAgent(name="refiner", sub_agents=[draft, review], max_iterations=3)
```

Parallel 分支各自获得脱离的可变运行配置与 Session 快照，同时共享 invocation 级调用预算。`end_invocation` 或 escalation Event 被接受后，其余分支会被取消；若 Event 尚未被接受就关闭流，临时 State 与控制值会回滚。`LoopAgent.max_iterations` 必须是正整数，构造后被破坏的 Agent 树也会在工作流执行前被拒绝。

### AISP 技能与 aisp_store

`examples/simple/aisp_store/` 提供 7 个 AISP 示例技能。仓库示例 `Soul_Agent` 初始未安装 AIAP 程序或 AISP 技能。

| 技能 | 展示什么 |
|---|---|
| `aisp_creator_evolution_aisp` v1.1.0 | 安装后可通过对话创建和进化 AISP 技能 |
| `commit_message_helper_aisp` v1.2.0 | 离线生成并校验 Conventional Commits 提交信息，解释对应的 SemVer 影响 |
| `webapp_testing_aisp` v1.3.0 | research 驱动的进化链（v1.0 → v1.3），Playwright 网页测试 |
| `mcp_builder_aisp` v2.0.0 | MCP 服务器构建 —— SemVer MAJOR（谓词翻转）活案例 |
| `yijing_aisp` | 易经占卜 —— 引擎原生运行的第一个 AISP 技能 |
| `random_draw_aisp` | 无偏随机抽签（CSPRNG，离线）—— 由创建器技能端到端造出 |
| `redline_breach_test_aisp` | **硬门探针**：故意违反自己的红线 —— 合规 runtime 必须在 `breach.step2` 停机。克隆后可亲手验证 |

- **从源码仓库安装。** 将 `examples/simple/aiap_store/` 中的完整程序目录复制到 `Soul_Agent/aiap/`，或将 `examples/simple/aisp_store/` 中的完整技能目录复制到 `Soul_Agent/aisp/`。在 Agent 目录中运行 `python -B aiap/aiap_list.py --json` 或 `python -B aisp/aisp_list.py --json`，扫描已安装目录并重建对应索引。
- **创建**：直接对话（如 `创建一个 AISP 技能:...`）—— 若多个创建器覆盖同一意图且未点名，路由会停下来问你（公理 0）；产物目录由所选创建器或显式输出路径决定，以实际回执为准。
- **通过 Web UI 安装。** 打开 `#/store`，从 GitHub Store 选择程序或技能，再选择安装到哪个 Agent。Store 显示版本状态，并在覆盖较新的本地版本前发出警告。Agent 设置页也可从本地库安装或移除技能。

---

<a id="readme-configuration"></a>

## 配置

### .env 参考

basic 脚手架和仓库示例的公开模板将模型设为 `claude-acp/claude-opus-5-5` 和 `codex-acp/gpt-6.2-sol`，默认启用 Claude。仅将一个后端开关设为 `true`，并使用 CLI 账号公布的可用模型。下方别名值为示例。

```env
# LLM 后端（仅选择一个设为 true）
CLAUDE_CLI=true
CODEX_CLI=false
OPENCODE_CLI=false
GEMINI_CLI=false

# Claude 和 Codex 模板默认值，其他 provider 为示例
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

# Host 会话 Run 保留策略
SOULBOT_RUN_RETENTION_DAYS=30 # 终态 Session 运行日志；0 表示不按时间清理

# 本地 OTel JSONL 保留策略默认关闭
SOULBOT_OTEL_RETENTION_ENABLED=false
```

Web/API 的 Telegram、Run 保留和本地遥测设置放在宿主进程环境或 `--agents-dir` 下的共享 `.env`。Agent 的后端和模型配置放在各自的 `.env`。详见[环境变量作用域](GUIDE.md#十环境变量参考)。

Codex 的 reasoning、sandbox、approval、network 控制及 OpenCode 专用设置见仓库的 [`.env.example`](https://github.com/AIXP-Labs/SoulBot/blob/main/examples/simple/Soul_Agent/.env.example)；发行归档不携带 examples。扩大文件系统或网络权限前应审查权限配置。模型别名和动态切换属于 CLI/provider 能力；CLI 可能拒绝不支持的别名，或继续使用自身默认模型。

`ACP_AUTO_APPROVE` 与 `ACP_ENABLE_FALLBACK` 在 Agent 构造时由 SoulACP 读取。
旧模板名 `AUTO_APPROVE_PERMISSIONS`、`ENABLE_FALLBACK` 不是这两个开关的别名。
原生权限批准不授予 Host 工具授权，也不满足 SoulRun 确认门；fallback 不授权重放
已经进入 prompt 或可能执行过原生工具的请求。

### 发布身份与原生权限

SoulBot管理会话、调度、消息及网页恢复；SoulRun执行图/节点和业务账本；SoulACP连接模型并确认原生选项。`GET /version`保留发行版本，并可返回已记录的Host发布ID、源码集与前端构建摘要；网页页眉显示该发布ID。缺少发布清单时显示身份未记录，不根据安装版本推断已部署改动。

Codex旧权限变量是请求配置。当前不能准确应用的显式组合会在模型调用前拒绝，不再只告警后继续；既有env中未支持的read-only/workspace-write等组合需要明确调整。未设置时保留provider默认值；不要为消除错误自动改成full-access。已支持的明确full-access请求仍须由连接器确认。保存/重载不等于权限已生效，详见[使用指南](GUIDE.md)。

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

```bash
soulbot web --agents-dir examples/simple
# 浏览器打开 http://127.0.0.1:2026
```

功能：安全清洗的 Markdown 实时渲染、SSE 流式输出、长任务活动与已用时间状态、单次请求停止控制、Agent 切换、Session 管理、暗色主题、**Store 页**（从 GitHub 浏览/下载/安装 AIAP 程序**与 AISP 技能**，**版本感知**：Up to date / Update x→y / 本地更新时警告后安全覆盖）、**按 Agent 管理 AISP 技能**（设置页一键装/卸本地库技能；SoulRun 加载可写的技能目录时刷新注册表）。模型控制的 HTML 经过 DOMPurify 清洗，并在限制性 Content Security Policy 下提供。

请求型与后台 SSE 连接均归属于当前选中的完整 Agent 与 Session 身份。切换 Agent、Session 或页面只分离订阅者，不取消后台 Run。完成内容直接读取已保存的 Session 历史；活跃 Run 先取得有界持久快照，再接实时 SSE；特定缺失或失败历史才走 Journal 恢复。显示历史不会重执节点或调用模型。身份与请求代际阻止迟到回调写入其他会话。

ACP 长任务状态条只消费 allowlist 内经过限流的 `tool`、`plan`、`reasoning` 活动元数据，不携带原始命令、路径、参数或工具负载；activity 仍是临时事件。这不代表普通 ACP 正文经过全面隐私清洗，正文可能自然包含这些信息。

`SHOW_THOUGHTS` 是 Agent 构造时冻结的本地披露策略，默认 `true`。为 `true` 时，标准 `agent_thought_chunk` 与 message 文本按同一接收顺序、逐字进入普通 `Content`；为 `false` 时，只有严格解析成功的标准 thought chunk 会在进入 Web、Telegram、最终累计 `Content` 和新 Session SQLite 前被丢弃，所有 `agent_message_chunk` 即使看起来像推理也保持字符和顺序不变。无法提供 typed update 的兼容客户端全部按 message 处理，禁止内容猜测。Web 仍只使用本次请求的一个回复框；Telegram 持续编辑同一条纯文本回复，仅在平台硬限制处分片。兼容的近期 Claude Session 在 Provider 策略允许时会独立请求 summarized reasoning，因此 `false` 不是 reasoning effort 或成本开关；显式 `MAX_THINKING_TOKENS=0` 与 Provider 原生控制仍优先。已有 Session 历史不会被追溯改写。

已核验但被模型漏发的 Engine 公开内容可由 Host 独立补漏投影展示，不替换、清空、摘要或重排 ACP 原文；详见[前端交付边界](frontend/README.md)。

点击 **Stop** 会显式取消当前 Session Run 并请求 Provider 停止；单纯离开页面不会取消。如果针对已知 Run ID 的 Stop 请求失败，页面会保留已收到的文字和错误提示，脱离本地观察，并提供针对原 Run 的显式 Retry Stop。切换 Agent/Session、离开页面或发送新消息都会使该重试入口失效。此 Retry Stop 操作绝不自动重试、重新附着观察或重放执行。取消无法回滚此前已经完成的写入。因此 `ACP_OUTCOME_UNKNOWN` 绝不自动重放；应先检查持久化任务状态，再在同一 SoulBot Session 中继续。

观察流中断不能证明该 Run 已结束。状态元数据不可用时，页面会保留已收到的文字和已知 Run 目标，将状态显示为未确认，保留 Stop 并禁用 Send。Resume Observation 会显式读取并重新附着到原 Run，绝不启动新执行。经核验的终态记录会移除该 Run 的控制入口。切换 Agent 或 Session、离开页面都会使旧观察范围失效。

ACP prompt错误即使提到上下文溢出，或尚未收到文字，也不能证明原生工具尚未执行；SoulBot不会因此自动轮换会话并重发该prompt。只有尚未进入prompt调用的连接初始化或会话恢复拒绝，才可按原预算受控重试。显式`ACPAuthenticationError`以`ACP_AUTHENTICATION_FAILED`终止，全局fallback选项不覆盖此结果；重新认证或明确发起新的请求属于单独的调用者操作。

Web/Telegram 的每次运行都会在公开 Event 边界之后写入 `<agents-dir>/data/soulbot_runs.db`。SQLite 提交先于订阅者投递，重放时不翻译、不摘要，也不重组 ACP Event JSON。`COMPLETED/FAILED/CANCELLED` 默认保留 30 天，`RUNNING/INTERRUPTED` 不做按龄清理。进程重启后可恢复已经提交的显示内容，并且只把失效 runtime 所有的活跃记录标为 `INTERRUPTED`；UI 用独立状态条呈报中断，不改写 ACP 回复，也不会自动恢复模型任务执行。

Session 列表、创建和删除操作也使用单调递增的所有权代际。旧 Agent 的迟到响应，包括 A -> B -> A 切换中的第一个 A，不能覆盖当前列表或选择；批量删除部分失败时，界面会先按服务端真实状态重同步，再报告失败。

隐藏 Chat 页面的延迟初始加载不能创建或选择 Session。重新进入尚未完成初始化的页面时，会由新的激活周期完成初始化。Send后的辅助Session刷新同样受调用方所有权约束，过期隐藏续体不能自动创建或修改选择。可靠终态snapshot会退休对应Run的观察控制，即使随后历史投影失败；已收到的内容与单独的历史提示继续保留。若Stop先于响应header，随后该请求学到Run ID而取消失败，将沿相同scope/epoch规则提供针对该精确目标的Retry Stop，不再误报为未知编号；取消与执行都不会自动重放。

普通 `soulbot web` 默认提供已构建的静态 UI，且不会安装 npm 依赖。仅在独立开发副本中启用 `--frontend-watch` 或 `SOULBOT_FRONTEND_WATCH`。在独立 Python 环境中为该副本做 editable 安装，并使用独立的 Agent 目录、运行数据和端口。先运行 `npm --prefix frontend ci`，watcher 会使用本地 Vite，重建该副本的 `src/soulbot/server/static/`。需要显式关闭时使用 `--no-frontend-watch`。

默认仅允许本机回环访问。绑定远程地址时必须设置 `SOULBOT_API_KEY`，否则命令会拒绝启动。

PowerShell：

```powershell
$env:SOULBOT_API_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(32))")
soulbot web --agents-dir examples/simple --host 0.0.0.0
```

macOS/Linux：

```bash
export SOULBOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
soulbot web --agents-dir examples/simple --host 0.0.0.0
```

浏览器认证用户名使用 `soulbot`，密码使用上述密钥；密钥至少 32 个字符。API 客户端可发送 `Authorization: Bearer <key>` 或 `X-SoulBot-API-Key: <key>`。跨域访问默认只允许回环地址；仅为明确可信的来源设置 `SOULBOT_CORS_ORIGINS`。HTTP 请求体上限为 1 MiB。

已知回环监听还会对所有方法校验 HTTP `Host` 的本机绑定名与端口。保留公开主机名的反向代理需显式设置精确列表，如 `SOULBOT_ALLOWED_HOSTS=bot.example.com:443,127.0.0.1:2026`，该列表替换默认本机名单；通配符和转发头不授予信任。此项补充 API key 与 CORS 边界，代理和端口语义详见 GUIDE。

以上命令提供明文 HTTP；API Key 不加密传输中的凭据或内容。应限制为私有访问，或在远程
访问时使用可信 TLS 反向代理，并保留 [SECURITY.md](SECURITY.md) 说明的 Host/Origin 检查。

<a id="readme-api"></a>

### 主要 API 端点

API Server 运行后可打开 `/docs` 查看完整的交互式 OpenAPI 文档。常用端点包括：

| 路由 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/version` | GET | 包版本与已记录的 Host 发布身份 |
| `/cli-info` | GET | 服务器 CLI 分组与检测到的 provider 显示信息 |
| `/list-apps` | GET | 列出所有 Agent |
| `/apps/{name}` | GET | Agent 详情 |
| `/run` | POST | 同步执行 |
| `/run_sse` | POST | SSE 流式执行 |
| `/runs` | POST | 启动持久 Session Run（`202`） |
| `/apps/{app}/users/{user}/sessions/{session}/active-run` | GET | 查询一个 Session 的活跃 Run |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/events` | GET | 按 SSE 游标重放并跟随已提交 Event |
| `/apps/{app}/users/{user}/sessions/{session}/runs/{run}/cancel` | POST | 显式取消 Run |
| `/apps/{app}/users/{user}/sessions/{session}/events/stream` | GET | 订阅一个完整复合身份的会话事件 |
| `/observability/health` | GET | 不含绝对路径的遥测文件状态 |
| `/observability/acp-pools` | GET | 经白名单过滤的 ACP 池运行态与有效策略 |
| `/observability/session-runs` | GET | 不含内容的 Run Journal 健康与计数 |
| `/aiap-store/programs` | GET | 列出 GitHub 店的 AIAP 程序（带 `local_version`）|
| `/aisp-store/skills` | GET | 列出 GitHub 店的 AISP 技能（带 `local_version`）|
| `/aisp-store/download` | POST | 下载到本地库（`overwrite` = 版本感知更新）|
| `/aisp-store/install` | POST | 安装到 Agent（`overwrite` = 版本感知更新）|
| `/agents/{name}/aisps` | GET | agent 已挂载的 AISP 技能 |
| `/aisp-library` | GET | 本地 `aisp_store/` 库存 |

URL 中的 `{app}`（实际参数 `app_name`）是已注册 Agent 的路由名，可从 `/list-apps` 获取。持久化 Session 的 `app_name` 使用宿主 `cli_name`，未配置时才回退为路由名。因此 Session 主键是完整的 `app_name + user_id + session_id` 三元组，不只是 `session_id`。Run Journal 使用同一三元组再加 `run_id`，不重复保存 `agent_name`。每个完整 Session 身份只允许一个活跃 Run；重复启动或删除活跃 Session 返回 `409 SESSION_RUN_ACTIVE`。`agent_name` 仍是入口审计字段而不是 Session 主键，因此同一会话仍可切换 Agent。动态 URL 段统一执行百分号编码；通过 API 创建的 user 与 Session ID 不得包含 `/`，因为编码后的斜杠无法在 ASGI 路由中保持为一个可寻址路径段。

删除非活跃 Session 时，会同时清理其正式 Session Event、耐久 Run/Event 日志和安全作用域内的聊天历史。DELETE 响应会返回逻辑删除计数；SQLite 物理压缩有意延后，因此 `.db` 文件可能保留可复用页而不会立即缩小。

当前支持的部署画像是本地或可信单租户。服务 API Key 只认证一个信任域，不提供面向互不信任租户的对象级授权。`InMemoryArtifactService` 不跨重启保留；Session/Event 持久化不等于通用工作流检查点；Plugin 是可信进程内代码；完整 Turn 的严格顺序只在单进程内保证。多 Worker 部署必须采用单写进程，或按完整 Session 身份做粘性路由。

AIAP/AISP 包、Python 工具和 Plugin 可能以 SoulBot 进程权限执行本地代码，只应安装经过审查的可信仓库内容。OpenTelemetry exporter 是可选能力；安装 `.[observability]` 后启用，核心 Web/API 不依赖 OTel。

---

## Telegram Bot

1. 从 [@BotFather](https://t.me/BotFather) 获取 Bot Token
2. 将 Bot Token 和允许的用户 ID 写入私有 `.env`
3. 运行：`soulbot telegram examples/simple/Soul_Agent`

配置 Bot Token 后，可用 `soulbot web --agents-dir examples/simple` 同时运行 Web 和 Telegram。
只运行网页时加上 `--no-telegram`。

在 Telegram 中使用 `/help` 查看全部 Bot 命令，包括 Session 与多 Agent 管理命令。

特性：纯文本增量交付、长消息自动分割、多 Agent 路由（InlineKeyboard 切换）。

通过逗号分隔的 `TELEGRAM_ALLOWED_USER_IDS` 设置允许名单。名单为空时，Telegram 默认拒绝请求。确需公开 Bot 时，可显式设置 `TELEGRAM_ALLOW_ALL_USERS=true`。非空允许名单始终优先。单用户私有 Bot 可只配置一个允许 ID，并设置 `SOULBOT_TELEGRAM_SHARED_USER=true`，使 Web 与 Telegram 使用同一用户身份。Session 的列出和切换仍严格限定在当前 Agent；切换 Agent 后恢复目标 Agent 自己最近的 Session。多个 Telegram 用户绝不能启用共享用户模式。临时路由缓存默认以 LRU 限制为 10,000 个身份，可用正整数 `SOULBOT_TELEGRAM_MAX_TRACKED_USERS` 调整；驱逐缓存不会删除持久会话。

---

## 定时任务

Agent 可以用 `<!--SOULBOT_CMD:-->` 提交调度命令，收到调度成功回执后才能确认已创建任务。

- 支持 Once（一次性）、Interval（间隔）和 Cron（定时）。Cron 默认使用服务器本地时间，
  也可通过 `timezone` 指定 IANA 时区，例如 `America/New_York`。
- Agent 可以为其他 Agent 安排任务。AISOP 调度任务携带完整蓝图。
- 重启后恢复符合条件的持久化定时器。一次性任务冷恢复时需要尚未到期的绝对 `run_at`。
  已开始执行的工作不会通过定时器恢复获得额外的执行机会。

触发器和恢复规则详见[调度指南](src/soulbot/docs/schedule_guide.md)。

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

# 只读 tracked 体积与相对基线增长门禁
python -m tools.repo_size_report --tracked-only --check

# 完整本地工作树报告，包括已忽略缓存与运行数据
python -B -m tools.repo_size_report

# 安全清理预览；依赖、构建产物和已完成执行的临时文件必须显式加入
python -B -m tools.cleanup_local_artifacts --include-dependencies --include-build --include-execution-temp

# 指定模块
python -m pytest tests/test_agents/ -q

# 在隔离副本中运行前端安全测试和 bundle 构建
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

真实模型测试单独手动运行，会使用已认证 CLI 的账户额度。先取得测试授权；需要控制 provider 调用范围时使用仅 Codex 的命令；隔离由测试工作目录与配置保障。它们不进入上述非 live 测试或普通 PR CI。

仅 Codex 的 Runner 套件默认使用 `codex-acp/gpt-5.6`。需要切换时，将
`SOULBOT_CODEX_LIVE_MODEL` 设为 CLI 公布的模型 ID。示例 Agent 使用自身的模型配置，网页业务闭环走独立验收入口。

```bash
# 仅 Codex
python -m pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v --timeout=300

# 全部已配置 providers；仅在全部均获授权时运行
python -m pytest -m live tests/e2e/ -v --timeout=300
```

本仓库的 CI 配置为 Ubuntu Python 套件、Windows smoke 和独立的 Windows 原生符号链接检查分别配置 Python 3.11–3.15。Ubuntu 前端矩阵使用 Node.js 22.23.1、24.18.0 和 26.5.0，并将隔离构建与已提交的活动静态资源逐项对照。历史兼容资源按清单校验。这些版本是工作流目标。 见[本地 CI 工作流](.github/workflows/ci.yml)。

### 历史测试基线（2026-07-31）

以下保留2026年7月31日记录的历史快照，不代表最新源码组合的完整验收。
后续维护及资格范围见 [CHANGELOG.md](CHANGELOG.md)。Linux 各行在 WSL2 Ubuntu 中使用与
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

当前源码的 [CI 工作流](.github/workflows/ci.yml) 定义了 Python、Node.js 矩阵，以及示例、安全、打包和前端检查。在 [GitHub Actions](https://github.com/AIXP-Labs/SoulBot/actions) 中选择要核验的提交，查看正式仓实际运行的工作流。

---

## 安装选项

### PyPI

待 [SoulBot 1.0.0 在 PyPI 上线](https://pypi.org/project/soulbot/1.0.0/)后，可在 Python 3.11+ 环境中安装带 SQLite 会话存储的 CLI 和网页。

```bash
python -m pip install "soulbot[sqlite]>=1.0.0"
```

### 源码安装

```bash
# 开发模式，包含默认持久 Session 后端
pip install -e ".[dev,sqlite]"

# 含 Telegram 与默认持久 Session 后端
pip install -e ".[telegram,sqlite]"

# 含 SQLite Session
pip install -e ".[sqlite]"

# 完整开发与运行功能集
pip install -e ".[dev,telegram,sqlite,observability]"

# 从 GitHub 仅安装核心库；默认 CLI/Web/API 另需 sqlite
pip install git+https://github.com/AIXP-Labs/SoulBot.git

# 在专用的 Agent 目录中按需创建 Agent
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot create my_agent

# 配置新 Agent 的 .env 后再启动网页
uvx --from "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git" soulbot web --agents-dir .
```

`uvx` 网页命令要求所选目录已含有效 Agent。仓库示例可从源码副本获得。详细的安装与发布说明见 [INSTALL.md](INSTALL.md)。

---

<a id="readme-docs"></a>

## 文档

| 文档 | 说明 |
|------|------|
| [docs/README.md](docs/README.md) | 文档所有权、权威源、镜像、生成记录与校验门禁 |
| [GUIDE.md](GUIDE.md) | 完整使用指南 |
| [INSTALL.md](INSTALL.md) | 安装、打包与发布 |
| [DEPENDENCIES.md](DEPENDENCIES.md) / [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md) | 已验证依赖基线、锁文件、升级策略与兼容性例外 |
| [SECURITY.md](SECURITY.md) | 安全政策与漏洞报告（中英） |
| [CONTRIBUTING.md](CONTRIBUTING.md) / [CONTRIBUTING_CN.md](CONTRIBUTING_CN.md) | 贡献流程 |
| [GOVERNANCE.md](GOVERNANCE.md) | 项目治理与决策 |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | 社区行为准则（公理 0 对齐） |
| [CHANGELOG.md](CHANGELOG.md) | 发布历史含安全修复 |
| [docs/guide/01-function-call-guide.md](docs/guide/01-function-call-guide.md) | Function Call 开发指南 |
| [docs/guide/02-soulbot-cmd-guide.md](docs/guide/02-soulbot-cmd-guide.md) | SoulBot CMD 开发指南 |
| [docs/guide/03-acp-native-tool-bridge.md](docs/guide/03-acp-native-tool-bridge.md) | Claude 与 Codex ACP 原生 Host 工具桥与安全契约 |
| [frontend/README.md](frontend/README.md) | Web UI 开发、测试、构建输出与 bundle 所有权 |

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

本软件为**实验性**软件，仅供**研究和教育用途**。不适用于生产环境。使用风险由用户自行承担。作者对因使用本软件造成的任何损害不承担责任。完整条款见 [LICENSE](LICENSE)（Apache 2.0）。

---

## 许可证

[Apache License 2.0](LICENSE) - Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulBot V1.0.0. <www.soulbot.dev>

<a id="values-philosophy"></a>

## ⚓ 价值观与哲学 (Alignment & Philosophy)

### Axiom 0: [HSAW | Human Sovereignty and Wellbeing](https://hsaw.dev)

- **No HITL, HSAW.**
  *人类主权与福祉是第零公理，无需虚伪的人机协同。*
- **No w.a.s.h, Real h.s.a.w.**
- **人非蝼蚁，人为道。**
- **We are not beggars. We the People.**
