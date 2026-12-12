# AI Agents over MCP

`vncdo-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io)
server that gives an agent one machine to see and drive over VNC, on one
connection that lasts the whole session. It ships as an optional extra, so
`vncdo` alone does not pull in the MCP SDK:

```
uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver
```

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
`VNCDOTOOL_SERVER` and `VNCDOTOOL_TIMEOUT`. The TLS options are `vncdo`'s.
A second machine is a second configured server.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `screenshot` | `region?` | PNG + `{width, height, scale}` |
| `click` | `x, y, button=1, count=1` | screenshot after settle |
| `move` | `x, y` | `{x, y}` |
| `drag` | `x1, y1, x2, y2, button=1` | screenshot after settle |
| `scroll` | `x, y, direction, amount=3` | screenshot after settle |
| `type_text` | `text` | screenshot after settle |
| `key` | `combo` (`enter`, `ctrl-c`, `ctrl-alt-del`) | screenshot after settle |
| `wait_stable` | `seconds=1, region?` | screenshot |
| `resize` | `width, height` | `{width, height, scale}` |
| `info` | -- | desktop name, size, scale, pointer, encodings, pixel format |
| `checkpoint` | `name, region?` | the reference image it saved |
| `export_script` | -- | the session as a `.vdo` script |

A region is `[x, y, width, height]`. Every acting tool takes
`screenshot=true` and `settle=0.5`: after acting it waits until the screen
has gone `settle` seconds without changing, then returns a screenshot. To
batch, pass `screenshot=false` and call `screenshot` at the end. A screen
that never goes quiet (video, a spinner) is not an error: once the timeout
passes the tool returns the screenshot with `"settled": false`, since the
action was already sent; do not repeat it.

Screenshots are shrunk to fit 1920x1080 and coordinates are read in the
screenshot's pixels, as `vncdo --max-size` does (see
[Usage](usage.md#screenshots-for-a-model)). Pass `--max-size` to fit your
model's limit, or `--max-size none` for the server's own pixels.

## Errors

A failed tool returns an error result whose text is
`{"kind": ..., "message": ..., "command": ...}`: `kind` is the name of the
`vncdo` exit status (`TIMEOUT`, `AUTHENTICATION_FAILED`,
`CONNECTION_LOST`, `USAGE`, ...) and `command` the tool call, with
`type_text`'s text left out. After a connection failure the next call
connects again.

## Recording

Every tool call that acts is kept as a `.vdo` script, which
`export_script` returns. Started with `--record FILE`, the server
also appends each line to FILE as it goes, and `checkpoint NAME` saves the
settled screen as `NAME.png` beside FILE and adds an `expect` on it, as
`vncdo --record` does (see [Usage](usage.md#recording-what-worked)). The
script then replays with `vncdo FILE` and no model in the loop.
