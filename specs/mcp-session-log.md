# A log of a `vncdo-mcp` session's calls

Status: accepted for 2.1.0. Issue #771.

`vncdo-mcp --session-log FILE` appends one JSON line to FILE for each tool call,
so a person or a second agent can read afterwards what a session tried,
false steps included. It is off unless asked for.

It is evidence, not a script. `specs/agent-friendly.md` item 6 rejects
recording a script, and still holds: nothing replays this file.

`docs/mcp.md` (Logging a Session's Calls) has the fields and how to read them.

## Time and order

`time` is when a call arrived and `duration_ms` runs to its answer, so a batched call's
`duration_ms` includes its wait for the calls before it. Usually it began when the last call to
reach the worker finished; a cancelled call hides that moment, since its action runs on.
Rejected: noting the start on the worker thread, a second path from the worker to
the log for a time the other lines nearly always give.

A line is written when its call finishes, so the file is not in arrival order;
`seqno` is.

## Success and `result`

Every call line has the same keys. `ok` is the opposite of the `isError` MCP put on the
answer, and is `false` when there was no answer, so `jq 'select(.ok == false)'` finds every
call that did not work. `result` is the JSON the agent was given, whether the call worked or
not, and `null` when no tool answered. Separate `error` and `cancelled` keys would be a
second format for what the tools already answer.

## Connections

Opening a connection writes a `connected` line, from `Session.client`. A
reconnect is therefore a second `connected` line, including after an idle drop,
which no tool result reports. The line also says what desktop the coordinates
after it refer to. A failed connection is the `result` of the call that tried it.

A stdio server is a subprocess of its client, so `seqno` starting again from 1 means that
the client launched a new one; a `connected` line without that is a reconnect.

`server` goes through `websocket.redact`, as addresses in messages do.

## Typed text and secrets

Everything is written as the agent sent it, the text of `type` and `paste` included,
and so is the text `clipboard` returns. A log that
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
- Opened once, at launch. A FILE that cannot be opened is a usage error, like a
  missing `--workdir`.
- Unbuffered, so each line is one `write` to the OS. A killed server loses only the call
  that was running, and the file can be followed live.
- If a write fails mid-session, the call's own answer stands and a warning goes to
  stderr. The action has already been sent, and an error would tell the agent to
  do it again. The line is lost. If the disk fills
  partway through a line, that line is cut short with no warning, and the next one is joined to it.

## Where it goes in the code

`SessionLog` is an SDK middleware, registered only when the option is given. Every call
passes through it: the unknown-argument check, the SDK's validation, an unknown tool and the
tool itself all run inside it. It writes the line in a `finally`, so a cancelled call is logged
too. `Server` does not know about the log, and `SessionLog` alone knows the format. `result` is
the reply's text parsed back from JSON, so a field added to a tool's answer reaches the log
with no further change.

The SDK's docstring for `MCPServer.middleware` calls it "Provisional" and says its signature may
change in a 2.x minor release, which `mcp>=2.3,<3` admits. Such a change would break
`vncdo-mcp` only when it is started with `--session-log`.

## With a video (#770)

The two are separate. An agent starts a video with a tool; the log is a launch option,
since a record of what an agent did is not the agent's to turn off. They share a clock: UTC wall time to the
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
- FastMCP's `LoggingMiddleware` leaves payloads out by default. redisctl's audit log is
  JSON on stderr with `duration_ms`, arguments off by default and redacted when on.
  Playwright MCP has `--save-session`, which writes into its output directory.

## Rejected

- **Wrapping `Server.call_tool`.** Same coverage without a provisional interface, but
  `Server` has to know about the log and split its own work into a second method.
- **Logging inside `call` in `build_server`.** It misses missing, misspelled and
  mistyped arguments, which fail before it.
- **JSON on stderr**, redirected by the user. MCP clients own the server's stderr, and
  the SDK's own messages go there.
- **`logging.FileHandler`.** It would need the file created beforehand to be private, a
  failed write prints a traceback rather than one line naming the file, and an
  unused log would still build an entry for every call.
- **`--log FILE`**, the issue's spelling. `vncdo --log FILE` is accepted today as
  short for `--logfile`, which is diagnostics, so one spelling would mean two things.
- **`--transcript FILE`.** The other specs use the word for an agent's own conversation.
- **A fixed name under `-C DIR`.** It ties the log to permission to save
  screenshots.
- **Typed text as its length**, as the issue proposed. It hides what the log is
  for, and declared secrets already stay out by name.
- **Replacing a declared secret's value wherever it turns up in typed text.** Values are
  read the first time they are typed, so the log would have to read every secret at launch,
  and an agent that typed the value already had it.
