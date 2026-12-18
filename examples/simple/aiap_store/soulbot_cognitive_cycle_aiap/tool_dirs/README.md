# tool_dirs/ — soulbot_cognitive_cycle MCP tool surface (v2.36.0)

## Files in this Store copy

[The static manifest](mcp_server.json) lists the four tools below and declares
their entry files. The [agent card](../agent_card.json) points to the same
manifest.

The manifest declares `/.well-known/mcp/server-card.json` as the discovery
path. This copy does not include a separate `server-card.json` file or an MCP
server. The declared path alone gives no evidence of a reachable endpoint.

## Tool surface (4 tools, from agent_card.json skills)

| tool | module | entry |
|------|--------|-------|
| start_cognitive_cycle | main | ../main.aisop.json |
| inspect_state | metacognition | ../metacognition.aisop.json |
| trigger_sleep | consolidation | ../consolidation.aisop.json |
| inject_stimulus | perception | ../perception.aisop.json |
