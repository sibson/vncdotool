# AI Agents over MCP

`vncdo-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io)
server that gives an agent one machine to see and drive over VNC, on one
connection that lasts the whole session. It ships as an optional extra, so
`vncdo` alone does not pull in the MCP SDK:

```
uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver
```

`vncdo mcp` runs the same server and takes the same options; it is how the
entry in the MCP registry starts it.

The server speaks MCP on stdin and stdout; an MCP client starts it. For
Claude Code:

```
claude mcp add vncdotool -e VNCDOTOOL_PASSWORD=secret -- uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver
```

and for a client configured with JSON:

```json
{
  "mcpServers": {
    "vncdotool": {
      "command": "uvx",
      "args": ["--from", "vncdotool[mcp]", "vncdo-mcp", "-s", "vncserver"],
      "env": {"VNCDOTOOL_PASSWORD": "secret"}
    }
  }
}
```

The machine is chosen when the server starts, never by a tool call. A
second machine is a second configured server. The options are `vncdo`'s,
with the same environment variables, and mean what
[vncdo](vncdo.md) says they do, except where noted. It takes no others:

| Option | Environment | |
|---|---|---|
| [`-s`, `--server`](vncdo.md#-s-server) | `VNCDOTOOL_SERVER` | |
| [`-p`, `--password`](vncdo.md#-p-password) | `VNCDOTOOL_PASSWORD` | never prompted for; see [Errors](#errors) |
| [`-u`, `--username`](vncdo.md#-u-username) | `VNCDOTOOL_USERNAME` | never prompted for |
| [`-t`, `--timeout`](vncdo.md#-t-timeout) | `VNCDOTOOL_TIMEOUT` | bounds each wait a tool makes, except `clipboard`'s 5 seconds |
| [`--downscale`](vncdo.md#-downscale) | `VNCDOTOOL_DOWNSCALE` | `1920x1080` by default, where `vncdo`'s is off |
| [`--tls-ca-cert`](vncdo.md#-tls-ca-cert) | | |
| [`--tls-insecure-skip-verify`](vncdo.md#-tls-insecure-skip-verify) | | |
| [`--dialect`](vncdo.md#-dialect) | | a KasmVNC server needs it before it answers any pointer tool |
| [`--force-caps`](vncdo.md#-force-caps) | | |
| [`--secret`](vncdo.md#-secret) | `VNCDOTOOL_SECRET_<NAME>` | what `type_secret` types; each value is read the first time it is typed |
| `-C`, `--workdir` | | not `vncdo`'s: the directory `screenshot` may save into, as [Leaving a Script Behind](#leaving-a-script-behind) describes, and `video` may [record into](#recording-a-video) |
| `--session-log` | | not `vncdo`'s: a file to record every tool call in, as [Logging a Session's Calls](#logging-a-sessions-calls) describes |

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `screenshot` | `region?, save?` | PNG + `{width, height, scale_factor}`, and `saved` + `vdo` with `save` |
| `click` | `x, y, button=1, count=1` | `vdo`; a screenshot with `screenshot=true` |
| `move` | `x, y` | `{x, y}`, `vdo` |
| `drag` | `x1, y1, x2, y2, button=1` | `vdo`; a screenshot with `screenshot=true` |
| `scroll` | `x, y, direction, amount=3` | `vdo`; a screenshot with `screenshot=true` |
| `type` | `text` | `vdo`; a screenshot with `screenshot=true` |
| `type_secret` | `name` | `vdo`; a screenshot with `screenshot=true` |
| `key` | `combo` (`enter`, `Page_Down`, `ctrl-c`, `ctrl+s`, `ctrl-alt-del`), `count=1` | `vdo`; a screenshot with `screenshot=true` |
| `paste` | `text` | `vdo` |
| `clipboard` | | `{text}`, `vdo` |
| `stable` | `seconds=1, region?` | screenshot, `vdo` |
| `resize` | `width, height` | `{width, height, scale_factor}`, `vdo` |
| `video` | `save?` | `{saved}` when it starts, `{saved, seconds}` when it stops; only with `-C` |

`type_secret` types a password the launch command declared, as
[`typesecret`](commands.md#typesecret-name) does. The agent sends the name,
learned from its user, and never holds the value: it is in no tool call,
result, error, `vdo` line or log. A tool call can name a secret but not say
where its value comes from, so it cannot read a file or a keychain entry
onto the screen.

The screen is the one way back. Every screenshot shows what the desktop
draws, so a secret typed into a field that does not mask it, such as a
search box, a chat or a terminal, is in the next screenshot and reaches the
agent from there. Declare a secret only for an agent you trust to type it
into the field meant for it.

```
claude mcp add vncdotool -e VNCDOTOOL_SECRET_LOGIN=hunter2 -- uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver
```

`paste` and `clipboard` work as the commands
[`paste`](commands.md#paste-text) and [`clipboard`](commands.md#clipboard)
do. `paste` presses no key, so follow it with `key("ctrl-v")` or whatever
pastes there. `clipboard` fails with `TIMEOUT` when no new text arrives within 5
seconds; text that arrives later is kept for the next call. Give the copy
`stable=0.5`, as in `key("ctrl-c", stable=0.5)`, or `clipboard` can return
text from before it.

A region is `[x, y, width, height]`. Each tool that returns a screenshot with
`screenshot=true` also takes `stable`, in seconds:

| Call | Waits | Returns |
|---|---|---|
| `click(x, y)` | 50 ms | `vdo` |
| `click(x, y, stable=2)` | until the screen has gone 2 seconds without changing | `vdo`, `stable` |
| `click(x, y, screenshot=true)` | the same, for 0.5 seconds | the screenshot, `stable` and `vdo` |
| `click(x, y, screenshot=true, stable=0)` | no wait | the screenshot and `vdo` |

`move` and `paste` leave the same 50 ms. On a slowed test desktop that was long enough
for a click to move the focus, but not for a dropdown to open.

To batch, call several tools in one turn, with `screenshot=true` on the last.
Pass `stable=0.5` to a click that moves the focus, and to anything that opens
or closes a menu, dialog or page, when another action follows it. Input sent
straight after one of those can be lost.

If one action of a batch fails, those after it still run: text meant for a
field that was never clicked goes wherever the focus was. Check the last
screenshot, or call `screenshot` if the last call failed. A screen that never
goes quiet (video, a spinner) is not an error for an acting tool: once the
timeout passes it returns its result with `"stable": false`, since the
action was already sent; do not repeat it. `stable` fails with `TIMEOUT`
instead.

Screenshots are shrunk as `vncdo --downscale 1920x1080` shrinks captures, unless
`--downscale` at launch or `VNCDOTOOL_DOWNSCALE` says otherwise. Regions
are in the screenshot's pixels too.

--8<-- "docs/snippets/downscale.md"

In Claude Code these tools load at the start of the session, which adds about
1,900 tokens to its context. Claude Code normally hides an MCP server's tools
until the model searches for them, which costs a model request before the
first action. If your sessions seldom touch the screen, keep the tools behind
the search: set `"alwaysLoad": false` in the server's entry in your MCP
configuration, which needs
[Claude Code 2.1.287 or later](https://code.claude.com/docs/en/mcp#defer-a-servers-tools).

## Errors

A failed tool returns an error result whose text is
`{"kind": ..., "message": ..., "command": ...}`, the `error` object of
[`vncdo --json`](vncdo.md#-json): `kind` is the name of
the [exit status](vncdo.md#exit-status) `vncdo` would give for the same
failure, and `command` the tool call, with the text of `type` and `paste` left out. After a connection failure, or once the
server closes the connection, the next call connects again. The exception is
a connection the server closes when no screenshot has come back since the
last action or `move`. That action may never have arrived, so the next call
fails with `CONNECTION_LOST` and does nothing else. The call after it connects
again, even in the same batch.

The server never prompts, since stdin carries MCP. A server that asks for
a credential the configuration lacks, such as the username macOS Screen
Sharing wants, fails the call with `AUTHENTICATION_FAILED`. A point off
the screen, a button other than 1-3, a `click` `count` other than 1-3, a
negative `stable`, a `paste` of text outside Latin-1, a tool that does not exist, an argument that is missing, misspelled or of the wrong
type, or a `type_secret` name that was not declared or whose source fails, is
a `USAGE` error and sends nothing. The error never carries a secret's value,
nor the names of the other secrets.

## Recording a Video

Ask the agent to record, and it calls `video(save="signup.webm")` to start and
`video()` to stop. The end of the session stops it too. The video is written as
`DIR/signup.webm`, over any file of that name, and shows what the screen did
between the calls as well as during them. [`--video`](vncdo.md#-video) in `vncdo`
describes the file.

The tool is there only when the server was launched with `-C DIR`, and a name that is not
a `.webm` inside `DIR` is a `USAGE` error. Starting again while recording closes the first
video. A lost connection does not: the last frame holds until the next call connects.

The agent can forget to start it, so ask at the beginning of the task. The video holds
everything the screen showed, including a secret typed into a field that does not
mask it.

## Leaving a Script Behind

Every tool that acts adds `vdo` to its result: the step as a `.vdo` line
under the same `--downscale` value. `click(x=640, y=400, stable=0.5)` returns
`"vdo": "click 1 640 400 stable 0.5"`. The line has no `stable` when the
call did not wait for a quiet screen, or the screen never settled. `move`,
`paste`, `clipboard`, `stable` and `resize` return theirs too; a plain
`screenshot` has none.
A `type` or `paste` line carries its text, in plain text, so type a password
with `type_secret`: its line is `typesecret LOGIN`, which replays under
`vncdo` with `LOGIN` declared there too.

`screenshot(save="dialog.png")` writes the PNG it returns as
`DIR/dialog.png`, a reference image, and answers with its path inside
`DIR`: `"vdo": "expect dialog.png"`, or `rexpect dialog.png X Y` for a
region. A script of those lines saved as `DIR/test.vdo` replays with
`vncdo -C DIR test.vdo`. The file is the screenshot exactly, scaled down and stamped
with its scale factor, which is what `expect` compares. Some servers paint
the pointer into it until the session's first pointer action, so `move`
first; [`--cursor`](vncdo.md#-cursor) says which. Saving needs `-C DIR` (`--workdir`) at launch; without it `save` is a
`USAGE` error, and so is any name that is not a `.png` inside `DIR`. The
launch command is where a user grants the server somewhere to write.

```
claude mcp add vncdotool -- uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver -C outputs
```

An agent that should leave a replayable test appends each `vdo` once the
step has worked to `DIR/test.vdo`, under a `downscale` line giving the
server's `--downscale` value (`downscale 1920x1080` by default), and
`vncdo -C DIR test.vdo` replays it with no model in the loop. A line
without a `stable` does not wait; add one if a later step needs its effect,
even when the live run did not: `vncdo` leaves only its
[`--delay`](vncdo.md#-delay) between commands.

## Logging a Session's Calls

`--session-log FILE` at launch appends one line of JSON to FILE for each tool
call, the failed ones included, so you can see afterwards what an agent tried:

```
claude mcp add vncdotool -- uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver --session-log session.jsonl
```

```json
{"time": "2026-12-26T21:14:02.310Z", "connected": {"server": "127.0.0.1:5901", "width": 1920, "height": 1080, "scale_factor": 1.0}}
{"time": "2026-12-26T21:14:02.118Z", "seqno": 1, "tool": "screenshot", "arguments": {}, "ok": true, "result": {"width": 1920, "height": 1080, "scale_factor": 1.0}, "duration_ms": 410}
{"time": "2026-12-26T21:14:09.502Z", "seqno": 2, "tool": "click", "arguments": {"x": 640, "y": 400, "stable": 0.5}, "ok": true, "result": {"stable": true, "vdo": "click 1 640 400 stable 0.5"}, "duration_ms": 620}
{"time": "2026-12-26T21:14:12.040Z", "seqno": 3, "tool": "type", "arguments": {"text": "report"}, "ok": true, "result": {"vdo": "type report"}, "duration_ms": 60}
{"time": "2026-12-26T21:14:15.771Z", "seqno": 4, "tool": "click", "arguments": {"x": 640, "z": 400}, "ok": false, "result": {"kind": "USAGE", "message": "click has no argument z; it takes x, y, button, count, screenshot, stable", "command": "click(x=640, z=400)"}, "duration_ms": 0}
```

| Field | |
|---|---|
| `time` | when the call arrived, UTC, to the millisecond |
| `seqno` | the order calls arrived in, from 1 in each process |
| `tool`, `arguments` | as the agent sent them |
| `ok` | `true` if the call worked, `false` if it failed or was cancelled |
| `result` | the JSON the tool answered with, never the image. A failed call's is the object [Errors](#errors) describes. `null` when the client cancelled the call or closed the session before the answer; the action may still have been sent. Also `null` when the request itself was malformed, which sends nothing |
| `duration_ms` | milliseconds from `time` until its answer |

A `connected` line is written each time a connection opens, with the desktop's
size in its own pixels. A second one is a reconnect, if `seqno` carries on
counting. Where `seqno` starts again from 1, a new `vncdo-mcp` process began: the
MCP client runs the server as its own subprocess, and starts another for a new
session or when you reconnect the server from the client.
A connection that fails is the `result` of the call that tried it.

The calls of one turn arrive together and run one at a time, so a later
call's `duration_ms` includes its wait for the earlier ones. A refused call does
not wait. A cancelled one may still be running after its line is written, and
holds up the calls behind it. A line is
written when its call finishes, so a refused call can come out ahead of
earlier ones still running; sort on `seqno` for the order they arrived in.

The file holds what `type` typed, `paste` sent and `clipboard` returned, in
plain text. A secret typed with
`type_secret` appears only by name. The file is created readable by its owner alone, and
is added to, never emptied. A relative FILE is under the directory the
server starts in, not `-C`'s. If FILE cannot be opened the server does not start;
if a later write fails, the call still returns its result and the
server prints a warning to stderr. A server that is killed leaves no line for
the call it was running.
