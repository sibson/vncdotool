# vncdo-replay

```
vncdo-replay --server [options] CAPTURE.zip
vncdo-replay [options] CAPTURE.zip [CMD CMDARGS...]
```

vncdotool is tested against the VNC servers in `tests/servers/`. When it
misbehaves against one that is not there -- RealVNC, Proxmox, a vendor's
embedded server -- the user who hit the problem records the session with
[`vnclog --capture-raw`](vnclog.md#-capture-raw) and attaches the archive
to the issue. A maintainer replays it: `vncdo-replay --server` sends the
bytes that server sent, and `vncdo-replay` without it sends the commands
the original client sent, so vncdotool meets the same server responses on
the maintainer's machine, where the bug can be debugged and a fix checked
against it. The replay holds only what the original session asked for; see
[What Replay Cannot Reproduce](#what-replay-cannot-reproduce).

`vncdo-replay` plays back a capture archive, the `.zip` that
[`vnclog --capture-raw`](vnclog.md#-capture-raw) writes. With `--server` it
is a VNC server that sends what the original server sent. Without it, it is
the client that sends what the original client sent. The two run as two
processes, the server first; [Capturing a Session](capture.md) shows them
together.

Put options before CAPTURE.zip. One written between CAPTURE.zip and the
commands makes the commands unrecognized arguments, which exits 2.

A CAPTURE.zip that is missing or is not a capture archive exits 2, saying
what is wrong with it.

## Client Mode

```
> vncdo-replay ./my-bug-capture.zip
> vncdo-replay ./my-bug-capture.zip capture screen.png
```

Without `--server`, vncdo-replay runs the archive's recorded `session.vdo`
through [`vncdo`](vncdo.md), connecting to a replay server already started
with `--server`; with none listening it exits 10. Commands after
CAPTURE.zip are `vncdo` [commands](commands.md) run after the recorded ones:
the second line above replays the session and then runs `capture` to save
a screenshot of where it ended up. An archive that recorded no `session.vdo`, with no
commands given either, exits 2.

It is a `vncdo` run in every other way: `vncdo`'s
[exit status](vncdo.md#exit-status), and the `VNCDOTOOL_*` variables that
set `vncdo`'s defaults apply to it too, except `VNCDOTOOL_SERVER`, which
[`-s`](#-s-connect) always overrides.

### `-s`, `--connect`

`-s ADDRESS` is the replay server to connect to, `127.0.0.1::5999` by
default, which is where `--server` listens. It takes the addresses
[`vncdo -s`](vncdo.md#-s-server) does. It is spelled `--connect` in full,
because `--server` here means the other mode.

### `-p`, `--password`

`-p PASSWORD` is passed on to `vncdo`. An ordinary capture's handshake asks
for no password, so it is needed only for an archive recorded with
`--capture-raw-unsafe` whose original handshake asked for one; give the
password the original client used. Without it such a replay prompts on the
terminal, or with none exits 3.

## Server Mode

```
> vncdo-replay --server ./my-bug-capture.zip
```

`--server` serves the recorded bytes to whatever client connects: client
mode, a GUI viewer, or a hand-written `vncdo` line. It takes no commands;
given some, it exits 2. Serving one client, it exits once that client
disconnects.

The handshake is a conversation: the client replies partway through, and what
it says next depends on what it was sent. So it goes out a step at a time,
against the client's real replies, using the same handshake grammar the
capture side uses -- which is what keeps the two from drifting apart.

`meta.json` also records the protocol version the original session
negotiated, and `--server` holds the client to it: a client whose version
reply differs from the recorded one is refused, with an error, and the
connection closed. An archive with no `meta.json` is served best-effort,
without that check.

Past ServerInit the recorded framebuffer waits for the client's first
FramebufferUpdateRequest. A capture holds one finite recording of the screen,
so those bytes get exactly one chance to be useful: sent before the client
asked, they go past a client that asks a moment later, which then waits
forever for an update it already missed.

Once the recording runs out the connection is left open. The original server
hung up because its client did, and hanging up here instead would cut short
whatever the live client is still doing with the bytes it has.

Pacing needs a grammar for the archive's auth type. One negotiating `tight`,
`vencrypt`, `rsa-aes`, or MS-Logon can't be paced against the client's
replies, so `--server` serves it unpaced, with a warning.

### `--listen`

`--listen PORT` is the TCP port to listen on, 5999 by default.

### `--bind`

`--bind ADDR` is the interface to listen on, `127.0.0.1` by default, so only
local clients can connect. A `--capture-raw-unsafe` archive is served with
its original handshake, which replays whatever credentials that exchange
carried; give `--bind` only for a capture you know carries nothing
sensitive. An address vncdo-replay cannot listen on exits 2.

### `--client-timeout`

`--client-timeout SECONDS` warns when the client has sent nothing for that
long, 30 by default, rather than sitting silent; `0` turns the warning off.
It only warns: the connection stays open.

### `--forever`

`--forever` accepts a new client each time one disconnects, serving each
the same recording, rather than exiting after the first.

## Both Modes

### `-v`, `--verbose`

`-v` logs debugging detail, in server mode including a hexdump of the bytes
the client sends.

## What Replay Cannot Reproduce

A capture is a recording, not a server. It answers the questions the original
session happened to ask, and nothing else: scroll somewhere the original
never scrolled and there are no bytes for it.

A `--capture-raw-unsafe` archive keeps its original handshake, so it is
served verbatim and only suits a client configured the way the original one
was -- the same password, the same security type.
