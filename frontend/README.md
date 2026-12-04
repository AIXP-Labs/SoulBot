# SoulBot Web Dev UI

Vue 3, TypeScript, Pinia, Vue Router, and Vite power the Web Dev UI served by
SoulBot at `/dev-ui/`. The production build is embedded in the Python package
under `src/soulbot/server/static/`.

## Requirements

- Node.js `^22.18.0 || ^24.11.0 || ^26.0.0`
- npm with the committed `package-lock.json`
- A SoulBot backend for interactive development

These Node floors also satisfy the declared engines of the committed transitive
packages; an older Node patch in the same major line is not necessarily supported.

The exact tested Node versions and dependency baseline are recorded in
[`DEPENDENCIES.md`](../DEPENDENCIES.md).

## Install and run

Use an isolated source checkout with its own Python environment. Create a
separate Agent parent directory inside that checkout, such as `dev-agents`,
with a disposable Agent subdirectory and its own configuration and runtime
data. Choose an unused loopback port distinct from the production port. The
example uses 8081.

From the isolated checkout root, with its Python environment active:

```bash
python -m pip install -e ".[sqlite]"
npm --prefix frontend ci
soulbot web --agents-dir dev-agents --host 127.0.0.1 --port 8081 --no-telegram --frontend-watch
```

Open `http://127.0.0.1:8081/dev-ui/`. The isolated SoulBot backend serves the UI
and its API on that port. `--frontend-watch` uses local Vite to rebuild the
isolated checkout's static files. Use `--no-frontend-watch` to turn it off
explicitly.

The standalone Vite development server (`npm run dev`) listens on port 3000
and forwards its configured API routes, including `/run` and `/run_sse`, to
`http://127.0.0.1:2026`. Use the `--frontend-watch` workflow above on a host
where production uses 2026.

## Verification

Run these commands from the isolated checkout root. `--outDir` writes to
`build/web-ui-check/`. A build with Vite's default output would empty and
recreate `src/soulbot/server/static/`.

```bash
npm --prefix frontend audit --audit-level=moderate
npm --prefix frontend test
npm --prefix frontend run build -- --outDir ../build/web-ui-check
```

`npm test` runs the Vitest suite once. `npm run build` performs Vue/TypeScript
type checking before the Vite production build.

Review Vue and TypeScript changes together with their generated hashed assets.
On each configured Node version, CI compares a separate build with the active
committed bundle and verifies the compatibility assets against
[`static-compatibility.sha256`](static-compatibility.sha256). The Python package
uses both sets of reviewed assets. Production maintenance uses its issued
static manifest.

Long-running ACP requests expose throttled `ExecutionActivity` categories
(`tool`, `plan`, and `reasoning`) plus local elapsed time. These activity metadata
omit raw commands, paths, arguments, and tool payloads. This is not a blanket
redaction guarantee for ordinary ACP text, which may contain such information.
The backend applies `SHOW_THOUGHTS` once, using only the standard
`agent_thought_chunk` type, before ordinary `Content` reaches any connector.
The frontend must never repeat that policy or infer thoughts from text. Chat
appends every permitted text delta to one request-owned reply object without
labels, translation, L2 removal, or
separate reasoning panels; a final cumulative snapshot contributes only a
previously unseen suffix. The final Event is persisted in Session SQLite for
history display. Completed replies are read from saved Session content; active
runs load a bounded durable snapshot and then follow SSE after its cursor.
Specific incomplete failures may use the journal to recover committed display
content. Reading history does not call the model or re-execute nodes.
The current recovery allowlist is a `FAILED` Run with events and error code
`ACP_PROMPT_INTERRUPTED`, `RUN_FAILED`, or `RUN_ENDED_WITHOUT_FINAL`; arbitrary
unknown failures are not silently treated as the same case.

Host `engine_canonical_supplement` events are an independent trusted projection,
not ACP text. Preserve their source and ordering checks without clearing,
rewriting, or reconciling them into the original ACP buffers. Legacy reasoning
Events remain readable for old Sessions.

Navigation detaches the subscriber. Stop explicitly POSTs to the owned Run's
cancel endpoint and then detaches the stream; a failed stop request is reported.
Host cancellation is best effort, does not imply a business decision to abandon
the Engine run, and cannot roll back completed writes. An Engine run's actual
state determines whether a later message may resume it.

## Security boundary

- Agent-controlled Markdown is rendered through the shared sanitizer; changes
  to Markdown rendering require hostile-input tests.
- API authentication, CSP, CORS, request-size limits, and remote-bind policy
  are backend contracts. A successful local Vite render does not validate
  those deployment controls.
- The backend permits images only from its own origin or `data:` under the
  deployed CSP. Sanitizer/jsdom tests and the Vite dev server do not establish
  that a real browser enforced those headers or blocked a network request.
- Never put provider credentials, API keys, user content, or local absolute
  paths in frontend source, fixtures, screenshots, or the committed bundle.
- `npm audit` covers known package advisories; it does not replace review of
  DOM injection, stale-response ownership, authorization, or SSE lifecycle.

See [`docs/README.md`](../docs/README.md) for the repository documentation map
and [`SECURITY.md`](../SECURITY.md) for the deployment baseline.
