# SoulBot Dependency Policy and Verified Baseline

For this checkout, read Python requirements from `pyproject.toml`, the resolved
development graph from `uv.lock`, and CI targets from the workflow. The tables
below distinguish those three sources from dated checks in the
[changelog](CHANGELOG.md). A matrix entry describes a target. Use the run
for the exact commit to determine what passed.

For the Chinese version, see [DEPENDENCIES_CN.md](DEPENDENCIES_CN.md).

## 1. Version Policy

- Most root Python dependencies declare a floor and a major-version ceiling.
  Ruff uses a narrower minor-version range. SoulACP, SoulRun, certifi and
  Windows-only tzdata declare only a minimum. An installation can therefore
  resolve versions newer than those tested in this checkout.
- The frontend is an application artifact. `frontend/package-lock.json` is authoritative
  and must be updated with `frontend/package.json`.
- The standalone AIBP email tools support Python 3.11+ and use a universal lock at
  `examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools/requirements.lock`.
- GitHub Actions are pinned to immutable commit SHAs. The release tags are retained in
  comments for auditability.
- Root Python dependency tables record declared compatibility floors, not a lock or a
  promise that every clean install resolves the same transitive graph. Capture a concrete
  environment with `python -m pip list --format=freeze` when exact evidence is required.
- Direct package names must match the imported distribution and be verified in a clean
  standard-`pip` environment. A successful resolution in an existing `uv` environment is
  not sufficient because unrelated transitive dependencies can mask a misspelled package.

## 2. Runtime Matrix

| Surface | Declared / target range | CI target or separately recorded baseline |
|---|---|---|
| SoulBot Python | >=3.11 | 3.11, 3.12, 3.13, 3.14, 3.15 |
| Frontend Node.js | `^22.18.0 \|\| ^24.11.0 \|\| ^26.0.0` | 22.23.1, 24.18.0, 26.5.0 |
| AIBP tools Python | 3.11+ | Ubuntu CI on 3.11 and 3.14 |
| Matrix CI host | Ubuntu latest | Python and Node matrices above |
| Windows matrix | Windows latest | Non-live suite and separate native symlink jobs on Python 3.11–3.15 |

The Windows 3.15 CI cell sets `PYYAML_FORCE_LIBYAML=0`, PyYAML's supported
pure-Python build option. PyYAML 6.0.3 has no cp315 Windows wheel, and its default
source build requires Microsoft C++ Build Tools. This is an explicit build variant,
not evidence that a plain install without a compiler works. Other matrix cells
use the normal install. Matrix entries are CI targets, not a hosted-run receipt.

Python 3.10 reached end-of-life on 2026-10-01 in the official
[Python version lifecycle](https://devguide.python.org/versions/). AIBP 0.2.0 now
requires Python 3.11 or newer to admit its security updates. Historical Python 3.10
checks remain historical results, not current support. SoulBot's own Python 3.11 floor is unchanged.

### External Codex ACP CLI

SoulBot recommends installing the separate npm package
`@agentclientprotocol/codex-acp>=2.16.1` for the Codex backend.
Install or upgrade it with `npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"`.
The adapter bundles its compatible `@openai/codex`; updating a separate global
Codex CLI does not update the adapter. This is not a Python `soulacp` version
constraint. Record the resolved adapter and bundled Codex versions after installation,
and wait for active tasks to finish before upgrading or restarting the host.

### Optional Claude Code CLI override

The Claude ACP adapter selects its bundled Claude Code by default. An operator
can set `CLAUDE_CODE_EXECUTABLE` to a separately managed executable. For the
normal SDK initialization path of [Claude Agent ACP 0.118.1](https://github.com/agentclientprotocol/claude-agent-acp/blob/v0.118.1/src/claude-cli.ts),
use Claude Code 2.1.327 or later when setting that override.
Authenticate the selected CLI with `claude-agent-acp --cli auth login`.
Check the adapter's actual version and the account's advertised model
before relying on an explicit selector. Scaffold defaults come from the
generated environment template.

### External Claude ACP adapter

The Claude backend requires Node.js 22 or later and the separate npm package
`@agentclientprotocol/claude-agent-acp>=0.118.1`.
Install or upgrade it with `npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"`.
The adapter uses Claude Code bundled through `@anthropic-ai/claude-agent-sdk`
by default. Upgrade the adapter separately from any global Claude Code CLI.
The npm range is independent of the Python `soulacp` requirement. Verify the resolved version with
`claude-agent-acp --version`, and wait for active tasks to finish before upgrading or
restarting the host.

## 3. SoulBot Python Dependencies

### Core runtime

| Package | Constraint | Declared floor |
|---|---|---|
| soulacp | `>=0.2.7` | 0.2.7 |
| soulrun | `>=1.0.4` | 1.0.4 |
| mcp | `>=1.30.0,<2` | 1.30.0 |
| certifi | `>=2026.10.18` | 2026.10.18 |
| cryptography | `>=50.0.0,<51` | 50.0.0 |
| PyJWT | `>=2.15.0,<3` | 2.15.0 |
| python-multipart | `>=0.0.32,<1` | 0.0.32 |
| pydantic | `>=2.13.4,<3` | 2.13.4 |
| fastapi | `>=0.139.2,<1` | 0.139.2 |
| opentelemetry-api | `>=1.45.2,<2` | 1.45.2 |
| uvicorn | `>=0.51.0,<1` | 0.51.0 |
| click | `>=8.4.2,<9` | 8.4.2 |
| python-dotenv | `>=1.2.2,<2` | 1.2.2 |
| PyYAML | `>=6.0.3,<7` | 6.0.3 |
| sse-starlette | `>=3.6.0,<4` | 3.6.0 |
| tzdata (Windows only) | `>=2026.6; sys_platform == 'win32'` | 2026.6 |

Windows has no system IANA timezone database. The conditional `tzdata` dependency
allows `CronTrigger` to resolve names such as `UTC` and `America/New_York`, including
daylight-saving transitions, in a clean Python installation. Ubuntu uses its system
zoneinfo database; the Windows marker does not add this package on Linux.

The SoulACP and SoulRun requirements are `soulacp>=0.2.7` and `soulrun>=1.0.4`.
The root development lock resolves the public SoulACP 0.2.7 and SoulRun 1.0.4
releases. Compatibility with later major versions needs its own qualification.

For unfinished runs, keep the original SoulRun environment and cache root.
Install the upgrade in a separate environment. If the engine build differs,
use the original environment to resume or cancel those runs.

The MCP authentication/HTTP dependency closure also has explicit security floors for
`certifi`, `cryptography`, `PyJWT` and `python-multipart`. References include the
[certifi advisory](https://github.com/advisories/GHSA-6q48-6c7w-9gw2),
[cryptography advisory](https://github.com/advisories/GHSA-g6cj-pr64-35w5),
[PyJWT advisory](https://github.com/advisories/GHSA-42vr-xj54-vc7v) and
[python-multipart advisory](https://github.com/advisories/GHSA-v9pg-7xvm-68hf).
Their presence does not establish that every advisory's affected configuration is
used by SoulBot. `certifi` uses a minimum only: a calendar-year upper bound would
block later CA trust-store updates. The other three retain their declared major
ceilings. Re-resolve dependencies in a fresh environment and audit that concrete
resolution; editing constraints does not repair an existing shared environment.

The official MCP Python SDK is a core dependency because Claude ACP host tools use
an authenticated loopback Streamable HTTP MCP bridge. The `<2` ceiling is intentional:
MCP Python SDK 2.x has a different API and is not qualified for this release.
The 1.30.0 floor includes the upstream GET/SSE stream-ownership cleanup fix:
both channel ends are closed on normal return, error and cancellation. See the
[versioned transport implementation](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/server/streamable_http.py).

SoulRun carries the Execute Engine (`soulrun_aiap`). The basic template and
the example Agent use `engine_backend='soulrun'` and delegate ordinary turns
to `soulrun.run(...)`. The Host
heartbeat branch bypasses that call. SoulBot owns the Host and dependency policy,
SoulRun owns execution, and SoulACP owns provider connections.

#### Root development lock and production qualification

The root `uv.lock` records the development and test graph, including all declared
extras and the Windows-only `tzdata` marker. It uses public PyPI artifacts.
The pip-based compatibility matrix resolves from `pyproject.toml` on each target.
CI checks the committed root and AIBP locks and audits each project's locked
environment separately from that matrix. To validate the root lock in an
isolated copy:

```bash
uv lock --offline --no-config --check --no-sources --default-index https://pypi.org/simple
uv sync --no-config --locked --all-extras --no-editable --no-sources --default-index https://pypi.org/simple
uv --offline --no-config pip check
```

Regenerate the lock after changing declarations with

```bash
uv lock --no-config --no-sources --default-index https://pypi.org/simple
```

The 2026-11-12 production qualification used SoulBot 1.0.0 with the local
SoulACP `0.2.6+codex259` wheel and official pip SoulRun 1.0.1. That combination
has its own exact artifact hashes and qualification record. Those tests
apply to the recorded historical combination. The production qualification
on 2026-12-02 used SoulBot 1.0.0, public SoulACP 0.2.7 and public SoulRun 1.0.1.
For current operations, verify the installed runtime against the active release proof and use the
corresponding recovery artifacts and operations record. The npm adapter
versions follow their own published recommendations and production records.
Keep local paths and unpublished artifacts out of the root lock.

### Optional runtime groups

Core installs include `opentelemetry-api` with the patched floor for both direct and
transitive use through FastAPI. The `observability` extra supplies the SDK and exporters.
The API package alone does not enable telemetry export.
[OpenTelemetry security advisory](https://github.com/advisories/GHSA-mf5v-w3w3-f6cg)

| Extra | Package | Constraint / declared floor |
|---|---|---|
| `telegram` | python-telegram-bot | `>=22.8,<23` / 22.8 |
| `sqlite` | aiosqlite | `>=0.22.1,<1` / 0.22.1 |
| `observability` | OpenTelemetry SDK, OTLP HTTP, OTLP gRPC | `>=1.45.1,<2` / 1.45.1 |

The standard `run`, `web`, `api-server` and `telegram` commands construct
`DatabaseSessionService`, so their installation needs `.[sqlite]`; Telegram also
needs `.[telegram]`. Core-only installs support library use with explicitly
selected services and CLI help/scaffolding; the declared extras do not make the
default persistent CLI backend optional at runtime.

### Development, security, and release groups

| Extra | Package | Constraint / declared floor |
|---|---|---|
| `dev` | coverage[toml] | `>=7.15.2,<8` / 7.15.2 |
| `dev` | pytest | `>=9.1.1,<10` / 9.1.1 |
| `dev` | pytest-asyncio | `>=1.4.0,<2` / 1.4.0 |
| `dev` | pytest-timeout | `>=2.4.0,<3` / 2.4.0 |
| `dev` | psutil | `>=7.2.2,<8` / 7.2.2 |
| `dev` | pathspec | `>=1.1.1,<2` / 1.1.1; direct import in repository privacy tests |
| `dev` | hatchling | `>=1.31.0,<2`; direct wheel/sdist privacy regression tests, separate from the isolated PEP 517 backend |
| `dev` | build | `>=1.5.0,<2` / 1.5.0 |
| `dev` | httpx2 | `>=2.12.0,<3` / 2.12.0 |
| `dev` | ruff | `>=0.16.0,<0.17` / 0.16.0 |
| `security` | bandit | `>=1.9.4,<2` / 1.9.4 |
| `security` | pip-audit | `>=2.10.1,<3` / 2.10.1 |
| `release` | build | `>=1.5.0,<2` / 1.5.0 |
| `release` | twine | `>=7.0.0,<8` / 7.0.0 |

A normal install can select newer releases within the declared ranges. To prepare
one local environment for section 7, install all extras from the repository root.
The `dev` extra alone omits the SQLite driver, Telegram library and OpenTelemetry
SDK needed by the non-live suite.

```bash
python -m pip install -e ".[dev,telegram,sqlite,observability,security,release]"
python -m pip check
```

The ASGI tests use two HTTP clients. The `dev` extra declares `httpx2>=2.12.0,<3`.
The root lock resolves `httpx2` and `httpcore2` to 2.17.1. Other tests import
`httpx` directly, including the Host authority and SSE cursor tests. The root
lock includes `httpx` 0.28.1 through MCP. When updating the lock, check both
sets of tests in a clean environment.

Redis and PostgreSQL packages are intentionally not declared as extras. SoulBot does not
currently ship Redis/PostgreSQL runtime backends, and installable dependencies must not be
presented as implemented capabilities. A future backend requires an explicit service
contract, migrations, and live integration tests before package metadata advertises it.

## 4. Frontend Dependencies

`frontend/package-lock.json` is the exact reproducibility boundary. The table
records its resolved direct versions. The Node engine floors are 22.18.0,
24.11.0, and 26.0.0. The CI matrix targets 22.23.1, 24.18.0, and 26.5.0.
Use run results to confirm which versions were exercised. `soulbot web` serves
the packaged UI at `/dev-ui/` by default. `soulbot api-server` serves the API
without mounting that UI. Neither mode needs the frontend npm dependencies.
Provider adapters have their own installation requirements.

| Type | Package | Locked version |
|---|---|---|
| runtime | dompurify | 3.5.0 |
| runtime | marked | 18.0.6 |
| runtime | pinia | 4.0.2 |
| runtime | vue | 3.5.42 |
| runtime | vue-router | 5.2.0 |
| development | @types/node | 26.1.1 |
| development | @vitejs/plugin-vue | 6.0.8 |
| development | @vue/tsconfig | 0.9.1 |
| development | jsdom | 29.1.1 |
| development | typescript | 6.0.3 |
| development | vite | 8.1.7 |
| development | vitest | 4.1.12 |
| development | vue-tsc | 3.3.7 |

### TypeScript 7 exception

TypeScript 7.0.2 is newer than the pinned 6.0.3, but it is intentionally not adopted.
The recorded check used `vue-tsc` 3.3.7, which imports `typescript/lib/tsc`; TypeScript 7 no
longer exports that subpath. The combination fails before application type-checking starts.
`typescript` therefore remains `~6.0.3` until a `vue-tsc` release supports TypeScript 7.
This is a tested compatibility ceiling, not an overlooked upgrade.

### Explicit Ruff policy

Ruff 0.16 expanded its default enabled rule set. Because the repository previously relied
on that implicit default, a clean 0.16 install surfaced 853 findings even though Ruff
0.15.22 was clean. The repository now declares its policy explicitly: the stable
`E4`/`E7`/`E9`/`F` baseline plus `B004`, `B023`, `B905`, and `RUF012` correctness checks.
Test doubles intentionally using shared class queues ignore only `RUF012`. Ruff is upgraded
to 0.16.0, and future Ruff default changes can no longer silently redefine CI policy.

## 5. AIBP Tools Dependencies

AIBP 0.2.0 has its own `pyproject.toml` because it is executable independently of SoulBot.
Its `uv.lock` is the authoritative uv development/test lock; `requirements.lock` remains the
portable pip lock used by the Python 3.11/3.14 CI matrix. Check both after changes to package
metadata. Update the uv lock for dependency changes and recompile the portable
lock when the runtime requirements change. A root-suite metadata test compares every declared direct
dependency specifier with the AIBP `uv.lock`, so a half-updated lint or test dependency fails
normal CI even when the `uv` executable is unavailable there.

The package declares runtime security floors `certifi>=2026.10.18`,
`dnspython>=2.9.2,<3`, `filelock>=4.3.0,<5`, `oauthlib>=4.0.1,<5`,
`pyasn1>=0.6.5,<0.7` and `urllib3>=2.8.0,<3`; the `outlook` extra declares
`PyJWT>=2.15.0,<3`. These are AIBP requirements, not additions to SoulBot core.
Validate filelock and oauthlib major upgrades and any Python floor changes with
standalone AIBP unit tests and dependency audits.

| Group | Direct packages in the AIBP uv lock |
|---|---|
| runtime | imap-tools 1.13.0; email-validator 2.3.0; pydantic 2.13.4; pydantic-settings 2.14.2; google-auth-oauthlib 1.4.0; google-api-python-client 2.198.0; myl-discovery 0.6.4; tenacity 9.1.4; keyring 25.7.0; filelock 4.3.3; structlog 26.1.0; charset-normalizer 3.4.9; pybreaker 1.4.1; requests 2.34.2; certifi 2026.10.18; dnspython 2.9.2; oauthlib 4.0.1; pyasn1 0.6.5; urllib3 2.8.0 |
| `outlook` | msal 1.37.0; PyJWT 2.15.0 |
| `parser` | mail-parser-reply 1.36 |
| `test` | pytest 9.1.1; pytest-mock 3.15.1; ruff 0.16.0 |

The build system requires `setuptools>=83.0.0`. The pip CI job updates any
preinstalled setuptools to at least 84.1.0 before installing AIBP.

Keep AIBP separate from the SoulBot environment. On Windows, SoulBot requires
`tzdata>=2026.6` while the AIBP portability lock pins `tzdata==2026.3`.

**Verify the uv lock** from the repository root. The following commands use
the AIBP project environment and may install dependencies without updating the lock.

```bash
cd examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools
uv lock --check
uv run --locked --extra test pytest -q
uv run --locked --extra test ruff check .
```

**Verify the pip lock** in the same subdirectory. Activate a fresh AIBP virtual
environment separate from the uv project environment. This checks the portable
runtime pins together with the extras installed by the AIBP CI jobs.

```bash
python -m pip install -r requirements.lock ".[test,outlook,parser]"
python -m pip check
python -m ruff check .
python -m pytest -q
```

**Only for dependency updates**, regenerate both locks in that subdirectory. Review the diff and repeat verification in a fresh environment. Start section 7 from the repository root, outside the AIBP environment.

```bash
uv lock
uv pip compile pyproject.toml --universal --python-version 3.11 --strip-extras --output-file requirements.lock --no-config --no-python-downloads
```

The portable `requirements.lock` pins runtime versions with OS and Python-version
markers and omits artifact hashes. The standalone AIBP CI jobs on Ubuntu
install the runtime lock and the three extras together under Python 3.11 and
3.14. The versions pip selects for extras can differ from `uv.lock`.
After `pip check`, pip-audit runs in a separate environment and audits the
actual installed dependencies, including extras. The security job also audits
the dependency versions exported from AIBP's `uv.lock` for these extras.

## 6. GitHub Actions

| Action | Release | Immutable SHA |
|---|---|---|
| actions/checkout | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| actions/setup-python | v7.0.0 | `5fda3b95a4ea91299a34e894583c3862153e4b97` |
| actions/setup-node | v7.0.0 | `820762786026740c76f36085b0efc47a31fe5020` |

Dependabot checks root Python, AIBP Python, frontend npm, and GitHub Actions dependencies
weekly. Updates still require the full CI matrix; an automated proposal is not proof of
compatibility.

## 7. Required Verification

The workflow defines 22 jobs: five non-live suites per OS (Ubuntu and Windows), five Windows native symlink checks, three frontend jobs, two AIBP jobs, one security job and one package job. Both Windows matrices set `PYYAML_FORCE_LIBYAML=0` during dependency installation only on Python 3.15. These are targets, not results. The local recipe checks one environment; dependency audits require network access.

From the root of a separate development or packaging checkout, activate the
SoulBot environment prepared in section 3 with all extras, including `security`
and `release`. Vite clears its output directory before building. Reserve
`build/web-ui-check/` for disposable output and keep `--outDir` in the command
to preserve `src/soulbot/server/static/`. The managed runtime uses its issued
static manifest to retain compatible assets.

```bash
# Python
python -m ruff check src tests tools start.py
python -m tools.check_docs
soulrun --verify-engine
python -m pytest -q -m "not live"
python -m bandit -r src/soulbot examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools -x src/soulbot/templates,examples/simple/aiap_store/soulbot_aibp_bot_aiap/python_tools/tests -ll
python -m pip_audit --local

# Frontend
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check

# Package from the checkout with its reviewed active and compatibility assets
cd ..
python -B -m tools.check_release_privacy --tree HEAD
test ! -e dist/review-new || exit 1
python -m build --outdir dist/review-new
python -m twine check --strict dist/review-new/*.whl dist/review-new/*.tar.gz
```

The Git privacy check reads the committed tree. Build from a clean checkout of
that same commit and inspect the resulting archives. The local pip audit checks
the active environment. CI separately audits the root and AIBP lock exports.

Choose a fresh dedicated output name for each build. The example must not exist.
On PowerShell use `if (Test-Path -LiteralPath dist/review-new) { throw "Output exists" }`
instead of `test ! -e`. Retain previous archives. Verify that the fresh output
contains exactly one wheel and one sdist for the version declared in the
checkout. See [INSTALL.md](INSTALL.md) for exact path and hash checks.
`python -m tools.repo_size_report --tracked-only` is an optional local size
report. Package validation in CI checks archive contents and installation.

## 8. Upgrade Checklist

1. Verify direct releases against the authoritative package registry and upstream runtime
   release pages.
2. Update constraints and lock files together.
3. Read breaking-change notes for every major upgrade.
4. Run Windows and Linux tests, all supported Python/Node lines, documentation
   validation, security audits, and the package smoke test.
5. Record intentional exceptions such as TypeScript 7; do not hide them with stale pins.
6. Update this document and `DEPENDENCIES_CN.md` in the same change.
