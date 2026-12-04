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
name: soulbot_aisp_creator_evolution_aiap
version: "1.6.3"
pattern: D
flow_format: "mermaid"
summary: "AIAP meta-program (AIAP V1.0.0 shell, executed by the AIAP engine) whose FUNCTION is to create and evolve AISP V1.0.0 skill-packages. Product protocol = AISP V1.0.0; products = aisp.aisop.json + a real aisp_contract object + M1-M7 conformance + non_negotiable enforced_by. Pattern D orchestrator (Research -> Evolve -> Generate -> Modify -> QualityGate -> Validate -> Simulate -> Observability -> Review) with ThreeDimTest quality scoring and governance hash canonical v1.0 + QUAD-SYNC verification via tool_dirs/governance_hash.py (SOLE AUTHORITY). RESEARCH BASELINE = the program's embedded AISP specification snapshot (AISP_Protocol.md / AISP_Protocol_cn.md / aisp.proto / AISP_Standard.{core,security,ecosystem}.aisop.json), version-frozen 1.0.0, fully embedded — no runtime read of any external repository. Identity re-baselined from copied AIAP Creator v2.47.0 to start its own version line at 0.1.0."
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
  - id: aisp_standard.core
    file: AISP_Standard.core.aisop.json
    nodes: 0
    critical: true
    idempotent: true
    side_effects: []
  - id: aisp_standard.security
    file: AISP_Standard.security.aisop.json
    nodes: 0
    critical: true
    idempotent: true
    side_effects: []
  - id: aisp_standard.ecosystem
    file: AISP_Standard.ecosystem.aisop.json
    nodes: 0
    critical: false
    idempotent: true
    side_effects: []

# Optional Fields
governance_hash: "cab07ee93e209c8fdd271047bdcdd9d88f9ed2dc3eda670c3b77f516c0f1f983"
governance_hash_canonical_version: "1.0"
quality:
  weighted_score: 4.987
  grade: S
  last_pipeline: "v1.6.0"
  changed_file_score: 4.933
  regression_weighted_delta: "N/A (partial re-score; not comparable to prior whole-program baseline)"
  weighted_score_note: "v1.6.0 MINOR (breaks:none) — ReviewFinalize.step7_6 FEEDBACK WRITEBACK hardening. FORM-1 pins each feedback-ledger suggested_changes[] entry to EXACTLY the two schema-required keys {field,change} (citing ainp.v1.0.0.generationfeedback additionalProperties:false + required:['field','change']); FB-1 (human-approved option a) adds a MANDATORY post-writeback INLINE schema self-validation asserting set(entry.keys())=={'field','change'} AND verdict in {accept,revise,reject}, with .bak restore + writeback-FAILED surfacing on any read-back/assertion failure — closing the empirically-observed cache/60 gap (random_draw v1.1.0) where a 5-key entry {addresses,status,version,change,disposition} missing required 'field' was committed and only failed jsonschema post-hoc. LEGAL-ZERO this run: the AISP creator itself has no feedback file -> revision_targets=0, step7_6 FORM-1 + FB-1 correctly no-op; the very mechanism being evolved is a no-op this cycle. partial score 4.933/S (main.aisop.json changed-file scope; deferred-excluded 4.955); whole-program weighted_score 4.987/S is PRESERVED per SCORE SCOPE GUARD (generate2_score_scope='partial'), not replaced by any partial this-run score; a full whole-program re-score remains deferred. Pure step-text hardening: 0 node add/remove, 33 functions intact, no enforced_by predicate flip -> MINOR (not a quality drop), redline_map EMPTY. 0 collateral; product boundary = AISP creator body (aiap_store) main.aisop.json node-text + governance products only; sub-modules (advisor/convert/generate/modify/nihil_density/observability/research/review/simulate @1.3.0) + frozen AIAP_Standard.*/AISP_Standard.* (@1.0.0) BYTE-UNCHANGED; engine/general-creator/ainp-creator/aisp_store skill packs untouched. governance_hash re-sealed 073b820c->5e164818 via SOLE-AUTHORITY tool_dirs/governance_hash.py QUAD-SYNC over the 18 *.aisop.json enumeration base; attestation_chain advanced 11->12."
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
  verified_on: "2026-07-19"
benchmark:
  threedimscore: 4.987
  grade: "S"
  note: "v0.1.0 identity re-baseline; whole-program score 4.987/S preserved (inherited) from v2.47.0 — logic byte-identical, identity-only, 0 collateral, regression=false. First independent full ThreeDimTest at the v0.1.0 line is deferred to a future stage; this is a justified inheritance, NOT an independent re-measurement."
  simulation_coverage: "A(16)+B(13)+C(10)+D(10)+E(13)+F(8)+G(10)+H(14)+J(4)+K(7)+L(2)+M(22)+N(5)+O(6)+P(10)+Q(12)+R(404)+S(20)+T(19)+U(14)+V(18)+W(12)+X(21)+Y(11)+Z(16)+AA(22)+AB(29)+AC(37)+AD(40)+AE(35)+AF(38)+AG(40)+AH(38)+AI(45)+AJ(2) = 1023 scenarios"
  total_nodes: 213
  pass_rate: "997/997 (100%) — 0 RED, 10 YELLOW_accepted"
---

## Manual M7 Adaptation Scope

This package received a bounded manual M7 product-interface adaptation without a Creator run or full quality reassessment. Its current governance digest is recomputed by its own unchanged tool. Historical scores and the attestation chain do not certify these changed bytes; the package version is retained. Product SKILL.md is a mandatory executor interface, not an optional discovery-only bridge. Embedded references record the uncommitted AISP working-tree source in tool_dirs/aisp_suite/SNAPSHOT.json; hashes establish byte integrity, not external trust.

## Governance Declaration

soulbot_aisp_creator_evolution_aiap is an AIAP meta-program: an AIAP V1.0.0 shell, executed by
the AIAP engine, whose FUNCTION is to create and evolve AISP V1.0.0 skill-packages. Its own
governance protocol is AIAP V1.0.0, with Axiom 0 (Human Sovereignty and Wellbeing) as its
immutable axiom, ensuring all outputs align with human sovereignty and benefit through the
three-domain governance chain (aisop.dev -> aiap.dev -> soulbot.dev).

The product protocol is AISP V1.0.0 (AI Skill Protocol; AISP defines the package, AISOP executes
it). Products = aisp.aisop.json + a real aisp_contract object + M1-M7 conformance +
non_negotiable enforced_by.

RESEARCH BASELINE = the program's embedded AISP specification snapshot
(AISP_Protocol.md / AISP_Protocol_cn.md / aisp.proto /
AISP_Standard.{core,security,ecosystem}.aisop.json), version-frozen at 1.0.0, fully
embedded — no runtime read of any external repository.

This program is itself an AIAP program (it is governed by AIAP while it creates and evolves AISP
skill-packages). Identity re-baselined from a copy of AIAP Creator v2.47.0 to start its own
version line at 0.1.0.

## Feature Overview

soulbot_aisp_creator_evolution_aiap manages the complete lifecycle of AISP V1.0.0 skill-packages through a Pattern D, multi-module pipeline (with automatic ProtocolAlign, NihilDensityStep, ReviewPresent + ReviewFinalize):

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
- **convert.aisop.json** — Format converter (17 nodes, Mermaid↔JSON Flow bidirectional)
- **AISP_Standard.core.aisop.json** — Embedded AISP core standard snapshot (research baseline, version-frozen 1.0.0)
- **AISP_Standard.security.aisop.json** — Embedded AISP security extension snapshot
- **AISP_Standard.ecosystem.aisop.json** — Embedded AISP ecosystem extension snapshot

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

<!-- aisp-reference-refresh-20261113 -->

AISP reference refresh only: the program version is unchanged. Current governance integrity is recomputed by this package's own unchanged tool. Historical scores and attestation/reconciliation references do not certify these refreshed contents. No Creator/model run or complete quality reassessment was performed.
