# Soul_Agent AISP Skills

This is the AISP package root used by the `Soul_Agent` example. Each executable
skill lives in `<id>_aisp/aisp.aisop.json`; `aisp_list.py` generates the
discovery cache `aisp_list.json` from those directories.

## Skills available from the public Store

| Skill | Risk | Purpose |
|---|:---:|---|
| [AISP Creator](../../aisp_store/aisp_creator_evolution_aisp/README.md) | medium | Create, convert, evolve, validate, and review native AISP packages with bundled schemas, reference tools, tests, and runtime evidence |
| [I Ching](../../aisp_store/yijing_aisp/README.md) | low | Cast and interpret an I Ching hexagram, with scope and professional-advice limitations described in its README |

`_shared/` is reserved for resources explicitly declared with
`scope: "shared"`. It is not a skill and is ignored by discovery.

## Discover and refresh

Run from `examples/simple/Soul_Agent/aisp`:

```bash
# Scan skill directories and print the discovered skills
python -B aisp_list.py

# Check whether aisp_list.json matches the skill directories
python -B aisp_list.py --check

# Rebuild aisp_list.json from the skill directories
python -B aisp_list.py --json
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

Copy the complete `<id>_aisp/` directory, not only its entry JSON. Confirm the
directory name matches the contract `id`, review every declared resource and
`enforced_by` binding, then regenerate and inspect the discovery cache.

---

Align Axiom 0: Human Sovereignty and Wellbeing. AISP - AI Skill Protocol V1.0.0. www.aisp.dev
