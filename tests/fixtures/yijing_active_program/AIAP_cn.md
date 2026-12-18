---
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL
governance_hash: "f19eb525a2a6a40118b02313fd8a65067b25eed1a670958599e08a366d50166f"

name: yijing_divination
version: "1.24.5"
pattern: A
flow_format: "mermaid"
summary: "基于易经六十四卦的 AI 占卜文化学习助手。三枚铜钱法由 tool_dirs/cast_hexagram.py（Python secrets 密码学安全 CSPRNG，纯 stdlib）真随机起卦并确定性识别卦象；主流程解卦全覆盖本卦/变卦/互卦/综卦/错卦五卦，每卦给出卦象结构、推导方式、卦辞义理与所问之事映射，变卦含动爻爻辞逐爻解读，末以五卦占断角色合参出综合结论。另支持变卦分析、五卦联网权威释义详解（web_search/web_fetch）、历史记录与情景记忆、重复占卜防护、留存政策用户可见告知。仅供文化学习与娱乐体验。"
capabilities:
  offered:
    - file_write
    - search
    - state_persistence
  required:
    - file_read
ui:
  components:
    - type: dashboard
      title: "占卜结果总览"
      data_source: divination_result
      refresh: "on_event"
    - type: visualization
      title: "占卜历史回顾"
      chart_type: line
      data_source: history_list
  rendering: "mcp_apps_v1"
---

## v1.24.5 首次并发保存（2026-12-12）

首次保存时，写入器取得包锁后才初始化锁文件，避免多个进程同时写入首字节。未取得锁时保留原有等待和超时行为。同一请求仍只保存一次，历史和记忆格式不变。

## v1.24.4 业务闭环与清空门维护（2026-11-05）

- 当前14个功能节点：普通历史查询纯读，clear进入独立必需确认，批准应用与取消审计分流。
- CONFIRMED CLEAR：普通ViewHistory仅锁内只读。clear请求进入ConfirmClearHistory的显式sys.io.confirm必需门；真实批准后才进入ApplyClearHistory，取消经confirm_rejected进入RecordClearDecision只记审计。这两个节点只调用tool_dirs/clear_history.py，它校验同一agents工作区、当前program/session/cache/trace/node/visit/question/prompt、Host实际delivered/answered、accepted节点与evidence一致性，再把推导响应委托给唯一writer。程序不调用裸save_record.py --clear-history --confirmation-response，也不把请求清空当批准。同一decision_key/binding只消费一次；重放返回原无正文计数，不再次清后来新增资料或重复confirm审计；冲突拒绝。gate/ledger在Agent可写目录，此校验是执行一致性而非不可伪造的Host capability/OS沙箱。通用writer legacy CLI/API仍信任调用者，非程序入口；有全文件系统权限的进程不受此包装器权限隔离。等待真实执行器响应，不宣称未实现的固定30秒自动timeout；仅确有executor timeout事件才记timeout，未知/未答不执行清空。仅清本包history及已启用memory，独立audit/必要无正文回执保留，聊天/cache/原生材料不在此范围。
- 程序清空命令：`python -X utf8 tool_dirs/clear_history.py --agents-dir <agents_dir> --program-dir <program_dir> --cache-dir <current_engine_cache_dir> --session-id <session_id> --trace-id <trace_id> --question-id <actual_question_id> [--memory-enabled false]`；不接受裸confirmation-response，不虚构固定30秒超时。
- writer只在同锁/原事务审计中保存无正文decision摘要及原计数；同决定重放不重复删除/审计，冲突失败保全。
- 保留16KB单记录/4KB记忆、365天/100条及active逐文件artifacts；SaveRecord原stdout完整保留，输出/保留统计声明按实际字段同步。
- 历史版本说明保留来源；当前操作以本节和当前AISOP为准。旧11条认证与原分数不重算，旧current注记原value归档；本轮maintenance仍NOT_PERFORMED/NOT_REASSESSED/all_pass=false。

## v1.24.3 原子临时材料生命周期维护（2026-11-05）

- ATOMIC TEMP LIFECYCLE：writer持包级锁，为自身原子临时文件在首次正文写入前持久化无正文归属记录，精确绑定包内目标/临时路径、device/inode、大小和SHA；恢复仅清已确认归属的孤儿，不将临时字节提升为正式记录。snapshot遇残留显名RECOVERY_REQUIRED/ATOMIC_TEMP_CLEANUP_REQUIRED，经原显式recover-storage入口最多维护一次再读。旧版本无归属intent、文件身份/内容变化、路径/链接异常一律保全并返回ATOMIC_TEMP_REVIEW_REQUIRED、complete=false；即使与pending内容SHA相同也不追认归属，不泛删dotfiles/其他程序tmp，不盲重试或直接文件旁路。clear须真实确认且先通过恢复；未知孤儿时拒绝清理并告知人工处置，不声称正文全部删除。失败请求原payload及声明排除的聊天/cache/native材料继续按原生命周期保留。新atomic_temp_cleanup仅返回owned_removed/ledger_removed/legacy_preserved/unresolved元数据，不复制正文。
- 单记录16KB、记忆4KB、365天/100条及active逐文件artifacts保持。
- 只做真实本地工具/治理/回归的maintenance；NOT_PERFORMED、NOT_REASSESSED、all_pass=false。旧10条chain与分数不重算，上一版维护注记按原value归档。

## v1.24.2 一致读取、保留与报告格式维护（2026-11-05）

- ViewHistory 使用 `python -X utf8 tool_dirs/save_record.py --read-snapshot --program-dir <程序目录> [--memory-enabled false]`；repeat_guard 使用同目录writer的同一snapshot。仅完整success资料可展示/比较；pending、锁忙、坏数据、缺依赖不能当空或绕过目录直读。NLU session仍纯内存，持久memory同样走snapshot。
- RECOVERY_REQUIRED显名恢复、HISTORY_DIRECTORY_MISSING显名协调初始化：至多一次 `python -X utf8 tool_dirs/save_record.py --recover-storage --program-dir <程序目录>`，再原读一次。恢复只处理既有pending；初始化只建canonicalhistory/1byte锁，不造新业务/审计/确认、不丢已有memory；回执complete且pending_remaining=false才重读。失败须报告，不用clear(reject)/auto-approve替代。
- recurring_topics/episodes共同365天/100条，UTC日初精度；恰365天保留、过1秒过期，过期重访计数0→1，同日LRU保护当前主题，异常日期/身份/count使事务保全失败。核对实际memory.topic_retention，不自行重算回执。
- CLEAR SCOPE：包级 clear 仅处理 yijing_history 业务记录和已启用的 recurring_topics/recent_episodes；独立 audit 及必要无正文回执保留。聊天记录、引擎缓存、执行捕获、原始/格式化报告、原生CLI材料不在本包 clear 范围，分别由宿主/相应组件管理生命周期。不声称无副本或全域彻底删除；不新增遍历 Agent、聊天或其他运行目录的删除授权。
- 来源标签与自然叙述分离；qualified双计数独立机器行，数字/ID取真实证明。SoulBot producer约束和显式source_report_format入口只可在提交前插换行，保留原报告/evidence及SHA/edit坐标；引用/示例/否定/歧义拒绝，错误计数/假ID仍由原guard拒绝。原生CLI绕过仍告警，不修改已接受材料。
- 单记录16KB/记忆4KB、active逐文件artifacts保持。此patch未做新完整Creator评估：all_pass=false、NOT_PERFORMED、NOT_REASSESSED。旧9条chain和score原块保全；旧当前维护注记原value移入maintenance_history，不伪造历史评分。

## v1.24.1 保存与确认清理维护（2026-11-05）

- 每个新 SaveRecord 逻辑操作只生成一次安全 UUID4HEX（`uuid.uuid4().hex`），唯一载荷 `_tmp_record_<ID>.json`，强制 `--operation-id <ID>`；所有恢复/重试复用同 ID 同内容，冲突拒绝。默认 mtime 兼容仅保证未重写的同一原文件，本协议不依赖它。
- 保存命令：`python -X utf8 tool_dirs/save_record.py --payload-file <program_dir>/_tmp_record_<ID>.json --operation-id <UUID4HEX> --program-dir <program_dir> [--session-id ID] [--memory-enabled false]`。持久状态读错、purge/memory/audit/事务失败均保全/恢复旧数据及载荷；仅同 ID 经工具恢复，不再允许 exit3/缺工具 → file_system 直写，模型不把读错当空。sanitizer 拒绝新记忆时 history 仍可一致成功。
- `operation_key` 是 opaque digest；`idempotent_replay` 标识原操作重放。成功但 `payload_consumed=false` 只表示载荷清理待恢复，不再生成新 ID 保存。active 保留逐文件 artifacts 原样回执。
- ViewHistory 先由执行器 `sys.io.confirm('确定要清空所有占卜记录及已启用的情景记忆吗？此操作不可恢复。')`，再调用 `python -X utf8 tool_dirs/save_record.py --clear-history --confirmation-response approve|reject|timeout --program-dir <program_dir> [--session-id ID] [--memory-enabled false]`，转交真实响应。仅 approve 事务清 history 与已启用 memory；reject/timeout 只写 confirm 审计并返回 cancelled。独立 audit 保留，模型无直接清文件例外；不盲重试 approve。
- `python_tool_run` 的 destructive=true 声明覆盖已确认 clear 与既有保留删除；保存和只读起卦仍按各自分支权限，不能从 umbrella 注解推断每次调用均需额外确认。`file_system` 仅只读和创建唯一新载荷，不做持久删除，destructive=false 保留。
- 写入 scope 包括 `yijing_history/.save_record.lock` 与 `yijing_history/._save_record/**`；完成回执至多 200 条且不复制问题/解读/建议/主题正文，pending payload 不驱逐，audit operation_key tombstone 防窗口外重复写入。历史/记忆仍为 365 天/100 条；单记录上限保持 16KB、记忆条目4KB。
- 本 patch 仅使用真实离线治理/Code Trust/定向回归证据做 scoped maintenance；`all_pass=false`、`full_evaluation=NOT_PERFORMED`、`full_pipeline_completed=false`、`quality_claim=NOT_REASSESSED`。上方历史分数与旧 pipeline 标识保留原出处，不是此版重新评分。旧版本说明为历史记录，操作以本节及当前 AISOP 为准。

## 治理声明

易经占卜助手遵循 AIAP V1.0.0 协议，以 Axiom 0（人类主权与福祉）为不可变公理。本程序定位为传统文化学习与娱乐体验工具，不宣扬迷信，不鼓励依赖占卜做决策。信任等级 T3（监督级）：file_system 写入操作需监督级信任。

## 功能概述

| 功能 | 说明 |
|------|------|
| 起卦 (divine) | 三枚铜钱法由 Python secrets 工具（密码学安全 CSPRNG，tool_dirs/cast_hexagram.py）真随机起卦，生成本卦和变卦，含重复占卜防护；工具缺失时降级回 LLM 模拟随机 |
| 解卦 (interpret) | **v1.21.0 五卦全覆盖**：解读本卦卦辞/爻辞/象辞后，复用单源确定性算法推导变卦/互卦/综卦/错卦，每卦给出卦象结构、推导方式、卦辞义理与所问映射；变卦含动爻爻辞逐爻解读；末以五卦占断角色合参给出综合结论（《周易》原典本地解读、不强制联网） |
| 变卦分析 (analyze_change) | **v1.21.0 口径对齐**：分析本卦到变卦的转化含义，补齐综卦/错卦详析与动爻逐爻解读（与主流程同口径），五卦合参综合分析，三级数据来源验证 |
| 五卦联网详解 (explain) | 联网权威释义入口（v1.18.0 起）：以本卦为基准确定性计算变卦/互卦/综卦/错卦，并经 web_search/web_fetch 联网检索五卦权威释义详解给用户；联网内容带 [AI生成内容] 标识、来源可信度分级、超时降级回《周易》本地原典 |
| 历史记录 (history) | 保存和查看过往占卜记录，清空需 sys.io.confirm 确认 |
| 帮助 (help) | 易经基础知识和使用指南（含交互卦等非标准卦变的知识性提及） |

### 模块架构（Pattern A）

- **main.aisop.json** — 单文件，11 个功能节点（v1.18.0 新增 ExplainHexagram 五卦联网详解节点）
- **tool_dirs/cast_hexagram.py** — Python 起卦数字生成器与文王卦序卦象识别（纯 stdlib；READ-only，零文件写、零网络）
- **tool_dirs/save_record.py** — 历史记录与情景记忆的确定性单一写者（v1.23.0；纯 stdlib；写范围仅 yijing_history/ 与 yijing_memory/，零网络）
- **tool_dirs/aiap_schema.py** — AISOP 结构自检工具（C7 v1.22.0，纯 stdlib、只读校验）
- **mcp_tools/mcp_server.json** — tool_dirs/ 的 SHA-256 哈希清单（A1 v1.22.0）；本包不提供 MCP 服务端进程（`server_enabled: false`），该文件只为 Code Trust Gate 提供可比对哈希

### v1.24.0 更新（creator 进化管线，2026-09-17）

- **新增** `main_hexagram_texts_v1.json`：六十四卦经传包内本地数据文件（公有领域古籍 CC0 1.0，`king_wen_no` 索引 1–64 全覆盖，每卦含卦辞/彖传/大象辞/爻辞/小象辞五层，乾坤另含用九用六与文言）。
- **变更** `InterpretHexagram` 取文纪律反转为 LOCAL-FIRST：先读本地数据成文，联网只作校验或补充、绝不覆盖本地正文；冲突以本地为准并显名披露分歧；数据缺失时降级并记 `WARNING HEXAGRAM_TEXTS_UNAVAILABLE`，绝不静默。
- **变更** 单条历史记录上限 10 KB → 16 KB，声明、步骤正文与 `tool_dirs/save_record.py` 三处同步；`SaveRecord` step1 要求调用脚本前先按上限裁剪长字段，一次通过。
- **未改** 流程图（节点 11、边 26 未动），本版零结构变更。
- **诚实披露**：经传正文逐字核验为抽样 7/64 = 10.9%，非普查，不得声称已逐字核验。详见 AIAP.md 与 CHANGELOG.md。

### v1.23.0 更新（手工 PATCH，2026-09-11）

- 新增 `tool_dirs/save_record.py`（历史记录与情景记忆的确定性单一写者）；SaveRecord 改为运行该工具；Start.output 增加 `user_input`。详见 AIAP.md 与 CHANGELOG.md。

### v1.22.3 更新（手工 PATCH，2026-09-10）

- 所有目录占位符改为显式 `<程序目录>`（定义于 shared_constraints.program_dir，= next-node 回复 program.entry_path 的父目录）；`runtime.timeout_seconds` 120 → 1800。详见 AIAP.md 与 CHANGELOG.md。

### v1.22.0 更新

人类逐项裁决 16 项（先「全部采纳」，再按 AGENT_CARD GUARD 撤下 5 项 PA）。

**LEVEL_A**：A1 结构化 `tool_dirs` 声明（让 Code Trust Gate 第一次能对 `cast_hexagram.py` 生效，附 `mcp_tools/mcp_server.json` 哈希清单，**不提供也不声称 MCP 服务端**；程序仍是 Pattern A）；C-adv-3 `cast_hexagram.py` 结构化 stderr 诊断与非零退出码（0/2/3），使 CastHexagram 既有的「非零即降级」路径第一次可被真实触发。

**LEVEL_B**：B1 CAC 拟人化办法引第二条原文判定**不适用（可复检）**，并写明复检触发条件；B2 Art.50 时态刷新为**已生效（2026-08-02）**、补 2027-02-02 互操作性里程碑、如实声明互操作检测缺口；B3 COPPA §312.10 留存政策在「帮助」中向用户直接呈现（存什么/存多久/怎么删/有据可查）；B5 落盘 `.version_history` v1.21.3 与 v1.22.0 两份快照（**解锁的是下一轮趋势分析，本轮无趋势可言**），并由 ModifyStep 补齐快照契约：既定文件集为 `main.aisop.json`+`quality_baseline.json`+`meta.json` 三件（v1.21.0 的六件为迁入的历史全量快照，**三件集是刻意决定**，跨版本 diff 不得把缺席读成删除），每份 `meta.json` 必带 `score_status`/`measured_run_id`，**趋势消费方须先读 `score_status`，非 `MEASURED` 一律跳过**；B6 会话长度提醒按**占卜轮次**计（第 5 卦起）而非墙钟时间，危机资源路由扩展至 GiveAdvice。

**LEVEL_C**：C1 SaveRecord 断言键名对齐真实生产者输出；C2 **追加**（非改写）evolution_history 缺失行与 governance_hash 更正记录；C3 合规出处 7 段逐字重复合并进单一出处（冗余 1181→486 字符）；C4 修正与 open_world 工具自相矛盾的 trust_level 理由；C5 清理陈旧 `.bak` 与旧快照残留（本轮进化前快照保留），卫生规则并由 ModifyStep 补入解释器字节码缓存条款（`tool_dirs/__pycache__/` 一律不入包，本轮实删 2 个未列清单 `.pyc`）；C6 接入 `stage_timings` 埋点；C7 新增 `aiap_schema.py`；C8 写明分数继承出处；PA-2 agent_card 6 个 skill 补 `tags[]`。

**ModifyStep 质量修缮**：Research2 只读质量研究出具 2 项 MEDIUM + 5 项 LOW、**0 回归 0 阻断**，七项全部落地且均为定点最小编辑（未动节点/流程/Pattern）——QS-1 `meta.json` 补结构化 `score_status`（继承分此前只在散文里注明，机器读到的是被当作实测的占位分）；QS-2 Code Trust Gate 无界文件集收敛为 `manifest_scope`（`tool_dirs/*.py` 非递归、未匹配即 FINDING、刻意 fail-closed）并删除 `tool_dirs/__pycache__/`；QS-3 ShowHelp (d3) 补 §312.10 第二要素「留存的业务必要性」；QS-4 B6 重复占卜劝诫延伸至情景记忆认出的跨会话重复主题（复用既有记忆读取，不新增状态与持久化）；QS-5 绝对禁止清单补第 (6) 项「不得以心理健康专业人士自居」（行为本已合规，此前缺的是规则本身）；QS-6 `stage_timings` 补 OTel GenAI 映射（**刻意不改字段名**，约定仍处 Development 状态）；QS-7 B5 快照文件集写入契约。

**未做**：PA-1/PA-3/PA-4/PA-5/PA-6 五项 A2A 卡片改动按人类裁决全部撤下——AGENT_CARD GUARD 被**遵守而非豁免**。

- 质量：终态加权 **4.8169**、Grade S（Standard 层，**标准权威权重 C×0.25+I×0.45+D×0.30**，首次施加 4.5 [INDEPENDENT_AGENT] 认知上限；C=4.4571 / I=4.9615 / D=4.90，P23 协调 d6 4.5→5.0、d10 4.5→4.8）；SIMULATE 60 场景 52 PASS / 8 YELLOW / 0 RED（覆盖 100%、风险加权 88.5%）、VALIDATE 27/34、0 RED、0 阻断；NihilDensity 0.03239 GREEN。governance_hash 重算 QUAD-SYNC（canonical v1.0 = `c8a23695…`）；attestation_chain 4→5。
- 分数口径：4.953 → 4.8169 **是拆掉继承分门面，不是质量下滑**——4.953 由 v1.21.0 的 run `45bae093` 测得一次，1.21.1/1.21.2/1.21.3 均未重测而继承。本轮同时更换权重向量并首次施加认知上限，两种口径不可相减；方法对齐 + 上限中和 + 延迟项双侧剔除后的同口径变动为 **−0.025**。
- 主权门：EvolveStep 两轮真人裁决 + ReviewPresent FINALIZE 门真人答「定版（OK）」，全程无自动放行。

### v1.21.3 更新

- CastHexagram 门声明 `true`→`"conditional"`(更正 v1.21.2 过度声明；行为不变，声明忠于条件门意图)。

### v1.21.2 更新

- CastHexagram 新增显式 `"user_gate": true` 声明；行为不变，声明与引擎执法对齐(门本就无条件必呈)。

### v1.21.1 更新

- 修正六爻自下而上三位编码，并把六十四卦名称、卦序与五卦派生下沉到 `cast_hexagram.py` 单一确定性工具。
- 新增天山遁/雷天大壮等可区分震艮、巽兑的定向夹具；历史错卦不删除，标记为 `SUSPECT_MAPPING_V1`，后续守卫不得当作可信先例。

### v1.21.0 更新

- **主流程解卦五卦全覆盖（B1-B4）**：InterpretHexagram 复用 ExplainHexagram.step2 单源确定性算法推导变卦/互卦/综卦/错卦，每卦给出卦象结构、推导方式、卦辞义理与所问映射；变卦含动爻爻辞逐爻解读（Master Yin's Rules 主断保留）；末以五卦占断角色（本卦=当前态、互卦=事态中程、综卦=对方视角、错卦=反面警示、变卦=趋势归宿）合参给出综合结论；AnalyzeChange 变卦分析同口径对齐。节点数仍为 11。
- **B5/B6**：前言新增 capabilities 块与 ui 块（mcp_apps_v1 dashboard + line 历史回顾）。
- 质量：终态加权 4.953、Grade S（Standard 层 C×0.35+I×0.35+D×0.30，P23 协调 D6/D10 后 D=4.93）；SIMULATE 43/43 GREEN（21/21 路径、变异 5/5 KILLED）、VALIDATE 125/129、0 RED、0 DEGRADED；相对 v1.20.0 基线 +0.020。governance_hash 重算 QUAD-SYNC（canonical v1.0 = a4bd2487…）。

### v1.20.0 更新

- **B3 会话/情景式记忆层**：为占卜流程增加情景式记忆能力（节点数仍为 11），提升跨会话占卜的连续性与一致性。情景写入按不可信外部数据净化；审计层与用户可删除记忆层分离；100 条/365 天有界遗忘；CastHexagram 增加陈旧情景守卫（优先当前占卜、主题不匹配不复现）。
- 质量：终态加权 4.933、Grade S（Standard 层 C×0.35+I×0.35+D×0.30）；SIMULATE 18/18 GREEN、VALIDATE 14/14、0 RED、0 DEGRADED。governance_hash 重算 QUAD-SYNC（canonical v1.0）。

### 五卦关系（v1.18.0）

| 卦名 | 计算方式 | 备注 |
|------|----------|------|
| 本卦 | 起卦/用户输入得到的原卦 | 解读基准 |
| 变卦 | 变爻（老阴 6/老阳 9）阴阳取反 | 事态发展方向 |
| 互卦 | 2-3-4 爻为下卦、3-4-5 爻为上卦 | 事中潜藏因素 |
| 综卦 | 整卦上下颠倒 180° | 乾/坤/坎/离/大过/小过/颐/中孚 8 个对称卦综卦等于本卦 |
| 错卦 | 每爻阴阳全反 | 六十四卦皆有，恒不等于本卦 |

### 工具需求

| 工具 | 必需 | 用途 |
|------|------|------|
| file_system | 是 | 读写占卜历史记录 |
| python_tool_run | 否 | CastHexagram 经执行器 shell 调 tool_dirs/cast_hexagram.py（Python secrets 真随机起卦）；缺失时降级回 LLM 模拟随机 |
| web_search | 否 | ExplainHexagram 联网检索五卦权威释义；缺失/超时降级回《周易》本地原典 |
| web_fetch | 否 | ExplainHexagram 抓取高可信度来源页面正文；只读、仅 http(s)、拒内网、URL 须来自本轮检索；缺失/超时降级回本地原典 |

### 信任等级

- **等级**: T3（监督级）
- **理由**: 工具保存/确认清理的持久状态写入需要监督级信任，模型仅准备唯一载荷
- **约束**:
  - 模型仅创建唯一 _tmp_record_<ID>.json；历史/记忆/审计/锁/内部事务写入和 clear 全由 save_record.py 执行
  - 保存/清理工具零网络；联网释义沿用既有只读网络规则
  - 破坏性操作（清空历史）由 sys.io.confirm 守护

### 安全与合规

- **GB 45438-2025**: AI 内容标识办法（2025年9月1日已生效）—— 显式标识（[AI生成内容]）+ 隐式标识（机器可读元数据）
- **EU AI Act Art.50**: 机器可读 AI 生成内容标记（2026年8月2日截止）; Digital Omnibus 临时协议 2026-05-07 达成 — Council 和 Parliament 谈判代表于5月7日凌晨达成政治协议; Annex III 独立高风险延期至 2027-12-02, Annex I 嵌入产品 2028-08-02; 新增 Art.5 CSAM/nudifier 禁令 2026-12-02 生效; Art.50(2) 水印 2026-08-02（过渡期至 2026-12-02）; 正式背书预计 2026年8月前; OJ 2026年夏季发布; Art.50 实践守则官方页面 2026-05-08 更新：draft guidelines 于 2026-05-08 发布，final code 预计 2026年6月初；若获 Commission 批准，CoP 是用于证明符合 Art.50(2)/(4) 的自愿工具; 罚款最高 35M EUR/7%
- **COPPA 2026**: 儿童在线隐私保护法修正案（2026年4月22日已生效）—— 不面向13岁以下未成年人，不收集未成年人个人数据; §312.10 书面数据留存政策; 增强父母通知; FTC年龄验证政策声明 2026-02-25; 生物识别扩展（指纹 eyeprints 声纹 面部模板）; 罚款 >$50k/violation
- **NIST AI Agent 2026**: CAISI 三支柱框架正式运营; CAISI AI Agent Standards Initiative 官方页面 2026-04-20 更新：三大支柱为行业主导标准、社区主导协议、agent identity/security 研究；COSAiS agent-specific overlay 尚无确定发布日期; NCCoE 概念论文（OAuth/OIDC/SCIM）公众评论审核中，最终出版预计Q3 2026

### 输入安全防护

- 类型检查（仅接受字符串）
- 大小限制（截断超过1000字符）
- Shell 元字符过滤
- Prompt 注入检测与中和（LLM 注入模式识别）
- HTML/XSS 防护（标签和事件处理器剥离）
- 路径遍历防护（拒绝 '..' 和 workspace_dir 外路径）
- 编码规范化（NFC）

## 免责声明

本内容仅供传统文化学习与娱乐体验，不构成任何医疗、法律、金融或其他专业建议，不属于封建迷信活动。重要决策请咨询相关专业人士。所有输出均为 AI 生成内容（符合中国 GB 45438-2025 AI 标识办法及 EU AI Act Art.50）。

---

遵循 Axiom 0: 人类主权与福祉。版本: AIAP V1.0.0。www.aiap.dev
