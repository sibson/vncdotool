# Design notes

What a full read of the package turned up that the code does not say on
its face: rules that hold it together, defects traced but not yet fixed,
structure worth changing, and documents that disagree with the code.
`specs/architecture.md` is the map; read it first.

Every entry describes the code as it stands. Fixing one means deleting it
here in the same commit. Each defect was traced through the code by a
second reader told to refute it; none has a regression test yet, so write
the failing test before the fix.

## Rules the code relies on

**Parser (`rfb.py`)**

- A handler called by `_handleExpected` must end by calling `expect` or
  `abortConnection`. Returning without either leaves the old handler
  parked, and the next bytes re-enter it.
- `_pump` catches only the tuple it is passed (`_DECODE_ERRORS`,
  `_SECURITY_ERRORS`). A decoder or handler that can fail on server data
  raises `DecodeError` or `SecurityError`, never `ValueError`.
- `_pump` runs `on_done` outside that guard. Anything `updateRectangle`
  raises leaves `dataReceived` as a bare exception with no
  `abortConnection`.
- Rectangles decode strictly in arrival order and each yield is satisfied
  in full. `ZRLEDecoder` and `TightDecoder` zlib streams depend on both.
- Bound every server-declared size before allocating: `requireFits`,
  `requirePayload`, `rectBuffer`.
- `self.pixel_format` is what the client last asked for. Nothing checks
  that the server honoured it.

**Client (`client.py`)**

- One `_refresh` and one `_resize` at a time. `refreshScreen` overwrites
  the slot; it does not queue.
- Command methods return the client, or a Deferred firing with it. The
  `factory.deferred` chain, the `api` proxy and `build_command_list` all
  depend on that.
- `screen` is always RGB and holds server pixels only. The cursor is
  composited in `_render`, never painted into `screen`.
- `Image.crop` pads out-of-range boxes silently, so every crop goes
  through `_requireOnScreen` first.
- `CursorMode` is compared by identity. A string must be converted before
  it reaches the factory.
- Dialect and scale mixins may override hooks but not the command methods:
  `build_command_list` binds `KEY_ACTIONS` and `BUTTON_ACTIONS` straight
  from `VNCDoToolClient`, bypassing `factory.protocol`.

**Front ends**

- `vncdo` and `build_tool` mutate the factory after `factory_connect` has
  been called. That is safe only because `reactor.run()` comes last.
- `EXIT_STATUS_FOR_ERROR` is ordered; the first matching class wins.
- Each MCP tool's `.vdo` line (`click_script`, `drag_script`,
  `key_script`) is written separately from the `Session` method that
  performs it. Change both or the emitted script stops reproducing the
  action. `tests/unit/test_mcp.py` pins the string, not the equivalence.
- `VNCLoggingServerFactory` stands in for a `VNCDoToolFactory` to the
  embedded `VNCLoggingClient`. Any new `self.factory.<attr>` read in
  `client.py` or `rfb.py` needs a matching class attribute there, or the
  observer fails with an `AttributeError` that the proxy logs and swallows.
- `HandshakeScrubber` is shared by capture and replay. A grammar change
  alters both the archive written and how a replay is paced.

## Defects

Input or state, then the wrong result.

**`loggingproxy.RFBServer`** (the viewer-side parser behind `vnclog`)

| Symbol | Input | Result |
|---|---|---|
| `_handle_qemuExtendedKeyEvent` | a QEMU extended key event with another message already buffered | deletes 12 bytes after a 2-byte header was already removed; the next message loses its first 2 bytes |
| `_handle_version` | `RFB 003.889\n`, or any minor other than 003/005/007/008 | `_handler` is never advanced; the stream is re-read 12 bytes at a time as version strings |
| `_handle_version` | a banner not starting `RFB 003.` and lacking a trailing newline | the guard is `not a and b`; the connection is not dropped |
| `_handle_security` | viewer selects ARD or any type other than VNC auth | auth bytes are read as ClientInit and client messages |
| `_handle_protocol` | SetEncodings or ClientFence whose tail arrives in a later read | `struct.error` or a truncated payload after the header is gone; the tail is parsed as message types |
| `_handle_protocol` | any message split across reads | `_handler` keeps the larger byte threshold; later shorter messages wait and get late `pause` values |
| `_handle_protocol` | a message type absent from `TYPE_LEN` | consumes nothing; raises on every later read and the buffer grows for the session |
| `handle_pointerEvent` | pointer moves with a button held | `click N` on every event; `buttons` is never read, so a drag records as repeated clicks |
| `VNCLoggingServerFactory.getRecorder` | `--file-per-client`, two overlapping viewers | the second overwrites `factory._out`; the first disconnect closes the second's file. Two connections in one second share a filename |
| `command.vnclog` | `--file-per-client` with a non-directory OUTPUT, or an unwritable OUTPUT | the port is bound and announced before `parser.error` or an uncaught `OSError` |

In every parser case the proxy keeps forwarding, because
`VNCLoggingServerProxy.dataReceived` catches the exception; what is lost
is the recorded script.

**Client and protocol**

| Symbol | Input | Result |
|---|---|---|
| `security.base.security_result` | SecurityResult other than 0, 1, 2 | logs and closes; calls neither `vncAuthFailed` nor `vncProtocolError`, so `factory.deferred` never fires for `api` and MCP callers. The CLI is rescued by `VNCDoCLIFactory.clientConnectionLost` |
| `RFBClient._finishSecurity` | any failed SecurityResult followed by more bytes | `_aborted` stays false and no `expect` is called; the bytes re-enter the spent handler |
| `RFBClient._handleSecurityTypes` | server offers VeNCrypt (19) and ARD (30) | picks 30 by `max()`; no stated preference order |
| `VNCDoToolClient.refreshScreen` | a second refresh while one is pending | the first refresh's Deferred never fires or fails |
| `VNCDoToolClient._expectFramebuffer` | `rexpect` in a scaled session with an unstamped reference | x, y are read as native pixels; `captureRegion` and `stableRegion` use the session factor |
| `VNCDoToolClient.connectionLost` | connection drops during `resizeScreen` | fails with `DesktopResizeError`; `docs/library.md` promises `ConnectionLostError` |
| `VMWareDialect.dataReceived` | the single-pixel update split across TCP reads, or 20 matching bytes mid-stream | missed, or a false match; calls `_handler()` without buffering the chunk |
| `rfb.__getattr__` | `rfb.FOO_KEY_Tab` | resolves, because it uses `partition("KEY_")`; the warning names `Keys.key`, which does not exist |

**Front ends**

| Symbol | Input | Result |
|---|---|---|
| `EXIT_STATUS_FOR_ERROR` | `ConnectionLostError` or `RegionError` reaching `VNCDoCLIFactory.error` | exit 30; `mcp.error_kind` reports the same exceptions as CONNECTION_LOST and USAGE |
| `command.vncdo` | a valid command line with a bad `--encodings`, `--jpeg-quality`, `--fuzz`, `--blur` or cursor mode | `build_tool` has already changed directory and read stdin, script, `typefile` and `pastefile` before the usage error |
| `ThreadedVNCClientProxy` | `client.keyPress("a")` and most other commands | returns the reactor-thread `VNCDoToolClient`, not the proxy |
| `api.connect` | no `timeout=` | passes `None`, so calls block without limit; the class default of 3600 is never used |

## Structure worth changing

Ordered by what each buys. Later items in a group depend on earlier ones.

**`vnclog` parser.** One change removes most of the defect table above.

1. One client-to-server framing function. `replay.client_message_length`
   and `loggingproxy.TYPE_LEN` are independent tables. Share one that
   returns a length, need-more or unknown; `_handle_protocol` then
   measures, slices a whole message and dispatches.
2. One handshake grammar. Drive `RFBServer` from a `HandshakeScrubber`
   (with `preserve_auth` when not capturing) and delete its own handshake
   states. `--password-required` goes with them.
3. Per-connection recorder. Move `_out` and `_capture_vdo` off the
   factory onto `VNCLoggingServerProxy`.
4. A supported observer entry point on `VNCDoToolClient`, replacing
   `startLogging`'s writes to `_handler`, `_handleExpected` and
   `_aborted`, and a small config object replacing the factory
   impersonation. Nothing in the package reads the observer's framebuffer
   outside `--capture-raw`; plain `vnclog` could skip it.

**Front ends.**

5. `vncdo`: parse, validate, configure, build, connect, in that order,
   as three functions. Today factory setup is split between `build_tool`
   and `vncdo` with no rule.
6. `build_command_list`: a registry of per-command parsers returning
   `(method_name, args)` steps, with one loop doing reporting, delay and
   labels. That yields a parse stage with no factory in it.
7. MCP: build the `.vdo` word list once and execute it through that parse
   stage against the `api` proxy, instead of a `Session` method and a
   `*_script` function per tool.
8. Move `parse_server`, `format_address` and `connect_failure_message`
   into an address module, and `ExitStatus` with one
   `exit_status_for(exc, default)` beside the exception types. `api.py`
   and `mcp.py` then stop importing `command.py`, which is the one upward
   import in the package.
9. One transport dispatch. `client.factory_connect` and
   `loggingproxy._connectOutbound` each switch on address family and have
   drifted (`HostnameEndpoint` against `connectTCP`).

**Client.**

10. A `Framebuffer` class owning `screen`, the cursor overlay, paint,
    copy, grow and render. Growth is written twice, in `updateRectangle`
    and `updateDesktopSize`, and only the second updates `width`,
    `height` and the refresh mask.
11. One polling helper for `expect` and `stable`, each a predicate over a
    rendered frame, carrying its own reference image and cancellation.
    `refreshScreen` should coalesce or refuse rather than overwrite.
12. Scaling as a factor on `VNCDoToolClient` defaulting to 1, applied at
    the command boundary. `_mixInto` is then for wire dialects only and
    the mid-parse class swap in the `scale-down` command goes.

**Protocol.** `rfb.py` is vendored; weigh each against that.

13. Security failure by raising. `security_result` raises for both
    rejected credentials and an unknown result; `handle` needs no bool
    and `_finishSecurity` cannot leave the parser armed.
14. A named surface for security handlers, as decoders have
    (`requireFits`, `rectBuffer`). They currently read and write
    `client._version`, `_challenge`, `_packet` and
    `_tls_handshake_pending`, typed `Any`.
15. Every decoder on its base's hook: `RawDecoder` as a
    `WholeRectDecoder`, and `ControlDecoder.decodeForControl` as a
    generator so `ExtendedDesktopSizeDecoder` fits.
16. An explicit `security.PREFERENCE`, mirroring `vencrypt.PREFERENCE`.
    A behaviour change if the order differs from `max()`.

**Efficiency.** Measure with `make bench` before and after.

17. `bytes(memoryview(buf)[:n])` in `_pump`, `_handleExpected` and
    `RectBuffer.tobytes`. Each currently copies twice.
18. `imagematch.worst_delta`: the YIQ transform is linear, so transform
    the signed per-channel difference once rather than both images. The
    difference must be signed; `ImageChops.difference` is absolute and
    breaks I and Q. Skip `convert("RGB")` on an image already RGB.
19. `_expectCompare` and `_StableWatch._update` compare the whole watched
    area on every refresh. `commitUpdate` already has the rectangle list;
    skip when none intersects the box.
20. `ZRLEDecoder.decodePixels`: split per subencoding, and widen CPIXELs
    once per tile rather than once per run. `lru_cache` on
    `pixelformat.tpixel_bytes`, as `cpixel_bytes` has.
21. Capture: `Tap.feed` copies every chunk after the handshake grammar
    has finished; `CaptureWriter.write_archive` doubles both streams.

**Unused.** Each is public or vendored, so removal is a decision.

- `RFBClient._UNMIGRATED_ENCODINGS` lists ZRLE, which has a decoder;
  `SUPPORTED_ENCODINGS` has no reader.
- `RFBClient.fillRectangle` has no caller; only the override warning
  refers to it.
- `PixelFormat.VALIDATE` is never true, so `__post_init__` never checks.
- `KasmVNCClient`, `VMWareClient`, `KasmVNCFactory`, `VMWareFactory` are
  used only by tests; `DIALECTS` and `apply_dialect` do the work.
- The `__main__` blocks in `rfb.py` and `api.py`.
- `PIL = _RuntimeImportError()` in `client.py`.
- `parse_server` writes `5900` twice beside `DISPLAY_BASE_PORT`.

## Documents that disagree with the code

- `DEVELOP.md` "Preparing a Release" names a `make version-*` target the
  Makefile lacks. `CLAUDE.md` has the real flow.
- `docs/library.md` does not say `api.connect` has no default timeout, and
  promises `ConnectionLostError` for a resize in flight.
- `specs/decoder-architecture.md` describes the pre-migration `rfb.py`
  ("only Raw works today", a `cpixel()` in `rfb.py`, phases) and omits
  `messages/`, `security/` and `PointerPosDecoder`.
- `specs/security-handler-architecture.md` presents the removed callback
  chain (`_handleVNCAuth`, `_handleDHAuth`) as current and VeNCrypt as out
  of scope.
- `specs/expect-matching.md` and `specs/screen-stability.md` name
  `_expectMatch`, `_quantizedMatch`, `maxrms` and `scene-lossy.vdo`, none
  of which exist.
- `specs/pixel-format.md` carries phase notes for ZRLE and Tight, both
  built; it says `setImageMode` goes, and it remains.
- `specs/docs-structure.md` says "not built" and marks existing pages
  "(new)".
- `specs/testing-framework.md` names `tests/servers/draw-content.sh`;
  `specs/server-compatibility-plan.md` names `tests/servers/versions.md`
  and describes CI coverage as LibVNCServer only.
- `docs/api.md` generates reference for six modules and omits `decoders`,
  `security`, `messages`, `capture`, `replay` and `mcp`.
