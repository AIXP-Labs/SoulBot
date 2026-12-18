# SoulBot 安装、构建与发布指南

本文档覆盖从 PyPI 安装、本地开发、GitHub 安装、隔离运行、发行包验证以及 PyPI 发布。依赖版本、锁文件归属和兼容性例外见 [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md) 与 [DEPENDENCIES.md](DEPENDENCIES.md)。

> 本文以 SoulBot 1.0.1 为发行目标。先在 [PyPI 项目页](https://pypi.org/project/soulbot/)核对可用版本。批准的软件源提供目标版本后，按 [PyPI 安装与首次启动](#install-from-pypi)使用 CLI 或 Web。开发、CI 和打包命令请在独立的完整 Git 检出中运行，源码发行包不包含仓库工具、前端源码或测试套件。

无论源码、GitHub 或发行包安装，批准来源均须可解析 `soulacp>=0.2.7`、`soulrun>=1.0.4`。任一必需发行包不可用时应停止安装。公开索引的可用性和本地 wheel 的资格分别核实。

如有未完成的运行，请保留原 SoulRun 环境和缓存根目录，在独立环境中安装新版本。引擎构建不匹配时，请回到原环境继续或取消运行。

仓库根 `uv.lock` 用于开发和测试，解析公开的 SoulACP 0.2.7 与 SoulRun 1.0.4。pip 源码安装按 `pyproject.toml` 解析。归档锁保留对应历史快照。生产维护依据正式发行证明、对应恢复工件和运维记录核对实际安装。2026-12-02 生产验收使用 SoulBot 1.0.0、官方 PyPI SoulACP 0.2.7 和官方 pip SoulRun 1.0.1；`0.2.6+codex259` 本地 wheel 属于 2026-11-12 的历史组合。

---

## 一、环境要求

### 1.1 Python

- Python 3.11 或更高版本
- Ubuntu 和 Windows 的 CI 均在 Python 3.11–3.15 上运行 `pytest -m "not live"`，Windows 另有同版本矩阵的原生符号链接检查。Windows 3.15 两组作业均设置 `PYYAML_FORCE_LIBYAML=0`。
- Ubuntu 前端矩阵使用 Node.js 22.23.1、24.18.0 和 26.5.0，核对活动构建和已提交的兼容资源。AIBP 独立作业使用 Python 3.11 和 3.14。以上为[源码仓 CI 工作流](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/.github/workflows/ci.yml)目标，结果以对应提交的运行记录为准。
- 推荐在虚拟环境中安装

检查环境：

```bash
python --version
python -m pip --version
```

创建虚拟环境。

PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

macOS/Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

### 1.2 LLM CLI

SoulBot 通过 `soulacp` 启动 ACP CLI 子进程。至少安装并认证一个后端：

| 工具 | 安装命令 | 认证方式 |
|---|---|---|
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code/getting-started)（可选覆盖） | 使用 `CLAUDE_CODE_EXECUTABLE` 指定兼容 CLI | 为实际选中的 CLI 登录 |
| [Claude Agent ACP](https://www.npmjs.com/package/@agentclientprotocol/claude-agent-acp)（Claude 后端必需） | `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"` | `claude-agent-acp --cli auth login` |
| [Codex ACP](https://www.npmjs.com/package/@agentclientprotocol/codex-acp) | `npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"` | `codex-acp cli login` |
| [OpenCode](https://opencode.ai/docs/) | `npm install -g opencode-ai` | `opencode auth login`，取决于 provider |
| [Gemini CLI](https://geminicli.com/docs/get-started/installation/) | `npm install -g @google/gemini-cli` | [个人 Gemini CLI 访问](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals)已退役，使用受支持的 [Gemini API Key](https://geminicli.com/docs/get-started/authentication/#use-gemini-api-key)或 [Vertex AI](https://geminicli.com/docs/get-started/authentication/#use-vertex-ai)凭据 |

CLI 账号、订阅、provider API Key 和模型可用性由相应 CLI/provider 管理，不包含在 SoulBot Python 包中。

个人本机使用时，请通过所用 CLI 的官方流程登录。面向他人提供 Claude 服务时，请使用 Claude Console API 密钥或受支持的云供应商凭据，请勿通过个人 Claude 订阅代用户转发请求。使用私有环境或密钥管理系统保存凭据，保持公开配置样例不含实际值。见 [Claude Code 认证与使用政策](https://code.claude.com/docs/en/legal-and-compliance)。

SoulBot 建议安装 `@agentclientprotocol/codex-acp>=2.16.1`。适配器自带兼容的
`@openai/codex`。仅安装或升级独立的 `@openai/codex` 不会升级 ACP 适配器。
安装命令中的版本范围必须保留引号，避免 shell 把 `>` 当作重定向。
用 `codex-acp --version` 检查实际版本；升级及 Web 重启须等在途任务结束。

Claude 后端由 `soulacp` 启动。请使用 Node.js 22 或更高版本安装 `@agentclientprotocol/claude-agent-acp>=0.118.1`。
适配器默认使用 `@anthropic-ai/claude-agent-sdk` 内嵌的 Claude Code。全局 Claude Code
与适配器需分别升级。采用 `CLAUDE_CODE_EXECUTABLE` 可选覆盖时，请核对
[外部 CLI 兼容条件](DEPENDENCIES_CN.md#可选覆盖-claude-code-cli)，再为实际选中的入口登录。
用 `claude-agent-acp --version` 检查实际版本，升级及 Web 重启须等在途任务结束。

**历史样本，非当前组合验收。** 2026-12-05 的 SoulBot 1.0.1 候选使用 SoulRun 1.0.1、SoulACP 0.2.7。Windows 隔离网页分别通过 Claude Agent ACP 0.115.0 连接 Claude Opus 5.5、通过 Codex ACP 2.13.0 连接 Codex 6.2 Sol。两路均完成同一业务用例，验证了完整终答、两项引用、持久化回读以及浏览器、Web 宿主和直系 ACP 进程的自然退出。较早的验证使用 Claude Agent ACP 0.109.0 和 Codex ACP 2.8.0。

当前要求 `soulrun>=1.0.4`。请按第七节核对本次组合，不能从旧样本推断本机登录、模型或工具可用。

<a id="install-from-pypi"></a>

### 1.3 从 PyPI 安装与首次启动

批准的软件源提供 SoulBot 1.0.1 或更新版本后，在 Python 3.11+ 的虚拟环境中安装。默认 CLI 和 Web 会话使用 SQLite，Telegram 另需 `telegram` extra。

```bash
python -m pip install "soulbot[sqlite]>=1.0.1"
soulbot --help
mkdir soulbot-agents
cd soulbot-agents
soulbot create my_agent
python -B my_agent/aiap/aiap_list.py --check
python -B my_agent/aisp/aisp_list.py --check
```

创建 Agent 和检查空索引无需登录模型。准备发送消息时，按 [LLM CLI](#12-llm-cli) 安装并认证所选后端。打开私有的 `my_agent/.env`，在 `CLAUDE_CLI`、`CODEX_CLI`、`OPENCODE_CLI`、`GEMINI_CLI` 中只把一个设为 `true`，其余设为 `false`。模板默认启用 Claude。核对对应的 `*_MODEL` 是否在账号可用的模型列表中。

在 `soulbot-agents` 目录启动 Web。

```bash
soulbot web --agents-dir . --no-telegram
```

在浏览器中打开 <http://127.0.0.1:2026/dev-ui/>。首次验证时 `--no-telegram` 避免自动启动消息通道。如需终端聊天，在同一目录运行 `soulbot run my_agent`。

单独使用 Telegram 时，先安装 `python -m pip install "soulbot[sqlite,telegram]>=1.0.1"`。在私有 `my_agent/.env` 中填写 `TELEGRAM_BOT_TOKEN` 和以逗号分隔的 `TELEGRAM_ALLOWED_USER_IDS`，再运行 `soulbot telegram my_agent`。空名单默认拒绝请求。独立命令在加载父目录 `.env` 之前就会检查令牌，仅读取进程环境和该 Agent 的 `.env`。同一 Bot 只启动一个轮询进程。

安装包提供 `soulbot` 命令及其脚手架。`examples/` 和 `start.py` 属于下文的源码仓工作流。

---

## 二、本地源码安装

### 2.1 克隆仓库

```bash
git clone https://github.com/AIXP-Labs/SoulBot.git
cd SoulBot
```

### 2.2 Editable 安装

在新虚拟环境中，按用途从下面四条 editable 安装命令中**选一条**，然后运行最后的依赖检查。

```bash
# 核心库（程序化使用，服务实现由调用方选择）
python -m pip install -e .

# 终端 / Web / API 的默认 SQLite Session 后端
python -m pip install -e ".[sqlite]"

# 仅开发工具，缺少完整测试套件依赖
python -m pip install -e ".[dev]"

# 与 CI 的非 live 测试环境一致，包含 SQLite、Telegram 和 OpenTelemetry SDK
python -m pip install -e ".[dev,sqlite,telegram,observability]"

python -m pip check
```

安装后先核对当前解释器实际加载的包和 CLI。

```bash
soulbot --help
python -m soulbot --help
python -c "import soulbot; print(soulbot.__version__)"
```

`python -m soulbot` 仍要求 `soulbot` 对当前解释器可导入。对于 `src/` 布局，通常意味着已经执行 editable/普通安装，或显式设置了 `PYTHONPATH=src`；它不是绕过安装的通用方案。

editable 安装允许新进程直接加载修改过的 Python 源码。已运行的进程可能仍使用原代码。修改 `pyproject.toml` 中的依赖范围后，必须重新解析依赖。

```bash
python -m pip install --upgrade -e ".[sqlite]"
```

该命令保留默认持久 Session 所需的 SQLite extra；需要开发、Telegram 或 observability 时，同时保留项目选用的 extras。

`python start.py --check` 只检查环境，不会安装依赖。正常启动时，`python start.py` 会核对源码路径、`soulrun`、`aiosqlite` 等运行依赖和多事件循环 SSE 支持。发现问题时会询问是否执行 `python -m pip install --upgrade -e ".[sqlite]"`。直接回车即同意，输入 `n` 或遇到输入流结束则中止。修复后由新解释器复核。启动检查没有覆盖全部版本约束，仍需在独立环境中安装并运行 `python -m pip check`。

### 2.3 可选依赖

| Extra | 用途 |
|---|---|
| `dev` | pytest、ruff、coverage、httpx2 |
| `telegram` | Telegram Bot |
| `sqlite` | 默认 CLI / Web / API 的 SQLite Session，以及 SQLite History |
| `observability` | OpenTelemetry SDK 与 OTLP exporter |
| `security` | Bandit 与 pip-audit |
| `release` | build 与 twine |

组合安装示例：

```bash
# Telegram + SQLite
python -m pip install -e ".[telegram,sqlite]"

# 维护环境，包括安全与发布工具
python -m pip install -e ".[dev,telegram,sqlite,observability,security,release]"
```

### 2.4 运行仓库示例

首次运行前复制示例配置，不要移动或删除 `.env.example`。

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

`--check` 同时验证 Python、当前仓库包来源、核心运行依赖、至少一个真实 ACP 可执行入口和 Agent 发现；全部通过返回 `0`，任一失败返回非零。CLI 检查委托连接器解析 Claude ACP、Codex ACP、OpenCode、Gemini 四类入口，不把仅存在原生 `claude`/`codex` 命令视作对应 ACP 适配器已安装；入口存在也不证明账号已登录或权限已生效。Agent 发现与运行时一致，支持包含 `agent.py` 或 `__init__.py` 的包目录以及单文件 `Name.py` Agent。

先核对示例配置，不要复用正在使用的 Agent。检查通过后，若只需要本机网页，单独执行：

```bash
python start.py --no-telegram --on-port-conflict exit
```

`start.py` 在交互式终端遇到端口冲突时提供建议端口、替换受管理 SoulBot、安全退出三项
选择，安全退出是默认值。非交互环境不会阻塞等待输入，可使用
`--on-port-conflict next|replace|exit`。`replace` 通过实例租约和随机令牌请求优雅退出；只有
额外传入 `--force-replace` 且进程身份复核仍通过时才允许强制兜底，未知进程始终拒绝终止。
建议端口只改变监听地址，不隔离同一 `agents-dir` 的持久数据和调度状态；并行运行前必须
评估共享运行时影响。

如果不用启动脚本，按需从以下三种方式中选一种；Telegram 另需配置访问权限。

```bash
soulbot run examples/simple/Soul_Agent
soulbot web --agents-dir examples/simple --no-telegram
soulbot telegram examples/simple/Soul_Agent
```

---

## 三、普通安装与卸载

普通安装会把构建结果复制到 `site-packages`，后续源码修改不会自动生效。默认 CLI、Web 和 API 都需要 SQLite。仅在程序中自行选择服务实现的核心库用户可用 `python -m pip install .`。

```bash
python -m pip install ".[sqlite]"
```

需要强制重装当前源码时，保留所用的 extras。以下示例包含 SQLite。

```bash
python -m pip install --upgrade --force-reinstall ".[sqlite]"
```

卸载：

```bash
python -m pip uninstall soulbot
```

若同一解释器中曾安装多个来源，先确认实际导入位置：

```bash
python -c "import soulbot; print(soulbot.__file__); print(soulbot.__version__)"
python -m pip show soulbot
```

---

## 四、从 GitHub 安装

需要安装特定源码修订时，可从 GitHub 安装。使用正式发行包时，见 [PyPI 安装与首次启动](#install-from-pypi)。

```bash
# 当前 main，带默认 CLI 所需 SQLite extra
python -m pip install "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"

# 可复现部署应把 main 替换为经过审查的完整 commit SHA
```

Git/VCS 安装构建的是 wheel，不会把仓库的 `examples/`、`frontend/`、`tests/` 或 `start.py` 安装到环境中。安装后应创建自己的 Agent：

```bash
soulbot create my_agent
soulbot run my_agent
```

升级 GitHub 安装：

```bash
python -m pip install --upgrade --force-reinstall \
  "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"
```

PowerShell 可写成单行：

```powershell
python -m pip install --upgrade --force-reinstall "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"
```

---

## 五、uv、uvx 与 pipx

### 5.1 uv 与 uvx

[uv](https://docs.astral.sh/uv/) 可以管理 Python 环境，`uvx` 可在临时隔离环境中运行 CLI。

按 [uv 安装指南](https://docs.astral.sh/uv/getting-started/installation/)选用经过批准的安装来源。在当前终端运行 `uv --version` 和 `uvx --version` 核对可用性。

从 GitHub 临时运行：

```bash
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot --help
uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot create my_agent
```

运行持久 CLI 时需显式带上 extra，例如
`uvx --from "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git" soulbot web --agents-dir . --no-telegram`。
当前目录必须已经包含有效 Agent；发行包不包含仓库示例。Telegram 还需 `telegram` extra。

如果所用索引已提供 1.0.1，可用以下命令核对该版本。

```bash
uvx --from "soulbot==1.0.1" soulbot --help
```

### 5.2 pipx

[pipx](https://pipx.pypa.io/) 为 CLI 创建持久隔离环境。首次使用时先安装 pipx，按提示重新打开终端。

```bash
python -m pip install pipx
python -m pipx ensurepath
```

以下三个安装来源**只选一个**。从本地源码安装时，请在仓库根目录运行。

| 来源 | 安装命令 |
|---|---|
| 本地源码 | `pipx install ".[sqlite]"` |
| GitHub 主分支 | `pipx install "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"` |
| 已提供 1.0.1 的批准索引 | `pipx install "soulbot[sqlite]==1.0.1"` |

安装后用 `soulbot --help` 检查入口。后续如需按原来源重装，可用 `pipx reinstall soulbot`。只有不再需要该隔离安装时才运行 `pipx uninstall soulbot`。

---

## 六、打包配置与发行边界

`pyproject.toml` 是 Python 依赖和打包元数据的权威来源。根目录不需要重复维护 `requirements.txt`。

关键配置：

```toml
[build-system]
requires = ["hatchling>=1.31.0,<2"]
build-backend = "hatchling.build"

[project]
name = "soulbot"
dynamic = ["version"]
readme = "README.md"
requires-python = ">=3.11"

[project.scripts]
soulbot = "soulbot.cli:main"

[tool.hatch.version]
path = "src/soulbot/__init__.py"

[tool.hatch.build.targets.wheel]
packages = ["src/soulbot"]
```

版本号单一来源：

```python
# src/soulbot/__init__.py
__version__ = "1.0.1"
```

发行边界：

| 内容 | Wheel | sdist | 说明 |
|---|---|---|---|
| `src/soulbot/` | 是 | 是 | 包括模板与已构建 Web 静态资源 |
| `README.md`、`README_CN.md` | 仅英文包描述 | 是 | 源码包保留两份原文，包描述直接使用英文 README |
| 依赖文档、INSTALL、CHANGELOG | 否 | 是 | 随源码包提供 |
| 治理、安全、贡献、指南及文档地图 | 否 | 是 | 仅 pyproject 的明确文档白名单 |
| `examples/` | 否 | 否 | 防止运行数据和大型示例进入发行包 |
| `frontend/` | 否 | 仅 README | 不携带前端源码/依赖；wheel 使用已构建 static |
| `tests/`、`.github/`、`.claude/` | 否 | 否 | 不属于运行时发行物 |
| `start.py` | 否 | 否 | 仓库开发入口；安装后使用 `soulbot` CLI |

从独立检出验证前端构建，并用 `--outDir` 将产物写到临时目录。默认构建会清空并重建该副本的 `src/soulbot/server/static/`。CI 对比独立输出与提交的活动资源，并逐项核对 `frontend/static-compatibility.sha256` 中的历史兼容文件。Python 包从包含这两组已核验资源的检出构建。生成和审查资源见[前端指南](frontend/README.md#verification)。

上述白名单不包含业务目录、旧运行、数据库或历史快照。仓库专用源码路径和在线示例不因被说明文字提及就成为离线交付内容。

**组件许可边界**：根项目声明 Apache-2.0。当前 basic 模板提供框架骨架与 Host 内部资产，AIAP/AISP 索引初始为空，不附带意图分类器业务包。新增或单独安装业务包时，仍须逐项检查其许可、资源及分发权利，并同步必要的完整性记录；模板瘦身不构成对其他组件的重新授权，也不代表所有许可问题已清或公共发布已就绪。

普通 `soulbot web` 默认提供已构建的静态 UI，且不会安装 npm 依赖。仅在独立开发副本中启用 `--frontend-watch` 或 `SOULBOT_FRONTEND_WATCH`。在独立 Python 环境中为该副本做 editable 安装，并使用独立的 Agent 目录、运行数据和端口。先运行 `npm --prefix frontend ci`，watcher 会使用本地 Vite，重建该副本的 `src/soulbot/server/static/`。需要显式关闭时使用 `--no-frontend-watch`。 准备好隔离运行配置后，可用 `soulbot web --agents-dir <隔离Agent目录> --port <独立端口> --no-telegram --frontend-watch`。缺少前端依赖时 CLI 会提示，继续提供现有静态 UI。

---

## 七、发布前门禁

发布前先确认版本、包作者和待发布源码，冻结经过审查的 Git 提交。使用该提交的独立干净检出构建。用 `git rev-parse HEAD` 核对已批准的 SHA，并通过 `git status --porcelain=v1 --untracked-files=all` 核对工作树。构建读取当前磁盘内容，审核和构建期间发现源码漂移时，应重新确认来源。

### 7.1 版本与文档

发布前同步检查：

1. `src/soulbot/__init__.py` 中的 `__version__`。
2. `CHANGELOG.md` 中存在同版本、带日期的发布章节。
3. `README.md` 与 `README_CN.md` 的版本文字一致。
4. 依赖发生变化时同步更新 `DEPENDENCIES.md` 与 `DEPENDENCIES_CN.md`。
5. `pyproject.toml` 的依赖、Python classifiers 和 extras 与 CI 一致。
6. 不把仍在开发的内容错误归入已发布版本；可在开发期使用 `Unreleased`，正式发布时应归档到版本章节。
7. 文档权威源、镜像和生成记录边界符合 [docs/README.md](docs/README.md)。
8. 两份 README 的语言切换直接使用正式仓库 `v<版本号>` 标签下的绝对地址。升级版本时同步更新两个入口。核对 wheel 的 `METADATA` 和源码包的 `PKG-INFO` 描述一致。发布到 PyPI 前，确认标签指向已批准的提交，检查中文入口和页内锚点。
9. 冻结源码前核对包元数据和 Git 署名。PyPI 作者沿用 `AIXP Labs <noreply@soulbot.dev>`，由已审的 `pyproject.toml` 提供。Git 发布提交署名沿用 `SoulBot.dev <noreply@SoulBot.dev>`。

检查命令：

```bash
python -c "import soulbot; print(soulbot.__version__)"
git grep -n -E "1\.0\.1|Unreleased" -- CHANGELOG.md README.md README_CN.md
python -m tools.check_docs
git diff --check
```

上面的版本 grep 必须随目标版本替换 `1.0.1`；它是发布核对项，不是永久固定命令。

### 7.1.1 冻结 Agent 派生目录输入

当 Agent 交付验收要求冻结目录索引时，在隔离的 Agent 副本中用该 Agent 自带的生成器准备索引，再冻结输入并验证。basic 模板源码仅保留生成器，Python 在创建 Agent 时生成空的 AIAP/AISP 索引。以下示例假定在待验收 Agent 目录运行：

```powershell
python -B aiap/aiap_list.py --json
python -B aiap/aiap_list.py --check
python -B aisp/aisp_list.py --json
python -B aisp/aisp_list.py --check
```

记录生成器、程序元数据和生成索引的摘要；资格测试之后只运行 `--check`。若后续检查发现索引或程序输入发生变化，应重新冻结受影响的资格，不能在发布后校验中豁免任意目录漂移。索引准备属于 Agent 目录投影，不能代替 AIAP 业务包的质量与版本证明。SoulRun 仍负责目录新鲜度校验和路由；框架发布流程不复制路由逻辑。

### 7.2 后端与前端验证

```bash
python -m pip install -e ".[dev,telegram,sqlite,observability,security,release]"
python -m pip check
python -m ruff check src tests tools start.py
python -m tools.check_docs
soulrun --verify-engine
python -m pytest -q -m "not live"
```

以下前端检查使用独立的开发或打包副本。保留示例中的 `--outDir`，将验证构建写入 `build/web-ui-check/`。Vite 会先清空输出目录，省略该参数时将覆盖 `src/soulbot/server/static/` 中已审的资源。

```bash
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

完整发布还应等待 GitHub CI 的 Python、Node、示例工具、安全扫描和 package jobs 全部通过。前端 job 还会验证构建后的静态 bundle 与提交内容一致。CI 可通过 `workflow_dispatch` 手动启动。

本地体积报告区分已跟踪源码、生成镜像、快照、运行数据、本地配置、手动备份、Git 元数据和构建缓存。可用 `python -B -m tools.repo_size_report --tracked-only --check` 检查仓库总量和单文件大小，追加 `--base-ref <提交>` 可与基线比较。这些是可选的只读诊断。

`live` 与 `live_codex` 会调用已认证的真实 CLI，不进入普通 PR CI。只有发布变更触及
ACP provider、Session、流式传输或工具桥时，才由获授权操作者额外运行对应 live
套件并记录 provider、模型与日期；不得把缺少授权解释为测试通过。

### 7.3 隐私检查

在已审提交的独立检出中，运行与 CI 相同的 Git 树检查。

```bash
python -B -m tools.check_release_privacy --tree HEAD
```

该命令只检查指定提交的文件名和内容。另行复核暂存区、工作树及构建输入。
若要在提交前检查**已批准并暂存**的候选，请在隔离检出中执行下面的 Bash 命令。`git write-tree` 会在该检出的对象库写入树对象，不会提交或推送；只读审查时不要执行。改变暂存内容后旧树号失效。

```bash
git diff --cached --check &&
  tree=$(git write-tree) &&
  python -B -m tools.check_release_privacy --tree "$tree"
```

树检查不覆盖未跟踪、忽略或构建时生成的文件。
`.gitignore` 无法保护已跟踪文件，也无法清除历史。隔离检出中不要放入真实 Agent 配置、
验收工作区清单、OAuth 客户端文件、邮件数据库或用户报告。公开模板只填空值或占位符。

发布前确认：

- `git status --short` 中没有 `.env`、数据库、span、日志或本地缓存
- README、CHANGELOG 和包元数据不含本机绝对路径、用户名或临时凭据
- 运行 `python -m tools.check_docs` 后 finding 为 0
- 新的静态资源不嵌入开发服务器地址或 secret
- `dist/` 归档中不含 `.env`、private key、PyPI/provider token、GitHub token或本地工作区路径
- 安装包只包含预期路径

Hatch 构建配置显式排除私有 `.env`、常见私钥/凭据文件、数据库、运行日志、span 和执行缓存；
`.env.example`、`.env.sample`、`.env.template` 保留为模板，必须只含示例占位符。命名排除与
CI 常见模式扫描都不是通用内容脱敏或 DLP，不能证明任意名字下的内容安全。发布前仍需审阅
diff、归档成员与内容；不要把私有配置写进模板或构建期前端变量。部署时也应按运行服务账号
限制私有 env/data 的本机读取权限；这不改变本地/可信单租户的网络与认证边界。

---

## 八、构建与产物验证

### 8.1 保留历史归档，选择新的构建目录

PyPI 不允许覆盖同版本文件。为本次构建选择尚不存在的专属输出目录，保留旧归档。下文固定示例 `dist/release-new`；实际每轮换新名称并同步后续精确路径。发现目录已存在就停止，不清空后重用。

先确认当前目录是获批准提交的独立检出根目录，再检查新输出目录尚不存在。第八至十节以 1.0.1 文件名为例，实际发布时使用本次已批准的版本和归档路径。

PowerShell：

```powershell
if (Test-Path -LiteralPath .\dist\release-new) { throw "Output exists" }
```

macOS/Linux：

```bash
test ! -e ./dist/release-new || exit 1
```

`dist/`、`build/` 和 `*.egg-info/` 不应提交；被 Git 忽略不代表已有归档、SHA及验收记录可以删除。

### 8.2 构建

```bash
python -m pip install -e ".[release]"
python -m build --outdir dist/release-new
python -m twine check --strict dist/release-new/soulbot-1.0.1-py3-none-any.whl dist/release-new/soulbot-1.0.1.tar.gz
```

对于版本 `1.0.1`，预期只有：

```text
dist/release-new/
├── soulbot-1.0.1-py3-none-any.whl
└── soulbot-1.0.1.tar.gz
```

PowerShell 检查：

```powershell
$artifacts = @(Get-ChildItem -LiteralPath .\dist\release-new -Force -ErrorAction Stop)
if ($artifacts.Count -ne 2) { throw "Expected exactly two release archives" }
$expected = @('soulbot-1.0.1-py3-none-any.whl', 'soulbot-1.0.1.tar.gz')
foreach ($item in $artifacts) {
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -eq 0 -or $item.Name -cnotin $expected) { throw "Unexpected release entry" }
}
$artifacts | Select-Object Name, Length
Get-FileHash -LiteralPath $artifacts.FullName -Algorithm SHA256 -ErrorAction Stop
```

macOS/Linux 检查：

```bash
(
  set -e
  shopt -s nullglob dotglob
  artifacts=(./dist/release-new/*)
  test "${#artifacts[@]}" -eq 2
  for artifact in "${artifacts[@]}"; do
    case "$artifact" in
      ./dist/release-new/soulbot-1.0.1-py3-none-any.whl|./dist/release-new/soulbot-1.0.1.tar.gz) ;;
      *) exit 1 ;;
    esac
    [[ -f "$artifact" && ! -L "$artifact" && -s "$artifact" ]] || exit 1
    wc -c "$artifact"
    python -m pip hash "$artifact"
  done
)
```

CI 检查归档成员路径、敏感内容及交付白名单；不能包含绝对路径、`..`、反斜杠路径穿越或非预期源码目录。文档例外仅限 `frontend/README.md`，不放行整个 frontend。

### 8.3 在干净环境中验证 Wheel 和源码包

在干净副本中执行下面的步骤，每一步都应返回成功，失败立即停止。`-I` 排除当前目录、用户级安装和 `PYTHONPATH` 的干扰。验证导入文件属于本次虚拟环境，不在共享日志中打印本机路径。


在两个独立的全新环境中验证两个精确本地归档，先确认文件摘要匹配。基础安装使用普通包且不选 `observability` extra。核对核心依赖中的 OpenTelemetry API 版本，并检查 SDK 和 exporter 均缺失。editable 安装会从工作区读取源码或静态资源，可能掩盖归档缺文件的问题。

PowerShell：

```powershell
if (Test-Path -LiteralPath .wheel-smoke) { throw "Environment exists; choose a new name" }
python -m venv .wheel-smoke
$wheel = (Resolve-Path -LiteralPath .\dist\release-new\soulbot-1.0.1-py3-none-any.whl).Path
.\.wheel-smoke\Scripts\python -m pip install --upgrade pip
.\.wheel-smoke\Scripts\python -m pip install --no-cache-dir $wheel
.\.wheel-smoke\Scripts\python -I -c "import sys, soulbot; from pathlib import Path; from importlib.metadata import version; assert sys.prefix != sys.base_prefix and Path(soulbot.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()); assert soulbot.__version__ == version('soulbot') == '1.0.1'; print(soulbot.__version__)"
.\.wheel-smoke\Scripts\python -I -c "from importlib.resources import files; assert files('soulbot').joinpath('server/static/index.html').is_file()"
.\.wheel-smoke\Scripts\python -I -c "from importlib.metadata import version; from importlib.util import find_spec; assert all(find_spec(name) is None for name in ('opentelemetry.sdk', 'opentelemetry.exporter')); from soulbot.server.api_server import create_app; print('core import ok, OpenTelemetry API', version('opentelemetry-api'))"
.\.wheel-smoke\Scripts\soulbot --help
```

macOS/Linux：

```bash
test ! -e .wheel-smoke || exit 1
python3 -m venv .wheel-smoke
.wheel-smoke/bin/python -m pip install --upgrade pip
.wheel-smoke/bin/python -m pip install --no-cache-dir dist/release-new/soulbot-1.0.1-py3-none-any.whl
.wheel-smoke/bin/python -I -c "import sys, soulbot; from pathlib import Path; from importlib.metadata import version; assert sys.prefix != sys.base_prefix and Path(soulbot.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()); assert soulbot.__version__ == version('soulbot') == '1.0.1'; print(soulbot.__version__)"
.wheel-smoke/bin/python -I -c "from importlib.resources import files; assert files('soulbot').joinpath('server/static/index.html').is_file()"
.wheel-smoke/bin/python -I -c "from importlib.metadata import version; from importlib.util import find_spec; assert all(find_spec(name) is None for name in ('opentelemetry.sdk', 'opentelemetry.exporter')); from soulbot.server.api_server import create_app; print('core import ok, OpenTelemetry API', version('opentelemetry-api'))"
.wheel-smoke/bin/soulbot --help
```

在检出目录之外另建全新虚拟环境。用该环境的 `python -m pip install --no-cache-dir`
安装已核对 SHA-256 的本地 `soulbot-1.0.1.tar.gz`，重复上述版本、导入、静态入口和 CLI 检查。
两路均运行对应解释器的 `python -m pip check`，确认导入位置位于各自环境。
按归档分别保存版本、来源、文件长度、SHA-256 和检查输出。不要提交临时环境或删除既有归档。对外仅分享版本、校验结论和制品摘要；原始日志中的用户路径、索引配置和环境信息应留在受限目录。

---

## 九、TestPyPI 验证

TestPyPI 与正式 PyPI 是两个独立账号和项目数据库。先在 [TestPyPI](https://test.pypi.org/account/register/) 注册并配置独立认证。

上传：

```bash
python -m twine upload --repository testpypi dist/release-new/soulbot-1.0.1-py3-none-any.whl dist/release-new/soulbot-1.0.1.tar.gz
```

Twine 提示认证时，用户名使用 `__token__`，在隐藏输入中粘贴 TestPyPI token。不要把 token 拼入命令、提交到 `.pypirc`、粘贴到聊天、截图或日志。

在新虚拟环境中分两步验证。先确认 pip 配置无额外索引，再从 TestPyPI 只下载目标 wheel。依赖解析留到正式 PyPI。见 [PyPA 的 TestPyPI 指南](https://packaging.python.org/en/latest/guides/using-testpypi/#using-testpypi-with-pip)。

```bash
python -m pip download --no-deps --only-binary=:all: --no-cache-dir \
  --index-url https://test.pypi.org/simple/ \
  --dest dist/testpypi-check "soulbot==1.0.1"
python -m pip hash dist/testpypi-check/soulbot-1.0.1-py3-none-any.whl
```

下载目录应为空。确认 wheel 的 SHA-256 等于本次批准上传的摘要后，从本地文件安装，运行时依赖只使用正式 PyPI。

```bash
python -m pip install --no-cache-dir --index-url https://pypi.org/simple/ \
  ./dist/testpypi-check/soulbot-1.0.1-py3-none-any.whl
python -m pip show soulbot
python -m pip check
soulbot --help
```

核对 `pip show` 的 `Version`、`Location` 和 `Requires`。从包元数据核对作者和 `Project-URL` 项目链接：

```bash
python -c "from importlib.metadata import metadata; m = metadata('soulbot'); print(m['Version'], m['Author-email']); print('\n'.join(m.get_all('Project-URL') or []))"
```

---

## 十、正式 PyPI 发布

### 10.1 发布名称检查

发布前打开 [`https://pypi.org/project/soulbot/`](https://pypi.org/project/soulbot/) 并确认：

1. 当前发布账号对项目拥有 Owner 或 Maintainer 权限。
2. 项目没有被无关第三方占用。
3. 即将上传的版本号未存在。
4. README、项目 URL、作者和许可证将显示为 AIXP Labs/SoulBot 当前元数据。

也可以检查索引：

```bash
python -m pip index versions soulbot
```

如果无法证明项目控制权，必须停止发布并选择新的、未被占用的发行名称；不能通过上传命令绕过 PyPI 所有权。

### 10.2 认证方式

推荐使用 PyPI Trusted Publishing，因为短期 OIDC 凭据不需要长期 API token。当前仓库只有 `ci.yml`，尚未配置自动 publish workflow；在完成 PyPI trusted publisher 和 GitHub environment 配置之前，不能声称 Trusted Publishing 已启用。

获正式上传授权后，将本次已核对摘要的 wheel 和源码包绝对路径分别保存到当前 shell 的 `wheel`、`sdist` 变量。上传只指定这两份文件：

```bash
python -m twine upload --repository-url https://upload.pypi.org/legacy/ "$wheel" "$sdist"
```

让 Twine 在终端中安全提示用户名和 token。不要把 token 放进：

- 命令参数或 shell history
- GitHub issue、PR、聊天或邮件
- `.env`、仓库内 `.pypirc` 或文档
- 终端截图、CI 日志或构建产物

如果 token 曾经暴露，必须立即在 PyPI 撤销并创建新 token；仅删除消息或文件不能使已泄露的 token 失效。

### 10.3 发布后验证

等待正式 PyPI 的目标版本显示两份发行文件。从该版本的文件页面将 wheel 和源码包下载到本次单独的空目录，逐件核对 PyPI 公布的 SHA-256、下载文件的长度及 SHA-256，与已批准上传的两份原件对账。任何差异都暂缓确认发布完成。将通过对账的两个本地路径分别保存到当前 shell 的 `wheel`、`sdist` 变量，再计算摘要：

```bash
python -m pip hash "$wheel" "$sdist"
```

按第 8.3 节用两个全新环境分别从这两份本地文件做 `--no-cache-dir` 安装。确认 pip 没有配置额外索引，运行时及构建依赖使用指定的软件包来源。核对版本、作者、`Project-URL`、导入路径、CLI、静态入口和 `pip check`。发行回执记录公开提交 SHA、版本、两个公开文件名及其长度、SHA-256 和两路安装结果。

PyPI 发行文件不可覆盖或原地修改。如果发布错误，撤回/yank 有问题的版本并发布递增版本；不能重新上传相同文件名。

---

## 十一、Git 与 GitHub 发布纪律

先完成受审源码提交的准备和当次 GitHub 验收，再从冻结的提交构建 PyPI 归档。创建标签或推送均须明确授权。正式上传前，按第 7.1 节核对包描述引用的 `v<版本号>` 标签并记录它指向的冻结提交。
在仓库根目录先只读核对分支、未跟踪文件和两个差异范围。文件名和差异可能包含私密信息，只在本地查看。

```bash
git branch --show-current
git rev-parse HEAD
git status --short --untracked-files=all
git diff --stat
git diff --cached --name-status
git diff --cached --check
```

1. 对照本轮审查清单逐项核对新增、修改、删除和重命名。另查被忽略的构建输入；统计摘要不能代替内容审查。不要照抄历史文件列表或整仓暂存。
2. 经授权后只暂存审定的路径，复核完整暂存差异，按第 7.3 节检查候选树。记录路径、大小、摘要和树号；与已验预览树不一致时停止，逐份解释差异并补验。
3. 确认目标仓、分支、提交身份和远端最新提交。本地 `origin/main` 可能过期；仅在允许联网时刷新或查询。远端已前进时先复核，不能覆盖他人修改。
4. 只有获得发布授权才可提交、推送。核对提交树与审定树相同，以该提交的 CI 结果为准。标签、Release 和上传制品分别确认；测试索引验证见第九节。

**绝对禁止 force push**：不要使用 `git push --force` 或 `git push --force-with-lease`。遇到 non-fast-forward 时先 `git fetch`，审查远程改动，再通过正常 merge/rebase 解决；不能重写共享 `main` 历史。

---

## 十二、安装方式速查

| 场景 | 命令 | 前提 |
|---|---|---|
| 仅开发工具 | `python -m pip install -e ".[dev]"` | 已克隆仓库，未安装完整测试依赖 |
| 本地开发和完整非 live 测试 | `python -m pip install -e ".[dev,sqlite,telegram,observability]"` | 已克隆仓库 |
| GitHub 安装（默认 CLI） | `python -m pip install "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"` | Git + 网络 |
| GitHub 临时运行 | `uvx --from git+https://github.com/AIXP-Labs/SoulBot.git soulbot --help` | 已安装 uv |
| 隔离安装 | `pipx install "soulbot[sqlite] @ git+https://github.com/AIXP-Labs/SoulBot.git@main"` | 已安装 pipx |
| PyPI 安装（默认 CLI 和 Web） | `python -m pip install "soulbot[sqlite]>=1.0.1"` | Python 3.11+，批准的索引已提供 1.0.1，版本见 [PyPI 项目页](https://pypi.org/project/soulbot/) |

---

## 十三、常见问题

### Q1：为什么根目录没有 `requirements.txt`？

根项目使用 PEP 621 `pyproject.toml` 管理运行时依赖和 extras，这是构建与安装的权威来源。重复维护 `requirements.txt` 会产生版本漂移。独立示例工具可以拥有自己的锁文件，例如 AIBP 工具的 `requirements.lock`，其作用域不等于根包。

### Q2：`soulbot` 命令找不到？

```bash
python -m pip show soulbot
python -c "import sysconfig; print(sysconfig.get_path('scripts'))"
python -m soulbot --help
```

确认安装与运行使用同一个 Python。Windows 安装后可能需要重新打开终端，使 Scripts 目录进入 PATH。

### Q3：修改代码后命令没有变化？

检查导入位置：

```bash
python -c "import soulbot; print(soulbot.__file__)"
```

从源码开发并使用默认 CLI 时，运行 `python -m pip install -e ".[sqlite]"`。完整测试依赖见第 2.2 节。普通安装使用复制后的包。

仓库入口还可以直接验证来源与运行时：

```bash
python start.py --check
```

如果另一个同名包抢占导入路径，检查会失败而不是执行该包；运行 `python -m pip install --upgrade -e ".[sqlite]"` 后仍会在全新解释器中复核。若复核继续失败，应检查 `PYTHONPATH` 和当前 `python` 的实际位置。

### Q4：为什么安装后没有 `examples/` 和 `start.py`？

它们不属于 wheel/sdist 发行边界。安装后的标准入口是 `soulbot`，用 `soulbot create my_agent` 生成 Agent。需要完整示例时应克隆仓库。

### Q5：`dist/` 是什么，为什么会变大？

`dist/` 保存 wheel 和 sdist，多次构建会累计归档。Git 忽略不代表它们没有验收或回退价值；不要直接删除整个 `dist/`。按第 8.1 节每次选择尚不存在的专属输出目录，并保留旧归档及摘要；如需回收空间，应先确认保留策略和引用关系。CI 在干净构建目录内检查恰好一个 wheel 和一个 sdist，并检查归档成员、隐私和安装行为。

### Q6：PyPI 返回 “File already exists” 怎么办？

PyPI 文件不可覆盖。提高 `src/soulbot/__init__.py` 中的版本号，更新 CHANGELOG 和文档，再重新构建。不要尝试删除后用相同版本重新上传。

### Q7：PyPI 返回 403 或项目不存在？

检查账号是否拥有 `soulbot` 项目、token scope 是否正确、token 是否属于正式 PyPI 而非 TestPyPI，以及版本文件是否已存在。不能通过 force、改上传 URL或共享他人 token 绕过权限。

### Q8：为什么 `pip install soulbot` 得到的不是当前项目？

先运行：

```bash
python --version
python -m pip index versions soulbot
python -m pip show soulbot
```

SoulBot 1.0.1 要求 Python 3.11+。旧解释器在没有版本下限时可能选到 `0.1.1` Hello World 占位包。请在新的 Python 3.11+ 虚拟环境中按 [PyPI 安装与首次启动](#install-from-pypi) 安装，核对版本和来源，并确认相应的 SoulACP 与 SoulRun 依赖可解析。

### Q9：如何确认构建没有泄露隐私？

不要只看 Git 状态，因为 `dist/` 被忽略。应检查 `twine check`、CI package job、归档成员列表和 fresh-wheel smoke test，并人工确认没有 `.env`、token、数据库、span、本机路径或运行时缓存。

### Q10：必须创建 Git tag 才能发布 PyPI 吗？

PyPI 本身不要求 Git tag。SoulBot 直接使用 `README.md` 作为包描述，中文文档入口指向正式仓库的 `v<版本号>/README_CN.md`。按当前构建方式发布前，须确认仓库中的版本标签指向已审提交且链接可访问。创建和推送标签另需授权，详见第 7.1 节和第十一节。

### Q11：为什么 ACP 后台重复出现 `bound to a different event loop`？

如果调用栈位于 `sse_starlette.sse.EventSourceResponse`，通常是当前解释器仍在使用旧版 `sse-starlette`。旧实现会让 SoulBot Web Uvicorn 与后台 ACP MCP Uvicorn 跨事件循环共享退出事件；新版将退出状态按线程隔离。项目要求 `sse-starlette>=3.6.0,<4`，以覆盖 HEAD 响应的收尾和清理。

先确认实际导入位置与版本，再刷新 editable 安装：

```bash
python -c "import soulbot, sse_starlette; print(soulbot.__file__); print(sse_starlette.__version__)"
python -m pip install --upgrade -e ".[sqlite]"
```

不要通过隐藏日志或禁用 MCP GET/SSE 绕过；这会掩盖未完成的 ASGI 响应，并可能让 Claude 工具连接处于半失效状态。新版 ACP 桥也会在检测到旧的进程级 SSE 退出事件时直接拒绝启动并显示上述修复命令。

### Q12：项目目录为什么会突然增大，如何安全瘦身？

`.gitignore` 不限制磁盘占用。虚拟环境、前端依赖、执行缓存和演化快照都可能占用大量空间。先在仓库根目录查看体积报告和默认缓存清理预览。以下命令不删除文件。

```bash
python -B -m tools.repo_size_report
python -B -m tools.cleanup_local_artifacts
```

按需将以下选项单独加到预览命令中，检查具体路径和内容。

| 选项 | 新增候选项及注意事项 |
|---|---|
| `--include-dependencies` | 包括 `.venv`、`venv`、`env`、`node_modules` 和部分 CI、打包测试环境。工具跳过包含当前解释器环境的依赖目录，无法判断其他进程是否仍在使用它们。 |
| `--include-build` | 包括整个 `build/` 和 `dist/`。其中可能有第八节保留的发行归档、摘要或验收材料。需要保留其中任何文件时，不要用此选项执行清理。 |
| `--include-execution-temp` | 仅增加 `.execution_cache` 下满足条件的运行目录直属 `_tmp_*` 或 `*.tmp` 文件。`_index.json` 须标记 `status=completed`，且 `current_node` 为空值 `null` 或缺失。 |

**执行时会重新扫描工作树。** `--execute` 会删除当时所有符合条件的候选项。工具会复核路径位于工作树内、已被 Git 忽略且不含受跟踪文件。目录候选项会整棵删除，其中的 `.env`、日志、手工备份等不会逐个保留。若预览后工作树有变化，请重新预览。不能确认所有候选项均可删除时，请停留在预览阶段。

恢复点和治理证据应使用能核对引用关系的专用归档流程处理。

### Q13：长任务回复一小段后长时间不动，或者出现 `ACP_OUTCOME_UNKNOWN` 怎么办？

新版 Web UI 会显示 ACP 最近的脱敏活动类别、已用时间和距离最近活动的时间。活动标签如 `Executing tools`、`Updating plan` 和 `Reasoning` 仅反映最近一次上报，无法单独证明任务仍在推进或已经卡住。默认 `SHOW_THOUGHTS=true` 会把标准 typed thought 与 message 按到达顺序追加到同一个普通回复框；不翻译、不摘要、不截断、不删除 L2，也不创建独立 reasoning 对话框。设为 `false` 后需重载/重启 Agent，SoulBot 只隐藏未来新请求中的标准 `agent_thought_chunk`，普通 message 仍逐字输出，hidden thought 不进入 Web、Telegram、最终累计 Content 或新 Session SQLite。兼容 Claude 的 summarized reasoning 获取与本地显示值独立，所以 `false` 不保证减少推理成本；显式 `MAX_THINKING_TOKENS=0` 仍优先关闭对应请求。已有 Session 数据不会自动删除，Provider 不提供 thought 时也没有可显示内容。

切换页面或会话只会分离浏览器订阅。返回后，已完成内容从保存的会话历史读取，活动 Run 先加载有界快照，再从游标接收 SSE 增量。符合[终态日志恢复条件](frontend/README.md#terminal-journal-recovery)的中断、取消或失败记录才会补读已保存片段。状态单独显示。查看历史不会重新执行节点或调用模型。

需要停止时使用 **Stop** 请求取消当前轮次，已完成的写入无法撤销。Web/API 宿主重启时，默认的 `SOULBOT_RESUME_INTERRUPTED_RUNS=false` 会先询问是否接续符合条件的中断执行。显式启用后，符合条件的运行可接续，已授权的供给等待也可恢复。遇到 `ACP_OUTCOME_UNKNOWN` 时，SoulBot 不会自动重放可能非幂等的请求。先核对宿主 Run、SoulRun 执行记录及外部写入，再决定是否继续。

### Q14：新建 Web Session 后出现 `ACP_POOL_ACQUIRE_TIMEOUT` 怎么办？

先查看错误详情中的 `wait_reason`，并读取 `GET /observability/acp-pools`。`physical_capacity` 表示 `total_reserved` 已达到 `pool_max_connections`；应检查长请求、泄漏、取消状态和业务并发，再决定是否调整容量。`session_contention` 表示超时时仍有物理槽位，但 Provider session 或其公平等待队列被占用；不能简单延长 `pool_acquire_timeout`。旧版 SoulBot 曾只按 `Agent + user` 保存 Provider session_id，导致两个 Web Session 错误争用同一个 Claude 会话；新版已按 `Agent + user + SoulBot Session` 隔离，并拒绝迁移有歧义的旧映射。错误详情只包含数字容量统计和低基数原因，不包含 Provider session_id。

涉及连接池策略或进程内映射的配置修复需要重载相应 Agent 或重启实际进程，并核对新配置已生效；不是每次 acquire timeout 都需要重启。若旧进程仍有写类长任务，先等待其完成；必须提前终止时，按 `ACP_OUTCOME_UNKNOWN` 检查持久化状态。

`request_may_have_started=false` 只证明本次 acquire 对应的 prompt 尚未交给 Provider，不证明整个用户 Turn 从未执行：同一 Run 先前的模型轮次、工具或 SoulRun 节点可能已有写入。先核宿主 Run、SoulRun ledger 及外部目标，再由调用方决定继续或显式重试；不能据这个字段自动重发整条用户消息。

### Host归属发布和Run删除凭据的升级边界

Host owner元数据在Agent旁路目录完整写入后独占原子发布，保持原生cache命名空间和旧owner格式。Windows使用不覆盖目标的rename；Linux/macOS需要底层文件系统支持相应独占rename原语。不可用或落盘失败时拒绝注册执行，不回退为会覆盖已有owner的rename，也不创建SoulRun marker。进程中断可能留下未发布临时文件，不能把它当有效归属；既有损坏最终绑定仍须受控处理。

Run库保持既有主表和`user_version=3`，辅助删除凭据使用独立版本。凭据不含正文、工具输入输出或原始用户/会话标识；容量预留不是合法删除证明，只有删除事务提交后的匹配凭据可退役原结算意图。活owner未确认的依据不会因TTL被静默清除，容量不足会在会话删除动作前拒绝。

更新和代码回退都应先让当前Manager完成结算并优雅退出；不倒退生产DB、业务或env。旧版Store对新增辅助表的打开兼容不表示支持新旧Manager混合并发删除协议。部署后应核实际Run库、服务PID/birth、健康状态和当前CLI，而不是只看包版本号；具体资格与回退验证以该次发布记录为准。

删除预约的本地恢复登记有界（默认最多10000项），只保存操作ID、Session归属及原元数据摘要，不保存业务正文。创建应答不确定或释放失败后，恢复只确认/释放精确的已结束自有预约；未结算或在途登记会阻止Store假关。`RUN_DELETION_RECONCILIATION_PENDING`表示预约元数据仍待处理，不授权重演原删除回调或模型。主schema3及既有辅助表字段不变；进程死亡后的处理继续依靠已证明失效owner的原回收规则，不宣称跨进程恢复仍活owner丢失的RAM登记。

Agent热重载的框架状态先暂存、成功后提交，失败保持旧对象和Engine注册。它不回滚任意Python导入产生的外部副作用；模块代码应自行管理这类副作用。升级后仍需重启实际服务并核对发布输入，不能只以热重载成功替代部署资格。
