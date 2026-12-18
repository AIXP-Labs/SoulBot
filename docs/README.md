# SoulBot Documentation Map

This directory indexes the repository documentation and defines which file is
authoritative when several documents describe the same behavior.

## Reader map

| Need | Authoritative document |
|---|---|
| Install, build, package, or publish | [`INSTALL.md`](../INSTALL.md) |
| Use and configure SoulBot | [`GUIDE.md`](../GUIDE.md) |
| Empty execution history or ambiguous cache | [Diagnose Engine View](../GUIDE.md#engine-history) |
| Dependency versions and upgrade policy | [`DEPENDENCIES.md`](../DEPENDENCIES.md) and [`DEPENDENCIES_CN.md`](../DEPENDENCIES_CN.md) |
| Security and deployment boundaries | [`SECURITY.md`](../SECURITY.md) |
| Project decisions and conduct | [`GOVERNANCE.md`](../GOVERNANCE.md) and [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) |
| Contribute or report a problem | [`CONTRIBUTING.md`](../CONTRIBUTING.md) and [`CONTRIBUTING_CN.md`](../CONTRIBUTING_CN.md) |
| Function tools | [`guide/01-function-call-guide.md`](guide/01-function-call-guide.md) |
| `SOULBOT_CMD` services | [`guide/02-soulbot-cmd-guide.md`](guide/02-soulbot-cmd-guide.md) |
| Claude and Codex ACP native tool bridge | [`guide/03-acp-native-tool-bridge.md`](guide/03-acp-native-tool-bridge.md) |
| Frontend development | [`frontend/README.md`](../frontend/README.md) |
| Release history | [`CHANGELOG.md`](../CHANGELOG.md) |

The wheel provides the CLI and bundled Web UI. The source distribution adds the selected guides and `frontend/README.md`, not a frontend development checkout. Use the repository for tests, CI tools and examples.

## Sources of truth

Documentation summarizes executable contracts; it does not replace them.

| Contract | Source of truth |
|---|---|
| Package version | `src/soulbot/__init__.py` |
| Python dependencies, extras, and supported Python range | `pyproject.toml` |
| Exact frontend dependency graph | `frontend/package-lock.json` |
| Frontend scripts and Node range | `frontend/package.json` |
| CI matrices and commands | `.github/workflows/ci.yml` |
| Agent scaffold | `src/soulbot/templates/basic/` |
| Generated `.env` and `.env.example` | `src/soulbot/templates/default.env.example`, read by `_DEFAULT_ENV` in `src/soulbot/templates/__init__.py` |
| Host aggregate prompt and heartbeat format | `agent.py`, `prompt.aisp.aisop.json` and `heartbeat.aisp.aisop.json` under `src/soulbot/templates/basic/`; installed Agents may pin their own versions |
| Schedule, message and MCP guidance | `src/soulbot/docs/`. The basic Agent passes file paths for on-demand reading. |
| Codex Web access to SoulRun | [Restricted calls](guide/03-acp-native-tool-bridge.md#codex-soulrun-command), `src/soulbot/models/acp_llm.py` and `src/soulbot/models/soulrun_mcp.py` |
| Distribution description | `pyproject.toml` uses `README.md` directly. Both language links point to the release tag. |
| ACP transport, native sessions and pools | Installed SoulACP contracts; SoulBot's adapter does not redefine the SDK |
| Secret masking and release exclusions | `src/soulbot/privacy.py`, `src/soulbot/server/env_secrets.py`, `.gitignore` and `pyproject.toml` |
| Package privacy and Git tree checks | `src/soulbot/_private_files.py`, `src/soulbot/server/store_client.py`, `tools/web_acceptance_workspace.py` and `tools/check_release_privacy.py` |
| AISOP workflow, dispatch, gates and canonical reports | Installed SoulRun and its versioned contracts, not a second SoulBot implementation |
| Example package behavior | The package-local program, tests, and README under `examples/` |

When prose conflicts with code or configuration, fix both in the same change
and add a regression test when the contract is executable.

## Copies and generated records

- `src/soulbot/templates/basic/` is the source for newly scaffolded Agents.
  A corresponding file under `examples/simple/Soul_Agent/` may intentionally
  differ when the example has installed packages that the empty scaffold does
  not ship.
- `examples/simple/Soul_Agent/` is an installed example; `aiap_store/`,
  `ainp_store/`, and `aisp_store/` are package catalogs. Identical protocol
  files may be maintained mirrors or intentionally pinned component copies.
  Check ownership and version first; identical bytes do not authorize a global upgrade.
- `.evolution_snapshot/`, `.version_history/`, execution caches, and generated
  `out/` directories are historical or generated evidence. Do not rewrite
  them to satisfy editorial style checks. Change the generator or canonical
  source, then create new evidence through its governed workflow.
- Embedded protocol/tool snapshots with `MANIFEST.sha256.json` must be updated
  from their canonical source together with byte counts and hashes. Do not edit
  a frozen snapshot merely to restyle an example.
- Package-local documentation must remain usable after copying that package;
  it must not link to a repository-only file outside the package unless the
  dependency is explicitly documented.

Some generated AISP READMEs refer to `tools/aisp_hash.py` in the upstream
layout. In this checkout, run the following from the repository root to print
a local inventory for one skill. It neither updates the saved manifest nor
verifies the publisher.

```bash
python -B examples/simple/aisp_store/aisp_creator_evolution_aisp/aisp_reference_tools/aisp_hash.py --json examples/simple/aisp_store/yijing_aisp
```

## Documentation gate

The sdist includes the documentation listed in `pyproject.toml`. Examples,
frontend source, tests and workflows require a checkout. Validate the bundled
MCP, scheduling and messaging guides in isolation before activation. The
basic Agent supplies their paths and can read them when needed.

Run from the repository root:

```bash
python -m tools.check_docs
python -m tools.check_docs .
python -B -m tools.check_release_privacy --tree HEAD
```

The privacy command checks the committed tree at `HEAD`. Review staged and working-tree changes separately. The release workflow also checks the files in the built archives.

`check_docs` scans tracked Markdown outside generated/history directories. It
validates UTF-8, relative files, Markdown fragments, balanced fenced blocks,
fenced Python syntax, machine-specific absolute paths, and high-risk credential
shapes. It also validates active `MANIFEST.sha256.json` paths, sizes, and hashes.
Syntax validation does not execute examples. The gate deliberately does not
claim that an external website is available or that a syntactically valid
example behaves as described; those require targeted review and tests.

The explicit `.` form also scans active untracked Markdown and is useful before
the files enter Git. CI uses the tracked-file form so generated or local
evidence cannot silently expand the validation boundary.

For a separate report on internal reference numbers, run
`python -m tools.check_internal_refs src/soulbot tests --quiet`.
Use an explicit threshold only for a scoped reference cleanup.

Before merging documentation changes:

1. Update every maintained English/Chinese pair in the same change.
2. Verify commands against the current CI workflow and package scripts.
3. Keep measured test counts dated and separate from guaranteed behavior.
4. Review examples for secrets, personal paths, destructive commands, and
   permissions that exceed the stated trust boundary.
5. Regenerate indexes or mirrors from their source instead of hand-editing
   generated output.
6. State whether evidence came from synthetic controls, actual tests, byte-exact
   reuse, a candidate, or a real deployment. A docs gate does not certify any of
   those outcomes. Follow [SECURITY.md](../SECURITY.md) for private incident
   reporting; ignore rules and masking do not revoke credentials or clean history.

---

# SoulBot 文档地图

本目录索引仓库文档，并规定多个文件描述同一行为时应以哪个文件为权威。

## 阅读入口

| 需求 | 权威文档 |
|---|---|
| 安装、构建、打包或发布 | [`INSTALL.md`](../INSTALL.md) |
| 使用和配置 SoulBot | [`GUIDE.md`](../GUIDE.md) |
| 执行记录为空或编号冲突 | [执行进度排查](../GUIDE.md#engine-history) |
| 依赖版本与升级策略 | [`DEPENDENCIES.md`](../DEPENDENCIES.md) 与 [`DEPENDENCIES_CN.md`](../DEPENDENCIES_CN.md) |
| 安全与部署边界 | [`SECURITY.md`](../SECURITY.md) |
| 项目决策与行为准则 | [`GOVERNANCE.md`](../GOVERNANCE.md) 与 [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) |
| 贡献或报告问题 | [`CONTRIBUTING.md`](../CONTRIBUTING.md) 与 [`CONTRIBUTING_CN.md`](../CONTRIBUTING_CN.md) |
| Function Tool | [`guide/01-function-call-guide.md`](guide/01-function-call-guide.md) |
| `SOULBOT_CMD` 服务 | [`guide/02-soulbot-cmd-guide.md`](guide/02-soulbot-cmd-guide.md) |
| Claude 与 Codex ACP 原生工具桥 | [`guide/03-acp-native-tool-bridge.md`](guide/03-acp-native-tool-bridge.md) |
| 前端开发 | [`frontend/README.md`](../frontend/README.md) |
| 发布历史 | [`CHANGELOG.md`](../CHANGELOG.md) |

wheel 提供命令行和打包后的网页。源码包另含选定的指南和 `frontend/README.md`，不包含前端开发源码。运行测试、CI 工具或示例时请使用仓库。

## 权威源

文档用于解释可执行契约，不能替代契约本身。

| 契约 | 权威源 |
|---|---|
| 包版本 | `src/soulbot/__init__.py` |
| Python 依赖、extra 与 Python 支持区间 | `pyproject.toml` |
| 前端精确依赖图 | `frontend/package-lock.json` |
| 前端脚本与 Node 支持区间 | `frontend/package.json` |
| CI 矩阵与命令 | `.github/workflows/ci.yml` |
| Agent 脚手架 | `src/soulbot/templates/basic/` |
| 生成的 `.env` 与 `.env.example` | `src/soulbot/templates/default.env.example`，由 `src/soulbot/templates/__init__.py` 中的 `_DEFAULT_ENV` 读取 |
| Host 总提示与 heartbeat 格式 | `src/soulbot/templates/basic/` 下的 `agent.py`、`prompt.aisp.aisop.json`、`heartbeat.aisp.aisop.json`；已安装 Agent 可固定自己的版本 |
| Schedule、Message 与 MCP 指南 | `src/soulbot/docs/`。基础 Agent 提供文件路径，按需读取。 |
| Codex 网页接入 SoulRun | [受限调用](guide/03-acp-native-tool-bridge.md#codex-soulrun-command)、`src/soulbot/models/acp_llm.py` 和 `src/soulbot/models/soulrun_mcp.py` |
| 发行包描述 | `pyproject.toml` 直接使用 `README.md`。两份 README 的语言切换链接均指向对应发行标签。 |
| ACP 传输、原生会话与连接池 | 已安装 SoulACP 的契约；SoulBot 适配层不重新定义 SDK |
| 敏感值掩码与分发排除 | `src/soulbot/privacy.py`、`src/soulbot/server/env_secrets.py`、`.gitignore`、`pyproject.toml` |
| 包隐私与 Git 树检查 | `src/soulbot/_private_files.py`、`src/soulbot/server/store_client.py`、`tools/web_acceptance_workspace.py`、`tools/check_release_privacy.py` |
| AISOP 工作流、派发、门及 canonical 报告 | 已安装 SoulRun 的版本化契约，不在 SoulBot 重造内核 |
| 示例包行为 | `examples/` 下包内程序、测试与 README |

文档与代码或配置冲突时，应在同一变更中修复两者；可执行契约还应补回归测试。

## 副本与生成记录

- `src/soulbot/templates/basic/` 是新 Agent 脚手架的权威源。对应的
  `examples/simple/Soul_Agent/` 文件可以因示例已安装额外包而有意不同。
- `examples/simple/Soul_Agent/` 是已安装示例；`aiap_store/`、`ainp_store/`
  与 `aisp_store/` 是包目录。相同协议文件可能是受维护镜像，也可能是有意固定的组件副本；先核实归属及版本，字节相同不授权全局升级。
- `.evolution_snapshot/`、`.version_history/`、执行缓存和生成的 `out/`
  是历史或生成证据。不得为了编辑风格而改写；应修改生成器或权威源，再通过受治理流程生成新证据。
- 带 `MANIFEST.sha256.json` 的内嵌协议/工具快照必须从权威源同步，并同时更新字节数与哈希；
  不得仅为调整示例样式而改写冻结快照。
- 包内文档在复制该包后仍应可用；除非明确声明依赖，否则不得链接包外仅仓库存在的文件。

部分 AISP 生成的 README 使用上游的 `tools/aisp_hash.py` 路径。在本仓根目录可运行下列命令，
输出一个技能的本地清单。该命令不会更新已保存的清单，也不验证发布者身份。

```bash
python -B examples/simple/aisp_store/aisp_creator_evolution_aisp/aisp_reference_tools/aisp_hash.py --json examples/simple/aisp_store/yijing_aisp
```

## 文档门禁

源码包包含 `pyproject.toml` 列出的文档。示例、前端源码、测试及工作流需从仓库获取。
基础 Agent 提供 MCP、调度和消息指南的路径，按需读取。启用变更前须在隔离环境验证这些随包指南。
工作流状态、派发、确认门及正式报告以已安装 SoulRun 的版本化契约为准。

在仓库根目录运行：

```bash
python -m tools.check_docs
python -m tools.check_docs .
python -B -m tools.check_release_privacy --tree HEAD
```

隐私命令核对 `HEAD` 已提交的 Git 树。暂存区和工作树中的未提交改动需要另行核查。发行流程还会检查构建后归档中的文件。

`check_docs` 扫描受 Git 管理且不属于生成/历史目录的 Markdown，检查 UTF-8、
相对文件、Markdown 锚点、代码围栏闭合、Python 围栏语法、本机绝对路径及高风险凭据
形态；同时校验活动 `MANIFEST.sha256.json` 的路径、字节数与哈希。语法检查不会执行
示例；门禁也不会声称外部网站持续可用，或证明语法正确的示例具有文中描述的行为，
后两项仍需定向审查与测试。

显式传入 `.` 时还会扫描活动的未跟踪 Markdown，适合文件进入 Git 之前使用。CI 使用
受跟踪文件模式，避免生成物或本机证据静默扩大门禁范围。

如需单独统计内部引用编号，运行
`python -m tools.check_internal_refs src/soulbot tests --quiet`。
只有在专项清理引用时才为明确范围指定阈值。

合并文档变更前：

1. 在同一变更中更新所有受维护的中英文对照文件。
2. 对照当前 CI workflow 与包脚本核验命令。
3. 测试数量必须标注核验日期，并与行为保证分开表述。
4. 检查示例中的凭据、个人路径、破坏性命令及超出声明范围的权限。
5. 从权威源重新生成索引或镜像，不手工修补生成物。
6. 明确证据来自合成控制、实际测试、字节复用、候选还是实际部署；文档门禁不能认证
   这些运行结果。私密事件报告遵循 [SECURITY.md](../SECURITY.md)；忽略规则或掩码
   不等于撤销凭据或清理历史。
