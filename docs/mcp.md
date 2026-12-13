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
| `screenshot` | `region?` | PNG + `{width, height, scale_factor}` |
| `click` | `x, y, button=1, count=1` | screenshot after settle |
| `move` | `x, y` | `{x, y}` |
| `drag` | `x1, y1, x2, y2, button=1` | screenshot after settle |
| `scroll` | `x, y, direction, amount=3` | screenshot after settle |
| `type_text` | `text` | screenshot after settle |
| `key` | `combo` (`enter`, `ctrl-c`, `ctrl-alt-del`) | screenshot after settle |
| `wait_stable` | `seconds=1, region?` | screenshot |
| `resize` | `width, height` | `{width, height, scale_factor}` |
| `info` | -- | desktop name, native size, scale factor, pointer, encodings, pixel format |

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
`--scale-down 1` for the server's own pixels.

## Errors

A failed tool returns an error result whose text is
`{"kind": ..., "message": ..., "command": ...}`: `kind` is the name of the
`vncdo` exit status (`TIMEOUT`, `AUTHENTICATION_FAILED`,
`CONNECTION_LOST`, `USAGE`, ...) and `command` the tool call, with
`type_text`'s text left out. After a connection failure, or once the
server closes the connection, the next call connects again.

The server never prompts, since stdin carries MCP. A server that asks for
a credential the configuration lacks, such as the username macOS Screen
Sharing wants, fails the call with `AUTHENTICATION_FAILED`. A point off
the screen, or a button other than 1-3, is a `USAGE` error and sends
nothing.

## Leaving a Script Behind

Coordinates here are the ones `vncdo` takes under the same `--scale-down`
value, so a step that worked is also a `.vdo` line: `click(x=640, y=400)`
is `click 1 640 400`. An agent that should leave a replayable test writes
those lines as it goes, under a `scale-down auto` line, as
[llms.txt](llms.txt) describes, and `vncdo FILE` replays it with no model
in the loop.
