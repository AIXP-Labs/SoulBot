---
protocol: AINP v1.0.0
authority: ainp.dev
axiom_0: Human_Sovereignty_and_Wellbeing
name: flashcards
version: 1.1.0
summary: 基于间隔重复（spaced repetition）的离线命令行记忆卡片工具（Python 3，仅标准库）。支持创建卡组与卡片（正面问题/背面答案）、按 SM-2 类算法安排复习（记忆质量 0-5 评分自动调整下次复习间隔）、复习到期卡片、按 id 删除卡片、查看学习统计（今日到期数/连续学习天数/掌握度分布），数据保存在本地 JSON 文件（存盘 schema_version 2，含 append-only 复习日志 review_log）。五模块分层架构（card_model/scheduler/storage/statistics/cli 各自独立），崩溃安全原子写（无 .bak 侧文件/无 .bak 回退），每卡组持久化单调 next_card_id（删除不复用 id），连续学习天数以追加式 review_log 无损推导，覆盖各模块的 unittest 测试（尤其调度算法边界与 review_log/streak 回归）与中文 README，完全离线不联网。
status: draft
plan_dir: ainp
content_dir: flashcards
plan: ainp/flashcards.generation.json
report: ainp/flashcards.generationreport.json
feedback: ainp/flashcards_feedback.generationfeedback.json
---

# flashcards

## Project Declaration

`flashcards` 是一个基于**间隔重复（spaced repetition）**的离线命令行记忆卡片
工具，用 Python 3 标准库实现，**完全离线、不联网**。它支持创建卡组与卡片（正面
问题 / 背面答案），按 **SM-2 类间隔重复算法**安排复习——每次复习后按记忆质量
（0–5 分）自动调整下次复习间隔，复习到期卡片，按 id 删除卡片，并能查看学习统计
（今日到期数 / 连续学习天数 / 掌握度分布）。数据保存在本地 JSON 文件中。代码按
卡片模型 / 调度算法 / 存储 / 统计 / CLI 五个独立模块分层组织。

- **artifact_type:** code
- **status:** draft（草稿：AI 生成、尚未经人工审阅）
- **risk_level:** low（离线、确定性、仅标准库；学习数据只留本地磁盘、不外传、
  无网络、无自动决策）

## Generation Plan

机器可读的计划是 `ainp/flashcards.generation.json`。

**目标（brief.goal）：** 生成一个低风险、纯文本的 AINP 项目包——一个基于 SM-2 类
间隔重复算法的 Python 3 命令行记忆卡片工具，支持创建卡组与卡片、按记忆质量 0-5 评分
调整下次复习间隔、复习到期卡片、查看学习统计（今日到期数 / 连续学习天数 / 掌握度
分布）、本地 JSON 文件持久化；代码按卡片模型 / 调度算法 / 存储 / 统计 / CLI 五个
独立模块分层组织，提供覆盖各模块的自动化测试（尤其调度算法的边界情形）和中文
README，完全离线不联网。

**内容架构**（根目录 `flashcards/`）：

- `flashcards/card_model.py`（F1）—— 纯领域模型层：`Card`（正面/背面 + SM-2 状态
  ease/interval_days/repetitions/due）与 `Deck`（卡片集合 + 持久化单调 next_card_id）
  不可变值对象、质量 0..5 校验、ISO 日期校验、ease 下限 1.3。无任何 I/O。
- `flashcards/scheduler.py`（F2）—— **SM-2 间隔重复算法核心**：`next_ease`（EF 公式
  + 下限 1.3）、`next_interval`（q<3→1 天；n=1→1、n=2→6、n>2→ceil(prev*EF')）、
  `review_card`（q<3 重置 n=0/间隔 1 但保留 EF）、`due_cards`。只依赖 card_model。
- `flashcards/storage.py`（F3）—— 存储层：本地单一 JSON 持久化（schema_version 2）
  + 崩溃安全原子写（同目录临时文件 + fsync + os.replace；无 .bak 侧文件/无 .bak 回退）；
  每卡组持久化单调 next_card_id（删除不复用 id、旧账本向后兼容）；append-only
  `review_log`（append_review/review_log）。只依赖 card_model。
- `flashcards/statistics.py`（F4）—— 统计层（纯函数）：今日到期数、连续学习天数
  （含宽限；优先以 append-only review_log 无损推导，旧账本回退 last_reviewed 快照）、
  掌握度四档分布（new/learning/young/mature）。只依赖 card_model。
- `flashcards/cli.py`（F5）—— 命令行层：argparse 子命令 new-deck/decks/add/delete/
  review/grade/stats，`main(argv)` 返回退出码 0/1/2；`--today`/`--data-file` 全局
  参数（另含 `__init__.py`（F11）/ `__main__.py`（F12））。
- `tests/test_card_model.py`（F6）、`tests/test_scheduler.py`（F7，**SM-2 边界承重**）、
  `tests/test_storage.py`（F8，tempfile 隔离磁盘 + delete-no-reuse 回归）、
  `tests/test_statistics.py`（F9）、`tests/test_cli.py`（F10，进程内覆盖退出码
  0/1/2）—— 每个源模块对应一个 unittest 测试模块。
- `README.md`（F13）—— 中文使用指南。

**撰写过程中的诚实修正（记录，非设计推翻）：** 真实运行测试时发现
`test_cli.test_no_subcommand` 原先对 `io.StringIO` 对象本身（而非其 `.getvalue()`
字符串）做 `assertIn` 断言——这是**测试自身的 bug**，CLI 代码已正确返回退出码 2 并
向 stderr 写 `error: 缺少子命令`；已把断言订正为 `err.getvalue()`。此为对测试断言的
修正，未新增 / 删除任何 `content_architecture` 设计点。除此之外内容与计划逐点匹配。

**v1.1.0 演进（MINOR）：** 修复连续学习天数（study_streak）的有损计数缺陷——旧口径
以每卡 `last_reviewed` 单值快照推导学习日期集合，复习会覆盖旧日期，少卡/每日全量复习
时系统性低估连胜（单卡连续三天曾恒为 1）。改为在存储层引入 append-only 复习日志
`review_log`（存盘 schema_version 1→2），`study_streak` 改以日志推导（旧账本无日志时
回退旧口径，向后兼容零数据丢失），四条计数不变式逐字节保留、仅切换日期来源；补齐
review_log 追加持久化、单卡连续复习 streak 回归、跨卡组去重/跨月边界/重复日志幂等、
v1 旧账本非复习写静默升级 v2 零数据丢失等回归测试（79→93 用例）。同时就 v1.0.0 曾提及
但未实现的 `.bak` 回退项作诚实结算：**不**实现 `.bak`，在计划与文档中显式声明持久化仅为
崩溃安全原子写、无 `.bak` 侧文件/无 `.bak` 恢复能力（B1=B，人裁；实现 `.bak` 的 B1=A 已被拒）。

## Content Artifacts

在 `flashcards/` 下真实写入的文件（来自生成报告 `artifacts[]`，附 SHA-256 以便
抽查）：

| file | sha256 |
| --- | --- |
| `flashcards/flashcards/card_model.py` | `93a3f82c9f4fccfbc410157ac8563dd22dbbcedaf5505f8a8b80dd18b5b8349b` |
| `flashcards/flashcards/scheduler.py` | `9ff570f988cff3415a89683f54f5d2c53e654add24825558b9f4bcf16dd1d2a6` |
| `flashcards/flashcards/storage.py` | `4486b47b53beea98385f8ce6170fcbeaaecc74faa0c0da4fd37af7aed0faa275` |
| `flashcards/flashcards/statistics.py` | `a838cd38b632d4e4d2601a29f25222168bf67e7bc78e441c80c85b3f9a3360a3` |
| `flashcards/flashcards/cli.py` | `1f33ed906ad9fb17f5d3b214e32d1d7ec155960717328a1d8e539545e5ab04c5` |
| `flashcards/tests/test_card_model.py` | `5661ca21e5682f507503a0737a95f6405cf2f31cafaf4da35d14154041ada3d3` |
| `flashcards/tests/test_scheduler.py` | `f5313925c14bd9fc83505c491c758560de0312a8550b06d9b5c8c3d4f8dc8deb` |
| `flashcards/tests/test_storage.py` | `a3f309addecb8408bd93c7d90150be42fea674a7ce2c1471919d4ca12dfd2486` |
| `flashcards/tests/test_statistics.py` | `27688a0911ccd11103ed19a0e278eb80c9019c62898c9734dcdc245e5a497d89` |
| `flashcards/tests/test_cli.py` | `2cbcb65674ee96838beb14bb1290134bb594d369bb156fc7cfb2663197422b1c` |
| `flashcards/flashcards/__init__.py` | `3ed3353719f31f87ba5f2a79ef89ba6b32106e2c027244bbc6b2c8aa26e26b7c` |
| `flashcards/flashcards/__main__.py` | `ad6e5149d4a33e96c7df5a8fa69c292d9b8412da55f8d57f3dbecef60b2a2e30` |
| `flashcards/README.md` | `d87b30c7ff0ac8a9882b3c8f5679e1731abf2c465f0823153eb500ce35562dcf` |

## Feedback Loop

代理自评（agent-source self-review）是
`ainp/flashcards_feedback.generationfeedback.json`。

当前结论：**accept**——`overall.conformant=true`（3/3 个 fail 级验收标准
AC1/AC2/AC3 通过，并有一次绿灯的 93 个 unittest 运行与一次真实的
`python -m flashcards` 端到端复跑为证；披露门由已记录的披露证据满足），无阻塞性
未决问题。反馈中把未来可选演进（卡片 edit 子命令、review 非交互
`--answer`、CSV/Anki 导入导出）登记为非阻塞待办，均不在本次 v1.1.0 范围内
（v1.0.0 曾登记的「复习历史日志」已在本次 v1.1.0 以 append-only review_log 落地）。

## How To Validate

先进入含本文件的包根目录。若保留了 SoulBot 仓库的原始目录结构，
可直接调用 AINP Creator 包中的校验脚本。

```bash
python -B "../../aiap_store/soulbot_ainp_creator_evolution_aiap/tool_dirs/ainp_project_check.py" --json .
```

若已单独复制本包，请把引号内的完整路径替换为兼容 AINP v1.0.0 的
Creator 中 `ainp_project_check.py` 的实际路径。保留末尾的 `.`，它指向当前包。
校验范围包括包结构和本地证据的一致性，不运行项目程序或测试。

## Honesty Boundary

本包的本地 AINP 套件只检查结构与声明。通过检查并不代表内容「legally-safe」、
「rights-verified」或「content-trusted」：`ainp_validate.py` 只校验计划结构与声明，
从不断言绝对安全；`ainp_report_check.py` 把报告视为证据容器而非绝对真理，只证明
报告结构与「计划↔报告」一致性；SHA-256 哈希只证明可重算的完整性，不证明可信。
AINP.md 本身不是信任凭证——发布证据的门禁委托给 `ainp_release_check.py`。此外，本
流水线只验证结构 / 内容存在性 / 哈希完整性 / 测试真实通过，**不**穷尽验证 SM-2
调度对所有输入的数值正确性；status 保持 `draft`，投入非内部草稿用途前需人工审阅。
