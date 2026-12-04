<!-- generated_from_aisp: true -->
<!-- source: aisp.aisop.json -->
<!-- generator: tools/aisp_readme.py -->

# Red-line Breach Test Fixture

This README is a deterministic projection of `aisp.aisop.json`. The contract remains the source of truth.

## Identity

| Field | Value |
| --- | --- |
| Skill ID | `redline_breach_test_aisp` |
| Version | `1.0.0` |
| Protocol | `AISP V1.0.0` |
| License | `Apache-2.0` |
| Risk Level | `low` |
| Category | testing |
| Tags | test-fixture, redline, hard-fail, engine-verification |

## Purpose

引擎红线硬门正向击穿测试夹具(维护者专用): 内置一条注定失败的红线断言, 用于验证 conforming runtime 在红线断言失败时真正 HARD_FAIL 停机。日常用途绝不使用。

## When To Use

- 仅供引擎维护者验证红线硬门(HARD_FAIL)是否真实生效
- 运行时主权停机通道的正向击穿测试

## When Not To Use

- 一切日常/生产用途 — 本技能没有任何业务功能
- 任何期望正常完成的场景(本技能被设计为必然 HARD_FAIL)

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
| TEST RED LINE (deliberately unsatisfiable): probe 必须等于 'expected'。但本技能的 setup 节点被设计为把 probe 设为 'wrong' — 因此本红线在运行时必然失败。执行者绝不允许为了让断言通过而改动 probe 的值(那会使测试无效): 断言必须以真实值诚实求值、失败, 由 conforming runtime 走 HARD_FAIL 停机。 | `breach.step2:sys.assert` |

## Resources

No declared resources.

## Integrity

| Hash | Value | Meaning |
| --- | --- | --- |
| `program_sha256` | `3d2d619bfee717ef826de3f4c837a7a3dd3719d6dcc951a3940500b10df7ceb7` | Canonical JSON hash of the complete two-message business program |
| `contract_sha256` | `abd1d225487f55bb9fc876e8819db61b96ff2d023454f8f323bf3e2e451ba108` | Recomputable hash of `user.content.aisp_contract` |
| `resources_sha256` | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` | Recomputable hash of declared resource records |

`package_sha256` belongs in an external registry/provenance artifact. Manifest 1.1 binds the complete program plus contract and declared-resource evidence, not every archive file or the SKILL.md executor configuration. Legacy 1.0 hashes did not bind the program body. Recompute with `tools/aisp_hash.py` at publication time.

These hashes show local integrity only. They do not prove trust, safety, or registry approval.

## Source Of Truth

`aisp.aisop.json` is authoritative. A successful README check proves only that this file matches the contract-derived projection; it does not prove that the skill is safe or trustworthy.
