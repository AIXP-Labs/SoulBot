# Soul_Agent AISP Skills

This is the AISP package root used by the `Soul_Agent` example. Each executable
skill lives in `<id>_aisp/aisp.aisop.json`; `aisp_list.py` generates the
discovery cache `aisp_list.json` from those directories.

## Skills available from the public Store

These are two examples. Check the current Store catalog for the full selection.
A Store listing does not mean the skill is installed for this Agent.

| Skill | Risk | Purpose |
|---|:---:|---|
| [AISP Creator](../../aisp_store/aisp_creator_evolution_aisp/README.md) | medium | Create, convert, evolve, validate, and review native AISP packages with bundled schemas, reference tools, tests, and runtime evidence |
| [I Ching](../../aisp_store/yijing_aisp/README.md) | low | Cast and interpret an I Ching hexagram, with scope and professional-advice limitations described in its README |

`_shared/` is reserved for resources explicitly declared with
`scope: "shared"`. It is not a skill and is ignored by discovery.

## What the index verifies

The scanner skips directories without `aisp.aisop.json`. If an entry contains
invalid JSON, duplicate keys, or non-finite numbers, the scan fails and the
existing index stays intact. A current index confirms discovery only.
Check each declared resource separately.

The AISP Creator validator checks
the skill contract separately. Its M7 check requires a `SKILL.md` file next
to `aisp.aisop.json`. A successful index check does not validate that file
or authorize any tool.

## Discover and refresh

Run from `examples/simple/Soul_Agent/aisp`:

```bash
# Scan skill directories and print the discovered skills
python -B aisp_list.py

# Rebuild a missing or stale aisp_list.json after reviewing the directories
python -B aisp_list.py --json

# Check the existing index without writing
python -B aisp_list.py --check
```

Skill directories are authoritative. Regenerate `aisp_list.json` rather than
editing the cache by hand.

## Validate the creator skill

The public Creator package carries its validators and synthetic evidence. Run
these commands from `examples/simple/aisp_store`:

```bash
python -B aisp_creator_evolution_aisp/aisp_reference_tools/aisp_validate.py \
  --strict-tools \
  --runtime-trace aisp_creator_evolution_aisp/evals/runtime-traces/hard-pass.json \
  aisp_creator_evolution_aisp

python -B aisp_creator_evolution_aisp/aisp_reference_tools/aisp_check_runtime_trace.py \
  aisp_creator_evolution_aisp \
  aisp_creator_evolution_aisp/evals/runtime-traces/hard-pass.json
```

The bundled `evals/runtime-traces/hard-pass.json` is a synthetic fixture for
positive checker tests; passing these commands does not prove enforcement by
the currently running SoulBot Host or provider CLI.

Static conformance and a stored trace are complementary: static checks validate
the declared contract, while runtime evidence records what one execution host
actually enforced. Neither is an operating-system sandbox. Review scripts,
resources, permissions, network access, and human-approval gates before using a
skill from an untrusted source.

## Add or install another skill

Copy the complete `<id>_aisp/` directory. Confirm that `system.content.id`
matches the directory name, including the `_aisp` suffix. Review every declared
resource and `enforced_by` binding, then regenerate and inspect the discovery cache.

---

Align Axiom 0: Human Sovereignty and Wellbeing. AISP - AI Skill Protocol V1.0.0. www.aisp.dev
