# vnclog

```
vnclog [options] OUTPUT
vnclog [options] --capture-raw FILE.zip
```

Use `vnclog` to write a script by doing the task once by hand in a VNC
viewer, instead of typing the commands and coordinates yourself. `vncdo`
then replays it, as a test or to repeat the task.

`vnclog` is a recording proxy: a VNC viewer connects to it, it connects to
the server and passes every byte through unchanged, and it writes what the
viewer sent as a `.vdo` script for `vncdo` to replay. With
`--capture-raw` it writes the raw bytes as well, for a
[bug report](capture.md).

```mermaid
graph LR
    vncviewer --> vnclog --> vncserver
```

The quickest way to record is to let vnclog start the viewer:

```
> vnclog --viewer vncviewer keylog.vdo
```

or start the viewer yourself, pointed at vnclog's port:

```
> vnclog keylog.vdo
> vncviewer localhost::5902  # do something and then exit the viewer
> vncdo keylog.vdo
```

## What Is Recorded

Each key the viewer presses or releases is a `keydown` or `keyup` line, and
each pointer event a `move` to where it happened, if the pointer moved,
followed by a `click` for every button held at that moment. Every line
starts with a `pause` for the time since the event before it, so a replay
keeps the recorded timing; [`vncdo --warp`](vncdo.md#-w-warp) replays it
faster. Nothing about the screen is recorded: a script made this way has no
`expect`, so add one wherever the replay should wait for a screen before
going on.

The viewer authenticates with the server through the proxy, as it would
directly. vnclog reads the session as it passes, and a part it cannot
decode is logged, and decoding of that direction may stop, while forwarding
carries on. It follows a login with no password, with a VNC password, or with
a macOS user name and password (security type 30). With any other security
type it logs a warning and records nothing from that session, because it
cannot tell where the login ends.

## Options

### `OUTPUT`

The file to write the script to, or `-` for stdout. It is required, unless
`--capture-raw` is given. vnclog empties the file when it starts and
appends every session it serves to it; see
[`--file-per-client`](#-file-per-client) for one file per session.

### `-s`, `--server`

`-s ADDRESS` is the server vnclog connects to, in any of the forms of
[`vncdo -s`](vncdo.md#-s-server). The default is
`VNCDOTOOL_SERVER`, or `127.0.0.1`.

### `-p`, `--password`, `-u`, `--username`

Accepted and ignored, as are `VNCDOTOOL_PASSWORD` and `VNCDOTOOL_USERNAME`:
vnclog shares `vncdo`'s connection options, and the viewer answers the
server's authentication itself.

### `--password-required`

Accepted and ignored: vnclog reads which security type the session uses from
the session itself.

### `--listen`

`--listen PORT` is the port vnclog accepts viewers on, 5902 by default. On
start vnclog prints the address to stderr
(`accepting connections on 127.0.0.1::5902`); `--listen 0` picks a free port.

### `--bind`

`--bind ADDR` is the address vnclog listens on, `127.0.0.1` by default, so
only viewers on the same machine can connect. To record from a viewer on
another machine, pass `0.0.0.0`, or `::` for IPv6. Any host that can reach
vnclog can then reach the server through it, and only the server's own
authentication stands in the way. An address vnclog cannot listen on exits 2.

### `--viewer`

`--viewer CMD` starts CMD with the address vnclog listens on appended,
`127.0.0.1::5902` by default, and exits when CMD does. With `--bind 0.0.0.0`
or `::` the address is `localhost::PORT`.
CMD is split into a program and its arguments as a shell would,
so quote it as one option: `--viewer "vncviewer -PreferredEncoding raw"`.
It is not run through a shell, so it cannot use pipes or variables. A CMD
that cannot be started exits 2.

### `--one-shot`

vnclog accepts viewers until it is stopped, with Ctrl-C or a signal.
`--one-shot` serves one session
and exits once it closes. A second viewer connecting while the first is
still connected is refused, and a connection that closes without sending
anything, such as a port probe, does not count as the session.

### `--file-per-client`

`--file-per-client` writes each session to its own file in OUTPUT, which
must be a directory, named for the time it started (`241213-093000.vdo`, then
`241213-093000-2.vdo` for another that started in the same second).
It cannot be combined with `--one-shot` or `--capture-raw`, which serve a
single session.

```
> vnclog --file-per-client --listen 6000 /tmp
> vncviewer localhost::6000
# do some stuff then exit and start a new session
> vncviewer localhost::6000
# do some other stuff
> ls /tmp/*.vdo
```

### `--capture-raw`

`--capture-raw FILE.zip` writes a capture of one session, for attaching to
an issue: the bytes in each direction, the recorded `session.vdo` and a
`meta.json` describing the server. [Capturing a Session](capture.md) says
what the archive holds and what is stripped from it. It implies
`--one-shot`, and the script goes inside the archive, so OUTPUT is left
out.

FILE.zip must end in `.zip`, must not exist yet, and must be in a directory
that does; otherwise vnclog exits 2 before listening. A capture that is
aborted, because the server chose a security type vncdotool cannot strip,
or that cannot be written, exits 30.

### `--capture-raw-unsafe`

With `--capture-raw`, records the handshake as it was sent, credential
exchange included, rather than replacing it. Given without `--capture-raw`,
it exits 2. [Capturing the handshake anyway](capture.md#capturing-the-handshake-anyway)
says when it is needed and what it exposes.

### `-v`, `--verbose`, `--logfile`

As for [`vncdo`](vncdo.md#-v-verbose): `-v` logs connections and sessions,
`-vv` adds protocol detail, and `--logfile FILE` sends that log
to FILE.

## Exit Status

vnclog exits 0 once it stops: after the session with `--one-shot` or
`--capture-raw`, or when the `--viewer` exits. A bad command line exits 2,
and a `--capture-raw` capture that was aborted or could not be written
exits 30, as in [`vncdo`'s table](vncdo.md#exit-status).
