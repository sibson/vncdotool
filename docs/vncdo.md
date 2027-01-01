# vncdo

`vncdo` connects to one VNC server, runs a list of commands against it in
order, and disconnects. Its options, environment and exit status are
below; the commands and `.vdo` scripts are in the
[Command Reference](commands.md), and [Usage](usage.md) goes by task.

```
vncdo [options] CMD CMDARGS... | FILE | -
```

Options go before the first command. Everything from the first command on is
the command list, so an option written after a command is read as a command
and exits 2 (`unknown cmd "--delay": options go before the commands`). A
`--` ends the options explicitly.

Each invocation is a new connection. The server's pointer stays where the
last one left it, but not every server says where that is, and on one that
does not a `click` with no position [goes to (0, 0)](commands.md#click-button-x-y).
Give a pointer action its position in the same invocation:
`vncdo click 1 100 100`, or `vncdo move 100 100 click 1`.

`vncdotool` is the same program under another name. `mcp` as the first
argument runs the [MCP server](mcp.md) instead, and everything after it is
`vncdo-mcp`'s options.

## Connecting

### `-s`, `--server`

`-s ADDRESS` names the server. The default is `VNCDOTOOL_SERVER`, or
`127.0.0.1` (port 5900) when that is unset.

--8<-- "docs/snippets/server-address.md"

Quote an address the shell would otherwise read, such as brackets or a URL
with a query:

```
> vncdo -s 10.11.12.13::5901 capture screen.png
> vncdo -s '[::1]:3' capture screen.png
> vncdo -s /run/user/1000/vnc.sock capture screen.png
> vncdo -s vnc://localhost:5901 capture screen.png
> vncdo -s 'ws://localhost:4444/vnc/c2ec57a?password=selenoid' capture screen.png
> SSL_CERT_FILE=/etc/ssl/my-ca.pem vncdo -s wss://vnc.example.com/websockify capture screen.png
```

A port or display that is not a number exits 2, and the message names the
address. A server that refuses the connection, cannot be reached, or whose
name does not resolve exits 10.

### `-p`, `--password`

`-p PASSWORD` is the password the server asks for. The default is
`VNCDOTOOL_PASSWORD`. A password on the command line shows in `ps` and in
the shell's history. Set the variable instead:

```
> export VNCDOTOOL_SERVER=10.11.12.13::5901 VNCDOTOOL_PASSWORD=sekrit
> vncdo capture screen.png
```

A password in a `vnc://` address is used when there is no `-p`, ahead of
`VNCDOTOOL_PASSWORD`, and shows in `ps` just as `-p` does. A username there
ranks the same way between `-u` and `VNCDOTOOL_USERNAME`.

A password the server rejects exits 3. A password given to a server that
asks for none is not sent. When the server asks for a password and none
was given, vncdo prompts for it, or exits 3 with no terminal to prompt on:
see [Credentials Without a Terminal](#credentials-without-a-terminal).

### `--password-file`

`--password-file FILE` reads the password from a file that `vncpasswd`
wrote, such as the one a TigerVNC or TightVNC server uses:

```
> vncdo --password-file ~/.vnc/passwd capture screen.png
```

The file is only as safe as its permissions. The password in it is
scrambled with a key that is public, so anyone who can read the file has the
password. Keep it readable by you alone, with `chmod 600`.

`--password-file` wins over a password in a `vnc://` address and over
`VNCDOTOOL_PASSWORD`. If `-p` is given too, the later of the two wins.
`vncpasswd` keeps only the first eight characters of a password, and vncdo
ignores a second, view-only password in the file. A file that is missing, or
that is not in the format `vncpasswd` writes, exits 2.

### `-u`, `--username`

`-u USERNAME` is for servers that ask for a username as well as a password:
the VeNCrypt subtypes `TLSPlain` and `X509Plain`, and macOS Screen Sharing.
The default is `VNCDOTOOL_USERNAME`.

### `-t`, `--timeout`

`-t SECONDS` bounds each wait on the server, not the whole run: the
handshake, every `expect`, `rexpect`, `capture`, `rcapture` and
`resize`, and a pointer action that has to
[wait for the pointer's position](commands.md#click-button-x-y), gives up
after 60 seconds by default and names itself in the message, exiting 40. `stable` and `rstable` get that long beyond their
window. `pause` is never bounded, and a run whose waits each finish in time
can take as long as it needs. `VNCDOTOOL_TIMEOUT` sets a different default,
`0` waits forever, and a negative number exits 2:

```
> vncdo -t 300 expect slow_boot.png
> VNCDOTOOL_TIMEOUT=0 vncdo expect eventually.png
```

To cap a whole job, use your CI job's timeout or `timeout(1)`.

### `--dialect`

`--dialect NAME` speaks a variant of RFB that a server uses in place of the
standard. It states the server's wire format rather than negotiating it,
so a dialect the server does not use breaks the session: `--dialect
kasmvnc` against TigerVNC loses the connection.

| `--dialect` | for | what changes |
|---|---|---|
| `standard` (default) | every other server | nothing |
| `kasmvnc` | KasmVNC | pointer events and user join and leave messages in KasmVNC's own format |
| `vmware` | VMware consoles | handles a quirk in how VMware sends screen updates |

KasmVNC stops answering after the first standard pointer event, so a
KasmVNC server needs `--dialect kasmvnc` before it answers any pointer
command. It also tells the other clients when one joins or leaves, in
messages vncdo reads only under that dialect; without it, vncdo exits 20 when
one arrives. Nothing in KasmVNC's handshake identifies it, so vncdo cannot
choose the dialect for you.

### `--quirk-apple-input-wait`

`--quirk-apple-input-wait SECONDS` applies only to macOS Screen Sharing,
recognised by the protocol version it announces (RFB 003.889). Screen
Sharing drops input for a few seconds after it starts sending the screen,
so against it vncdo asks for the screen as soon as it connects and waits
SECONDS, 3 by default, before running the first command. `0` runs at once;
a negative number exits 2. Other servers never wait.

## Environment Variables

Each of these supplies the default for an option. An option given on the
command line wins over the environment.

| Variable               | Option             |
| ---------------------- | ------------------ |
| `VNCDOTOOL_SERVER`     | [`-s`/`--server`](#-s-server)    |
| `VNCDOTOOL_USERNAME`   | [`-u`/`--username`](#-u-username)  |
| `VNCDOTOOL_PASSWORD`   | [`-p`/`--password`](#-p-password)  |
| `VNCDOTOOL_DELAY`      | [`--delay`](#-delay)          |
| `VNCDOTOOL_TIMEOUT`    | [`-t`/`--timeout`](#-t-timeout)   |
| `VNCDOTOOL_DOWNSCALE`  | [`--downscale`](#-downscale)      |
| `VNCDOTOOL_SECRET_<NAME>` | [`--secret`](#-secret)         |

`SSL_CERT_FILE` names a PEM file of trust roots for `wss://` addresses; see
[`-s`](#-s-server).

## Credentials Without a Terminal

When the server asks for a password, or a username and password, and they
were not given, vncdo prompts for them on the terminal. With no terminal to
prompt on -- CI, a container, a cron job -- it exits 3 at once instead,
naming the options it needed. A piped script still gets its password
prompt, since that reads the terminal, not stdin; a username is read from
stdin, so with a piped script vncdo exits 3 asking for `-u` rather than
take a line of the script. A VeNCrypt server that also offers a subtype
needing no credentials gets that subtype rather than a prompt.

## TLS, with VeNCrypt

Servers that wrap the session in TLS offer the VeNCrypt *security type*.
vncdo negotiates the subtypes `X509None`, `X509Vnc`, `X509Plain`,
`TLSNone`, `TLSVnc` and `TLSPlain`, every one of which builds a TLS tunnel
first. The bare `Plain` subtype puts the username and password on an
unencrypted socket, so vncdo refuses it rather than offering a flag for it.
SASL and Ident are not implemented. A server offering only subtypes vncdo
declines ends the session naming each one and why.

These options apply to VeNCrypt only. A `wss://` address is verified
separately, as [`-s`](#-s-server) describes.

### `--tls-ca-cert`

`--tls-ca-cert FILE` verifies an X509 server certificate against the PEM
trust roots in FILE instead of the system trust store. Either way the
certificate must be issued for the address you dialled:

```
> vncdo --tls-ca-cert /etc/ssl/vnc-ca.pem -s $HOST -p $PASSWORD capture screen.png
```

### `--tls-insecure-skip-verify`

The `TLS*` subtypes carry no certificate at all. vncdo refuses them, and
refuses a certificate it cannot verify, unless given
`--tls-insecure-skip-verify`. The traffic is still encrypted, but nothing
tells the real server from a man in the middle:

```
> vncdo --tls-insecure-skip-verify -s $HOST -p $PASSWORD capture screen.png
```

## The Screen

### `--encodings`

By default vncdo offers `tight`, `zrle`, `hextile` and `raw`, all lossless,
most compact first. `--encodings LIST` replaces that list, comma-separated,
most preferred first, and the server picks from what you offered:

```
> vncdo --encodings tight,hextile,raw capture screen.png
```

Not every server speaks every encoding, so list several. The order is a
preference: a server may send any encoding on the list, and one that has
none of them sends raw, even when raw is not listed.

The names are `raw`, `copyrect`, `rre`, `corre`, `hextile`, `zrle` and
`tight`; any other exits 2, listing them. Two parts of tight are not
implemented: the gradient filter and Tight Encoding Without Zlib. A rectangle
using any of them ends the session with a message naming what arrived,
exiting 20. The tight *security type* is not implemented either. TightVNC
does not need it: vncdo logs in there with a VNC password.

### `--jpeg-quality`

Some tight rectangles can be JPEG, which is lossy. vncdo decodes one only
if it asked for a JPEG quality level; a rectangle arriving when it did not
ends the session with a message naming it, exiting 20. A capture is
therefore exact unless you request otherwise. `--jpeg-quality LEVEL` makes
the request, on the RFB scale of 0 (low) to 9 (high):

```
> vncdo --encodings tight --jpeg-quality 8 capture screen.png
```

A level outside 0 to 9 exits 2, and so does `--jpeg-quality` with an
`--encodings` list that leaves out `tight`, the only encoding that carries
JPEG. It also turns on [`--blur`](#-blur) at radius 2: a JPEG frame
differs from its target by more than a fuzz bound can tell from a wrong
screen.

### `--pixel-format`

`--pixel-format FORMAT` asks the server to send pixels in FORMAT instead of
the format it announces:

| FORMAT | bits per pixel | layout |
|---|---|---|
| `bgrx8888` | 32 | 8 bits each of red, green and blue, blue in the low byte |
| `rgbx8888` | 32 | 8 bits each of red, green and blue, red in the low byte |
| `rgb565` | 16 | 5 bits red, 6 green, 5 blue |

Without it vncdo accepts the server's format, and asks for `rgbx8888` only
when it cannot decode the one announced. `rgb565` halves the bytes on the
wire at the cost of color depth, and raises the default
[fuzz](#-fuzz) of `expect` to what 5- and 6-bit channels cannot express.

### `--disable-desktop-resizing`

vncdo offers the DesktopSize and ExtendedDesktopSize pseudo-encodings, which
let a server change the desktop's size during a session and tell the client.
`--disable-desktop-resizing` leaves them out, for a server that mishandles
them; a conforming server then keeps the desktop at its starting size for
the session. [`resize`](commands.md#resize-width-height) needs
ExtendedDesktopSize, so it cannot work with this option.

## Captures and Matching

Pixels the server never sent are dark green (`#008700`) in a capture. Black
is what the server drew.

### `--cursor`

`--cursor MODE` says what a capture does about the mouse pointer:

| `--cursor` | capture contains |
|---|---|
| `none` (default) | no pointer, on any server once a `move` has been sent |
| `server` | whatever the server paints |
| `local` | the shape the server sends, drawn by vncdo |

```
> vncdo --cursor local capture screenshot.png
```

vncdo asks for the cursor pseudo-encoding of RFC 6143 unless the mode is
`server`. Servers such as x11vnc and libvncserver stop painting the pointer
into the framebuffer once a client asks for that encoding, so with `none`
they paint nothing, and on them `local` is pixel for pixel what `server`
captures.
TigerVNC and its forks, KasmVNC among them, paint the pointer into a
client's framebuffer until that client sends a pointer event, so with
`none` a connection that has not yet moved, clicked or dragged still
captures it. Send a `move`, to any position, before the first `capture`,
`expect` or `stable` to keep it out.

`--localcursor` and `--nocursor` are still accepted, as aliases for
`--cursor local` and `--cursor none`. Pass one of the three options: two
different ones exit 2, even when they agree.

### `--fuzz`

`--fuzz N` sets how far any one pixel may sit from its target for `expect`,
`rexpect`, `stable` and `rstable` to call it a match, from 0 (exact) to 255.
[`expect`](commands.md#expect-filename-fuzz) says what the bound measures. A
FUZZ written after a command wins over `--fuzz` for that command. Without
either, `stable` and `rstable` use 0, and `expect` and `rexpect` use whatever
the negotiated pixel format cannot express: 0 for 8 bits a channel, more for
[`rgb565`](#-pixel-format). A bound outside 0 to 255 exits 2.

```
> vncdo --fuzz 16 expect somescreen.png
```

### `--blur`

`--blur RADIUS` blurs both images by RADIUS before `expect`, `rexpect`,
`stable` or `rstable` compares them, which is what carries a match through
a lossy encoding. The default is 2 with [`--jpeg-quality`](#-jpeg-quality)
and 0 without; `0` turns it off, and a negative radius exits 2.

```
> vncdo --blur 3 expect somescreen.png
```

### `--downscale`

A computer-use model is given screenshots within a pixel budget and answers
in that screenshot's coordinates. `--downscale WxH|off` runs the whole
session on a shrunk copy of the screen.

--8<-- "docs/snippets/downscale.md"

Every `capture` and `rcapture` is shrunk; the coordinates are those
`move`, `click`, `dclick`, `mousedown`, `mouseup`, `drag`, `scroll`,
`rcapture`, `rstable` and `rexpect` take, and `pointer` and `--json` report
the pointer back as the same point:

```
> vncdo --downscale 1920x1080 capture s.png
> vncdo --downscale 1920x1080 click 1 640 400
```

Every invocation of a session has to use the same size, or a click lands at a
point the model never saw. `VNCDOTOOL_DOWNSCALE` makes it the default, so
one left-out flag cannot switch a call back to native pixels:

```
> export VNCDOTOOL_DOWNSCALE=1920x1080
> vncdo capture s.png
> vncdo click 1 640 400
```

A shrunk PNG, JPEG or GIF capture records its scale factor, the server's pixels
to each of its own; no other format does, so a shrunk BMP can't be a
reference. Use PNG for references: JPEG and GIF lose color, and a JPEG of any
size matches only with some [`--blur`](#-blur) and [`--fuzz`](#-fuzz).
`expect` and `rexpect` compare at their reference's scale factor: an
unstamped (native) reference compares natively, a stamped one shrinks the
screen to match. A native session accepts a reference at any scale factor. A
scaled session accepts an unstamped one or one at its own scale factor, and
refuses any other, naming both. The scale factor comes from the desktop's size,
so a scaled session refuses a stamped reference taken on a desktop of another
size.

A [`downscale`](commands.md#downscale-wxhoff) line in a script does the
same for the whole script, so a script written in scaled mode replays with no
flag. It is refused, exit 2, when `--downscale` or `VNCDOTOOL_DOWNSCALE` gives a
size it does not match; under `--downscale off` the script's line applies. Any
value but `off` or a size such as `1280x800` also exits 2.

## Input

### `--delay`

`--delay MILLISECONDS` pauses between commands, between the keypresses of
`type`, `typefile` and `typesecret`, and between the repeats of `key KEY N`. The default
is 10, or `VNCDOTOOL_DELAY`; `0` sends everything without pausing. Raise it
for a server or an application that drops input sent too fast.

### `-w`, `--warp`

`-w FACTOR` divides the duration of every `pause`, so `--warp 2` halves
them and `--warp 0.5` doubles them, for replaying a recorded script faster
or slower than it was recorded. FACTOR must be more than 0; anything else
exits 2. It does not change `--delay`, the steps of `drag`, or any wait on
the server.

### `--force-caps`

Some servers type a capital letter's keysym as its lowercase letter.
`--force-caps` sends each capital, and each of the shifted symbols of a US
keyboard (`~!@#$%^&*()_+{}|:"<>?`), as `shift-` and the key, in every command
that sends keys.

### `--secret`

`--secret NAME=SOURCE` declares a secret that
[`typesecret NAME`](commands.md#typesecret-name) types, so a password never
appears in the command line, the script, `ps`, the shell history or the log.
The script names only the secret; the launch command says where its value
comes from. It may be given more than once. SOURCE is one of:

| Source | Value |
|---|---|
| `env:VAR` | the environment variable `VNCDOTOOL_SECRET_VAR`; `VAR` follows the rule for NAME below |
| `file:PATH` | the file's contents, with one trailing newline removed |
| `keychain:SERVICE/ACCOUNT` | the OS credential store: macOS Keychain, Windows Credential Locker, Secret Service on Linux. Needs `pip install 'vncdotool[keyring]'` |
| `cmd:COMMAND` | what COMMAND prints, with one trailing newline removed. It runs without a shell and with no input, for `op read op://...`, `pass show ...` or `vault kv get ...` |

A secret's environment variable is always `VNCDOTOOL_SECRET_` and a name.
`VNCDOTOOL_SECRET_LOGIN` declares the secret `LOGIN` with its value, with no
flag. A `--secret` of the same name wins over it. A NAME is letters, digits
and `_`, and does not start with a digit.

> vncdo --secret LOGIN=keychain:lab-vnc/admin login.vdo
>
> vncdo --secret LOGIN=env:CI_LOGIN login.vdo
>
> VNCDOTOOL_SECRET_LOGIN=hunter2 vncdo login.vdo

The script `login.vdo` holds `typesecret LOGIN` and runs unchanged under
all three; the second reads `VNCDOTOOL_SECRET_CI_LOGIN`. Each value is read when the script is read, before connecting, and
kept only in memory. A source that fails (a missing file, no credential
store entry, a command exiting non-zero) exits 2 naming the secret and its
source, never a value. A malformed `--secret` exits 2 without repeating it,
since it may be the password itself.

## Running

### `-C`, `--workdir`

`-C DIR` runs vncdo from DIR, which must exist: a script file and the
relative paths of `capture`, `rcapture`, `expect` and `rexpect` are read
and written there, so `vncdo -C outputs test.vdo` replays a script whose
lines name references bare. A DIR that does not exist exits 2.

With `-C`, an `expect` or `rexpect` that times out saves the last screen it
compared: `expect dialog.png` leaves `dialog-actual.png` in DIR, whatever
directory the reference is in, over any file of that name. It has the
reference's size and scale factor, and for `rexpect` its region, so the two
images compare pixel for pixel. Nothing is saved if the server sent no
screen, or without `-C`; `-C .` asks for it in the current directory.
[`--json`](#-json) lists the file in `captures`.

The MCP server takes `-C` too, with a different meaning: there it is the
directory a `screenshot` or a `video` may save into ([`vncdo-mcp`](mcp.md#leaving-a-script-behind)).

### `--json`

`--json` prints one JSON object on stdout when the run ends, whether it
succeeded or not, for a script or an agent to parse instead of reading
stderr:

```
> vncdo --json move 640 400 capture s.png
{"exit_status": 0,
 "desktop": {"name": "x11", "width": 1280, "height": 800, "scale_factor": 1.0},
 "pointer": {"x": 640, "y": 400},
 "captures": [{"path": "s.png", "width": 1280, "height": 800}],
 "error": null}
```

(printed on one line; wrapped here). `exit_status` is the process's own exit
status. `desktop` is null when the connection never completed, and
`pointer` with it. `captures` lists every file written, with the size
written. On failure `error` is `{"kind", "message", "command"}`: `kind` is
the exit status's name from [the table](#exit-status), `message` what
stderr says, and `command` the command that failed as typed
(`expect done.png 5`), or null when none had started, written back as a
shell would quote it. A failing `type` gives the length of its text rather
than the text, which may be a password. A usage error found once the
options are read, such as an unknown command, still prints the object, with
`kind` `USAGE`; one in the options themselves, such as an unknown option,
exits 2 with stdout empty, since `--json` was not yet known. With `--json`
the `pointer` command prints nothing of its own; its answer is in the
object.

Without `--json`, vncdo prints nothing on stdout but what `pointer` asks
for, `--version` and `-h`.

### `--video`

`--video FILE.webm` records the screen to FILE for the whole run, as a video a
browser plays:

```
> vncdo --video login.webm login.vdo
```

FILE must end in `.webm` and its directory must exist, or vncdo exits 2. It is
relative to [`-C`](#-c-workdir), and an existing file is overwritten.

The video runs in real time, at up to five frames a second, and a screen that
is not changing adds nothing to the file. It is in the pixels a `capture`
has, so [`--downscale`](#-downscale) makes it smaller. A red ring marks the
pointer once the script has used it, and fills when a button is pressed. It ends with the
last command, so end the script with a `stable` to see what that command did.

A failed or interrupted run leaves the video up to that point, which is what shows
why an `expect` timed out. A killed one leaves it too, but a player shows no length for it
until it has played through. If FILE cannot be written, vncdo warns on stderr and the
run carries on.

!!! warning

    The video holds everything the screen showed, including a password typed into a
    field that does not mask it. A new file is readable only by you.

A changing 1920x1080 desktop takes a few megabytes a minute, and a busy one
packed with text far more: up to about 400 KB a frame. There is no limit.
`ffmpeg -i login.webm login.mp4` makes it many times smaller.

Without `--video`, vncdo asks the server for the screen only when a command needs it.
With it, vncdo waits for the first whole screen before running the first command, and
fails if none comes within [`--timeout`](#-t-timeout). It then asks throughout the run, so a
fault that depends on the timing of updates may not reproduce.

### `-v`, `--verbose`

`-v` logs what vncdo does to stderr: once for progress (connecting, the
server's pixel format), twice for debugging detail. Errors are printed
whatever the verbosity.

### `--logfile`

`--logfile FILE` sends the log to FILE instead of stderr, rotating it at
5 MiB and keeping five old files beside it, and records there any error
vncdo did not expect, with its traceback. It changes where the log goes,
not how much of it there is: without `-v` little is logged. The error a
failed run ends with is still printed on stderr, except an unexpected one
(exit 1), whose traceback goes only to FILE.

```
> vncdo -vv --logfile vncdo.log expect login.png
```

### `--version`, `-h`, `--help`

`--version` prints the version and exits. `-h` prints a one-line summary of
each option, the common commands, and the exit codes.

## Exit Status

vncdo exits 0 when every action completed. Failures are grouped by cause, so
a script can tell a server that is down from one that rejected the password:

```
> vncdo -s $HOST -p $PASSWORD type hello
> case $? in
>   0)  echo "done" ;;
>   3)  echo "wrong password" ;;
>   1?) echo "cannot reach $HOST" ;;
>   *)  echo "failed" ;;
> esac
```

| Code | Name | Meaning |
| ---- | ---- | ------- |
| 0    | `SUCCESS` | all actions completed |
| 1    | `ERROR` | unexpected error |
| 2    | `USAGE` | bad command line or unknown action |
| 3    | `AUTHENTICATION_FAILED` | authentication failed, or no terminal to ask for credentials on |
| 10   | `CONNECTION_FAILED` | could not connect: refused, unreachable, or name lookup failed |
| 11   | `CONNECTION_LOST` | connection closed before the actions finished |
| 20   | `PROTOCOL_ERROR` | server spoke something vncdo could not understand |
| 30   | `COMMAND_FAILED` | an action failed, such as writing a capture to an unwritable path |
| 40   | `TIMEOUT` | connecting, or a wait on the server, took longer than [`--timeout`](#-t-timeout) |

The name is the `kind` that `--json` and the MCP server report. Apart from
1, single digits are for things you supplied: the command line and the
credentials.
Failures out on the wire are grouped in tens by cause, so new codes can be
added to a group later. Match on the group when you only care about the
category.
