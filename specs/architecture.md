# Architecture

A map of the package: what each module is for, which way the imports
point, and how bytes, commands and errors move through it. Each section
ends with the spec that owns the detail; this page does not restate them.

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
import only `const` and `pixelformat`, except `decoders/tight.py`, which
imports Pillow to decode JPEG. Pillow is a required dependency.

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
`size` bytes are buffered. `__init__` installs `_handleInitial`
(banner and version) as `_handler` directly; from there each state parks
the next: `_handleSecurityTypes` or `_handleAuth`, then
`_handleServerInit`, `_handleServerName`, and from there
`_handleConnection` for every message. Each state must end by calling
`expect` or `abortConnection`; one that returns without either leaves
itself parked, and the next bytes re-enter it.

Security handlers, message handlers and decoders are generators. Each
yields a byte count and is resumed with exactly that many bytes; it never
sees the transport or a partial read. `RFBClient._pump` is the one driver
for all three. It satisfies yields from `_packet` while bytes suffice, parks
itself through `expect` on a shortfall, hands the generator's return value
to an `on_done` callback, and turns the errors it is told to expect into
`abortConnection`.

What the pump relies on:

- It catches only the tuple it is passed (`_DECODE_ERRORS`,
  `_SECURITY_ERRORS`). A generator that can fail on server data raises
  `DecodeError` or `SecurityError`, never `ValueError`.
- `on_done` runs outside that guard. Anything `updateRectangle` raises
  leaves `dataReceived` as a bare exception with no `abortConnection`.
- Rectangles decode strictly in arrival order and each yield is satisfied
  in full; the zlib streams of `ZRLEDecoder` and `TightDecoder` depend on
  both.
- Every server-declared size is bounded before anything is allocated
  (`requireFits`, `requirePayload`, `rectBuffer`).
- `self.pixel_format` is what the client last asked for. Nothing checks
  that the server honoured it.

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

A decoder subclasses one of four bases and overrides one method; it
returns a `Paste` of pixels in a stated `PixelFormat`, or reports through
a client hook. `specs/decoder-architecture.md` owns the bases, the
contract and the size bounds a decoder must apply; `specs/pixel-format.md`,
`specs/tight-encoding.md` and `specs/cpixel-depth-quirk.md` own the
formats.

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
composites it onto a copy, never into `screen`. `Image.crop` pads an
out-of-range box silently, so every crop goes through `_requireOnScreen`
first. `CursorMode` is compared by identity, so a string must be
converted before it reaches the factory. `specs/cursor.md` owns the
cursor.

**Refresh.** Updates are pulled, never free-running. `refreshScreen` sends
one FramebufferUpdateRequest and installs a `_PendingRefresh` in the single
`_refresh` slot. Its `_FullScreenReceived` is a 1-bit mask of the area not
yet painted. `commitUpdate` re-requests while a full refresh is incomplete
and still progressing, then fires the refresh's Deferred. There is one
`_refresh` and one `_resize` at a time: a second `refreshScreen`
overwrites the slot rather than queueing.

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

A mixin's override of a command method reaches `vncdo` only if the mixin
is applied before `build_command_list` reads `factory.protocol`. Scaling
is (in `build_tool`, or by the `scale-down` command itself); dialects are
not, since `vncdo()` applies them after `build_tool` returns, so a
dialect may override hooks only. Commands in `KEY_ACTIONS`,
`BUTTON_ACTIONS` and `type` bind `VNCDoToolClient` methods directly and
see no override at all. `api` and MCP look methods up on the live
instance, so every override reaches them.

## Settings

A connection setting travels option → factory → protocol. Each has a
class-attribute default on `VNCDoToolFactory`; a front end sets it on its
factory instance (`vncdo`, `build_tool`) or on a generated subclass
(`mcp.Session.factory_class`, from `mcp.Config`). The protocol then
either receives it in `VNCDoToolFactory.buildProtocol`
(`requested_pixel_format`, `requested_encodings`,
`requested_jpeg_quality`, `fuzz`, `blur`) or reads `self.factory.<attr>`
when it needs it (`cursor`, `pseudodesktop`, `force_caps`, `fence`,
`username`, `password`). `VNCLoggingServerFactory` stands in for the
factory of `vnclog`'s observer client and must carry the same attributes:
a new `self.factory.<attr>` read without one there fails the observer
with an `AttributeError` that the proxy logs and swallows.

## Commands as a Deferred chain

`factory.deferred` is the command queue for every front end. It fires with
the connected protocol. Every command method takes the client and returns
the client or a Deferred firing with it, so callbacks added to that one
Deferred run in order, each waiting for the last.

- `vncdo`: `build_command_list` walks the command words before the
  reactor starts and appends each command's callbacks (`key N`, `dclick`
  and a positioned click add several), with a
  `report.running` callback ahead of each and `client.pause` between them
  under `--delay`. `build_tool` then appends the disconnect and
  `factory.done`. `build_tool` and `vncdo()` keep configuring the factory
  after `factory_connect`, which is safe only because `reactor.run()`
  comes last.
- `api`: each proxy call appends one callback and waits for it.
- `vncdo-mcp`: each tool makes `api` proxy calls from the worker thread.
  A tool that acts also returns its `.vdo` line (`click_script`,
  `drag_script`, `key_script`), written separately from the `Session`
  method that acts; change both, or the emitted script stops reproducing
  the action. `tests/unit/test_mcp.py` pins the string, not the
  equivalence.

### Timeouts

Two independent layers, and a caller can hit either:

- **The command's own `timeout=`.** Each wait (`captureScreen`,
  `expectScreen`, `stableScreen`, `resizeScreen` and their region forms)
  passes it to `_withTimeout`, which cancels the wait and fails it with
  `TimeoutError`. For `stable` the bound is `seconds + timeout`
  (`_past`). Input commands take none. `vncdo --timeout` supplies it to
  every wait and also arms one reactor timer on the handshake
  (`_arm_timeout`).
- **The `api` proxy's wait.** `ThreadedVNCClientProxy.timeout` bounds how
  long the calling thread blocks on any call, then raises
  `ProxyTimeoutError` and cancels the reactor-side Deferred. `api.connect`
  passes `None` unless given `timeout=`. MCP sets the proxy's wait to the
  command's window plus `Config.timeout` plus `PROXY_MARGIN`, so the
  command's own `TimeoutError` arrives first.

## Errors and exit statuses

| Raised | Meaning | Becomes |
|---|---|---|
| `decoders.DecodeError` | malformed, oversized or unsupported server data | `abortConnection`, then `vncProtocolError` |
| `security.SecurityError` | negotiation cannot proceed | the same |
| rejected credentials | `security_result` | `vncAuthFailed` |
| `client.ProtocolError`, `AuthenticationError` | the two above, at the client layer | `factory.clientConnectionFailed`: an errback on `factory.deferred` before `vncConnectionMade`; after it, only the connection loss that follows |
| `ConnectionLostError` | a command after the drop, via `_ClosedTransport.write`; a wait in flight | failure of that command |
| `RegionError`, `ScaleError`, `DesktopResizeError`, `TimeoutError` | a command's own failure | failure of that command |
| `api.ProxyTimeoutError` | the caller's wait expired | raised in the caller; the reactor-side call is cancelled |

`VNCDoCLIFactory.done` and `.error` are first-outcome-wins.
`status_for` walks `EXIT_STATUS_FOR_ERROR` in insertion order, first
match wins, to pick an
`ExitStatus`; `mcp.error_kind` walks the same table after its own cases.
`Report` and `JSONReport` receive the same events and differ only in what
they print. `docs/vncdo.md` owns the exit-status table.

## Recording and replay

`vnclog` accepts one viewer, dials the real server, and forwards bytes
unchanged in both directions. Three things watch the traffic as it passes:

- `RFBServer`, mixed into `VNCLoggingServerProxy`, parses the viewer's
  messages and calls an empty `handle_*` stub per message.
  `VNCLoggingServerProxy` overrides the stubs: `handle_keyEvent` and
  `handle_pointerEvent` write `.vdo` lines through `recorder`, and
  `handle_setPixelFormat` and `handle_setEncodings` tell the observer
  what the viewer asked for.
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
`session.vdo` out and calls `vncdo` in-process. Because capture and
replay share the scrubber, a grammar change alters both the archive
written and how a replay is paced.

`docs/capture.md` and `docs/vncdo-replay.md` own the archive layout and
the user-visible behaviour; `specs/testing-framework.md` owns what
captures are for.

## Adding things

Every item also needs a changelog fragment in `changes.d/` if users can
see it.

**An encoding.** `specs/decoder-architecture.md` has the checklist.

**A security type.** `specs/security-handler-architecture.md` has the
checklist.

**A server message.** A `MessageHandler` with `MESSAGE`; the
`const.MsgS2C` member; the tuple in `messages/__init__.py`; a case in
`tests/unit/test_messages.py`.

**A server quirk.** A mixin over `rfb.RFBClient` that overrides hooks
only (see Variants); an entry in `client.DIALECTS`; `--dialect` picks it
up in `vncdo` and `vncdo-mcp`.

**A `vncdo` command.**
1. A `VNCDoToolClient` method returning the client or a Deferred firing
   with it, through `_withTimeout` if it waits; test in
   `tests/unit/test_client.py`.
2. A branch in `build_command_list`, passing `timeout=bound` to a wait;
   test in `tests/unit/test_command.py`.
3. The hard-coded list in `VNCDoToolArgumentParser.format_help`, and
   `docs/commands.md`.
4. If an agent should have it, an MCP tool (below).

**An MCP tool.** A `Session` method doing the work through the `api`
proxy; a `DESCRIPTIONS` entry and an `@tool` function in `build_server`;
if it changes the screen, a `*_script` function giving its `.vdo` line,
which must stay equivalent to the `Session` method; `docs/mcp.md`;
`tests/unit/test_mcp.py`.

**A connection option shared by `vncdo` and `vncdo-mcp`.** Following
Settings above: a class attribute on `VNCDoToolFactory` and the same on
`VNCLoggingServerFactory`; the argument in `vncdo()` (or
`add_standard_options` if `vnclog` takes it too) and its assignment in
`vncdo()`; separately, a `Config` field, the argument in
`mcp.parse_args` and its use in `Session.factory_class`; `docs/vncdo.md`
and `docs/mcp.md`.

**A recorded `vnclog` event.** The message's length in
`loggingproxy.TYPE_LEN` and in `replay.client_message_length`; a parse
branch in `RFBServer._handle_protocol` calling a new empty `handle_*`
stub; the override on `VNCLoggingServerProxy` writing through `recorder`;
`docs/vnclog.md`; `tests/unit/test_loggingproxy.py`.

**An exit status.** An `ExitStatus` member; its place in
`EXIT_STATUS_FOR_ERROR`, in precedence order; a case in `mcp.error_kind`
if MCP should report it differently; the status table in
`VNCDoToolArgumentParser.format_help`; `docs/vncdo.md`.
