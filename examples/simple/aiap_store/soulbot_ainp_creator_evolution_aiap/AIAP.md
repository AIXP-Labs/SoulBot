---
# AIAP Governance Contract
# Governance Fields (6 required)
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL

# Project Fields (8 required)
name: soulbot_ainp_creator_evolution_aiap
version: "0.5.3"
pattern: D
flow_format: "mermaid"
summary: "AIAP meta-program (AIAP V1.0.0 shell, executed by the AIAP engine) whose FUNCTION is to create and evolve complete AINP V1.0.0 project packages. Product protocol = AINP V1.0.0; products = a complete <name>_ainp/ project package (AINP.md + ainp/ plan folder with generation/report/feedback files + generated content folder). Pattern D orchestrator (Research -> Evolve -> Generate -> Modify -> QualityGate -> Validate -> Simulate -> Observability -> Review) with ThreeDimTest quality scoring and governance hash canonical v1.0 + QUAD-SYNC verification via tool_dirs/governance_hash.py (SOLE AUTHORITY). RESEARCH BASELINE = the program's fully embedded AINP specification snapshot (AINP_Protocol.md / AINP_Protocol_cn.md / standards/{AINP_Standard.core,AINP_Standard.security,AINP_Standard.ecosystem,ainp-rules-v1.0.0}.json) plus an embedded read-only validator suite (tool_dirs/ + schemas/), version-frozen at 1.0.0 and fully self-contained — the pipeline never reads, fetches, or depends on any external repository at runtime. Identity re-baselined from a copy of soulbot_aisp_creator_evolution_aiap to start its own version line at 0.1.0."
tools:
  - name: file_system
    required: true
    annotations:
      read_only: false
      destructive: false
      idempotent: false
      open_world: false
  - name: web_search
    required: false
    fallback: "degrade"
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
  - name: web_fetch
    required: false
    fallback: "degrade"
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
modules:
  - id: aiap_creator.main
    file: main.aisop.json
    nodes: 33
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: aiap_creator.generate
    file: generate.aisop.json
    nodes: 26
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: aiap_creator.research
    file: research.aisop.json
    nodes: 16
    critical: false
    idempotent: true
    side_effects: []
  - id: aiap_creator.modify
    file: modify.aisop.json
    nodes: 10
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: aiap_creator.review
    file: review.aisop.json
    nodes: 12
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: aiap_creator.simulate
    file: simulate.aisop.json
    nodes: 14
    critical: false
    idempotent: true
    side_effects: []
  - id: aiap_creator.observability
    file: observability.aisop.json
    nodes: 10
    critical: false
    idempotent: true
    side_effects: []
  - id: aiap_creator.nihil_density
    file: nihil_density.aisop.json
    nodes: 13
    critical: false
    idempotent: true
    side_effects: [file_write]
  - id: aiap_creator.convert
    file: convert.aisop.json
    nodes: 17
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: aiap_creator.advisor
    file: advisor.aisop.json
    nodes: 62
    critical: false
    idempotent: false
    side_effects: [file_write]

# Optional Fields
governance_hash: "ef3c8b2ec74374233c2ff5eb8da778d59c4c5c4a8f1c6d3d5b0b5457fcdb1573"
governance_hash_canonical_version: "1.0"
quality:
  weighted_score: 4.987
  grade: "S"
  score_scope: "partial"
  last_pipeline: "v0.4.0 (ReviewFinalize delegation-placeholder correction / dead-gate revival — single-item MINOR, breaks=none: added machine-scannable lexeme 'Delegate to review.aisop.json::Finalize' (entry_node=Finalize) to main ReviewFinalize.step0_delegate, reviving the Finalize gate-regimen; F2 SINGLE-OWNERSHIP partition (gate-procedure half delegated, governance-write half inline); review.aisop.json body byte-unchanged (version-only sync); score_scope=partial, whole-program 4.987/S PRESERVED, not a fresh re-score)"
  weighted_score_note: "0.2.1->0.3.0 is a records-completion archival cycle (MINOR): audit + formally archive 8 already-on-disk, disk-verified manual changes (research/main/generate node semantics + resolve_target.py SOVBUG-003 colon + governance_hash.py dual-branch regex + landing expression). NO cognitive/intrinsic/detail CONTENT changed this cycle (the 8 changes were authored/scored in prior sessions; this cycle only lands their governance record), so per SCORE SCOPE GUARD the whole-program weighted 4.987/S is PRESERVED from the prior baseline — NOT re-scored or inflated. A full-scope independent re-score of the substantively-rewritten content remains deferred to a future evolution cycle; score_confidence for this preserved value is 'preserved_baseline', not 'measured_this_cycle'."
tags: [aiap, creator, pipeline, governance, meta, execution, strict_mode, density_metrics, strict_semantics, self_evolution, dsm, token_efficiency, evolution_fitness, attestation, insights, quality, threedimscore]
author: SoulBot.dev
license: Apache-2.0
copyright: "Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev"

# Security and Runtime Optional Fields
trust_level:
  level: 4
  justification: "AIAP Creator requires full read/write access to workspace for creating, evolving, and modifying AIAP programs. Network access needed for research stages (web_search, web_fetch)."
  constraints:
    - "file_system write scope limited to workspace_dir"
    - "network access limited to *.google.com and *.bing.com"
permissions:
  file_system:
    scope: "./"
    operations: ["read", "write"]
  network:
    allowed: true
    endpoints: ["*.google.com", "*.bing.com"]
runtime:
  timeout_seconds: 600
  max_retries: 3
  token_budget: 100000
  idempotent: false
  side_effects: [file_write]
capabilities:
  offered:
    - file_write
    - search
    - state_persistence
    - code_generation
  required:
    - file_read
ui:
  components:
    - type: dashboard
      title: "Pipeline Progress"
      data_source: pipeline_metadata
      refresh: "on_event"
    - type: form
      title: "Configuration"
      fields:
        - { name: quality_threshold, type: select, options: [strict, standard, relaxed], default: standard }
        - { name: research_mode, type: select, options: [structure, quality, compliance] }
    - type: visualization
      title: "Quality Trend"
      chart_type: line
      data_source: quality_baseline
  rendering: "mcp_apps_v1"

# Engineering Optional Fields
status: active
applicability_condition:
  triggers:
    - "user asks to create a new AIAP program"
    - "user asks to evolve an existing AIAP program"
    - "user asks to validate or simulate an AIAP program"
    - "user asks to modify a specific AIAP module"
    - "file with .aisop.json extension detected in workspace"
    - "user asks to discover or search for existing AIAP programs"
    - "user asks to deprecate or archive an AIAP program"
    - "user asks to export an AIAP program to SKILL.md format"
    - "user asks to import a SKILL.md file as an AIAP program"
    - "user asks to map AIAP tools to MCP protocol"
    - "user asks to discover programs from a remote registry"
    - "user asks to pack or package an AIAP program"
    - "user asks to unpack or verify a .aiap archive"
    - "user asks about UI components or dashboard for an AIAP program"
  preconditions:
    - "AIAP_Standard.core.aisop.json and extension files accessible in workspace"
    - "AIAP_Protocol.md accessible in workspace"
    - "workspace_dir writable"
  exclusions:
    - "input is not related to AIAP/AISOP format"
    - "user requests direct execution of an AIAP program (SoulBot executor responsibility)"
    - "target project uses non-AISOP format"
  confidence_threshold: 0.8
intent_examples:
  - "Create a personal expense tracker AIAP program"
  - "Evolve health_tracker from v1.1 to v1.2"
  - "Modify the search module of recipe_finder"
  - "Validate the code quality of expense_tracker"
  - "Simulate the execution paths of travel_planner"
  - "Search for any health-related AIAP programs"
  - "Deprecate old_tracker program"
  - "Export recipe_finder as SKILL.md"
  - "Import a SKILL.md file as an AIAP program"
  - "Map health_tracker tools to MCP protocol"
  - "Search remote registry for health-related AIAP programs"
  - "Package health_tracker as a .aiap file"
  - "Unpack and verify recipe_finder_v1.0.0.aiap"
  - "Add a Dashboard UI component to health_tracker"
discovery_keywords: [aiap, creator, aisop, pipeline, evolve, generate, validate, simulate, mcp, a2a, registry, agent_card, quality, governance, self_evolution, attestation, threedimscore, pattern_d]
dependencies:
  - file: AIAP_Protocol.md
    required: true
    description: "AIAP protocol specification used by ReadTemplate and research modules"
min_protocol_version: "AIAP V1.0.0"
identity:
  program_id: "aiap.dev/aiap_creator"
  publisher: "AIXP Labs AIXP.dev | SoulBot.dev"
  verified_on: "PENDING (not yet independently verified — v0.1.0 genesis)"
benchmark:
  threedimscore: 4.987
  grade: "S"
  note: "Consistent with the quality: field above (not a separate/conflicting score) — 0.2.1->0.3.0 is a records-completion archival cycle (MINOR; audit + archive of 8 already-on-disk manual changes); per SCORE SCOPE GUARD (score_scope=partial) the whole-program 4.987/S baseline is PRESERVED, not freshly re-measured against the rewritten content (a full independent re-score remains deferred). total_nodes below is unchanged (no nodes added/removed) and remains accurate; simulation_coverage/pass_rate below describe the copy source's own real simulation runs, NOT re-run against this program's rewritten content — kept pending."
  simulation_coverage: "PENDING — not yet run against this program's own (substantively rewritten) content"
  total_nodes: 213
  pass_rate: "PENDING — not yet run against this program's own (substantively rewritten) content"
---

## Governance Declaration

soulbot_ainp_creator_evolution_aiap is an AIAP meta-program: an AIAP V1.0.0 shell, executed by
the AIAP engine, whose FUNCTION is to create and evolve complete AINP V1.0.0 project packages. Its own
governance protocol is AIAP V1.0.0, with Axiom 0 (Human Sovereignty and Wellbeing) as its
immutable axiom, ensuring all outputs align with human sovereignty and benefit through the
three-domain governance chain (aisop.dev -> aiap.dev -> soulbot.dev).

The product protocol is AINP V1.0.0 (AI Neogenesis Protocol; a governable generation project =
plan + content + evidence + feedback). Products = a complete <name>_ainp/ project package
(AINP.md + ainp/ plan folder + generated content folder), validated as a whole via the embedded
tool_dirs/ainp_project_check.py.

RESEARCH BASELINE = the program's fully embedded AINP specification snapshot
(AINP_Protocol.md / AINP_Protocol_cn.md /
standards/{AINP_Standard.core,AINP_Standard.security,AINP_Standard.ecosystem,ainp-rules-v1.0.0}.json),
version-frozen at 1.0.0, plus the embedded read-only validator suite (tool_dirs/ + schemas/). This
snapshot is fully self-contained: the pipeline never reads, fetches, or depends on any external
repository at runtime.

This program is itself an AIAP program (it is governed by AIAP while it creates and evolves AINP
project packages). Identity re-baselined from a copy of soulbot_aisp_creator_evolution_aiap to
start its own version line at 0.1.0.

## Feature Overview

soulbot_ainp_creator_evolution_aiap manages the complete lifecycle of AINP V1.0.0 project packages through a Pattern D, multi-module pipeline (with automatic ProtocolAlign, NihilDensityStep, ReviewPresent + ReviewFinalize):

| Intent | Description | Pipeline |
|--------|-------------|----------|
| **Create** | Create a new AIAP program | Research -> Evolve -> Generate -> Modify -> QualityGate -> Validate -> Simulate -> PostSimulateGate -> Observability -> Review |
| **Evolve** | Evolve an existing AIAP program | Same as Create (with incremental diff analysis) |
| **Modify** | Modify a specific module | Research(quality) -> Modify -> Generate -> Validate -> [Simulate] -> [PostSimulateGate] -> Review |
| **Validate** | Validate code quality | ThreeDimTest 33+ checks (C1-C7, I1-I13, D1-D10) |
| **Simulate** | Simulate execution paths | Path tracing + scenario coverage (Categories A-X) |
| **Compare** | Compare two versions | Side-by-side diff display |
| **Discover** | Search existing programs | Workspace scan + federated registry query + semantic matching + related recommendations |
| **Deprecate** | Deprecate/archive a program | State transition + migration guide generation |
| **Export** | Export as SKILL.md | AIAP->SKILL.md field mapping + governance metadata preservation |
| **Import** | Import from SKILL.md | SKILL.md->AIAP skeleton generation + governance defaults |
| **Explain** | Explain AIAP concepts | Inline knowledge response |
| **Package** | Pack/unpack a program | advisor package sub-graph (pack -> .aiap / unpack -> verify) |
| **Convert** | Convert Mermaid↔JSON Flow format | Standalone bidirectional conversion (auto-direction, §4 topology transform, manifest, round-trip verification) |

### Module Architecture (Pattern D)

- **main.aisop.json** — Pipeline orchestrator (33 nodes, 2 sub_mermaid: main 15 + pipeline 18, hybrid normal/node mode)
- **protocol_config.json** — Protocol metadata config (execution, density metrics, strict semantics, self-evolution verification, DSM, token efficiency, volume monitor)
- **generate.aisop.json** — Generator (26 nodes, sub_mermaid architecture, MF1-MF38 cross-module audits)
- **research.aisop.json** — Shared research module (16 nodes, fractal_exempt, 3-mode reuse)
- **modify.aisop.json** — Modifier (10 nodes)
- **review.aisop.json** — Reviewer (12 nodes, +AutoFixEngine)
- **simulate.aisop.json** — Simulator (14 nodes, +YellowRemediationGuide, +ContractCheck, delegation parameter completeness)
- **observability.aisop.json** — Telemetry analysis (10 nodes)
- **advisor.aisop.json** — Advanced advisor (62 nodes, fractal_exempt, 9 sub-graphs)
- **nihil_density.aisop.json** — Content hygiene analysis (13 nodes, GH1-GH7 rules, traffic-light gate)
- **convert.aisop.json** — Format converter (17 nodes, Mermaid↔JSON Flow bidirectional)
- **standards/** — Embedded real AINP standard specification files: AINP_Standard.core.json, AINP_Standard.security.json, AINP_Standard.ecosystem.json, ainp-rules-v1.0.0.json (research baseline, byte-identical to the real AINP-Protocol repo, version-frozen 1.0.0)
- **schemas/** — Embedded real AINP V1.0.0 JSON Schemas (7 files), sibling of tool_dirs/ so each embedded validator's own relative schema lookup resolves correctly
- **tool_dirs/ainp_project_check.py** (+ ainp_validate.py, ainp_report_check.py, ainp_release_check.py, compute_sha256.py) — Embedded read-only AINP V1.0.0 validation suite; ainp_project_check.py is the PRIMARY entry point and SOLE AUTHORITY for PRODUCT validation

## Usage

### Entry File

`main.aisop.json` — AI Agent loads this file to start AIAP Creator. Main is the pipeline orchestrator containing intent routing and pipeline sequencing across 2 sub_mermaid graphs.

### Tool Requirements

| Tool | Required | Purpose |
|------|----------|---------|
| file_system | Yes | Read/write AISOP files |
| web_search | No | Search best practices during research stages |
| web_fetch | No | Deep web research |

### Prerequisites

- AIAP_Standard.core.aisop.json (and extension files) and AIAP_Protocol.md accessible in target directory
- AI Agent supports the file_system tool

## Example Interactions

**Scenario 1: Create a New Program**

- User: "Create a personal expense tracker AIAP program"
- Agent: Executes full Pipeline -> generates expense_tracker_aiap/ directory with AIAP.md + main + modules

**Scenario 2: Evolve an Existing Program**

- User: "Evolve health_tracker from v1.1 to v1.2 with monthly report functionality"
- Agent: Analyzes existing structure -> proposes LEVEL_A/B changes -> user confirms -> generates new version

**Scenario 3: Validate Quality**

- User: "Validate the code quality of recipe_finder"
- Agent: Runs ThreeDimTest -> outputs three-dimensional scores + traffic light classification

## Applicability

**Applicable**: Creating, evolving, modifying, validating, simulating, discovering, and deprecating AIAP programs; SKILL.md bidirectional conversion; MCP tool mapping; federated registry discovery (with MCP/A2A endpoint discovery); AIAP packaging/unpackaging (with tool_dirs directory and Code Trust Gate); UI component declaration generation; Pattern G embedded tool directory (tool_dirs) validation and auto-generation; Pattern E/F->G migration guidance; auto-fix proposal generation and application; YELLOW persistence tracking and remediation guide; automated quality verification (lint_report); MCP 2025 alignment (Tasks primitive, Elicitation, Extensions, AAIF governance); A2A v1.0 alignment (JSON-RPC/gRPC/REST multi-binding, JWS signed Agent Cards, Linux Foundation AAIF governance); Safety Card generation (risk_level, data_handling, limitations in agent_card.json); NIST AI Agent Standards Initiative reference
**Not applicable**: Direct execution of AIAP programs (that is the SoulBot executor's responsibility); non-AISOP format projects

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIAP V1.0.0. <www.aiap.dev>
