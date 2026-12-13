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

The machine is chosen when the server starts, never by a tool call: `-s`
takes any address `vncdo -s` does, and the password, username, server and
timeout also come from `VNCDOTOOL_PASSWORD`, `VNCDOTOOL_USERNAME`,
`VNCDOTOOL_SERVER` and `VNCDOTOOL_TIMEOUT`. The TLS options,
`--dialect` and `--force-caps` are `vncdo`'s. A KasmVNC or VMware server
needs its `--dialect` before any pointer tool works. A second machine is a
second configured server.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `screenshot` | `region?, save?` | PNG + `{width, height, scale_factor}`, and `saved` + `vdo` with `save` |
| `click` | `x, y, button=1, count=1` | screenshot after settle |
| `move` | `x, y` | `{x, y}` |
| `drag` | `x1, y1, x2, y2, button=1` | screenshot after settle |
| `scroll` | `x, y, direction, amount=3` | screenshot after settle |
| `type` | `text` | screenshot after settle |
| `key` | `combo` (`enter`, `Page_Down`, `ctrl-c`, `ctrl+s`, `ctrl-alt-del`), `count=1` | screenshot after settle |
| `stable` | `seconds=1, region?` | screenshot |
| `resize` | `width, height` | `{width, height, scale_factor}` |

A region is `[x, y, width, height]`. Every acting tool takes
`screenshot=true` and `settle=0.5`: after acting it waits until the screen
has gone `settle` seconds without changing, then returns a screenshot. To
batch, pass `screenshot=false` and call `screenshot` at the end. A screen
that never goes quiet (video, a spinner) is not an error: once the timeout
passes the tool returns the screenshot with `"settled": false`, since the
action was already sent; do not repeat it.

The server runs as `vncdo --scale-down auto` does (see
[Usage](usage.md#screenshots-for-a-model)): screenshots are shrunk by the
smallest whole scale factor that fits 1920x1080, and coordinates, regions
and the pointer are in the screenshot's pixels. Pass `--scale-down WxH` to
fit your model's limit, `--scale-down N` for a fixed factor, or
`--scale-down 1` for the server's own pixels. `VNCDOTOOL_SCALE_DOWN`, when
set, replaces `auto` as the default, as it does for `vncdo`.

## Errors

A failed tool returns an error result whose text is
`{"kind": ..., "message": ..., "command": ...}`: `kind` is the name of the
`vncdo` exit status (`TIMEOUT`, `AUTHENTICATION_FAILED`,
`CONNECTION_LOST`, `USAGE`, ...) and `command` the tool call, with
`type`'s text left out. After a connection failure, or once the
server closes the connection, the next call connects again.

The server never prompts, since stdin carries MCP. A server that asks for
a credential the configuration lacks, such as the username macOS Screen
Sharing wants, fails the call with `AUTHENTICATION_FAILED`. A point off
the screen, or a button other than 1-3, is a `USAGE` error and sends
nothing.

## Leaving a Script Behind

Every tool that acts adds `vdo` to its result: the step as a `.vdo` line
under the same `--scale-down` value. `click(x=640, y=400)` returns
`"vdo": "click 1 640 400 stable 0.5"`, the `stable` standing for the settle
wait, which is left out when the screen never settled. `move`,
`stable` and `resize` return theirs too; a plain `screenshot` has none.
A `type` line carries the text it typed.

`screenshot(save="dialog.png")` writes the PNG it returns as
`DIR/dialog.png`, a reference image, and answers with the path as seen from
the server's working directory: `"vdo": "expect flow/dialog.png"` under
`--output-dir flow`, or `rexpect flow/dialog.png X Y` for a region. A `DIR`
outside the working directory is named by its absolute path. The file is the screenshot exactly, scaled down and stamped
with its scale factor, without the pointer, which is what `expect`
compares. Saving needs `--output-dir DIR` at launch; without it `save` is a
`USAGE` error, and so is any name that is not a `.png` inside `DIR`. The
launch command is where a user grants the server somewhere to write.

```
claude mcp add vncdotool -- uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver --output-dir flow
```

An agent that should leave a replayable test appends each `vdo` once the
step has worked to `DIR/test.vdo`, under a `scale-down` line giving the
server's `--scale-down` value (`scale-down auto` by default), and
`vncdo DIR/test.vdo`, run from the directory the server ran in, replays it
with no model in the loop. `vncdo` reads every path from its working
directory, not from the script's.
