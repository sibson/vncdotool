# Usage

Usage goes by task. The examples link to the reference for each rule:
[vncdo](vncdo.md) for options and exit codes,
[Command Reference](commands.md) for commands. They connect to a server on
the same machine; [Connect to a Server](#connect-to-a-server) names another.

## Send Keys and Text

[`key`](commands.md#key-key-n) presses one key, with any modifiers. A
character is itself; other keys have names, modifiers join with `-`, and a
number after the key presses it that many times:

```
> vncdo key a
> vncdo key enter
> vncdo key shift-a
> vncdo key ctrl-alt-del
> vncdo key right 50
```

[`type`](commands.md#type-text) sends a string, one keypress per character.
Quote text with spaces:

```
> vncdo type "hello world"
```

## Click and Move the Pointer

To move the mouse pointer and click, use the
[`click`](commands.md#click-button-x-y) command, which accepts a button and
an optional position. Given a position it moves there first, so these two
are the same:

```
> vncdo click 1 100 100
> vncdo move 100 100 click 1
```

Split across two invocations, the same thing clicks at (0, 0). The second
invocation does not yet know where the first left the pointer, so its `click`
is sent at (0, 0) and moves the pointer there:

```
> vncdo move 100 100
> vncdo click 1
```

[`dclick`](commands.md#dclick-button-x-y) double-clicks,
[`scroll`](commands.md#scroll-direction-n-x-y) turns the wheel, and
[`drag`](commands.md#drag-x-y) moves with a button held:

```
> vncdo dclick 1 200 150
> vncdo scroll down 3 400 300
> vncdo mousedown 1 100 100 drag 300 100 mouseup 1
```

## Capture the Screen

```
> vncdo capture screenshot.png
```

A capture leaves the mouse pointer out once the connection has moved it.
[`--cursor`](vncdo.md#-cursor) names the servers that paint it before then,
and puts it in.

To capture a region use [`rcapture`](commands.md#rcapture-filename-x-y-w-h),
giving its position and size: the login window at x=100, y=200, 400 wide
by 250 high, is

```
> vncdo rcapture region.png 100 200 400 250
```

## Wait for a Screen

When you know what the screen should look like, wait for it with
[`expect`](commands.md#expect-filename-fuzz), against an image captured
earlier. Without a number it uses the default of
[`--fuzz`](vncdo.md#-fuzz), an exact match on most screens. A number after it,
from 0 to 255, lets the screen differ from the image by that much and
still match: start at 16 when an exact match is too strict, or set it for
every `expect` with `--fuzz`:

```
> vncdo expect somescreen.png
> vncdo expect somescreen.png 16
> vncdo --fuzz 16 expect somescreen.png
```

When you do not know yet what the screen will look like, wait for it to
stop changing with [`stable`](commands.md#stable-seconds-fuzz), giving the
seconds of quiet to wait for:

```
> vncdo key f5 stable 1.5 capture loaded.png
```

`rexpect` and `rstable` do the same for a region, which is how to wait past
a clock or a blinking cursor that keeps the whole screen from settling.
`rexpect` takes the region's size from its image:

```
> vncdo rexpect region.png 100 200
> vncdo rstable 1.5 100 200 400 250
```

A wait that is never satisfied gives up after
[`--timeout`](vncdo.md#-t-timeout) seconds, 60 unless you set it.

Screens sent as JPEG, which [`--jpeg-quality`](vncdo.md#-jpeg-quality)
asks for to save bandwidth, are never exact, so match them with a larger
fuzz:

```
> vncdo --encodings tight --jpeg-quality 5 --fuzz 64 expect somescreen.png
```

One line can log in and check the result:

```
> vncdo type username key enter expect password_prompt.png
> vncdo type password move 100 150 click 1 expect welcome_screen.png
```

## Run a Script

A `.vdo` script holds the same commands, one or more to a line, with `#`
comments. Given login.vdo:

```
# select the name text box, enter your name and submit
click 1 100 100
type "my name"
key tab
key enter

# grab the result
capture screenshot.png
```

run it by name, or pipe commands to `-`:

```
> vncdo login.vdo
> echo "type hello" | vncdo -
```

## Branch on the Result

A shell script can branch on the exit status: [Exit Status](vncdo.md#exit-status)
has the codes and a `case` that tells a server that is down from a wrong
password. A program reading the result can take [`--json`](vncdo.md#-json)
instead, one object on stdout whose `error.kind` names the failure:

```
> vncdo --json -s 10.11.12.13::5901 type hello
{"exit_status": 10, "desktop": null, "pointer": null, "captures": [], "error": {"kind": "CONNECTION_FAILED", ...}}
```

## Connect to a Server

`vncdo` connects to `127.0.0.1` unless [`-s`](vncdo.md#-s-server) names
another server. Keep the password out of the command line, where `ps` can
see it, by setting it in the environment:

```
> export VNCDOTOOL_PASSWORD=sekrit
> vncdo -s 10.11.12.13::5901 capture screen.png
```

`VNCDOTOOL_SERVER` sets the server the same way; [Environment
Variables](vncdo.md#environment-variables) lists the others.

## Script for a Model

A computer-use model sees a screenshot within its pixel budget and answers
in that screenshot's coordinates. [`--scale-down auto`](vncdo.md#-scale-down)
shrinks the session to fit 1920x1080, and every coordinate is then in the
shrunk image's pixels. `vncdo` works at full size unless told otherwise,
so set it in the environment, for every call:

```
> export VNCDOTOOL_SCALE_DOWN=auto
> mkdir outputs
> vncdo -C outputs click 1 640 400
> vncdo -C outputs type "Grace Hopper"
> vncdo -C outputs move 640 400 capture dialog.png
```

[`-C`](vncdo.md#-c-workdir) reads and writes every relative path in
`outputs`. Write each step that worked into `outputs/test.vdo`, with an
`expect` for each screen worth checking, and it replays with no model:

```
scale-down auto
click 1 640 400
stable 0.5
type "Grace Hopper"
expect dialog.png
```

```
> vncdo -C outputs test.vdo
```

The [`scale-down`](commands.md#scale-down-autowxhn) line puts the replay in
the same mode. The `move` before `capture` keeps the pointer out of the
reference on servers that paint it in until the first pointer event, as
[`--cursor`](vncdo.md#-cursor) explains. A script whose first command is an
`expect` needs that `move` written before it.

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
