---
# AIAP Governance Contract
# 治理字段 (6 个必需)
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL

# 项目字段 (8 个必需)
name: soulbot_ainp_creator_evolution_aiap
version: "0.5.3"
pattern: D
flow_format: "mermaid"
summary: "AIAP 元程序（AIAP V1.0.0 外壳，由 AIAP 引擎执行），其功能 = 创建并进化完整的 AINP V1.0.0 项目包。产物协议 = AINP V1.0.0；产物 = 一个完整的 <name>_ainp/ 项目包（AINP.md + ainp/ 计划文件夹（含 generation/report/feedback 文件）+ 生成内容文件夹）。Pattern D 编排（Research -> Evolve -> Generate -> Modify -> QualityGate -> Validate -> Simulate -> Observability -> Review），ThreeDimTest 质量评分、governance_hash canonical v1.0 + QUAD-SYNC 校验，由 tool_dirs/governance_hash.py（唯一权威）执行。研究基准 = 本程序完整内嵌的 AINP specification 快照（AINP_Protocol.md / AINP_Protocol_cn.md / standards/{AINP_Standard.core,AINP_Standard.security,AINP_Standard.ecosystem,ainp-rules-v1.0.0}.json）+ 内嵌只读校验套件（tool_dirs/ + schemas/），版本冻结于 1.0.0，完全自包含——流水线运行时绝不读取、拉取或依赖任何外部仓库。身份从所复制的 soulbot_aisp_creator_evolution_aiap 重新定基（re-baseline），开启自己的 0.1.0 版本线。"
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

# 可选字段
governance_hash: "ef3c8b2ec74374233c2ff5eb8da778d59c4c5c4a8f1c6d3d5b0b5457fcdb1573"
governance_hash_canonical_version: "1.0"
quality:
  weighted_score: 4.987
  grade: "S"
  score_scope: "partial"
  last_pipeline: "v0.4.0（ReviewFinalize 委派占位符修正 / 死门复活 —— 单项 MINOR，breaks=none：向 main ReviewFinalize.step0_delegate 新增机器可扫词素 'Delegate to review.aisop.json::Finalize'（entry_node=Finalize），复活 Finalize 门规程；按 F2 SINGLE-OWNERSHIP 分区（门规程半段归委派、治理写半段归内联）；review.aisop.json 本体字节未变（仅同步版本字段）；score_scope=partial，整程序 4.987/S 予以保留，非重新评分）"
  weighted_score_note: "0.2.1->0.3.0 是记录补全式入档周期（MINOR）：审计并正式入档 8 笔已在磁盘、经磁盘核对的手动改动（research/main/generate 节点语义 + resolve_target.py SOVBUG-003 半角冒号 + governance_hash.py 双支正则 + 落点表达式）；本周期未改动任何 cognitive/intrinsic/detail 内容（这 8 笔改动在既往会话已完成/已评分，本周期只补齐其治理记录），故按 SCORE SCOPE GUARD 保留整程序 4.987/S 基线——未重新评分也未抬分。针对已实质重写内容的全量独立重评仍延后到未来某次进化周期；该保留值的 score_confidence 为 'preserved_baseline'，而非 'measured_this_cycle'。"
tags: [aiap, creator, pipeline, governance, meta, execution, strict_mode, density_metrics, strict_semantics, self_evolution, dsm, token_efficiency, evolution_fitness, attestation, insights, quality, threedimscore]
author: SoulBot.dev
license: Apache-2.0
copyright: "Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev"

# 安全与运行时可选字段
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

# 工程化可选字段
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
  - "创建一个个人支出追踪器 AIAP 程序"
  - "将 health_tracker 从 v1.1 进化到 v1.2"
  - "修改 recipe_finder 的搜索模块"
  - "验证 expense_tracker 的代码质量"
  - "模拟 travel_planner 的执行路径"
  - "查找有没有健康相关的 AIAP 程序"
  - "弃用 old_tracker 程序"
  - "将 recipe_finder 导出为 SKILL.md"
  - "从 SKILL.md 导入一个技能作为 AIAP 程序"
  - "将 health_tracker 的工具映射到 MCP 协议"
  - "从远程注册表搜索健康相关的 AIAP 程序"
  - "将 health_tracker 打包为 .aiap 文件"
  - "解包并验证 recipe_finder_v1.0.0.aiap"
  - "为 health_tracker 添加 Dashboard UI 组件"
discovery_keywords: [aiap, creator, aisop, pipeline, evolve, generate, validate, simulate, skill, discover, deprecate, export, import, mcp, registry, adapter, package, pack, capability, ui, dashboard, agent_card, migration, auto_fix, a2a, license, store, safety_card, insights, self_observation, execution_config, strict_mode, density_metrics, strict_semantics, self_evolution, dsm, token_efficiency, attestation, fitness, quality, governance, threedimscore, pattern_g, pattern_d]
dependencies:
  - file: AIAP_Protocol.md
    required: true
    description: "AIAP protocol specification used by ReadTemplate and research modules"
min_protocol_version: "AIAP V1.0.0"
identity:
  program_id: "aiap.dev/aiap_creator"
  publisher: "AIXP Labs AIXP.dev | SoulBot.dev"
  verified_on: "PENDING（尚未独立验证 — v0.1.0 genesis）"
benchmark:
  threedimscore: 4.987
  grade: "S"
  note: "与上方 quality: 字段保持一致（非另一套互相矛盾的评分声明）——0.2.1->0.3.0 是记录补全式入档周期（MINOR；审计并入档 8 笔已在磁盘的手动改动）；按 SCORE SCOPE GUARD（score_scope=partial）保留整程序 4.987/S 基线，而非针对重写内容重新测量（全量独立重评仍延后）。下方 total_nodes 因未增删节点、数字仍准确保留；simulation_coverage/pass_rate 描述的是复制源自己真实跑过的模拟测试，尚未针对本程序重写后的内容重新运行 —— 保持待定。"
  simulation_coverage: "PENDING — 尚未针对本程序自身（已实质重写）的内容运行"
  total_nodes: 213
  pass_rate: "PENDING — 尚未针对本程序自身（已实质重写）的内容运行"
---

## 治理声明

soulbot_ainp_creator_evolution_aiap 是一个 AIAP 元程序：它是 AIAP V1.0.0 外壳、由 AIAP 引擎执行，
其功能 = 创建并进化完整的 AINP V1.0.0 项目包。本程序自身的治理协议为 AIAP V1.0.0，
以 Axiom 0 (Human Sovereignty and Wellbeing) 为不可变公理，通过三域治理链
(aisop.dev → aiap.dev → soulbot.dev) 确保所有产出对齐人类主权与福祉。

产物协议 = AINP V1.0.0（AI Neogenesis Protocol；一个可治理的生成项目 = 计划 + 内容 + 证据 + 反馈）。
产物 = 一个完整的 <name>_ainp/ 项目包（AINP.md + ainp/ 计划文件夹 + 生成内容文件夹），
整体通过内嵌的 tool_dirs/ainp_project_check.py 校验。

研究基准 = 本程序完整内嵌的 AINP specification 快照
（AINP_Protocol.md / AINP_Protocol_cn.md /
standards/{AINP_Standard.core,AINP_Standard.security,AINP_Standard.ecosystem,ainp-rules-v1.0.0}.json），
版本冻结于 1.0.0，外加内嵌只读校验套件（tool_dirs/ + schemas/）。
本快照完全自包含：流水线运行时绝不读取、拉取或依赖任何外部仓库。

本程序自身是一个 AIAP 程序（在创建并进化 AINP 项目包的同时，自身受 AIAP 治理）。
身份从所复制的 soulbot_aisp_creator_evolution_aiap 重新定基（re-baseline），开启自己的 0.1.0 版本线。

## 功能概述

soulbot_ainp_creator_evolution_aiap 通过 Pattern D、多模块 Pipeline（含自动 ProtocolAlign、NihilDensityStep、ReviewPresent + ReviewFinalize）管理 AINP V1.0.0 项目包的完整生命周期：

| 意图 | 说明 | Pipeline |
|------|------|----------|
| **Create** | 创建新的 AIAP 程序 | Research → Evolve → Generate → Modify → QualityGate → Validate → Simulate → PostSimulateGate → Observability → Review |
| **Evolve** | 进化现有 AIAP 程序 | 同 Create (带增量差异分析) |
| **Modify** | 修改特定模块 | Research(quality) → Modify → Generate → Validate → [Simulate] → [PostSimulateGate] → Review |
| **Validate** | 验证代码质量 | ThreeDimTest 33+ 项检查 (C1-C7, I1-I13, D1-D10) |
| **Simulate** | 模拟执行路径 | 路径追踪 + 场景覆盖 (Categories A-X) |
| **Compare** | 对比两个版本 | 并排差异展示 |
| **Discover** | 搜索现有程序 | 工作区扫描 + 联邦注册表查询 + 语义匹配 + 关联推荐 |
| **Deprecate** | 弃用/归档程序 | 状态转换 + 迁移指南生成 |
| **Export** | 导出为 SKILL.md | AIAP→SKILL.md 字段映射 + 治理元数据保留 |
| **Import** | 从 SKILL.md 导入 | SKILL.md→AIAP 骨架生成 + 治理默认值填充 |
| **Explain** | 解释 AIAP 概念 | 内联知识回答 |
| **Package** | 打包/解包程序 | advisor package 子图 (pack → .aiap / unpack → verify) |
| **Convert** | 格式转换 | Mermaid↔JSON Flow 双向转换，自动方向检测，§4 拓扑变换，round-trip 验证 |

### 模块架构 (Pattern D)

- **main.aisop.json** — Pipeline 编排器 (33 节点, 2 sub_mermaid: main 15 + pipeline 18, hybrid normal/node mode)
- **protocol_config.json** — 协议元数据配置 (执行、密度指标、严格语义、自进化验证、DSM、token 效率、容量监控)
- **generate.aisop.json** — 生成器 (26 功能节点, sub_mermaid 架构, MF1-MF38 跨模块审计)
- **research.aisop.json** — 共享研究模块 (16 节点, fractal_exempt, 3 模式复用)
- **modify.aisop.json** — 修改器 (10 节点, 节点数已校准)
- **review.aisop.json** — 审查器 (12 节点, +AutoFixEngine)
- **simulate.aisop.json** — 模拟器 (14 节点, +YellowRemediationGuide, +ContractCheck, 委派参数完整性)
- **observability.aisop.json** — 遥测分析 (10 节点)
- **nihil_density.aisop.json** — 内容卫生分析 (13 节点, GH1-GH7 规则, 三色闸门)
- **convert.aisop.json** — 格式转换器 (17 节点, Mermaid↔JSON Flow 双向转换)
- **advisor.aisop.json** — 高级顾问 (62 节点, fractal_exempt, 9 子图)
- **standards/** — 内嵌真实 AINP 标准规范文件：AINP_Standard.core.json、AINP_Standard.security.json、AINP_Standard.ecosystem.json、ainp-rules-v1.0.0.json（研究基准，与真实 AINP-Protocol 仓库字节级一致，版本冻结于 1.0.0）
- **schemas/** — 内嵌真实 AINP V1.0.0 JSON Schema（7 个文件），与 tool_dirs/ 同级，使各内嵌校验器自身的相对 schema 查找路径正确解析
- **tool_dirs/ainp_project_check.py**（+ ainp_validate.py、ainp_report_check.py、ainp_release_check.py、compute_sha256.py）— 内嵌只读 AINP V1.0.0 校验套件；ainp_project_check.py 是 PRIMARY 入口点，也是 PRODUCT 校验的唯一权威

## 使用方式

### 入口文件

`main.aisop.json` — AI Agent 加载此文件启动 AIAP Creator。

### 工具需求

| 工具 | 必需 | 用途 |
|------|------|------|
| file_system | 是 | 读写 AISOP 文件 |
| web_search | 否 | 研究阶段搜索最佳实践 |
| web_fetch | 否 | 深度网页研究 |

### 前置条件

- 目标目录中包含 AIAP_Standard.core.aisop.json (及扩展文件) 和 AIAP_Protocol.md
- AI Agent 支持 file_system 工具

## 示例交互

**场景 1: 创建新程序**
- 用户: "创建一个个人支出追踪器 AIAP 程序"
- Agent: 执行完整 Pipeline → 生成 expense_tracker_aiap/ 目录含 AIAP.md + main + 模块

**场景 2: 进化现有程序**
- 用户: "将 health_tracker 从 v1.1 进化到 v1.2，添加月度报告功能"
- Agent: 分析现有结构 → 提议 LEVEL_A/B 变更 → 用户确认 → 生成新版本

**场景 3: 验证质量**
- 用户: "验证 recipe_finder 的代码质量"
- Agent: 运行 ThreeDimTest → 输出三维成绩 + 流量分级

## 适用条件

**适用**: 创建、进化、修改、验证、模拟、搜索、弃用 AIAP 程序；SKILL.md 双向转换；MCP 工具映射；联邦注册表发现 (含 MCP/A2A 端点发现)；AIAP 打包/解包 (含 tool_dirs 目录和 Code Trust Gate)；UI 组件声明生成；Pattern G 嵌入式工具目录 (tool_dirs) 验证与自动生成；Pattern E/F→G 迁移指导；自动修复提案生成与应用；YELLOW 持久化追踪与修复指南；自动化质量验证 (lint_report)；MCP 2025 对齐 (Tasks primitive, Elicitation, Extensions, AAIF governance)；A2A v1.0 对齐 (JSON-RPC/gRPC/REST multi-binding, JWS signed Agent Cards, Linux Foundation AAIF governance)；Safety Card 生成 (risk_level, data_handling, limitations in agent_card.json)；NIST AI Agent Standards Initiative 参考；NihilDensity 内容卫生 (GH1-GH7)；多语言同步
**不适用**: 直接执行 AIAP 程序 (那是 SoulBot 执行器的职责)；非 AISOP 格式项目

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIAP V1.0.0. www.aiap.dev
