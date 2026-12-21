# Architecture

A map of the package: what each module is for, which way the imports
point, how bytes, commands and errors move through it, and the rules that
hold across files. It names the code to open next and leaves the detail
to it. Each section ends with the spec that owns the rest.

## Layers

Imports point downward only, except the one marked.

```
front ends    command.py (vncdo, vnclog, vncdo-replay)   mcp.py (vncdo-mcp)
                  |          \                              |
library           |           api.py  <---------------------+
                  |             |  (api imports command.parse_server: upward)
recording     loggingproxy.py   replay.py
                  |      \        |
client        client.py   capture.py      imagematch.py
                  |
protocol      rfb.py
                  |
plug-ins      decoders/   messages/   security/ -> vencrypt.py
transport     websocket.py
vocabulary    const.py   pixelformat.py   keys.py   cursor.py
```

| Module | Responsibility |
|---|---|
| `const.py` | Wire numbers as enums; an unrecognised server value prints instead of raising. |
| `pixelformat.py` | The wire pixel format and pure derivations from it. |
| `keys.py` | Key names to keysyms. |
| `cursor.py` | `CursorMode`, a capture policy, not wire code. |
| `websocket.py` | WebSocket as a pseudo address family. |
| `vencrypt.py` | VeNCrypt policy, no wire I/O. |
| `security/` | One handler per security type. |
| `decoders/` | One decoder per rectangle encoding. |
| `messages/` | One handler per server message other than FramebufferUpdate. |
| `rfb.py` | `RFBClient`: the protocol state machine and the hooks subclasses override. Vendored. |
| `client.py` | `VNCDoToolClient` and its factory: framebuffer, commands, waits, scaling, dialects, errors. |
| `imagematch.py` | Whether two images are the same screen. |
| `api.py` | Blocking facade over the reactor for non-Twisted callers. |
| `capture.py` | Capture archives. No Twisted. |
| `loggingproxy.py` | The `vnclog` man-in-the-middle proxy. |
| `replay.py` | Serves a capture archive to a live client. |
| `command.py` | The console entry points, the command language, reporting and exit statuses. |
| `mcp.py` | The `vncdo-mcp` stdio server. |

Nothing below `rfb.py` imports Twisted except `websocket.py`, `vencrypt.py`
and `security/` (for `startTLS` and logging). `decoders/` and `messages/`
import only `const` and `pixelformat`, except `decoders/tight.py`, which
imports Pillow to decode JPEG. Pillow is a required dependency.

## Threads

Everything in the package runs on the Twisted reactor thread. `vncdo`,
`vnclog` and `vncdo-replay` run the reactor on the main thread. `api`
runs it once in a daemon thread and cannot restart it, so a caller's
thread talks to it through a proxy. `vncdo-mcp` adds asyncio on the main
thread and funnels every tool through a one-worker executor, the only
thread that touches the proxy.

```mermaid
sequenceDiagram
    participant C as caller thread<br/>(or MCP worker)
    participant P as ThreadedVNCClientProxy
    participant R as reactor thread
    participant D as factory.deferred
    C->>P: client.method(args)
    P->>R: callFromThread(addCallbacks)
    R->>D: append method as a callback
    D-->>R: runs once earlier commands finish
    R-->>P: result put on a queue
    P-->>C: result, or raise
    Note over P,R: on proxy timeout: ProxyTimeoutError<br/>in the caller, the call cancelled on the reactor
```

`docs/library.md` owns the caller-visible rules; `specs/agent-friendly.md`
owns the MCP threading.

## Reading the wire

Two styles of parser share one receive buffer. The handshake and message
framing are callback states: each parks the next with `expect`, and must
end by calling `expect` or `abortConnection`; one that does neither stays
parked and the next bytes re-enter it. Security handlers, message handlers
and decoders are generators that yield a byte count and get exactly that
many bytes back, never the transport. `RFBClient._pump` is the one driver
for all three.

```mermaid
flowchart TD
    T[transport] --> E["_handleExpected<br/>(callback states)"]
    E --> H[handshake]
    H --> S["security.HANDLERS"]
    E --> M{"_handleConnection<br/>message type"}
    M -- FramebufferUpdate --> RH[rectangle header] --> DEC["decoders.DECODERS"]
    M -- other --> MSG["messages.HANDLERS"]
    S --> P["_pump"]
    DEC --> P
    MSG --> P
    P -- short of bytes --> E
    P -- done --> CB["on_done:<br/>updateRectangle, next state"]
    P -- expected error --> A[abortConnection]
```

What the pump relies on:

- It catches only the error tuple it is passed, and `on_done` runs outside
  that guard: anything `updateRectangle` raises escapes `dataReceived`
  with no `abortConnection`.
- Rectangles decode strictly in arrival order and each yield is satisfied
  in full; the zlib streams of ZRLE and Tight depend on both.
- `self.pixel_format` is what the client last asked for. Nothing checks
  that the server honoured it.
- Each registry's `for_connection()` builds fresh instances, because a
  decoder may hold per-connection state (the zlib streams).

`specs/decoder-architecture.md` and
`specs/security-handler-architecture.md` own the plug-in contracts, what a
generator raises on bad server data, and how sizes are bounded.

### Handshake

```mermaid
flowchart TD
    V[ProtocolVersion] -- "3.7+" --> N[security type count]
    V -- "3.3" --> AU[server-chosen type]
    N -- "0" --> F[refusal reason]
    AU -- invalid --> F
    N -- types --> ST[client picks a type]
    ST --> SH["security handler (pump)"]
    AU --> SH
    SH -- proceed --> CI["ClientInit, ServerInit, name"]
    CI --> L["message loop; vncConnectionMade"]
    F --> X[abortConnection]
    ST -- none in common --> X
    SH -- error --> X
```

VeNCrypt spans three places: `security.VeNCryptHandler` does the wire
exchange, `vencrypt.choose` picks the subtype, and `RFBClient` holds the
flag that turns a failed TLS handshake into a protocol error. The upgrade
is `transport.startTLS` on the live connection.

## The client

`VNCDoToolClient` overrides the `RFBClient` hooks and adds everything a
caller uses. The rules a change must keep:

- `screen` holds server pixels only. The cursor is an overlay composited
  onto a copy, never into `screen`. `specs/cursor.md` owns the cursor.
- `CursorMode` is compared by identity, so a string must be converted
  before it reaches the factory.
- `Image.crop` pads an out-of-range box silently, so every command's crop
  goes through `_requireOnScreen` first, and `CopyRectDecoder` bounds its
  source against the framebuffer before `copyRectangle` crops.
- Updates are pulled, never free-running. There is one pending refresh and
  one pending resize at a time: a second `refreshScreen` overwrites the
  slot rather than queueing.

`specs/expect-matching.md` and `specs/screen-stability.md` own the waits.

**Variants.** Scaling and the server dialects are mixins. `_mixInto`
replaces `factory.protocol` with a subclass of `(mixin,
factory.protocol)`, so a caller's own client subclass survives. A mixin's
override of a command method reaches `vncdo` only if it is applied before
`build_command_list` reads `factory.protocol`: scaling is, dialects are
not, so a dialect may override hooks only. Commands in `KEY_ACTIONS`,
`BUTTON_ACTIONS` and `type` bind `VNCDoToolClient` methods directly and
see no override at all. `api` and MCP look methods up on
`factory.protocol` at call time, so every mixin reaches them.

## Settings

A connection setting travels option → factory → protocol. Each has a
class-attribute default on `VNCDoToolFactory`; a front end sets it on its
factory instance or on a generated subclass (MCP). The protocol receives
it in `buildProtocol` or reads `self.factory.<attr>` when it needs it.
`VNCLoggingServerFactory` stands in for the factory of `vnclog`'s observer
client and must carry the same attributes: a new `self.factory.<attr>`
read without one there fails the observer with an `AttributeError` that
the proxy logs and swallows.

## Commands as a Deferred chain

`factory.deferred` is the command queue for every front end. It fires with
the connected protocol, and every command returns the client or a Deferred
firing with it, so callbacks run in order, each waiting for the last.

```mermaid
flowchart LR
    V["vncdo:<br/>build_command_list"] --> D[factory.deferred]
    A["api: each proxy call"] --> D
    M["vncdo-mcp: tool → proxy call"] --> A
    C[vncConnectionMade] -- fires --> D
    D --> C1[command] --> C2[command] --> Z["disconnect, done<br/>(vncdo)"]
```

- `vncdo` appends the whole script before the reactor starts.
  `build_tool` and `vncdo()` keep configuring the factory after
  `factory_connect`, which is safe only because `reactor.run()` comes
  last.
- An MCP tool that acts also returns its `.vdo` line from a `*_script`
  function written apart from the `Session` method that acts; change
  both, or the emitted script stops reproducing the action.

**Timeouts** come in two independent layers. A wait's own `timeout=` fails
that command with `TimeoutError`. The `api` proxy's wait bounds how long
the calling thread blocks on any call. MCP sets the proxy's wait wider
than the command's own, so the command's `TimeoutError` arrives first.

## Errors and exit statuses

| Raised | Becomes |
|---|---|
| `decoders.DecodeError`, `security.SecurityError` | `abortConnection`, then `vncProtocolError` |
| rejected credentials | `vncAuthFailed` |
| `client.ProtocolError`, `AuthenticationError` | `factory.clientConnectionFailed`: in `VNCDoToolFactory`, an errback on `factory.deferred` before `vncConnectionMade` and nothing after it; `VNCDoCLIFactory` reports it as the exit status either way |
| `ConnectionLostError` | failure of the command that wrote after the drop, or of a refresh in flight; an in-flight resize fails with `DesktopResizeError` instead |
| `RegionError`, `ScaleError`, `DesktopResizeError`, `TimeoutError` | failure of that command |
| `api.ProxyTimeoutError` | raised in the caller; the reactor-side call is cancelled |

`vncdo`'s outcome is first-outcome-wins, and `EXIT_STATUS_FOR_ERROR` is
read in order, first match wins; `mcp.error_kind` reads the same table
after its own cases. `docs/vncdo.md` owns the exit-status table.

## Recording and replay

`vnclog` accepts one viewer, dials the real server, and forwards bytes
unchanged both ways while three observers watch:

```mermaid
flowchart LR
    VW[viewer] <--> PX[vnclog proxy] <--> SV[server]
    PX -. viewer messages .-> RS["RFBServer stubs:<br/>.vdo lines, format requests"]
    PX -. server stream .-> OB["VNCLoggingClient<br/>(decodes from ServerInit)"]
    PX -.->|"both streams, with --capture-raw"| CW[CaptureWriter]
```

`HandshakeScrubber` links capture and replay. On capture it rewrites the
handshake to security type None and drops the credential exchange,
failing closed on a type it cannot follow. On replay a fresh scrubber
paces the recorded server bytes against the live client. Because both
share it, a grammar change alters both the archive written and how a
replay is paced.

`docs/capture.md` and `docs/vncdo-replay.md` own the archive and the
user-visible behaviour; `specs/testing-framework.md` owns what captures
are for.

## Where new pieces plug in

| A new | Plugs into | Spec |
|---|---|---|
| encoding | `decoders.DECODERS` | `specs/decoder-architecture.md` |
| security type | `security.HANDLERS` | `specs/security-handler-architecture.md` |
| server message | `messages.HANDLERS` | |
| server quirk | `client.DIALECTS`, hooks only (see Variants) | |
| `vncdo` command | a `VNCDoToolClient` method and `build_command_list` | `docs/commands.md` |
| MCP tool | a `Session` method and `build_server` | `specs/agent-friendly.md` |
| connection option | Settings, above | |
| exit status | `EXIT_STATUS_FOR_ERROR` | `docs/vncdo.md` |

Some facts are still written in two places that no test ties together,
so a change to one silently misses the other:

- the command list in `VNCDoToolArgumentParser.format_help` and the
  branches of `build_command_list`;
- the options `vncdo()` and `mcp.parse_args` both declare;
- `loggingproxy.TYPE_LEN` and `replay.client_message_length`;
- each MCP `*_script` function and its `Session` method;
- a `DECODERS` entry, its `const.Encoding` member and `ENCODING_NAMES`;
- a `VNCDoToolFactory` attribute and `VNCLoggingServerFactory`'s copy.

A test that fails when the two disagree, or one source for both, removes
the entry here.
