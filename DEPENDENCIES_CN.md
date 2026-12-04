# SoulBot 依赖策略与已验证基线

根 Python 声明与开发锁于 2026-12-02 对齐。
较早的 CI、包索引和执行核验保留原日期和范围。

下表区分声明下限、CI目标和带日期的资格记录，不声称当天候选已通过全部矩阵。
较早组件核验保留当时范围，见[CHANGELOG.md](CHANGELOG.md)。

本文是 SoulBot 仓库的依赖清单权威，记录直接依赖策略、声明版本与锁定版本、
锁文件归属、升级例外和复现命令。

英文版见 [DEPENDENCIES.md](DEPENDENCIES.md)。

## 1. 版本策略

- SoulBot 是 Python 库和 CLI。根 Python 依赖采用“已验证最低版本 + 下一个破坏性
  major 上界”，不发布平台专属根锁文件。下游应用可在已测兼容区间内解析安全、
  patch 和 minor 更新。SoulACP、SoulRun、certifi 和仅在 Windows 生效的 tzdata
  只声明版本下限。
- 前端是应用制品，`frontend/package-lock.json` 是精确依赖权威，必须与
  `frontend/package.json` 同步更新。
- 独立 AIBP 邮件工具支持 Python 3.11+，通用锁文件位于
  `examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools/requirements.lock`。
- GitHub Actions 固定到不可变 commit SHA，同时在注释保留 release tag 便于审计。
- 根项目 Python 依赖表记录声明的兼容下限，不是锁文件，也不保证每次干净安装得到
  完全相同的传递依赖图。需要精确环境证据时，应保存
  `python -m pip list --format=freeze` 的输出。
- 直接包名必须与源码实际导入的发行包一致，并在标准 `pip` 洁净环境中验证；已有
  `uv` 环境解析成功并不足够，因为无关传递依赖可能掩盖拼错的包名。

## 2. 运行时矩阵

| 范围 | 声明/目标区间 | CI目标或另行记录的基线 |
|---|---|---|
| SoulBot Python | >=3.11 | 3.11、3.12、3.13、3.14、3.15 |
| 前端 Node.js | `^22.18.0 \|\| ^24.11.0 \|\| ^26.0.0` | 22.23.1、24.18.0、26.5.0 |
| AIBP 工具 Python | 3.11+ | 历史独立包核验：3.10.18、3.14.6 |
| 矩阵 CI 主机 | Ubuntu latest | 上述 Python 与 Node 矩阵 |
| Windows矩阵 | Windows latest | Python 3.11、3.12、3.13、3.14、3.15 |

Windows 3.15的CI格显式设置`PYYAML_FORCE_LIBYAML=0`，使用PyYAML官方支持的
纯Python构建选项。PyYAML 6.0.3没有cp315 Windows wheel，默认源码构建需要
Microsoft C++ Build Tools。这是明确的构建变体，不能据此声称没有编译器的普通
安装也通过。其余矩阵格使用常规安装。矩阵列项是CI目标，不是托管运行回执。

官方 [Python 生命周期](https://devguide.python.org/versions/)记录 Python 3.10 于
2026-10-01 结束支持。AIBP 0.2.0 为接纳安全更新，当前要求 Python 3.11 或更高版本；
历史 Python 3.10 成绩仍保留，但不构成当前支持承诺。SoulBot 自身的 Python 3.11 下限不变。

### 外部 Codex ACP CLI

SoulACP 0.2.7 建议为 Codex 后端单独安装 npm 包 `@agentclientprotocol/codex-acp>=2.13.0`。
安装或升级命令：
`npm install -g "@agentclientprotocol/codex-acp@>=2.13.0"`。
适配器自带兼容的 `@openai/codex`；升级独立全局 Codex CLI 不会升级适配器。
此要求不是 Python `soulacp` 的版本约束。安装后记录实际解析的适配器和内嵌
Codex 版本；升级和重启宿主前必须等待在途任务结束。

### 可选覆盖 Claude Code CLI

Claude ACP 适配器默认选用自带的 Claude Code。运维可以用 `CLAUDE_CODE_EXECUTABLE`
指定单独管理的可执行文件。[Claude Agent ACP 0.114.0](https://github.com/agentclientprotocol/claude-agent-acp/blob/v0.114.0/src/claude-cli.ts)
的常规 SDK 初始化路线使用覆盖时，Claude Code 需为 2.1.328 或更新。
用 `claude-agent-acp --cli auth login` 为实际选中的 CLI 登录。
配置明确的模型选择器前，核对适配器版本和账号公布的可用模型。脚手架默认值以生成的环境模板为准。

### 外部 Claude ACP 适配器

Claude 后端经单独安装的 npm 包 `@agentclientprotocol/claude-agent-acp>=0.114.0` 启动，
此版本范围沿用 SoulACP 0.2.7 的安装建议。安装或升级命令：
`npm install -g "@agentclientprotocol/claude-agent-acp@>=0.114.0"`。
适配器经 `@anthropic-ai/claude-agent-sdk` 内嵌自己的 Claude Code（0.109.0 内嵌 2.1.328），
默认运行内嵌版本；升级全局 Claude Code CLI 不会升级适配器。0.59.0 内嵌 2.1.207，
选择 Opus 5.5 时返回 HTTP 400（要求 2.1.280 或更新）。此要求不是 Python `soulacp`
的版本约束。用 `claude-agent-acp --version` 核验实际版本；升级和重启宿主前必须等待在途任务结束。

## 3. SoulBot Python 依赖

### 核心运行时

| 包 | 约束 | 声明下限 |
|---|---|---|
| soulacp | `>=0.2.7` | 0.2.7 |
| soulrun | `>=1.0.1` | 1.0.1 |
| mcp | `>=1.30.0,<2` | 1.30.0 |
| certifi | `>=2026.10.18` | 2026.10.18 |
| cryptography | `>=50.0.0,<51` | 50.0.0 |
| PyJWT | `>=2.15.0,<3` | 2.15.0 |
| python-multipart | `>=0.0.32,<1` | 0.0.32 |
| pydantic | `>=2.13.4,<3` | 2.13.4 |
| fastapi | `>=0.139.2,<1` | 0.139.2 |
| uvicorn | `>=0.51.0,<1` | 0.51.0 |
| click | `>=8.4.2,<9` | 8.4.2 |
| python-dotenv | `>=1.2.2,<2` | 1.2.2 |
| PyYAML | `>=6.0.3,<7` | 6.0.3 |
| sse-starlette | `>=3.6.0,<4` | 3.6.0 |
| tzdata（仅Windows） | `>=2026.6; sys_platform == 'win32'` | 2026.6 |

Windows没有系统IANA时区数据库。条件依赖`tzdata`使干净Python安装中的
`CronTrigger`能够解析`UTC`、`America/New_York`及夏令时转换。Ubuntu使用系统
zoneinfo数据库，该Windows条件不会在Linux额外安装此包。

SoulACP 和 SoulRun 的依赖下限为 `soulacp>=0.2.7` 和 `soulrun>=1.0.1`。
根开发锁解析到公开发行的 SoulACP 0.2.7 和 SoulRun 1.0.1。
后续主版本的兼容性需要单独验证。

MCP 认证/HTTP 依赖闭包还为 `certifi`、`cryptography`、`PyJWT` 和
`python-multipart` 明确设置安全下限。参考
[certifi 公告](https://github.com/advisories/GHSA-6q48-6c7w-9gw2)、
[cryptography 公告](https://github.com/advisories/GHSA-g6cj-pr64-35w5)、
[PyJWT 公告](https://github.com/advisories/GHSA-42vr-xj54-vc7v) 和
[python-multipart 公告](https://github.com/advisories/GHSA-v9pg-7xvm-68hf)。
依赖存在不表示 SoulBot 使用了各公告所述的全部受影响配置。`certifi` 仅设下限，
避免按日历年份设置上界而阻断后续 CA 信任库更新；其余三项保留声明的 major 上界。
应在全新环境重新解析并审计实际结果，修改约束不会修复既有共享环境。

官方 MCP Python SDK 是核心依赖，因为 Claude ACP 宿主工具使用带认证的本机回环
Streamable HTTP MCP 桥。`<2` 上界是有意设置：MCP Python SDK 2.x 不是本版本
已验收的兼容目标，其 API 不同。本次下限 1.30.0 包含上游 GET/SSE
资源归属修复：正常返回、异常和取消均关闭通道两端，见
[固定版本源码](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/streamable_http.py)。

SoulRun 提供 Execute Engine（`soulrun_aiap`）。声明 `engine_backend='soulrun'`
的代理将普通轮交给 `soulrun(...)`，Host heartbeat 分支绕过该调用。
SoulBot 负责 Host 和依赖策略，SoulRun 负责执行，SoulACP 负责连接模型入口。

#### 根开发锁与生产资格

仓库根目录的 `uv.lock` 记录开发和测试依赖，涵盖所有声明的 extra 和仅在 Windows
生效的 `tzdata` 标记，使用公开 PyPI 工件。pip 兼容性矩阵按 `pyproject.toml`
在各平台独立解析。CI 核对已提交的根锁和 AIBP 锁，并在兼容性矩阵之外分别审计
两个项目的精确锁定环境。可在隔离副本中核验根锁。

```bash
uv lock --offline --no-config --check --no-sources --default-index https://pypi.org/simple
uv sync --no-config --locked --all-extras --no-editable --no-sources --default-index https://pypi.org/simple
uv --offline --no-config pip check
```

依赖声明变更后，使用以下命令重新生成根锁。

```bash
uv lock --no-config --no-sources --default-index https://pypi.org/simple
```

2026-11-12 的生产资格使用 SoulBot 1.0.0、本地 SoulACP `0.2.6+codex259` wheel
及官方 pip SoulRun 1.0.1。该组合有独立的精确工件摘要和验收记录，相关测试只适用
当时的组合。2026-12-02 的生产验收使用 SoulBot 1.0.0、官方 PyPI SoulACP 0.2.7
与官方 pip SoulRun 1.0.1。按正式发行证明核对实装 Runtime，维护时使用对应的恢复
工件和运维记录。npm 适配器版本分别见公开安装建议与生产记录。
根锁不纳入本机路径和未发布工件。

### 可选运行时组

FastAPI等核心依赖可能传递安装`opentelemetry-api`。`observability` extra提供SDK和
exporter；未选择该extra的wheel安装必须能在没有SDK/exporter时正常使用。仅存在
API命名空间不代表安装了该extra，也不能据此断定已启用遥测导出。

| extra | 包 | 约束 / 声明下限 |
|---|---|---|
| `telegram` | python-telegram-bot | `>=22.8,<23` / 22.8 |
| `sqlite` | aiosqlite | `>=0.22.1,<1` / 0.22.1 |
| `observability` | OpenTelemetry API、SDK、OTLP HTTP、OTLP gRPC | `>=1.45.1,<2` / 1.45.1 |

标准 `run`、`web`、`api-server`、`telegram` 命令构造 `DatabaseSessionService`，
运行它们需要安装 `.[sqlite]`；Telegram 另需 `.[telegram]`。仅核心安装可用于显式选择服务
的库调用，以及 CLI 帮助和脚手架。依赖被划为 extra 不表示默认持久 CLI 可在缺少该依赖时运行。

### 开发、安全与发布组

| extra | 包 | 约束 / 声明下限 |
|---|---|---|
| `dev` | coverage[toml] | `>=7.15.2,<8` / 7.15.2 |
| `dev` | pytest | `>=9.1.1,<10` / 9.1.1 |
| `dev` | pytest-asyncio | `>=1.4.0,<2` / 1.4.0 |
| `dev` | pytest-timeout | `>=2.4.0,<3` / 2.4.0 |
| `dev` | psutil | `>=7.2.2,<8` / 7.2.2 |
| `dev` | pathspec | `>=1.1.1,<2` / 1.1.1；仓库隐私测试直接导入 |
| `dev` | hatchling | `>=1.31.0,<2`；隐私回归直接构建wheel/sdist，与PEP 517隔离构建后端分开声明 |
| `dev` | httpx2 | `>=2.12.0,<3` / 2.12.0 |
| `dev` | ruff | `>=0.16.0,<0.17` / 0.16.0 |
| `security` | bandit | `>=1.9.4,<2` / 1.9.4 |
| `security` | pip-audit | `>=2.10.1,<3` / 2.10.1 |
| `release` | build | `>=1.5.0,<2` / 1.5.0 |
| `release` | twine | `>=7.0.0,<8` / 7.0.0 |

兼容下限只有在验证后才会上调，但普通安装可以在约束范围内选择更新版本。安装并验证
完整开发/运行矩阵：

```bash
python -m pip install -e ".[dev,telegram,sqlite,observability,security,release]"
python -m pip check
```

SoulBot 的 ASGI 测试直接导入 `httpx2`。它是当前 Starlette 所采用、由 Pydantic
维护的后继包。声明的开发下限为 `httpx2>=2.12.0`，根锁将 `httpx2` 和传输依赖
`httpcore2` 均解析为 2.17.1。干净环境中的测试继续导入 `httpx2`。

Redis 与 PostgreSQL 包有意不作为 extra 声明。SoulBot 当前没有提供对应运行时后端，
可安装依赖不能被描述成已经实现的能力。未来若实现后端，必须先定义服务合同、迁移策略和
真实集成测试，再在包元数据中公开。

## 4. 前端依赖

`frontend/package-lock.json` 是精确可复现边界，表内列出锁定的直接版本。Node 声明
下限为 22.18.0、24.11.0 和 26.0.0，CI 矩阵目标为 22.23.1、24.18.0 和 26.5.0。
实际执行的版本以运行回执为准。普通 Web/API 启动使用包内静态产物，不要求安装 npm 依赖。

| 类型 | 包 | 锁定版本 |
|---|---|---|
| 运行时 | dompurify | 3.5.0 |
| 运行时 | marked | 18.0.6 |
| 运行时 | pinia | 4.0.2 |
| 运行时 | vue | 3.5.42 |
| 运行时 | vue-router | 5.2.0 |
| 开发 | @types/node | 26.1.1 |
| 开发 | @vitejs/plugin-vue | 6.0.8 |
| 开发 | @vue/tsconfig | 0.9.1 |
| 开发 | jsdom | 29.1.1 |
| 开发 | typescript | 6.0.3 |
| 开发 | vite | 8.1.6 |
| 开发 | vitest | 4.1.12 |
| 开发 | vue-tsc | 3.3.7 |

### TypeScript 7 例外

已记录的兼容性核验未采用 TypeScript 7.0.2；该核验使用的 `vue-tsc` 3.3.7
仍导入 `typescript/lib/tsc`，而 TypeScript 7 不再导出该子路径，组合会在应用类型检查
开始前直接失败。因此 `typescript` 保持 `~6.0.3`，直到 `vue-tsc` 正式支持
TypeScript 7。这是经过复现的兼容性上界，不是漏升版本。

### 显式 Ruff 策略

Ruff 0.16 扩大了默认启用规则集合。仓库此前依赖该隐式默认值，因此干净安装 0.16 时出现
853 条 finding，而 0.15.22 基线为零。现在根项目显式选择稳定的
`E4`/`E7`/`E9`/`F` 基线，并增加 `B004`、`B023`、`B905`、`RUF012` 四类正确性检查。
仅对有意使用共享 class queue 的测试 double 忽略 `RUF012`。Ruff 已升级到 0.16.0，后续版本
不能再通过改变默认规则静默重定义 CI 策略。

## 5. AIBP 工具依赖

AIBP 0.2.0 可脱离 SoulBot 独立执行，因此拥有独立 `pyproject.toml`。
其中 `uv.lock` 是 uv 开发/测试环境的权威锁；`requirements.lock` 继续作为 Python
3.11/3.14 CI 矩阵使用的跨平台 pip 锁。包元数据变化时必须同时更新两者。根项目元数据测试
会逐项比较 AIBP 声明的直接依赖 specifier 与 `uv.lock`，即使 CI 没有 `uv` 可执行文件，
半更新的 lint 或测试依赖也会让普通测试失败。

包自身声明运行时安全下限 `certifi>=2026.10.18`、`dnspython>=2.9.2,<3`、
`filelock>=4.2.1,<5`、`oauthlib>=4.0.1,<5`、`pyasn1>=0.6.5,<0.7` 和
`urllib3>=2.8.0,<3`，`outlook` extra 声明 `PyJWT>=2.15.0,<3`。
这些依赖由 AIBP 自身管理。filelock 或 oauthlib 的主版本升级及 Python 下限变化
须通过独立 AIBP 单元测试和依赖审计。

| 组 | 直接包与锁定版本 |
|---|---|
| runtime | imap-tools 1.13.0；email-validator 2.3.0；pydantic 2.13.4；pydantic-settings 2.14.2；google-auth-oauthlib 1.4.0；google-api-python-client 2.198.0；myl-discovery 0.6.4；tenacity 9.1.4；keyring 25.7.0；filelock 4.2.1；structlog 26.1.0；charset-normalizer 3.4.9；pybreaker 1.4.1；requests 2.34.2；certifi 2026.10.18；dnspython 2.9.2；oauthlib 4.0.1；pyasn1 0.6.5；urllib3 2.8.0 |
| `outlook` | msal 1.37.0；PyJWT 2.15.0 |
| `parser` | mail-parser-reply 1.36 |
| `test` | pytest 9.1.1；pytest-mock 3.15.1；ruff 0.16.0 |
| build | setuptools 83.0.0 |

为 AIBP 建立独立环境，激活后再执行下列 `python -m pip` 命令。在 Windows 上，
SoulBot 要求 `tzdata>=2026.6`，AIBP 的跨平台锁指定 `tzdata==2026.3`，
两者无法在同一环境同时满足。AIBP 的依赖锁和可选功能归 AIBP 项目管理。

从 Python 3.11 最低版本重新生成通用锁：

```bash
cd examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools
uv lock
uv lock --check
uv run --locked --extra test pytest -q
uv run --locked --extra test ruff check .
uv pip compile pyproject.toml --universal --python-version 3.11 --strip-extras --output-file requirements.lock
python -m pip install -r requirements.lock
python -m pip install ".[test,outlook,parser]"
python -m pip check
```

跨平台 `requirements.lock` 按操作系统和 Python 版本标记固定运行依赖版本，
不包含工件哈希。独立 AIBP 的 pip 任务在 Ubuntu 上覆盖 Python 3.11 和 3.14 的
兼容性。锁定审计使用 AIBP 自己的 `uv.lock`，在独立环境覆盖声明的 extras。

## 6. GitHub Actions

| Action | Release | 不可变 SHA |
|---|---|---|
| actions/checkout | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| actions/setup-python | v7.0.0 | `5fda3b95a4ea91299a34e894583c3862153e4b97` |
| actions/setup-node | v7.0.0 | `820762786026740c76f36085b0efc47a31fe5020` |

Dependabot 每周检查根 Python、AIBP Python、前端 npm 和 GitHub Actions。自动提案不等于
兼容性证据，合并前仍必须通过完整 CI 矩阵。

## 7. 必须执行的验证

请在独立开发或打包副本中执行下列命令。Vite 会清空并重建该副本的 `src/soulbot/server/static/`。新的包输出目录用于隔离不同批次的 wheel 和 sdist 制品。受管运行环境按正式静态清单保留兼容资源。

```bash
# Python
python -m ruff check src tests tools start.py
python -m tools.check_docs
python -m tools.repo_size_report --tracked-only --check
python -m pytest -q -m "not live" --timeout=120
python -m bandit -r src/soulbot examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools -x src/soulbot/templates,examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools/tests -ll
python -m pip_audit --local

# 前端
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check

# 用已审查的活动与兼容资源构建制品
cd ..
test ! -e dist/review-new || exit 1
python -m build --outdir dist/review-new
python -m twine check dist/review-new/soulbot-1.0.0-py3-none-any.whl dist/review-new/soulbot-1.0.0.tar.gz
```

每次构建选择新的专属输出名；示例目录必须尚不存在。PowerShell 用
`if (Test-Path -LiteralPath dist/review-new) { throw "Output exists" }` 替代
`test ! -e`。保留旧归档；CI 要求所选干净输出目录仅含一个 wheel 和一个 sdist，
不是混入以前的构建。

开发阶段应在干净目录或临时输出目录构建。仓库虽然忽略 `dist/`，但被忽略的制品仍占用
本地磁盘，不能误算成源码体积。

## 8. 升级检查表

1. 从权威包注册表和上游运行时发布页确认直接版本。
2. 同时更新约束与锁文件。
3. 每次 major 升级必须阅读破坏性变更说明。
4. 执行 Windows/Linux、全部 Python/Node 支持线、文档校验、安全审计和制品 smoke test。
5. TypeScript 7 等有意例外必须记录，不能用陈旧 pin 隐藏。
6. 同一变更中同步更新本文与 `DEPENDENCIES.md`。
