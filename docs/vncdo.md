# vncdo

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

`-s`/`--server` takes the address of the server.

--8<-- "docs/snippets/server-address.md"

Quote an address the shell would otherwise read, such as brackets or a URL
with a query:

```
> vncdo -s 10.11.12.13::5901 capture screen.png
> vncdo -s '[::1]:3' capture screen.png
> vncdo -s /run/user/1000/vnc.sock capture screen.png
> vncdo -s 'ws://localhost:4444/vnc/c2ec57a?password=selenoid' capture screen.png
> SSL_CERT_FILE=/etc/ssl/my-ca.pem vncdo -s wss://vnc.example.com/websockify capture screen.png
```

## Encodings

By default vncdo offers `tight`, `zrle`, `hextile` and `raw`, all lossless,
most compact first. `--encodings` replaces that list, most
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

| Code | Name | Meaning |
| ---- | ---- | ------- |
| 0    | `SUCCESS` | all actions completed |
| 1    | `ERROR` | unexpected error |
| 2    | `USAGE` | bad command line or unknown action |
| 3    | `AUTHENTICATION_FAILED` | authentication failed, usually a wrong password |
| 10   | `CONNECTION_FAILED` | could not connect: refused, unreachable, or name lookup failed |
| 11   | `CONNECTION_LOST` | connection closed before the actions finished |
| 20   | `PROTOCOL_ERROR` | server spoke something vncdo could not understand |
| 30   | `COMMAND_FAILED` | an action failed, such as writing a capture to an unwritable path |
| 40   | `TIMEOUT` | connecting, or one `expect`, `stable`, `capture` or `resize`, waited longer than `--timeout` |

The name is the `kind` that `--json` and the MCP server report. Single digits are for things you supplied: the command line and the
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

To cap a whole job, use your CI job's timeout or `timeout(1)`.

## Screenshots for a Model

A computer-use model is given screenshots within a pixel budget and answers
in that screenshot's coordinates. `--scale-down` runs the whole session on
a shrunk copy of the screen.

--8<-- "docs/snippets/scale-down.md"

Every `capture` and `rcapture` is shrunk by N; the coordinates are those
`move`, `click`, `dclick`, `mousedown`, `mouseup`, `drag`, `scroll`,
`rcapture`, `rstable` and `rexpect` take, and `pointer` and `--json` report
the pointer back as the same point:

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
the exit status's name from [the table](#exit-status), `message` what stderr says, and `command` the
command that failed as typed (`expect done.png 5`), or null when none had
started, written back as a shell would quote it. A failing `type` gives the
length of its text rather than the text, which may be a password. A usage
error found once the options are read, such as an unknown command, still
prints the object, with `kind` `USAGE`; one in the options themselves, such
as an unknown option, exits 2 with stdout empty, since `--json` was not yet
known. With `--json` the `pointer` command prints nothing of its own; its
answer is in the object.

Without `--json`, vncdo prints nothing on stdout but what `pointer` asks
for, so a script that pipes it today sees no change.

## The Pointer in Captures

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
