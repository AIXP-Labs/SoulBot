# AIAP Directory

This directory holds **agent-private AIAP packages**. The generated Agent's
`_router_instruction()` supplies the current turn and package root to the
installed SoulRun package; it does not implement a separate registry scanner.

## How to populate

Drop AIAP package directories here (each ending in `_aiap`):

```
aiap/
├── soulbot_chat_aiap/
│   ├── main.aisop.json
│   ├── AIAP.md
│   └── ...
├── my_custom_aiap/
│   ├── main.aisop.json
│   └── ...
```

## Discovery and execution

`aiap_list.py` generates the discovery cache `aiap_list.json` from package
directories. SoulRun owns matching, context preparation, and Engine execution.
An empty generated index is valid; do not hand-edit it as a second program.
Copy complete packages, not just entry JSON, and review their declared tools,
human gates, resources, and trust boundaries before execution.

### Inspect or refresh the index

From this `aiap/` directory, run `python -B aiap_list.py` to list discovered
packages without writing an index. Use `python -B aiap_list.py --check` to
verify the current index. If it is missing or stale, rebuild it and check again.

```bash
python -B aiap_list.py --json
python -B aiap_list.py --check
```

The scanner skips directories without `main.aisop.json`. If an entry contains
invalid JSON, duplicate keys, or non-finite numbers, the scan fails and the
existing index stays intact. A current index confirms discovery only. Check
the package resources and required permissions separately.

### Runtime context

Prompt blocks depend on SoulRun's entry/loading mode. Old block names are not
a stable API. Use the returned context and machine state rather than inventing
an independent routing or dispatch implementation in this Agent.
