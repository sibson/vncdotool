# Usage

## Basic Usage

Once installed you can use the vncdotool command to send key-presses.
Alphanumerics are straightforward just specify the character. For other
keys longer names are used:

```
> vncdo key a
> vncdo key 5
> vncdo key .
> vncdo key enter
> vncdo key shift-a
> vncdo key ctrl-C
> vncdo key ctrl-alt-del
```

To type longer strings when entering data or commands you can use the type c
command, which does not support special characters:

```
> vncdo type "hello world"
```

You can control the mouse pointer with move and click commands. A click
takes the position to click at, or uses wherever the last move left the
pointer; these two are the same:

```
> vncdo click 1 100 100
> vncdo move 100 100 click 1
```

The following would seem to be equivalent but would actually click at (0, 0).
Each invocation is a new connection, and VNC sends a click with the
position it happens at, so the second invocation does not know where the
first one left the pointer:

```
> vncdo move 100 100
> vncdo click 1
```

`dclick` double-clicks, `scroll down 3` turns the wheel three notches, and
`pointer` prints where the pointer is as `X Y`:

```
> vncdo dclick 1 200 150
> vncdo scroll down 3 400 300
```

If you have the Python Imaging Library ([Pillow](http://www.pythonware.com/products/pil)) installed you can also
make screen captures of the session:

```
> vncdo capture screenshot.png
```

Captures contain no mouse pointer. Servers such as x11vnc and libvncserver
paint one into the framebuffer, but stop as soon as a client asks for the
cursor pseudo-encoding of RFC 6143, which vncdo always does. Since a pointer
sits wherever the last `move` left it, leaving it in would make a capture
depend on something no script controls, and `expect` compare against it.

TigerVNC and its forks, KasmVNC among them, paint the pointer into a
client's framebuffer until that client sends a pointer event, so a
connection that has not yet moved, clicked or dragged captures it there.
Start a script, and any `vncdo` call that captures a reference image, with
a `move` to where the pointer belongs:

```
> vncdo move 640 400 capture dialog.png
```

`--cursor` chooses one of three things instead:

| `--cursor` | capture contains |
|---|---|
| `none` (default) | no pointer, on any server once a `move` has been sent |
| `server` | whatever the server paints, as before |
| `local` | the shape the server sends, drawn by vncdo |

```
> vncdo --cursor local capture screenshot.png
```

On x11vnc and libvncserver `local` is pixel for pixel what `server` captures.
`--localcursor` and `--nocursor` are still accepted, as aliases for
`--cursor local` and `--cursor none`.

`api.connect()` takes the same three values, which is the only way a library
caller can set them:

```python
from vncdotool import api
from vncdotool.cursor import CursorMode

client = api.connect('vncserver', cursor=CursorMode.LOCAL)
```

With [Pillow](http://www.pythonware.com/products/pil) installed, you can wait for the screen to match a known image:

```
> vncdo expect somescreen.png
```

Every pixel has to be within a bound of the target, a whole number from 0
(identical) to 255. Left out, the bound is whatever the pixel format cannot
express, so a 5-bit-red server does not poll forever waiting to reproduce an
8-bit value. To allow more, write it after the filename or pass
`--fuzz`:

```
> vncdo expect somescreen.png 16
> vncdo --fuzz 16 expect somescreen.png
```

`--jpeg-quality` also blurs both images before comparing, because a JPEG
frame is further from its target than any bound can separate from a wrong
screen. `--blur RADIUS` sets that radius, or `0` turns it off:

```
> vncdo --jpeg-quality 5 --fuzz 64 expect somescreen.png
```

Before 2.0 the number after the filename was the root-mean-square difference
between the two images' histograms, a different measurement on a different
scale, so an old one cannot be converted and has to be picked again.
`expect somescreen.png 0` still means exact and needs no change; a fuzz of
16 is a reasonable place to start for anything else.

Expect the new bound to be stricter than the old number suggests. A 2x2 patch
of the screen changing color scores 126, where the old measurement scored
0.4 -- histograms record that colors moved, not where or how far.

Putting it all together you can specify multiple actions on a single
command line. You could automate a login with the following:

```
> vncdo type username key enter expect password_prompt.png
> vncdo type password move 100 150 click 1 expect welcome_screen.png
```

When you have no reference image -- because you do not yet know what the
screen looks like -- wait for the screen to stop changing instead.
`stable` takes the length of the quiet window, and returns once the screen
has gone that long without changing by more than the fuzz:

```
> vncdo key f5 stable 1.5 capture loaded.png
```

The fuzz is the one `expect` takes, on the same scale and with the same
default, because it is the same comparison run against the previous frame
rather than against a file.

It always takes at least the window you ask for, since there is no way to
observe the absence of a change early, and longer whenever a late update
restarts the window. A screen that never goes quiet -- a clock, a blinking
cursor -- never satisfies it, and gives up `--timeout` seconds after the
window, exit 40.

Sometimes you only care about a portion of the screen, in which case you can
use rcapture, rexpect, and rstable. For instance, if your login window appears
at x=100, y=200 and is 400 pixels wide by 250 high you could do:

```
> vncdo rcapture region.png 100 200 400 250
> vncdo rexpect region.png 100 200
> vncdo rstable 1.5 100 200 400 250
```

`rstable` is also the way past a server that never goes quiet: wait on a
region that excludes whatever is animating.

The region has to lie on the screen; [commands](commands.md) says what each command
does with its arguments and how it fails.

## Credentials and the Environment

When the server asks for a password, or a username and password, and they
were not given, vncdo prompts for them on the terminal. With no terminal to
prompt on -- CI, a container, a cron job -- it exits 3 at once instead,
naming the options it needed. A piped script still gets its password
prompt, since that reads the terminal, not stdin; a username is read from
stdin, so with a piped script vncdo exits 3 asking for `-u` rather than
take a line of the script. A VeNCrypt server that also offers
a subtype needing no credentials gets that subtype rather than a prompt.

Each of these environment variables supplies the default for an option, so
a password set this way stays out of `ps` and out of shell history:

| Variable               | Option             |
| ---------------------- | ------------------ |
| `VNCDOTOOL_SERVER`     | `-s`/`--server`    |
| `VNCDOTOOL_USERNAME`   | `-u`/`--username`  |
| `VNCDOTOOL_PASSWORD`   | `-p`/`--password`  |
| `VNCDOTOOL_DELAY`      | `--delay`          |
| `VNCDOTOOL_TIMEOUT`    | `-t`/`--timeout`   |
| `VNCDOTOOL_SCALE_DOWN` | `--scale-down`     |

An option given on the command line wins over the environment:

```
> export VNCDOTOOL_SERVER=10.11.12.13::5901 VNCDOTOOL_PASSWORD=sekrit
> vncdo capture screen.png
```

## Server Addresses

`-s`/`--server` takes a TCP address as `HOST`, `HOST:DISPLAY` or
`HOST::PORT`, an IPv6 address in brackets, or the path of a Unix socket:

```
> vncdo -s 10.11.12.13::5901 capture screen.png
> vncdo -s /run/user/1000/vnc.sock capture screen.png
```

It also takes a `ws://` or `wss://` URL, as QEMU, Selenoid, noVNC and Proxmox
publish one. Quote it, and keep any path and query -- they name the session:

```
> vncdo -s 'ws://localhost:4444/vnc/c2ec57a?password=selenoid' capture screen.png
```

`wss://` always verifies the certificate. Point `SSL_CERT_FILE` at a private
CA to trust one:

```
> SSL_CERT_FILE=/etc/ssl/my-ca.pem vncdo -s wss://vnc.example.com/websockify capture screen.png
```

## Encodings

By default vncdo offers the lossless encodings it decodes, most compact
first; `vncdo --help` lists them. `--encodings` replaces that list, most
preferred first, and the server picks from what you offered:

```
> vncdo --encodings tight,hextile,raw capture screen.png
```

Listing several is the usual case, since not every server speaks every
encoding. The order is a preference, not an instruction: a server may send
any encoding on your list, and one that has none of them sends raw:

```
> vncdo --encodings tight capture screen.png
```

The names are `raw`, `copyrect`, `rre`, `corre`, `hextile`,
`zrle` and `tight`. Tight sends less than raw on ordinary screen
content. Three parts of tight are not implemented: the gradient filter,
TightPNG, and Tight Encoding Without Zlib. A rectangle using any of them
ends the session with a message naming what arrived, exiting 20. The tight
*security type*, which TightVNC servers want before they authenticate
you, is not implemented either.

Some tight rectangles can be JPEG, which is lossy. vncdo decodes one only
if it asked for a JPEG quality level; a rectangle arriving when it did not
ends the session with a message naming it, exiting 20. A capture is
therefore exact unless you request otherwise. `--jpeg-quality` makes the
request, on the RFB scale of 0 (low) to 9 (high):

```
> vncdo --encodings tight --jpeg-quality 8 capture screen.png
```

## TLS, with VeNCrypt

Servers that wrap the session in TLS offer the VeNCrypt *security type*.
vncdo negotiates the subtypes `X509None`, `X509Vnc`, `X509Plain`,
`TLSNone`, `TLSVnc` and `TLSPlain`, every one of which builds a TLS tunnel
first. The bare `Plain` subtype puts the username and password on an
unencrypted socket, so vncdo refuses it rather than offering a flag for it.
SASL and Ident are not implemented. A server offering only subtypes vncdo
declines ends the session naming each one and why.

An X509 certificate is verified against the system trust store and must be
issued for the address you dialled. A private CA goes in a PEM file:

```
> vncdo --tls-ca-cert /etc/ssl/vnc-ca.pem -s $HOST -p $PASSWORD capture screen.png
```

The `TLS*` subtypes carry no certificate at all. vncdo refuses them, and
refuses a certificate it cannot verify, unless you say so:

```
> vncdo --tls-insecure-skip-verify -s $HOST -p $PASSWORD capture screen.png
```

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

| Code | Meaning |
| ---- | ------- |
| 0    | all actions completed |
| 1    | unexpected error |
| 2    | bad command line or unknown action |
| 3    | authentication failed, usually a wrong password |
| 10   | could not connect: refused, unreachable, or name lookup failed |
| 11   | connection closed before the actions finished |
| 20   | server spoke something vncdo could not understand |
| 30   | an action failed, such as writing a capture to an unwritable path |
| 40   | connecting, or one `expect`, `stable`, `capture` or `resize`, waited longer than `--timeout` |

Single digits are for things you supplied: the command line and the
credentials. Failures out on the wire are grouped in tens by cause, so
new codes can be added to a group later. Match on the group when you
only care about the category.

`-t`/`--timeout` bounds each wait on the server, not the whole run: the
handshake, and every `expect`, `rexpect`, `capture`, `rcapture` and `resize`,
gives up after 60 seconds by default and names itself in the message.
`stable` and `rstable` get that long beyond their window. `pause` is never
bounded, and a run whose waits each finish in time can take as long as it
needs. `VNCDOTOOL_TIMEOUT` sets a different default, and `0` waits forever:

```
> vncdo -t 300 expect slow_boot.png
> VNCDOTOOL_TIMEOUT=0 vncdo expect eventually.png
```

Before 2.0 `--timeout` had no default and bounded the whole run. To cap a
whole job, use your CI job's timeout or `timeout(1)`.

## Screenshots for a Model

A computer-use model is given screenshots within a pixel budget and answers
in that screenshot's coordinates. `--scale-down` runs the whole session on
a copy of the screen shrunk by a whole scale factor N:

- `--scale-down WxH` picks the smallest N that fits the screen inside W by
  H; `--scale-down auto` is `--scale-down 1920x1080`. A desktop already
  inside the box is left alone.
- `--scale-down N` uses N as given: each side becomes 1/N of the
  screen's, so `--scale-down 2` halves it. Fractions, such as `1.5`, are
  refused.

Every `capture` and `rcapture` is shrunk by N, and every coordinate you give
`move`, `click`, `dclick`, `mousedown`, `mouseup`, `drag`, `scroll`,
`rcapture`, `rstable` and `rexpect` is in that shrunk image's pixels. A
point maps to the centre of its N by N block on the server, so a click lands
where the model saw it, and `pointer` and `--json` report it back as the
same point:

```
> vncdo --scale-down auto capture s.png
> vncdo --scale-down auto click 1 640 400
```

Every invocation of a session has to agree on N, or a click lands at a
point the model never saw. `VNCDOTOOL_SCALE_DOWN` makes it the default, so
one left-out flag cannot switch a call back to native pixels:

```
> export VNCDOTOOL_SCALE_DOWN=auto
> vncdo capture s.png
> vncdo click 1 640 400
```

A scaled-down capture records N in the PNG. `expect` and `rexpect` compare at
their reference's N, whatever the session's: an unstamped (native) reference
compares natively, a stamped one shrinks the screen to match. A reference
stamped with a different N from a scaled session's is refused, naming both.

A `scale-down` line in a script does the same from that line on, so a
script written in scaled mode replays with no flag; a `--scale-down` or
`VNCDOTOOL_SCALE_DOWN` that contradicts it is refused. `-C DIR`
(`--workdir`) runs from DIR, which must exist: a script file and the
relative paths of `capture`, `rcapture`, `expect` and `rexpect` are read and
written there, so `vncdo -C outputs test.vdo` replays a script whose lines
name references bare.

## Machine-Readable Output

`--json` prints one JSON object on stdout when the run ends, whether it
succeeded or not, for a script or an agent to parse instead of reading
stderr:

```
> vncdo --json move 640 400 capture s.png
{"exit_status": 0,
 "desktop": {"name": "x11", "width": 1280, "height": 800, "scale_factor": 1},
 "pointer": {"x": 640, "y": 400},
 "captures": [{"path": "s.png", "width": 1280, "height": 800}],
 "error": null}
```

(printed on one line; wrapped here). `exit_status` is the process's own exit
status. `desktop` is null when the connection never completed, and
`pointer` with it. `captures` lists every file written, with the size
written. On failure `error` is `{"kind", "message", "command"}`: `kind` is
the name of the exit status (`TIMEOUT`, `CONNECTION_FAILED`,
`AUTHENTICATION_FAILED`, ...), `message` what stderr says, and `command` the
command that failed as typed (`expect done.png 5`), or null when none had
started. A failing `type` gives the length of its text rather than the
text, which may be a password. With `--json` the `pointer` command prints nothing of its own; its
answer is in the object.

Without `--json`, vncdo prints nothing on stdout but what `pointer` asks
for, so a script that pipes it today sees no change.

## Running Scripts

For more complex automation you can read commands from stdin or a file.
The file format is simply a collection of actions:

```
> echo "type hello" | vncdo -
```

Or if you had a file called login.vdo with the following content:

```
# select the name text box, enter your name and submit
move 100 100 click 1 type "my name" key tab key enter

# grab the result
capture screenshot.png
```

You could run it with the following command:

```
> vncdo login.vdo
```

## Creating Scripts

While you can create scripts by hand it can often be a time consuming process.
To make the process easier vncdotool provides a log mode that allows a user to 
record a VNC session to a script which is playable by vncdo. vnclog act as a
man-in-the-middle to record the VNC commands you issue with a client. So your
vnclog connects to your server, and your viewer connects to vnclog

```mermaid
graph LR
    vncviewer --> vnclog --> vncserver
```

For best results be sure to set your vncviewer client to use the RAW encoding.
Others encoding may work but are not fully supported at this time.

The quickest way to get started is to run:

```
> vnclog --viewer vncviewer keylog.vdo
```

For more control you can launch the viewer separately but be sure to connect
to the correct ports:

```
> vnclog keylog.vdo
> vncviewer localhost:2  # do something and then exit viewer
> vncdo keylog.vdo
```

By running with --file-per-client, vnclog creates a new file for every
client connection and records each clients activity.
This can be useful for quickly recording a number of testcases.:

```
> vnclog --file-per-client --listen 6000 /tmp
> vncviewer localhost::6000
# do some stuff then exit and start new session
> vncviewer localhost::6000
# do some other stuff
> ls /tmp/*.vdo
```

`vnclog` keeps accepting connections until you stop it. Use `--one-shot`
to record a single session and exit:

```
> vnclog --one-shot --listen 6000 keylog.vdo
```
