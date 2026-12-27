# A log of a `vncdo-mcp` session's calls

Status: accepted for 2.1.0. Issue #771.

`vncdo-mcp --log-calls FILE` appends one JSON line to FILE for each tool call,
so a person or a second agent can read afterwards what a session tried,
false steps included. It is off unless asked for.

It is evidence, not a script. `specs/agent-friendly.md` item 6 rejects
recording a script, and still holds: nothing replays this file.

## What a session looks like

```json
{"time": "2026-12-26T21:14:02.310Z", "connected": {"server": "127.0.0.1:5901", "width": 1920, "height": 1080, "scale_factor": 1.0}}
{"time": "2026-12-26T21:14:02.118Z", "seconds": 0.41, "call": 1, "tool": "screenshot", "arguments": {}, "result": {"width": 1920, "height": 1080, "scale_factor": 1.0}}
{"time": "2026-12-26T21:14:09.502Z", "seconds": 0.62, "call": 2, "tool": "click", "arguments": {"x": 640, "y": 400, "stable": 0.5}, "result": {"stable": true, "vdo": "click 1 640 400 stable 0.5"}}
{"time": "2026-12-26T21:14:12.040Z", "seconds": 0.06, "call": 3, "tool": "type", "arguments": {"text": "report"}, "result": {"vdo": "type report"}}
{"time": "2026-12-26T21:14:15.771Z", "seconds": 0.0, "call": 4, "tool": "click", "arguments": {"x": 640, "z": 400}, "error": {"kind": "USAGE", "message": "click has no argument z; it takes x, y, button, count, screenshot, stable"}}
```

| Field | |
|---|---|
| `time` | when the call arrived, UTC, to the millisecond |
| `seconds` | from then until its answer, on a monotonic clock |
| `call` | the order calls arrived in, from 1 in each process |
| `tool`, `arguments` | as the agent sent them |
| `result` | the JSON the tool answered with: `vdo`, `stable`, `saved` and the rest. Never the image |
| `error` | in place of `result`, the `kind` and `message` of the tool's error. Its `command` is left out, since `tool` and `arguments` say it |
| `cancelled` | `true`, in place of both, when the client cancelled the call or closed the session before the answer. The action may still have been sent |

The calls of one turn arrive together and run one at a time, so a later
call's `seconds` includes its wait for the earlier ones. It began at its own
`time` or when the call before it finished, whichever is later. A line is
written when its call finishes, so a refused call comes out ahead of calls
that arrived first and are still running; `call` gives the order.

## Connections

Opening a connection writes a `connected` line, from `Session.client`. A
reconnect is therefore a second `connected` line, including after an idle drop,
which no tool result reports. The line also says what desktop the coordinates
after it refer to. A failed connection is the `error` of the call that tried it.

`call` starting again from 1 means that the client started the server again;
a `connected` line without that is a reconnect.

`server` goes through `websocket.redact`, as addresses in messages do.

## Typed text and secrets

Everything is written as the agent sent it, `type`'s text included. A log that
gave only its length could not show a typo, or text that went to the wrong field.

A declared secret appears only by name: `type_secret` takes the name, its `vdo` line is
`typesecret LOGIN`, and its value never reaches the MCP layer. A password sent
through `type` is in the file in plain. The agent already held it, and the tool's
description says to use `type_secret`. The option's documentation says this.

This differs from `--json` and from the `command` of a tool's error, which give
`type`'s text as its length. Those land in an agent's transcript unasked; this file
is written because a user asked for a record.

## The file

- FILE is relative to the directory the server starts in, as `--tls-ca-cert`
  is. It does not depend on `-C`: one can be granted without the other.
- Appended to, never truncated. A client restarts the server on a reconnect or a
  configuration change, and overwriting would lose the session under study.
- Created `0600`, since it holds what was typed. The mode of a file
  that exists is left alone.
- Opened at launch as a check. A FILE that cannot be opened is a usage error,
  like a missing `--workdir`.
- Opened, appended to and closed for each line, so a line is on disk once its call
  has answered.
- If a write fails mid-session, the call's own answer stands and a warning goes to
  stderr. The action has already been sent, and an error would tell the agent to
  do it again. Each later line is tried afresh.

## Where it goes in the code

`Server.call_tool` is the one method every call passes: the unknown-argument
check, the SDK's validation, an unknown tool and the tool itself all run inside
it. The log wraps that method.

- A `SessionLog` holds the path, the call counter and `write(dict)`. `Session`
  owns it, since `client()` writes `connected`. With no `--log-calls` there is
  none.
- The current `call_tool` body becomes a helper. The wrapper notes the time,
  awaits it, and writes in a `finally`, which covers a raised `ToolError` (an
  unknown tool, logged as `USAGE` with its message) and `CancelledError`.
- `result` is the reply's text content parsed back from JSON, so a field added to
  a tool's answer reaches the log with no further change.

About 40 lines in `vncdotool/mcp.py`, no new dependency and no new module.
`docs/mcp.md` gets the option's row and a section with the fields; the `-C`
help and "Leaving a Script Behind" lose their claim that nothing else is written.
`specs/agent-friendly.md` item 6 links here. One changelog fragment.

Unit tests in `tests/unit/test_mcp.py`, with the existing `FakeClient`:

- one line for a call that works, with its `vdo`;
- one for each way to fail: refused argument, wrong type, unknown tool, lost
  connection, cancelled;
- `type` logs its text, and `type_secret` the name with the value nowhere in the
  file;
- a second `connected` line after an idle drop;
- append across two sessions, and mode `0600`;
- a write that fails leaves the tool's answer unchanged.

## With a video (#770)

The two are separate options. They share a clock: UTC wall time to the
millisecond. If a recording states the UTC time of its first frame, a log line's
offset into it is a subtraction. A recorder also has to handle a reconnect, which
is where `connected` is written. Neither needs the other to be built first.

## Prior art

- MCP's own logging messages were deprecated in the 2026-07-28 specification, in
  favour of stderr or OpenTelemetry. They also go to the client, whose record is the one
  the issue calls unreliable.
- The Python SDK traces every message with OpenTelemetry already. The attributes it
  documents name the tool but not its arguments or result, and reading spans needs an
  exporter set up.
- The SDK's middleware sees every call. Its documentation marks it provisional: it may
  change in a 2.x minor release.
- FastMCP's `LoggingMiddleware` leaves payloads out by default. redisctl's audit log is
  JSON on stderr with `duration_ms`, arguments off by default and redacted when on.
  Playwright MCP has `--save-session`, which writes into its output directory.

## Rejected

- **The SDK's middleware.** Same coverage as `Server.call_tool`, which vncdotool
  already overrides, on an interface that may change under the `mcp>=2.3,<3` pin.
- **Logging inside `call` in `build_server`.** It misses missing, misspelled and
  mistyped arguments, which fail before it.
- **JSON on stderr**, redirected by the user. MCP clients own the server's stderr, and
  the SDK's own messages go there.
- **`--log FILE`**, the issue's spelling. `vncdo --log FILE` is accepted today as
  short for `--logfile`, which is diagnostics, so one spelling would mean two things.
- **A fixed name under `-C DIR`.** It ties the log to permission to save
  screenshots.
- **Typed text as its length**, as the issue proposed. It hides what the log is
  for, and declared secrets already stay out by name.
- **Replacing a declared secret's value wherever it turns up in typed text.** Values are
  read the first time they are typed, so the log would have to read every secret at launch,
  and an agent that typed the value already had it.
