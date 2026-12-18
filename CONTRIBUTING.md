# Contributing to SoulBot

Thank you for your interest in contributing to SoulBot!

> ⚠️ **Contribution Status (Current Stage)**
>
> We welcome **discussion through GitHub Issues** at this stage of development.
>
> **External Pull Requests are not currently accepted.** If you have a proposal — bug report, feature idea, new agent example, or improvement — please open an issue describing it. If we agree it adds value, maintainers will implement it and credit you.
>
> This policy may be revisited in the future.

> **Current governance**
>
> SoulBot is at early development stage. The processes below describe the *target* development model. Initial decisions are made by AIXP Labs core maintainers; community discussion period scales as the contributor base grows.

## How to Contribute

### Reporting Issues

- Use [GitHub Issues](https://github.com/AIXP-Labs/SoulBot/issues) to report bugs, suggest features, or propose new examples
- Include Python version, OS, and LLM CLI tool version
- Provide minimal reproduction steps using synthetic inputs and redact private data
- Security vulnerabilities use the private route in [SECURITY.md](SECURITY.md),
  not a public issue; never include live credentials or private diagnostic files
- For AISOP / AIAP-related issues, link to the relevant `.aisop.json` file

### Discussion-Driven Development

1. Propose discussion via issue
2. Maintainers evaluate value, feasibility, and Axiom 0 alignment
3. After consensus, maintainers implement the change
4. Contributors are credited in commit / release notes

### Proposing a New Agent Example

When proposing a new example, include in the issue:

- **Use case** — what problem the agent solves
- **Agent type** — LLM / Sequential / Parallel / Loop / Multi-agent
- **AIAP package format?** — yes/no
- **External dependencies** — LLM API, MCP servers, tools needed
- **Why** the example is broadly useful

Maintainers will assess and implement if approved.

## Guidelines

### Quality Standards

- Behavioral changes must include focused regression tests; broaden coverage for
  shared contracts and user-facing workflows
- Code style: `ruff` (configured in `pyproject.toml`)
- New and changed Python APIs require Python 3.11+ type hints
- Max line length: 100 characters
- Docstrings for public functions and classes
- No wildcard imports

The required SoulRun version must first be available from the reviewed package
source; see [installation prerequisites](INSTALL.md). Use a separate development
environment, not a live Agent configuration or production database.

Run these checks from the repository root in a separate checkout. The source
archive omits the repository tools, frontend sources and test suite. CI runs
the non-live Python suite on both Ubuntu and Windows. For Python 3.15 on
Windows, CI sets `PYYAML_FORCE_LIBYAML=0` during installation. See the
[dependency guide](DEPENDENCIES.md) for the build variant. The focused test
command checks package metadata, documentation and release privacy.

```bash
python -m pip install -e ".[dev,sqlite,telegram,observability]"
python -m pip check
python -m ruff check src tests tools start.py
python -m tools.check_docs
python -m pytest -q -m "not live" tests/test_project_metadata.py tests/test_ops_tools/test_documented_contracts.py tests/test_ops_tools/test_release_privacy.py
soulrun --verify-engine
python -m pytest -q -m "not live"
```

No `distributed` extra or Redis/PostgreSQL runtime backend is advertised.
For privacy regressions use synthetic canaries and temporary data; `-B`,
`PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider` and a new external
`--basetemp` keep the test work separate. Do not redirect tests to a live data
store. Selecting non-live tests is not permission to call authenticated models
or mutate external/production services. Dependency installation and audits are
separate, explicitly requested network operations.

Run the frontend checks below in a separate development or packaging checkout.
The default Vite build clears and rebuilds `src/soulbot/server/static/`.
The explicit `--outDir` below directs that work to `build/web-ui-check/`.
Keep this directory disposable because Vite clears it before building.
For development and release review, follow the [frontend guide](frontend/README.md).

Frontend changes also require:

```bash
cd frontend
npm ci
npm audit --audit-level=moderate
npm test
npm run build -- --outDir ../build/web-ui-check
cd ..
```

Review frontend source changes with the corresponding content-hashed assets.
Use the [frontend verification guide](frontend/README.md#verification) to check
the active build and committed compatibility assets before packaging.

Tests marked `live` or `live_codex` execute authenticated external CLIs. They
require explicit operator authorization and must not be added to ordinary pull
request CI.

### Packaging and Privacy Review

For work in progress, `python -m tools.check_docs` scans the Git file list. Check new files too with `python -m tools.check_docs .` in a clean copy and review the source archive’s document allowlist. Use synthetic examples. Keep generated Agents, local settings, databases, screenshots and acceptance receipts out of the submission.

Before building from a reviewed commit, run `python -B -m tools.check_release_privacy --tree HEAD`.
It reads committed Git objects. Review staged and untracked changes separately.
Build from a clean checkout of that same commit so local files cannot change
the package contents.

Use synthetic credentials, addresses and message bodies when testing logs.
Check both the console and any file output. For local Store imports, verify that
the host rejects known credential files and private package state before copying.
Keep ordinary package resources and empty configuration templates usable.

For packaging changes, follow [INSTALL.md](INSTALL.md), build actual wheel and
sdist outputs in an isolated checkout, and inspect both member names and bytes.
Synthetic archive tests complement that check; they are not a real release build.
Keep explicit Hatch exclusions effective without VCS metadata. Review public
example env files for placeholders and retain legitimate source/resources;
do not fix a leak by indiscriminately excluding all JSON or package `data/`.
Git ignore rules cannot clean tracked files or history. Treat a suspected
credential disclosure under [SECURITY.md](SECURITY.md); issuer revocation or
rotation is separate from local deletion or quarantine.

### AISOP / AIAP Contributions

Changes to AISOP blueprints (`.aisop.json`) or AIAP packages (`*_aiap/`) should:

- Follow the [AIAP Protocol](https://github.com/AIXP-Labs/AIAP) specification
- Keep Mermaid control-flow paths explicit and internally consistent; do not
  describe nondeterministic model output as deterministic execution
- Include governance metadata in `AIAP.md` for new packages

Generated indexes, protocol mirrors, and append-only evolution evidence have
different ownership. Update canonical sources and generators first; never
rewrite `.evolution_snapshot/` or `.version_history/` merely to satisfy style.

### Documentation Changes

- Run `python -m tools.check_docs` from the repository root.
- Keep commands aligned with `.github/workflows/ci.yml`, `pyproject.toml`, and
  `frontend/package.json`.
- Update maintained English/Chinese pairs together.
- Date measured test counts and keep them separate from supported-version
  policy or behavioral guarantees.
- Do not publish credentials, user data, local absolute paths, runtime
  databases, spans, screenshots with private content, or execution caches.

See the [documentation map](docs/README.md) for authoritative sources, mirrors,
and generated-record boundaries.

### Bilingual Requirement

README, CONTRIBUTING, and DEPENDENCIES are maintained as English/Chinese pairs;
SECURITY and the documentation map contain both languages in one file. A change
to shared facts must keep both language surfaces aligned. Issues may use either
language.

## Code of Conduct

By participating, you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md).

## License of Contributions

By submitting (via issue or any future PR), your contribution is licensed under [Apache License 2.0](LICENSE).
Submit only material you are authorized to share; an issue is not a suitable
place for third-party private data, credentials or confidential evidence.

Copyright 2026 AIXP Labs AIXP.dev | SoulBot.dev

---

Align Axiom 0: Human Sovereignty and Wellbeing. www.soulbot.dev
