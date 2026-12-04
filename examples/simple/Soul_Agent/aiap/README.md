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

Prompt blocks depend on SoulRun's entry/loading mode. Old block names are not
a stable API. Use the returned context and machine state rather than inventing
an independent routing or dispatch implementation in this Agent.
