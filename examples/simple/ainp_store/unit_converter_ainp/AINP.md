---
protocol: AINP v1.0.0
authority: ainp.dev
axiom_0: Human_Sovereignty_and_Wellbeing
name: unit_converter
version: 1.1.0
summary: An offline, deterministic Python command-line unit converter for length, weight and temperature. Length and weight use exact 1959-definition ratio tables; temperature uses affine (offset) formulas. Ships tool source, a README usage guide, and a standard-library unittest suite covering both the conversion layer and the CLI main(argv) exit-code layer.
status: draft
plan_dir: ainp
content_dir: unit_converter
plan: ainp/unit_converter.generation.json
report: ainp/unit_converter.generationreport.json
feedback: ainp/unit_converter_feedback.generationfeedback.json
---

# unit_converter

## Project Declaration

`unit_converter` is an offline, deterministic Python command-line unit
converter. It converts values across three physical-quantity categories -
length, weight/mass, and temperature. Length and weight are exact ratio
conversions anchored to the metre and kilogram (1959 international
definitions: `1 in = 25.4 mm`, `1 lb = 0.45359237 kg`); temperature uses
affine (offset) formulas, not naive ratio scaling.

- **artifact_type:** code
- **status:** draft
- **risk_level:** low (offline, deterministic, standard-library-only
  arithmetic; no personal data, no network, no automated decision-making)

## Generation Plan

The machine-readable plan is `ainp/unit_converter.generation.json`.

**Goal:** produce a low-risk, plain-text AINP project package - a Python 3
command-line unit converter supporting length, weight and temperature, with
tool source code, a README usage guide, and basic automated tests.

**Content architecture** (root `unit_converter/`):

- `unit_converter.py` (F1) - the argparse CLI, ratio tables and affine
  temperature formulas, with cross-category / unknown-unit rejection.
- `README.md` (F2) - usage guide with real command-line examples.
- `test_unit_converter.py` (F3) - standard-library `unittest` suite.

The plan was authored up front and required no in-run content-architecture
revisions: real authoring confirmed the three-file design (source + docs +
tests) matched the brief exactly, so `content_architecture_revisions[]` is
empty.

## Content Artifacts

The real files actually written under `unit_converter/` (from the generation
report `artifacts[]`, with their SHA-256 for spot-checking):

| file | sha256 |
| --- | --- |
| `unit_converter/unit_converter.py` | `3f1afd48460d66890bc08408f6b20303b216694d0403d820a1e815dd319d0286` |
| `unit_converter/README.md` | `736ca33aba720ce981d4464f90ec1221a5eb0110ce516bc22c7f09f5268f35d4` |
| `unit_converter/test_unit_converter.py` | `db4687d2b42f968b99882b8ea3c2299fef219802fb0cb19596936c1d95d606d8` |

## Feedback Loop

The agent-source self-review is
`ainp/unit_converter_feedback.generationfeedback.json`.

Current verdict: **accept** - `overall.conformant=true` (3/3 fail-severity
acceptance criteria passed; the disclosure gate is satisfied by recorded
disclosure evidence) and no open blocking issues. In this v1.1.0 evolution the
feedback records that the v1.0.0 CLI-layer test gap is now RESOLVED: the
`main(argv)` entry point's three process exit codes (`0`/`1`/`2`) are covered
by the appended `MainCliExitCodeTests` class, and the ModifyStep quality-fix
pass further broadened that coverage (the `-p`/`--precision` exit-0 variant and
the non-numeric-value exit-2 sub-path) and hardened the existing CLI tests
(empty-stderr on success, empty-stdout on refusal, symmetric f-string
diagnostics), bringing the suite to 31 tests (25 conversion + 6 CLI) without
changing `unit_converter.py`'s conversion logic or the original 25 tests
(append-only). One non-blocking `suggested_changes[]` note records a possible
future category expansion, which remains out of scope.

## How To Validate

Run from the folder containing this `AINP.md`. In the SoulBot checkout,
the validator is in the separate AINP Creator package.

```bash
python -B "../../aiap_store/soulbot_ainp_creator_evolution_aiap/tool_dirs/ainp_project_check.py" --json .
```

If you moved the package, replace the entire quoted path with the path to
`ainp_project_check.py` in a compatible AINP v1.0.0 Creator. Keep the final
`.` as the project root. The check covers package structure and local
evidence. It does not run the converter or its tests.

## Honesty Boundary

This package's local AINP suite checks structure and declarations only. A
passing check is NOT a claim that the content is "legally-safe",
"rights-verified", or "content-trusted": `ainp_validate.py` validates plan
structure and declarations, never absolute safety; `ainp_report_check.py`
treats a report as an evidence container, not absolute truth; SHA-256 hashes
prove recomputable integrity only, not trust. AINP.md itself is not a trust
proof - release-evidence gating is delegated to `ainp_release_check.py`.
