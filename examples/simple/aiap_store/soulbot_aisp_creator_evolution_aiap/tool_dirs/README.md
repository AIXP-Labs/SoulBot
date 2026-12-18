# AISP Creator tools

The Creator bundles Python tools in this directory. The
[manifest](manifest.json) lists the declared entry points and sets
`mcp_server.enabled` to `false`. The manifest alone does not start an MCP
server or grant permission to execute a tool.

## Inspect the package

From the Creator package root (the directory containing `main.aisop.json`),
use the read-only verification mode to compare the governance hash with the
recorded values.

```bash
python -B tool_dirs/governance_hash.py --program_dir . --verify-only
```

Keep `--verify-only` when inspecting a package. The default mode writes
governance metadata. The hash covers the program's top-level `*.aisop.json`
files. It cannot establish the integrity of every Python file or the identity
of the publisher.

## Choose a tool

| File | Purpose |
| --- | --- |
| [resolve_target.py](resolve_target.py) | Resolve the target. The Creator may target itself when named explicitly. If a different target resolves to the running Creator, the tool rejects it. |
| [governance_hash.py](governance_hash.py) | Compute the governance hash and verify or update the corresponding records. |
| [attestation_advance.py](attestation_advance.py) | Check the attestation chain with `--verify-only` or advance it during an authorized update. |
| [snapshot_audit.py](snapshot_audit.py) | Audit an existing version snapshot. |
| [compute_sha256.py](compute_sha256.py) | Compute SHA-256 values for files used in a revision. |
| [aisp_suite/aisp_validate.py](aisp_suite/aisp_validate.py) | Check an AISP skill package. Rules that rely on runtime traces need separate execution evidence. |

For inspection, pass `--dry-run` to `resolve_target.py`. On v6 a successful
resolution normally updates `_index.json`. On v7 the engine owns the index,
and the tool returns the target without writing it.

[snapshot_build.py](snapshot_build.py) is a separate helper that writes version
snapshots. It is bundled alongside the declared tools and has no separate
entry in the manifest's `tools` list.

## Permissions and history

The manifest declares `trust_level=4`. Check the host's permitted file scope,
dependencies, network policy and authorization before running a tool. Use a
disposable copy for changes and keep local snapshots out of public packages.

The tool directory layout was introduced in AIAP Creator v2.23.0.
