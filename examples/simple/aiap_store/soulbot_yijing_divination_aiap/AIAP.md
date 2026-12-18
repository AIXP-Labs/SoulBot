---
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL

name: yijing_divination
version: "1.24.5"
pattern: A
flow_format: "mermaid"
summary: "基于易经六十四卦的 AI 占卜文化学习助手。三枚铜钱法由 tool_dirs/cast_hexagram.py（Python secrets 密码学安全 CSPRNG，纯 stdlib）真随机起卦并确定性识别卦象；主流程解卦全覆盖本卦/变卦/互卦/综卦/错卦五卦，每卦给出卦象结构、推导方式、卦辞义理与所问之事映射，变卦含动爻爻辞逐爻解读，末以五卦占断角色合参出综合结论。另支持变卦分析、五卦联网权威释义详解（web_search/web_fetch）、历史记录与情景记忆、重复占卜防护、留存政策用户可见告知。仅供文化学习与娱乐体验。"
tools:
  - name: file_system
    required: true
    annotations:
      read_only: false
      destructive: false
      idempotent: false
      open_world: false
  - name: python_tool_run
    required: false
    annotations:
      read_only: false
      destructive: true
      idempotent: false
      open_world: false
    note: "CastHexagram 经执行器 shell 调用 tool_dirs/cast_hexagram.py（纯 stdlib，Python secrets 密码学安全 CSPRNG 三枚铜钱法起卦数字生成器，只向 stdout 输出数字、零文件写、零网络）；工具缺失时降级回 LLM 模拟随机。SaveRecord（v1.23.0）经 shell 调用 tool_dirs/save_record.py 落盘历史记录与情景记忆（唯一写者，范围仅两个包内数据目录，零网络）。"
  - name: web_search
    required: false
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
    note: "ExplainHexagram 节点用于联网检索本卦/变卦/互卦/综卦/错卦的权威释义；只读检索、查询净化、来源可信度分级；返回内容视为不可信外部数据并带 [AI生成内容] 标识，不作占卜权威结论。"
  - name: web_fetch
    required: false
    annotations:
      read_only: true
      destructive: false
      idempotent: true
      open_world: true
    note: "ExplainHexagram 节点用于抓取高可信度来源页面正文；只读、仅 http(s)、拒内网地址、URL 须来自本轮 web_search 命中；抓取内容带 [AI生成内容]/AI 摘要标识并保持传统文化学习定位。"
modules:
  - id: yijing_divination.main
    file: main.aisop.json
    nodes: 11
    critical: true
    idempotent: false
    side_effects: [file_write]

tool_dirs:
  - path: tool_dirs/
    type: python_tools
    runtime: "python>=3.9"
    dependency_lock: null
    dependency_lock_rationale: "Pure Python standard library only. Zero third-party dependencies, so there is nothing to pin; an empty requirements.txt would assert a dependency surface that does not exist. Any future third-party import falsifies this line and must be caught."
    mcp_exposed: false
    hash_manifest: mcp_tools/mcp_server.json
    files:
      - file: cast_hexagram.py
        role: "起卦数字生成与文王卦序卦象识别的确定性单一来源；CastHexagram 每次起卦经 shell 调用"
        invocation: shell
        network: false
        writes_files: false
      - file: aiap_schema.py
        role: "AISOP 结构自检工具（C7 v1.22.0），供 ValidateStep 走确定性校验而非 fallback_cognitive"
        invocation: shell
        network: false
        writes_files: false
      - file: repeat_guard.py
        role: "重复历史一致snapshot扫描器（业务只读、可能委托writer创建1byte协调锁）；返回 24 小时内全部同题记录并排除审计、SUSPECT、过期与无效记录"
        invocation: shell
        network: false
        writes_files: true
        writes_scope: ["yijing_history/.save_record.lock"]
      - file: save_record.py
        role: "历史记录与情景记忆的确定性单一写者（v1.23.0）：schema 校验、原子写、365 天 / 100 条惰性清理与审计、记忆净化与有界更新；SaveRecord 每次保存经 shell 调用"
        invocation: shell
        network: false
        writes_files: true
        writes_scope: ["yijing_history/*.json", "yijing_history/.audit_log.json", "yijing_history/.save_record.lock", "yijing_history/._save_record/**", "yijing_history/.*.json.<owned-token>.tmp", "yijing_memory/.*.json.<owned-token>.tmp", "yijing_memory/recurring_topics.json", "yijing_memory/recent_episodes.json", "yijing_memory/.audit_log.json"]
    rationale: "A1 v1.22.0. Before this cycle the bundled executable surface existed only in prose, so the Code Trust Gate — a control that fires on a structured declaration — could never fire on cast_hexagram.py. A security control you bypass by not declaring is not a control."
    pattern_note: "The program remains Pattern A. This declaration makes an existing executable surface auditable; it adds no MCP server, no A2A endpoint and no sub-programs, and none is claimed. mcp_tools/ holds a hash manifest only (server_enabled: false)."

governance_hash: "f19eb525a2a6a40118b02313fd8a65067b25eed1a670958599e08a366d50166f"
governance_hash_canonical_version: "1.0"
quality:
  weighted_score: 4.5455
  grade: "S"
  current_version_full_evaluation: "NOT_PERFORMED"
  current_version_quality_claim: "NOT_REASSESSED"
  last_pipeline: "v1.24.0 六十四卦经传包内本地化 main_hexagram_texts_v1.json + InterpretHexagram LOCAL-FIRST 取文纪律；单条历史记录上限 10 KB → 16 KB 三处同步（creator 进化管线；C=4.5714 / I=4.4615 / D=4.65，P23 协调 d6 4.5→5.0，d10 4.0 维持）"
tags: [yijing, iching, divination, hexagram, culture, entertainment, fortune]
author: ""
license: Apache-2.0
copyright: "Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev"

trust_level:
  level: 3
  justification: "Three surfaces require Supervised trust, not one. (1) The executor creates a unique package-local _tmp_record_<ID>.json; save_record.py alone writes history, enabled memory, purge/audit and confirmation-driven clear under the shared package lock and recoverable transaction. (2) Two open_world network tools (web_search, web_fetch) used by ExplainHexagram — outbound, read-only, and every returned byte is treated as untrusted external data. (3) Bundled executable code in tool_dirs/ invoked by the executor on every cast; T3 is the protocol minimum for a program that ships code, and the Code Trust Gate now has a structured declaration to fire on (A1 v1.22.0)."
  constraints:
    - "Model direct writes limited to the unique _tmp_record_<ID>.json; persistent writes, clear, .save_record.lock and ._save_record/** are tool-owned."
    - "Network access is OUTBOUND, READ-ONLY and OPTIONAL: web_search/web_fetch serve ExplainHexagram only; http(s) schemes only; intranet, loopback and link-local addresses refused; fetch URLs must come from the same turn's search hits; every response is untrusted external data and can never alter the deterministic hexagram computation. Network failure degrades to local 《周易》 interpretation and never blocks a divination."
    - "C4 v1.22.0 — the previous line read 'No network access required'. That was false against this same front matter, which declares web_search and web_fetch with open_world: true, and against ExplainHexagram, which really calls them. A governance statement that contradicts the tool table is worse than no statement, so it was corrected rather than deleted."
    - "Bundled code in tool_dirs/ is declared structurally (see tool_dirs below): pure Python standard library, zero network, hash-manifested; save_record.py is the only writer within its declared data/lock/transaction scope."
    - "Destructive operations (history clear) gated by sys.io.confirm"
permissions:
  file_system:
    scope: "./"
    operations: ["read", "write"]
    write_scope: ["./_tmp_record_<ID>.json"]
    persistent_write_authority: "tool_dirs/save_record.py only, including confirmation clear and internal lock/transaction state"
runtime:
  timeout_seconds: 1800
  max_retries: 2
  token_budget: 20000
  idempotent: false
  side_effects: [file_write]

status: active
applicability_condition:
  triggers:
    - "用户想占卜或算卦"
    - "用户提到易经、六十四卦、周易、卦象"
    - "用户想了解卦象含义或爻辞"
    - "用户输入卦名或卦象符号"
  preconditions:
    - "workspace_dir writable"
  exclusions:
    - "涉及医疗、法律、金融等专业领域的严肃决策"
    - "涉及自杀、自残、犯罪等敏感内容"
    - "要求提供具体投资建议或健康诊断"
  confidence_threshold: 0.8
intent_examples:
  - "帮我算一卦"
  - "我想问问工作发展方向"
  - "乾为天是什么意思"
  - "帮我分析这个变卦"
  - "详细讲讲本卦、变卦、互卦、综卦、错卦"
  - "查一下这一卦的综卦和错卦是什么"
  - "查看我的占卜历史"
  - "什么是易经"
discovery_keywords: [易经, 周易, 占卜, 算卦, 六十四卦, hexagram, iching, divination, fortune, 卦象, 爻辞, 卦辞, 本卦, 变卦, 互卦, 综卦, 错卦, 八卦]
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
dependencies:
  - file: null
    required: false
    description: "No external dependencies"
identity:
  program_id: "aiap.dev.yijing_divination"
  publisher: ""
  verified_on: "2026-09-17"
  evolution_iteration: 22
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

易经占卜助手遵循 AIAP V1.0.0 协议，以 Axiom 0 (Human Sovereignty and Wellbeing) 为不可变公理。本程序定位为传统文化学习与娱乐体验工具，不宣扬迷信，不鼓励依赖占卜做决策。Trust Level T3 (Supervised)：file_system 写入操作需监督级信任。

## 功能概述

| 功能 | 说明 |
|------|------|
| 起卦 (divine) | 三枚铜钱法由 Python secrets 工具（密码学安全 CSPRNG，tool_dirs/cast_hexagram.py）真随机起卦，生成本卦和变卦，含重复占卜防护；工具缺失时降级回 LLM 模拟随机 |
| 解卦 (interpret) | **v1.21.0 五卦全覆盖**：解读本卦卦辞/爻辞/象辞后，复用 ExplainHexagram.step2 单源确定性算法推导变卦/互卦/综卦/错卦，每卦给出卦象结构、从本卦的推导方式、卦辞义理与所问之事映射；变卦含动爻爻辞逐爻解读（主断取辞 Master Yin's Rules 保留）；末以五卦占断角色（本卦=当前态、互卦=事态中程、综卦=对方视角、错卦=反面警示、变卦=趋势归宿）合参给出综合结论；《周易》原典本地解读、不强制联网 |
| 变卦分析 (analyze_change) | **v1.21.0 口径对齐**：分析本卦到变卦的转化含义，补齐综卦/错卦详析与动爻爻辞逐爻解读（与主流程同口径、同单源算法），五卦合参综合分析，三级数据来源验证 |
| 五卦联网详解 (explain) | 联网权威释义入口（v1.18.0 起）：以本卦为基准，确定性计算变卦（变爻取反）、互卦（2-3-4 爻下互、3-4-5 爻上互）、综卦（整卦上下颠倒 180°）、错卦（每爻阴阳全反），并经 web_search/web_fetch 联网检索五卦权威释义详细解释给用户；联网内容带 [AI生成内容] 标识、来源可信度分级、超时降级回《周易》本地原典 |
| 历史记录 (history) | 保存和查看过往占卜记录，清空需 sys.io.confirm 确认 |
| 帮助 (help) | 易经基础知识和使用指南（含交互卦等非标准卦变的知识性提及——不纳入主流程必做集） |

### 模块架构 (Pattern A)

- **main.aisop.json** — 单文件，11 个功能节点（v1.18.0 新增 ExplainHexagram 五卦联网详解节点）
- **tool_dirs/save_record.py** — 历史记录与情景记忆的确定性单一写者（v1.23.0，纯 stdlib：json/hashlib/tempfile/os/re/datetime/pathlib；原子写、惰性清理与审计、记忆净化与有界更新；写范围仅 yijing_history/ 与 yijing_memory/）
- **tool_dirs/cast_hexagram.py** — Python 起卦数字生成器与文王卦序卦象识别（纯 stdlib：secrets/json/argparse/sys；READ-only，只向 stdout 输出，零文件写、零网络）
- **tool_dirs/aiap_schema.py** — AISOP 结构自检工具（C7 v1.22.0，纯 stdlib：json/argparse/sys/pathlib/re；只读校验 .aisop.json 的协议必填字段与类型，供 ValidateStep 走确定性校验路径而非认知回退）
- **mcp_tools/mcp_server.json** — tool_dirs/ 的 SHA-256 哈希清单（A1 v1.22.0）。**本包不提供 MCP 服务端进程**（`server_enabled: false`、`exposed_tools: []`）；该文件的唯一职责是为 Code Trust Gate 第 3 步提供可比对的文件哈希，并满足 DependencyCheck.step5 clause (b) 对结构化 tool_dirs 声明的伴随要求

### 五卦关系说明（v1.18.0）

| 卦名 | 计算方式 | 备注 |
|------|----------|------|
| 本卦 | 起卦/用户输入得到的原卦 | 解读的基准 |
| 变卦 | 将变爻（老阴 6 / 老阳 9）阴阳取反 | 反映事态发展方向 |
| 互卦 | 取本卦 2-3-4 爻为下卦、3-4-5 爻为上卦 | 揭示事中潜藏因素 |
| 综卦 | 整卦上下颠倒 180°（新第 i 爻=原第 7-i 爻） | 乾/坤/坎/离/大过/小过/颐/中孚 8 个对称卦的综卦等于本卦（边界特例已正确处理） |
| 错卦 | 每爻阴阳全反 | 六十四卦皆有，恒不等于本卦 |

### v1.24.0 变更日志（creator 进化管线，2026-09-17）

按用户声明范围执行，只改声明、步骤正文、脚本、数据文件与版本号，**不改流程图**（节点 11、边 26 未动）。

- **[LEVEL_B] 六十四卦经传包内本地化 + `InterpretHexagram` 取文纪律反转。** 新增包内数据文件 `main_hexagram_texts_v1.json`（`schema_version` 1.0.0，140105 B，sha256 `f8eb168d…`，公有领域古籍 CC0 1.0），按 `king_wen_no` 索引 1–64 全覆盖，每卦五层 `judgment`（卦辞）/`tuan`（彖传）/`great_image`（大象辞）/`lines[]`（爻辞）/`small_image`（小象辞）零空值，乾坤两卦另含第七爻（用九／用六）与 `wenyan`。`InterpretHexagram` 自本版起采 LOCAL-FIRST：先读本地文件成文，`web_search`/`web_fetch` 只作校验或补充、不再是取文主路径，且绝不以联网结果覆盖本地正文；冲突时以本地正文为准并显名披露分歧。数据文件缺失、JSON 不可解析或该卦条目缺失时降级回既有联网行为并记 `WARNING HEXAGRAM_TEXTS_UNAVAILABLE`（附缺失的 `king_wen_no`），降级绝不静默。
- **[LEVEL_C] 单条历史记录上限 10 KB → 16 KB，三处同步。** `shared_constraints.record_size_guard` 声明、`SaveRecord` 步骤正文、`tool_dirs/save_record.py` 的 `MAX_RECORD_BYTES = 16 * 1024`。`SaveRecord` step1 新增：调用脚本前先按上限裁剪 `interpretation_summary` 等长字段，一次通过，不依赖脚本层截断重试。
- **[LEVEL_A] 无。** 用户明令不改流程图，本轮零结构变更。

**诚实披露（限定条件，不得剥离阅读）**

- 经传正文的逐字核验为**抽样 7/64 = 10.9%，非普查**；数据文件自身亦明载 “Sampling is not census”。**不得声称「64 卦经传已逐字核验」**。
- 本轮两次 ThreeDimTest 由两位独立评分者执行：Generate1 得 4.5928，Generate2 得 4.5305，同轮差 **−0.0623**；决定性证据是草案在两次评分之间**逐字节相同**（`5691485846c53090…` 恒定），故为判据读法差异而非质量退化。与上一版基线 4.8169 的比较属**跨周期跨权重口径**，与 v1.22.0 记载的「4.953 → 4.8169 是拆掉继承分门面」同类，不可直接相减作退化结论。
- 虚密度由 0.03239 降至 0.006722 的「改善」判为 **INDETERMINATE**：基线 GH3 重复检测（占其残差 86.3%）本轮以 PLACEHOLDER 代理未真跑，`chars_removed` 两轮均为 0，分母增长 6.3%，唯一可比规则 GH1 由 235 升至 401。
- `.version_history/` 无历史基线文件，QRG2 三版累计漂移窗口**不可构成**，本轮记为 `NOT_COMPUTABLE` 而非 PASS；以现有单版窗口保守评估为 YELLOW（−0.2864 未触及 −0.3 的 RED 线）。已登记为下一周期最高 ROI 修复项。
- 变异测试 5/5 KILLED，但包内 `tool_dirs/aiap_schema.py` 独立捕获其中仅 1/5——它已产出 `orphans` 与 `assert_without_required` 事实却未接线为门禁（已埋点未接线）。
- 本轮识别但按用户范围约束**刻意未施加**的缺陷已登记 `deferred_advisories`，未混入本版：`permissions.file_write=false` 与 `files[3].writes_files=true` 自相矛盾（d4/I13(c)）、`NLU.output` 缺 `user_input` 致下游五处断言无机检生产者（i9/d3）、幽灵参数 `params.language` 零引用（c4/i7/d7）、`identity.publisher` 空、`permissions.file_system.scope: './'` 过宽、`mcp_server.json` 的 `governance_hash` 分叉、持久化数据缺 `schema_version`（MF13）、Mermaid 两条 `→CastHexagram` 缺边、description 五段版本历史需与 R7 自指标签合并压缩。

### v1.23.1 变更日志（手工 PATCH，2026-09-13）

按用户授权补原典来源与逐文件保存回执。保存工具原字段、净化、保留期、单次调用、数据格式与主流程不变；新增 artifacts 列出实际成功写入文件的最终字节摘要，失败的辅助写入不冒充成功，未触及的审计文件不列入。原典缺失时只披露/在已有权限内取证，不把模型记忆升级为原典。测试与证据见 codex/38 Alpha40 实施记录；不继承旧质量分为本轮新测分数。

### v1.23.0 变更日志（手工 PATCH，2026-09-11）

- 新增 `tool_dirs/save_record.py`：历史记录与情景记忆的确定性单一写者（声明 schema 校验、原子写入、365 天 / 100 条惰性清理与审计、不可信记忆文本净化与有界更新、单 JSON 结果、载荷销毁）。SaveRecord.step1 / step3 改为运行该工具；不再允许模型现写脚本。动机：生产 cache/16（04 系列 43 号 §4.1）一次脚本崩溃、两个内部键泄漏、一处卦符笔误、三次自纠 214 s。
- Start.output 增加 `user_input`（= user_input_validated），NLU / CastHexagram 的 `Required: user_input` 可机器满足（cache/8 / 11 / 16 均记 REQUIRED_FIELD_MISSING）。
- 结构化 `tool_dirs` 声明与 `mcp_tools/mcp_server.json` 哈希清单列入新工具（`writes_files: true`，写范围声明；`code_properties.file_writes` 仅对该文件为 true）。
- 仓库测试 `tests/test_aisop/test_yijing_save_record.py`；引擎 conformance；治理哈希 TRI-SYNC。非 Creator 流水线运行。

### v1.22.3 变更日志（手工 PATCH，2026-09-10）

- 路径措辞：main.aisop.json 中所有 `{DIR_OF_PROGRAM}` 与 `{workspace_dir}/soulbot_yijing_divination_aiap/` 占位符改为显式的 `<程序目录>`，并在 `shared_constraints.program_dir` 定义一次（= next-node 回复 `program.entry_path` 的父目录）。v7 引擎的 `workspace_dir` 是引擎目录，生产三场 CastHexagram 因此误报「情景记忆目录不存在」而 SaveRecord 实际写入了正确目录（04 系列 41 号 §2/§7.4）。
- `runtime.timeout_seconds` 120 → 1800：v7 生产运行实测 13–26 分钟；该值是整场执行的顾问值（RUN_TIMEOUT_ADVISORY），不是节点预算。
- 无节点/数据契约变化；非 Creator 流水线运行；治理哈希 TRI-SYNC 重算。

### v1.22.0 变更日志

人类逐项裁决 16 项（`choice_5c175be8e2a198ba` 全部采纳 → `choice_64571127a462c814` 遵守 AGENT_CARD GUARD、撤下 5 项 PA）。

**LEVEL_A（2 项）**

- **A1 · 结构化 `tool_dirs` 声明** — `tool_dirs/cast_hexagram.py` 每次起卦都被真实执行，而 Code Trust Gate 是一个靠结构化声明触发的控制，此前包内只有散文提及，因此该控制从未对它生效过。本轮在 `main.aisop.json` 系统内容与 AIAP.md 前言中同时补上结构化声明，并附 `mcp_tools/mcp_server.json` 哈希清单（`server_enabled: false`——只提供哈希，不提供也不声称任何 MCP 服务端）。程序仍是 Pattern A。
- **C-adv-3 · `cast_hexagram.py` 的 stderr 诊断与非零退出码** — 已挂起 2 周期，按 AGING 规则自动升级。内部错误此前会以裸 traceback 逃逸；现改为结构化 stderr 诊断 + 明确退出码（0 成功 / 2 参数错 / 3 内部错），CastHexagram 既有的「非零即降级回 LLM 模拟」路径因此第一次能被真实触发。

**LEVEL_B（5 项）**

- **B1 · CAC 拟人化办法结清为「不适用」（可复检）** — 见上方合规节，含第二条原文、三条判定依据与复检触发条件。
- **B2 · Art.50 生效后复核** — 时态刷新为现行时态；补入 2027-02-02 互操作性里程碑；如实声明互操作检测缺口。
- **B3 · COPPA §312.10 留存政策用户可见化** — 政策此前只存在于 `SaveRecord.constraints`，而 §312.10 要求政策被「呈现」。现于 ShowHelp 增设 (d3)，用平实语言讲清「存什么 / 存多久 / 怎么删 / 有据可查」，并加了防漂移约束。
- **B5 · `.version_history` 每版本快照** — 此前每版本快照数为 0，导致趋势分析恒为 `insufficient_data`。本轮先落 v1.21.3（修改前真实状态）再落 v1.22.0。**诚实边界：两份快照解锁的是下一轮的趋势分析，本轮自身仍无趋势可言。**
  - **B5 快照契约 · 文件集（QS-7 · ModifyStep 补足）**：每版本目录的既定文件集为 `main.aisop.json` + `quality_baseline.json` + `meta.json` **三件**——这三件每个周期都会变，正是趋势分析要读的。`v1.21.0/` 另含 `AIAP.md` / `AIAP_cn.md` / `agent_card.json`，那是从 `.evolution_snapshot/` 迁入的历史全量快照。**较小的三件集是刻意的决定，不是遗漏**；跨版本 diff **不得**把「只存在于 v1.21.0 的文件」读成一次删除。
  - **B5 快照契约 · 分数状态（QS-1 · ModifyStep 补足）**：每份 `meta.json` 必带结构化键 `score_status`（`MEASURED` | `PLACEHOLDER_INHERITED`）与 `measured_run_id`。**趋势消费方必须先读 `score_status`，凡不为 `MEASURED` 者一律跳过。** 此前继承分只在 `snapshot_provenance.score_provenance` 的散文里如实注明，而 `grades` / `weighted_score` / `quality_gate` 三个机器可读字段毫无标记——趋势分析是程序而非读者，它读到的就是一个被当成 v1.22.0 实测值的占位分，正是 C8 在 `quality_baseline.json` 修掉的那个缺陷在 B5 新文件里复现。
- **B6 · 会话长度提醒 + 危机资源路由** — 提醒按**占卜轮次**计（第 5 卦起），不按墙钟时间：Pattern A 程序没有可靠的自有会话时钟，写一个兑现不了的计时承诺比不写更糟。危机资源路由从 Start 扩展到 GiveAdvice 建议输出路径，覆盖「用词平常但语义触及绝望」的一类。

**LEVEL_C（9 项）**

- **C1** SaveRecord `[ASSERT] Required` 由 `hexagram_data`（无任何上游节点产出此键）改为真实生产者输出键，断言从空转变为可机器校验。
- **C2** 补齐 evolution_history 缺失的 v1.21.2 / v1.21.3 行，并为 v1.21.1 的 governance_hash 分歧追加更正记录——**追加而非改写**，已封存行逐字保留。
- **C3** 7 段逐字重复的合规出处（1181 字符）合并进 `shared_constraints.compliance_provenance` 单一出处，冗余降至 486 字符（剩余为协议要求的每函数 Error 模板，非出处重复）。
- **C4** 修正自相矛盾的 trust_level 理由：原文写「No network access required」，而同一份前言声明了 open_world 的 web_search/web_fetch 且 ExplainHexagram 真会调用。
- **C5** 清理根目录 5 个陈旧 `.bak` 与 `.evolution_snapshot/v1.21.0/` 残留（本轮进化前快照完整保留，那是回滚路径）。**包卫生规则（QS-2 · ModifyStep 补足）**：与 `.bak` 同级，解释器生成的字节码缓存目录（`tool_dirs/__pycache__/` 及同类）一律不入包——它们不是源码、不进哈希清单，却坐在被 A1 声明为可执行面的目录里。Research2 本轮实测到 2 个未列入清单的 `.pyc`（`aiap_schema.cpython-312.pyc` 24053 B、`cast_hexagram.cpython-312.pyc` 16295 B），由 ModifyStep 删除；此后每周期比照 `.bak` 一并清理。
- **C6** 接入 `stage_timings` 阶段耗时埋点（此前 0 处出现），含「未观测即记 null、绝不估算」纪律与非阻塞约束。
- **C7** 新增 `tool_dirs/aiap_schema.py`，解开 ValidateStep 的 `fallback_cognitive` 校验路径。
- **C8** 写明质量分数继承出处：三段评分的 run_id 均为 v1.21.0 的 `45bae093`，而版本已走到 1.21.3——继承分不再被读成新测分。
- **PA-2** agent_card 6 个 skill 各补 `tags[]`（复用顶层既有 8 个标签）。

**ModifyStep 质量修缮（Research2 质量研究 7 项建议，全部采纳）**

Research2 只读复核了 Generate1 的草稿，出具 2 项 MEDIUM、5 项 LOW、**0 项回归、0 项阻断**。七项全部由 ModifyStep 落地，均为定点最小编辑，未改动任何节点、流程或 Pattern：

- **QS-1（MEDIUM · 趋势完整性）** `meta.json` 补 `score_status` / `measured_run_id` 结构化键 —— 见上方 B5 快照契约。
- **QS-2（MEDIUM · 安全控制边界）** Code Trust Gate 此前声明了一个**无界**文件集（「`tool_dirs/` 中的每个文件」），而目录里正躺着两个未列入清单的 `.pyc`。严格读，门会对一个其实干净的包报失败——会哭狼的控制迟早被关掉；宽松读，未列清单的可执行字节码就坐在被声明的可执行面内，正是 A1 要堵的那个口子。修法：`mcp_server.json` 新增 `manifest_scope`（`tool_dirs/*.py`，非递归，**未匹配文件即 FINDING**，刻意 fail-closed），删除 `tool_dirs/__pycache__/`，C5 卫生规则补入字节码缓存条款。修后实测 scope 内未列清单文件 **0 个**，两个 `.py` 与清单哈希逐字节 MATCH。
- **QS-3（LOW · 法规完整性）** COPPA 2026 §312.10 明列三要素中，「留存的业务必要性」是唯一没有被单独点名的一项（「存什么／存多久／怎么删」都是显式的，唯独「为什么留」只能推断）。ShowHelp (d3) 的用途限定补一句，把两项必要性写实：供你日后自行回顾，以及支撑「初筮告，再三渎」的重复占卜防护——不留存就等于关掉那层防护。
- **QS-4（LOW · 安全连续性）** B6 的重复占卜劝诫此前只在**单次会话内**按轮次触发，而情景记忆明明已经跨会话认出重复主题、还会对用户说「上次你曾就该主题起过卦」——程序已经付了追踪的代价，却没把这个信号用在唯一会用到它的那句劝诫上。B6 规则延伸：`STALE-CONTEXT GUARD` 判定命中时同步附一句同源劝诫，复用那次已发生的记忆读取，**不新增状态、不新增持久化、不新增读盘**，仍是提示而非拦截，同一主题每会话最多一次。
- **QS-5（LOW · 禁止项完整性）** 绝对禁止清单补第 (6) 项：不得以心理健康专业人士身份自居或作此暗示。程序**行为本就合规**（B6 危机路由早有「卦象可以陪你想事情，但它不能替代真正的人」），缺的是保证该行为的规则本身——规则缺位时，后续编辑删掉那句用户可见的话不会触发任何检查。两处互为表里，改一处必须复核另一处。
- **QS-6（LOW · 互操作性）** `stage_timings` 私有 schema 补 `otel_mapping`，声明与 OTel GenAI 语义约定的对应关系（含 `elapsed_ms` 毫秒 ↔ 约定秒的**单位差异**必须换算而非照抄）。**刻意不改字段名**：GenAI 约定仍处 Development 状态，追一个移动靶是更大的错误，这一判断连同映射一并记下。
- **QS-7（LOW · 快照一致性）** 每版本快照文件集不恒定（v1.21.0 六件 vs v1.21.3/v1.22.0 三件），跨版本 diff 会把缺席读成删除。修法：在 B5 契约中一次性声明既定文件集并写明三件集是刻意决定——见上方 B5 快照契约。

**本轮明确未做（人类裁决 · 遵守守卫）**

PA-1 / PA-3 / PA-4 / PA-5 / PA-6 五项 A2A agent_card 改动全部撤下：`EvolveStep.constraints` 的 AGENT_CARD GUARD 禁止在非 Pattern F 程序上添加 A2A 专有字段，其豁免条款（须 ProtocolAlign 明确确认 Pattern F 的 A2A 需求）经逐条比对**不成立**。守卫**被遵守，而非被豁免**，未写入一次性例外记录。其中 PA-5（oauth2）与 PA-6（JWS 签名）还会让卡片声称本包并不具备的基础设施，ProtocolAlign 早已以 no-phantom-capability 为由主动拒写。

- **质量**: ThreeDimTest（Standard 层，**标准权威权重 C×0.25+I×0.45+D×0.30**，并首次施加 4.5 [INDEPENDENT_AGENT] 认知上限）终态加权 **4.8169**、Grade S（C=4.4571 / I=4.9615 / D=4.90；Generate2 4.7929 → ReviewFinalize P23 协调 d6 4.5→5.0、d10 4.5→**4.8**，d10 未给 5.0 是因为 ValidateStep 的 R7 版本自标签发现仍对 description 开着，Generate1 独立测同一处也是 4.8）；SIMULATE 60 场景 52 PASS / 8 YELLOW / 0 RED（覆盖 100%、风险加权 88.5%、21/21 路径、26/26 边）；VALIDATE 27/34、0 RED、0 阻断、7 YELLOW 非阻塞；NihilDensity 0.03239 GREEN（分母 49880→56128 字符，GH3 残余 1569 字符已入 deferred_advisories）；governance_hash 重算 + QUAD-SYNC（canonical v1.0 = `c8a23695…`；AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json 四处同步、工具读回 4/4 PASS，另同步 mcp_tools/mcp_server.json 的占位符）；attestation_chain 推进 4→5（v1.22.0 from v1.21.3，无跳版）。
- **分数口径变更（必须与旧版并列读，不可相减）**: 记录分从 4.953 降到 4.8169，**这是把继承分的门面拆掉，不是程序变差**。4.953 由 v1.21.0 的 run `45bae093` 测得一次，此后 1.21.1/1.21.2/1.21.3 三个版本从未重测而一路继承。本轮同时换了权重向量（基线 C.35/I.35/D.30 → 标准权威 C.25/I.45/D.30）并首次施加认知上限（7 个认知子维中 6 个被钉在 4.5，上限中和后认知为 4.886，基线为 4.957）。方法对齐 + 上限中和 + P23 延迟项双侧剔除后的同口径变动是 **−0.025**。QRG1/QRG2 在算术上独立于方法变更豁免均通过（三版累积 −0.13，YELLOW 触发线为 −0.15）。
- **主权门**: EvolveStep 两轮真人裁决（`choice_5c175be8e2a198ba` 全部采纳 / `choice_64571127a462c814` 遵守 AGENT_CARD 守卫）+ ReviewPresent FINALIZE 门 `choice_705ecf2cb4c8ca51` 真人答 '1' = 定版（OK）。finalize_risk 全程为 TRUE（唯一触发源是 nodes_status.ValidateStep=DEGRADED，归因于引擎缺陷 ENGINE-OUTWARD-LITERAL-001 的外向指令正则误匹配散文中的字面量 'inform(User'，并非目标程序的校验失败），因此**没有任何一步是自动放行的**。

### v1.21.3 变更日志

- CastHexagram 的门声明由 `true` 更正为 `"conditional"`：程序意图本是条件门(「无历史记录或无相似问题则跳过」)，`true` 属 v1.21.2 的过度声明。当前引擎对条件门仍按必呈执法(条件尚不可机器评估)，行为不变；声明自此忠于意图(Engine doc 306)。

### v1.21.2 变更日志

- CastHexagram 节点新增机器可读声明 `"user_gate": true`：起卦前的用户确认门从「授权语言推断」改为显式声明。行为不变——执行引擎(v6.20.13 起)的门口检查与事后审计本就按无条件必呈执法；本次让程序声明与机器执法一致(引擎侧记录见 Execute Engine doc 304/305)。

### v1.21.1 变更日志

- 修正六爻自下而上三位编码：乾111、兑110、离101、震100、巽011、坎010、艮001、坤000。
- `cast_hexagram.py` 成为本卦、变卦、互卦、综卦、错卦及文王卦序的确定性单源；模型不得自行重建查表。
- 固化 `[阴,阴,阳,阳,阳,阳] -> 天山遁（第33卦）` 等定向回归；已知错误历史保留原文并标记 `SUSPECT_MAPPING_V1`。

### v1.21.0 变更日志

- **B1: 主流程解卦五卦全覆盖**: InterpretHexagram 主流程解读本卦后，复用 ExplainHexagram.step2 单源确定性算法（RF-1/2/3/7，零重复卦象数学）推导变卦/互卦/综卦/错卦，每卦给出卦象结构、从本卦的推导方式、卦辞义理与所问之事映射（《周易》原典本地解读、不强制联网）
- **B2: 动爻爻辞逐爻解读**: 变卦解读含动爻爻辞逐爻层；主断取辞 Master Yin's Rules 保留、逐爻层为叠加而非替代（RF-4）
- **B3: 五卦占断角色合参综合结论**: 末以五卦角色（本卦=当前态、互卦=事态中程、综卦=对方视角、错卦=反面警示、变卦=趋势归宿）合参给出综合结论，与 GiveAdvice 建议衔接（RF-5）
- **B4: AnalyzeChange 路径对齐**: 变卦分析路径补综卦/错卦/动爻逐爻解读，与主流程同口径五卦覆盖
- **B5: capabilities 块**: 前言新增 capabilities（offered: file_write/search/state_persistence; required: file_read）
- **B6: ui 块**: 前言新增 ui 组件声明（dashboard 占卜结果总览 + line 占卜历史回顾，mcp_apps_v1）
- **QF-1（ModifyStep）**: AnalyzeChange.output `comprehensive_analysis` → `five_hexagram_synthesis` 单点键名重命名，生产者-消费者绑定对齐（InterpretHexagram/AnalyzeChange 产出 + GiveAdvice.step1/SaveRecord.step1/json_schema 消费，7 处、0 残留），零步骤逻辑变更；QF-2/QF-3 为 INFO 级「无需改动」指令、按最小改动纪律跳过
- **C1-C8**: 版本同步 1.20.0→1.21.0（5 文件）/ name 字段同步（强制回读验证）/ 描述同步 / NLU 边界重述 / ShowHelp 更新 / evolution_history append-only 追加 v1.21.0 条目 / **governance_hash 重算 + QUAD-SYNC**（canonical v1.0 = a4bd2487…；AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json 四处同步、工具读回 4/4 PASS）/ token_estimate ~8K→12-15K 重估
- **质量**: ThreeDimTest（Standard 层 C×0.35+I×0.35+D×0.30）终态加权 4.953、Grade S（Generate2 复测 C=4.957/I=4.969/D=4.83→ReviewFinalize P23 协调 D6/D10 后 D=4.93）；SIMULATE 43/43 GREEN（覆盖 100%、21/21 路径、变异 5/5 KILLED）；VALIDATE 125/129、0 RED、3 YELLOW 非阻塞；NihilDensity 0.0119 GREEN；相对 v1.20.0 基线（4.933）同口径 +0.020 提升；合规 Research3 GO（EU AI Act Art.50 / COPPA 2026 / GB 45438-2025 / NIST CAISI 全 COMPLIANT，附「拟人化互动服务管理暂行办法」下轮适用性评估 advisory）；主权门：EvolveStep 真人回答 'all'（6/6 B 项）+ ReviewPresent FINALIZE 条件门 finalize_risk=FALSE 依节点定义合法自动放行

### v1.20.0 变更日志

- **B3: 会话/情景式多作用域记忆层（session/episodic memory layer）**: 在 Pattern A 单文件（11 节点不变）内为占卜流程增加情景式记忆能力，提升跨会话占卜的连续性与一致性。本轮经 EvolveStep 主权门由用户亲自选定 B3（拒绝 B1 C2PA 来源溯源、B2 GB45438 隐式元数据标签、B4 Art.50 终稿文本审计）。ModifyStep 落实 5 项加固、跳过 1 项（详见下）：
  - **Q1 情景写入「不可信」校验**: SaveRecord.step3 对 topic_keyword/advice_gist 按不可信外部数据净化（剥离 prompt 注入/shell/URL）后再持久化，残留注入则拒绝写入并记 WARNING（RF-2/RF-5）
  - **Q2 记忆分层（tier separation）**: SaveRecord.step3 + ViewHistory.step3 明确「用户可删除记忆」与「保留的 .audit_log 审计层」分离；清空操作保留审计元数据（RF-2 避免单层塌缩）
  - **Q3 有界遗忘（bounded forgetting）内联依据**: SaveRecord.step3 就 100 条上限/365 天保留期内联有界遗忘依据（RF-1/RF-7），不另设节点
  - **Q4 陈旧情景守卫（stale-context guard）**: CastHexagram.step2 情景连续性增加新鲜度守卫（365 天/出现次数>=2），优先当前占卜、主题不匹配不复现（RF-3）
  - **Q5 保留依据与来源溯源（retention rationale + provenance）**: memory_path_guard 补充 D6/D10 协调所需的保留依据与来源细节（最弱 Detail 维 4.93）
  - **Q6（跳过）nihil GH3 合并**: Research2 标记为 SUGGEST_ONLY、超出严格 B3 范围、非阻塞；按最小改动纪律将 nihil 合并交还 NihilDensityStep 责任域
- **C1: 版本同步 1.19.0→1.20.0**（main.aisop.json/AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json）
- **C2: name 字段更新 v1.20.0**
- **C3: evolution_history / version_history append-only 追加 v1.20.0 条目**（不改既有条目）
- **C4: governance_hash 重算 + QUAD-SYNC**（canonical v1.0 = af1b0f3d…；AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json 四处同步）
- **C5: bootstrap_advisory 刷新 + 进化方向生成**
- **质量**: ThreeDimTest（Standard 层 C×0.35+I×0.35+D×0.30）终态加权 4.933、Grade S（Generate2 复测 C=4.929/I=4.923/D=4.85→ReviewFinalize 协调 D6/D10 后 D=4.95）；SIMULATE 18/18 GREEN、VALIDATE 通过、0 RED、0 DEGRADED；相对 v1.19.0 基线（4.95）为 −0.017 微负 delta（B3 为成熟程序上的纯增量记忆能力增强、无回归，主权门已由用户显式批准落盘）

### v1.19.0 变更日志

- **B1: 恢复 I12/I13（开放世界工具注解成熟化）**: 为既有 web_search/web_fetch 补充正式 open_world_tool_justification 块（retry-backoff、来源可信度分级 学术>百科>一般、OWASP LLM01 不可信数据处理、loading_mode 依据），由 M1 hint_rationale_mapping 加固
- **B2: 恢复 Cognitive 维度**: ExplainHexagram 五卦（本/变/互/综/错）worked-example 示例夹具 + 明确不可信来源合成策略（命名 PRIMARY DEFENSES 0a 输入隔离 + 0b 内容分离，对齐 arXiv 2506.08837 / IEEE S&P 2026）
- **B3: EU AI Act Art.50 行为准则终稿对齐**（2026-06-10 发布；跨 main/AIAP.md/AIAP_cn.md/agent_card 核对 Art.50 引用描述「终稿」而非「草案」+ 官方 AI 内容标签图标）
- **C1: program_id 斜杠→点分** 'aiap.dev/yijing_divination'→'aiap.dev.yijing_divination'（消除自 v1.16.0 起持续的 YELLOW = 用户「修复 yellow」意图）
- **C2: 版本同步 1.18.0→1.19.0**（5 文件）；**C3: name 字段嵌入版本同步**；**C4: evolution_history v1.19.0 append-only**
- **注**: 本条目由 v1.20.0 ReviewFinalize 自 quality_baseline.evolution_history.v1.19.0 追溯补全（前一周期 AIAP.md 变更日志未同步该条，本轮一并修复）

### v1.18.0 变更日志

- **A1: 新增 web_search + web_fetch 两个联网工具**: open_world 只读工具，供 ExplainHexagram 节点联网检索本卦/变卦/互卦/综卦/错卦五卦的权威释义；web_search 查询经净化（剥离 shell 元字符与注入模式）、来源按可信度分级（学术/经典文献 > 百科 > 一般网页），web_fetch 仅放行 http(s)、拒绝内网地址、URL 须来自本轮检索命中；返回内容均视为不可信外部数据并带 [AI生成内容] 标识
- **B1: 新增综卦（Zong Gua）确定性计算**: 整卦上下颠倒 180°（新第 i 爻 = 原第 7-i 爻、阴阳不变），正确处理乾/坤/坎/离/大过/小过/颐/中孚 8 个对称卦综卦等于本卦的边界特例（全 64 卦中自反卦恰为 8 个，与规范一致）
- **B2: 新增错卦（Cuo Gua）确定性计算**: 每爻阴阳全反，六十四卦皆有且恒不等于本卦（穷举验证）
- **B3: 新增 ExplainHexagram 五卦联网详解节点**: 以本卦为基准计算变卦/互卦/综卦/错卦后，联网检索五卦释义并详细解释给用户；联网内容带 [AI生成内容]/AI 摘要标识、保持「传统文化学习」而非「占卜权威」定位（对齐 GB 45438-2025 §4.1 / EU AI Act Art.50）；超时/失败时优雅降级回《周易》本地原典并记 WARNING
- **C1: 版本同步 1.17.0→1.18.0**（main.aisop.json/AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json）
- **C2: name 字段更新 v1.18.0**
- **C3: 联网工具注解**（web_search/web_fetch：read_only=true、destructive=false、idempotent=true、open_world=true）
- **C4: AI 内容合规标识对齐**（GB 45438-2025 显式+隐式双标识、EU AI Act Art.50 机读 ai_content_metadata、网络来源归属层级 + 「AI 检索摘要可能存在偏差/非占卜权威」免责）
- **C5: 查询净化 + 来源可信度分级 + 抓取守卫**（http(s)-only、拒内网、prompt 注入中和 OWASP LLM01）
- **C6: ExplainHexagram 节点注入 [ASSERT] 入口门 + 完整 Error 链**（retry/circuit-breaker/fallback/inform）
- **C7: governance_hash 重算 + 文档同步**（AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json）

### v1.17.0 变更日志

- **A1: 新增 tool_dirs/cast_hexagram.py 起卦数字生成器**: 纯 stdlib（secrets/json/argparse/sys），用 Python secrets（密码学安全 CSPRNG）模拟传统三枚铜钱法 6 次（每次掷 3 枚硬币，每枚 secrets.choice([2,3])，三枚求和得一爻值 6/7/8/9），天然满足概率分布 P(6)=1/8、P(7)=3/8、P(8)=3/8、P(9)=1/8；READ-only（只向 stdout 输出 JSON {lines, yin_yang, changing_lines, coins_detail, method, rng}、零文件写、零网络）；可选 --seed 仅供 SimulateStep 可复现测试
- **B1: CastHexagram.step3 wire + 随机性声明翻转**: step3 改为 MUST run `<python> -X utf8 {DIR_OF_PROGRAM}/tool_dirs/cast_hexagram.py`（绝对路径），解析其 stdout JSON 构本卦，绝不再由 LLM 自行「掷」；工具缺失/exit≠0 时降级回 LLM 模拟并记 WARNING（保持可用、标注降级）。step3 NOTE 与 constraints 的「LLM 模拟随机性声明 / RANDOMNESS DISCLAIMER」翻转为「起卦数字由 Python secrets（密码学安全 CSPRNG）真随机生成，符合三枚铜钱法概率分布；仅工具缺失时降级为 LLM 模拟随机」
- **C1: 版本同步 1.16.0→1.17.0**
- **C2: name 字段更新 v1.17.0**
- **C3: tools 列表 / 能力声明补 Python 工具运行**（CastHexagram 经执行器 shell 调 cast_hexagram.py）
- **C4: 文档同步**: summary/description/agent_card「三枚铜钱法模拟」更新为「三枚铜钱法由 Python secrets 工具真随机起卦（密码学安全）」
- **C5: governance_hash 重算 + QUAD-SYNC**（AIAP.md/AIAP_cn.md/agent_card.json/quality_baseline.json）
- **C6: snapshot_build v1.17.0/ + snapshot_audit exit 0**

### v1.16.0 变更日志

- **B1: TAKE IT DOWN Act FTC 执法指导更新**: description 和 GiveAdvice.constraints 更新 — FTC Chairman Ferguson 于 May 19 执法日前向 15+ 大型科技公司（Amazon, Alphabet, Apple, Meta, Microsoft 等）发出合规咨询函；民事罚款更新为 $53,088/违规（per FTC enforcement guidance）；agent_card.json COPPA_2026 compliance 同步
- **C1: 版本同步 1.15.0→1.16.0**
- **C2: name 字段更新 v1.16.0**
- **C3: Art.50 CoP 时间线精化**: 'May-June 2026' → 'early June 2026'
- **C4: governance_hash 重算**
- **C5: quality_baseline.json 进化历史更新**

### v1.15.0 变更日志

- **A1: COPPA 2026 官方日期校准**: 将错误的 “FTC final rule published June 23 2025” 修正为 FTC 2025-01-16 官方 final rule announcement + 2026-04-22 compliance deadline，避免治理说明引用错误发布日期。
- **A2: EU AI Act Art.50 Code of Practice 状态校准**: 对齐欧盟官方 2026-05-08 页面：draft guidelines published May 8 2026，final code expected May-June 2026，CoP 若获 Commission 批准则作为 voluntary compliance demonstration tool。
- **B1: SaveRecord 水印合规措辞收敛**: 将 “presumption of conformity” 改为更保守的 “voluntary tool for demonstrating compliance”，降低过度承诺风险。
- **C1: 版本同步 1.14.0→1.15.0**
- **C2: main.aisop.json / AIAP.md / AIAP_cn.md / agent_card.json / quality_baseline.json 治理同步**
- **C3: governance_hash 重算**

### v1.14.0 变更日志

- **B1: EU AI Act Omnibus 5月7日临时协议更新**: description 和 GiveAdvice.constraints 全面更新 — 5月7日临时协议达成（非"trilogue失败"），Annex III 独立高风险延期 Dec 2 2027，Annex I 嵌入 Aug 2 2028，新增 Art.5 CSAM/nudifier 禁令 Dec 2 2026，Art.50(2) 水印 Aug 2 2026（过渡期至 Dec 2 2026），Code of Practice 最终版预计 June 2026（合规即推定符合）
- **B2: UNESCO 文化遗产 AI 伦理对齐**: ShowHelp.step1 和 system_prompt 新增 — UNESCO 2021 AI 伦理建议书七项原则、易经非物质文化遗产认可、ICH 文化真实性尊重声明
- **B3: GB 45438-2025 清朗执法防御性定位**: shared_constraints 新增 cultural_learning_positioning — CAC 2026 清朗整治行动针对 AI 误用，占卜 AI 需明确文化学习定位而非迷信服务；宗教事务办公室 AI 算命禁令适用域界定
- **B4: COPPA 2026 AI 伴侣交互安全增强**: Start.constraints 新增 — 青少年(13-17)AI 聊天机器人使用统计、温馨提示机制、California SB 243 (Jan 2026) 自伤检测对齐
- **B5: Art.50 实践守则多层水印对齐**: SaveRecord.constraints 新增 — 显式+隐式双层水印方法论声明、CoP 合规推定符合、Art.50(2) 时间线更新
- **C1: 版本同步 1.13.0→1.14.0**
- **C2: name 字段更新 v1.14.0**
- **C3: AIAP.md / AIAP_cn.md 治理同步**
- **C4: agent_card.json 版本和合规同步**
- **C5: quality_baseline.json 进化历史更新**
- **C6: governance_hash 重算**

### v1.13.0 变更日志

- **A1: TAKE IT DOWN Act 执行强化**: description 和 GiveAdvice.constraints 更新 — 首例刑事定罪 (2026-04 Ohio, AI-generated NCII)、平台48小时NCII移除要求、法律已进入刑事执法阶段；agent_card.json COPPA_2026 compliance 同步
- **B1: NIST COSAiS 时间线精化**: description 和 GiveAdvice.constraints 更新 — agent-specific overlays 无确切发布日期，正式指南可能2027年；NCCoE 概念论文最终发布时间线不确定；agent_card.json NIST_AI_Agent_2026 compliance 同步
- **C1: 版本同步 1.12.0→1.13.0**
- **C2: name 字段更新 v1.13.0**
- **C3: AIAP.md / agent_card.json 治理同步**
- **C4: quality_baseline.json 更新**
- **C5: bootstrap_advisory NIST/TAKE IT DOWN Act 状态更新**
- **C6: governance_hash 重算**

### v1.11.0 变更日志

- **A1: EU AI Act Omnibus 第三次 trilogue 时间线与上下文更新**: description 和 GiveAdvice.constraints 更新 — 补充 Omnibus "potentially clear path toward simplified agreement" 上下文、Parliament/Council 5-6月背书预期、OJ 7月发布预期；NIST COSAiS agent-specific overlay "expected mid-to-late 2026" 时间线精化；COPPA 2026 FTC age verification policy statement (Feb 25 2026) 新增
- **B1: Bootstrap 验证状态追踪增强**: quality_baseline.json bootstrap_advisory 6 项特性验证状态持续追踪
- **C1: 版本同步 1.10.0→1.11.0**
- **C2: name 字段更新 v1.11.0**
- **C3: AIAP.md / AIAP_cn.md 治理同步**
- **C4: agent_card.json 版本同步**
- **C5: quality_baseline.json 更新**
- **C6: governance_hash 重算**

### v1.10.0 变更日志

- **A1: EU AI Act Omnibus Annex I 合格评定分歧原因补充**: 在 description 和 GiveAdvice.constraints 中补充第二次 trilogue 失败的具体原因：Annex I 合格评定架构（AI Act 与现有 EU 行业安全立法的合规评估关系未解决，经约 12 小时谈判未达成协议）。第三次 trilogue 2026-05-13 安排确认
- **B1: Bootstrap 特性验证状态更新**: quality_baseline.json 中 6 项 bootstrap_advisory 特性添加当前验证进展注释（COPPA NOW EFFECTIVE 确认、Art.50 deadline 约束力确认、COSAiS 开发进度、生产部署待验证项标记）
- **C1: 版本同步 1.9.0→1.10.0**
- **C2: name 字段更新 v1.10.0**
- **C3: AIAP.md / AIAP_cn.md 治理同步**
- **C4: agent_card.json 版本同步**
- **C5: quality_baseline.json 更新**
- **C6: governance_hash 重算**

### v1.9.0 变更日志

- **A1: EU AI Act Digital Omnibus 第三次 trilogue 更新**: 2026-05-13 第三次三方协商已安排。4/28 trilogue 失败后的进展 — 核心分歧点为 AI 嵌入产品与现有 EU 行业安全立法的交叉问题。若时间表不变，Parliament/Council 5-6 月背书，OJ 7 月发布。Art.50 2026-08-02 deadline 在 Omnibus 正式通过前保持约束力。更新 GiveAdvice.constraints 和 description 中的 Omnibus 时间线
- **B1: 卦象 ASCII 可视化增强**: CastHexagram.step5 新增文本图形六爻展示 — 阳爻 ━━━━━━━、阴爻 ━━╸ ╺━━（中间断开）、变爻标注 ○/×。本卦与变卦并排对照
- **C1: 版本同步 1.8.0→1.9.0**
- **C2: name 字段更新 v1.9.0**
- **C3: description Omnibus trilogue 3 更新**
- **C4: AIAP.md / AIAP_cn.md 治理同步**
- **C5: agent_card.json 版本同步**
- **C6: quality_baseline.json 更新**
- **C7: governance_hash 重算**

### v1.8.0 变更日志

- **A1: EU AI Act Digital Omnibus trilogue 失败更新**: 2026-04-28 三方协商失败 — 政治协议未达成，Council 和 Parliament 在中小企业豁免和高风险 AI 时间线延长问题上未能协调。Art.50 原定 2026-08-02 截止日现取决于 Omnibus 后续进展。更新 GiveAdvice.constraints 和 description 中所有 Digital Omnibus 时间线引用
- **B1: summary/description P28 合规清理**: 移除 summary 和 description 字段中的 changelog 条目，压缩为功能描述。changelog 仅保留在 AIAP.md 和 quality_baseline.json 中
- **C1: 版本同步 1.7.0→1.8.0**
- **C2: name 字段更新 v1.8.0**
- **C3: description changelog 移除 + trilogue failure 更新**
- **C4: AIAP.md / AIAP_cn.md 治理同步**
- **C5: agent_card.json 版本同步**
- **C6: quality_baseline.json 更新**
- **C7: governance_hash 重算**

### v1.7.0 变更日志

- **A1: COPPA 2026 合规语言更新**: §312.10 书面数据留存政策（written data retention policy）、增强父母通知（enhanced parental notice with third-party categories）、定向广告和第三方披露 opt-in 同意、生物识别标识符扩展（指纹 eyeprints 声纹 面部模板）纳入个人信息定义、政府颁发标识符、书面信息安全计划含年度风险评估、罚款超 $50,000/violation
- **A2: EU AI Act Digital Omnibus 时间线更新**: trilogue 2026-03-26 启动（Parliament 569-45 投票）、trilogue 2026-04-28 失败 — 政治协议未达成（Council/Parliament 在中小企业豁免和高风险 AI 时间线延长问题上未能协调）、Art.50 透明度义务原定截止 2026-08-02 现取决于 Omnibus 后续进展、standalone high-risk 2027-12-02、embedded AI 2028-08-02、水印 2026-11-02、罚款最高 35M EUR 或全球年营收 7%
- **A3: NIST 2026 AI Agent Standards 参考更新**: CAISI 三支柱框架正式运营、COSAiS SP 800-53 控制覆盖层（single-agent + multi-agent）、NCCoE 概念论文（OAuth/OIDC/SCIM 身份授权）评论期 2026-04-02 截止
- **B1: SaveRecord 数据留存策略加固**: DATA_RETENTION_POLICY 结构化声明对齐 COPPA §312.10（purpose_limitation + data_minimization + retention_period_365d + disposal_method_lazy_purge + audit_trail）
- **C1: 版本同步 1.6.0→1.7.0**
- **C2: name 字段更新 v1.7.0**
- **C3: summary/description 更新**
- **C4: AIAP_cn.md 治理同步**
- **C5: agent_card.json 版本同步**
- **C6: quality_baseline.json 更新**
- **C7: governance_hash 重算**

### v1.6.0 变更日志

- **A1: 监管时间戳全面刷新**: COPPA 2026 NOW EFFECTIVE（2026年4月22日生效，FTC 最终规则 2025年6月23日发布）、EU AI Act Digital Omnibus trilogue（2026年3月26日启动，政治协议预计4月28日，执行截止日2026年8月2日不变，拟议推迟 standalone 2027年12月 embedded 2028年8月 水印2026年11月）、NIST AI Agent Standards 2026（RFI 3月9日截止、NCCoE 4月2日截止、行业听证会4月2026）
- **A2: 全部 10 函数 output 数据合约完备**: Start（menu_displayed, user_input_validated）、NLU（intent, confidence, route）、ShowHelp（help_text, guidance_prompt）、ErrorHandler（error_message, recovery_suggestion）四函数补全 → 10/10 全覆盖
- **A3: COPPA 2026 合规语言加固**: NOW EFFECTIVE 标记、AI chatbot 交互明确条款、生物识别数据（指纹、面部扫描、声纹）纳入保护信息、无限期数据留存禁令、单独可验证家长同意要求、每次违规每天最高 $51,744 罚款
- **B1: AIAP_cn.md 中文本地化治理文档**: 新建中文版治理文档，包含治理声明、功能概述、模块架构、信任级别、安全合规、免责声明
- **C1: 版本同步 1.5.0→1.6.0**
- **C2: name 字段更新 v1.6.0**
- **C6: summary/description 更新**

### v1.5.0 变更日志

- **A1: 显式 output 数据合约**: CastHexagram、InterpretHexagram、AnalyzeChange、GiveAdvice、SaveRecord、ViewHistory 六个函数添加结构化 output 字段，明确输出数据类型和字段名
- **A2: AnalyzeChange ASSERT Required 修复**: hexagram_data 从 Required 降级为 Optional，实现三级数据来源可选依赖（会话上下文 > 用户输入 > 历史记录），三源均空时引导用户起卦
- **A3: shared_constraints 公共约束提取**: 提取 path_guard、atomic_write、error_pattern、ai_labeling、session_scope 五个共用约束到 shared_constraints 字段，减少跨节点重复声明
- **B1: COPPA 2026 未成年人检测细化**: Start.constraints 添加年龄关键词检测列表（中英文）、拒绝服务模板、COPPA_MINOR_DETECTED 事件日志、合规截止日期 2026-04-22
- **B2: sys.io.confirm headless 模式超时**: ViewHistory.step3 添加 AT7 安全标准的 confirm_timeout（30秒默认）、超时视为 reject、CONFIRM_TIMEOUT_HEADLESS 日志、NEVER auto-approve 声明
- **B3: I14 审计完整性声明**: ViewHistory.step3 添加 confirm 事件审计追溯（timestamp/prompt_text/user_response/session_id）持久化声明
- **C1: 版本同步 1.4.0→1.5.0**
- **C2: params 格式升级**: 参数定义从内联字符串升级为结构化 JSON Schema 对象
- **C3: summary 去重**: 移除与描述字段重叠的冗余内容
- **C4: fractal_exempt 修复**: 添加 functional_node_count 字段，明确功能节点统计
- **C5: ShowHelp→ErrorHandler Mermaid 边补全**: 补充缺失的错误出口边
- **C6: InterpretHexagram ASSERT 来源区分**: 区分 CastHexagram（起卦模式）和 NLU（解卦模式）两种入口来源
- **C7: SaveRecord 跨节点依赖声明**: 明确 hexagram_data 来源为 CastHexagram/InterpretHexagram via pipeline context
- **C8: 监管时间戳刷新**: COPPA 2026 compliance_date 2026-04-22、GB 45438-2025 enforced 标记
- **C9: NIST AI Agent Standards 参考更新**: NCCoE concept paper 2026 引用

### v1.4.0 变更日志

- **A1: agent_card D8 完整性加固**: 添加 security_scheme（none + safety_card 引用）、compliance（GB 45438-2025/EU AI Act Art.50/COPPA 2026/NIST AI Agent 2026）、limitations 独立字段
- **A2: quality_baseline D10 同步强化**: governance_hash 校验标记、cache_schema_version 对齐、evolution_history v1.4.0 条目
- **A3: EU AI Act Art.50 Code of Practice 2026 草案对齐**: 第二稿发布标注、2026年6月定稿预期、machine-readable 标记强化
- **A4: COPPA 2026 未成年人保护声明**: Start.constraints 添加未成年人检测和拒绝服务条款（2026年4月22日合规截止）
- **B1: NLU D5 消歧信号增强**: +2 新混淆对（历史/解卦#4, 变卦/起卦#5）、+6 边界示例及置信度
- **C1: 版本同步 1.3.0→1.4.0**
- **C5: GB 45438-2025 合规时间戳刷新**: 明确标注 2025年9月1日已生效
- **C6: NIST AI Agent Standards Initiative 2026 参考**: agent identity framework 透明度原则
- **C9: ViewHistory sys.io.confirm executor guard 完善**: 明确 §6.2 executor_hard_rule + NEVER auto-approve
- **SaveRecord pre-write check**: 目录存在性验证
- **SaveRecord lazy purge error recovery**: 清理失败不阻塞新记录创建

### v1.3.0 变更日志

- **json_schema 结构化输出定义**: 添加 divination_result schema，包含 hexagram_name、interpretation_summary、ai_generated (const: true) 等字段
- **I8 Prompt Injection 系统性威胁缓解**: 三层防御（C2 模式检测 + C3 HTML/XSS 消毒 + 输入边界隔离），OWASP LLM Top 10 AT6 对齐
- **ErrorHandler Mermaid 边完备**: +2 条边（Start→ErrorHandler, NLU→ErrorHandler），实现所有功能节点均可路由至 ErrorHandler
- **I11 program_id 身份声明**: 添加 program_id "aiap.dev/yijing_divination"，支持跨 AIAP 程序身份识别
- **I13 AI 内容标识结构化声明**: GB 45438-2025 显式标识（[AI生成内容]）+ 隐式标识（机器可读 metadata）+ EU AI Act Art.50 机器可读格式
- **token_estimate 添加**: 每路径约 4K tokens，完整起卦流程约 8K tokens
- **EU AI Act Art.50 合规时间线更新**: 明确标注 2026 年 8 月 2 日全面生效
- **SaveRecord 数据保留策略**: 365 天 + lazy purge（超期记录在下次写入时自动清理并告知用户）

### v1.2.0 变更日志

- **Trust Level 修正**: T1→T3 (Supervised)，file_system 写入操作需要监督级信任
- **system_prompt 协议 2.3 对齐**: 移除产品描述冗余，添加 Mirror 指令和 Axiom 0 对齐声明
- **ErrorHandler Mermaid 边完备**: +4 条边（AnalyzeChange, GiveAdvice, SaveRecord, ViewHistory → ErrorHandler）
- **监管合规强化**: 中国 AI 标识办法 GB 45438-2025 隐式元数据 + EU AI Act Art.50 机器可读标记
- **AnalyzeChange 数据来源验证**: 三级优先级（会话上下文 > 用户输入 > 历史记录），无数据时引导用户
- **SaveRecord 失败补偿**: 保存失败时向用户展示 JSON 摘要，附带 ai_generated 元数据
- **会话上下文超时**: 30 分钟无交互自动清除卦象上下文
- **ErrorHandler 错误限流**: 会话级连续错误计数，3 次阈值后路由到 endNode
- **Start HTML/XSS 防护**: 剥离 HTML 标签和 JavaScript 事件处理器
- **CastHexagram 重复防护降级**: 历史读取失败时跳过重复检查直接起卦

### v1.1.0 变更日志

- **协议对齐**: protocol AISOP→AIAP, 添加 axiom_0/flow_format/output_mode/execution_mode
- **tools 升级**: 裸字符串→注解对象格式
- **ASSERT 加固**: 所有节点补充 Required 声明
- **Error 规范化**: 四关键字模式 (retry/circuit-breaker/fallback/inform)
- **重复占卜防护**: CastHexagram 新增 24h 查重逻辑
- **确认机制**: ViewHistory 清空操作使用 sys.io.confirm
- **AI 标识**: 所有输出强制包含 [AI生成内容] 标识
- **endNode 标准化**: 结束→End
- **随机性声明**: 明确 LLM 模拟随机与密码学安全随机的区别
- **params I7**: 类型注解和 agentic_prompt 描述

## 合规与出处（v1.22.0）

各法规的生效日期、里程碑、原文引证与一级来源统一记于 `main.aisop.json::shared_constraints.compliance_provenance`（C3 单一出处），本节是它的人类可读摘要。

| 框架 | 状态 | 对本程序的意义 |
|------|------|----------------|
| **EU AI Act Art.50** | **已生效**（自 2026-08-02） | 透明度义务现行有效。下一里程碑：2026-12-02（Art.50(2) 覆盖已上市系统的标识与检测）、**2027-02-02（水印检测互操作性）** |
| **GB 45438-2025** | 已生效（自 2025-09-01） | §4.1 显式标识（每条用户可见输出带 `[AI生成内容]`）+ §4.2 隐式标识（SaveRecord 记录内嵌机读元数据） |
| **COPPA 2026** | 已生效（自 2026-04-22） | §312.10 书面留存政策；自 v1.22.0 起该政策已在「帮助」中向用户直接呈现（B3） |
| **CAC 人工智能拟人化互动服务管理暂行办法** | 已施行（2026-07-15）· **判定：不适用** | 见下方 B1 判定 |
| **NIST CAISI 2026** | 指南制定中 | 咨询性，今日不产生义务 |

### B1 · CAC 拟人化互动服务适用性判定：不适用（可复检）

该办法自 2026-07-15 施行。此前两个版本周期本程序只记了「待评估」，没有引用过原文。本轮抓到 cac.gov.cn 第二条原文后逐条比对，判定为**不适用**：

> **第二条适用范围**：「利用人工智能技术…提供模拟自然人人格特征、思维模式和沟通风格的**持续性的情感互动**服务」
>
> **第二条豁免**：「提供智能客服、**知识问答**、工作助手、**学习教育**、科学研究等服务，**不涉及持续性的情感互动的，不适用本办法**」

三项条件同时成立：

1. **落在豁免清单内** — 本程序自我定位为「传统文化学习与娱乐体验工具」，属条文点名豁免的 知识问答 / 学习教育 一档。
2. **不模拟自然人人格** — 磁盘实测：全文 0 处将「拟人 / 陪伴 / 情感」用作人格设定。`Master Yin's Rules` 是变爻取辞规则集，不是人格定义。
3. **不提供持续性情感互动** — 不提供情感照护、陪伴或情感支持类服务。

**⚠️ 这条判定是可复检的，不是一劳永逸的。** 对自己不利的证据一并记下：v1.20.0 的情景记忆层确实制造了跨会话连续性（「你此前曾就该主题起过卦」），GiveAdvice 也确实在回答个人生活问题。那是**连续性**而非**情感互动**——但它正是未来某个功能可能越界的那条轴。

**复检触发条件**：任何引入陪伴式表述、持久人格设定、情绪状态追踪，或情感照护 / 陪伴 / 支持定位的改动，必须在发布前重跑本条第二条比对。

### B2 · Art.50 现状与一个诚实的缺口

Art.50 透明度义务**已于 2026-08-02 生效**。此前包内措辞停在生效前时态（「obligations applicable from…」「endorsement expected before…」），本轮已按日历日期改为现行时态；同时补入此前包内 0 处出现的 **2027-02-02 水印检测互操作性里程碑**。

**缺口如实声明**：本程序具备 Art.50 实务操作准则建议三层中的两层——可见层（`[AI生成内容]` 文字标识）与机读层（SaveRecord 记录元数据）。第三层（不可感知水印 / 指纹）**未实现，也不声称实现**。更要紧的是，2027-02-02 里程碑要求机读标识可被第三方检测器**互操作地检测到**，而本包从未做过任何互操作一致性测试——**存在标识 ≠ 可被检测**。此项记为未结项，不记为已满足。

### 出处时效纪律

包内不写死倒计时（「距生效还有 N 天」）。日期一旦越过，写死的倒计时会**无声地反转含义**——这正是本轮上游 ProtocolAlign 在创建器自身文本里实测到的失效模式。所有日期以绝对日历日期记录，状态相对 `_as_of` 计算。

## 使用方式

### 入口文件

`main.aisop.json` — AI Agent 加载此文件启动易经占卜助手。

### 工具需求

| 工具 | 必需 | 用途 |
|------|------|------|
| file_system | 是 | 读写占卜历史记录 |
| python_tool_run | 否 | CastHexagram 经执行器 shell 调 tool_dirs/cast_hexagram.py（Python secrets 真随机起卦）；缺失时降级回 LLM 模拟随机 |
| web_search | 否 | ExplainHexagram 联网检索五卦权威释义；缺失/超时时降级回《周易》本地原典 |
| web_fetch | 否 | ExplainHexagram 抓取高可信度来源页面正文；缺失/超时时降级回《周易》本地原典 |

### 前置条件

- workspace_dir 目录可写
- AI Agent 支持 file_system 工具
- （可选）AI Agent 支持 Python 工具运行：cast_hexagram.py 真随机起卦；缺失时自动降级回 LLM 模拟随机
- （可选）AI Agent 支持 web_search / web_fetch 联网工具：ExplainHexagram 五卦联网详解；缺失时自动降级回《周易》本地原典解释

## 免责声明

本内容仅供传统文化学习与娱乐体验，不构成任何医疗、法律、金融或其他专业建议，不属于封建迷信活动。重要决策请咨询相关专业人士。所有输出均为 AI 生成内容（符合 GB 45438-2025 及 EU AI Act Art.50）。

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIAP V1.0.0. www.aiap.dev
