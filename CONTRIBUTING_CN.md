# 贡献 SoulBot

感谢您有兴趣为 SoulBot 做出贡献！

> ⚠️ **当前阶段的贡献政策**
>
> 我们欢迎通过 **GitHub Issues 进行讨论**。
>
> **当前不接受外部 Pull Request。** 如果您有任何建议 — bug 报告、功能想法、新示例代理或改进 — 请通过 Issue 描述。如果我们认为有价值，由维护者实现并在 commit/release notes 中署名感谢您。
>
> 此政策未来会重新审视。

> **当前治理方式**
>
> SoulBot 处于早期开发阶段。下方流程描述的是**目标**开发模型。初期决策由 AIXP Labs 核心维护者做出；社区讨论窗口将随贡献者基数增长而扩大。

## 如何贡献

### 报告 Issue

- 使用 [GitHub Issues](https://github.com/AIXP-Labs/SoulBot/issues) 报告 bug、提议功能或建议新示例
- 附 Python 版本、OS、LLM CLI 工具版本
- 使用合成输入提供最小复现步骤，并删除私密数据
- 安全漏洞通过 [SECURITY.md](SECURITY.md) 的私密入口报告，不发公开 Issue；
  不得附真实凭据或私有诊断文件
- AISOP / AIAP 相关问题请引用相关的 `.aisop.json` 文件

### 讨论驱动开发

1. 通过 issue 提出讨论
2. 维护者评估价值、可行性和公理 0 合规性
3. 讨论达成共识后，由维护者实现变更
4. 贡献者在 commit / release notes 中获得署名

### 提议新代理示例

提议新示例时，请在 issue 中包含：

- **使用场景** — 该代理解决什么问题
- **代理类型** — LLM / Sequential / Parallel / Loop / Multi-agent
- **是否使用 AIAP 包格式** — 是/否
- **外部依赖** — LLM API、MCP server、工具需求
- **为什么**该示例对社区广泛有用

维护者将评估并实现（如批准）。

## 贡献原则

### 质量标准

- 行为变更必须包含定向回归测试；共享契约和用户工作流需要扩大覆盖范围
- 代码风格：`ruff`（配置见 `pyproject.toml`）
- 新增或修改的 Python API 必须使用 Python 3.11+ 类型注解
- 最大行长：100 字符
- 公开函数和类必须有 docstring
- 禁止 wildcard imports

必须先从经过审查的包来源取得满足声明的 SoulRun 版本，见[安装前提](INSTALL.md)。
使用独立开发环境，不接入 live Agent 配置或生产数据库。

在独立源码检出的仓库根目录运行以下检查。源码发行包不含仓库工具、前端源码和测试套件。
CI 会在 Ubuntu 和 Windows 上运行非 live 测试。Windows 上的 Python 3.15 作业在安装依赖时
设置 `PYYAML_FORCE_LIBYAML=0`，构建方式见[依赖指南](DEPENDENCIES_CN.md)。
下面的定向测试检查包元数据、文档和发行隐私。

```bash
python -m pip install -e ".[dev,sqlite,telegram,observability]"
python -m pip check
python -m ruff check src tests tools start.py
python -m tools.check_docs
python -m pytest -q -m "not live" tests/test_project_metadata.py tests/test_ops_tools/test_documented_contracts.py tests/test_ops_tools/test_release_privacy.py
soulrun --verify-engine
python -m pytest -q -m "not live"
```

当前没有 `distributed` extra，也不宣称已实现 Redis/PostgreSQL 运行时后端。
隐私回归使用合成 canary 与临时数据；可用 `-B`、`PYTHONDONTWRITEBYTECODE=1`、
`-p no:cacheprovider` 和全新外置 `--basetemp` 隔离测试工作区，不得指向 live 数据库。
非 live 测试选择不等于允许调用真实已认证模型或变更外部/生产服务；
依赖获取与审计本身是单独明确请求的联网步骤。

请在独立开发或打包副本中执行以下前端检查。Vite 默认清空并重建
`src/soulbot/server/static/`。下列命令通过 `--outDir` 将构建输出定向到
`build/web-ui-check/`。Vite 构建前会清空该目录，请勿在其中存放需要保留的文件。
开发和发行审查见[前端指南](frontend/README.md)。

前端变更还必须执行：

```bash
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

前端源码和对应的内容哈希资源应一起审查。
打包前按[前端验证指南](frontend/README.md#verification)核对活动构建和已提交的兼容资源。

带 `live` 或 `live_codex` 标记的测试会调用已认证的外部 CLI，必须由运行者明确授权，
不得加入普通 Pull Request CI。

### 打包与隐私审查

从未提交的文档变更开始检查时，`python -m tools.check_docs` 只按 Git 清单扫描。新增文件还要在干净副本中用 `python -m tools.check_docs .` 检查，并核对源码包文档白名单。提交示例仅使用合成数据；请勿提交由本机安装生成的 Agent、配置、数据库、网页截图或验收回执。

从已审提交构建前，运行 `python -B -m tools.check_release_privacy --tree HEAD`。
它读取已提交的 Git 对象。另行审查暂存改动和未跟踪文件，再从同一提交的干净检出构建，
避免本地文件混入发行包。

用合成凭据、地址和邮件正文验证日志，同时检查控制台和文件输出。验证本地 Store 安装时，
确认宿主在复制前拒绝已知凭据文件和包内私有状态，同时允许普通业务资源和空配置模板。

打包变更应遵循 [INSTALL.md](INSTALL.md)，在隔离 checkout 构建真实 wheel/sdist，
核查两者成员名和字节；合成 archive 测试不能代替真实发布构建。显式 Hatch 排除在
没有 VCS 元数据时也须有效。检查公开 env 示例只含占位符，并保留合法源码/资源；
不得用一概排除所有 JSON 或包内 `data/` 来掩盖泄露。Git 忽略规则不能清理已跟踪
文件或历史。疑似凭据泄露按 [SECURITY.md](SECURITY.md) 处理；发行方撤销/轮换与
本机删除或隔离是不同操作。

### AISOP / AIAP 贡献

修改 AISOP 蓝图（`.aisop.json`）或 AIAP 包（`*_aiap/`）需：

- 遵循 [AIAP 协议](https://github.com/AIXP-Labs/AIAP) 规范
- 保持 Mermaid 控制流显式且内部一致；不得把具有不确定性的模型输出描述为确定性执行
- 新包必须在 `AIAP.md` 中包含治理元数据

生成索引、协议镜像和 append-only 演化证据具有不同所有权。先更新权威源和生成器；
不得仅为满足风格检查而改写 `.evolution_snapshot/` 或 `.version_history/`。

### 文档变更

- 在仓库根目录运行 `python -m tools.check_docs`。
- 命令必须与 `.github/workflows/ci.yml`、`pyproject.toml` 和
  `frontend/package.json` 对齐。
- 同时更新受维护的中英文对照文件。
- 测试数量必须标注日期，并与支持版本政策或行为保证分开表述。
- 不得发布凭据、用户数据、本机绝对路径、运行时数据库、span、含隐私内容的截图或执行缓存。

权威源、镜像和生成记录边界见[文档地图](docs/README.md)。

### 双语要求

README、CONTRIBUTING 与 DEPENDENCIES 维护中英文对照版本；SECURITY 与文档地图在
同一文件中包含两种语言。共享事实发生变化时必须保持两个语言表面一致。Issue
可使用任一语言。

## 行为准则

参与本项目即表示您同意遵守 [Code of Conduct](CODE_OF_CONDUCT.md)。

## 贡献的许可

提交即同意您的贡献以 [Apache License 2.0](LICENSE) 授权（无论通过 issue 或未来的 PR）。
仅提交您有权共享的材料；Issue 不用于提交第三方私有数据、凭据或保密证据。

Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. www.soulbot.dev
