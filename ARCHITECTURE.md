# Architecture

## Layers

An arrow is an import. An import that a longer path already implies is left
out, and so are `const.py`, `pixelformat.py`, `keys.py` and `cursor.py`,
which any module may use. The dotted arrow is an import `command.py` makes
only when `vncdo mcp` runs; it closes a cycle with `mcp.py`.

```mermaid
flowchart TD
    MCP["mcp.py<br/>(vncdo-mcp)"] --> API[api.py]
    MCP --> CMD["command.py<br/>(vncdo, vnclog, vncdo-replay)"]
    API --> CL[client.py]
    CMD -. "vncdo mcp" .-> MCP
    CMD --> SEC[secret.py]
    CMD --> LOG[loggingproxy.py]
    LOG --> CL
    LOG --> REP[replay.py]
    REP --> CAP[capture.py]
    CL --> RFB[rfb.py]
    CL --> IM[imagematch.py]
    CMD --> REC[recorder.py]
    MCP --> REC
    REC --> CL
    CL --> ADDR[address.py]
    CL --> SS[screensharing.py]
    SS --> RFB
    ADDR --> WS[websocket.py]
    RFB --> DEC[decoders/]
    RFB --> MSG[messages/]
    RFB --> SH[security/]
    SH --> VEN[vencrypt.py]
```

| Module | Responsibility |
|---|---|
| `const.py` | Wire numbers as enums; an unrecognised server value prints instead of raising. |
| `pixelformat.py` | The wire pixel format and pure derivations from it. |
| `keys.py` | Key names to keysyms, and what a server needs sent in place of a key it would change. |
| `cursor.py` | `CursorMode`, a capture policy, not wire code. |
| `websocket.py` | WebSocket as a pseudo address family. |
| `address.py` | A server address from its string form, and back for a message. |
| `vencrypt.py` | VeNCrypt policy, no wire I/O. |
| `security/` | One handler per security type. |
| `decoders/` | One decoder per rectangle encoding. |
| `messages/` | One handler per server message other than FramebufferUpdate. |
| `rfb.py` | `RFBClient`: the protocol state machine and the hooks subclasses override. Vendored. |
| `client.py` | `VNCDoToolClient` and its factory: framebuffer, commands, waits, scaling, dialects, errors. |
| `imagematch.py` | Whether two images are the same screen, and where they differ. |
| `screensharing.py` | What macOS Screen Sharing needs from a client beyond the protocol. |
| `recorder.py` | `RecorderClient`: a client that records its screen to a WebM video, asking the server for updates while it does. |
| `webm.py` | Writes images to a WebM file as VP8 key frames. No Twisted. |
| `api.py` | Blocking facade over the reactor for non-Twisted callers. |
| `secret.py` | Where a declared secret's value comes from: environment, file, keychain or command. |
| `capture.py` | Capture archives. No Twisted. |
| `loggingproxy.py` | The `vnclog` man-in-the-middle proxy. |
| `replay.py` | Serves a capture archive to a live client; measures client messages, for `vnclog` too. |
| `command.py` | The console entry points, the command language, reporting and exit statuses. |
| `mcp.py` | The `vncdo-mcp` stdio server. |

Nothing below `rfb.py` imports Twisted except `websocket.py`, `vencrypt.py`
and `security/` (for `startTLS` and logging). `decoders/` and `messages/`
import only `const` and `pixelformat`, except `decoders/tight.py`, which
imports Pillow to decode JPEG.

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
    P->>R: callFromThread(addBoth)
    R->>D: append the call's own Deferred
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
    AU -- unsupported --> X
    SH -- error --> X
```

## The client

`VNCDoToolClient` overrides the `RFBClient` hooks and adds everything a
caller uses. Updates are pulled, never free-running, except while a
`RecorderClient` records: it asks again after each update, up to five times a second. There is one pending
refresh and one pending resize at a time: a second `refreshScreen`
overwrites the slot rather than queueing. A pointer action waiting for a
position holds the slot too, so a caller that does not chain can lose it.

`specs/expect-matching.md` and `specs/screen-stability.md` own the waits.

**Scaling.** `--downscale` changes the coordinates and images a caller
sees. Every client scales: `scale_factor` is an exact `Fraction` computed from
`downscale` and the current desktop size, and is 1 for a native session. A
position is converted to the server's pixels once, on entry; everything
below it, `x` and `y` included, is in the server's pixels, and `pointer`
converts back. A region to capture or compare stays in the caller's pixels
until `_renderDownscaled` crops and shrinks it, because its edges can fall
inside a server pixel. `expectRegion` works at its reference's factor, not
the session's.

**Dialects.** `--dialect` changes the wire traffic for a server that departs
from the protocol. One may be wanted on top of a client subclass the caller
supplied, so it is a mixin rather than a fixed subclass: `apply_dialect`
replaces `factory.protocol` with a subclass of `(dialect, factory.protocol)`.

What a dialect can override depends on when the front end looks the method up:

- `vncdo` takes command methods from `factory.protocol` as
  `build_command_list` runs, before the dialect is mixed in, so a dialect
  may override hooks only.
- Commands in `KEY_ACTIONS`, `BUTTON_ACTIONS` and `type` bind
  `VNCDoToolClient` methods directly and see no override at all.
- `api` declares each command on `ThreadedVNCClientProxy` with `blocking`, which
  looks the method up on `factory.protocol` at call time, so a dialect reaches it.
  A new client command needs its line there.
- MCP mixes the dialect in before it runs `build_command_list`, and takes
  every other method through the `api` proxy.

## Settings

A connection setting travels option → factory → protocol. Each has a
class-attribute default on `VNCDoToolFactory`; a front end sets it on its
factory instance or on a generated subclass (MCP). The protocol receives
it in `buildProtocol` or reads `self.factory.<attr>` when it needs it.
`vnclog`'s observer client gets a plain `VNCDoToolFactory`, one for each
viewer: no `vnclog` option reaches it.

## Commands as a Deferred chain

`factory.deferred` is the command queue for every front end. It fires with
the connected protocol, and every command returns a Deferred firing with it,
so callbacks run in order, each waiting for the last.

```mermaid
flowchart LR
    V["vncdo:<br/>build_command_list"] --> D[factory.deferred]
    A["api: each proxy call"] --> D
    M["vncdo-mcp: tool → its vdo line,<br/>build_command_list"] --> A
    C[vncConnectionMade] -- fires --> D
    D --> C1[command] --> C2[command] --> Z["disconnect, done<br/>(vncdo)"]
```

- `vncdo` appends the whole script before the reactor starts.
  `build_tool` and `vncdo()` keep configuring the factory after
  `factory_connect`, which is safe only because `reactor.run()` comes
  last.
- `factory.server_timeout` limits each wait on the server. `factory_connect`
  ends an attempt whose handshake outlasts it, and
  `VNCDoToolClient._withServerTimeout` ends any later wait that does, unless the call
  was given its own `timeout=`. A front end sets the number and never cancels
  or closes an attempt itself.
- `factory.disconnected` never fires under `VNCDoCLIFactory`, which reports an
  exit status instead.

MCP sets the proxy's wait to the command's window plus `factory.server_timeout`
plus `PROXY_MARGIN`, so the command's `TimeoutError` arrives before `ProxyTimeoutError`.

## Errors and exit statuses

| Raised | Becomes |
|---|---|
| `decoders.DecodeError`, `security.SecurityError` | `abortConnection`, then `vncProtocolError` |
| rejected credentials | `vncAuthFailed` |
| `client.ProtocolError`, `AuthenticationError` | `factory.clientConnectionFailed`: in `VNCDoToolFactory`, an errback on `factory.deferred` before `vncConnectionMade` and nothing after it; `VNCDoCLIFactory` reports it as the exit status either way |
| `ConnectionLostError` | failure of the command waiting on the server at the drop, or of one that writes after it |
| `RegionError`, `ScaleError`, `DesktopResizeError`, `TimeoutError` | failure of that command |

`vncdo` keeps the first outcome a run reports. `EXIT_STATUS_FOR_ERROR` is
matched in order, and the first match decides the status. `mcp.error_kind`
checks its own cases, then the same table. `docs/vncdo.md` owns the
exit-status table.

An exception nothing caught reaches the same `Report` through
`Report.unhandled`, which `setup_logging` installs as `sys.excepthook`.
Each console entry point in `command.py` calls `prepare_stderr` first, so `sys.stderr` is
never None and text that could not be written does not change the exit
status. A direct write to `sys.stderr` still has to suppress `OSError`;
`argparse` and `logging` already do.

## Recording and replay

`vnclog` dials the real server once for each viewer that connects, and
forwards bytes unchanged both ways while three observers watch. With
`--one-shot` or `--capture-raw` it serves a single session and refuses a
second viewer.

```mermaid
flowchart LR
    VW[viewer] <--> PX[vnclog proxy] <--> SV[server]
    PX -. viewer messages .-> RS["VNCLoggingServerProxy<br/>(RFBServer handle_*): .vdo lines, format requests"]
    PX -. server stream .-> OB["VNCLoggingClient<br/>(decodes from ServerInit)"]
    PX -.->|"both streams, with --capture-raw"| CW[CaptureWriter]
```

`HandshakeScrubber` links recording, capture and replay. On capture it
rewrites the handshake to security type None and drops the credential
exchange, failing closed on a type it cannot follow. `RFBServer` runs one of
its own on every session, with `session_only`, which returns only what
follows ClientInit in each stream: that is all the `handle_*` methods and the
observer see, and a type it cannot follow records nothing. A side that sends
ahead is held until the grammar reaches its bytes, so one tap's `feed` can
release bytes for the other, which its next `feed` returns. On replay a fresh
scrubber paces the recorded server bytes against the live client. Because all
three share it, a grammar change alters the script, the archive written and
how a replay is paced.

A `Recorder` is unrelated: it writes what the screen showed, not the wire. `RecorderClient`
is the client that feeds it, in place of `VNCDoToolClient` under `vncdo --video` and always
under `vncdo-mcp`. `specs/session-video.md` owns it.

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
| MCP tool | a `Session` method, through `Session.run` if it sends input, and `build_server` | `specs/agent-friendly.md` |
| connection option | `add_session_options`, which `vncdo` and `vncdo-mcp` share, or `add_server_options`, which `vnclog` takes too; then Settings, above | |
| exit status | `EXIT_STATUS_FOR_ERROR` | `docs/vncdo.md` |

These facts are written in two places that no test ties together, so a
change to one silently misses the other:

- the command list in `VNCDoToolArgumentParser.format_help` and the
  branches of `build_command_list`;
- a `DECODERS` entry, its `const.Encoding` member and `ENCODING_NAMES`.
