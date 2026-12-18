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

The CI targets and locked frontend dependencies are recorded in
[`DEPENDENCIES.md`](../DEPENDENCIES.md).

## Install and run

Use a disposable Git checkout with its own Python environment. The PyPI
archives omit the frontend sources. Choose a new directory outside the
checkout for test Agents and runtime data, and an unused loopback port.
These examples use `../soulbot-web-dev` and port 8081.

From the isolated checkout root, with its Python environment active:

```bash
python -m pip install -e ".[sqlite]"
npm --prefix frontend ci
soulbot create web_demo --output-dir ../soulbot-web-dev
soulbot web --agents-dir ../soulbot-web-dev --host 127.0.0.1 --port 8081 --no-telegram --frontend-watch
```

Open `http://127.0.0.1:8081/dev-ui/`. This backend serves the UI and API on
the same port. Run `create` only once. Keep provider and model settings in
`../soulbot-web-dev/web_demo/.env`. Set process-wide options such as API
authentication in the backend process environment or `../soulbot-web-dev/.env`.
Never copy a live Agent's `.env` or data directory. Sending a chat request
requires a configured provider and can incur charges.

`--frontend-watch` runs the local Vite build in watch mode. It can replace
the checkout's committed static bundle, including compatibility assets.
Use a separate clean checkout for package verification. To serve the existing
bundle without starting the watcher, pass `--no-frontend-watch`.

The standalone Vite development server (`npm --prefix frontend run dev`)
requests port 3000. Check the URL Vite prints for the actual port. Its proxy
forwards configured routes, including `/run` and `/run_sse`, to
`http://127.0.0.1:2026` even when another backend is running on 8081.
If 2026 belongs to another service, do not send requests through that proxy.

Two independent backend checks can return HTTP 403 through a proxy.

- `Untrusted Host authority` means the HTTP Host failed validation. By default
  a loopback listener checks the local name and listener port on every method.
  An explicit `SOULBOT_ALLOWED_HOSTS` list replaces the default list.
- `Untrusted request origin` means a browser write failed the origin check.
  The default `SOULBOT_CORS_ORIGINS` lists only `http://127.0.0.1:5173` and
  `http://localhost:5173`. It does not include port 3000.

For local development, use `http://127.0.0.1:8081/dev-ui/` with the workflow
above. For a deliberate proxy deployment, review both settings in the
[security policy](../SECURITY.md) and keep authentication enabled.

### Empty Engine View

Check the selected Agent and session before resending anything. A new session
can legitimately return `200` with `[]` from `engine/runs`. The Session Run
snapshot tracks the chat request, not the engine cache. Use the selected
row's `cache_name` and pass its `source_id` and `trace_id` when available.
A missing or ambiguous cache is not an empty success. Refresh the original
session's list; do not fall back to another session or a guessed path.
See [the API guide](../GUIDE.md#engine-history).

## Verification

Run these commands from a clean verification checkout after
`npm --prefix frontend ci`. Vite clears its output directory before building.
Reserve `build/web-ui-check/` for disposable output. Keep `--outDir` in the
command to preserve the committed files in `src/soulbot/server/static/`.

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
[`static-compatibility.sha256` in the source checkout](https://github.com/AIXP-Labs/SoulBot/blob/v1.0.1/frontend/static-compatibility.sha256). The Python package
uses both sets of reviewed assets. Production maintenance uses its issued
static manifest.

## Display and recovery

Long-running ACP requests expose throttled `ExecutionActivity` categories
(`tool`, `plan`, and `reasoning`) plus local elapsed time. These activity metadata
omit raw commands, paths, arguments, and tool payloads. This is not a blanket
redaction guarantee for ordinary ACP text, which may contain such information.
The backend applies `SHOW_THOUGHTS` once, using only the standard
`agent_thought_chunk` type, before ordinary `Content` reaches any connector.
The frontend must never repeat that policy or infer thoughts from text. Chat
appends every permitted text delta to one request-owned reply object without
labels, translation, L2 removal, or separate reasoning panels. A final
cumulative snapshot contributes only a
previously unseen suffix. The final Event is persisted in Session SQLite for
history display. Completed replies are read from saved Session content; active
runs load a bounded durable snapshot and then follow SSE after its cursor.
Reading history does not call the model or re-execute nodes.

### Terminal journal recovery

For terminal Runs, `needsTerminalJournal` in `src/views/ChatView.vue` requires
`last_seq > 0` and one of these status and error-code pairs.

| Run status | Eligible error codes |
|---|---|
| `CANCELLED` | `RUN_CANCELLED` |
| `INTERRUPTED` | `RUNTIME_INTERRUPTED` |
| `FAILED` | `ACP_PROMPT_INTERRUPTED`, `RUN_FAILED`, `RUN_ENDED_WITHOUT_FINAL` |

Keep the status notice separate from the saved response. A partial reply
recovered this way can still belong to an unfinished business task.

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
