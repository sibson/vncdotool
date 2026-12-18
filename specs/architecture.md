# Architecture

A map of the package: what each module is for, which way the imports
point, and how bytes, commands and errors move through it. Each section
ends with the spec that owns the detail; this page does not restate them.

## Layers

Imports point downward only, with the two exceptions marked.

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
| `const.py` | Wire numbers as enums. `IntEnumLookup.lookup` returns a member or an `Unknown` sentinel, so an unrecognised server value prints instead of raising. |
| `pixelformat.py` | `PixelFormat` (the 16-byte wire struct) and pure, cached derivations from it: `raw_mode`, `cpixel_bytes`, `cpixel_offset`, `tpixel_bytes`, `channel_tolerance`; the named table `PIXEL_FORMATS`. |
| `keys.py` | Keysym table and `decode_key`, which turns `ctrl-c` into keysyms. |
| `cursor.py` | `CursorMode`, a capture policy, not wire code. |
| `websocket.py` | WebSocket as a pseudo address family (`Transport.WEBSOCKET`, `AddressFamily`), URL helpers, and `connect`. |
| `vencrypt.py` | VeNCrypt policy with no wire I/O: subtype preference, `TLSPolicy`, `Credentials`, `choose`, `client_options`. |
| `security/` | One `SecurityHandler` per security type. |
| `decoders/` | One `Decoder` per rectangle encoding, plus `RectBuffer`. |
| `messages/` | One `MessageHandler` per server message other than FramebufferUpdate. |
| `rfb.py` | `RFBClient`: buffering, the handshake state machine, the pump, client-to-server writers, and the hooks subclasses override. `RFBFactory`. Vendored. |
| `client.py` | `VNCDoToolClient`: framebuffer, command surface, waits. `VNCDoToolFactory`, `factory_connect`, scaling, dialects, the exception hierarchy. |
| `imagematch.py` | Whether two images are the same screen within `fuzz` and `blur`. |
| `api.py` | Blocking facade over the reactor for non-Twisted callers. |
| `capture.py` | `HandshakeScrubber` and `CaptureWriter`. No Twisted. |
| `loggingproxy.py` | The `vnclog` man-in-the-middle proxy. |
| `replay.py` | Loads a capture archive and serves it to a live client. |
| `command.py` | The three console entry points, the command language, reporting and exit statuses, server address parsing. |
| `mcp.py` | The `vncdo-mcp` stdio server. |

Nothing below `rfb.py` imports Twisted except `websocket.py`, `vencrypt.py`
and `security/` (for `startTLS` and logging). `decoders/` and `messages/`
import only `const` and `pixelformat`. Pillow is optional at the client
layer: `client.py` substitutes a sentinel that raises on first use, so key
and pointer commands work without it.

## Threads

Everything in the package runs on the Twisted reactor thread. `vncdo`,
`vnclog` and `vncdo-replay` call `reactor.run()` on the main thread and
never start another.

`api.connect` starts the reactor once, in a daemon thread, and returns a
`ThreadedVNCClientProxy`. The proxy's `__getattr__` turns a method call
into a callback appended to `factory.deferred` on the reactor thread, and
blocks the caller on a `queue.Queue` for the result. The reactor cannot be
restarted after `shutdown`. `docs/library.md` owns the caller-visible
rules.

`vncdo-mcp` adds a third thread: the MCP SDK runs asyncio on the main
thread, and `build_server` funnels every tool call through a one-worker
`ThreadPoolExecutor`, which is the only thread that touches the `api`
proxy. `specs/agent-friendly.md` owns that design.

## Reading the wire

`RFBClient.dataReceived` appends to `_packet` and runs the current handler.
Two styles of parser share that buffer.

The handshake and message framing are callback states. `expect(handler,
size, *args)` parks one continuation, and `_handleExpected` calls it once
`size` bytes are buffered: `_handleInitial` (banner and version), then
`_handleSecurityTypes` or `_handleAuth`, then `_handleServerInit`,
`_handleServerName`, and from there `_handleConnection` for every message.

Security handlers, message handlers and decoders are generators. Each
yields a byte count and is resumed with exactly that many bytes; it never
sees the transport or a partial read. `RFBClient._pump` is the one driver
for all three. It satisfies yields from `_packet` while bytes suffice, parks
itself through `expect` on a shortfall, hands the generator's return value
to an `on_done` callback, and turns the errors it is told to expect into
`abortConnection`.

Three registries feed the pump. Each is a dict of classes keyed by a class
attribute, and each has a `for_connection()` that instantiates every entry,
because some carry per-connection state:

| Registry | Key | Entry point | State an instance may hold |
|---|---|---|---|
| `security.HANDLERS` | `SECURITY_TYPE` | `handle(client)` returns whether to proceed | none |
| `decoders.DECODERS` | `ENCODING` | `decode(client, rect, pixel_format)` returns an `Outcome` | zlib streams (`ZRLEDecoder`, `TightDecoder`) |
| `messages.HANDLERS` | `MESSAGE` | `handle(client)` | none |

### Handshake

`_handleInitial` answers with the highest version in
`SUPPORTED_SERVER_VERSIONS` not above the server's, capped at 3.8. Below
3.7 the server names the security type; from 3.7 the client picks the
numerically largest type both sides support. A handler returning true leads
to ClientInit, ServerInit, and `vncConnectionMade`.

VeNCrypt spans three places: `security.VeNCryptHandler` does the wire
exchange, `vencrypt.choose` picks the subtype, and `RFBClient` holds the
flag that turns a failed TLS handshake into a protocol error. The upgrade
is `transport.startTLS` on the live connection. `specs/security-handler-architecture.md`
owns the handler contract.

### Framebuffer updates

```
_handleConnection      message type
_handleFramebufferUpdate   rectangle count; beginUpdate()
_handleRectangle       12-byte header; look up decoder
_pumpRectangle         decoder.decode(...)  ->  Outcome(changed, paste)
_finishRectangle       updateRectangle(x, y, w, h, pixels, pixel_format)
                       repeat, then commitUpdate(rectangles)
```

A decoder subclasses one of four bases, each of which implements `decode`
and names the one method to override:

| Base | Override | Used by |
|---|---|---|
| `PixelDecoder` | `decodePixels(target, pixel_format)` paints a `RectBuffer` | Hextile, RRE, CoRRE, ZRLE |
| `WholeRectDecoder` | `decodeRect(w, h, pixel_format)` returns bytes and their format | Tight |
| `ClientDecoder` | `decodeForClient(client, rect, pixel_format)` calls a client hook | CopyRect, Cursor |
| `ControlDecoder` | `decodeForControl(client, x, y, w, h)` reads no bytes | DesktopSize, PointerPos, QEMU extended key |

`RawDecoder` and `ExtendedDesktopSizeDecoder` override `decode` directly.
`Paste` carries its own `PixelFormat` because Tight emits 3-byte RGB
whatever the connection's format.

A decoder may ask the client for `requireFits`, `rectBuffer` and
`requirePayload`, all of which bound a server-declared size before
anything is allocated and raise `DecodeError`. `rectBuffer` reuses one
backing `bytearray` across rectangles. `specs/decoder-architecture.md`
owns the decoder contract; `specs/pixel-format.md`, `specs/tight-encoding.md`
and `specs/cpixel-depth-quirk.md` own the formats.

## The client

`VNCDoToolClient` overrides the `RFBClient` hooks and adds everything a
caller uses.

**Negotiation.** `vncConnectionMade` runs `setImageMode` (keep the server's
pixel format when `pixelformat.raw_mode` can unpack it, otherwise request
one), builds the encoding list from `requested_encodings` or
`decoders.DEFAULT_ENCODINGS` plus the pseudo-encodings the factory's
settings ask for, and fires `factory.deferred` with the protocol.

**Framebuffer.** `screen` is one RGB Pillow image holding server pixels
only. `updateRectangle` unpacks a paste with `Image.frombytes` and pastes
it; `copyRectangle` crops and pastes. The cursor is an overlay: in
`CursorMode.LOCAL`, `updateCursor` stores the shape and `_render`
composites it onto a copy. `specs/cursor.md` owns that.

**Refresh.** Updates are pulled, never free-running. `refreshScreen` sends
one FramebufferUpdateRequest and installs a `_PendingRefresh` in the single
`_refresh` slot. Its `_FullScreenReceived` is a 1-bit mask of the area not
yet painted. `commitUpdate` re-requests while a full refresh is incomplete
and still progressing, then fires the refresh's Deferred.

**Waits.** `captureScreen` is a refresh then a save. `expectScreen` loops
in `_expectCompare`: compare, and on a miss request an incremental refresh
and re-enter. `stableScreen` hands off to a `_StableWatch`, which holds a
baseline frame and a timer that any differing frame resets.
`resizeScreen` installs a `_PendingResize` and resolves it from
`updateExtendedDesktopSize`. `specs/expect-matching.md` and
`specs/screen-stability.md` own the matching and stability rules.

**Variants.** `VNCDoToolScaledClient` maps caller coordinates to native
ones and shrinks captures. `KasmVNCDialect` and `VMWareDialect` each
override one wire detail. `apply_scale_down` and `apply_dialect` call
`_mixInto`, which replaces `factory.protocol` with a new subclass of
`(mixin, factory.protocol)`, so a caller's own client subclass survives.

## Commands as a Deferred chain

`factory.deferred` is the command queue for every front end. It fires with
the connected protocol. Every command method takes the client and returns
the client or a Deferred firing with it, so callbacks added to that one
Deferred run in order, each waiting for the last.

- `vncdo`: `build_command_list` walks the command words before the
  reactor starts and appends one callback per command, with a
  `report.running` callback ahead of each and `client.pause` between them
  under `--delay`. `build_tool` then appends the disconnect and
  `factory.done`.
- `api`: each proxy call appends one callback and waits for it.
- `vncdo-mcp`: each tool makes `api` proxy calls from the worker thread.

`_withTimeout` bounds the waiting commands; input commands are unbounded.

## Errors and exit statuses

| Raised | Meaning | Becomes |
|---|---|---|
| `decoders.DecodeError` | malformed, oversized or unsupported server data | `abortConnection`, then `vncProtocolError` |
| `security.SecurityError` | negotiation cannot proceed | the same |
| rejected credentials | `security_result` | `vncAuthFailed` |
| `client.ProtocolError`, `AuthenticationError` | the two above, at the client layer | errback on `factory.deferred` |
| `ConnectionLostError` | a command after the drop, via `_ClosedTransport.write`; a wait in flight | failure of that command |
| `RegionError`, `ScaleError`, `DesktopResizeError`, `TimeoutError` | a command's own failure | failure of that command |
| `api.ProxyTimeoutError` | the caller's wait expired | raised in the caller; the reactor-side call is cancelled |

`VNCDoCLIFactory.done` and `.error` are first-outcome-wins.
`status_for` walks `EXIT_STATUS_FOR_ERROR` in insertion order to pick an
`ExitStatus`; `mcp.error_kind` walks the same table after its own cases.
`Report` and `JSONReport` receive the same events and differ only in what
they print. `docs/vncdo.md` owns the exit-status table.

## Recording and replay

`vnclog` accepts one viewer, dials the real server, and forwards bytes
unchanged in both directions. Three things watch the traffic as it passes:

- `RFBServer`, mixed into `VNCLoggingServerProxy`, parses the viewer's
  messages and writes them as `.vdo` lines (`handle_keyEvent`,
  `handle_pointerEvent`).
- `VNCLoggingClient`, a `VNCDoToolClient` on a `NullTransport`, decodes
  the server's stream from ServerInit onward.
- With `--capture-raw`, a `CaptureWriter` keeps both streams.

`HandshakeScrubber` is a generator grammar over both directions at once:
each step yields the direction and byte count it needs next. On capture it
rewrites the handshake to security type None and drops the credential
exchange, failing closed on a type it cannot follow. On replay
`ReplayProtocol` runs a fresh scrubber as a pacing oracle, writing recorded
server bytes when the grammar wants them and waiting for the live client
when it wants those, then sends the remainder on the first
FramebufferUpdateRequest. `vncdo-replay`'s client mode writes the archive's
`session.vdo` out and calls `vncdo` in-process.

`docs/capture.md` and `docs/vncdo-replay.md` own the archive layout and
the user-visible behaviour; `specs/testing-framework.md` owns what
captures are for.

## Adding things

| To add | Write | Register |
|---|---|---|
| an encoding | a `Decoder` subclass with `ENCODING` | the tuple in `decoders/__init__.py`; `ENCODING_NAMES` if users may name it |
| a security type | a `SecurityHandler` with `SECURITY_TYPE` | the tuple in `security/__init__.py` |
| a server message | a `MessageHandler` with `MESSAGE` | the tuple in `messages/__init__.py` |
| a server quirk | a mixin over `rfb.RFBClient` | `client.DIALECTS` |
| a `vncdo` command | a `VNCDoToolClient` method returning the client | a branch in `build_command_list`; `docs/commands.md` |
| an exit status | an `ExitStatus` member | `EXIT_STATUS_FOR_ERROR`, in precedence order; `docs/vncdo.md` |
