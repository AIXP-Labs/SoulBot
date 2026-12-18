# Changelog

## [1.24.5] — 2026-12-12

- Acquire the package lock before writing its first byte. Concurrent first saves on Windows now wait for the lock without writing to a locked range. Existing timeouts and idempotent replay are unchanged.

## [1.24.4] — 2026-11-05

- Separate read-only history from required confirm, approved clear and cancellation audit nodes.
- Validate actual Engine decision/scope before delegating to the sole writer; consume each binding once in its original locked recoverable audit transaction. No repeated clearing of later data.
- Preserve legacy trusted-caller writer API; consistency checks are not an OS sandbox or unforgeable capability. Remove unsupported fixed-timeout promise.
- Align actual save stdout and topic retention declarations; preserve all historical score/ledger provenance. Scoped maintenance only, no fresh Creator full evaluation.

## [1.24.3] — 2026-11-05

- Atomically written bodies have durable body-free temp ownership before data; locked recovery cleans only pinned owned orphans. Unknown legacy paths remain with explicit incomplete status.
- Snapshot/clear cannot silently hide unresolved temp bodies. No broad dotfile deletion; existing failed inputs and unrelated host captures remain outside this cleanup.
- Preserve 16KB limit, variant receipts and all historical chain/score provenance; scoped local maintenance, no new full Creator evaluation.

## [1.24.2] - 2026-11-05

### Fixed
- Read history/memory through one locked snapshot; pending is RECOVERY_REQUIRED, never ghost history/empty state. Explicit recover-storage can restore existing pending or initialize a missing coordination directory once, then retry the read once; no fake confirm/clear or filesystem bypass.
- Enforce recurring-topic retention with episodes in the same transaction/audit, strict identities/dates/counts, UTC day precision, expired-topic count reset and protected same-day LRU.
- Correct ShowHelp/clear scope: business history and enabled memory only. Chat, engine captures/caches, report copies and native materials have separate lifecycles; no universal deletion or expanded traversal authority is claimed.
- Use a standalone qualified machine-count reporting contract; explicit SoulBot formatting preserves original text/evidence and only inserts newlines. Source guard is unchanged and still rejects wrong counts/fake IDs.
- Refresh actual imports/raw tool digests including delegated guard lock creation. Preserve 16KB and artifacts variant.

### Qualification
- Scoped local maintenance only; no fresh Creator full-quality measurement. All nine historical attestation entries and historical scores remain sealed; prior current maintenance note is archived byte-for-byte in maintenance_history. Only real final local receipts may support the new maintenance entry.

## [1.24.1] - 2026-11-05

### Fixed
- Require one safe UUID4HEX per logical save and a unique `_tmp_record_<ID>.json`; explicitly reuse `--operation-id` for recovery/replay and reject content conflicts.
- Coordinate history, enabled memory, purge and audit under one package lock/recoverable transaction. Persistent-state read/commit errors preserve old data and payload; remove direct file-system fallback and partial-success purge/memory rules.
- Route ViewHistory clear through the tool after real `sys.io.confirm`; only approve clears history and enabled memory, with independent audit retained. Reject/timeout are audited cancellations; no model direct-clear exception or blind approve retry.
- Declare lock/internal state scope, bounded 200 metadata-only completed receipts, protected pending payload consumption and audit operation-key tombstones. Preserve 16KB record/4KB memory limits and active artifacts interface.

### Maintenance evidence scope
- Version/hash declarations are synchronized for this patch. Historical score values, pipeline run IDs, evolution history and sealed attestation entries retain their provenance and original blocks.
- No full Creator evaluation was performed. Only actual local governance/code-integrity/regression receipts may support a maintenance entry (`all_pass=false`, `NOT_PERFORMED`, `NOT_REASSESSED`); no new quality score is claimed.

## [Unreleased]

### Fixed
- Align the MCP governance hash with the unchanged 1.24.0 AISOP canonical digest; retain the original helper hashes and historical evaluation records.
- `tool_dirs/save_record.py` now labels each newly written episodic-memory item with `ai_generated=true`, `ai_provider=soulbot`, and `content_type=ai_generated_divination_cultural_learning`.
- Preserve the legacy bare-array memory format and existing entries; historical provenance is not inferred or backfilled. The existing post-serialization 4 KB entry limit includes the added labels.
- Refresh the helper's raw-byte SHA-256 and size in `mcp_tools/mcp_server.json` for the declared Code Trust Gate integrity check.

### Maintenance scope
- This is an unreleased maintenance fix. Existing version headings, AISOP program bytes, quality measurements, and attestation history retain their original provenance. Offline validation and its limits are recorded in docs/09SoulBot/codex/09; no new Creator quality evaluation is claimed.

## [1.24.0] - 2026-09-17

### Added
- `main_hexagram_texts_v1.json`：六十四卦经传包内本地数据文件（schema_version 1.0.0，140105 B，sha256 f8eb168d…）。按 `king_wen_no` 索引，1–64 全覆盖零缺口；每卦五层——`judgment`（卦辞）/`tuan`（彖传）/`great_image`（大象辞）/`lines[]`（爻辞）/`small_image`（小象辞），五层零空值；乾坤两卦含第七爻（用九／用六）与 `wenyan`（文言）。来源为公有领域古籍（CC0 1.0），`provenance` 记 12 个字段，`per_file_receipts` 64/64 载有逐文件上游修订号与 sha256。

### Changed
- **[LEVEL_B]** `InterpretHexagram` 取文纪律反转为 LOCAL-FIRST：先读包内 `main_hexagram_texts_v1.json` 成文，`web_search`/`web_fetch` 自本版起只作校验或补充、不再是取文主路径，且**绝不以联网结果覆盖本地正文**；两者冲突时以本地正文为准并显名披露分歧。数据文件缺失、JSON 不可解析或该卦条目缺失时，降级回既有联网行为并记 `WARNING HEXAGRAM_TEXTS_UNAVAILABLE`（附缺失的 `king_wen_no`）——降级绝不静默。声明落在 `main.aisop.json` 的 `system.content.description`。
- **[LEVEL_C]** 单条历史记录字节上限 10 KB → 16 KB，三处同步：`shared_constraints` 声明、`SaveRecord` 步骤正文、`tool_dirs/save_record.py` 的 `MAX_RECORD_BYTES = 16 * 1024`。`SaveRecord` step1 新增要求：调用脚本前先按上限裁剪 `interpretation_summary` 等长字段，一次通过，不依赖脚本层截断重试。

### Quality
- ThreeDimTest（Standard 层，C×0.25 + I×0.45 + D×0.30）：C=4.5714 / I=4.4615 / D=4.65（P23 协调 d6 4.5→5.0 后），终态加权见 quality_baseline.json，Grade S，traffic YELLOW，blocking 0。
- 同轮两位独立评分者：Generate1 4.5928 / Generate2 4.5305，差 −0.0623；草案在两次评分之间逐字节相同（`5691485846c53090…`），故属判据读法差异而非质量退化。与上一版 4.8169 的比较属跨周期跨权重口径，不可直接相减。
- SIMULATE：边覆盖 26/26、前置条件 11/11、全枚举 21 条路径；变异 5/5 KILLED。

### Verification
- `tool_dirs/aiap_schema.py --json`：`status PASS`，blocking 0，advisory 4（均为 R7 自指版本标签滞后）。
- 数据文件核验：`king_wen_no` 覆盖 1–64 精确无缺无重；五层零空；乾坤 7 爻 + 文言齐备。
- `save_record.py`：`10 * 1024` 残留 0 处；上限求值为 16384（文件内无字面量 16384，纯文本检索会误判）。
- **诚实披露**：包内 `aiap_schema.py` 独立捕获变异 5 例中的 1 例——它已产出 `orphans` 与 `assert_without_required` 事实却未接线为门禁（已埋点未接线），其余 4 例由流程外判据捕获。

### Known limitations (honest disclosure)
- 经传正文的**逐字核验抽样为 7/64 = 10.9%**，非普查。**不得声称「64 卦经传已逐字核验」**；数据文件自身亦明载 “Sampling is not census”。
- GB 45438-2025 §4.1/§4.2 的条款号仍为 `citation_unverified`。
- `.version_history/` 无历史 `quality_baseline.json`，QRG2 三版累计漂移窗口不可构成，本轮记为 `NOT_COMPUTABLE` 而非 PASS；多版本回归、YELLOW 持续性升级、分数轨迹与维度趋势分析本轮全部不可用。已登记为下一周期最高 ROI 修复项。
- 本轮识别但按用户声明范围刻意未施加的缺陷见 `quality_baseline.json::deferred_advisories`，未混入本版。

## [1.23.0] - 2026-09-11

### Added
- `tool_dirs/save_record.py`: the deterministic single writer for `yijing_history/` and `yijing_memory/` (declared-schema validation, atomic write, 365-day / 100-record lazy purge with audit events, untrusted-by-default sanitisation and bounded update of `recurring_topics` / `recent_episodes`, one JSON result, payload consumed). SaveRecord.step1 / step3 now run it; model-written scripts are no longer allowed there. Motivation: production cache/16 (04 series doc 43 §4.1) — a crashed ad-hoc script, two leaked transport keys and a trigram-symbol typo, three self-corrections in 214 s.
- Structured `tool_dirs` declaration and `mcp_tools/mcp_server.json` list the new tool (`writes_files: true`, write scope declared); `code_properties.file_writes` is now true for exactly that file.

### Fixed
- Start.output carries `user_input` (= `user_input_validated`), so the `Required: user_input` assertions of NLU and CastHexagram are machine-satisfiable (caches 8 / 11 / 16 all logged `REQUIRED_FIELD_MISSING`).
- `recurring_topics[].last_seen_date` is written as a date (YYYY-MM-DD); the tool normalises the field the ad-hoc script had written as a full timestamp.

### Verification
- Repo tests `tests/test_aisop/test_yijing_save_record.py` (schema, memory scopes, sanitiser rejection and cleaning, retention + cap purge with audit, structured exit codes, payload confinement); engine conformance check; governance TRI-SYNC. Not a Creator pipeline run.

## [1.22.3] - 2026-09-10

### Fixed
- Replace every `{DIR_OF_PROGRAM}` and `{workspace_dir}/soulbot_yijing_divination_aiap/` placeholder in main.aisop.json with the explicit `<程序目录>` wording, defined once in `shared_constraints.program_dir` as the parent directory of `program.entry_path` in the next-node reply. Under the v7 engine `{workspace_dir}` is the engine directory, so three production CastHexagram visits (04 series doc 41) reported a missing episodic-memory directory that SaveRecord then wrote to correctly.
- `runtime.timeout_seconds` 120 -> 1800: production v7 runs took 13–26 minutes; the value is a whole-execution advisory (AIAP §19, RUN_TIMEOUT_ADVISORY), not a node budget.

### Verification
- Offline: placeholder scan (zero `{DIR_OF_PROGRAM}` / `{workspace_dir}` left in main.aisop.json), JSON validity, governance TRI-SYNC (`governance_hash.py --verify-only`), node count and function keys unchanged. Not a Creator pipeline run; no market or divination run.

## [1.22.2] - 2026-09-01

### Fixed
- Preserve `raw_user_message` as audit evidence while deriving one deterministic `divination_question` by stripping only declared leading invocation prefixes.
- Use `divination_question` consistently for repeat matching, CastHexagram output, SaveRecord persistence, and episodic topic extraction.
- Keep legacy `--question` compatibility while making `--raw-user-message` the preferred authority path.

### Verification
- Prefix variants, exact-match history convergence, unrelated-colon preservation, and deterministic hexagram mapping tests pass.

## [1.22.1] - 2026-09-01

### Fixed

- Added a deterministic, read-only repeat-history scanner that returns every valid exact same-question record in the 24-hour window, newest first.
- Excluded `.audit_log.json`, `SUSPECT`, expired, invalid JSON, and invalid-schema records from repeat counts.
- Made the complete tool result authoritative for the CastHexagram HSAW menu, so singular placeholders cannot truncate multiple prior matches.
- Added the scanner to the structured tool declaration and fail-closed SHA-256 manifest.

All notable changes to `soulbot_yijing_divination_aiap` are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Level taxonomy: **[LEVEL_A]** structural · **[LEVEL_B]** functional · **[LEVEL_C]** incremental.

## [1.22.0] - 2026-08-25

Evolve cycle, 16 accepted items (2 LEVEL_A / 5 LEVEL_B / 9 LEVEL_C), MINOR.
Pipeline run `e850c1ff-7b3f-4128-aa92-f5fd5a913ce4`. governance_hash `c8a23695`.

### Added
- **[LEVEL_A] A1** — Declared a structured `tool_dirs:` block in `main.aisop.json` system content and
  `AIAP.md` front matter, so the Code Trust Gate finally has a structured declaration to fire on for
  `tool_dirs/cast_hexagram.py`. A security control you bypass by not declaring is not a control.
  Ships `mcp_tools/mcp_server.json` as a hash manifest (`server_enabled: false`) so the paired
  `DependencyCheck.step5` clause (b) demand is satisfied in the same cycle rather than left as a break.
- **[LEVEL_C] C7** — Added `tool_dirs/aiap_schema.py`, an AISOP structural self-check tool, so ValidateStep
  can take a deterministic path instead of `fallback_cognitive`.
- **[LEVEL_B] B5** — Landed per-version `.version_history/v{X.Y.Z}/` snapshots. This cycle establishes the
  baseline frame only; score trajectory / QRG2 / QRG4 need a second frame before leaving
  `insufficient_data`.
- **[LEVEL_B] B6** — Session-length reminder and crisis-resource routing in `Start` / `GiveAdvice`. The
  reminder is expressed in turn count, not wall-clock: a Pattern A program has no reliable own timer and
  must not make a promise it cannot observe.
- **[LEVEL_C] C6** — Wired the `stage_timings` instrumentation contract
  (`shared_constraints.stage_timings` + `system.content.observability`). Consumer side only this cycle;
  no target run has emitted rows yet, and it is recorded as an empty consumer rather than a measurement.
- **[LEVEL_C] PA-2** — Added `tags[]` to each of the 6 `agent_card.json` skills. This is the only one of
  the six ProtocolAlign items that is not barred by the AGENT_CARD GUARD.

### Changed
- **[LEVEL_A] C-adv-3** — `tool_dirs/cast_hexagram.py` now emits stderr diagnostics and exits non-zero on
  internal error. Auto-escalated from LOW by the AGING rule after two deferred cycles.
- **[LEVEL_B] B1** — Settled CAC 《人工智能拟人化互动服务管理暂行办法》 applicability as **not applicable**,
  argued from the Art.2 text so the finding is re-testable rather than asserted.
- **[LEVEL_B] B2** — Post-effective compliance review of EU AI Act Art.50, scope narrowed to what the disk
  actually shows.
- **[LEVEL_B] B3** — Surfaced the COPPA 2026 §312.10 written retention policy in the user-visible notice
  instead of leaving it in governance prose only.
- **[LEVEL_C] C3** — Merged 7 verbatim-duplicated regulatory-provenance passages
  (1308 chars measured on disk, against Research1's 503-char estimate) into
  `shared_constraints.compliance_provenance` and referenced it.
- **[LEVEL_C] C4** — Corrected the self-contradicting trust_level justification `No network access
  required`, which was false against this same front matter's `web_search` / `web_fetch` `open_world: true`
  declarations. A governance statement that contradicts the tool table is worse than no statement.
- **[LEVEL_C] C8** — Recorded the score-inheritance provenance in `quality_baseline.json`, then resolved it
  (see Fixed).

### Fixed
- **[LEVEL_C] C1** — Aligned `SaveRecord` `[ASSERT] Required` key naming with what upstream nodes actually
  emit; `hexagram_data` was produced by neither `CastHexagram` nor `InterpretHexagram`.
- **[LEVEL_C] C2** — Repaired the divergence between `evolution_history` and `attestation_chain` by
  **appending** corrective rows (v1.21.2, v1.21.3, plus a governance_hash correction note for v1.21.1).
  Sealed prior rows were byte-preserved; an append-only governance ledger is not rewritten.
- **[LEVEL_C] C5** — Package hygiene: removed stale `.bak` files and superseded snapshot residue, while
  explicitly preserving this run's live pre-evolution rollback set under `.evolution_snapshot/`.
- **Score facade removed** — `weighted_score` had been inherited unmeasured from the v1.21.0 run 45bae093
  across 1.21.1, 1.21.2 and 1.21.3. This cycle re-measured all three blocks and wrote MEASURED v1.22.0
  numbers with an explicit scoring-method marker. The recorded score moves **4.953 → 4.8169**; that is the
  facade being removed, not the program getting worse. Cap-neutralised and method-aligned, the real
  like-for-like movement is −0.025.

### Quality
| Metric | v1.21.0 (inherited) | v1.22.0 (measured) |
| --- | --- | --- |
| weighted_score | 4.953 | **4.8169** |
| grade | S | **S** |
| cognitive / intrinsic / detail | 4.957 / 4.969 / 4.930 | 4.4571 / 4.9615 / 4.900 |
| scoring weights | C·0.35 + I·0.35 + D·0.30 | **C·0.25 + I·0.45 + D·0.30** (standard authority) |
| cognitive ceiling | none | **4.5 [INDEPENDENT_AGENT]** |
| simulate | 43/43 GREEN | 60 scenarios, 52 PASS / 8 YELLOW / 0 RED — YELLOW |
| validate | 125/129 | 27/34, 0 RED, 0 blocking |
| nihil density | 0.0119 GREEN | 0.03239 GREEN |

P23 reconciliation moved d6 4.5 → 5.0 and d10 4.5 → 4.8. d10 was re-measured at 4.8 rather than
5.0 because the R7 version-self-label finding is still open against `system.content.description`;
ReviewPresent had projected 4.823 on the optimistic d10 = 5.0 assumption, and that 0.006 gap is
disclosed rather than smoothed.

The two scoring methods are not comparable; the deltas above are reported side by side rather than
subtracted. QRG1/QRG2 both pass on the arithmetic independently of the method-change exemption.

### Deferred
- **PA-1, PA-3, PA-4, PA-5, PA-6** — withdrawn by the human at `choice_64571127a462c814` in favour of
  obeying the AGENT_CARD GUARD. `agent_card.json` stays AIAP-native snake_case; no waiver record was
  written.
