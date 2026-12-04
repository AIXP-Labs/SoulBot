# Changelog

本文件遵循 [Keep a Changelog](https://keepachangelog.com/) 体例，版本号遵循语义化版本。

> **历史说明**：本文件由 v2.2.0 的 ReviewFinalize 首次创建。v2.2.0 之前的变更记录保存在
> `AIAP.md` 的「### v{version} 变更」各节中，未回填至此 —— 回填需要重述本次流水线未曾验证过的
> 历史，故保留其原始位置作为权威来源。

## [2.4.0] - 2026-09-29

由 Creator 流水线 `soulbot_aiap_creator_evolution_aiap` 执行的进化轮（非手工发布）。本轮按人类逐项点名的六条指令收紧数据契约声明与两处数值判据，并把历史记录的组装责任从模型下沉到工具。**图结构与节点数零变更**：main 10 / analysis 19 / features 14 = 43 个功能节点，与 v2.3.8 相同。

变更层级分布：**LEVEL_A（结构性）1 项 · LEVEL_B（功能性）3 项 · LEVEL_C（增量）3 项**，合计 **7 个逻辑项**（台账 8 条，其中 B1c 按 `B-CROSS_MODULE_RULE` 并入 B1，不单独占 B 名额）。另有 1 项 LEVEL_B 提案（B4 自动漂移执法）**被拒**，理由是必然新增步骤或规则、越出用户声明的产物边界。

评分口径必须分清两次测量，不得混读：

| 口径 | 测量点 | 加权 | C | I | D |
|---|---|---|---|---|---|
| 改前基线 | Generate1 ThreeDimTest（对象是**改动写入前**的 v2.3.8 盘态） | 4.3029 / A | 3.9857 | 4.4077 | 4.4100 |
| 改后复测 | Generate2 ThreeDimTest（对象是 v2.4.0 产物） | **4.0975 / A / Professional** | 3.7143 | 4.1154 | 4.3900 |

权重 C 0.25 / I 0.45 / D 0.30（`AIAP_Standard.core.aisop.json::dynamic_weights.rules.Professional`）。质量门 GREEN / PASS，标准门限 2.7（余量 1.3975），严格门限亦过（余量 0.4975）。三维同方向下移按语义回归判据为 `NO_YELLOW_TRIGGER`，**只能解读为评者间变异，不得解读为质量事件，也不得解读为质量提升**。

### Changed

- **[LEVEL_A] A1 — 历史记录改由工具确定性组装**（`main.aisop.json` `SaveHistory.step1`/`constraints` + `python_tools/persist_stock_artifact.py`）。模型只提供上游已提交输出的读取结果（或 `{path}` 指针）与少量标量参数，不再逐字段手写整份记录文件。新增 `assemble_from` 载荷形态与 `record_assembly` 回执字段，旧扁平载荷保留。
  沙箱实测 10 个用例：新旧两种载荷产出的记录**除 `timestamp` 外逐字节相同**；6 个负例（两形态混用、未知 `assemble_from` 键、缺 `analysis_report`、缺 `timeframe`、`claim_summary` 缺五键、未知 param）全部 REJECTED。
  不变量按用户边界原样保留：字段集合、`evidence_strength` 五字段原样复制及其工具校验（恰好五键、非负整数、`claims_total` 等于三态之和、`claims_sha256` 为 64 位十六进制）、`fundamental_summary` 字段级缺失与 `field_issues`、原子持久化与回执保证。
  契约影响：`--kind history` 的入参载荷契约变更，实测唯一调用方是 `main.SaveHistory.step1`（analysis 模块 0 处；features 模块 3 处 `--kind history` 出现均为文本引用而非调用）。属内部契约变更，故取 MINOR 而非 MAJOR。
  **原子性要求**：程序文本侧与工具源码侧必须同版落地，任一侧单独发布都会使 `--kind history` 调用失败。

- **[LEVEL_B] B1 — 补写生产者侧键名声明**（`analysis.FetchData.step4`、`analysis.TechnicalAnalysis.step6`）。改前实测：`market_data` 有 **13 个节点**在 `Required` 中声明消费、生产声明 **0 处**；`technical_results` 有 **1 个节点**声明消费、生产声明 **0 处**——合计 14 处消费对 0 处生产，正是 `MF28b(a)` 所禁形态。现分别写明 `market_data` 装什么（价格/涨跌幅/成交量/52 周高低、技术与基本面与 ETF 与期权与社媒五类、SEC EDGAR XBRL，以及各项 freshness tier 与来源标注）与 `technical_results` 装什么（MA 趋势、RSI、MACD、布林带宽/%B/squeeze、VWAP 及其信号、技术评级；1W 简化模式下未计算项标 `insufficient_data`）。

- **[LEVEL_B] B1c — `analysis_report` 生产者回指**（`analysis.GenerateReport.step1`，并入 B1 计数）。本项在交通灯判定中是唯一 RED：生产者在 `analysis`、消费者全在 `main`，属跨模块数据契约。经人类门 `q005-c2536fdb` 选项 2「只补回指、不动 step4」裁决后限定落地：step1 正文只加一句回指，点明本节点固定输出 `analysis_report`、其装载内容以 step4 既有 OUTPUT CONTRACT 为唯一定义。
  **消费者点全 4 个**：`SaveHistory` / `SmartFollowUp` / `ExportReport` / `GenerateExport`——用户指令点名前三个，第四个 `GenerateExport` 是本轮实测出的；不点全则仍留一处未声明的消费。`step4` 正文长度改前改后同为 7,060 字符。

- **[LEVEL_B] B2 — 样本不足时停用滚动准确率校准**（`analysis.GenerateReport.step2 (d)`）。该股票已标注样本数低于校准度量的 `activation_floor`(20) 时，不按滚动准确率调整，`rolling_accuracy_weight` 取默认 **1.0**，并在报告中写明样本不足。与 `step2_5` 的 LABEL GATE 及 `step4` 的 AUTO-B11 共用同一 `activation_floor` 判据，三处口径合一。
  **行为变更（数值可见）**：样本不足时的 calibrated confidence 不再被滚动准确率上调或下调，同输入下显示值可能与 v2.3.8 不同。**历史已存记录不重算。**

- **[LEVEL_B] B3 — 置信度分档改为左闭右开**（`analysis.GenerateReport.step2 (e)`）：Very High `x >= 0.85`；High `0.7 <= x < 0.85`；Moderate `0.5 <= x < 0.7`；Low `0.3 <= x < 0.5`；Very Low `x < 0.3`。
  影响面：仅 `0.85 / 0.7 / 0.5 / 0.3` 四个边界值的显示归属变更（此前同属相邻两档，此后各归唯一一档，取较高档）。**不改变任何分数的计算方式。**

- **[LEVEL_C] C1 — `Required:` 一行只列字段名**（`analysis.GenerateReport.step1`）：现为 `stock_symbol, analysis_type`；「至少一个已执行分析节点的已提交输出可读」这一前提按原意写进该步正文（正文的 `COMMITTED_ANALYSIS_INPUTS` 段已承载同一语义），不再放在 Required 列表里。

- **[LEVEL_C] C2 — 宏观维度只作背景**（`analysis.SynthesisCheck.step2`）：写明 `macro_context` 不作为参与维度计入 `scores` / `spread` / `participating` / `absent`（维持现行做法，行为 delta 为零）。
  **严格限定在裁决打分侧**：`GenerateReport.step2` 的 `MULTI-DIMENSIONAL SIGNAL MATRIX` 原文（`including macro_context if available`）一字未动，macro 继续参与信号一致率与 `SIGNAL_DIVERGENCE_WARNING` 的计算。写成笼统的「macro 只作背景」会与该原文直接冲突并越出用户边界，故未如此措辞。

- **[LEVEL_C] C4 — VERSION NAME SYNC 2.3.8 → 2.4.0**：`version` 字段与 `name` 内嵌版本串同步，磁盘实测落点 **24 处**（3 模块 version+name 6 + `analysis` User-Agent 2 + `agent_card.json` 4 + `AIAP.md` 5 + 派生披露串 7），比 EvolveStep 给出的 17 处基线多 **7 处**。多出的 7 处为 `main`/`features` 的 `ai_content_disclosure_template` 中 `c2pa_software_agent` 与 `claim_generator` 各 2、`main.Start.step0` 的 `system_identity` 1、`main.GenerateExport.step1_5` 的同族两键 2——每一处都自带「禁止在此独立钉版」的自述约束，漏改即造成本项要防的版本身份失配。
  写后回读 `2.3.8` 残留 **0**，`name_version_sync_verified = true`。派生引用审计复核：12 处 `SoulBot-StockAnalyzer/x.y.z` 派生披露串全部为 2.4.0，失配 **0**；`AIAP.md` 的 `SoulBot-StockAnalyzer/2.3.0` 与 `quality_baseline.evolution_history` 的历史字面量按 SCOPE GUARD 未动。

### Unchanged（按用户声明的产物边界冻结）

- 历史记录的字段集合、`evidence_strength` 五字段原样复制、`fundamental_summary` 字段级缺失与 `field_issues`、原子持久化与回执保证 —— 只换组装责任方，不换契约。
- 除第 4–6 项外的分析方法、来源核验规则、报告正文与风险披露。
- 其余节点、图结构与历史数据。`ModifyStep` 本轮 `items_fixed = 0` / `items_skipped = 7`，草稿零改动通过。

### Verification

- **ValidateStep**：24 项检查 15 PASS / 3 YELLOW / 1 RED / 4 N-A，`verdict = PASS_WITH_FINDINGS`，`blocking = false`。ASSERT Required 覆盖 **31/43 = 72.1%**（12 YELLOW / 0 RED）。
- **SimulateStep**：160 场景，112 PASS / 45 YELLOW / 3 RED / **0 FAIL**；节点与路径结构覆盖 **46/46 = 100%**，`dead_nodes = 0`；按结果计通过率 70.0%，风险加权覆盖 75.33%。3 条 RED 的 `result_original` 全为 `BLOCKED`（场景在目标上不可判定），**没有一条是执行失败**。
- **PostSimulateGate**：`decision = YELLOW`（advisory），`gate_triggered = false`，`simulate_quality_indicator = YELLOW`，回归判定 `NOT_COMPARABLE`。
- **NihilDensityStep**：3 文件全 YELLOW（0 GREEN / 0 RED），聚合虚无密度 **12.47%**，`status = REPORT`，`chars_removed = 0`（仅建议，未删）。`trend = BASELINE_RESET`、`cross_cycle_comparable = false`——**「无回归」来自 GH 规则集换版豁免，不是真实的无回归**；原始比率分别上升 3.42× / 1.38× / 1.42×，豁免下周期失效。
- **Research**：Research1 verified 8、Research2 verified 8（程序口径；引擎口径 `source_verified = 0`，findings 全部 unverified）、Research3 verified 3（引擎口径）/ 7（程序口径），两口径并列披露不取高者。ProtocolAlign 执行 6 次网络检索（下限 3），`search_gate = PASS`。
- **数据契约（本轮新增核验）**：3 个模块均已声明完整 `json_schema`，0 个模块携带 `data_contracts` 小节，故 `schemas_generated = 0`（无可推断且缺失的 schema）。以磁盘上 **7 份真实产出记录**（6 份 `stock_history`，跨 2026-07-25 至 2026-09-29；1 份 `feature_history`）反向校验既有声明：34 条路径相符、**27 条不符**，全部标 YELLOW 且**均为承接自更早版本的既有漂移，非本轮引入**。不符分两类：(a) 实际数据多出 20 个未声明字段（集中在 `fundamental_summary`，如 `forward_pe` / `peg` / `roe` / `free_cash_flow_usd_b` 等，以及 `macro_context.cpi_core_yoy`、`confidence.rolling_accuracy_weight`）；(b) 7 处类型不符（早期记录把 `technical_summary` / `fundamental_summary` / `adjudication` / `confidence` 存为字符串而 schema 声明为 object，`macro_context.fed_rate` 声明 number 实为 string）。**本轮只标记不修改**——修改 schema 会越出用户「其余节点不动」的边界。

### Known limitations（本轮不结清）

1. **RED-1 未声明的代码执行面**（自 v2.3.7 登记）：承重持久化与 COSE_Sign1 披露签名跑在 `AIAP.md` permissions 未声明的代码执行能力上（9 处 `python_tools/*.py` 调用），而权限块只有 `file_system + network`。**本轮 A1 把历史记录组装下沉到 `persist_stock_artifact.py`，实际拓宽了该缺口**；人类门 `q009-5981a262` 选项 1 在知悉此代价的前提下放行。
2. **RED-2 MF 聚合 traffic = RED**：ThreeDimTest@Generate2 的 24 条 MF 中 16 PASS / 6 YELLOW / **1 RED**（MF25）/ 1 N-A，按「任一 MF RED → traffic RED」触发。注意这与本轮**改动分类**交通灯（4 GREEN / 3 YELLOW / **0 RED**）是两把不同的尺子，质量门的 GREEN **未吸收**包状态的 RED。
3. **RED-3 `analysis` 节点数越阈值而 `sub_mermaid` 缺席**：子判据 `c5 = 2.0`，首次跌破 3.0。分解提案已落盘（`work:G1.sub_mermaid_proposal.json`）并呈交人类，QualityGate 建议 `decline_decomposition`，管线已走 decline 路线；提案自述应归属专门一轮，且图分解明确落在用户「图结构不动」的边界之外。
4. **`mcp_config.json` 仍为 2.3.4**：按 `do_not_touch` 未动，与包版本的分歧因本次升版由 4 个版本扩大到 **5 个版本**（IND-4），不在本轮指令边界内。
5. **`python_tools/persist_stock_artifact.py` 不带任何版本常量**（姊妹工具 `sign_disclosure.py` 有 `TOOL_VERSION`），故其版本身份无从声明也无从核验。本轮不新增该常量，如实记录这一不对称。
6. **`AIAP.md` 的 `author` 与 `identity.publisher` 仍为空**，执行方不代填。
7. **遥测多项指标的「正常」读数来自零采集**：`bottleneck_stage = null`、`timing_anomalies = 0` 均因无任何环节采集耗时数据（9 份历史基线无一携带 `stage_timings`），是「无数据可判」而非「已判定无异常」。本轮真实执行故障另有 5 次 / 85 节点 = **5.88%**，全部已恢复，不得被那个 0 覆盖。
8. **评分轨迹 `declining` 不可读作质量趋势**：6 个带分版本只有 2 个不同值（4.8495 / 4.2852）且 `measured = true` 被逐版继承，回归斜率 −0.128983 描述的是复制传播。CompileReport、PostSimulateGate、TrendAnalysis 三处独立判为 `NOT_COMPARABLE`。
9. **2 个 DEGRADED 节点**：`PipelineEntry/pipeline.Generate2`（过程捕获覆盖，人类门 `q010-c15bd7b3`）。`Generate1/generate.ApplyFixes` 的 7 份过程捕获中 **5 份原始字节永久不可恢复**（含一次真实写盘操作与 A1 工具端到端测试的捕获）；重捕已在不冲突路径完成、业务结论逐项复现零变化，但**任何对本轮运行缓存做完整性校验的工具都会把该节点判为被篡改，且该判定是正确的**。此项不影响 v2.4.0 的包内容。
10. **`os.replace` 之后的目录 fsync 在 Windows 上不可达**（TRAF-7 / QF-3，`DEF-5703F7AFBEB3E51C`）：A1 的新组装路径继承该限制，回执措辞未比 v2.1.1 更强。

### Human decisions

本轮共 **1 道终局主权门**外加多道过程门，均由人类实答，无一自动通过：

- `q019-fa89e793` **终局定版**：`finalize_risk = TRUE`（MF 聚合 RED / 2 个 DEGRADED 节点 / `quality_regression_signal = true` 三项触发），人类选 **1 确认定版（OK）**，路由 `ChangelogGenerate`。定版是本轮**第一次**对目标包的实质写入——此前全程 0 字节写入。
- `q005-c2536fdb` B1c 落地形态限定（只补回指、不动 step4）· `q007-d02951be` 授权恢复并重写 `AIAP.md` 被误改名的小节 · `q009-5981a262` 知悉 RED-1 被拓宽后放行 · `q010-c15bd7b3` 捕获覆盖后继续推进并要求重捕 · `q011-ce353464` 拒绝本轮图分解 · `q013-98f049aa` 虚无密度仅报告不删改。

### Finalize 收口（ReviewFinalize 写入，晚于上方条目的撰写时点）

- **终局主权门 `q020-d8eacf4f`**：QRG2 累积漂移在「最近 3 个基线」的四种读法下给出相反结论（对三测量点均值 −0.5856 判 RED、对窗口最早值 −0.8172 判 RED、对最近一次真实测量 4.2852 判 −0.1877 YELLOW、字面最近 3 版不可计算）。人类选 **1，按读法 C 继续定版（override RED）**，理由是 RED 的两种读法跨越了 v2.3.7 的测量口径断点。本轮治理写入由此授权。
- **P23 延迟分数对账**：Generate2 按规则把 D6 / D10 固定为 4.5 并标 `deferred=true`；ReviewFinalize 在 TRI-SYNC 之后对现盘重测，得 D6 = 4.7、D10 = 4.4，D 均值 4.39 → 4.40，**最终加权 4.0975 → 4.1005 / A**。Generate2 同时记录了一条诚实说明：本轮治理文件在它测量时**已经**是 2.4.0，P23 的前提不成立，4.5 占位是规则强制的失真而非中性保持；两侧都照规则原文执行。
- **governance_hash**：`86f9f209…` → `2a899ec568acfab5da5773c0362b5a8a4039285b42b0d193930330f1905ababd`（canonical v1.0），AIAP.md / agent_card.json / quality_baseline.json 三载体回读 3/3 PASS。旧值是对 v2.3.8 模块字节计算的，已不再证明其所指内容。
- **attestation_chain**：长度 11 → 12，previous_chain 2.3.8；同一工具 `--verify-only` 独立复核零失败。
- **AIAP.md**：消费 `SD2` 准备件重写 v2.4.0 小节（补入 4.0975 改后读数与三条未闭合 RED 警示），并换入 SaveDraft 备妥的模块描述表。
- **本轮未闭合**：MF 聚合 RED（MF25）、`c5 = 2.0`（analysis 越阈值而 `sub_mermaid` 缺席，本包测量史上首次子判据跌破 3.0）、MF36(a) 未声明的代码执行面（被本轮 A1 拓宽）。三项均随发布带走，定版是被授权的，不是干净的。


## [2.3.8] - 2026-09-27

### Fixed

- 报告入口采用已提交分析输出，不再依赖未统一声明的 analysis_results 聚合字段。
- PE 等单字段缺失/冲突仅置空该字段，保留其它基本面及 field_issues；同步模块 schema、上游说明、主模块验证和历史保存。
- 新签报告和模块身份同步为 2.3.8；旧报告、签名、历史记录不改。

### Verification

- codex/54：候选 24 passed，既有股票测试 17 passed，引擎 1706 passed / 3 skipped。部署前另跑发布定向测试及治理/attestation 权威校验，证据位于该文档 deployment 目录。
- 手工 PATCH，不冒充 Creator 管线；ThreeDimTest 未重测，4.2852/A 是 v2.3.7 历史测量。自然 Web 验收待执行。
- attestation 工具的旧管线 ID、finalized_at 和历史叙述仍保留，不能作为本次手工发布的质量测量来源。

## [2.3.7] - 2026-09-23

版本身份字段对齐轮。本轮只改版本身份常量及其派生方式的声明；业务步骤、规则、门、评分逻辑、历史记录与 intent 逐键未动。

变更层级分布：LEVEL_A（结构性）0 项 · LEVEL_B（功能性）3 项 · LEVEL_C（增量）5 项。合计 8 个逻辑项，落到 23 个身份站点；10 个史料站点按用户第 3 条冻结未动。

### Changed

- **[LEVEL_B] B1 — `main.aisop.json` `Start.step0(a)` 的 `ai_interaction_disclosure.system_identity` 改为由包版本单源派生**：入场值硬编码为「美股分析助手 v2.3.0 (SoulBot-StockAnalyzer)」，落为「美股分析助手 v2.3.7 (SoulBot-StockAnalyzer)」，并就地写明权威来源为本文件 `system.name` / `system.version`、禁止在此独立钉版。
  诚实限定：AISOP 程序是静态 JSON，没有运行时插值。「单源派生」在本轮的落地形态是「字面值 + 权威来源声明」，**不产生可执行的自动同步**。真正的自动漂移执法是 B4，B4 因必然新增步骤或规则而越出用户产物边界，本轮未采纳。
  正当性限定：本项是程序自证一致性，不是法规义务。EU AI Act Art.50(1) 只要求告知「正在与 AI 交互」，并不要求披露系统版本号；是本程序自愿把 `system_identity` 放进披露对象，写错版本即自伤准确性。

- **[LEVEL_B] B2 — 10 处 `SoulBot-StockAnalyzer/<版本>` 声明站点收敛到单一声明来源并同步到 2.3.7**：跨 `main.aisop.json`(L480/481、L567 两处)、`analysis.aisop.json`(L913 两处)、`features.aisop.json`(L315/316)、`agent_card.json`(L337/338) 四个文件的 `c2pa_software_agent` 与 `claim_generator`，由 `main.aisop.json` 的 `ai_content_disclosure_template` 单点声明为权威来源。
  按 B-CROSS_MODULE_RULE 计为 1 项：单独回退任一文件都会重新制造本项要消除的分歧，各文件 diff 不可独立回退。
  诚实限定：这 10 处入场时已一致为 2.3.6，「值同步」部分本身入场即无操作；是因为人类在 q002-b396d997 选择升版到 2.3.7，这 10 处才真正需要改动。本项的长期收益在派生方式，不在本轮的数字。

- **[LEVEL_C] C1 — `main.aisop.json` L125 `mcp_config` 只读镜像块 `mirrored_version`: 2.3.5 → 2.3.4**：目标值是 **2.3.4 而非 2.3.7**，这是全轮唯一一处不随包版本走的版本字段。权威值即单一真源 `mcp_config.json` 的 `version=2.3.4`，依据是该块自己声明的 `mirror_policy`：「mcp_config.json is the single source of truth; on any conflict, mcp_config.json wins and this mirror is the stale side」。`mcp_config.json` 三处（L3/L4/L124）本轮一律未动。

- **[LEVEL_C] C2 — `agent_card.json` L3 `description` 自述 v2.3.5 → v2.3.7**（散文自述落后部分；同文件 L4 `version` 由 C4 推进）。

- **[LEVEL_C] C3 — `AIAP.md` L13 `summary` 自述 v2.3.5 → v2.3.7**（散文自述落后部分；同文件 L10 `version` 由 C4 推进）。

- **[LEVEL_C] C4 — VERSION NAME SYNC（强制激活）：`version` 字段与 `name` 内嵌版本串同步推进到 2.3.7**，覆盖 9 个站点：`main.aisop.json` L10/L11、`analysis.aisop.json` L10/L11、`features.aisop.json` L10/L11、`agent_card.json` L4、`quality_baseline.json` L3、`AIAP.md` L10。写后逐文件回读核验 `name` 内含新版本，不符即 FAIL。

### Fixed

- **[LEVEL_B] B5 — `python_tools/sign_disclosure.py` 的 `TOOL_VERSION` 与 `CLAIM_GENERATOR` 由 2.3.4 对齐到 2.3.7（L96/L98）**。这是本轮唯一跨越「声明面 → 产物面」的变更，也是历次「全站同步」宣称却从未做到的一处。
  缺陷的磁盘实证：`GenerateExport.step1_6` 调用签名工具时不传 `--claim-generator`，因此工具内常量就是每份签名报告实际写入 COSE_Sign1 载荷的值。已导出报告 `stock_reports/AVGO_2026-09-21.md`、`AVGO_2026-09-22.md`、`GOOG_2026-09-20.md` 的 front matter 实际携带 `SoulBot-StockAnalyzer/2.3.4`，`META_2026-08-27.md` 携带 2.3.1，而同期模块声明为 2.3.6——声明与实物的不一致已被签名固化进产物。
  记录准确性发现：`AIAP.md` L201(v2.3.6) 与 L216(v2.3.1) 称 `claim_generator` 家族「同步 / 全站同步」，`quality_baseline.json` L307 把该家族明确定义为包含本工具的两个常量；磁盘实测该工具当时停在 2.3.4，故这两条历史陈述可核验为**不成立**。本轮据实记录但按用户第 3 条不改写历史条目。
  兼容性已实证：既有已签名报告不会验签失败。`do_verify` 从 front matter 内嵌的 `cose_sign1` 解出 payload_map 比对正文摘要，全程不与工具内常量比较。对 `python_tools/testdata/SAMPLE_signed_report.md`（载荷内 2.3.1）在常量 2.3.4 下执行 `--verify` 得 `verified=true`、`exit=0`，常量与载荷差两个版本仍通过，二者解耦。B5 对既有产物零破坏，只改变此后新签报告所携带的值。

### Unchanged (按用户第 3 条冻结)

- 10 个史料站点一字未动：`analysis.aisop.json` L911/L913 的沿革标签、`main.aisop.json` L567 的 v2.3.0/v2.1.0 标签、`quality_baseline.json` L1061 的 "v2.3.6" 历史键、`AIAP.md` L197/L201/L240、`CHANGELOG.md` L9/L123、`python_tools/persist_stock_artifact.py` L673 的注释标签。
- 冻结纪律的必要性：实测 26 行**同时承载身份 token 与历史 token**，对 2.3.6 作行级或文件级全局替换必然篡改历史陈述，故全程逐站点定点替换，禁用 sed 式全局替换。
- `stock_reports/` 既有已签名产物冻结，本轮不回改历史产物。
- `python_tools/testdata/SAMPLE_signed_report.md` 载荷停在 2.3.1，建议不重签：该样张用途是验证验签闭环成立，今天仍 `verified=true`，功能完好；重签会改变产物字节并需私钥参与，收益仅为观感一致。

### Known limitations (本轮不结清)

- **同型漏更的复发模式未终结**。历史复发规律是「『全站同步』的声明反复超出实际覆盖范围——每轮都自称同步完毕，每轮都漏站点」，本轮入场实测一致率 10/13。采纳 B1+B2 只让漏更更容易被人眼发现，**不得写成「已根治」**；自动执法属 B4，越界未采纳，下一轮仍需人工纪律维持。
- 版本身份的两条数据链（声明链：`system.version`/`name` → `agent_card` → 各模块 agent 串，纯文本无运行时读取；产物链：`sign_disclosure.py` 常量 → COSE_Sign1 载荷 → `stock_reports/*.md`）本轮同时钉到 2.3.7，但**二者之间不建立自动同步**。
- 三项 RED 中两项本轮不可闭合：MF36(a) 未声明的代码执行面（9 处 `python_tools/` 调用而权限块只有 `file_system + network`，缺 `shell` / `code_execution`），以及 C5 `analysis` 19 节点未作 `sub_mermaid` 可行性分解。两者的修复都必然越出「只动版本身份字段」的产物边界。
- 包根目录游离文件 `$OUT`（1,331 字节，PowerShell 重定向产物）未处置——处置未获授权。
- `AIAP.md` 的 `author` 与 `identity.publisher` 仍为空字符串，等待用户署名；执行方不代填。

## [2.3.6] - 2026-09-10

### Fixed
- `persist_stock_artifact.py --kind claim-summary` now returns `ledger_path`, `ledger_bytes` and `ledger_sha256` inside `claim_summary` as well (top-level copies kept), and analysis.GenerateReport step2_6 (i) / step4 name exactly the twelve keys of that object: `output.claim_summary` is the tool object verbatim, `ledger_path` also goes to `evidence.artifacts`. Motivation: production GLD (cache/9) put the ledger fields at the output top level and TSLA (cache/10) dropped `ids_by_verification` / `statistics_markdown_*` (04 series doc 41 §4/§7.6).
- `runtime.timeout_seconds` 180 -> 3600: v7 production runs take 30–60 minutes; the value is a whole-execution advisory (AIAP §19, RUN_TIMEOUT_ADVISORY), not a node budget.

### Verification
- Offline claim-summary round trip on the staged copy (12 keys, ledger archived, sha256 re-computed), JSON validity, node/function sets unchanged, governance TRI-SYNC. Not a Creator pipeline run; no market run.

## [2.3.5] - 2026-09-09

### Changed
- analysis.GenerateReport now derives claim counts mechanically with `persist_stock_artifact.py --kind claim-summary` and writes the complete user-facing report once into its own `user_messages[0]` (single source).
- main.DelegateAnalysis no longer rewrites the report; it validates, carries macro context read-only, and adds an explicitly labelled supplement only when the sub-report is incomplete. Router.summary references the sub-report via report_parts.
- main.SaveHistory records `evidence_strength` copied from GenerateReport `claim_summary` (five fields, tool-validated); prose-transcribed digits are rejected.

- `claim-summary` archives the ledger itself into `claim_ledger/` (append-only, atomic, single writer) and returns its path and sha, so counts remain re-computable without the model copying claims[] into output (F-A1-1).

### Verification
- 04 series doc 33 (isolated candidate; production cache/6 count drift 12/6/12 vs 11/8/11 is the motivating defect). Not a Creator pipeline run.

## [2.3.4] - 2026-09-04

### Fixed
- Protect HTML injection examples with Markdown inline-code delimiters in main, analysis and features. Security requirements, workflow topology, tools and analysis behavior are unchanged.
- Synchronize release identifiers; retain prior reports, signatures, predictions and quality scores as historical evidence.

### Verification
- Document 421 records source-diff, governance, mirror, regression and Chrome rendering evidence. This is a manual wording PATCH, not a new Creator pipeline or a fresh market-analysis run.
- Flat attestation provenance retains historical timestamps/run identifiers under the existing authority tool; those values are not evidence of this release's time or executor.

## [2.3.3] - 2026-09-01

### Fixed
- Raise the active calibration ledger ceiling from 10 KiB to 64 KiB while retaining the trusted 64 KiB input bound.
- Preserve verbose `predicted_rating` evidence in deterministic package-local gzip archives, with concise active summaries and cryptographic references.
- Reject rewrites of prior prediction inputs while permitting outcome labeling, and reopen tool-produced ledgers under the same 64 KiB limit.

### Verification
- Capacity, lossless round-trip, prior-evidence immutability, timeout integration, governance, mirror parity, and full tests are recorded in document 372.

## [2.3.2] - 2026-09-01

### Fixed
- Replace the obsolete universal 60-second delegation statement with mode-aware observation budgets and explicit `NOT_EVALUATED` honesty rules.
- Require timestamped price evidence before calling a value current or real-time.
- Preserve unresolved ETF flow conflicts and exclude them from rating, signal, and confidence inputs.

### Verification
- Evidence authority, timeout wording, artifact persistence, and governed JSON tests pass; historical signed reports remain immutable 2.3.1 artifacts.

## [2.3.1] - 2026-08-27

**类型**：PATCH（手工措辞对账，无流水线跑）· **Pattern**：C（不变）· **节点**：43（不变）· **落地项**：2

**质量分**：承自 v2.3.0（ThreeDimTest 加权 **4.8495**，S 级）——手工补丁不重测，如实记为未测量。

> 本轮为**合规措辞对账**，零行为变更。事实口径：EU AI Act Art.50(2) 自 **2026-08-02** 起适用；
> 2026-12-02 仅为 08-02 前已投放市场系统的窄口宽限期。

### Fixed
- **F.reg6** — 活面 16 处「2026-12-02 无条件截止日」措辞全部更正：字段
  `art50_2_machine_readable_watermark_deadline: "2026-12-02"` 改名换值为
  `art50_2_in_force_since: "2026-08-02"`（schema const ×2、模板、工具常量、内联与散文同步；
  该字段不在 COSE 载荷与 signed_byte_range 内，零签名失效）。历史发布章节按「记录不改」保留原文。
- **F.reg5** — analysis.aisop.json 两处旧「未做真实 CBOR 加密签名」散文（schema description 与
  GenerateReport.step4 尾注，台账原误标为 constraints）更正为 COSE_Sign1/Ed25519 自证签名现状，
  step4 的 status 钉法对齐双值 enum。
- **C1 家族** — claim_generator / c2pa_software_agent / mcp_config 三处 / 工具
  `TOOL_VERSION`/`CLAIM_GENERATOR` 全站同步 2.3.1；C4 样张用修后工具重签（顺带验证签名闭环）。

### Verification
- 全部替换逐条计数断言；governance_hash TRI-SYNC 重算三载体 PASS；attestation 链 5→6；
  样张 `--verify` 回读通过；全量测试见 Engine doc 337。

## [2.3.0] - 2026-08-27

**类型**：MINOR（EVOLVE）· **Pattern**：C（不变）· **节点**：43（不变）· **落地项**：19（A 2 / B 9 / C 8）

**质量分**：ThreeDimTest 加权 **4.8495**（S 级，标准表 C 0.25 / I 0.45 / D 0.30），
分维 C 4.7857 / I 4.8846 / D 4.85。相对 v2.2.1 的 4.9147 为 **-0.0652**。

> 本轮把前两版的**声明**推进成**可核验的真话**：v2.2.0 落机读 Art.50(2) 标记，v2.2.1 做声明与行为对账，
> v2.3.0 产出真实的 COSE_Sign1/Ed25519 自证签名。三个版本沿同一条轴加深。
> 负加权差已在终局门前逐项披露，人类在 Refine 与 Rollback 两选项全程开放的前提下选择定版；
> **答复关的是门，不是风险**——两个 DEGRADED 节点与负差都原样留在记录里。

### Added

- **A1 真实签名工具** — 新增 `python_tools/sign_disclosure.py`：COSE_Sign1（RFC 9052，CBOR tag 18）+ Ed25519。
  CBOR 为**手写最小确定性编码器**（RFC 8949 §4.2.1 按编码字节排序），纯 stdlib；Ed25519 依赖 `cryptography`，
  为**唯一第三方依赖**并在工具头部诚实声明。提供 `--verify` 回读验签（篡改必败）。
  私钥落**包外** `~/.soulbot/stock_signing_ed25519.key`，首签自动生成（`O_CREAT|O_EXCL`），不入仓。
  **诚实降级**：`cryptography` 缺席时不假签、status 保旧值并附 `degradation` 说明原因。
- **B1 Art.50(1) 首次交互 AI 披露** — `main.Start` 增加机读 + 散文双层披露。
- **B2 GDPR 保留期显式声明** — 采**条件式措辞**，不断言本程序处理个人数据：
  `stock_history` 与 feature 类 180 天（既有日内 10 条/股/日上限不变）；
  `calibration_history` 声明**校准生命期保留**（按固定天数裁剪会直接破坏 ECE/Brier 度量本身的有效性），
  删除模型为用户主动的整文件操作并文档化清理路径。**只声明，不建自动清理**。
- **C4/C5** — 合成导出报告夹具供 `--verify` 验收；`cryptography` 依赖机读声明并保住降级路径可测。

### Changed

- **A2 status 正名** — `metadata_declared_not_cbor_signed` → `self_attested_cose_sign1_ed25519_not_c2pa_conformant`。
  把「这不是 C2PA 信任链合规」写进**值本身**，使只读 status 的消费者不会误判。
  该字段由 const 改为 **enum**（两个取值都是合法终态）：把 const 钉死为单值会使降级路径反而不合规，等于逼迫程序作虚假声明。
- **B3/B5 C2PA 断言正名** — 非规范的 `c2pa.ai_generated` → `c2pa.actions.v2` + `c2pa.created`，并补 `softwareAgent`。
- **B4 完整 IPTC IRI** — 裸标记 `trainedAlgorithmicMedia` → `http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia`。
- **B6 完全指定的 Ed25519(-19)** — 取 RFC 9864 的 Ed25519(-19)，而非 IANA 注册表已标 Deprecated 的多态 EdDSA(-8)。
- **B7 签名覆盖字节范围显式界定** — 承载签名的 front matter 本身是报告字节的一部分；
  若签名对象定义为「整份报告字节的 sha256」则验签**必然自指失败**。
  覆盖范围界定为 `markdown_body_after_front_matter` 并写入 front matter 的 `signed_byte_range`。
- **B8/B9 mcp_config** — 协议版本断言由候选版更新为 2026-07-28 起的正式稳定版并如实改写结句；版本、description 与
  `servers[sec_edgar].headers.User-Agent` 三处由 2.2.0 同步至 2.3.0。
- **C1/C8** — `claim_generator` 同步至 `SoulBot-StockAnalyzer/2.3.0`；
  订正 `agent_card.safety_card.limitations` 的包内写入边界声明——A1 的密钥落点在包外且不经
  `persist_stock_artifact.py`，不订正则接受 A1 的同时该声明即刻变为不实陈述。

### Fixed

- **VAL-R1 / VAL-R2（两条 RED，同根）—— v2.2.1 台账正账**。v2.2.1 发布时既没有写入
  `evolution_history` 条目，也没有推进 attestation 链，导致 `evolution_history` 键止于 v2.2.0、
  而 `attestation_chain` 冻结在 v2.2.0 落后三个载体一个版本。本轮：
  - **C2** 从 `.evolution_snapshot/v2.2.1/`（meta.json + 快照内 quality_baseline.json）与 `CHANGELOG.md [2.2.1]`
    三处磁盘物证转录补记 v2.2.1 条目，每个数值均有出处，非重新推算；
  - **C3** 经唯一权威工具 `attestation_advance.py` **分两跳**推进 `2.2.0 → 2.2.1 → 2.3.0`，**全程无跳版**；
  - `governance_hash.py` 重算 canonical v1.0 哈希 `c70d5ad3…` 并 TRI-SYNC 三载体，
    QUAD-SYNC 由 3/4 补齐为 **4/4**，两个工具的 `--verify-only` 检测器独立复跑均已 exit 0。

### Notes

- **P23 延后维度重测**：Generate2 交出 4.8195，其中 D6(VERSION SYNC) 与 D10(DESCRIPTION) 被机读标记
  `deferred=true` 取中性占位 4.5。治理文件落盘后重评为 5.0/5.0，D 维 4.75 → 4.85，最终 **4.8495**。
  ReviewPresent 事前投影 4.8495，实测**逐位相同**（EXACT_MATCH，0 偏差），为连续第二轮精确命中。
- **两个 DEGRADED 原样在册**：ValidateStep（2 条 RED 已由本节点结清，2 条 compliance GAP 未结）
  与 ObservabilityStep（声明的 `version_history_dir` 盘上为空，历史实际从 `.evolution_snapshot/` 载入——
  意图等价的替代，如实标 DEGRADED）。
- **人类明示不修、原样携带**：**F.reg5**（`analysis.aisop.json` 两处陈旧「未做真实 CBOR 签名」措辞与实发 status
  自相矛盾）曾作为门上选项 2「先修再定版」逐字呈报，人类选择选项 1「定版」，故登记进 `deferred_advisories` 而不静默修改；
  **F.reg6**（全包 13 处把 2026-12-02 当作 Art.50(2) **无条件**截止日，实际该条自 2026-08-02 已适用、
  2026-12-02 仅为 2026-08-02 前已投放市场系统的窄口宽限期）属 **LEVEL_A 需人裁**，未自我授权修改，
  已列为下一轮方向表首项。
- **签名声明的诚实限定**：本签名**不接入任何 C2PA 信任列表或证书链**，只证明完整性与密钥连续性。
  Research3 以自写 RFC 8949 解码器 + 直连 `cryptography` 独立重建 `Sig_structure` 验证通过，篡改一字节后验签正确失败。
- 包内至今**零份真实导出报告**，签名路径的端到端证据仅来自合成夹具（C4）；已列入下一轮 `features_pending_verification`。

## [2.2.1] - 2026-08-26

**类型**：PATCH（MODIFY）· **Pattern**：C（不变）· **节点**：43（不变）· **落地项**：3

**质量分**：ThreeDimTest 加权 **4.9147**（S 级，标准表 C 0.25 / I 0.45 / D 0.30），
分维 C 4.8571 / I **4.9231** / D 4.9500。相对 v2.2.0 的 4.8627 为 **+0.0520**。

> 本轮是**声明与行为的对账**：磁盘上的运行时行为本就存在且未被改动，被修正的只是对外发布的声明。
> 三个模块的 Mermaid 图改动前后逐字节相同，无新增节点 / 边 / 模块 / 能力——这是本轮取 PATCH 而非 MINOR 的
> 结构性依据。全部质量增益落在 I 维度；C 与 D 按证据保持不变，非继承。

### Fixed

- **VS-1 / VAL-R2**（RED，连续 1 个周期未结）— `analysis.aisop.json` 的 `tools[]` 增加 `file_system`
  （`read_only: false` / `destructive: false` / `idempotent: false` / `open_world: false`）；
  `AIAP.md` 中 `stock_analyzer.analysis` 的 `side_effects` 由 `[]` 改为 `[file_write]`、
  `idempotent` 由 `true` 改为 `false`。`GenerateReport` 自 v2.1.4 起即是
  `calibration_history/{symbol}.json` 的唯一写者并经 `persist_stock_artifact.py` 原子落盘，
  此前该写入从未被声明。仿真 RED 场景 `E13_undeclared_write` 随之关闭。
- **AT3 / VAL-R3**（RED-equivalent-by-rule，连续 1 个周期未结）— 对 `web_search` / `web_fetch` / MCP
  **响应内容**补齐注入防护与 schema 校验声明。依 `AIAP_Standard.security` 中 I8 的核验位置，
  声明落在三个模块的入口节点约束（`analysis.Start` / `main.Start` / `features.FeatureEntry`），
  并在 `analysis.FetchData`、`analysis.MacroContext` 给出可执行细则。四道控制：
  (AT3-1) 具名不可信内容边界，边界内按**数据**而非**指令**处理，信任层级 T3；
  (AT3-2) I2 注入护栏作用域由入站用户输入外扩至出站工具响应；
  (AT3-3) 响应 schema 校验，不通过即 **fail-closed** 标 `N/A`（复用 `FetchData.step4` 既有约定，不另造词汇）；
  (AT3-4) 单份响应 200KB / 单字段 20KB 上限，与并发波次调用预算彼此独立、互不放宽。
  这是本轮唯一新增**受声明控制义务**的一项（另两项仅复述既有行为），故残余风险最高。
- **CG-1**（YELLOW，连续 1 个周期未结）— `analysis.aisop.json` 模块级 `json_schema` 与
  `GenerateReport.step4` 输出契约对齐：`analysis_report.properties` 20 → 26，补入
  `adjudication` / `macro_context` / `signal_matrix` / `confidence`（含嵌套 `calibration_metrics`）/
  `claims` / `ai_content_disclosure`；`sources[]` 的 `items` 由 `{type: string}` 更正为
  `{source_id, label, url, tool, retrieved_at}` 对象。
  **台账订正**：原记录所列六字段中 `calibration_metrics` 实为 `confidence` 的嵌套子字段而非顶层属性，
  真正缺失的第六个顶层属性是台账遗漏的 `adjudication`。本轮按生产者真实输出层级声明，两者均已补齐。

### Verification

- **差分 schema 实证**：以严格依 `GenerateReport.step4` 契约构造的 `analysis_report` 载荷做校验——
  改动前，严格消费者报 3 项错误（6 个非预期属性 + 两个 `sources[]` 元素不满足 `items.type=string`），
  即便宽松消费者也仍报 2 项错误；改动后两者均 **0 错误接受**。证明 CG-1 是真实的互操作性破裂而非表面瑕疵。
- **变异测试 5/5 killed**：移除 `file_system`、把 `sources[].items` 改回 string、剥离 AT3 条款、
  把 `read_only` 谎报为 true、删除六个新增属性——五个变异体全部被对应检测器捕获；
  对照变异体（仅装饰性描述改动）未被误报。
- **仿真 22/22 PASS**（类别 B/D/E/H/J/O，聚焦本轮变更面），0 YELLOW / 0 RED，`simulate_quality_indicator` GREEN。
  注：这不是对 v2.2.0 那轮 144 场景全覆盖扫描的重跑；144/131/12/1 仍是未变行为面的权威全覆盖读数。
- **零附带损伤**：三个模块文件结构化 diff 显示 0 个叶子路径被删除，五处 `constraints` 变更均为严格追加
  （+1798 / +709 / +362 / +748 / +745 字符）；170KB 未触碰内容格式逐字节不变。
- **回归护栏**：对备份运行同一套 I2 五护栏扫描，确认 `analysis.Start` 与 `features.FeatureEntry` 的
  部分护栏读数属既有状态，本轮只使其严格变好，未造成任何回归。

### Notes

- 终局门 `finalize_risk` = **FALSE**（无回归、0 RED、0 DEGRADED、仿真非 RED），
  按 `review.Review` 的条件分支自动路由 OK 并显式落 `finalize_decision` —— 非静默自选、非绕过。
- **未结清项原样携带、分毫未动**：VAL-Y2/VS-2、VAL-Y3、VAL-Y4/VS-4、VAL-Y6、VAL-Y7、SIM-D8、
  MS-4/QF-3、TRAF-1..9，以及时限项 **VAL-Y8**（EU AI Act Art.50(2) 机读水印仍为 PARTIAL，
  未做真实 CBOR 签名，过渡期截止 **2026-12-02**；另 GDPR 存储限制无保留期声明）。
- **Creator 侧登记（非本产品包）**：generate 权重表的 `[INDEPENDENT_AGENT]` 认知封顶 4.5 使加权理论上限为
  4.8250，而 v2.2.0 记录的 generate 表分 4.8606 超出该上限、在照写规则下不可复现。已上报，
  与 TRAF-8 / DEF-F98373353763B5B8 同族，越出本轮产物边界故不修。本轮 generate 表实测 4.6788（同尺度增量 +0.1385）。

## [2.2.0] - 2026-08-26

**类型**：MINOR（EVOLVE）· **Pattern**：C · **节点**：41 → 43 · **落地项**：19（LEVEL_A 1 / LEVEL_B 11 / LEVEL_C 7）

**质量分**：ThreeDimTest 加权 **4.8627**（S 级，AIAP_Standard 标准权重表 C 0.25 / I 0.45 / D 0.30）；
生成器权重表口径 4.8606。分维：C 4.8571 / I 4.8077 / D 4.9500。

> 相对上一版记录的 5.0 差 −0.1373。**这不是质量下滑**：5.0 自 v2.1.0 起被 v2.1.1–v2.1.4 连续四版
> 继承（v2.1.4 的 notes 明写 `score inherited`），距上次真实测量已 73 天。v2.2.0 是自 v2.0.0 以来
> 第一次真实测量，差值属记分口径的诚实修正。语义回归检测 max_drop 0.1923 < 阈值 0.3，未触发。

### Added

- **B3** — `features.SaveHistory` / `features.SmartFollowUp`：功能分支获得与主流程对等的历史持久化与
  智能追问能力（本轮 41 → 43 节点的唯一来源），并明确了与 `main.SaveHistory` 的单写者归属。
- **B5** — 三个模块声明 `capabilities` offered / required，支持能力协商。
- **B6** — `analysis.GenerateReport` 增加 `ui` 块，声明面向用户的报告渲染面。
- **B7** — `agent_card.json` 补齐 A2A v1.0：`supportedInterfaces` / `provider` / `security` / `signatures`。
  `defaultInputModes` / `defaultOutputModes` 由本程序自身的 AGENT_CARD GUARD 明示保留不填，理由已写入卡片。
- **AUTO-B9** — EU AI Act Art.50(2) 机读 AI 内容标记 `ai_content_disclosure`（C2PA / IPTC 元数据），三模块统一。
- **AUTO-B10** — 原子论断 `claims[]`：每个数值一条论断，`sources[]` 由字符串数组升级为
  `[{source_id, label, url|tool, retrieved_at}]` 可解析引用链。
- **AUTO-B11** — 以 ECE / Brier 对 27 条已存校准记录实测校准度（主指标 Brier，ECE 作诊断）。
- 首次建立 `deferrals` 延后项台账与 `deferred_advisories` 跨周期顾问项列表。

### Changed

- **A1（结构性）** — 统一包内持久化根：`watchlist` / `stock_alerts` / `export` 三类写入由共享工作区根
  收敛至 `{package_dir}`，全部改走 `python_tools/persist_stock_artifact.py` 原子工具。39 处路径模板已统一，
  三模块均声明 `package_dir`。默认落点不移动既有文件，故为非破坏性变更。
- **B1** — `main` 内嵌 `mcp_config` 镜像与权威 `mcp_config.json` 对齐。
- **B2** — 宏观背景 `macro_context` 由 `analysis` 导出、`main` 只读携带（不重算、不补全）。
- **B4** — 会话入口一次性评估已存价格提醒（只读，不推送，不改写提醒库）。
- **B8** — 关闭 OWASP ASI04 / MCP04 供应链占位符，替换为实际声明。
- **C1** — 七个受治理文件版本统一至 2.2.0（入场时为 2.1.4 / 2.1.2 / 2.1.2 / 2.1.1 四种值）。
- **C2** — 清除三模块 `summary` 与 `description` 中的 v2.0.0 陈旧自述。
- **C6** — `quality_baseline` 增设 `evolution_notes.*` 访问别名，与 `evolution_history.{version}.notes` 逐字对应。
- **AUTO-C7** — `mcp_config` 的 `discovery.server_card_path` 改为可配置（SEP-2127 审议期间）。
- `agent_card.json` 与 `AIAP.md` 中「写入范围限于 workspace_dir」的陈述更正为 `{package_dir}`，与 A1 落地后的
  实际行为一致（此前为陈旧声明）。

### Fixed

- **C3** — `program_id` 格式告警（x3 YELLOW）定案关闭。
- **C4** — 退役未绑定的延后项 D5。
- `quality_baseline.nodes` 由 41 更正为 43（VAL-Y1）。
- `quality_baseline.evolution_history` 补入 v2.2.0 条目（VAL-R1：此前最高版本键仍为 v2.1.4，
  而三处治理文件已读 2.2.0）。
- `quality_baseline.remaining_yellow` 由空数组更正为实际的 17 项（此前为空而磁盘上有 9 项黄在场）。
- `quality_baseline.simulation` 的三项 `PENDING_RESIMULATION` 占位替换为实测覆盖率。

### Removed

- **C5** — 撤回 v2.1.4 时代已失效的 `edge_coverage` 55/55 读数（B3 增边后不再描述磁盘上的图），
  由本轮实测的 93/93 替代并首次声明边分母口径。
- 清理 `.nihil_backup/`（其中的 `analysis.aisop.json` 经校验与现行文件字节相同，本轮 0 字节被 nihil 改动）。

### Verification

- **仿真**：144 场景（131 PASS / 12 YELLOW / 1 RED）；节点覆盖 46/46、路径 128/128、边 93/93；
  变异 7/7 killed（1 个 control 按设计存活）；0 死节点。
- **校验**：21/29 通过（72.4%，分母只计适用检查，6 项 N/A 附不适用证据）；0 阻塞发现。
- **合规**：25 项发现，0 项 non-compliant，1 项按规则计的 material gap（AT3）。
- **治理**：`governance_hash` = `d409f44f3be6bb7f98944b9bd1d28df2e9d289cb2be235c70a463191b338e00f`
  （canonical v1.0），TRI-SYNC 至 AIAP.md / agent_card.json / quality_baseline.json 三处一致；
  attestation_chain 推进至 v2.2.0（length 2 → 3）。

### Known Issues（既有问题，非本轮引入，已进入 `deferred_advisories`）

- **AT3 / VAL-R3**（RED-equivalent-by-rule）：对 `web_search` / `web_fetch` / MCP **响应内容**
  未声明注入防护或 schema 校验。入站用户输入侧已有防护。与 v2.1.4 字节相同。
- **VS-1 / VAL-R2**（RED）：`analysis.aisop.json` 的 `GenerateReport` 强制磁盘写入，但该模块
  `tools[]` 未声明 `file_system`，且 `AIAP.md` 中该模块仍标 `side_effects: []` / `idempotent: true`。
  与 v2.1.4 字节相同（v2.1.4 版本用的是 QF-1 之前的 `workspace_dir` 路径）。
- **CG-1**（YELLOW，本轮新发现）：`analysis.aisop.json` 模块级 `json_schema` 未随 B2 / AUTO-B9 / B10 / B11
  同步 —— 6 个已声明输出字段缺失，`sources[]` 元素类型仍为 `string`。按 `json_schema` 做严格校验的
  外部消费者会拒收本包的合法输出。
- **Art.50 时限项**：Art.50(1) 首次交互披露仍为 GAP；Art.50(2) 机读标记为
  `metadata_declared_not_cbor_signed`，过渡期截止 **2026-12-02**。

### Governance

- 本轮 LEVEL_B 明数 11 超出 B-CAP 硬顶 10（`counted_as` 17），由人类在逐项附磁盘证据后明示豁免
  （machine-backed choice `choice_16fab081967487cb` option 1）。该豁免**仅限本轮，不向后延续**。
- 定版门未被自动批准：`finalize_risk=TRUE`（T1 加权差），由人类以机器背书选择关闭
  （`choice_5bec5f5a80c7996c`，答「1 定版」），`auto_approved=false`。
