# Design notes

What a full read of the package turned up that the code does not say on
its face, by module: the rules each part relies on, defects traced but not
yet fixed, and structure worth changing. `specs/architecture.md` is the
map; read it first, then the section here for the module you are touching.

Every entry describes the code as it stands. Fixing one means deleting it
here in the same commit. Each defect was traced through the code by a
second reader told to refute it; none has a regression test yet, so write
the failing test before the fix. Defect rows give the input or state, then
the wrong result. Within a "Structure" list, later items depend on earlier
ones.

## Parser: `rfb.py`, `decoders/`, `security/`, `messages/`

`rfb.py` is vendored; weigh each structural change against that.

**Rules**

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

**Defects**

| Symbol | Input | Result |
|---|---|---|
| `security.base.security_result` | SecurityResult other than 0, 1, 2 | logs and closes; calls neither `vncAuthFailed` nor `vncProtocolError`, so `factory.deferred` never fires for `api` and MCP callers. The CLI is rescued by `VNCDoCLIFactory.clientConnectionLost` |
| `security.base.security_result` | a failure reason longer than `requirePayload` allows | raises `DecodeError`, which is not in `_SECURITY_ERRORS`; it escapes `_pump` with no `abortConnection` |
| `RFBClient._finishSecurity` | any failed SecurityResult followed by more bytes | `_aborted` stays false and no `expect` is called; the bytes re-enter the spent handler |
| `RFBClient._handleSecurityTypes` | server offers VeNCrypt (19) and ARD (30) | picks 30 by `max()`; no stated preference order |
| `rfb.__getattr__` | `rfb.FOO_KEY_Tab` | resolves, because it uses `partition("KEY_")`; the warning names `Keys.key`, which does not exist |

**Structure worth changing**

1. Security failure by raising. `security_result` raises for both
   rejected credentials and an unknown result; `handle` needs no bool
   and `_finishSecurity` cannot leave the parser armed.
2. A named surface for security handlers, as decoders have
   (`requireFits`, `rectBuffer`). They currently read and write
   `client._version`, `_challenge`, `_packet` and
   `_tls_handshake_pending`, typed `Any`.
3. Every decoder on its base's hook: `RawDecoder` as a
   `WholeRectDecoder`, and `ControlDecoder.decodeForControl` as a
   generator so `ExtendedDesktopSizeDecoder` fits.
4. An explicit `security.PREFERENCE`, mirroring `vencrypt.PREFERENCE`.
   A behaviour change if the order differs from `max()`.

## Client: `client.py`

**Rules**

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
- A dialect mixin may override hooks, not command methods: `vncdo`
  applies dialects after `build_command_list` has read
  `factory.protocol`. `specs/architecture.md` (Variants) has the timing.

**Defects**

| Symbol | Input | Result |
|---|---|---|
| `VNCDoToolClient.refreshScreen` | a second refresh while one is pending | the first refresh's Deferred never fires or fails |
| `VNCDoToolClient._expectFramebuffer` | `rexpect` in a scaled session with an unstamped reference | x, y are read as native pixels; `captureRegion` and `stableRegion` use the session factor |
| `VNCDoToolClient.connectionLost` | connection drops during `resizeScreen` | fails with `DesktopResizeError`; `docs/library.md` promises `ConnectionLostError` |
| `VMWareDialect.dataReceived` | the single-pixel update split across TCP reads, or 20 matching bytes mid-stream | missed, or a false match; calls `_handler()` without buffering the chunk |

**Structure worth changing**

1. A `Framebuffer` class owning `screen`, the cursor overlay, paint,
   copy, grow and render. Growth is written twice, in `updateRectangle`
   and `updateDesktopSize`, and only the second updates `width`,
   `height` and the refresh mask.
2. One polling helper for `expect` and `stable`, each a predicate over a
   rendered frame, carrying its own reference image and cancellation.
   `refreshScreen` should coalesce or refuse rather than overwrite.
3. Scaling as a factor on `VNCDoToolClient` defaulting to 1, applied at
   the command boundary. `_mixInto` is then for wire dialects only and
   the mid-parse class swap in the `scale-down` command goes.

## Front ends: `command.py` (`vncdo`), `api.py`, `mcp.py`

**Rules**

- `vncdo` and `build_tool` mutate the factory after `factory_connect` has
  been called. That is safe only because `reactor.run()` comes last.
- `EXIT_STATUS_FOR_ERROR` is ordered; the first matching class wins.
- Each MCP tool's `.vdo` line (`click_script`, `drag_script`,
  `key_script`) is written separately from the `Session` method that
  performs it. Change both or the emitted script stops reproducing the
  action. `tests/unit/test_mcp.py` pins the string, not the equivalence.

**Defects**

| Symbol | Input | Result |
|---|---|---|
| `EXIT_STATUS_FOR_ERROR` | `ConnectionLostError` or `RegionError` reaching `VNCDoCLIFactory.error` | exit 30; `mcp.error_kind` reports the same exceptions as CONNECTION_LOST and USAGE |
| `command.vncdo` | a valid command line with a bad `--encodings`, `--jpeg-quality`, `--fuzz`, `--blur` or cursor mode | `build_tool` has already changed directory and read stdin, script, `typefile` and `pastefile` before the usage error |
| `ThreadedVNCClientProxy` | `client.keyPress("a")` and most other commands | returns the reactor-thread `VNCDoToolClient`, not the proxy |
| `api.connect` | no `timeout=` | passes `None`, so calls block without limit; the class default of 3600 is never used |

**Structure worth changing**

1. `vncdo`: parse, validate, configure, build, connect, in that order,
   as three functions. Today factory setup is split between `build_tool`
   and `vncdo` with no rule.
2. `build_command_list`: a registry of per-command parsers returning
   `(method_name, args)` steps, with one loop doing reporting, delay and
   labels. That yields a parse stage with no factory in it.
3. MCP: build the `.vdo` word list once and execute it through that parse
   stage against the `api` proxy, instead of a `Session` method and a
   `*_script` function per tool.
4. Move `parse_server`, `format_address` and `connect_failure_message`
   into an address module, and `ExitStatus` with one
   `exit_status_for(exc, default)` beside the exception types. `api.py`
   and `mcp.py` then stop importing `command.py`, which is the one upward
   import in the package.
5. One transport dispatch. `client.factory_connect` and
   `loggingproxy._connectOutbound` each switch on address family and have
   drifted (`HostnameEndpoint` against `connectTCP`).

## Recording: `loggingproxy.py` (`vnclog`), `capture.py`, `replay.py`

**Rules**

- `VNCLoggingServerFactory` stands in for a `VNCDoToolFactory` to the
  embedded `VNCLoggingClient`. Any new `self.factory.<attr>` read in
  `client.py` or `rfb.py` needs a matching class attribute there, or the
  observer fails with an `AttributeError` that the proxy logs and swallows.
- `HandshakeScrubber` is shared by capture and replay. A grammar change
  alters both the archive written and how a replay is paced.

**Defects**

In every `RFBServer` case below the proxy keeps forwarding, because
`VNCLoggingServerProxy.dataReceived` catches the exception; what is lost
is the recorded script.

| Symbol | Input | Result |
|---|---|---|
| `RFBServer._handle_qemuExtendedKeyEvent` | a QEMU extended key event with another message already buffered | deletes 12 bytes after a 2-byte header was already removed; the next message loses its first 2 bytes |
| `RFBServer._handle_version` | `RFB 003.889\n`, or any minor other than 003/005/007/008 | `_handler` is never advanced; the stream is re-read 12 bytes at a time as version strings |
| `RFBServer._handle_version` | a banner not starting `RFB 003.` and lacking a trailing newline | the guard is `not a and b`; the connection is not dropped |
| `RFBServer._handle_security` | viewer selects ARD or any type other than VNC auth | auth bytes are read as ClientInit and client messages |
| `RFBServer._handle_protocol` | SetEncodings or ClientFence whose tail arrives in a later read | `struct.error` or a truncated payload after the header is gone; the tail is parsed as message types |
| `RFBServer._handle_protocol` | any message split across reads | `_handler` keeps the larger byte threshold; later shorter messages wait and get late `pause` values |
| `RFBServer._handle_protocol` | a message type absent from `TYPE_LEN` | consumes nothing; raises on every later read and the buffer grows for the session |
| `VNCLoggingServerProxy.handle_pointerEvent` | pointer moves with a button held | `click N` on every event; `buttons` is never read, so a drag records as repeated clicks |
| `VNCLoggingServerFactory.getRecorder` | `--file-per-client`, two overlapping viewers | the second overwrites `factory._out`; the first disconnect closes the second's file. Two connections in one second share a filename |
| `command.vnclog` | `--file-per-client` with a non-directory OUTPUT, or an unwritable OUTPUT | the port is bound and announced before `parser.error` or an uncaught `OSError` |

**Structure worth changing.** The first item removes most of the defect
table above.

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

## Unused

Each is public or vendored, so removal is a decision.

- `RFBClient._UNMIGRATED_ENCODINGS` lists ZRLE, which has a decoder;
  `SUPPORTED_ENCODINGS` has no reader.
- `RFBClient.fillRectangle` has no caller; only the override warning
  refers to it.
- `PixelFormat.VALIDATE` is never true, so `__post_init__` never checks.
- `KasmVNCClient`, `VMWareClient`, `KasmVNCFactory`, `VMWareFactory` are
  used only by tests; `DIALECTS` and `apply_dialect` do the work.
- The `__main__` blocks in `rfb.py` and `api.py`.
- `PIL = _RuntimeImportError()` in `client.py`, and the whole Pillow
  fallback: `decoders/tight.py` imports Pillow unconditionally and it is
  a required dependency.
- `parse_server` writes `5900` twice beside `DISPLAY_BASE_PORT`.
