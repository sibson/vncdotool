# Upgrading

Each release that breaks something a script, a `.vdo` file or a Python
caller relies on has a section here, with what changed and what to change on
your side. [Release History](history.md) gives each of these changes one
line, marked `[BREAKING]` or `[WARNING]`. Upgrading across several releases,
read every section from the one after yours up to the one you are installing.

## Unreleased

### api.connect waits 60 seconds by default, not forever

With no `timeout`, a client from `api.connect()` used to wait forever for a
server that had stopped answering. Connecting, `expectScreen`, `expectRegion`,
`captureScreen`, `captureRegion`, `refreshScreen` and `resizeScreen` now raise
`TimeoutError` after 60 seconds, and `stableScreen` and `stableRegion` 60 seconds
past their window. So does a first click, scroll or drag that has to wait for the
pointer's position. `disconnect()` returns after 60 seconds if the connection has
not closed. `pause`, the moves of a drag and `refreshScreen(incremental=True)`
still take as long as they need.

Nothing changes if you pass `timeout` to `api.connect()`, or if your factory
class sets `server_timeout` to a number. Setting `client.timeout` keeps every call
as it was, but connecting may still end after 60 seconds. For a wait longer than
a minute, such as a boot or an install, give that call its own limit, or remove
the limit:

```python
client.expectScreen('installed.png', timeout=600)
client = api.connect('vncserver', timeout=None)
```

A factory's `server_timeout` now limits `refreshScreen()` and `disconnect()` too.
See [timeouts](library.md).

## 2.1.0

### Pixels the server never sent are green, not black

A few servers leave part of the screen unsent, and vncdo logs a warning that
counts the unpainted pixels when it captures one. Those pixels were black and
are now `#008700`. A reference image holding such a gap no longer matches in
`expect` or `rexpect`: capture it again, or use `rexpect` on a region the
server does send.

From Python, `client.screen` stays `None` after a desktop size with no
pixels, where it was a black image. A script that reads it straight after
`resizeScreen` on a new connection calls `refreshScreen` first.

### vncdo --incremental-refreshes is removed

`vncdo -i` and `vncdo --incremental-refreshes` exit 2. An incremental
capture saved the first change the server sent over what vncdo already
held. A new connection holds nothing, so whatever that change did not cover
came out black, and on a still screen no change comes at all
([RFC 6143 §7.5.3](https://www.rfc-editor.org/rfc/rfc6143#section-7.5.3)).

Drop the option: `capture` saves the whole screen. To capture once the
screen has reacted to your input, wait for it first:

```
> vncdo move 100 200 stable 1 capture hover.png
> vncdo key enter expect login.png capture login-full.png
```

From Python the `incremental` argument of `refreshScreen`, `captureScreen`
and `captureRegion` stays, since one connection there spans many calls; see
[Incremental Refreshes](library.md#incremental-refreshes).

### vncdo takes one of --cursor, --localcursor and --nocursor

`vncdo --cursor local --localcursor` and `vncdo --cursor none --nocursor`
used to run, since the two options agree. Any two of the three now exit 2, as
contradicting ones already did. Keep `--cursor` and drop the other. With
`--json` such a pair now leaves stdout empty, as any
[error in the options themselves](vncdo.md#-json) does.

From Python, `vncdotool.command.resolve_cursor_mode` is gone, with nothing in
its place: `vncdo` itself was its only use.

### stable ignores a blinking text cursor

`stable`, `rstable`, `stableScreen` and `stableRegion` return once only a text
cursor is still blinking. They also start the wait again for any change in
16-bit colour (`--pixel-format rgb565`), where they used to allow a fuzz of 8.
A script needs no change. To allow small differences there again, pass the
fuzz yourself: `stable 1 8`.

### mouseDrag's step counts steps

`VNCDoToolClient.mouseDrag(x, y, step)` used to move `step` pixels at a
time. `step` is now how many moves the drag takes, 10 by default, whatever
the distance. Drop the argument, or pass the number of moves you want: a
200 pixel drag with `step=20` made 10 moves and now makes 20.

### Input methods return a Deferred

`keyPress`, `keyDown`, `keyUp`, `typeSecret`, `mouseMove`, `mousePress`,
`mouseDown`, `mouseUp`, `mouseScroll` and `paste` return a Deferred that fires
with the client, as `captureScreen` and the other waits do. They used to return
the client. `vncdo` scripts and `api.connect()` callers need no change.

In a Twisted app that calls the client directly, chain on the Deferred instead
of on the client:

```python
client.mousePress(1).addCallback(lambda client: client.keyPress("a"))
```

A mouse button, scroll or drag sent before any `mouseMove` on a new connection
[waits for the pointer's position](commands.md#click-button-x-y). Without
chaining, a key or a move sent meanwhile goes out ahead of it, and a second
button event or a `refreshScreen` replaces it, so the first is never sent.
Chain them, or call `mouseMove` first.

A subclass that overrides `mouseDown`, `mouseUp` or `mousePress` must return
the Deferred too.

### api.connect clients have only the commands they declare

The client `api.connect()` returns used to pass any name on to the
`VNCDoToolClient` behind it. It now has that class's commands, `renderScreen`,
`renderRegion` and the attributes `name`, `width`, `height`, `x`, `y`, `buttons`,
`pointer`, `screen`, `screens`, `scale_factor` and `captured_size`. Anything else
raises `AttributeError`.

- A command of your own client class, passed with `factory_class`: declare it on a
  proxy with `api.blocking`, as [Embedding in Python Applications](library.md) shows.
- A protocol method such as `keyEvent`: declare it the same way, with
  `api.blocking(VNCDoToolClient.keyEvent)`.
- Any other attribute, such as `fuzz`: read it from `client.protocol`.
- A proxy class that overrides `__getattr__` no longer sees the commands. Override
  the commands themselves.

### Missing credentials are asked for through the factory

- `RFBClient.ardRequestCredentials()` is now
  `requestCredentials(*, username)`, and covers VeNCrypt as well as Apple
  Remote Desktop. `username` says whether the server wants one. Rename an
  override and add the parameter; under the old name it is never called.
- `vncdotool.command.VNCDoCLIClient` is gone. Subclass `VNCDoToolClient`,
  and to prompt for credentials or refuse them, override
  `requireCredentials(*, username)` on a `VNCDoToolFactory`: set
  `self.username` and `self.password`, or raise `AuthenticationError`.

### meta with a character reaches a Mac as Option

macOS Screen Sharing used to drop Option from `meta-x` and type a plain `x`.
It now receives Option-x. A few combinations, such as `meta-e`, cannot be
sent: they exit 30, and raise `vncdotool.keys.UnsupportedKeyError` from
Python, where they used to type the bare key. If the bare key is what you
want, send `x` or `e` alone. [`key`](commands.md#key-key-n) lists the
combinations that fail.

## 2.0.0

### vncdo --timeout bounds each wait

`--timeout` used to bound the whole run and had no default. It now bounds
each wait on the server -- the handshake, `expect`, `rexpect`, `capture`,
`rcapture` and `resize` -- and defaults to 60 seconds; a wait that runs out
exits 40.

- A run with one wait longer than a minute, such as a boot or an install,
  needs `-t SECONDS` or `VNCDOTOOL_TIMEOUT`; `-t 0` waits forever.
- A `-t` you set to cap a whole run now caps each wait instead. Cap the run
  with your CI job's timeout or `timeout(1)`.

See [`--timeout`](vncdo.md#-t-timeout).

### expect matches pixel by pixel

`expect` and `rexpect` used to compare histograms by their root-mean-square
difference. They now compare pixel by pixel, and FUZZ is how far any one
pixel may sit from its target, from 0 to 255
([`expect`](commands.md#expect-filename-fuzz) says what the bound
measures). `expect screen.png 0` still means an exact
match, but a larger number is on a different scale: re-pick it, starting from
the default, and add [`--blur`](vncdo.md#-blur) for a lossy encoding.

From Python, `expectScreen` and `expectRegion` take `fuzz=` and `blur=`;
`maxrms=` is gone and raises `TypeError`. See [`--fuzz`](vncdo.md#-fuzz).

### RFBClient subclasses get a pixel format

For a subclass of `RFBClient` or `VNCDoToolClient`:

- `updateRectangle(x, y, width, height, data, pixel_format)` takes the
  `PixelFormat` its bytes are in, and is called once per rectangle for every
  encoding. `fillRectangle` is no longer called for them. Add the parameter
  and decode `data` by it. A subclass overriding either method gets a
  `FutureWarning` naming
  [issue #385](https://github.com/sibson/vncdotool/issues/385), where to say
  so if you cannot migrate.
- `VNCDoToolClient.image_mode` is gone.
- `vncdotool.rfb.Rect` is gone: annotate a rectangle as
  `tuple[int, int, int, int]`.
- Private message handlers such as `_handleServerCutText` and
  `_handleServerFence` are no longer called. Override the public hooks
  instead, such as `copy_text` and `bell`.

### A password starting with a dash needs the attached spelling

`vncdo -p -secret` now exits 2, reading `-secret` as an option. Write
`-p-secret` or `--password=-secret`, or set `VNCDOTOOL_PASSWORD`.

### vncdo-replay options go before the archive

`vncdo-replay` reads its own options before the archive or after the
command list, not between them: `vncdo-replay -v ARCHIVE CMD`, not
`vncdo-replay ARCHIVE -v CMD`.

### vncdo offers more encodings by default

A `[WARNING]` rather than a break: vncdo offers `tight,zrle,hextile,raw`
instead of Raw alone. All four are lossless, and need more CPU to decode
than Raw. A server that mishandles one of them goes back to the old
behaviour with `--encodings raw`. See [`--encodings`](vncdo.md#-encodings).

### A bad command argument exits 2

A `[WARNING]` rather than a break: a command missing an argument, or given a
non-number where it takes one (`click`, `move 10`, `move a b`), exits 2 with
a usage message instead of a traceback and exit 1. A script that checked for
1 checks for 2.

## 1.4.0

### vncdo exit codes say what went wrong

Exit codes are grouped by cause. A script reading them sees new values:

| Case | Before | Now |
|---|---|---|
| authentication failed | 0 | 3 |
| connection closed before the commands finished | 0 | 11 |
| unknown command | 1 | 2 |

A script that took 0 to mean success was already being told success for a
failed login. See [Exit Status](vncdo.md#exit-status) for the groups.

### vnclog --forever is renamed --file-per-client

`--forever` now exits 2. Pass `--file-per-client`, which records each client
connection to its own `.vdo` in OUTPUT, a directory. It never controlled how
long vnclog ran: vnclog accepts connections until it is stopped.
