# Changelog

All notable user-facing changes to SoulBot are documented in this file.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/). The
governing version policy is defined in [GOVERNANCE.md](GOVERNANCE.md).
Historical development and Engine entries below are retained as records, not
claims of a public release or current qualification. SoulBot, SoulRun, SoulACP,
engines and skills have independent version namespaces.

## [1.0.1] — 2026-12-18

### Upgrading

- Native ACP auto-approval now defaults to `false` when `ACP_AUTO_APPROVE`
  is unset or empty. Review unattended deployments that relied on implicit
  approval. Explicit settings keep their existing precedence.
- Use `soulrun>=1.0.4` and `soulacp>=0.2.7`. The root development lock and
  bundled AISP Store instructions reflect the SoulRun requirement.
- For the external adapters, use Claude Agent ACP `>=0.118.1` or Codex ACP
  `>=2.16.1`. Claude Agent ACP requires Node.js 22 or later.
- The core package requires `opentelemetry-api>=1.45.2,<2`. Install the
  `observability` extra for the SDK and OTLP exporters. The AIBP Python
  tools require `filelock>=4.3.0,<5`.
- Four old chat bundles containing DOMPurify 3.4.17 have been retired.
  Refresh an older tab if the chat view fails to load, then reopen the
  saved conversation.

### Codex Web sessions

- Eligible Codex Web requests can use a restricted SoulRun command tool.
  It requires an active execution with no final Host tool schemas, no
  existing permission handler or additional MCP servers, and both automatic
  approval and provider fallback disabled. Each permission applies to the
  exact connection, session, call ID and arguments.
- Long replies now show page numbers when they span three or more pages.
  Each continuation gives the next offset and digest. The tool rejects a
  new command while a page remains unread.
- Reject a confirmation menu copied unchanged from the current SoulRun
  placeholder before requesting permission or running the command. A reason
  for skipping a question cannot override that check. When confirmation
  is required, supply the actual question and choices for the user.

### Security and privacy

- Only a reply from the matching session through a managed Web, Telegram
  or interactive CLI entry point can answer a pending question. Scheduled
  and synthetic input can still run when no question is pending.
- Remove `SOULBOT_API_KEY` and `TELEGRAM_BOT_TOKEN` from the managed ACP
  child environment, including inherited and explicitly supplied values.
  Provider credentials keep their existing configuration rules.
- Redact Telegram Bot API tokens in HTTP and bot logs at INFO and DEBUG.
  Limit exception details in supply waits, Run registration and heartbeat
  rollback logs. Omit raw session IDs and invalid probe times from supply
  wait logs.
- Check local Store packages before import and again in staging. Reject
  recognized credentials and package-specific private state. Filter private
  files from Web acceptance workspaces and check copied content.
- Extend Git and distribution checks to cover local CLI credentials, OAuth
  client files, populated credential fields and diagnostic captures. Exclude
  installed example packages while retaining public Store sources, templates
  and AIAP initialization schemas.
- Update the Web UI build to Vite 8.1.7 to address the development server
  vulnerability [GHSA-p4f5-76q4-ffq7](https://github.com/advisories/GHSA-p4f5-76q4-ffq7).

### Fixed

- Show an empty Engine View for a verified new session with no engine data.
  Listing runs checks access and session ownership without creating cache
  directories.
- Before resending pending questions or resuming supply probes after an
  upgrade, ask SoulRun to verify the run's engine version and build. Leave
  incompatible runs and their caches with the original engine.
- Send Telegram heartbeats only through the bridge that owns the target
  Agent. Its cached chats can include groups. Ordinary scheduled results
  still go to the originating user's cached chat.
- The bundled AIAP and AISP index tools preserve the previous index on
  invalid entry JSON and reject redirected paths and hard-linked index
  files. AISP identifiers must match their package directories.
- The bundled Yi Jing package (1.24.5) takes the file lock before the first
  write so concurrent first saves on Windows can wait for each other.

### Documentation and packaging

- Use `README.md` directly as the package description. Both README files
  link to the other language on the matching release tag.
- Align the English and Chinese installation guides, distinguish a PyPI
  install from a source checkout, and explain how to verify both archives.
- Document native permissions, managed credentials, supported SoulRun
  questions and Agent index checks. Explain how chat runs relate to
  engine history and when the Web UI reads the terminal Run journal.
- Add offline regression coverage for permission checks and Telegram
  delivery. Local HTTP checks cover workflow completion, references,
  persistence and normal shutdown without calling a model.


## V1.0.0 Release — 2026-12-04

### Web SSE shutdown

- Require `sse-starlette>=3.6.0,<4` for per-thread server exit state and HEAD
  response cleanup when the Web server and the background ACP MCP server use
  separate event loops.

### Connector and executor minimums — 2026-12-02

- Require public SoulACP >=0.2.7 and SoulRun >=1.0.1. Re-resolve the root
  development lock from PyPI and update the installation and ACP permission
  documentation.

### Connector minimum and framework input boundaries — 2026-11-10

- Require SoulACP >=0.2.6 and align current bilingual dependency documentation.
- Recommend Claude Opus 5.5+ or Codex 6.1 Sol+ in both README introductions.
- Bound Session event replay cursors before opening an SSE response.
- Reject catalog path aliases and invalid AISP discovery identities while
  preserving the template/example discovery contract.

### Documentation and generated configuration — 2026-11-08

- Align installation extras, locked dependency/CI facts, readonly context,
  Session lifecycle ownership, History scope and AISP handoff documentation
  with the current framework and its separately versioned dependencies.
- Generate the connector's actual `ACP_ENABLE_FALLBACK` and `ACP_AUTO_APPROVE`
  environment flags; preserve their existing false/true defaults and leave
  existing private configuration unchanged.
- Keep SoulBot Host, SoulRun executor and SoulACP connector responsibilities
  explicit across technical, bilingual, security and contribution guides.

### Configuration privacy and distribution hygiene — 2026-11-08

- Mask conventionally named credentials in URL query/parameter fragments.
- Log schedule trigger types and opaque SQLite diagnostic references instead
  of arbitrary trigger dictionaries, database paths or integrity output.
- Exclude dotenv variants and common private/runtime files independently of
  VCS metadata when building distributions, retaining exact sample files.

### Agent creation submission ownership — 2026-11-08

- Apply one in-flight admission guard to Create-button and Enter submissions.
- Keep the submitted name and template identity through completion so edits
  made while creation is pending cannot relabel its completion event.

### Session deletion admission and Store operation cleanup — 2026-11-07

- Decide stopped-session deletion permission inside the existing execution
  fence before retiring Provider bindings, keeping rejected deletion free of
  that side effect and preserving retirement before actual Session removal.
- Release completed Store download/install pending state even while its
  retained page is inactive, preserving in-flight duplicate guards and
  visibility checks for notices and catalog updates.

### Host shutdown handoff and message observers — 2026-11-07

- Coordinate already owned schedule metadata tails before the Host event loop
  exits, keeping bounded Cron stop separate from terminal I/O settlement.
- Preserve admitted message acknowledgements and persistent callback creation
  when optional observer enqueue raises an ordinary exception, with safe
  diagnostics and unchanged cancellation, Store and receiver error semantics.

### Heartbeat settlement and saved draft identity — 2026-11-07

- Drain heartbeat history writes and complete required Once settlement before
  propagating cancellation, retaining known receiver results without replay.
- Recognize a draft restored to its acknowledged submitted content while still
  preserving genuinely newer configuration edits and canonical secret masking.
- Export fixed release log snapshots separately from mutable runtime stdout,
  with explicit snapshot and optional current-prefix verification helpers.

### Configuration drafts, known results and SDK shutdown — 2026-11-07

- Reject ambiguous duplicate-secret placeholder edits without changing the
  stored file, while retaining explicit replacements and ordinary round trips.
- Preserve newer local configuration drafts through an earlier Save response,
  distinguishing saved, read-back and reload outcomes without extra requests.
- Keep completed receiver results when later schedule notifications time out,
  report the failing phase and drain receiver cleanup through repeated cancel.
- Coordinate admitted Stop calls with Manager shutdown and reject unsupported
  SQLite-memory Session paths with guidance to InMemorySessionService.

### Stop settlement, environment syntax and admitted state — 2026-11-07

- Recheck current durable results when Stop finds no local task, preserving
  natural completion without creating a conflicting orphan intent.
- Match dotenv assignment semantics in environment masking and placeholder
  restoration, retaining raw values and rejecting unsafe syntax without echo.
- Keep displayed chat messages bound to their Session through initial history
  loading, Send cancellation and later metadata refresh failures.
- Own a JSON value snapshot at schedule admission so caller template reuse
  cannot change accepted payloads or separate definitions from their timers.

### Confirmation ownership and bounded receipt cleanup — 2026-11-07

- Bind Session deletion and stopped-run escalation to the originally confirmed
  App/user/SID and operation, keeping late responses from targeting another App.
- Reclaim managed deletion receipts only through a bounded positive candidate
  set and exact identity checks, preserving newly created pending evidence.
- Isolate ordinary observer enqueue failures at Cron and ScheduleService
  notification boundaries while retaining execution, storage and cancellation errors.

### Live clocks, input provenance and terminal pruning — 2026-11-07

- Preserve an owned, unconsumed live one-shot timer through restore, including
  a due timer awaiting receiver admission; retain cold relative-delay policy.
- Persist optional Host-proven input origin and use it for historical schedule
  rows, preserving user roles and raw content without body-based inference.
- Keep bounded exact terminal-prune receipts so a lost commit acknowledgement
  can settle under the original owner without replaying execution or events.

### Recovery publication and coherent views — 2026-11-07

- Fence schedule recovery publication, timer installation and conditional
  terminal updates against newer acknowledged definitions or live execution.
- Read SQLite Session metadata and events from one short committed snapshot,
  preserving existing scope filters and metadata-only queries.
- Settle message and schedule cancellation markers while KeepAlive pages are
  inactive, retaining visible-page ownership and in-flight request deduplication.

### Once cancellation and message admission lifecycle — 2026-11-07

- Consume an already-started one-shot attempt when it is cancelled, retaining
  an unknown-outcome fact instead of automatically dispatching it again after
  an in-process scheduler restart.
- Reserve a message ID before persistent admission so a retiring local task
  cannot cause a duplicate rejection after a new pending request was saved.
- Separate restore scan idempotency from exact Service lease ownership; retain
  ownership across reset, cancellation and release failures until it is settled.

### Message terminal ownership and recent History — 2026-11-07

- Preserve acknowledged message terminal facts when recovery or a closed sender
  races another Service; qualify recovery and pending cleanup by admission and
  execution ownership instead of replacing a stale complete row.
- Keep active execution claims separate from the existing restore lease, using
  the current operational lock table without new business schema.
- Add a bounded recent-Session History capability and use it for Telegram
  previews; retain the original ascending History API and App isolation.

### Restore shutdown and History concurrency — 2026-11-07

- Track message restore admission through lease acquisition so shutdown drains
  the owned operation and cannot leave a late lease blocking its replacement.
- Keep in-memory History IDs, App ownership and read/delete snapshots coherent
  when framework integrations share the backend across event-loop threads.
- Converge competing legacy L2 migrations only after checking the exact duplicate
  column error and the resulting schema; preserve old rows and other SQL errors.

### Cancellation facts, App History and notification commits — 2026-11-07

- Cancel messages with an atomic nonterminal transition; preserve an already
  acknowledged result or unknown execution outcome instead of overwriting it.
- Bind official History writes, queries and deletion to the owning App. Existing
  unscoped rows remain unclaimed; their bare API access stays explicit.
- Merge same-scope notifications received during history loading so an older
  detail response cannot erase a newly displayed reply or block its recovery.
- Reject mismatched Agent registration names during loading and Runner building,
  reporting a safe diagnostic without renaming the Agent or SDK identity.

### Background activity, History commits and notification identity — 2026-11-07

- Reject trigger modifications on completed or cancelled schedules and keep
  automatic dispatch separate from explicit manual firing.
- Share CLI schedule/message activity with Agent deletion admission, retaining
  ownership through receiver close and framework worker cleanup.
- Fence Session-qualified History commits against cross-process Session
  deletion/recreation without changing database schemas or replaying execution.
- Carry durable notification Event identities to the UI and deduplicate within
  bounded conversation scopes, preserving independent equal-text reminders.

### Session generation, failed replies and resource admission — 2026-11-07

- Reject late event and last-Agent writes from an earlier Session lifecycle,
  including separate-process deletion and same-ID recreation, without replay.
- Restore partial Owner replies for explicit recoverable failed Host outcomes
  from the scoped Run journal while retaining pagination and watermark guards.
- Prepare targeted Store downloads outside the shared Agent mutation lock,
  recheck the original Agent and destination before publishing, and drain
  cancelled workers and retired backups without blocking unrelated admission.
- Retain Cron wrapper ownership before cancellable shutdown waits and prevent
  restart or event-loop migration from overlapping retiring callbacks.

### Session lifecycle and recoverable observation — 2026-11-06

- Keep the event loop schedulable while Once settlement waits for SQLite and
  drain started settlement workers before releasing schedule ownership.
- Give new Sessions a durable lifecycle identity, retire their provider bindings
  inside the deletion fence, and prevent same-ID recreation from resuming an old
  native conversation while preserving legacy Session bindings.
- Retry initial Run snapshot failures through scoped discovery without replaying
  execution requests or resetting an established transport's retry budget.
- Report resource mutation capability and reject single-file Agent resource
  changes before copying, downloading or creating a namesake directory.

### Schedule handoff, profile identity and observation — 2026-11-06

- Retain retiring schedule ownership through cancellation cleanup, defer busy
  callbacks without consuming Once triggers, and preserve completed facts across
  status-only pauses without rearming an already consumed task.
- Bind supported CLI profile selectors and effective credential identity to the
  captured Agent configuration while retaining supported environment inheritance.
- Discover and attach another page's active Run when the previous Send finishes;
  knowing a Run ID alone no longer suppresses disconnected fallback recovery.
- Advertise environment-editor capability for single-file Agents and reject
  unsupported writes explicitly without creating directories or editing shared env.

### Dispatch admission, configuration and terminal refresh — 2026-11-06

- Require acknowledged persistent message admission before invoking a receiver.
  Storage failures and uncertain acknowledgements do not replay execution;
  terminal persistence failures remain visible for metadata reconciliation.
- Freeze absent and explicitly empty Agent Provider controls as well as values,
  preserving unrelated environment inheritance and avoiding concurrent imports
  changing another Agent's requested policy.
- Continue authoritative Run recovery when an auxiliary Session-list refresh
  fails, with scoped notices that preserve received text and functional outcomes.
  The framework does not rerun requests to repair its presentation state.

### Host outcome, conversation scope and recovery — 2026-11-06

- Preserve unrecovered typed Runner errors in scheduled/message delivery; earlier
  child text does not turn an unknown outcome into a successful notification.
  Reconcile metadata without replaying model requests.
- Resume persisted paused user schedules with validated missing Cron jobs and
  rollback; expired or unanchored Once triggers are not silently restarted.
- Scope pending Stop actions to their conversation/Run and restore live failed
  replies from the complete journal while preserving received text on read errors.
- Include App in Provider-session ownership and rotation. New Runner requests do
  not reuse ambiguous legacy three-part mappings; direct legacy callers retain
  their explicit compatibility path.
- Reject unsupported explicit legacy Codex permissions before prompting, without
  fallback. Confirmed presets remain connector facts, not OS sandbox certification.
  New scaffolds leave permission variables unset; existing unsupported settings
  need an explicit configuration update rather than automatic widening.
- Expose optional recorded Host release/source/frontend metadata in `/version`
  and the UI header while preserving the package `version` field.

### AISP-shaped heartbeat assets — 2026-11-06

- New Agent scaffolds use `heartbeat.aisp.aisop.json` with an explicit AISP
  contract and flow. Heartbeats retain their direct Host path and existing
  `[heartbeat:skip]` or task-text results; no executor or result envelope is added.
- Prefer the new file and read legacy `heartbeat.aisop.json` only when the new
  path is absent. A malformed or unreadable new file never selects old tasks.
  Existing custom legacy programs are not overwritten or merged with a new empty
  template; when both files exist the new file deliberately takes precedence.
- Preserve heartbeat seed identities, clocks and history. Only complete audited
  empty standard documents may skip the model, with order-sensitive verification
  for the new JSON flow and the original digest contract for legacy documents.

### AISP-shaped Agent prompt assets — 2026-11-06

- Load basic Agent guidance from a bounded `prompt.aisp.aisop.json` beside
  `agent.py`. The example and scaffold share one template; invalid or oversized
  replacement assets fail loading while a previously served Agent remains live.
- Assemble opted-in Host prompts as complete JSON at the SoulACP boundary,
  preserving provider trust placement, native tool results and Engine bindings.
  Plain-text Agents keep their existing instruction contract.
- Preserve SoulRun's prepared instruction and blocks without rewriting them;
  heartbeat still uses its directly loaded AISOP program without an Engine turn.
- Bound static assets to 12 KiB raw / 8 KiB compact and recheck actual structured
  request estimates before model dispatch. The asset format does not certify an
  AISP skill package, runtime enforcement, native roles or token billing.

### Scoped output and lifecycle failure recovery — 2026-11-06

- Require verified Host ownership and source identity before expanding Engine
  references for response-bus and history consumers; unresolved references remain
  literal without changing canonical events or native reports.
- Retain exact deletion-reservation cleanup ownership across uncertain writes;
  retry metadata reconciliation without replaying Session callbacks or execution.
- Recover interrupted Owner replies when a Run becomes failed during snapshot
  loading or stream attachment, preserving complete saved replies and UI guards.
- Stage Agent reload bookkeeping until load, preparation and Runner construction
  succeed. Failed reloads keep the served Agent and its Engine registrations.
- Classify outer Host owner-directory storage failures with the existing
  pre-admission publication error instead of an unclassified server error.

### Failure interactions and reply recovery — 2026-11-06

- Publish a new Host Engine owner only after its complete metadata is flushed,
  using an exclusive atomic rename. Interrupted staging cannot become a corrupt
  final binding; existing owners and corrupt historical bindings remain protected.
- Coordinate Session deletion with pending terminal reconciliation. Content-free
  deletion receipts preserve proof across Managers without replaying execution.
  A failed lease-stop write can be retried by normal shutdown before Store close.
- Recover interrupted replies by invocation, author, branch and reply identity;
  a Child final no longer hides an Owner's already received partial text.
- Accumulate contiguous typed channels in chunks and materialize at consumption,
  preserving byte order and existing budgets without copying every prior prefix.

These changes belong to the SoulBot framework. SoulRun remains the execution
authority; SoulACP remains responsible for authentication and ACP transport.

### Host ownership, settlement and resource recovery — 2026-11-06

- Check the complete Host user ownership before reading or mutating native
  Engine caches. Preserve existing native session IDs; a physical Engine SID
  remains bound to its first proved Host owner. Cross-user reuse and ambiguous
  legacy ownership fail before Agent callbacks or native preparation.
- Retain metadata-only terminal settlement intent after transient journal
  failures, with bounded reconciliation and phase-specific diagnostics. Never
  replay the Runner or business tools to repair journal state.
- Bound raw typed ACP notifications and retained response text across message
  and thought channels. Exceeding the Host budget preserves partial output and
  reports a started, non-replayed failure.
- Retain failed closing ACP pools for cleanup retry and expose pending cleanup;
  closed pools cannot be borrowed again.
- Refresh a returned/remounted Engine panel after its pending end action settles,
  and restore zero-event Run terminal metadata without replacing prior history.
- Prepare Agent-owned generated catalogs before qualification source freeze.
  These are framework changes; installed SoulRun/SoulACP and business-package
  versions remain independent.

### AISOP Single-Protocol Unification — 2026-11-02
- Discover only `.aisop.json`; keep both Mermaid and structured JSON flow under
  `user.content.aisop.main`. Flat blueprints retain `workflow` and `flow` with
  the canonical `aisop` identity. Prompt and function loading use the same identity.
- Retire AISIP extensions, content keys and execution protocol declarations with
  explicit migration diagnostics. This is a legacy-input contract change, not
  a removal of JSON flow support or a promise of legacy API compatibility.
- Update the bundled classifier template to its independent 2.0.0 contract:
  canonical-only discovery/output, including cache, shortcut and recursive paths.
  Preserve the prior four files in the maintenance backup; do not inherit their
  quality scores as qualification of the new template. Natural routing quality
  remains unverified. Component licensing remains separately unresolved.
- Preserve installed business programs, old runs and records. Source changes do
  not switch the live entry point, deploy a package or imply a public release.

### Documentation and Local Qualification — 2026-11-02
- Align nullable/required/strict tool descriptions, Stop versus navigation,
  completed-history display and independent canonical Host supplement sources.
- Correct installation extras and prerequisites while retaining `soulacp>=0.2.5`
  and `soulrun>=1.0.0`. The legacy root lock is not a qualified current lock;
  availability from a reviewed SoulRun package source remains a prerequisite.
- Separate the SoulBot Host, SoulRun Engine, SoulACP client and provider CLI
  responsibility and permission boundaries. Correct the staged MCP guide's
  wire-shaped configuration and compatibility-path explanation.
- Retain the recent multiline credential URL masking, unsafe synchronous-tool
  pending barrier, thin SoulRun package checks, lightweight session identity
  reads, tool-schema alignment, pinned Store blob verification and dev proxy fixes.
- Local Windows Python 3.12.9 qualification of those runtime changes recorded
  232 passing targeted tests with 2 skips, 189 passing follow-up tests, 499
  frontend tests, and 80 passing source-readback tests with 1 skip. Groups overlap.
  The wider run retained 14 failures: 13 missing old pilot-fixture paths were
  corrected and verified; one 50ms Store timing case passed unchanged in isolation
  but its original failure remains recorded. Existing unrelated lint debt is not
  claimed resolved. These counts are not a new full CI or platform-matrix pass.
- No new provider-model or Ubuntu qualification is implied. Source recovery is
  not deployment to an already running Web process. No public release is claimed.
- Bundled classifier licensing metadata remains unresolved; do not publish on
  the assumption that the root license silently resolves that component scope.

### Earlier Unreleased Maintenance Record

The following entries retain the component baseline used at their original
verification; they do not describe today's dependency versions.

### Fixed
- Bound ACP MCP bridge graceful shutdown and retain the owned server/thread
  when cleanup is incomplete; prevent parallel restart until cleanup finishes.
- Raise the optional OpenTelemetry API/SDK/OTLP exporter security floor to
  1.45.1 and qualify a coherent public dependency set in isolation.
- Require MCP Python SDK 1.30.0 or newer within 1.x to close both ends of
  GET/SSE channels on normal disconnect, error and cancellation. Add ownership
  regressions without suppressing ResourceWarning or changing authorization.
  SoulACP remains 0.2.1; its transport implementation is unchanged.

## Execute Engine [6.14.21] — 2026-07-31

### Added
- Execute Engine completion now requires machine-owned, trace-bound governance
  verification. The verifier physically reads every root AISOP program,
  computes canonical v1.0, checks every required metadata copy, and persists
  evidence through a reserved writer that generic cache updates cannot forge.
- CI dynamically verifies governance hashes for every bundled governed AIAP,
  retains explicit Ubuntu Python 3.11-3.14 and Node 22/24/26 matrices, and adds
  a focused Windows Python 3.12 smoke job for dependency closure, Ruff,
  documentation, Engine budgets, governance, and the complete non-live suite.
- Run Journal diagnostics now distinguish open, heartbeat-fresh, and stale
  runtime instances; maintenance safely prunes expired leases only when they do
  not own an active Run.

### Fixed
- Execute Engine terminal completion now fails closed on missing, malformed,
  cross-trace, or drifting governance evidence while keeping functional status
  separate from governance and dispatch status.
- Session ordering now has a deterministic `last_update_time`, `created_at`, and
  ID tie-break across memory and SQLite backends. Telegram therefore restores
  the same current Agent and pagination order on Windows and Linux.
- Explicit Run cancellation now waits for the owned task's cleanup before it
  returns, removing a Python 3.13 scheduling race between durable terminal state
  and local resource release.
- Browser persistence now degrades safely when `localStorage` is absent or
  denied. This fixes Node 26 Vitest startup without changing normal browser
  persistence.

### Verification
- A clean Windows Python 3.12 environment passed dependency closure, Ruff,
  documentation, Engine budgets, governance, and 2,742 non-live tests; 13
  platform skips and 12 manually isolated live tests remained explicit.
- Native WSL2 Ubuntu Python 3.11, 3.12, 3.13, and 3.14: 2,752 non-live tests
  passed per version with zero skips; Ruff, documentation, compile, Engine
  budgets, governance hashes, security, package, and wheel-smoke gates passed.
- Linux Node 22.23.1, 24.18.0, and 26.5.0: 62 frontend tests and npm audit passed
  per version; all three versions and Windows generated identical bundles.
- All 12 authenticated live-provider tests passed under manual authorization:
  eight Claude Code paths and four Codex paths. They remain excluded from normal
  pull-request CI.
- The Windows smoke job is locally reproduced but remains explicitly unverified
  on GitHub Hosted Actions until this workflow is committed and normally pushed.

ACP output ownership, Web/Telegram one-response streaming, Markdown rendering,
`SHOW_THOUGHTS`, target AIAP business rules, retry timing, and native Execute
Engine resume remain unchanged.

## Execute Engine [6.14.12] — 2026-07-28

### Fixed
- L2B delivery observation now distinguishes complete boundary-guarded Engine
  and business frames from unguarded canonical-looking examples in public ACP
  reasoning, preventing false duplicate failures without weakening missing-guard
  detection.
- Completed `no_match` direct replies remove top-level temporary staging files,
  and Router progress reapplies the concrete user language after tool results.
- The concrete execution context is injected before the large render contract so
  the Provider sees the per-turn language lock first.
- `Event.is_final_response()` no longer classifies a persisted plain
  `role=user` request as an Agent final response. Host-owned
  `skip_summarization` direct results retain their explicit terminal behavior.

ACP output ownership, Web/Telegram one-response delivery, Markdown rendering,
`SHOW_THOUGHTS`, retry timing, and native Execute Engine resume are unchanged.

## [1.0.0] — 2026-07-20

### Security
- ACP adapters now bind each pool to a frozen construction-time policy and
  launch-credential snapshot. Diagnostics and structured serialization expose
  opaque configuration/authentication-source references while excluding raw
  environment values and MCP configuration.
- Agent, model, and tool callbacks now receive capability-bounded context
  facades instead of raw Session services, EventBus, command, or artifact
  handles. Tool bodies retain explicit artifact/Event capabilities; this API
  narrowing is not represented as an untrusted-code sandbox.
- The opt-in `SOULBOT_QUOTA_CAPTURE_FILE` diagnostic now treats object keys, provider/model labels, and dynamic exception/type names as untrusted: paths, credentials, e-mail addresses, long identifiers, secret-bearing fields, and non-finite values are scrubbed before persistence. Captures have a global traversal budget, a 64 KiB final limit, exclusive creation with mode `0600` where the OS honors it, complete-write/fsync handling, and no absolute-path success log.
- `SOULBOT_CMD` payloads now use strict JSON parsing: duplicate object keys and non-finite constants (`NaN`/`Infinity`) are rejected before command dispatch.
- ACP, command, tool, scheduler, message, plugin, API, and telemetry failures now expose only privacy-safe structured summaries on durable and user-visible surfaces.
- Schedule and agent-message routing identities are host-owned: model-provided sender, channel, and user values are overwritten, persisted, and propagated so deferred work cannot impersonate another Agent or enter another user's session.
- Remote Web/API binding requires `SOULBOT_API_KEY`; browser Basic auth, API Bearer/custom-header auth, loopback-only default CORS, and constant-time key comparison are enforced.
- Observability health responses no longer disclose absolute host paths, and prompt-injection telemetry no longer records prompt previews.
- Agent Markdown is sanitized with DOMPurify and served with CSP and browser hardening headers; API bodies and SSE queues now have explicit size bounds.
- Event replay is opt-in, dead letters omit payloads by default, provider-session cache keys pseudonymize every user identity, and durable span exports strip free-form exception/status details.
- Store, Agent, AISOP/AISP, environment-file, command, and plugin paths now reject traversal and symbolic-link escapes; command execution uses explicit service/action allowlists and bounded parsing.
- Synthetic secret-redaction fixtures are assembled at runtime, preventing repository secret scanners from mistaking test data for live provider credentials.
- Python and npm dependency audits report no known vulnerabilities at the 2026-07-20 baseline; CI now scans release archives for provider tokens, private keys, local workspace paths, unsafe members, and unexpected source-tree payloads.
- AIBP password authentication now reads the declared OS keyring backend when selected, and OAuth token revocation uses a fixed HTTPS endpoint with a bounded `requests` call instead of a generic URL opener.
- Session HTTP/SSE operations now carry and filter the complete persisted `app_name + user_id + session_id` identity, preventing cross-user stream crosstalk while retaining same-session Agent switching.
- Session creation and run endpoints now reject user or Session IDs containing `/` before persistence or execution, preventing list-visible records that no HTTP detail, delete, or SSE route can address.
- The browser CSP no longer permits external image or script origins, and every new-tab link declares `noopener noreferrer`.
- The built-in `search_history` tool now derives its effective user from the current tool Session instead of a process-wide default, preventing cross-user history reads while preserving user-defined tools with the same name.
- Deferred schedule and Agent-message work now persists only an internal, 8 KiB allowlisted W3C trace carrier; unsupported headers, non-ASCII values, line breaks, malformed durable metadata, and public-surface disclosure are rejected or safely degraded.
- Schedule/message identifiers and durable JSON are bounded and strict: unsafe IDs, booleans masquerading as depth, non-finite numbers, oversized payloads, and malformed decoded shapes cannot enter executable state.
- Web UI request streams, background EventSource connections, and history loads are owned by the selected Agent/Session identity. Switching context aborts active fetches and invalidates queued callbacks, preventing a late response from appearing in another conversation.
- Agent settings reads and writes are bound to the captured Agent identity and view generation. A late environment response cannot expose Agent A configuration in Agent B's editor, and a save completed after navigation still reloads the Agent that was actually written.
- Message, schedule, observability, and AIAP/AISP Store views now reject responses that no longer own the active request, trace selection, protocol, or repository. A late trace-detail response cannot be displayed under another trace identity, remote package metadata cannot cross repository labels, and unmounted operational pages cannot receive asynchronous state writes.
- AIAP/AISP Store metadata is normalized to bounded scalar and string-list fields before it reaches the Web API. Malformed local manifests, recursive/container-shaped display fields, oversized summaries, and unbounded tool/usage lists can no longer break or inflate the catalog response.
- Store catalog state is resource-bounded per API process: successful snapshots use a 16-entry LRU, distinct in-flight listings are capped at 16, and each listing has a strict end-to-end deadline. Timeout releases every shared HTTP waiter with `504` immediately while the cancellation-resistant worker remains counted until it actually settles; same-repository misses still share one task without transferring cancellation ownership to an individual caller.

### Reliability
- Invocation-wide tool-call and Parallel-branch budgets are reserved before
  coroutine/task creation and emit low-cardinality OTel decisions. Model
  history is projected from the immutable Session ledger by complete Turn,
  using event and conservative token budgets without copying the full visible
  history or deleting audit Events.
- Cancellable Web reads now combine AbortController ownership with generation
  fences across Agent, Session, Store, Message, Schedule, Observability, and
  chat views. Mutations remain non-abortable after dispatch and reconcile
  against server truth after partial failure.
- The ACP Client MCP bridge now rejects legacy `sse-starlette` runtimes that share one shutdown event across event loops, with an actionable reinstall command. The supported `>=3.4.6` runtime keeps SSE shutdown state thread-local, so the main Web server and the loopback MCP server can serve streams from separate Uvicorn loops without repeated `bound to a different event loop` failures or incomplete ASGI responses.
- Claude ACP Python tools now use an authenticated loopback Client MCP bridge instead of prompt-embedded pseudo tool calls. MCP captures the model's structured selection, SoulBot executes the function once through its existing callback/timeout/State/Event lifecycle, and canonical per-turn JSON-RPC request references make call acceptance and completed-result retrieval idempotent without collapsing distinct same-argument request IDs. FunctionCall IDs preserve exact ACP-session affinity without enabling cross-session reuse. Authenticated MCP request bodies are capped at 2 MiB and 1024 ASGI chunks before FastMCP dispatch; malformed, duplicate-key, non-finite, or invalid-UTF-8 JSON is rejected at the bridge boundary. Claude system instructions use task-local trusted ACP Session metadata even when no tools are declared; dynamic policy no longer multiplies pools, and a changed policy rotates the provider Session because Claude does not apply changed append metadata to an existing conversation. Claude Session prompts carry only the latest real user message rather than text-simulated role history. Streaming remains active for tool-bearing turns; framework-owned scheduling arguments cannot trigger duplicate execution during result retrieval; cross-provider fallback fails closed when a system instruction or tools are present because it cannot preserve the trusted role, native call identity, or exactly-once execution.
- OpenTelemetry trace and metric providers now share one process Resource and `service.instance.id`; initialization is process-thread-safe, BSP sampling/queue/delay/batch/timeout settings are range-checked before provider installation, invalid settings surface as a CLI configuration error, and one file exporter instance serializes complete JSONL batches.
- One-shot ACP diagnostic writes now serialize in-process callers, retry short `os.write()` calls, fsync only complete payloads, and remove an incomplete exclusive file after write failure so a failed writer cannot race another thread into permanently consuming the capture slot.
- Store cache invalidation now advances a generation fence, so a catalog fetch started before a package download or repository removal cannot repopulate stale local-version data afterward. Local version files are read with a 1 MiB cap in observed worker threads and malformed JSON/YAML degrades to an empty version instead of failing the whole catalog.
- JSONL span reads stop at the file-size snapshot captured before opening the file. Concurrent exporter appends are deferred to the next API read instead of crossing the configured observability byte window, and boolean or non-integer read limits are rejected explicitly.
- SQLite-backed Session services that resolve to the same database now share process-wide turn and schema-initialization locks across FastAPI, Telegram, and other event loops. Event commits merge deltas against freshly loaded durable state inside an immediate transaction, preventing stale service instances from overwriting each other.
- Direct Session `State` writes before a non-partial Event and `LlmAgent.output_key` updates are owned by that Event. State written by a Runner-managed custom Agent after its final `yield` receives an internal terminal Event; errors, cancellation, and rejected tail persistence roll back only unowned writes, so live State, SQLite, and replay remain aligned while `temp:` values stay process-local.
- Before/after Agent callback State ownership now advances only after the callback Event is accepted; rejected persistence restores both State and `end_invocation` instead of leaving a committed-looking live mutation.
- Agent-message restore, dispatch, cancellation, and shutdown now preserve terminal database status even under repeated cancellation or a late advisory-lock acquisition; EventBus unsubscribe also recognizes recreated bound-method objects.
- Synchronous registered command actions run in worker threads and share the same invocation timeout path as asynchronous actions, keeping the runtime event loop responsive.
- Session deletion waits for any in-process turn with the same full identity, scheduler completion is finalized atomically, and blocking schedule/message/heartbeat SQLite operations are moved off API event loops.
- SQLite stores close every short-lived connection deterministically; in-memory artifact/history services isolate mutable values through defensive copies, and cache flush distinguishes caller cancellation from a cancelled save worker.
- SQLite Session 与 History 的惰性建表现在可安全协调 FastAPI、Telegram 等不同事件循环的并发首次访问；失败或取消会释放连接并允许后续重试。
- Session 事件持久化在取消恰逢 SQLite commit 时会等待提交结果，再决定保留或回滚内存变更，避免 durable state 与 live state 分叉。
- 同步 FunctionTool 在线程中运行，延迟求值标注、PEP 604 union、Pydantic 参数和 async callable object 使用统一路径；并行工具各用独立 State 快照，失败、异常或超时工具不能污染 live Session。
- Agent 创建和热重载仅在新 Runner 构造成功后原子发布共享 registry/runner，并继承 EventBus 与 CommandExecutor；构造失败不会留下 phantom Agent。
- 旧 schedule JSON 重放使用 `INSERT OR IGNORE`，即使 `.bak` 重命名失败也不会在下次启动覆盖 SQLite 中更新过的任务状态。
- SQLite history 对 `%`、`_` 和反斜杠执行字面量搜索；Store 安装拒绝 symlink、submodule 和未知远端条目类型；Plugin start/stop 对顺序重复调用幂等。
- 可观测性 API 丢弃 NaN/Infinity，并以最早 span 开始到最晚 span 结束计算完整 trace 窗口，保证输出为合法 JSON 且 duration 语义一致。
- ACP prompt, stream, partial-response, protocol, pool-acquire, and unknown-outcome failures retain structured control semantics and prevent unsafe prompt replay after a request may have started.
- Interrupted ACP prompts now delegate recovery to an Execute Engine-owned checkpoint controller. Each stable failure point may resume in the same invocation at most three times after 10/30/60-second waits; cancellation does not consume an attempt, durable semantic progress opens a fresh point while timestamp/audit churn does not, and a corrupt ledger fails closed. A completed run with unknown final delivery reuses its original cache/turn/trace for native resume, while an already persisted response is not followed by a second error. The synthetic four-line instruction requires a physical Engine reread and native resume without adding host-generated Web or Telegram text.
- Long ACP turns now surface content-free, independently throttled tool/plan/reasoning activity in the Web UI with elapsed/last-activity timing and a per-request Stop control. Activity frames never persist or count as completion, full-queue cancellation cannot deadlock on a terminal marker, intermediate tool events cannot masquerade as a final response, raw ACP payloads stay private, and unknown outcomes provide an explicit same-Session recovery action without replaying possible writes.
- Provider CLI sessions are now owned by an opaque `Agent + user + SoulBot Session` identity instead of the ambiguous `Agent + user` pair. Independent Web conversations can expand the physical ACP pool concurrently, while the same Provider session remains serialized; ambiguous legacy mappings are not inherited by conversation-scoped requests. Acquire-timeout details now distinguish `session_contention` from `physical_capacity` without exposing Provider session IDs.
- Local artifact cleanup now protects execution caches, pipeline caches, version histories, and evolution snapshots even when Git ignores them, preventing a size-maintenance command from deleting active resume state or governance evidence.
- ACP requests carry request-scoped Agent identity, and live pool diagnostics expose an allowlisted runtime snapshot without sessions, credentials, environment variables, or exception text.
- Streaming OTel TTFT attributes retain native timer precision, preserving the invariant that time-to-first-token cannot exceed total span duration.
- Package version metadata now derives from `soulbot.__version__`, and SoulACP `0.2.0` is the minimum supported runtime.
- CI now covers Ubuntu Python 3.11-3.14, Node 22/24/26, the independently locked AIBP tools on Python 3.10/3.14, full-repository Ruff, frontend audit/build, package/Twine checks, and a GitHub manual-run entry point.
- Frontend CI now fails when a production build changes tracked assets or creates/removes static bundle members, so the Python package cannot silently ship a Web UI older than its frontend source.
- Session list/create/delete state now has a monotonic Agent ownership generation, including A -> B -> A protection and explicit empty-state invalidation. Bulk deletion always settles and refreshes server truth before surfacing a partial failure, while browser persistence consistently uses `window.localStorage` across supported Node/jsdom versions.
- Agent list and CLI identity reads now use latest-request ownership, Agent details use invalidatable generations with in-flight deduplication, and successful create/delete responses update known local truth without being reclassified as failures by optional follow-up reads. The Agents page tolerates individual detail races instead of remaining on an infinite loading state.
- Message and schedule refreshes now use latest-start-wins generations, preserve the last known list when a refresh fails, and apply a successful cancel response locally before optional reconciliation. Observability list/health reads settle independently, stale filter and span results are discarded, removed selections reconcile to a valid trace, and polling does not overlap an active list refresh.
- The Web UI API helper now merges caller headers with its JSON default, accepts successful empty/204/205 responses, bounds HTTP error text, and reports malformed successful JSON with a stable API error instead of a raw parser exception.
- AIAP/AISP Store catalog reads are owned by `protocol + repository + generation`; every protocol or repository switch reloads the selected catalog, and download/install progress is keyed by `protocol + repository + package` so same-name entries cannot share action state across stores.
- SoulBot conversations again preserve history when switching Agents, while provider CLI sessions remain Agent-scoped; duplicate session creation is consistent across memory, SQLite, and HTTP 409 responses.
- SQLite session/history stores use WAL and 30-second busy waits; history limits and optional owner filters prevent accidental unbounded or cross-user session queries.
- Core wheel imports no longer require the optional OpenTelemetry extra, and CI now installs the built wheel in a clean core-only environment.
- Telegram and generic rate-limiter identity maps are LRU-bounded; plugin lifecycle rollback, cross-loop event delivery, and schedule/message persistence have deterministic cleanup behavior.
- Fire-and-forget EventBus publishing now checks for a running event loop before constructing its coroutine, eliminating the unawaited-coroutine warning during synchronous schedule restoration while preserving normal asynchronous delivery.
- Scheduler CRUD is safe across the FastAPI and Telegram threads, task cancellation is marshalled onto the owner event loop, and stale task completions cannot overwrite a concurrent cancel or trigger modification.
- Cron, message restore, Telegram polling, interactive CLI, and API shutdown paths now own and await their background work explicitly; web mode has one Cron owner instead of attempting to start the same scheduler from private Telegram loops.
- FastAPI lifecycle registration works with both older releases and versions that expose event handlers only through `app.router`.
- Trigger parsing rejects booleans, non-finite numbers, invalid ranges, and malformed weekdays; restoration isolates corrupt rows and no longer converts relative one-shot delays into invented post-restart deadlines.
- `start.py` now resolves the candidate `soulbot` package without executing it and requires it to come from the current checkout, checks core runtime modules and the multi-loop SSE contract, and verifies any editable-install repair in a fresh interpreter before launch. `--check` recognizes the same directory, package, and single-file Agent layouts as `AgentLoader`, rejects names the runtime would skip, and returns a non-zero status whenever Python, source identity, runtime, CLI, or Agent discovery is not ready. CLI discovery reports Claude Code, Codex, and OpenCode.
- Memory TTL comparisons use a monotonic clock, while file-cache expiry retains a wall-clock value only for restart persistence; deterministic tests cover clock shifts without real sleeps.
- Concurrent turns for one composite session identity are serialized through a ref-counted process-wide lock scoped by backend namespace, preventing cross-loop lost updates and out-of-order event persistence without blocking unrelated sessions.
- Agent-message tasks are tracked, cancelled, awaited, and closed on their owning event loops; all runtime modes restore pending work, while a live process can no longer lose its restore lease merely because the advisory-lock age elapsed.
- Failed one-shot and interval jobs now advance their trigger after each attempt, preventing one-second retry storms and repeated execution of a failed one-shot job.
- Web and API-only modes now share one mutable Agent registry and the same history, schedule, message, heartbeat, EventBus, command, and provider-session services. New turns snapshot the current Agent, so hot reload reaches existing scheduler and Telegram Runners without changing an in-flight turn.
- Daily heartbeat runs now use a dedicated machine identity and Agent-specific Session instead of the most recently active interactive Session, preventing a wakeup from resuming an unrelated user's ACP workflow. A heartbeat with no non-empty final response is recorded as a failure rather than an empty successful execution.
- API run endpoints delegate Session creation entirely to Runner's full-identity lock; oversized input and deleted Agents are rejected before creating or reclassifying a Session. `RunConfig` now rejects booleans, strings, non-finite timeouts, and invalid numeric bounds.
- ACP pools are synchronized across runtime threads, owned by their creating event loop, included in `codex-acp/*` capability discovery, and closed per loop during API, Telegram, and interactive-CLI shutdown without terminating another active entry point's pools.
- Telegram background startup now waits for PTB `post_init`, reports build/authentication/polling initialization failures to the caller, honors stop requests during startup, and uses structured concurrency so a rendering failure cancels the stream producer and releases the Session lock.
- Replaced or explicitly cancelled plugin tasks remain tracked until their cleanup completes; removing or globally stopping an `INITIALIZED`/`ERROR` plugin now runs the same deterministic stop path as a running plugin.
- Command timeout validation happens before coroutine construction, and timed-out actions return `outcome_unknown: true`; non-idempotent work is never represented as known-cancelled when a worker thread or external side effect may still finish.
- Pydantic-backed FunctionTool parameters reject all incompatible input shapes before invocation without echoing sensitive values. Synchronous and asynchronous Agent callbacks share one path, cancellation propagates through parallel tools, and partial-only model streams persist an explicit incomplete-stream failure.
- Model callback overrides now share the provider response classifier for structured errors, FunctionCalls, commands, and final text. Invalid or failed callbacks roll back State and control changes, while successful State writes receive an internal event boundary before provider work begins.
- Ordinary provider exceptions can now be recovered with `on_model_error_callback` without replaying the request. No-op and invalid recovery callbacks roll back State/control changes, cancellation and framework deadlines remain non-overridable, and EventBus diagnostics retain only the exception type.
- Model requests now deep-copy Session content and generation defaults before callbacks or adapters can mutate them, and callback/provider outputs are copied again when converted into Events. Dynamic instructions support async `InstructionProvider` functions through detached `ReadonlyContext` snapshots, while Agent/model callbacks isolate Session history, Agent tree fields, RunConfig, branch, and invocation counters and propagate only transaction-owned State plus validated `end_invocation` control.
- Model history now preserves hierarchical branch visibility and applies `max_history_events` only at complete user-turn boundaries, so nested agents retain ancestor context and tool responses cannot be orphaned by a raw Event slice. Empty payloads no longer consume the window, and invalid `include_contents` modes fail during Agent validation.
- Agent naming now has one fail-fast contract across runtime construction, scaffolding, discovery, and HTTP management. Runtime-compatible hyphens remain supported, while branch delimiters (`.` and `@`) and the end-user author name `user` are rejected before they can make routing or history ownership ambiguous.
- Agent trees now enforce one parent and one tree position per instance with atomic construction, while navigation detects malformed parent/child cycles instead of hanging or overflowing recursion. `LlmAgent` transfer schemas reserve `transfer_to_agent`, require unique direct-child names, resolve the declared owned child identity instead of a global same-name DFS match, and persist a privacy-safe `INVALID_AGENT_TRANSFER` Event for invalid extension-provided targets.
- Workflow execution now revalidates attached Agent-tree ownership before extension code runs. Parallel branches receive detached mutable RunConfig/context values, propagate accepted `end_invocation`, stop and close siblings on escalation, and roll back provisional direct-consumer State/control when Event delivery is rejected. Loop iteration bounds now require a positive integer at construction and runtime.
- Tool callbacks run against a per-call isolated Session and InvocationContext. A before-tool override still passes through the after-tool callback, failed after callbacks cannot commit tool State, and before-agent short-circuits preserve `LlmAgent.output_key` without allowing after-agent content to overwrite it.
- Nested dict/list State mutations are now detected at every commit boundary and persisted as Event deltas. State construction, snapshots, commits, external delta application, and SQLite rollback use detached ownership so later live mutations cannot rewrite prior audit records.
- Each tool receives isolated RunConfig controls and JSON-like context while the live Agent registry is exposed through a read-only membership snapshot. Model adapters now fail closed with `INVALID_MODEL_RESPONSE` when they return a wrong type, a partial in non-streaming mode, a partial after final, or multiple final responses.
- Tool, AgentTool, Context state-override, and Parallel branch Sessions now deep-copy Event objects as well as their list container, preventing isolated code from rewriting a parent or sibling's persisted content/actions through shared mutable history.
- Agent create/delete/reload operations are serialized and cancellation-safe: blocking filesystem/import work runs off the event loop, a fully constructed Runner is atomically published, and symlinked Agent directories or `.env` files are rejected.
- Agent creation rollback now clears environment and import caches as well as scaffolded files. Reload/delete evict only the exact private module namespace owned by that Agent, so similar names cannot remove each other's `sys.modules` entries.
- Schedule/message SQLite migrations preserve deferred trace context, strict serialization rejects invalid JSON, and list/restore skips only corrupt rows while direct lookup still reports corruption.
- The clean-install test client is the directly declared `httpx2` package and tests import it explicitly, removing accidental dependence on legacy `httpx` pulled in by unrelated extras. The OTel file-export test now runs in a fresh subprocess instead of using an order-dependent platform skip.

### Added
- Opt-in local OTel JSONL retention provides once-per-day atomic rotation,
  zstd/gzip compression, age deletion, and a total-byte budget with
  content-free diagnostics and failure isolation.
- `tools.repo_size_report` and CI classify tracked source, generated mirrors,
  governance snapshots, runtime data, and build caches, then enforce tracked
  total, single-file, and base-relative growth limits without modifying files.
- Agent trees expose immutable edges, stable `agent_path` identities,
  `find_agent_by_path()`, `find_agents()`, and ambiguity-failing
  `resolve_agent()` lookup.
- Repository documentation now has an English/Chinese authority map covering
  canonical sources, mirrors, package-local copies, and generated/history
  evidence. CI validates tracked Markdown links, anchors, UTF-8, balanced code
  fences, fenced Python syntax, local absolute path leakage, and high-risk
  credential shapes, plus path/size/SHA256 consistency for active embedded
  snapshot manifests.
- English and Chinese dependency-policy documents distinguish root Python compatibility floors from exact lock-file ownership, and record runtime matrices, audit commands, and the intentional TypeScript 7 compatibility exception.
- Dependabot now proposes weekly grouped updates for root Python, standalone AIBP Python, frontend npm, and immutable GitHub Actions pins.
- **AISP V1.0.0 support (dual-protocol runtime)** — the engine natively runs
  AISP directory packages (`*_aisp/`) through their canonical
  `aisp.aisop.json` entry alongside AIAP programs.
  Package registries are generated, not hand-maintained: folders are the source
  of truth, `aiap/aiap_list.py` / `aisp/aisp_list.py` produce the caches, and a
  missing or stale cache self-heals on the next turn.
- **Contract red-line hard gates** — `aisp_contract.non_negotiable` rules bound
  via `enforced_by: "<node>.<step>:sys.assert"` are enforced by the engine on
  both agent-dispatched and inline execution paths: a failing red-line
  assertion HARD_FAIL-halts the run (no retry, no degrade) and surfaces the
  triggered rule to the human. Each run leaves an audit trail
  (`redline_map_audit_run` in the execution cache).
- **Routing ask-principle (Axiom 0)** — when several packages cover the same
  intent and the user did not explicitly name one, the router presents a
  numbered candidate list and waits for the user's choice instead of silently
  picking. Protocol words that describe the *product* (e.g. "create an AISP
  skill") do not count as naming an executor.
- **aisp_store** — seven bundled AISP skills: `aisp_creator_evolution` v1.1.0,
  `commit_message_helper` v1.2.0, `webapp_testing` v1.3.0,
  `mcp_builder` v2.0.0, `yijing`, `random_draw`, and `redline_breach_test`
  (a probe that deliberately violates its own red line so you can verify the
  hard gate halts on your machine).
- **Creator default landing** — newly created skills land in `aisp_store/`
  (delivery ≠ install): nearest-`aisp_store` resolution with a
  sibling-directory fallback; an explicit `output_path` always wins.
- `templates/basic` now ships `aisp/` (registry generator + `_shared/`
  cross-skill resource directory with its concept README).

### Fixed
- One-shot ACP quota diagnostics now anchor relative capture files to the
  authoritative Agents data directory across Web, API, Run, and Telegram
  entry points without depending on optional OTel initialization. Regression
  tests also lock the shared-versus-Agent dotenv contract and ACPLlm wiring.
- Replaced the stock Vite frontend README and obsolete generic MCP guide with
  SoulBot-specific build, bundle, provider, and trust-boundary instructions;
  repaired AIBP/AISP table-of-contents anchors and removed AISP scaffold links
  and validation commands that pointed to files not shipped by the scaffold.
- Corrected Function Tool documentation to use registered ACP model IDs, state
  the default `parallel_safe=True` contract, mark stateful examples as serial,
  and preserve `outcome_unknown` on timeout guidance.
- Replaced the account-specific Claude model in README, guide, and generated
  environment examples with SoulACP's stable `claude-acp/sonnet` alias, and
  clarified that `python -m soulbot` still requires an importable installation.
- Generated Agent environment files now document the Telegram user allowlist
  and bounded transient-routing cache, and accurately state that the shipped
  Codex values opt into workspace writes, no approval prompts, and network.
- Reconciled the AIBP safety-reporting specification with the package's
  configurable provisional endpoint, human-confirmation gate, and explicit
  pending/not-sent failure semantics instead of leaving an operational `TBD`.
- `/message/health` is registered ahead of the dynamic message-id route and is reachable again; its counts come from one SQLite snapshot.
- Parallel workflow cancellation propagates as cancellation instead of being converted into a branch result, and final Agent output state is no longer skipped when a streaming consumer closes immediately after receiving the event.
- The AIBP tools package now declares its top-level modules explicitly, owns its pytest root, resolves password credentials from env or keyring consistently, and passes 110 tests on Windows and Linux.
- Foreground Ctrl+C now stops the process immediately: the ACP auto-resume
  loop no longer fights user shutdown (zero-progress circuit breaker, shutdown
  gates before resume, uvicorn exit signal honored).
- Agent-to-agent messages now retain the initiating Web/Telegram user and channel across SQLite restore and callbacks; legacy message databases gain the routing columns automatically.
- Weekly Cron calculation includes the exact seven-day boundary, and malformed persisted schedules no longer prevent later valid entries from restoring.
- Telegram thread shutdown now exits `run_polling` through its event loop and joins the worker thread instead of invoking an application-only stop method that leaves polling alive.
- Batched pending-message restore is tracked and cancelled before service shutdown, preventing later batches from spawning after close.
- The bundled basic template is included in normal Ruff CI coverage and no longer carries import-order, unused-import, or needless-format-string violations.
- `resolve_target` store-scope and POSIX-path capture bugs in the creator
  toolchain.
- Message IDs now use full UUID entropy and SQLite rejects duplicate immutable IDs instead of replacing prior routing/audit records.

### Changed
- The unimplemented `distributed` extra and its Redis/asyncpg dependencies
  were removed; package metadata and documentation no longer imply that
  SoulBot ships Redis or PostgreSQL runtime backends.
- Ruff is upgraded to 0.16 with an explicit, version-independent lint policy.
  The baseline no longer changes with Ruff defaults and adds focused checks for
  callable detection, loop closure capture, zip length contracts, and mutable
  production class state; the standalone AIBP tools package owns the same policy.
- FastAPI assembly now uses explicit runtime state, lifecycle ownership, and
  domain router factories for Agent, Session/SSE, Store, schedules/messages,
  observability, and system routes while preserving the OpenAPI contract.
- Direct Python dependencies, optional extras, quality/security/release tools, frontend packages, and GitHub Actions were refreshed to the latest stable versions verified on 2026-07-20. TypeScript remains at 6.0.3 because the latest `vue-tsc` 3.3.7 is not compatible with TypeScript 7.0.2.
- The source distribution now contains only `src/soulbot` and release documentation required to build the wheel; examples, frontend sources, tests, CI metadata, and local tool configuration no longer inflate the PyPI sdist.
- `agent.py` registry handling externalized to generated caches
  (`aiap_list.json` / `aisp_list.json`); routing discipline hardened — explicit
  naming is absolute, execution runs continuously to a designed gate
  (`sys.io.confirm` / user gate) or HARD_FAIL, with no mid-run
  "shall I continue" pauses.
