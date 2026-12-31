## 2.1.0 (2026-12-31)
- [BREAKING] `vncdo -i`/`--incremental-refreshes` is removed and exits 2; see Upgrading (@sibson, #201)
- Fix macOS Screen Sharing silently dropping the first seconds of input: against an RFB 003.889 server `vncdo` now asks for the screen at connect and waits `--quirk-apple-input-wait` seconds (3 by default; 0 skips it) before running any command (@sibson, #593)
- `--secret NAME=SOURCE` (a `VNCDOTOOL_SECRET_` variable, a file, the OS keychain through the new `vncdotool[keyring]` extra, or a command's output) and `VNCDOTOOL_SECRET_NAME` declare secrets that `vncdo-mcp` types with `type_secret` and a `.vdo` script with `typesecret NAME`, so a password stays out of the model's context, the `vdo` line, the script and the debug log (@sibson, #615)
- [WARNING] `VNCDoToolClient.mouseDrag`'s `step` is now the number of steps, default 10, rather than pixels per step; see Upgrading (@sibson, #616)
- A `vncdo`, `vnclog` or `vncdo-mcp` `-s` address whose port or display is not a number is a usage error, exit 2, naming the address, instead of a traceback or, in `vncdo-mcp`, an error from every tool call. The message hides any login or query string in the address (@qixuancao, #640)
- `--warp` of 0 or less is a usage error, exit 2, instead of a traceback or a failed `pause` (@qixuancao, #641)
- `vnclog --viewer` takes viewer arguments, split as a shell would, and a viewer that cannot be started is a usage error, exit 2, instead of a traceback (@sibson, #642)
- Fix `vnclog -s` with a Unix socket path, which was accepted at start but dialled over TCP and failed when the first viewer connected (@sibson, #643)
- [WARNING] `vnclog` listens on `127.0.0.1` by default instead of every interface; `--bind 0.0.0.0` accepts viewers on other machines as before (@sibson, #644)
- Fix the replay command `docs/mcp.md` gives for a test an agent leaves behind: `vncdo -C DIR test.vdo`, since `vncdo DIR/test.vdo` looks for its `expect` references outside DIR (@sibson, #646)
- `docs/mcp.md` warns that a `type` tool's `vdo` line carries the typed text, so a password typed over MCP must be left out of a saved `.vdo` script (@sibson, #647)
- Point three docstrings at the files they name: `vncdotool/capture.py` now says `docs/capture.md`, and `vncdotool/replay.py` and the `vncdo-replay` entry point in `vncdotool/command.py` say `docs/vncdo-replay.md` (@Beehtrix, #648)
- [WARNING] A `click`, `dclick`, `mousedown`, `mouseup`, `scroll` or `drag` with no position on a new connection starts where the server says its pointer is, instead of (0, 0), on servers that report it; TigerVNC and KasmVNC do not. Called on `VNCDoToolClient` directly, every key, mouse and `paste` method now returns a Deferred instead of the client; see Upgrading (@ashishdhillon, @sibson, #649)
- Require `cryptography` 51.0.1 or later, up from 43, so an upgrade no longer leaves an older release with known security advisories in place (@sibson, #654)
- `vncdo`, `vncdo-mcp`, `vnclog` and `api.connect` accept a `vnc://[USER][:PASSWORD]@HOST[:PORT]` address, which connected to a host named "vnc" or failed with a traceback (@sibson, #709)
- `docs/library.md` shows how to keep a capture in memory: `captureScreen` into an `io.BytesIO` with `format="PNG"`, or a copy of `client.screen` as a PIL `Image` after `refreshScreen()` (@jeeth-kataria, #714)
- Fix `--dialect kasmvnc` ending the session with exit status 20 when another client, a browser included, joins or leaves the same KasmVNC desktop. Without the dialect it still does. With `-v`, vncdo logs who joined or left. KasmVNC is now listed as supported with the dialect (@sibson, #757)
- With `vncdo -C DIR`, an `expect` or `rexpect` that times out saves the last screen it compared as `DIR/NAME-actual.png`, ready to compare with the reference, and `--json` lists it in `captures` (@sibson, #769)
- `vncdo --video FILE.webm` records the screen for the whole run, and `vncdo-mcp -C DIR` gives the agent a `video` tool that starts and stops a recording in DIR (@sibson, #770)
- `vncdo-mcp --session-log FILE` appends each tool call to FILE as a line of JSON: when it came, its arguments, and its result or error. Text sent with `type` is in it in plain; a secret appears only by name (@sibson, #771)
- `vncdo --help` lists the exit statuses and says that the pointer position does not survive from one invocation to the next; the docs site serves an `llms.txt` index for language models (@sibson)
- [BREAKING] The client `api.connect()` returns has only the commands and attributes it declares; `api.blocking` declares a command of your own. `client.name`, `client.width` and `client.height` now work; see Upgrading (@sibson, #711)
- Fix `api.connect()` prompting on stdin for a username and password when an Apple Remote Desktop server (macOS Screen Sharing) asks for them and none were given; it now fails with `AuthenticationError`, as it already did for a missing VNC password (@sibson)
- A call on an `api.connect()` client after `disconnect()` raises `ConnectionLostError` instead of `AttributeError` (@sibson)
- `vnclog` and `vncdo-replay --server` exit 2 with a message, not a traceback, when they cannot listen on the address or port (@sibson, #665)
- Changelog entries go in one file per change under `changes.d/`, which the release PR folds into `CHANGELOG.md`, so pull requests no longer conflict on it (@sibson)
- `KEYMAP` can still be imported from `vncdotool.client`, though key names now live in `vncdotool.keys`. Adding an entry to it no longer changes which names `keyPress` accepts (@sibson)
- `vncdotool.command.TimeoutError` is replaced by the builtin `TimeoutError`, which is not a `RuntimeError` (@sibson)
- A failed connection names the address it dialled, once; `-s HOST:5933`, a display number that looks like a port, adds "Did you mean port 5933? If so use HOST::5933." in `vncdo`, `--json` and `vncdo-mcp` alike (@sibson)
- Type `api.connect` so mypy accepts `username=`, `cursor=` and `timeout=` passed by keyword without the arguments before them (@sibson, #433)
- Fix `api.connect` clients hanging when the server drops the connection: `disconnect()` afterwards returns at once, and a server that closes during the handshake fails the first command with `ConnectionLostError`. `vncdo` now exits 11, not 30, when the connection drops during a capture, expect, stable or resize, and no longer counts the macOS input wait against `--timeout`. A resize in flight when the connection drops fails with `ConnectionLostError`, not `DesktopResizeError`. `vncdo-mcp` closes a connection whose handshake outlasts `--timeout` (@sibson)
- [WARNING] A factory now decides how missing credentials are obtained, through `VNCDoToolFactory.requireCredentials(*, username)`, so `RFBClient.ardRequestCredentials()` is renamed `requestCredentials(*, username)` and `vncdotool.command.VNCDoCLIClient` is gone; see Upgrading (@sibson)
- [WARNING] `vncdo` exits 2 when `--cursor` is given with `--localcursor` or `--nocursor`, even if the two agree, and `vncdotool.command.resolve_cursor_mode` is gone; see Upgrading (@sibson)
- Add `--downscale WxH|off` to `vncdo` and `vncdo-mcp`, which runs a session on a copy of the screen shrunk to fit inside a size, for a model's screenshot budget: captures are shrunk, coordinates and the pointer are in the shrunk image's pixels, and `expect` compares at the scale factor its PNG, JPEG or GIF reference was captured at. `VNCDOTOOL_DOWNSCALE` sets it for every call, a `downscale` line sets it from inside a script, and a library caller sets `downscale` on the factory. `-C`/`--workdir` sets the directory relative paths are read and written in (@sibson)
- Replace `VNCDoCLIFactory.status_for` with `vncdotool.command.exit_status_for`, which takes the exception (@sibson)
- `expectScreen` and `expectRegion` close the reference image file, including when the reference is refused for its scale factor, instead of leaking the handle until garbage collection (@sibson)
- `vncdo` and `vnclog` start about 70ms sooner: importing the client no longer loads every PIL image plugin up front (@sibson)
- Add `vncdo --json`: when the run ends, one JSON object on stdout with the exit status, the desktop's name and size, the pointer, every capture written with its size, and on failure the error's kind, message and the command that failed (@sibson)
- The deprecation warning for `rfb.KEY_Return` and the other `rfb.KEY_*` names now gives a replacement that exists, `vncdotool.keys.Key.Return` (@sibson)
- `key KEY [N]` presses a key N times, and the MCP `key` tool takes `count`; `drag` (and `VNCDoToolClient.mouseDrag`) moves in ten steps 0.02 s apart, so a drag of any length takes 0.2 s instead of 0.2 s per pixel, and the MCP `drag` tool's `vdo` line is `mousedown 1 X1 Y1 drag X2 Y2 mouseup 1` (@sibson)
- Fix an `api.connect` client stalling for good after one call outlasted `client.timeout`: the call is now cancelled in the reactor and raises `api.ProxyTimeoutError`, a `TimeoutError`, so the next call runs. After the connection drops, a capture, expect, refresh, stable watch, resize, key, pointer or paste command now fails at once with `ConnectionLostError` instead of never answering or silently sending nothing (@sibson)
- `key`, `keydown` and `keyup` accept `cmd` and `command` for a Mac's Command key and `option` for its Option key, as in `cmd-c` and `option-left` (@sibson)
- [BREAKING] Against macOS Screen Sharing, `meta-x` (also spelled `option-x`) reaches the Mac as Option-x instead of typing a plain `x`, and the few such combinations it cannot receive, such as `meta-e`, exit 30 instead of typing the bare key; see Upgrading (@sibson)
- In Claude Code, the `vncdo-mcp` tools load at session start, adding about 1,900 tokens to its context, unless the server's entry sets `"alwaysLoad": false` (@sibson)
- `vncdo-mcp --help` describes `--username`, `--tls-ca-cert` and `--tls-insecure-skip-verify`, which it listed without a word, and words the options it shares with `vncdo` and `vnclog` the same way (@sibson)
- `vncdo -C DIR` (`--workdir`) runs from an existing DIR, so a script and its `expect` references are read there and name each other bare: `vncdo -C outputs test.vdo`. `vncdo-mcp -C DIR` is where `screenshot(save=...)` writes, and the `expect` line it returns names the reference relative to DIR (@sibson)
- Add `vncdo-mcp`, an MCP server that lets an AI agent see and drive one machine over a VNC session that stays open, in the `vncdotool[mcp]` extra: `uvx --from 'vncdotool[mcp]' vncdo-mcp -s HOST` (@sibson, #589, #651)
- `vncdo-mcp` tools that act return `vdo`, the step as a line of a `.vdo` script, and `screenshot(save="ref.png")` writes an `expect` reference image under the directory given with `-C`/`--workdir`, so an agent working over MCP can leave a test that replays in CI (@sibson, #614)
- `typefile`, `pastefile` or a script naming a file vncdo cannot read exits 2 with a one-line message, and prints the `--json` object, instead of a traceback and exit 1 (@sibson)
- `python -m vncdotool.rfb` and `python -m vncdotool.api` no longer run a demo; use `vncdo` to try a server from the command line (@sibson)
- An option given after the commands, such as `vncdo -s HOST capture x.png --json`, now fails with `unknown cmd "--json": options go before the commands` instead of a bare `unknown cmd` (@sibson)
- Remove `PixelFormat.VALIDATE`, an undocumented switch, off by default, that checked a pixel format's fields with assertions (@sibson)
- Refuse a pointer position outside 0-65535 or a mouse button outside 1-8 with a `ValueError` before changing the client's pointer state, so one bad call in a long-lived `api.connect()` session no longer leaves a held button or an unsendable position behind (@sibson)
- Add a position to `click`, `mousedown` and `mouseup` (`click 1 640 400` moves there first), and the `dclick BUTTON [X Y]`, `scroll up|down|left|right [N] [X Y]` and `pointer` commands; `VNCDoToolClient.mouseScroll(direction, amount)` turns the wheel from Python (@sibson)
- Fix about 2 in 100 connections to macOS Screen Sharing hanging after the login until `--timeout`; vncdo now wakes the server after 2 seconds (@sibson)
- Set `server_timeout` on `VNCDoToolFactory` to limit the handshake and every later wait on the server from Python. `expectScreen`, `expectRegion`, `captureScreen`, `captureRegion`, `stableScreen`, `stableRegion` and `resizeScreen` also take `timeout=` for one call. A wait that runs out fails with `TimeoutError` and is abandoned (a timed-out `resizeScreen` also closes the connection); through `api.connect()` a wait that never finished kept running after `client.timeout` gave up and stalled every later call. `expectScreen`/`expectRegion` now always return a Deferred, also when the screen already matches (@sibson)
- [WARNING] The package ships its type annotations, so mypy, pyright and editors now check calls to vncdotool, and may report mistakes in your code that they could not see before, including any use of the deprecated `rfb.KEY_*` names. pyright and `mypy --strict` also want each name imported from the module that defines it: `KEYMAP` from `vncdotool.keys`, `PixelFormat` from `vncdotool.pixelformat`, and `Encoding`, `AuthTypes` and `MsgS2C` from `vncdotool.const`. The old imports still run (@sibson)
- [WARNING] `stable`, `rstable`, `stableScreen`, `stableRegion` and the `vncdo-mcp` tools no longer time out because a text cursor is blinking, which made most actions in a Mac text field slow; a spinner still keeps them waiting. In 16-bit colour any change now restarts the wait, unless you set a fuzz; see Upgrading (@sibson)
- Document that TigerVNC and KasmVNC draw the pointer into captures until the connection sends a pointer action, and to start a reference capture or a script with a `move` (@sibson)
- `vncdo` reports an unquoted `type Grace Hopper` as `unknown cmd "Hopper"` together with the quoted form, `type "Grace Hopper"` (@sibson)
- [WARNING] Pixels the server never sent are dark green (`#008700`) in a capture instead of black, so a reference image saved with such a gap no longer matches; see Upgrading. A server that announces its desktop size before any pixels no longer leaves a blank screen that `expect` and `stable` accept, or that sends a click with no position to 0,0 (@sibson)
- A `factory.pixel_format` the client cannot decode fails with `ProtocolError` alone, without an `AlreadyCalledError` traceback after it (@sibson)
- Add an Upgrading page to the docs: what to change in a script, `.vdo` file or Python caller for each breaking change since 1.4.0 (@sibson)
- A VeNCrypt server offering only subtypes that take a password, or a username and password, now gets a prompt on the terminal (or exit 3 without one) when none were given (`api.connect()` raises `AuthenticationError`), instead of failing with "no usable VeNCrypt subtype". `vncdo` no longer reads a username from a script piped into `vncdo -`; it exits 3 asking for `-u` instead (@sibson)
- [WARNING] `vnclog --capture-raw` strips the credentials when the server or the viewer sends part of the login before the other side has asked for it. It used to lose its place, and could write the VNC authentication response or the macOS credentials to the archive, or end the session. Check an archive from such a server before sharing it (@sibson)
- [WARNING] `vnclog` follows the login from both sides of the session. A macOS login (security type 30) no longer puts bytes of the encrypted credentials in the script as keys, and an RFB 3.3 viewer can use a password without `--password-required`, which is now accepted and ignored. A login with a security type `vnclog` cannot follow records nothing and logs a warning, where it used to read the login as input. Python code that uses `loggingproxy.RFBServer` without `VNCLoggingClientProxy` must pass it the server's bytes with `serverDataReceived`; `VNCLoggingServerFactory.password_required` is gone, and setting it does nothing (@sibson)
- Fix `vnclog` leaving input out of its recording: everything after a client resized the desktop, as `vncdo resize` does, turned on continuous updates or sent an extended clipboard message, and a key that followed an encoding list split across two reads, a QEMU extended key event or a QEMU audio message (@sibson)
- `loggingproxy.VNCLoggingServerFactory` holds only the proxy's own settings. The attributes it copied from `VNCDoToolFactory` (`cursor`, `pseudodesktop`, `qemu_extended_key`, `last_rect`, `fence`, `force_caps`, `shared`, `password`) are gone, and so are its `clientConnectionMade` and `clientConnectionFailed`: the client that decodes the session has a `VNCDoToolFactory` of its own and logs its own failure. When `vnclog` stops decoding, the error it logs gives the reason alone, without the Twisted `Failure` text around it (@sibson)
- Fix `vncdo-replay --server` sending its capture before the client asked for the screen, when the client first sent a fence, a resize, a request for continuous updates or a QEMU audio message (@sibson)
- Fix `vnclog` leaving a key out of its recording when the client sent it as a Unicode keysym, as vncdo does for any character above U+00FF (@sibson)
- Fix `ws://` and `wss://` addresses with an IPv6 host, such as `ws://[::1]:5900/`, failing with a traceback (@sibson)
- A login in a `ws://USER:PASSWORD@HOST` or `wss://` address is sent to the web server or proxy as HTTP Basic authentication; it was silently dropped. `vnclog --capture-raw` no longer records that login, or the address's query string, in the archive (@sibson)
- `key`, `keydown` and `keyup` accept X keysym names in any case (`Return`, `BackSpace`, `Page_Down`, `Control_L`) and `+` as well as `-` between keys (`ctrl+s`, `ctrl--`); an unknown name exits 2 before connecting, and is a `USAGE` error from `vncdo-mcp`, instead of failing with `ord() expected a character` (@sibson)

## 2.0.0 (2026-12-10)
- [BREAKING] Python 3.10 is no longer supported; vncdotool needs 3.11 or later. 3.10 reached end of life in October 2026, and the Pillow and autobahn releases that fix their open security advisories no longer support it (@sibson)
- Python 3.14 is supported and tested (@sibson)
- The source tarball carries the package, `tests/`, `docs/` with `mkdocs.yml`, and the top-level README, CHANGELOG, DEVELOP and LICENSE; it no longer picks up `specs/`, `debian/` or the repository's contributor tooling (@sibson)
- [BREAKING] `vncdo --timeout` now bounds each wait on the server instead of the whole run, and defaults to 60 seconds instead of none: connecting, and each `expect`, `rexpect`, `capture`, `rcapture` and `resize`, exits 40 naming the step once it waits that long, and `stable`/`rstable` get that long beyond their window. A run of waits that each finish in time no longer fails on their total, and a single wait over a minute needs `-t SECONDS` or `VNCDOTOOL_TIMEOUT`; `-t 0` waits forever (@sibson, #565)
- Fix `vncdo` hanging on a password prompt, or reading a line of its script as the password, when there is no terminal: with no credentials given it now exits 3 naming `-p`/`--password` and `VNCDOTOOL_PASSWORD`, for VNC Authentication and Apple Remote Desktop alike. `VNCDOTOOL_PASSWORD`, `VNCDOTOOL_USERNAME` and `VNCDOTOOL_SERVER` supply defaults for `-p`, `-u` and `-s`; based on @aplatogg's #572 (@sibson, @aplatogg, #566)
- Fix `vncdo type` sending a newline or tab as keysym 0x0a or 0x09 rather than the X keysyms for Return and Tab; it now presses Enter and Tab, and skips a carriage return, as `typefile` already did (@sibson, #567)
- Fix `type`, `typefile` and `key` sending a character above U+00FF as the keysym that shares its number, which X servers type as nothing or as some other character; it now goes out as the X11 Unicode keysym (`0x01000000` + code point), which TigerVNC, KasmVNC and x11vnc all type correctly. Latin-1 is unchanged. wayvnc and QEMU still drop anything outside their keyboard layout (@sibson, #567)
- Fix `vncdo` spinning at 100% CPU, past any `--timeout`, when an RFB 3.8 server refuses authentication with an empty reason string; it now exits 3 (@sibson, #262)
- [WARNING] A `vncdo` command missing an argument, or given a non-number where it takes one (`click`, `move 10`, `move a b`), exits 2 with a usage message instead of a traceback and exit 1 (@Qrytics, #530)
- The unit suite runs from a source tarball with vncdotool installed anywhere: it no longer needs the console scripts beside the interpreter or a git checkout, so a distribution build such as pybuild can run it (@sibson, #556)
- Fix a threaded API call returning the result of an earlier call that had timed out, before its own command finished; every later call then stayed one result behind (@NikitaMGrimm, #553)
- Fix an `api.connect()` client breaking for good after one call returned something other than the client or raised: after `renderScreen()`, the next call ran against the returned `Image`, and after a failed call, such as a `renderRegion` off the screen, every later call raised that same error again (@sibson)
- Fix `capture`, `expect` and `stable` hanging forever instead of failing when the connection drops mid-call; they now raise `ConnectionLostError` (@sibson)
- `vnclog -s ws://...`/`wss://...` now works, including `--capture-raw`, for recording a session against a server only reachable over a WebSocket -- Proxmox's console among them. `vnclog` previously refused any `ws://` address outright (@sibson, #138)
- `docs/library.md` no longer says an application hangs at exit without `api.shutdown()` -- true only before 1.4.0 -- and its VM example calls `api.connect` and `api.shutdown()` instead of a nonexistent `client.connect` (@sibson, #255, #273)
- Document `client.name`, the server's desktop name from the handshake, in `docs/library.md` -- it was already a plain attribute, just never written down (@sibson, #210)
- Fix `key slash` sending the BackSlash keysym instead of ForwardSlash (@sibson, #535)
- Add `vncdo --dialect NAME` (`kasmvnc`, `vmware`) for servers that deviate from RFB; `--dialect kasmvnc` keeps the session alive through a pointer event (@sibson)
- KasmVNC is now listed as Broken: without `--dialect kasmvnc`, `move`, `click` and `drag` end the session against it (@sibson)
- [WARNING] Captures omit the mouse pointer by default -- x11vnc, libvncserver and the Windows servers used to paint it in. `vncdo --cursor {none,server,local}` chooses (`server` restores the old behaviour); `api.connect(cursor=)` is the only way a library caller could set this at all, since `ThreadedVNCClientProxy` has no `__setattr__`. `--localcursor`/`--nocursor` still work, as aliases for `local`/`none`. See `specs/cursor.md` (@sibson, #206)
- Fix `--cursor local` leaving a trail of stale pointers. The shape was pasted into the framebuffer itself, so an incremental `capture`, an `expect` or a `stable` could see one arrow per position the pointer had been, and every comparison ran against a framebuffer with client-drawn pixels in it. The framebuffer now holds the server's pixels alone and the pointer is composited onto a copy when a capture or a comparison is taken. `VNCDoToolClient.renderScreen()` and `renderRegion(x, y, w, h)` hand a library caller that same image as a PIL `Image`, without the PNG round-trip `captureScreen` needs; `VNCDoToolClient.drawCursor()` is gone (@sibson, #522)
- A server reporting that the pointer moved -- a person at the physical keyboard, another client sharing the session, or the desktop warping it -- now moves where the next `click` goes, not just where `--cursor local` draws the arrow. `client.x`/`client.y` is the pointer's position and the only answer to where it is; a script that wants a click elsewhere moves there first (@sibson, #522)
- Fix `--cursor local` drawing the arrow -- and, since #522, the next `click` landing -- at the position the pointer held before the `move` that had just been issued. x11vnc polls the X pointer rather than reading back the event it acted on, so it can report a pre-move position as though something else had warped the pointer; a PointerPos arriving within a second of this client's own `move` is now discarded. See `specs/cursor.md` (@sibson, #527)
- `vncdo -v -v` names the encoding and geometry of every rectangle it receives (@sibson, #504)
- Protocol failures name the security type, message or encoding they are about, spelled as rfbproto and a server's own configuration spell it, instead of printing a Python enum repr such as `<AuthTypes.VENCRYPT: 19>`. A server with no security type in common says what it offered and what vncdotool supports, a VeNCrypt refusal gives one subtype per line with its reason, and a server's own refusal reason reads as text rather than as `b'Too many security failures'` (#310)
- Add VeNCrypt (security type 19), so a TLS-fronted server connects instead of failing as an unknown security type (#310, #138). Certificates are verified by default: `--tls-ca-cert FILE` supplies a private CA, `--tls-insecure-skip-verify` accepts a server that cannot be verified, and the cleartext `Plain` subtype is refused outright. SASL and Ident are unimplemented
- vncdo decodes framebuffer updates through a new pluggable per-encoding architecture (`vncdotool/decoders/`) instead of one monolithic protocol handler. Every encoding besides Raw -- CopyRect, RRE, CoRRE, Hextile, ZRLE and Tight (closes #264) -- is new in this release; a server could never previously reach any of them (`--encodings` didn't exist, #167, #168). Server-to-client messages (`SetColourMapEntries`, `ServerCutText`, `Bell`, `ServerFence`) move to the same per-message-handler pattern, so an `RFBClient` subclass overriding a private handler such as `_handleServerCutText` or `_handleServerFence` no longer has it called (#474)
- [WARNING] `vncdo` offers `tight,zrle,hextile,raw` by default instead of Raw alone, lossless but more CPU to decode (`--encodings` still replaces the list). Hextile decodes about 1.5x faster, ZRLE about 12x, Tight palette about 1.3x, and Raw skips the rect-buffer entirely for about 11% more; fixed CoRRE and CopyRect decoding, and a ZRLE palette index past the end of its palette raising `IndexError` instead of a reported error; fixed ZRLE misdecoding against servers, `libvncserver`-based ones among them, that report `depth=32` but narrow CPIXELs to 3 bytes anyway (@sibson, @kudala-bharani, #483)
- Add `vncdo --encodings LIST` to choose which encodings to offer (raw, copyrect, rre, corre, hextile, zrle, tight); Tight JPEG rectangles decode only once `--jpeg-quality LEVEL` asks for them, refusing an unsolicited one instead of decoding it lossily (#167, #168, #264)
- Add `vncdo --pixel-format FORMAT` (`bgrx8888`, `rgbx8888`, `rgb565`); any byte-aligned truecolor format the server announces can now be captured natively. Fixed `expect` never matching at a reduced-depth format such as `rgb565`, an unreadable-format server not falling back to `rgbx8888` when it identifies as Apple Remote Desktop, and `vnclog` garbling its log and `--capture-raw` metadata on a non-native format while masking the real decode failure with an `AttributeError` (`PixelFormat` moves to `vncdotool.pixelformat`, #415)
- Add `vncdo stable SECONDS [FUZZ]` and `rstable SECONDS X Y W H [FUZZ]`, waiting for the screen to settle instead of matching a reference image
- Add `ws://` and `wss://` server addresses to `-s`, reaching a server published through noVNC, websockify, Proxmox or Selenoid without a TCP bridge in front of it; the URL's path and query string are part of the address and are sent as given, and `wss://` always verifies the server certificate against the system trust store. `autobahn` and `Twisted[tls]` are now required rather than optional, so this works from a plain `pip install vncdotool` (#259)
- Add `vncdo resize WIDTH HEIGHT`, asking the server to change its desktop size and exiting 30 if it refuses or never answers. `vncdo` now offers the `ExtendedDesktopSize` pseudo-encoding by default, so a server that speaks it sends the extended rectangle in place of the plain `DesktopSize` one; `--disable-desktop-resizing` turns off both. `libvncserver` and `x11vnc` advertise the encoding but refuse the resize itself (#301)
- [BREAKING] `expect`/`rexpect` match pixel by pixel (a 0-255 bound) instead of by the root-mean-square difference of two histograms; `expectScreen`/`expectRegion` take `fuzz`/`blur` in place of `maxrms`. Add `--fuzz`/`--blur` flags for `expect`/`rexpect`/`stable` (fixing a crash when neither command got a fuzz; `--jpeg-quality` turns a blur on automatically). Fixed `rexpect`/`rcapture`/`expect` against an off-screen or oversized region erroring by name instead of writing black pixels or polling until timeout
- Fix `vnclog` hanging forever on pasted clipboard text, dropping QEMU extended key events, stalling on a message split across two reads, and rejecting Twisted's no-argument `connectionLost` call
- Fix Apple Remote Desktop authentication with a non-ASCII username or password, which raised `ValueError` out of the AES encryptor instead of connecting; a credential over 63 bytes as UTF-8 now ends the attempt with a message naming the field, which the protocol's 64-byte fields cannot carry (@sibson)
- Fix session-ending robustness: malformed or oversized server data (a bad header, unknown security/auth type, unrecognized message or encoding, oversized pixel data) now ends the session with a reported error instead of hanging or parsing garbage; a `ServerCutText`/`SetColourMapEntries` above 1 MiB errors instead of buffering unbounded data (#474), as do the RFB 3.8 authentication-failure and connection-failed reason strings (@sibson, #501) and the desktop name in ServerInit (@sibson, #531), and a ZRLE rectangle whose compressed length, inflated data or RLE run exceeds what its size can need (@sibson, #551), a Cursor rectangle larger than the framebuffer, and a Tight JPEG whose header declares a bigger image than its rectangle, which was decoded in full before being refused (@sibson, #552); `ServerFence` is answered instead of ending the session as unknown (@sibson, based on @TeofilisMartisius's #323); `updateCursor` no longer crashes or leaves a stale cursor on a hide-pointer update (#449); `RFBFactory` no longer raises `AttributeError` on direct ARD authentication; `VMWareClient` no longer raises `AttributeError` instead of filtering its single-pixel update (#400); `api.ThreadedVNCClientProxy.disconnect()` no longer hangs after a failed command (#146)
- Fix `capture` writing a part-black screenshot against a server that answers a full-screen framebuffer update request with only part of the framebuffer, UltraVNC among them. A non-incremental refresh now waits until the rectangles it has been sent cover the screen, re-asking for as long as each answer covers more of it than the last, and says how many pixels it is capturing as black rather than saving them silently. TightVNC's own capture can dribble content across three or more such answers under load; the earlier fix here only budgeted one extra request regardless of whether it made progress, which is the intermittent flat capture the Windows OS-server job kept seeing from TightVNC even after #528 (@sibson)
- Fix `capture` against a server that answers the first framebuffer update request with pseudo-encoding rectangles alone, as TigerVNC and TightVNC on Windows do by sending a cursor shape ahead of any screen content: it ended in an `AssertionError` (exit 30), or wrote an all-black screenshot and exited 0. A non-incremental refresh now waits for a rectangle that paints the framebuffer, and a Cursor rectangle -- a shape and a hotspot, not a screen region -- is no longer mistaken for one (@sibson)
- Fix any substring of `drag` being accepted as the `drag` command; fix `self.width`/`self.height` staying stale after a server sends `PSEUDO_DESKTOP_SIZE` mid-session; fix screenshots shifted against a server whose first rectangle does not start at (0, 0); `vncdo` failures print to stderr as plain messages, and `-v` logs the pixel format it requests (#394, #395)
- VNC Authentication takes its DES from `cryptography.hazmat.decrepit`, where upstream moved it, rather than the `hazmat.primitives` alias it has been deprecating since 43.0.0 and says it will drop; `cryptography>=43` is now required
- `vncdo`, `vnclog` and `vncdo-replay` parse their arguments with `argparse` instead of the deprecated `optparse`. Where the command list starts is unchanged -- `vncdo move -10 20`, `vncdo -- key a`, and options after the first command all read as before. Two cases do change: a password given as a separate argument that itself looks like an option now needs the attached spelling, `vncdo -p-dash` or `vncdo --password=-dash`; and `vncdo-replay` reads its own options before the archive or after the command list, no longer between the two -- `vncdo-replay -v ARCHIVE CMD`, not `vncdo-replay ARCHIVE -v CMD` (#354)
- [BREAKING] `RFBClient.updateRectangle` takes the `PixelFormat` its bytes are in and is called once per rectangle (`fillRectangle` no longer called for a migrated encoding, warned since 1.4.1, #385); `VNCDoToolClient.image_mode` is gone (warned since 1.4, #385); `vncdotool.rfb.Rect` is gone, annotate rectangles as `tuple[int, int, int, int]` (#415). The `FutureWarning` naming this change now says it happened rather than that it will; #385 stays open through the 2.0 release for anyone it broke

## 1.4.2 (2026-09-06)
- Fix ReadTheDocs builds: install the package before Sphinx runs, since `docs/conf.py` imports `vncdotool` to read `__version__` (@sibson)

## 1.4.1 (2026-08-19)
- Start the pluggable-decoders migration (see `specs/decoder-architecture.md`): subclassing `RFBClient.fillRectangle` or `RFBClient.updateRectangle`, or reading/writing `VNCDoToolClient.image_mode`, now raises a `FutureWarning`, since both contracts will change once decoders move out of `rfb.py`. No behavior changes yet; comment on #385 if you rely on either (@sibson, #385)

## 1.4.0 (2026-08-19)
- Fix: `api.connect()` now hands the connection setup to the reactor thread rather than running it on the calling thread. Previously DNS resolution and connector setup ran on the application thread, reaching into reactor internals from outside the reactor (@sibson, #192)
- Fix black screen captures from servers that announce DesktopSize before sending pixel data, e.g. TightVNC (@sibson, #90)
- Fix the dead protocol reference in the published `rfb` module documentation, which pointed at a RealVNC PDF that has been 403 for years; RFC 6143 and the rfbproto community document replace it (@sibson)
- Declare python_requires >=3.10, matching the versions CI tests and the development requirements. 3.9 was advertised but neither tested nor able to install the dev environment (@sibson, #357)
- [BREAKING] vncdo exit codes now say what went wrong: single digits for bad input, including 3 for authentication, and tens grouped by cause out on the wire, 10s connection, 20s protocol, 30s command, 40s timeout, documented in docs/usage.rst.  Scripts reading the exit code see new values: authentication failure is now 3 and a session cut short 11, both of which used to be 0; an unknown action is now 2, previously 1 (@sibson, #345)
- Fix: vncdo reports failure instead of success when the connection closes before the requested commands finish, including on VNC authentication failure (@sibson, #345)
- Fix: vncdo reports the error and exits non-zero when a command fails, rather than hanging (@sibson, #345)
- Protocol errors abort the session instead of only being logged, reported through the new `RFBClient.vncProtocolError` hook (@sibson, #345)
- Add `vnclog --capture-raw FILE.zip`, an upload-ready wire capture for filing bugs against servers we can't host. The auth exchange is stripped rather than redacted, so the archive holds no credential bytes and replays without a password; `--capture-raw-unsafe` records the handshake whole. See docs/capture.rst (@sibson, #352)
- Add `vncdo-replay`, serving a capture back at a real client (`--server`) or running the session recorded inside it (@sibson, #352)
- Add `vnclog --one-shot`, serving a single session then exiting; implied
    by `--capture-raw`
- [BREAKING] `vnclog --forever` is renamed `--file-per-client`. It never
    controlled how long vnclog ran -- vnclog has always accepted connections
    until stopped -- it selects a separate `.vdo` per client connection.
    Scripts passing `--forever` must be updated
- `vnclog` no longer drops a session when its own logging fails to parse a
    message: the semantic log is an observer, and a server the real client
    copes with should not be cut off by the proxy
- Fix `vnclog` desyncing against RFB 3.7+ servers using VNC password
    authentication (it ate the 16-byte auth response instead of skipping it,
    then lost track of the client message stream entirely) (@sibson, #272)

## 1.3.0 (2026-04-03)
- Fix functional test suite (@phahn)
- Python 3.12 is supported, Python 3.7 support removed (@phahn)
- Improve documentation (@phahn)
- Improve PEP-484 type hinting (@phahn)
- Fix mouse dragging (@phahn)
- Improve special key handling, fix key-down/key-up discrepancy with force_caps (@phahn, #270)
- Allow specifying a format with captureScreen (@erjiang, #293)
- Allow input literal `-` via `client.keyPress` with `minus` keyword (#302)
- Fix: typefile and pastefile now accept `-` as filename for stdin (#307)
- Switch from pycryptodomex to cryptography.io (@geofft, #278)
- Remove transitive dependency zope.interface (#298)
- Bump minimum Pillow version to 10.0.1 (#312)

## 1.2.0 (2023-06-06)
- fixes for api.shutdown and disconnect raise exceptions, #256

## 1.1.0 (2023-04-01)
Huge thanks to @pmhahn for single handedly driving conversion to modern Python3, as well
as cleaning up a ton of outstanding issues.

- [BREAKING] drop python 2.x support, thanks @pmhahn
- Use built-in Unittest and mock for testing
- PEP-484 type hinting, thanks @pmhahn
- Doc improvements, thanks @luke-jr, @pmhahn, @samiraguiar
- Test for byte handling, thanks @ponty, refs #177
- Internal implementation of DES replaced by PyCrotodomeX

- Support for Apple Remote Desktop (ARD), thanks @andywgrant, @pmhahn
- Support for pseudo-encoding LastRec, thanks @pmhahn
- Support for Extended QEMU Key Events, thanks @pmhahn
- Support IPv6 addresses for server connection, thanks @pmhahn

- Bugfix, use configured log outputs over stdout, thanks @pevogam
- Bugfix, handle invalid password, thanks @dozysun
- Bugfixes for loggingproxy, thanks @joachimmetz, @pmhahn, @guicho271828


## 1.0.0 (2020-04-10)
- add ZRLE encoding, thanks Adrian Weiler
- drop python2 support
- fix mouseDrag behaviour, thanks Samir Aguiar

## 0.13.0 (2019-11-21)
- new flag --incremental-refreshes, increased compatibility of capture, thanks Amir Rossert
- exit non-zero and print to stderr for unknown commands, thanks Amir Rossert

## 0.12.1 (2018-12-06)
- bugfix expectRegion to use cropped images for compare, thanks Michael Fürnschuß
- direct support for building RPMs, thanks Plamen Dimitrov

## 0.12.0 (2018-04-07)
- connect via UNIX sockets, thanks Matteo Cafasso
- bugfix, XTightVNC initial connection, thanks Antti Kervinen

## 0.11.2 (2017-09-24)
- fix version metadata, thanks Kevin Gottsman

## 0.11.1 (2017-07-23)
- add api.client.disconnect()
- fix python2.x compatibility, thanks Ostrosablin Vitaly

## 0.11.0 (2017-06-09)
- enable PSEUDO_DESKTOP_SIZE_ENCODING by default to allow desktop resizing, thanks rebasegod
- python 3.0 support, thanks jamtwister
- added pastefile command, thanks Rogan Dawes
- debian packaging improvements, thanks Alexander Kläser
- fix loggingproxy, thanks Matthias Weckbecker

## 0.10.0 (2016-03-03)
- drop official 2.6 support, it'll probably work for a while still
- use frombytes rather than fromstring for compatibility with PIL
- vnclog works with password protected servers using --password-required
- exit more reliably after an error
- use increatmental frameBufferUpdateRequests, appears to be compatible with more servers
- include basic version negotiation with servers, thanks Ezra Bühler

## 0.9.0 (2015-05-08)
- add special keys [~!@#$%^&*()_+{}|:\"<>?] to --force-caps, for servers that don't handle them, Tyler Oderkirk, Aragats Amirkhanyan
- improve vnclog performance with TCP_NODELAY, Ian Britten
- by default pause 10ms between sending commands, better compatibility with servers
- better handle screen resizing, Daniel Stelter-Gliese
- API, fix deadlocks due to threaded init of PIL, thanks Antti Kervinen
- API, support password protected server, thanks Antti Kervinen
- API, able to connect to multiple servers, Daniel Stelter-Gliese
- drop official support for py2.4 and py2.5
- use Pillow rather than PIL

Thanks to Jan Sedlák, Daniel Stelter-Gliese, Antti Kervinen, Anatoly Techtonik, Tyler Oderkirk and Aragats Amirkhanyan for helping make this release possible

## 0.8.0 (2013-08-06)
- improved documentation using sphinx
- regional capture and expect that operate on a portion of the display
- --force-caps, better compatibility when sending UPPERCASE to servers
- --timeout, exit with an error after a given number of seconds
- experimental synchronous API for easier integration with non-Twisted apps

## 0.3.0 (2012-12-22)
- main program renamed to vncdo, vncdotool continues an alias for now
- use host:display, host::port syntax like other vnc tools, removed -d
- read/play commands from stdin or file
- vnclog, creates scripts from captured interactive sessions
- better control over mouse in screen captures with --nocursor
    and --localcursor
- mousemove, sleep command aliases to match xdotool
- keyup/keydown commands for more control over keypresses
- send SetEncodings on connect, thanks Matias Suarez for fix
- debian packaging
- type "Hello World" now preserves capitalization
- basic compatibility with VNC 4.0 servers, found in some KVMs
- improved frameUpdate handling
- --warp to replay script faster than real-time
- --delay, insert a delay between sending commands

## 0.2.0 (2012-08-07)
- add pause, mouseup, mousedown, drag commands
- only require Twisted 11.1.0, so we can have py2.4 support
- bugfixes, thanks Christopher Holm for reporting
     - vncdotool type -something now works
     - no longer silently fail for unsupported image formats

## 0.1.1 (2011-05-18)
- add PIL to requires
- fix bug where incorrect mouse button is sent

## 0.1.0 (2011-03-03)
- first release
- commands: press, type, move, click, capture, expect
