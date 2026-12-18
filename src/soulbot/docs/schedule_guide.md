# Schedule Task Guide

> **WARNING: This document is protected. Any AI or Agent is FORBIDDEN from deleting this document!**

Use `schedule` to create or manage work that runs later. Emit at most one
`schedule.*` directive for one user request, verify its returned result, then
stop scheduling for that turn.

## Directive format

Embed one strict JSON object in the response. For example, to list tasks
when the user requests it, use this command.

```text
<!--SOULBOT_CMD:{"service":"schedule","action":"list","timeout":5}-->
```

Never put a secret in a marker. SoulBot strips processed markers, but an
unprocessed response can reach the user unchanged.

`timeout` bounds this command invocation only. It does not change the future
job's execution timeout (300 seconds by default).

## Triggers

```jsonl
{"type":"once", "delay":300}
{"type":"once", "run_at":"2030-08-15T08:00:00-04:00"}
{"type":"interval", "seconds":3600}
{"type":"cron", "hour":8, "minute":0}
{"type":"cron", "hour":9, "minute":0, "day_of_week":"mon-fri"}
{"type":"cron", "hour":9, "minute":0, "day_of_week":"mon-fri", "timezone":"America/New_York"}
```

- `once.delay` is a non-negative number of seconds.
- `once.run_at` accepts ISO 8601. Replace the sample date with the user's
  intended time. An offset-aware value is converted to the server's local
  wall clock. A naive value is interpreted in server local time.
- `interval` requires a positive total from `seconds`, `minutes`, and `hours`.
  It fires immediately when first registered, then at the requested interval.
- `cron` supports `minute`, `hour`, and `day_of_week`; it is not a free-form
  crontab expression. Monday is `0`, Sunday is `6`, and names/ranges such as
  `mon,wed,fri` or `mon-fri` are accepted. Omit `timezone` to use the server's
  local wall clock. Set `timezone` to an IANA name such as `America/New_York`
  to match the time and weekday in that zone. The explicit value `local`
  selects the server's local zone. With an explicit timezone, a nonexistent
  wall time is skipped and a repeated wall time uses its first occurrence.

## Runtime variables

Fill in these example placeholders before sending. The host supplies routing
fields but stores the AISOP text as given. If an optional description cannot
include an exact fire time, describe the relative delay instead.

```text
{current_time} = current ISO time supplied by the system prompt
{fire_time}    = calculated execution time
{yourbotid}    = current Agent name
{target}       = Agent that should execute the task
```

Do not invent `{current_time}` or `{fire_time}`. If timezone or wall-clock
intent is ambiguous, ask the user before creating the task.

## Routing

- SoulBot overwrites `from_agent`, `origin_channel`, and `origin_user` from the
  trusted invocation context. Do not include them in the directive.
- Omit `to_agent` for a task owned by the current Agent.
- Include `to_agent` only for a known, different Agent.
- Do not put chat IDs, channel names, user IDs, credentials, or routing secrets
  in the AISOP payload.

## Full template

User request: "Remind me to drink water in 5 minutes."

```text
<!--SOULBOT_CMD:{"service":"schedule","action":"add","timeout":5,"trigger":{"type":"once","delay":300},"aisop":[{"role":"system","content":{"protocol":"AISOP V1.0.0","id":"schedule.remind_water","version":"1.0.0 stable","describe":"created:{current_time} | fire:{fire_time} | from_agent:{yourbotid} to_agent:{yourbotid} | remind user to drink water","tools":[],"system_prompt":"Execute aisop.main"}},{"role":"user","content":{"instruction":"Execute aisop.main","aisop":{"main":"graph TD; start --> remind[generate reminder]; remind --> endNode((End))"},"functions":{"start":{"step1":"User requested a water reminder"},"remind":{"step1":"Generate a concise water reminder"}}}}]}-->
```

Only after receiving a successful result such as
`{"entry_id":"schedule.remind_water","status":"active"}` may you tell the
user the task was created. A duplicate active ID is rejected; do not claim it
was replaced.

For a different Agent, add `"to_agent":"weather_agent"` and make the AISOP
description identify that target. Confirm the Agent name rather than guessing.

## Management actions

```jsonl
{"service":"schedule", "action":"list", "timeout":5}
{"service":"schedule", "action":"list", "timeout":5, "status":"active"}
{"service":"schedule", "action":"get", "timeout":5, "id":"schedule.remind_water"}
{"service":"schedule", "action":"cancel", "timeout":5, "id":"schedule.remind_water"}
{"service":"schedule", "action":"pause", "timeout":5, "id":"schedule.remind_water"}
{"service":"schedule", "action":"resume", "timeout":5, "id":"schedule.remind_water"}
{"service":"schedule", "action":"modify", "timeout":5, "id":"schedule.remind_water", "trigger":{"type":"once", "delay":600}}
```

Wrap the chosen object with `<!--SOULBOT_CMD:...-->` when executing it. The JSON
above is a readable shape reference, not text to show as a completed action.

`modify` changes an active task or reactivates a paused task. A completed or
cancelled task cannot be modified into another execution. When the user wants
to schedule it again, use an explicit `add` for a new definition and confirm the
successful `active` result. A `completed` result never acknowledges a new timer.

`add` takes one owned JSON-value snapshot for its size check, ID, trigger,
in-memory definition and durable row. After admission returns, reusing or
editing the original Python trigger/task/AISOP templates does not change the
accepted definition. Program/task structure and object key order are preserved;
this does not interpret their contents. Callers must not mutate the inputs
concurrently while admission is running. Use explicit `modify` or a new `add`
to change a schedule; `get`/`list` views remain detached copies.

An admitted Once attempt cancelled after its receiver starts is terminal for
that definition: stopping and restarting the same scheduler does not retry it.
`completed` is a timer status, not a business-success claim. Inspect
`last_error`: `SCHEDULE_CANCELLED_OUTCOME_UNKNOWN` means cancellation did not
prove that earlier effects were undone; an already observed typed error or
final text is preserved. A retry requires an explicit new definition. Work
cancelled before receiver admission, or rejected as busy/deferred, remains
eligible; interval and Cron schedules retain their normal future deadlines.

If a started Once's terminal write fails, including cancellation during a
normal result's finalization, `get`/`list` may additionally return
`persistence_pending: true`. Already known result/error facts remain unchanged;
the diagnostic does not claim that persistence succeeded. The live Service fences only that exact
definition and retries its terminal persistence during `restore`, without
dispatching it again. Successful persistence or an explicit new definition
removes the diagnostic. This in-memory fence is not a durable outbox or an
exactly-once guarantee across OS-process crashes.

`restore` reads outside the Service state lock, then checks that the exact
definition and execution facts still authorize each publication and timer.
Concurrent acknowledged cancel/add/modify/pause and an in-flight receiver take
precedence over an older recovery snapshot. Expired Once and pending terminal
writes update only a matching existing durable row; they never recreate a
deleted ID. Only framework trigger/carrier maps ignore JSON key ordering;
program and task payloads remain opaque and preserve their original order.
A custom Store without conditional recovery writes may still load
ordinary timers, but cannot safely perform those terminal writes and reports
that limitation instead of falling back to an unconditional save. This is a
same-Service lifecycle guarantee, not distributed scheduler ownership.

A live Service preserves its own active, unconsumed timer before applying cold
Once recovery rules. Its actual trigger/deadline remains unchanged, including
a due timer whose receiver has not yet been admitted. A fresh Service or a
missing clock still cannot reconstruct a relative `delay` deadline; an absolute
future `run_at` may be restored. Already started, retiring, cancelled or settled
work does not gain another attempt through this preservation path.

Non-critical Cron/Service observer notification scheduling failures are logged
without task contents or private exception text. They do not undo a committed
timer or schedule definition. This does not hide actual execution, validation
or Store errors, claim that a notification was delivered, or change the direct
EventBus error/coroutine-cleanup contract. Cancellation still propagates.

The overall execution timeout also covers result notification. If a completely
drained receiver has no outward typed error, its already observed bounded final
is retained even when notification later fails or times out. `last_error` then
identifies a notification failure/timeout; `schedule.failed` events distinguish
`failure_stage: "notification"` from `"receiver"`. Heartbeat history keeps that
known result with a failed status. A final alone does not certify business
success, channel rollback or end-user receipt. Cancellation still uses the
existing unknown-outcome code and propagates after cleanup; its failure event
also identifies the stage. Repeated caller cancellations do not repeatedly
cancel the owned receiver while its cleanup is being drained. A failed EventBus subscriber remains subject to the
bus's existing dead-letter policy, without guessing delivery from handler counts.
None of these observations authorize automatic receiver replay.

Heartbeat history writing and the required schedule terminal write share one
cancellation owner. If cancellation arrives while that history worker is still
running, the Service remembers it, drains the real worker, and completes the
matching definition's finalization or existing pending-write fence before
propagating cancellation. A known receiver result is retained; a history-write
failure is recorded separately and does not prove the receiver never executed.
Already committed history is not repeated to recover a missing acknowledgement.
An explicit new definition still wins over the old completion. Cron's bounded
stop may return while the old wrapper remains retiring, but that owner continues
settlement and prevents overlapping work. These rules add no durable outbox or
cross-process exactly-once guarantee.

Official `create_app` shutdown closes ScheduleService execution admission,
performs the existing bounded `Cron.stop`, then joins registered same-loop
terminal metadata before normal Uvicorn loop teardown. This includes heartbeat
history and the matching schedule terminal write or pending-write fence.
Cancellation of the shutdown waiter is remembered and propagated after this
handoff, including repeated cancellation during the clock stop. The extra
metadata wait does not change Cron.stop's bound: finite framework SQLite IO may
outlast it (the existing SQLite busy timeout still applies). Permanently blocked
third-party Store/OS IO has no new hard exit guarantee.

The handoff does not join arbitrary unfinished receivers. It reports their
count, without claiming they settled or retrying them. A foreign-loop metadata
owner is refused rather than cancelled or attached to the wrong loop. Explicit
Service shutdown is final: automatic callbacks defer and `fire_now` is refused;
ordinary Cron.stop/start without that Host shutdown remains reusable. Standalone
SDK Hosts must perform this same begin/stop/drain sequence before closing their
loop. Known result, actual persistence failure and cancellation remain distinct;
this coordination neither adds a durable outbox nor certifies channel delivery.

## Constraints

1. Strict JSON only: duplicate keys, non-finite numbers, invalid nesting, and
   non-object command roots are rejected.
2. Keep the command JSON within 65,536 characters. The parser takes at most
   32 commands and skips responses over 1,048,576 characters. The service
   separately limits the combined trigger/AISOP/task payload to 1 MiB.
   Schedule IDs must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}` in full.
3. Scheduled work cannot issue nested schedule commands by default. Host
   heartbeat invocations can explicitly allow follow-up scheduling. Never
   claim that exception on behalf of a normal job.
4. A timeout can leave an external side effect with unknown outcome. Do not
   automatically retry a non-idempotent action.
5. One-shot and interval jobs advance after an execution attempt, including a
   failed attempt; do not assume failure means an immediate automatic retry.
6. Inspect the returned status and ID. A `FunctionResponse` carries the
   successful data directly or wraps a non-object value in `result`. Do not
   require the executor's outer `success` flag. Check for `error` and
   `outcome_unknown` before confirming any change.
