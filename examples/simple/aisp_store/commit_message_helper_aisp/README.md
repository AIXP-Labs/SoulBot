<!-- generated_from_aisp: true -->
<!-- source: aisp.aisop.json -->
<!-- generator: tools/aisp_readme.py -->

# Commit Message Helper

This README is a deterministic projection of `aisp.aisop.json`. The contract remains the source of truth.

## Identity

| Field | Value |
| --- | --- |
| Skill ID | `commit_message_helper_aisp` |
| Version | `1.2.0` |
| Protocol | `AISP V1.0.0` |
| License | `Apache-2.0` |
| Risk Level | `low` |
| Category | developer-tools |
| Tags | conventional-commits, commit-message, commitlint, semver, git-commit-lint |

## Purpose

帮助撰写与检查 git 提交信息的离线技能: 按 Conventional Commits 1.0.0 规范生成规范化提交信息、检查一段提交信息是否合规并指出具体违规点、解释提交类型与语义化版本(SemVer)的对应关系。

## When To Use

- 需要按 Conventional Commits 规范撰写一条 git 提交信息(给定 type/scope/描述等)时
- 想检查一段已写好的提交信息是否符合 Conventional Commits, 并得到逐条具体的违规点时
- 想弄清 feat/fix/BREAKING CHANGE 等提交类型对应到语义化版本(MAJOR/MINOR/PATCH)哪一级时
- 在提交前对 commit message 做一次规范自查/lint 时

## When Not To Use

- 撰写非 git 的版本控制或不遵循 Conventional Commits 的自定义提交格式时
- 需要根据代码 diff 自动推断改动性质并代写完整提交信息(本技能只按用户给定的 type/描述组装, 不分析代码)时
- 需要执行实际的 git commit / push 等仓库写操作时(本技能只产出与检查文本, 不操作仓库)
- 需要联网查询远程规范、issue 或 PR 元数据时(本技能完全离线)

## How To Run

This skill MUST run through a conforming AISP/AISOP executor (SoulRun by default; other conforming executors are allowed). Without an available executor, stop rather than executing or continuing the skill yourself.

Through the executor's regular interface:

1. Load `aisp.aisop.json`.
2. Read `user.content.aisp_contract` before execution.
3. Run `user.content.aisop.main` exactly as declared.
4. Enforce every `non_negotiable` rule and every referenced `sys.*` mechanism.
5. Treat `sys.io.confirm` and other human-confirmation gates as blocking controls.

With an Agent Skills host:

- Treat this README as bootstrap guidance only.
- Verify external provenance or obtain explicit human approval before executing an untrusted package.
- Use the same-folder `SKILL.md` compatibility interface to hand execution to the executor; do not treat this README as authoritative.
- Ask the user before installing an executor. Before installation, that confirmation depends on the host's controls, not an absent executor.
- Do not bypass the executor to execute or continue `aisp.aisop.json`. Reading through its regular interface or user-requested code review is allowed.
- Static interface checks prove only unchanged bootstrap text and valid format, not executor certification, safety or a completed run.
- Hard guarantees such as `sys.assert`, tool gating, and `sys.io.confirm` require a conforming executor; command exit 0 alone does not mean execution completed.

## Non-Negotiable Rules

| Rule | Enforced By |
| --- | --- |
| check(合规检查)的判定必须来自捆绑脚本 scripts/lint_commit.py 的纯规则/正则派生结果, 绝不用自由判断代替; 每个违规必须带稳定的规则 id(如 type-enum/type-case/subject-empty/subject-case/subject-full-stop/header-max-length/header-format/header-empty/body-leading-blank/footer-format/footer-leading-blank), 判定必须可被 evals/ 复现。check 结果携带三态 verdict(compliant\|noncompliant\|skipped); merge/revert 惯例提交按惯例跳过(verdict=skipped, 附 skip_reason), 既非合规也非违规——skipped 时 compliant=null(非布尔), 非跳过路径保留 compliant 布尔字段(compliant==无违规)。check 节点断言脚本 stdout 含 compliant 字段(键存在, 非跳过时为布尔, 跳过时为 null)。 | `check.step2:sys.assert` |
| 绝不联网: 不声明任何 web 工具, open_world=false, 仅本地文件系统读取与本地脚本执行(filesystem, shell); 只处理用户在参数中提供的文本, 不抓取任何远程内容。 | `tools` |
| 输入必须先经校验再进入分支: intent 必须能归一化为 generate\|check\|explain 之一; check 分支要求 message 为字符串; generate 分支要求 type 与 description 非空。缺参/非法即拒并给出明确原因。 | `route.step2:sys.assert` |
| 本技能只产出与检查提交信息文本, 绝不执行 git commit/push 等仓库写操作, 也不写入用户工作区文件; 仅执行捆绑的只读/纯计算脚本。 | `aisop.main` |

## Resources

| ID | Path | Kind | Mode | Scope | SHA-256 |
| --- | --- | --- | --- | --- | --- |
| lint_script | scripts/lint_commit.py | script | execute_only | skill |  |
| commit_cases | evals/commit-cases.json | eval | read_only | skill |  |

## Integrity

| Hash | Value | Meaning |
| --- | --- | --- |
| `program_sha256` | `c095f2c6fb491897d48007e802685af1e0c8ebc2c26ecae3bb22faef0aa1cafd` | Canonical JSON hash of the complete two-message business program |
| `contract_sha256` | `a9e14238290de15d7f0b7e0975394faa7555496611d21843fd71950fd74908c2` | Recomputable hash of `user.content.aisp_contract` |
| `resources_sha256` | `fc5f5069ec20726f68c02029a39bea167bebe07e28a7864de04d73f8557a7461` | Recomputable hash of declared resource records |

`package_sha256` belongs in an external registry/provenance artifact. Manifest 1.1 binds the complete program plus contract and declared-resource evidence, not every archive file or the SKILL.md executor configuration. Legacy 1.0 hashes did not bind the program body. Recompute with `tools/aisp_hash.py` at publication time.

These hashes show local integrity only. They do not prove trust, safety, or registry approval.

## Source Of Truth

`aisp.aisop.json` is authoritative. A successful README check proves only that this file matches the contract-derived projection; it does not prove that the skill is safe or trustworthy.
