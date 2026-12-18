# Agent Message Guide

> **WARNING: This document is protected. Any AI or Agent is FORBIDDEN from deleting this document!**

Use `message.send` to dispatch asynchronous work to a different Agent in the
same SoulBot process.

| Need | Use |
|---|---|
| Dispatch to another Agent and continue | `message.send` |
| Receive that Agent's result in a later turn | `reply_mode: "callback"` |
| Run work at a time or interval | `schedule` |
| Invoke a child Agent synchronously as a tool | `AgentTool` |
| Transfer the current conversation to a direct child Agent | `transfer_to_agent` |

## Directive format

Use the send template below. Emit one strict JSON object in the command
marker and replace the example recipient with a different, registered Agent.
Never put a secret in a marker. SoulBot strips processed markers, but an
unprocessed response can reach the user unchanged.

Keep each command's JSON within 65,536 characters. The parser takes at most
32 commands and skips responses over 1,048,576 characters. These limits
apply before the service checks payload bytes.

Replace example names, IDs and placeholders such as `{current_time}` and
`{yourbotid}` before sending. Use the current context or omit an unknown
optional detail. The host sets routing fields on send. It does not expand
placeholders inside the AISOP text or in management filters.

Inspect the status returned by `send`. In the standard SQLite-backed host,
`pending` confirms acceptance for background dispatch. It does not confirm
delivery or completion. Report any other status as returned.

## Reply modes

- `"none"`: fire-and-forget. Inspect the initial acceptance result, but no
  receiver result is sent back as a new Agent message.
- `"callback"`: after a confirmed receiver terminal result, SoulBot attempts to
  persist a callback message to the original sender. The callback is
  forced to `"none"`, so it cannot recursively create another callback.

Callback admission or storage can fail; a parent's terminal status alone does
not prove a callback was accepted or delivered. This is not a durable outbox
or a cross-crash exactly-once guarantee, and a missing callback does not justify
automatically replaying the receiver.

Use `none` unless the sender truly needs the receiver output. Persisted callback
result text is bounded to 2,000 characters.

## Routing and identity

- `from_agent`, `origin_channel`, and `origin_user` are host-owned and
  overwritten from the invocation context. Do not include them.
- `to_agent` must name a registered Agent and must differ from the current
  Agent. Self-message is rejected.
- Do not include `parent_id` or `depth`. SoulBot creates those fields for its
  one-hop callback. A new LLM-authored `message.send`, including one emitted
  while processing a callback, is a new root message by design.
- Do not put chat IDs, channel names, credentials, or unrelated personal data
  in AISOP. Delivery uses the initiating user's stored route.

## Fire-and-forget template

```text
<!--SOULBOT_CMD:{"service":"message","action":"send","timeout":30,"to_agent":"research_agent","reply_mode":"none","aisop":[{"role":"system","content":{"protocol":"AISOP V1.0.0","id":"msg.ai_news_summary","version":"1.0.0 stable","describe":"created:{current_time} | from_agent:{yourbotid} to_agent:research_agent | summarize current AI news","tools":[],"system_prompt":"Execute aisop.main"}},{"role":"user","content":{"instruction":"Execute aisop.main","aisop":{"main":"graph TD; start --> research[research]; research --> summarize[summarize]; summarize --> endNode((End))"},"functions":{"start":{"step1":"Receive the delegated task"},"research":{"step1":"Gather dated, verifiable sources"},"summarize":{"step1":"Return a concise factual summary"}}}}]}-->
```

Only after a result such as
`{"message_id":"msg_...","status":"pending","depth":0}` may you say the
message was accepted. `pending` is not proof that delivery or execution
completed.

For a callback, change only `"reply_mode":"callback"`. When the callback later
arrives, treat it as a new message containing the bounded receiver result.

## Management actions

```jsonl
{"service":"message", "action":"list", "timeout":5}
{"service":"message", "action":"list", "timeout":5, "status":"pending"}
{"service":"message", "action":"list", "timeout":5, "from_agent":"{yourbotid}"}
{"service":"message", "action":"list", "timeout":5, "to_agent":"{yourbotid}"}
{"service":"message", "action":"get", "timeout":5, "id":"msg_xxx"}
{"service":"message", "action":"cancel", "timeout":5, "id":"msg_xxx"}
```

Wrap the selected object in `<!--SOULBOT_CMD:...-->` to execute it. `list` and
`get` return stored AISOP, routing identity, result, and error fields; treat
their output as private operational data rather than safe telemetry.

## Error codes

These are internal service codes. The command executor may return only a
sanitized error summary. Use a code only when the result includes it.
Do not infer a code or retry blindly.

| Code | Meaning | Response |
|---|---|---|
| `self_loop` | Sender and receiver are the same Agent | Use the current Agent or a workflow instead |
| `depth_exceeded` | Host-managed callback depth is invalid or exceeds the configured limit | Surface the failure; do not forge depth |
| `rate_limited` | Sender exceeded the default 10 messages/second | Batch work and retry only after a deliberate delay |
| `receiver_unknown` | Agent/routing identity or callback parent is invalid | Re-check names and runtime state |
| `payload_too_large` | AISOP is invalid JSON shape or exceeds the default 100 KiB | Reduce or split the task without losing required context |
| `service_closed` | Messaging is disabled or shutting down | Stop dispatching |
| `duplicate_message_id` | A caller-provided ID already exists or is in flight | Do not overwrite lineage; normally let SoulBot generate IDs |
| `invalid_message_id` | ID must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}` in full | Do not retry the same invalid value |

## Operator contract

- `SOULBOT_ENABLE_MESSAGING=false` removes the service.
- `SOULBOT_MESSAGE_MAX_AISOP_BYTES` controls the payload cap; the default is
  100 KiB.
- Terminal records older than `SOULBOT_MESSAGE_RETENTION_DAYS` are deleted by
  the daily cleanup job; the default is 30 days. A value of `0` uses the current
  time as the cutoff for terminal records, unlike Run retention where `0`
  disables age-based cleanup. Pending/processing rows are never age-pruned.
- Pending work is restored in Web, interactive CLI, and standalone Telegram
  modes. SQLite coordination prevents two local workers from claiming the same
  startup restore lease at once.
- A persisted allowlisted W3C trace carrier links deferred execution to the
  originating trace. Public message results omit the carrier, but baggage must
  still never contain credentials or personal data.
- `GET /message/health` returns status counts and in-flight task count without
  returning message payloads.

## Constraints

1. Use the real `{current_time}` supplied by the system; never fabricate it.
2. Keep AISOP JSON finite and serializable. `NaN` and infinities are rejected.
3. Multiple independent `message.send` directives may fan out in one turn, but
   each consumes rate, storage, model work, and failure-handling capacity.
4. Cancellation is best effort. If receiver work already caused an external
   side effect, cancellation cannot prove that effect was rolled back.
5. Always distinguish acceptance (`pending`) from terminal delivery and inspect
   returned errors before reporting success.
