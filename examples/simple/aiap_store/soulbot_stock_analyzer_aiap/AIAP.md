---
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL

name: stock_analyzer
version: "2.4.0"
pattern: C
flow_format: "mermaid"
summary: "美股股票分析助手 v2.4.0。MCP金融数据服务器集成(Alpha Vantage/SEC EDGAR)、Pattern C三模块架构(main+analysis+features)、包内统一持久化根与原子写入、能力协商声明、宏观背景跨模块传递、报告级机读AI披露与COSE_Sign1/Ed25519自证签名、首次交互AI披露、显式数据保留期声明、原子论断与单元格级引用、ECE/Brier校准度量。技术指标(MA/RSI/MACD/BB/VWAP)、基本面(PE/EPS/Revenue)、风险(Sharpe/VaR)、情绪(Twitter/Reddit/StockTwits)、同行对比、回测、ETF、期权、趋势对比、分析师评级、内幕交易、财务健康、AI综合评估与智能追问建议、自选股管理、组合概览、价格提醒入口评估。10+19+14=43节点。仅供参考学习，不构成投资建议。"
tools:
  - name: web_search
    required: true
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
  - name: web_fetch
    required: true
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
  - name: file_system
    required: true
    annotations:
      read_only: false
      destructive: false
      idempotent: false
      open_world: false
  - name: mcp_alpha_vantage
    required: false
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
    mcp_transport: streamable-http
    description: "Alpha Vantage MCP server for real-time market data"
  - name: mcp_sec_edgar
    required: false
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
    mcp_transport: streamable-http
    description: "SEC EDGAR MCP server for XBRL financial data"
modules:
  - id: stock_analyzer.main
    file: main.aisop.json
    nodes: 10
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: stock_analyzer.analysis
    file: analysis.aisop.json
    nodes: 19
    critical: true
    idempotent: false
    side_effects: [file_write]
  - id: stock_analyzer.features
    file: features.aisop.json
    nodes: 14
    critical: false
    idempotent: false
    side_effects: [file_write]

governance_hash: "2a899ec568acfab5da5773c0362b5a8a4039285b42b0d193930330f1905ababd"
governance_hash_canonical_version: "1.0"
quality:
  weighted_score: 4.2852
  grade: "A"
  last_pipeline: "v2.3.7"
  scoring_method: "AIAP_Standard.core dynamic_weights Professional (C 0.25 / I 0.45 / D 0.30)"
  dimension_averages:
    cognitive: 4.2857
    intrinsic: 4.0417
    detail: 4.65
  measured: true
  measured_this_release: false
  current_release_note: "v2.4.0 为 MINOR，由 Creator 流水线 soulbot_aiap_creator_evolution_aiap 执行（非手工发布）。本轮 ThreeDimTest 实测加权 4.3029/A，但测量对象是写入前的 v2.3.8 盘态（基线读数），不是 v2.4.0 产物；改后复测由下游 Research2/Generate2 承担。因此上方 weighted_score 4.2852 与 last_pipeline v2.3.7 仍为历史真值，measured_this_release 保持 false。本字段的前一版本曾称「手工 PATCH、未运行新 Creator/ThreeDimTest」，与本轮实情不符，经人类门 q007-d02951be 授权改正。"
  measurement_note: "v2.3.7 为版本身份对齐轮，由 Creator 管线实测（本 run ThreeDimTest，QualityGate 独立复算 match=True）。加权 4.2852（A），较 quality_baseline 记录的 4.8495（S）低 0.5643。RootCauseAnalysis 以 high 置信度判定为旧基线虚高而非本轮引入的回归：决定性证据是本轮 14 处变更与下跌的四个条目零重合——I9 治理哈希、I10 trust_level、I11 publisher 从未被触碰，D8 反而朝减少版本分歧的方向移动。关键事实：v2.3.1 / v2.3.5 / v2.3.6 三个版本的 evolution_history 条目均 measured=false，score_note 明写『Inherited v2.3.0 score 4.8495/S；无 ThreeDimTest 重测或 Creator 管线运行』——4.8495 并非三轮连续实测的趋势，而是同一个 v2.3.0 测量值被继承三轮的结果。本轮是自 v2.3.0 以来第一次真实重测。定版主权门 q008-e6630bf5 由三个独立条件触发（交通灯 3 项 RED、ValidateStep DEGRADED、回归标志非空），人类在 Refine 与 Rollback 全程开放下选择定版，auto_approved=false。诚实限定：本轮 Generate2 未标记任何 deferred=true 子维度，故 P23 延后维度重测无触发对象；4.2852 系治理同步落盘【之前】的测量，其中 I9（治理哈希失配 2.0）与 D8（同一文档族三个版本字符串 3.5）的扣分理由在本次 Finalize 完成 TRI-SYNC 与版本对齐后即已消失，但按程序未重测。因此该分对下一轮而言偏低，下轮须重测而非继承。"
tags: [stock, analysis, technical, fundamental, risk, sentiment, peer, backtest, ETF, options, implied-volatility, max-pain, social-sentiment, smart-followup, sector-rotation, trend-comparison, analyst-ratings, insider-trading, financial-health, finance, investment, mcp, streaming, sec-edgar, macro-economics, confidence-calibration, dora-compliance]
author: ""
license: Apache-2.0
copyright: "Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev"

trust_level:
  level: 2
  justification: "Financial analysis tool using public data via search and MCP servers. No user authentication. file_system limited to {package_dir} for watchlist, alert, history, calibration and export storage (A1/QF-1 v2.2.0); the sole declared out-of-package path is the Ed25519 signing key at ~/.soulbot/ (v2.3.0, C8). MCP servers are read-only data sources."
  constraints:
    - "file_system write scope limited to {package_dir} for all report/history/watchlist/alert/calibration artifacts; every such write goes through python_tools/persist_stock_artifact.py atomic replace"
    - "SINGLE DECLARED EXCEPTION (v2.3.0): python_tools/sign_disclosure.py reads and, on first use, creates the Ed25519 signing key at ~/.soulbot/stock_signing_ed25519.key — outside the package and not via persist_stock_artifact.py; private key material must not live in a distributable package"
    - "web_search/web_fetch/mcp_* are read-only"
    - "No personalized investment advice"
    - "No trade execution capability"
    - "MCP servers degradable — web_search fallback"
permissions:
  file_system:
    scope: "./"
    operations: ["read", "write"]
  network:
    allowed: true
    endpoints: ["*.google.com", "*.yahoo.com", "*.investing.com", "*.sec.gov", "alpha-vantage.financial-data.mcp.dev", "sec-edgar.financial-data.mcp.dev"]
runtime:
  timeout_seconds: 3600
  max_retries: 2
  token_budget: 50000
  idempotent: false
  side_effects: [file_write]
  streaming: true

status: active
applicability_condition:
  triggers:
    - "用户查询美股行情或股票代码"
    - "用户要求技术分析或基本面分析"
    - "用户要求风险分析或投资组合评估"
    - "用户要求新闻或社交媒体情绪分析"
    - "用户要求同行对比或历史回测"
    - "用户要求ETF分析、期权概览或趋势对比"
    - "用户查询分析师评级或目标价"
    - "用户查询内幕交易或高管买卖"
    - "用户查询财务健康评分(Z-Score/F-Score)"
    - "用户管理自选股列表"
    - "用户查看市场概览或大盘指数"
  preconditions:
    - "workspace_dir writable"
    - "web_search tool available"
  exclusions:
    - "提供具体买入/卖出建议"
    - "承诺或暗示投资收益"
    - "执行交易操作"
    - "A股、港股等非美股市场（当前版本仅支持美股）"
  confidence_threshold: 0.8
intent_examples:
  - "分析 AAPL"
  - "苹果公司基本面怎么样"
  - "TSLA 技术分析"
  - "AAPL 风险评估"
  - "TSLA 新闻情绪怎么样"
  - "苹果和微软同行对比"
  - "AAPL 回测一年表现"
  - "SPY ETF 分析"
  - "AAPL 期权分析"
  - "AAPL MSFT GOOGL 趋势对比"
  - "TSLA 分析师评级"
  - "AAPL 内幕交易"
  - "MSFT 财务健康评分"
  - "加入自选 MSFT"
  - "今天美股大盘怎么样"
  - "什么是 RSI"
discovery_keywords: [stock, analysis, technical, fundamental, risk, sentiment, peer, backtest, RSI, MACD, MA, VWAP, PE, EPS, revenue, Sharpe, VaR, ETF, options, trend, analyst, insider, Z-Score, F-Score, finance, investment, portfolio, watchlist, MCP, streaming, SEC-EDGAR, macro, confidence, DORA, 美股, 股票, 分析, 技术分析, 基本面, 风险分析, 情绪分析, 分析师评级, 内幕交易, 财务健康]
identity:
  program_id: "aiap.dev.stock_analyzer"
  publisher: ""
  verified_on: "2026-09-29"
---

## 治理声明

美股分析助手遵循 AIAP V1.0.0 协议，以 Axiom 0 (Human Sovereignty and Wellbeing) 为不可变公理。本程序仅提供基于公开数据的分析参考，不构成投资建议，不执行交易操作。

合规框架对齐：FINRA 2026 GenAI合规、SEC 2026 Examination Priorities、NIST AI RMF + CAISI Q4 2026 Agent Interoperability Profile、OWASP Agentic AI Threat Model、DORA ICT Resilience、EU AI Act Omnibus (May 2026 provisional agreement)。

## 功能概述

| 功能 | 说明 |
|------|------|
| 股票分析 (analyze) | 技术指标(MA/RSI/MACD/Bollinger Bands/VWAP) + 基本面(PE/EPS/Revenue) + AI综合评估 + 置信度校准 |
| 风险分析 (risk) | 投资组合风险评估(Sharpe Ratio/VaR/分散化评分) + 宏观经济背景 |
| 情绪分析 (sentiment) | 新闻+社交媒体(Twitter/Reddit/StockTwits)情绪分析(加权综合评分) |
| 同行对比 (peer) | 同行业竞争对手PE/EPS/Revenue/市值对比(GICS分类) |
| 历史回测 (backtest) | 买入持有收益率 vs S&P 500基准 + 最大回撤 |
| ETF分析 (etf) | 持仓透视/费率/追踪误差/资金流入流出/集中度 |
| 期权概览 (options) | Put/Call Ratio/隐含波动率/Max Pain/异常活动检测 |
| 趋势对比 (trend) | 多股时序趋势/相关性矩阵/波动率排名 |
| 分析师评级 (analyst) | 华尔街共识评级(Buy/Hold/Sell)/目标价/近期升降级 |
| 内幕交易 (insider) | SEC Form 4 + EDGAR XBRL 内幕人交易追踪/C-suite聚焦/集群检测 |
| 财务健康 (health) | Altman Z-Score + Piotroski F-Score 财务健康评分(SEC EDGAR数据源) |
| 自选股 (watchlist) | 管理关注列表，快速查看价格，排序筛选 |
| 市场概览 (overview) | 三大指数、VIX、热门板块、GICS板块热力图 |
| 组合概览 (portfolio) | 自选股整体表现概览，涨跌分布 |
| 帮助 (help) | 功能说明和金融术语解释 |

### 模块架构 (Pattern C)

| 文件 | 角色 — 基础能力, **本版新增** | 工具 |
|---|---|---|
| **main.aisop.json** | 主编排器 — MCP 金融数据服务器集成（Alpha Vantage / SEC EDGAR）、Pattern C 三模块架构、包内统一持久化根与原子写入、能力协商声明、宏观背景跨模块携带、会话入口提醒评估、首次交互 AI 披露（Art.50(1)）、导出报告机读 AI 披露与 COSE_Sign1/Ed25519 自证签名（Art.50(2)）、显式数据保留期声明、16 类意图 NLU 路由, **SaveHistory 的历史记录对象改由 `python_tools/persist_stock_artifact.py` 从上游已提交输出确定性组装（新增 `assemble_from` 载荷形态与 `record_assembly` 回执），模型不再逐字段手写整份记录** | web_search, web_fetch, file_system, mcp_alpha_vantage, mcp_sec_edgar |
| **analysis.aisop.json** | 分析引擎 — MCP 优先取数并保留 web 回退、SEC EDGAR XBRL 直连、MacroContext 宏观指标并对外导出、ECE/Brier/可靠性校准度量、单元格级引用的原子论断链、报告 UI 声明、DORA + AI Act 双合规, **三个跨节点键的生产者侧固定声明（`market_data` 13 个消费点 / `technical_results` 1 个 / `analysis_report` 4 个消费者）；置信度分档改为左闭右开互斥区间；已标注样本低于 `activation_floor`(20) 时 `rolling_accuracy_weight` 取 1.0 并在报告写明样本不足；`macro_context` 只作背景、不计入裁决打分与 spread** | web_search, web_fetch, mcp_alpha_vantage, mcp_sec_edgar, file_system |
| **features.aisop.json** | 功能模块 — 自选股管理、市场概览（三大指数 / VIX / 板块热力图）、组合概览、财报日历、多股对比、分析历史、股息追踪、价格提醒、使用帮助；自选股与提醒经原子工具写入包内持久化根；报告类输出携带机读 AI 披露, **本版无功能新增（仅随包升版至 2.4.0，节点数与图结构未变）** | web_search, web_fetch, file_system |

保存回执：`draft_path` = 包目录就地保存（EVOLVE 规则，未新建目录），`version` = 2.4.0，`pattern` = Pattern C（10 + 19 + 14 = 43 节点），`weighted_score` = 4.0975（改后复测，A / Professional）。本节点未新增写入——八份受影响载体中六份回读即为目标版本，按「skip unchanged」全部跳过；`AIAP.md` 按程序明令备而不写，交 `ReviewFinalize`，其草稿元数据顶部已加三条未闭合 RED 的 WARNING。

<!-- DRAFT METADATA -->
<!-- WARNING: UNRESOLVED RED ITEMS CARRY INTO THIS RELEASE CANDIDATE (SaveDraft, Generate2) -->
<!-- RED-1  未声明的代码执行面：承重持久化与 COSE_Sign1 披露签名跑在 AIAP.md permissions 未声明的代码执行能力上（9 处 python_tools/*.py 调用）。自 v2.3.7 登记，未闭合；本轮变更 A1 把历史记录组装下沉到 persist_stock_artifact.py，实际拓宽了该缺口。人类门 q009-5981a262 选项 1 明示知悉此代价后放行。 -->
<!-- RED-2  ThreeDimTest@Generate2 的 MF 聚合 traffic = RED（24 条中 16 PASS / 6 YELLOW / 1 RED / 1 N/A）。未闭合。 -->
<!-- RED-3  analysis 模块 18 个功能节点越 16 阈值而 sub_mermaid 缺席，可行性检查结论为「可分解」故豁免理由不成立（子判据 c5 = 2.0，首次跌破 3.0）。未闭合；分解提案 work:G1.sub_mermaid_proposal.json 自述应归属专门一轮，本轮未采纳。 -->
<!-- 以上三项均不因本节点的保存动作而闭合；QualityGate 与 ReviewFinalize 在此基础上评判。 -->
<!-- /DRAFT METADATA -->

### v2.4.0 变更 (MINOR)

**定名**：MINOR（2.3.8 → 2.4.0）。依据是本轮为已有节点新增了对外可依赖的输出契约声明（`market_data` / `technical_results` / `analysis_report` 三个键的生产者侧固定声明）以及一条新的工具侧组装能力，属向后兼容的能力新增，非缺陷修复，故不是 PATCH。**节点数与图结构零变更**：main 10 / analysis 19 / features 14，合计 43，与 v2.3.8 相同。

**执行方式与评分口径**：由 Creator 流水线 `soulbot_aiap_creator_evolution_aiap` 执行（非手工发布）。两次测量口径必须分清：

- **改前基线（Generate1 的 ThreeDimTest）**：加权 **4.3029 / A**（C 3.9857 / I 4.4077 / D 4.4100），测量对象是改动写入前的 v2.3.8 盘态，**不是 v2.4.0 产物的分数**。
- **改后复测（Generate2 的 ThreeDimTest）**：加权 **4.0975 / A / Professional**（C:A I:A D:A，权重 C 0.25 / I 0.45 / D 0.3），两道门限均通过。同一轮复测同时给出两项须随发布带走的读数：**MF 聚合 traffic = RED**，以及**子判据地板首次跌破 3.0（c5 = 2.0，即 analysis 越阈值而 `sub_mermaid` 缺席）**。三维同方向下移、I 维 −0.2923 距红线仅 0.0077，按语义回归判据为 `NO_YELLOW_TRIGGER`，只能解读为评者间变异，**不得解读为质量事件，也不得解读为质量提升**。

YAML 中 `weighted_score: 4.2852` 与 `last_pipeline: "v2.3.7"` 保持历史真值不动，`measured_this_release` 仍为 `false`——这两个字段的订正由下游 ReviewFinalize 依其自身判据处理；本节只负责把上面两次测量的口径写清。

- **A1**（LEVEL_A）`main.SaveHistory.step1/constraints` 与 `python_tools/persist_stock_artifact.py`：历史记录对象改由工具从上游已提交输出确定性组装，模型只提供这些输出的读取结果（或 `{path}` 指针）与少量标量参数，不再逐字段手写整份记录。新增 `assemble_from` 载荷形态与 `record_assembly` 回执字段，旧扁平载荷保留。沙箱实测 10 个用例：新旧两种载荷产出的记录**除 `timestamp` 外逐字节相同**，6 个负例（两形态混用、未知 `assemble_from` 键、缺 `analysis_report`、缺 `timeframe`、`claim_summary` 缺五键、未知 param）全部 REJECTED。字段集合、`evidence_strength` 五字段原样复制与工具校验、`fundamental_summary` 字段级缺失与 `field_issues`、原子持久化与回执保证均不变，只换组装责任方。继承限制如实保留：`os.replace` 之后的目录 fsync 在 Windows 上不可达，回执措辞未比 v2.1.1 更强。
- **B1**（LEVEL_B）`analysis.FetchData.step4` 与 `analysis.TechnicalAnalysis.step6`：补写 `market_data`（13 个消费点）与 `technical_results`（1 个消费点）的生产者声明，写明各自装什么。
- **B1c**（LEVEL_B）`analysis.GenerateReport.step1`：本项在交通灯判定中为唯一 RED（跨模块数据契约：生产者在 `analysis`，5 个消费节点 6 处全在 `main`），经人类门 `q005-c2536fdb` 选项 2「只补回指、不动 step4」裁决后限定落地。step1 正文只加一句回指，点明本节点固定输出 `analysis_report`、其装载内容以 step4 既有 OUTPUT CONTRACT 为唯一定义，并点全 `SaveHistory / SmartFollowUp / ExportReport / GenerateExport` 四个消费者（用户指令点名三个，本轮实测出第四个 `GenerateExport`）。step4 正文长度改前改后同为 7,060 字符。
- **B2**（LEVEL_B）`analysis.GenerateReport.step2 (d)` 校准置信度：该股票已标注样本数低于校准度量的 `activation_floor`(20) 时不按滚动准确率调整，`rolling_accuracy_weight` 取默认 1.0，并在报告中写明样本不足；与 `step2_5` 的 LABEL GATE 同口径。
- **B3**（LEVEL_B）`analysis.GenerateReport.step2 (e)` 置信度分档改为左闭右开，每个值只属于一档：Very High `x>=0.85`；High `0.7<=x<0.85`；Moderate `0.5<=x<0.7`；Low `0.3<=x<0.5`；Very Low `x<0.3`。
- **C1**（LEVEL_C）`analysis.GenerateReport.step1`：`Required:` 一行只列字段名 `stock_symbol, analysis_type`；「至少一个已执行分析节点的已提交输出可读」这一前提按原意写入该步正文，不再放在 Required 列表里。
- **C2**（LEVEL_C）`analysis.SynthesisCheck.step2`：写明宏观维度 `macro_context` 只作背景，不作为参与维度计入 scores / spread / participating / absent（维持现行做法）。**严格限定在裁决打分侧**：`GenerateReport.step2` 的 `MULTI-DIMENSIONAL SIGNAL MATRIX` 原文（`including macro_context if available`）一字未动，macro 继续参与信号矩阵与 `SIGNAL_DIVERGENCE_WARNING`。
- **C4**（LEVEL_C）VERSION NAME SYNC：`version` 与 `name` 内嵌版本串同步到 2.4.0，磁盘实测落点 **24 处**（3 模块 version+name 6 + `analysis` User-Agent 2 + `agent_card.json` 4 + 本文件 5 + 派生披露串 7），比 EvolveStep 给出的 17 处基线多 **7 处**。多出的 7 处是：`main` / `features` 的 `ai_content_disclosure_template` 中 `c2pa_software_agent` 与 `claim_generator` 各 2、`main.Start.step0` 的 `system_identity` 1、`main.GenerateExport.step1_5` 的同族两键 2；每一处都自带「禁止在此独立钉版 / 不得留在旧版本」的自述约束，漏改即造成本项要防的版本身份失配。写后回读 `2.3.8` 残留 **0**，`name_version_sync_verified = true`。Generate2 的派生引用审计复核了这批落点：12 处 `SoulBot-StockAnalyzer/x.y.z` 派生披露串全部为 2.4.0（`main` 4 / `analysis` 2 / `features` 2 / `agent_card` 2 / `sign_disclosure.py` 的 `TOOL_VERSION` 与 `CLAIM_GENERATOR` 2），失配 **0**；`AIAP.md` 的 `SoulBot-StockAnalyzer/2.3.0` 与 `quality_baseline.evolution_history` 的历史字面量按 SCOPE GUARD 未动。

**本轮不结清**：(1) `mcp_config.json` 三处 `2.3.4` 按 `do_not_touch` 未动，与包版本的分歧因本次升版由 4 个版本扩大到 5 个版本（IND-4），不在本轮指令边界内。(2) 自 v2.3.7 起登记的两项 RED 仍未闭合：MF36(a) 未声明的代码执行面（9 处 `python_tools/` 脚本调用而权限块只有 `file_system + network`），以及 C5 `analysis` 19 节点未作 `sub_mermaid` 可行性分解；**本轮 A1 把历史记录组装下沉到 `persist_stock_artifact.py`，使前者的声明缺口宽于 v2.3.8**，人类门 `q009-5981a262` 选项 1 在知悉此代价的前提下放行。(3) 本文件 `author` 与 `identity.publisher` 仍为空，执行方不代填。(4) `quality_baseline.json` 的 `evolution_history` 与 `CHANGELOG.md` 尚无 v2.4.0 条目，由下游 ReviewFinalize 补写；`quality_baseline.json` 顶层 `version` 已随 C4 同步为 2.4.0。(5) `python_tools/persist_stock_artifact.py` 自身不带任何版本常量（姊妹工具 `sign_disclosure.py` 有 `TOOL_VERSION`），故它的版本身份无从声明也无从核验——本轮不新增该常量，如实记录这一不对称。

**记录订正（本节的来历）**：上游 `ApplyFixes` 曾把本文件的 `### v2.3.8 变更 (PATCH)` 整段**改名**为 `### v2.4.0 变更 (PATCH)` 而正文未换，由此产生三处不属于 v2.4.0 的陈述（正文实为 v2.3.8 的三项改动、出处指向 `codex/54`、声称本版本未运行新 Creator/ThreeDimTest），定名 PATCH 也与 `2.3.8 → 2.4.0` 的语义化版本不符；同时 v2.3.8 的变更记录被该次改名覆盖丢失。人类在门 `q007-d02951be` 选项 1 授权本节点恢复并重写：上方 v2.3.8 段落已按改前备份（`AIAP.md.v2.3.8.bak`，与 `.evolution_snapshot/v2.3.8/AIAP.md` 同哈希）**原样恢复**，本节为新写，`quality.current_release_note` 一并改正。已实测 `quality_baseline.json`、`agent_card.json`、三个模块与 `CHANGELOG.md` 中**均无** `current_release_note` 的副本，故本次改写不产生新的载体间失配。

**发布过程记录（流水线侧，非包行为）**：本轮 Creator 运行中，`Generate2/generate.ApplyFixes` 的过程捕获占用了 `Generate1/generate.ApplyFixes` 已声明的五个捕获文件名，后者 7 份捕获中 5 份的原始字节不可恢复（含一次真实写盘操作与 A1 工具端到端测试的捕获）。人类门 `q010-c15bd7b3` 选项 1 裁决继续推进并要求重捕：`Generate2/ApplyFixes` 的五份审计已在不冲突的路径重跑，业务结论逐项复现、零变化，但 `Generate1` 那 5 份的损失是永久的。此项不影响 v2.4.0 的包内容（改动内容已由重捕独立复核），但任何对本轮运行缓存做完整性校验的工具都会把该节点判为被篡改，且该判定是正确的。

### v2.3.8 变更 (PATCH)

- GenerateReport 从已提交的维度输出读取输入，不再以未承诺的 analysis_results 包装缺失触发回退。
- fundamental_summary 逐字段支持 null 和 field_issues，冲突不吞掉其它有效基本面；生产者、报告、schema 和历史保存契约一致。
- 原图、节点数、风险提示、来源校验、报告完整性与保存工具保持不变；签名身份同步到 2.3.8，不重签旧产物。
- 本轮为手工发布，质量分 4.2852/A 仅继承自 v2.3.7；旧 attestation 的管线/时间/叙述字段由权威工具保留，不是本轮重新执行的证明。详见 codex/54 的部署记录。

### v2.3.7 变更 (PATCH)

版本身份字段对齐轮。只改版本身份常量及其派生方式的声明；业务步骤、规则、门、评分逻辑、历史记录与 intent 逐键未动。层级分布：LEVEL_A 0 / LEVEL_B 3 / LEVEL_C 5，合计 8 个逻辑项，落到 23 个身份站点，10 个史料站点按用户指令冻结。

- **B1** `main.aisop.json` `Start.step0(a)` 的 `ai_interaction_disclosure.system_identity` 由硬编码 v2.3.0 改为由包版本单源派生，落为「美股分析助手 v2.3.7 (SoulBot-StockAnalyzer)」，并就地声明权威来源为 `system.name` / `system.version`。AISOP 是静态 JSON、无运行时插值，本项的落地形态是「字面值 + 权威来源声明」，**不产生可执行的自动同步**；自动漂移执法（B4）因必然新增步骤或规则而越界，未采纳。本项是程序自证一致性，不是法规义务——EU AI Act Art.50(1) 只要求告知正在与 AI 交互，不要求披露版本号。
- **B2** 10 处 `SoulBot-StockAnalyzer/<版本>` 声明站点（main 4 / analysis 2 / features 2 / agent_card 2）收敛到 `ai_content_disclosure_template` 单点声明并同步到 2.3.7。按跨模块规则计为 1 项：单独回退任一文件都会重新制造本项要消除的分歧。这 10 处入场时已一致为 2.3.6，值同步本身入场即无操作，是因升版才需改动。
- **B5** `python_tools/sign_disclosure.py` L96/L98 的 `TOOL_VERSION` 与 `CLAIM_GENERATOR` 由 2.3.4 对齐到 2.3.7。这是本轮唯一跨越「声明面 → 产物面」的变更：`GenerateExport.step1_6` 不传 `--claim-generator`，工具常量即每份签名报告写入 COSE_Sign1 载荷的实际值。磁盘实证：`stock_reports/AVGO_2026-09-21.md`、`AVGO_2026-09-22.md`、`GOOG_2026-09-20.md` 实际携带 2.3.4，`META_2026-08-27.md` 携带 2.3.1，而同期模块声明 2.3.6。既有已签名产物冻结不回改；既有签名不受影响（`do_verify` 从载荷内解出 payload_map 比对，不与工具常量比较，已对 2.3.1 载荷在 2.3.4 常量下实证 verified=true）。
- **C1** `main.aisop.json` L125 `mirrored_version` 2.3.5 → **2.3.4**（不是 2.3.7）。全轮唯一不随包版本走的版本字段：该块是 `mcp_config.json` 的只读镜像，权威值即其 `version=2.3.4`，依据该块自声明的 `mirror_policy`。`mcp_config.json` 三处本轮未动。
- **C2 / C3** `agent_card.json` description 与本文件 summary 的散文自述 v2.3.5 → v2.3.7。
- **C4** VERSION NAME SYNC：`version` 与 `name` 内嵌版本串同步到 2.3.7，覆盖 main / analysis / features 的 name+version、`agent_card.json`、`quality_baseline.json` 与本文件，写后逐文件回读核验。

**记录准确性订正**：本文件 L201(v2.3.6) 与 L216(v2.3.1) 曾称 `claim_generator` 家族「同步 / 全站同步」，而 `quality_baseline.json` 将该家族定义为包含 `sign_disclosure.py` 的两个常量；磁盘实测该工具当时停在 2.3.4，故那两条历史陈述**可核验为不成立**。据实记录于此，历史条目本身按「记录不改」原则原样保留。

**本轮不结清**：(1) 同型漏更的复发模式未终结——历史规律是「全站同步」的声明反复超出实际覆盖范围，本轮入场实测一致率 10/13；B1+B2 只让漏更更易被人眼发现，**不是根治**，下一轮仍需人工纪律。(2) MF36(a) 未声明的代码执行面：9 处 `python_tools/` 脚本调用而权限块只有 `file_system + network`，缺 `shell` / `code_execution`，判 RED；修复须改权限块与 trust_level，越出本轮产物边界。(3) C5 `analysis` 19 节点未作 `sub_mermaid` 可行性分解，判 RED；分解必然重排业务节点。(4) `analysis.aisop.json` 顶层 `json_schema` 缺 `required[]`，比实际契约宽松，判 YELLOW。(5) 本文件 `author` 与 `identity.publisher` 仍为空，等待署名，执行方不代填。

### v2.3.6 变更 (PATCH)

- A1 收尾（04 系列 41 号 §4/§7.6）：`persist_stock_artifact.py --kind claim-summary` 返回的 `claim_summary` 自带 `ledger_path / ledger_bytes / ledger_sha256`，analysis.GenerateReport step2_6 (i) 与 step4 逐字段对齐为恰好 12 个键，`output.claim_summary` = 工具对象原样，`ledger_path` 同时进 evidence.artifacts。动机：生产 cache/9（GLD）把 ledger 字段放到 output 顶层、cache/10（TSLA）漏掉 ids_by_verification / statistics_markdown_*。
- `runtime.timeout_seconds` 180 → 3600：v7 生产运行实测 30–60 分钟；该值是整场执行顾问值（RUN_TIMEOUT_ADVISORY），不是节点预算。
- 手工 PATCH，非 Creator 流水线运行；节点/图不变；claim_generator 家族同步 2.3.6；治理哈希 TRI-SYNC 重算。

### v2.3.5 变更 (PATCH)

- A1（04 系列 30/32 号，codex/24 r2 P1）：论断计数由 `persist_stock_artifact.py --kind claim-summary` 从 claims[] 机械派生，报告的证据强度段逐字取自工具输出；完整用户报告只在 analysis.GenerateReport 的 user_messages[0] 生成一次；main.DelegateAnalysis 不再重写报告，只核验并在子报告不完整时追加『[main 补充]』；SaveHistory 的 evidence_strength 只能复制 claim_summary 五字段并由工具校验一致性。
- 动机：生产 cache/6（GLD full）子节点台账 12/6/12 被父节点重写为 11/8/11 并持久化。
- F-A1-1：`claim-summary` 把台账本体存档到 `{package_dir}/claim_ledger/`（只追加、原子写入，唯一写者 analysis.GenerateReport，单文件 ≤256 KiB），使计数可脱离模型输出复算。保留期同 stock_history（180 天，条件式声明）。

### v2.3.1 变更 (PATCH)

**类型**：PATCH（手工措辞对账）· **节点**：43（不变）· **落地项**：2 · 质量分承自 v2.3.0（4.8495/S，未重测）

F.reg6：Art.50(2) 时限口径更正——自 2026-08-02 起适用，2026-12-02 仅为 08-02 前已上市系统的宽限期；
字段 `art50_2_in_force_since: "2026-08-02"` 取代旧 deadline 字段（不在签名范围内，零签名失效）。
F.reg5：analysis 两处旧「未做真实 CBOR 加密签名」散文对齐 COSE_Sign1 自证签名现状。
claim_generator 家族全站同步 2.3.1。历史章节按记录不改原则保留。

### v2.3.0 变更 (MINOR)

**类型**：MINOR（EVOLVE）· **Pattern**：C（不变）· **节点**：43（不变）· **落地项**：19（A 2 / B 9 / C 8）

本轮主题是 **VAL-Y8 整体结清 + 同块三债**：把 v2.2.0 那句诚实的「未做真实 CBOR 签名」自认兑现为真实签名，并把随之暴露的声明失真一并订正。

**结构性变更 (Level A):**
- A1: 新增 `python_tools/sign_disclosure.py` —— COSE_Sign1 (RFC 9052) + Ed25519 真实签名工具。CBOR 为手写最小确定性编码器（RFC 8949 §4.2.1，纯 stdlib）；Ed25519 用 `cryptography`，工具头部明示这是其**唯一**第三方依赖。提供 `--sign` / `--verify` / `--show-key`。私钥落包外 `~/.soulbot/stock_signing_ed25519.key`，首签自动生成、不入仓；创建时以 `os.open(O_CREAT|O_EXCL|O_WRONLY, 0o600)` 一步到位，不留「先落盘再改权限」的时间窗。`0o600` 仅在 POSIX 上表达访问控制；Windows 上模式位不表达访问控制（实测回读 `st_mode` 为 `0o100666`），实际保护来自用户配置目录继承的 NTFS ACL。
- A2: `ai_content_disclosure.status` 由 `metadata_declared_not_cbor_signed` 改为 `self_attested_cose_sign1_ed25519_not_c2pa_conformant`。**这是破坏性变更**：钉死旧 const 的消费者会拒绝新导出报告。新值把「这不是 C2PA 信任链合规」写进值本身，使只读 status 的消费者不会误判。

**功能增强 (Level B):**
- B1: **Art.50(1) 首次交互 AI 披露** —— `main.Start` 新增 `step0`，会话首次交互即以机读 + 散文双层告知用户正在与 AI 系统交互。已逾期（该条自 2026-08-02 生效且无过渡宽限），为本批最紧一项。
- B2: **GDPR 保留期显式化（条件式措辞）** —— `agent_card.safety_card.data_handling.retention` 由 `persistent` 改为显式策略，详见下方「数据保留期声明」。采条件式措辞，不断言本程序处理个人数据。
- B3: **C2PA 断言正名** —— `c2pa.ai_generated`（非规范）→ `c2pa.actions.v2` + `c2pa.created`。必须先于 A1 落地：在错标签上签名等于把已知错误固化。
- B4: `digitalSourceType` 由裸标记 `trainedAlgorithmicMedia` 改为完整 IPTC IRI `http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia`。
- B5: 断言标签取 `c2pa.actions.v2`（C2PA 2.x 中 v1 已弃用），并补 `c2pa_software_agent` 字段。
- B6: COSE 算法取 RFC 9864 完全指定的 **Ed25519(-19)**，而非 IANA 注册表已标 Deprecated 的多态 EdDSA(-8)。构建期改正零成本。
- B7: **显式界定签名覆盖的字节范围** —— 承载签名的 front matter 本身是报告字节的一部分；若签名对象定义为「整份报告字节的 sha256」，验签必然自指失败。覆盖范围定为 `markdown_body_after_front_matter` 并写入 front matter 的 `signed_byte_range`。
- B8: 订正 `mcp_config.json` 的协议版本断言 —— 2026-07-28 已由候选版转为正式稳定版。严格词元扫描确认本包未用 SSE / Roots / Sampling / Logging / DCR 任何一项，迁移成本为零。
- B9: `mcp_config.json` 版本同步（`version` / `description` / `sec_edgar` User-Agent 三处）。

**修复与改进 (Level C):**
- C1: `claim_generator` 同步至 `SoulBot-StockAnalyzer/2.3.0`（5 个存活站点），并保持随版本同步。
- C2: `quality_baseline.evolution_history` 补记 v2.2.1 条目（此前键止于 v2.2.0）。
- C3: attestation 链推进至 v2.2.1（此前 `attestation_chain.version='2.2.0'` 而顶层 `version='2.2.1'`）。
- C4: 新增合成导出报告夹具 `python_tools/testdata/SAMPLE_signed_report.md`，供 `--verify` 端到端验收。
- C5: 机读式声明 `cryptography` 依赖并保住降级路径可测。
- C6: 把 Art.50(2) 豁免不适用的判断理由落进本文档（见下方「EU AI Act Art.50 披露与签名」），免得下轮重新论证。
- C7: 改动镜像进 Soul_Agent 侧孪生并更新 `aiap_list.json` 的 name/version。
- C8: 订正 `agent_card.safety_card.limitations` 的写入边界声明 —— A1 的签名私钥落点在包外且不经 `persist_stock_artifact.py`。若不订正，接受 A1 的同时该声明即刻变为不实陈述。

**诚实边界（本轮明确不做的事）:**
- 只声明保留期，**不建自动清理**、不新增删除腿、不回溯删除或改写既有 `stock_history/` 与 `calibration_history/` 文件。
- `CHANGELOG.md` 中 v2.2.0 历史条目内的旧 status 字面量**不改写** —— 历史台账不可回溯编辑。
- `stock_history/*.json` 既有制品内嵌的旧披露块**不改写** —— 回溯改写等于伪造记录。
- 本签名**不是** C2PA 合规：未接入任何信任列表或证书链，只证明完整性与密钥连续性。

**已知遗留 (下一轮):**
- AIAP.md `discovery_keywords` 实测 44 项 > 20 项阈值，关键词压缩规则确实触发，但本轮**未执行**：该项不在门内呈报的 C 清单中，且与任何已接受项无连带关系，静默追加会削弱发现性。记为下轮候选。
- 包内残留 `python_tools/persist_stock_artifact.py.v2.1.4.bak`，登记为观察项，不删除、不改写。
- 上一轮列出的 VAL-Y2/Y3/Y4/Y6/Y7、SIM-D8、MS-4/QF-3、TRAF-1..9 原样携带，本轮未触碰。

### v2.2.0 变更 (MINOR)

**结构性变更 (Level A):**
- A1: 统一包内持久化根 — watchlist / stock_alerts / export 三类写入由共享工作区根收敛至 `{package_dir}`，全部改走 `python_tools/persist_stock_artifact.py` 原子工具。此前 39 处路径模板已统一为 `{package_dir}`，三个模块均声明 `package_dir` 参数。默认落点不移动既有文件，故为非破坏性变更。

**功能增强 (Level B):**
- B1: main 内嵌 mcp_config 镜像与权威 `mcp_config.json` 对齐（3 键 → 与 10 键权威源一致）
- B2: 宏观背景跨模块传递 — `macro_context` 由 analysis 导出、main 只读携带，不重算不补全
- B3: features 分支获得 SaveHistory / SmartFollowUp 对等能力（新增 2 节点，41 → 43），并解决与 main.SaveHistory 的单写者归属
- B4: 会话入口一次性评估已存价格提醒（只读，不推送，不改写提醒库）
- B5: 三模块声明 `capabilities` offered / required，支持能力协商
- B6: analysis.GenerateReport 增加 `ui` 块，声明面向用户的报告渲染面
- B7: agent_card.json 补齐 A2A v1.0（supportedInterfaces / provider / security / signatures；defaultInput/OutputModes 按本程序自身的 AGENT_CARD GUARD 明示保留不填）
- B8: 关闭 OWASP ASI04 / MCP04 供应链占位符，替换为实际声明
- AUTO-B9: EU AI Act Art.50(2) 机读 AI 内容标记 `ai_content_disclosure`（C2PA / IPTC 元数据声明，三模块统一；2026-12-02 过渡期前）
- AUTO-B10: 原子论断 `claims[]` 与单元格级引用 —— 每个数值一条论断，`sources[]` 由字符串数组升级为 `[{source_id, label, url|tool, retrieved_at}]` 可解析引用链
- AUTO-B11: 以 ECE / Brier 对 27 条已存校准记录实测校准度，主指标 Brier，ECE 作诊断

**修复与改进 (Level C):**
- C1: 七个受治理文件版本同步至 2.2.0（入场时为 main 2.1.4 / analysis 2.1.2 / features 2.1.2 / mcp_config 2.1.1 三种值）
- C2: 清除三模块 summary 与 description 中的 v2.0.0 陈旧自述
- C3: program_id 格式告警（x3 YELLOW）定案关闭
- C4: 退役未绑定的延后项 D5，并首次建立 `deferrals` 台账
- C5: 撤回 v2.1.4 时代已失效的 edge_coverage 读数，由本轮实测替代
- C6: quality_baseline 增设 `evolution_notes.*` 访问别名，与 `evolution_history.{version}.notes` 逐字对应
- AUTO-C7: mcp_config `discovery.server_card_path` 改为可配置（SEP-2127 审议期间）

**质量与治理:**
- ThreeDimTest 加权 4.8627（S 级），C 4.8571 / I 4.8077 / D 4.9500。这是自 v2.0.0 以来第一次真实测量；v2.1.0–v2.1.4 的 5.0 为继承值而非实测，差值属记分口径修正。
- 仿真 144 场景（131 PASS / 12 YELLOW / 1 RED），节点覆盖 46/46、路径 128/128、边 93/93，变异 7/7 killed。
- 校验 21/29 通过（分母只计适用检查），0 阻塞发现。
- governance_hash 重算并 TRI-SYNC；attestation_chain 推进至 v2.2.0。

**已知遗留 (下一轮):**
- 本轮 v2.2.1 已结清 VS-1 / AT3 / CG-1 三项，详见下方「### v2.2.1 变更 (PATCH)」。
- 仍未结清（原样携带，未在本轮触碰）：VAL-Y2/VS-2（7 处 [ASSERT] Required 命名漂移）、VAL-Y3（61 处未声明数据引用 + 54 个未被引用的 Required 字段）、VAL-Y4/VS-4（main.NLU fallback 指向跨模块节点 ShowHelp）、VAL-Y6（analysis.GenerateReport 15,275 字符，子图分解候选）、VAL-Y7 / SIM-D8（三个终端错误处理器缺四关键词，设计正确、扫描器恒定报缺）、SIM-D8、MS-4/QF-3（Windows 上 os.replace 后目录 fsync 不可达，DISCLOSED_NOT_ACTIONABLE）、TRAF-1..9。
- **VAL-Y8（时限项，最高优先）**：EU AI Act Art.50(1) 首次交互披露 GAP；Art.50(2) 机读标记为 PARTIAL —— `ai_content_disclosure` 已声明 C2PA 断言名与 IPTC DigitalSourceType 元数据，但**未做真实 CBOR 加密签名**，过渡期截止 **2026-12-02**。另 GDPR 存储限制：`stock_history/`（70 条）与 `calibration_history/`（27 条）无声明保留期。本轮未处理——不在用户点名的三项之内。
- **AUTO-B11 校准度量仍未激活**：已标注样本 labeled=0（total=44，corpus_files=27），低于 activation_floor=20，故 ece / brier_score / reliability 均为 null 且 status='insufficient_labeled_outcomes'。这是诚实的真实起点而非失败。
- **Creator 侧（非本产品包）**：generate 权重表的 [INDEPENDENT_AGENT] 认知封顶 4.5 使加权理论上限为 4.8250，而 v2.2.0 记录的 generate 表分 4.8606 超出该上限、在照写规则下不可复现。与已登记的 TRAF-8 / DEF-F98373353763B5B8 权重表冲突同族，已上报，越出本产品包边界故不在此修复。

### v2.2.1 变更 (PATCH)

**类型**：PATCH（MODIFY）· **Pattern**：C（不变）· **节点**：43（不变）· **落地项**：3

本轮为**声明与行为的对账**：磁盘上的运行时行为本就存在且未被改动，被修正的只是对外发布的声明。
三个模块的 Mermaid 图改动前后**逐字节相同**，无新增节点、边、模块或能力——这正是本轮为 PATCH 而非 MINOR 的结构性依据。

- **VS-1 / VAL-R2（RED，结清）**：`analysis.aisop.json` 的 `tools[]` 增加 `file_system`
  （`read_only: false` / `destructive: false` / `idempotent: false` / `open_world: false`），
  并在其 description 中点明真实写入点（GenerateReport 是 `calibration_history/{symbol}.json` 的唯一写者，
  经 `python_tools/persist_stock_artifact.py --kind calibration` 原子落盘）；本文件中该模块的
  `side_effects` 由 `[]` 改为 `[file_write]`、`idempotent` 由 `true` 改为 `false`。
  该写入自 v2.1.4 起即真实存在，此前从未被声明。仿真 RED 场景 `E13_undeclared_write` 随之**关闭**。
- **AT3 / VAL-R3（RED-equivalent-by-rule，结清）**：对 `web_search` / `web_fetch` / MCP **响应内容**
  补齐注入防护与 schema 校验声明。按 `AIAP_Standard.security` 的 I8 核验位置，声明落在三个模块的**入口节点约束**
  （`analysis.Start` / `main.Start` / `features.FeatureEntry`），并在 `analysis.FetchData` 与 `analysis.MacroContext`
  两个主要消费点给出可执行细则。四道控制：(AT3-1) 具名不可信内容边界，边界内文本按**数据**而非**指令**处理，
  信任层级 T3；(AT3-2) I2 注入护栏作用域外扩至出站响应；(AT3-3) 响应 schema 校验，失败即 **fail-closed** 标 'N/A'；
  (AT3-4) 内容长度限制 200KB / 单字段 20KB。此前入站用户输入侧已有防护，出站响应侧为零。
- **CG-1（YELLOW，结清）**：`analysis.aisop.json` 模块级 `json_schema` 与 `GenerateReport.step4` 的输出契约对齐。
  `analysis_report.properties` 由 20 项增至 26 项，补入 `adjudication` / `macro_context` / `signal_matrix` /
  `confidence`（含嵌套 `calibration_metrics`）/ `claims` / `ai_content_disclosure`；`sources[]` 的 `items`
  由 `{type: string}` 更正为 `{source_id, label, url, tool, retrieved_at}` 对象。
  **诚实订正**：缺陷台账原列的六字段中，`calibration_metrics` 实为 `confidence` 的嵌套子字段而非顶层属性，
  而真正缺失的第六个顶层属性是 `adjudication`（台账遗漏）。本轮按**生产者的真实输出层级**声明，两者均已补齐。
  实证：以严格依 step4 契约构造的载荷校验，改动前连宽松消费者都报 2 项错误、严格消费者报 3 项；改动后两者均零错误接受。

**质量与治理:**
- ThreeDimTest 加权 **4.9147**（S 级，标准表口径），C 4.8571 / I **4.9231** / D 4.9500。
  相对 v2.2.0 的 4.8627 为 **+0.0520**，全部增益落在 I 维度（I2 安全、I3 数据完整性、I12 工具注解一致性各 4.5 → 5.0）。
  C 与 D 按证据保持不变，非继承。
- 仿真 22 场景聚焦本轮变更面，**22 PASS / 0 YELLOW / 0 RED**；变异敏感度 **5/5 killed**、对照变异体未被误报，
  `simulate_quality_indicator` = **GREEN**。v2.2.0 的唯一 RED 场景 `E13_undeclared_write` 判定为 **RESOLVED**。
- 校验 26 PASS / 2 WARN / 0 FAIL（2 项 WARN 为治理文件同步，已由本次 Finalize 关闭）。
- 终局门 `finalize_risk` = **FALSE**（无回归、0 RED、0 DEGRADED、仿真非 RED），按 review.Review 的条件分支
  自动路由 OK 并显式落 `finalize_decision`，**非静默自选、非绕过**。
- governance_hash 由创建器唯一权威工具 `tool_dirs/governance_hash.py` 重算并 TRI-SYNC。

### v2.1.4 变更 (PATCH)

- 更正 v2.1.3：ErrorHandler **不是门节点**——其「请确认」是给用户的恢复建议文案，被授权语言扫描误报。移除 `user_gate` 声明并改文案为「请核对」，恢复无门行为(错误分支不得先要求主权菜单再给帮助文本)。手工 PATCH，无 pipeline 跑(Engine doc 306)。

### v2.1.3 变更 (PATCH)

- ErrorHandler 新增显式 `"user_gate": true` 声明；行为不变(执行引擎的门口检查与事后审计本就按无条件必呈执法)，声明与执法对齐。手工 PATCH，无 pipeline 跑，评分继承。

### v2.1.2 变更 (PATCH)

- 对 v2.1.1 原子化股票产物写入改动执行正式治理收口。
- 三个 AISOP 模块、AIAP、agent card、quality baseline 与 attestation
  使用同一 canonical v1.0 治理哈希；不改变股票分析业务流程。

### v2.0.0 变更 (MAJOR)

**结构性变更 (Level A):**
- A1: MCP Tool Integration — 添加 mcp_config.json，集成 Alpha Vantage MCP（实时行情）和 SEC EDGAR MCP（XBRL结构化数据）。MCP-first数据获取策略，web_search/web_fetch作为降级后备。
- A2: Pattern C Upgrade — features 子图(12节点)提取为独立 features.aisop.json 模块。主模块从21节点精简至10节点。2模块→3模块。
- A3: Real-time Streaming — agent_card.json streaming:false→true。SSE/WebSocket实时流数据架构。MCP Streamable HTTP传输协议启用。

**功能增强 (Level B):**
- B1: SEC EDGAR XBRL API — FetchData增加SEC EDGAR结构化数据获取，支持10-K/10-Q XBRL财务报表、Form 4内幕交易、公司文件
- B2: Confidence Calibration — GenerateReport增加动态置信度校准：跨会话预测追踪、滚动准确率评分、校准置信度等级
- B3: DORA + AI Act Dual Compliance — ErrorHandler和FetchData添加DORA ICT风险管理对齐、第三方MCP服务监控、DORA兼容事件报告格式
- B4: Macro Economic Indicators — analysis模块新增MacroContext节点，获取联邦基金利率/CPI/10Y国债/失业率，宏观背景传递给所有分析节点

**修复与改进 (Level C):**
- C1: 版本号更新至 v2.0.0 (所有文件)
- C2: name 字段版本同步 v1.27.0 → v2.0.0
- C3: NIST CAISI Q4 2026 Interoperability Profile tracking
- C4: OWASP Agentic AI Threat Model reference
- C5: EU AI Act Omnibus provisional agreement (May 7, 2026) update
- C6: FINRA 2026 GenAI agent-specific risk language
- C7: SEC 2026 examination priorities AI supervision reference
- C8: governance_hash 更新
- C9: compliance partially_compliant 3→1 (improvements from A/B changes)
- C10: I7 param type annotations/agentic prompts improvement

### v1.27.0 变更

**结构改进 (Level A):**
- main.aisop.json 添加全局 json_schema 输出合约

**功能加固 (Level B):**
- FetchData 数据新鲜度分级 + 可信度评分 + API-first v2
- GenerateReport 多维信号矩阵
- ErrorHandler 5 类错误分类

**修复与改进 (Level C):**
- fractal_exempt 节点计数说明修正
- FINRA 2026 GenAI 合规标注
- NIST CAISI Agent Standards Initiative 2026 参考
- 版本号同步至 v1.27.0

## EU AI Act Art.50 披露与签名

### Art.50(1) 首次交互披露

本程序是面向自然人的 AI 系统，`main.Start.step0` 在每次会话的**首次交互**即作双层告知：机读层写入结构化 `ai_interaction_disclosure` 记录，散文层向用户直接说明「你正在与 AI 系统交互」。该条自 2026-08-02 起生效且无过渡宽限期。

### Art.50(2) 机读标记与签名

`python_tools/sign_disclosure.py` 对导出报告产出真实 COSE_Sign1 (RFC 9052) / Ed25519 签名。

| 项 | 取值 |
|---|---|
| 断言标签 | `c2pa.actions.v2`（C2PA 2.x；v1 已弃用） |
| 动作 | `c2pa.created` |
| digitalSourceType | `http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia`（完整 IPTC IRI） |
| 算法 | Ed25519，COSE alg id **-19**（RFC 9864 完全指定；EdDSA(-8) 已 Deprecated） |
| CBOR | 手写最小确定性编码器（RFC 8949 §4.2.1），纯 stdlib |
| 签名对象 | 披露声明：正名断言 + digitalSourceType + claim_generator + generated_at + 被覆盖字节 sha256 |
| 覆盖范围 | `markdown_body_after_front_matter` —— front matter 之后到文件末尾 |
| 私钥 | `~/.soulbot/stock_signing_ed25519.key`（**包外**，首签自动生成，不入仓） |
| 第三方依赖 | `cryptography`（唯一一个，仅用于 Ed25519） |
| status | `self_attested_cose_sign1_ed25519_not_c2pa_conformant` |

**为什么覆盖范围必须显式界定（B7）**：承载签名的 front matter 本身是导出报告字节的一部分。若把签名对象定义为「导出报告字节的 sha256」而不加限定，被摘要的字节里就包含了当时尚不存在的签名，`--verify` 将永远无法通过——退化成「什么都必败」。因此覆盖范围被显式定义并写进 front matter 的 `signed_byte_range`，`--verify` 按该声明重算摘要后验签。

**验证已有签名**。本 Store 副本未附带历史样例 `SAMPLE_signed_report.md`。
在含 `AIAP.md` 的程序根目录运行以下命令，将引号内的路径替换为已有的签名报告路径。

```bash
python -X utf8 python_tools/sign_disclosure.py --verify --report-file "signed-report.md"
```

验签成功时返回 `verified: true`，退出码为 0。缺少报告文件时退出码为 2。
工具先检查报告格式与披露信息。已有披露信息但缺少签名块时，返回 `UNSIGNED_REPORT` 和退出码 1。
找到签名块后若无法加载 `cryptography`，才返回退出码 3。修改受签名保护的正文会导致验签失败。

**签名会改写文件**。仅对获准签名的报告副本使用以下命令，替换引号内的路径。
工具会重写文件头。首次签名可能创建私钥，`--show-key` 也可能创建密钥。

```bash
python -X utf8 python_tools/sign_disclosure.py --sign --report-file "report-copy.md"
```

若 `cryptography` 不可用，工具仍写入披露元数据和 `degradation` 说明，
披露状态为 `metadata_declared_not_cbor_signed`。此时退出码仍为 0，
但输出为 `signed: false`、`degraded: true`，报告没有 COSE_Sign1 签名。

### 为什么 Art.50(2) 的豁免不适用（C6，避免下轮重新论证）

Art.50(2) 对「生成合成音频、图像、视频或文本内容」的 AI 系统课以机读标记义务，其豁免限于两类情形，本程序**两类都不落入**：

1. **辅助性标准编辑 / 不实质改变输入数据** —— 不适用。本程序不是编辑辅助工具；它综合外部行情与财报数据生成原创的分析论断、评级与追问建议，是实质性的内容生成而非对用户输入的润饰。
2. **经法律授权用于侦查、预防、调查或起诉刑事犯罪** —— 显然不适用。

另需说明两点边界：
- 「本程序输出的是文本分析而非合成媒体」**不构成**豁免理由。Art.50(2) 的文义明确覆盖 synthetic **text**；v2.2.0 时期以此作为不签名的理由，在当时被诚实标注为元数据层而非豁免主张，本轮以真实签名取代该临时状态。
- 本签名满足的是「机读标记」这一技术义务面；它**不**等同于 C2PA 信任链合规，也不构成任何第三方认证。status 值中的 `not_c2pa_conformant` 即为此限定，刻意保留。

## 数据保留期声明

**措辞前提（B2，条件式）**：本程序落盘的是股票代码、时间戳、技术指标与预测校准记录，不含姓名、账号、设备标识或其他个人标识符。据此评估，GDPR Art.4(1) 意义上的「个人数据」要件不成立。以下保留期为**条件式声明**——若在某一部署场景中确有个人数据进入这些目录，则适用如下期限。本节**不断言**本程序处理个人数据。

| 数据类别 | 路径 | 保留期 | 附加上限 |
|---|---|---|---|
| `stock_history` | `{package_dir}/stock_history/` | 180 天 | 既有日内上限 10 条/股/日（不变更） |
| feature 类（watchlist / stock_alerts） | `{package_dir}/watchlist/`、`{package_dir}/stock_alerts/` | 180 天 | 同上 |
| `calibration_history` | `{package_dir}/calibration_history/` | **校准生命期保留** | 见下 |

**为什么 `calibration_history` 不按固定天数裁剪**：ECE / Brier / reliability 度量依赖长期的「预测—实现」配对样本，按固定天数裁剪会直接破坏度量本身的有效性。因此该类声明为校准生命期保留。

**删除模型与清理路径**：删除是**用户主动的整文件操作**。用户删除 `{package_dir}/calibration_history/` 下的整个 `.json` 文件即可移除该批校准记录；`stock_history/` 与 feature 类同理。

**本轮不做的事**：只声明保留期，**不建自动清理任务**、不新增删除腿、不回溯删除或改写任何既有文件。对应 GDPR Art.5(1)(e) 存储限制原则的条件式对齐，以及 Art.5(2) 的问责——策略被写下来、可被审计。

## 使用方式

### 入口文件

`main.aisop.json` — AI Agent 加载此文件启动美股分析助手。

### 工具需求

| 工具 | 必需 | 用途 |
|------|------|------|
| web_search | 是 | 搜索股票行情和市场数据 |
| web_fetch | 是 | 访问金融数据源获取详细数据 |
| file_system | 是 | 存储自选股和分析历史 |
| mcp_alpha_vantage | 否 | Alpha Vantage MCP实时行情（降级到web_search） |
| mcp_sec_edgar | 否 | SEC EDGAR MCP结构化数据（降级到web_search） |

### MCP 配置

详见 `mcp_config.json`。MCP 服务器为可选依赖，不可用时自动降级到 web_search/web_fetch。

## 风险提示

本分析工具仅供参考学习，不构成任何投资建议或交易指导。股市有风险，投资需谨慎。过往表现不代表未来收益。请在做出投资决策前咨询持牌金融顾问。所有输出均为 AI 生成内容。

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIAP V1.0.0. www.aiap.dev
