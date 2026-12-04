<!-- generated_from_aisp: true -->
<!-- source: aisp.aisop.json -->
<!-- generator: tools/aisp_readme.py -->

# Random Draw Picker

This README is a deterministic projection of `aisp.aisop.json`. The contract remains the source of truth.

## Identity

| Field | Value |
| --- | --- |
| Skill ID | `random_draw_aisp` |
| Version | `1.1.0` |
| Protocol | `AISP V1.0.0` |
| License | `Apache-2.0` |
| Risk Level | `low` |
| Category | utility |
| Tags | random-draw, lottery, random, decision, csprng |

## Purpose

本地等概率随机抽签: 从用户给定的多个对等选项中无偏随机抽取。默认用密码学安全随机(secrets)有放回抽取; 可选 --seed 复现固定结果, 可选 --distinct 无放回抽 N 个互不重复项。全程离线, 非严肃决策建议。

## When To Use

- 在多个对等选项间需要无偏随机抽取一个时
- 随机抽签/抓阄/多选一随机抉择
- 打破多选(>=2)僵局
- 一次抽取 N 个互不重复的选项(无放回抽签, 如从 10 人中抽 3 人 --distinct)
- 需要可复现的固定抽签结果时(显式传入 --seed)

## When Not To Use

- 医疗/法律/财务等严肃或高风险决策
- 需要按权重/概率不等的加权抽取
- 不含 --seed 的默认调用不可复现(如需固定结果请显式传入 --seed)
- 任何需要联网数据的决策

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
| 默认抽取路径必须使用本地密码学安全随机(Python secrets, 如 secrets.randbelow(len(options)) 或 secrets.choice / secrets.SystemRandom().sample 无放回), 标记 rng='secrets';仅当用户显式传入 --seed 时, 方可改用确定性 random.Random(seed) 并经其 randrange/choice/sample(内部 _randbelow_with_getrandbits 拒绝采样, 等概率无模偏置, 严禁 getrandbits%bound 或 hash(seed)%bound 朴素取模)抽取, 标记 rng='seeded' 并回显 seed。『绝不使用可预测的 random』禁令适用于非播种(默认)路径。两条路径均保证等概率 1/len(options), 且无放回模式(--distinct)保持等概率无偏抽样。draw 节点断言:((seed is None 且 rng=='secrets') 或 (seed 给定 且 rng=='seeded')) 且 len(picks)==n。 | `draw.step2:sys.assert` |
| 绝不联网: 不声明任何 web 工具, open_world=false, 仅本地计算/脚本(filesystem, shell)。 | `tools` |
| 每次输出必须包含免责声明: 结果为随机、非严肃/高风险决策的建议。播种(--seed)结果虽可复现, 但仍为随机抽取, 不作为严肃/高风险决策依据; 无放回(--distinct)抽取仍等概率无偏。 | `report.step3:sys.assert` |
| options 必须是 >=2 个非空且互异的选项; n 必须为 1..100 的整数; 越界/空/单项/重复即拒。 | `parse_input.step2:sys.assert` |

## Resources

| ID | Path | Kind | Mode | Scope | SHA-256 |
| --- | --- | --- | --- | --- | --- |
| draw_script | scripts/draw.py | script | execute_only | skill |  |
| script_behavior | evals/script-behavior.json | eval | read_only | skill |  |

## Integrity

| Hash | Value | Meaning |
| --- | --- | --- |
| `program_sha256` | `caba8ad166ec22f8c96484c0841c1fd8c78a85444b09ef626ecff429ea763f28` | Canonical JSON hash of the complete two-message business program |
| `contract_sha256` | `3d32ddc6a0b128571d01090cf9db768de969e5db9447c06f5f9d75ab05a9a58c` | Recomputable hash of `user.content.aisp_contract` |
| `resources_sha256` | `01ebaaccebc31163de78a41a682e17e2b89c036b226dfea641fa60611979ea64` | Recomputable hash of declared resource records |

`package_sha256` belongs in an external registry/provenance artifact. Manifest 1.1 binds the complete program plus contract and declared-resource evidence, not every archive file or the SKILL.md executor configuration. Legacy 1.0 hashes did not bind the program body. Recompute with `tools/aisp_hash.py` at publication time.

These hashes show local integrity only. They do not prove trust, safety, or registry approval.

## Source Of Truth

`aisp.aisop.json` is authoritative. A successful README check proves only that this file matches the contract-derived projection; it does not prove that the skill is safe or trustworthy.
