# Usage

This page walks through `vncdo` by task. Each rule it relies on -- what an
option does, what a command's arguments mean, what an exit code says -- is
in the reference, and the examples link to it: [vncdo](vncdo.md) for the
options, [Command Reference](commands.md) for the commands.

The examples connect to the server named by `VNCDOTOOL_SERVER`, or
`127.0.0.1` when it is unset. Name another with
[`-s`](vncdo.md#-s-server), and keep the password out of the command line
with `VNCDOTOOL_PASSWORD`:

```
> export VNCDOTOOL_SERVER=10.11.12.13::5901 VNCDOTOOL_PASSWORD=sekrit
```

## Send Keys and Text

[`key`](commands.md#key-key-n) presses one key. A character is itself;
other keys have names, and modifiers join with `-`:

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

[`click`](commands.md#click-button-x-y) takes a button and the position to
click at, or clicks where the last `move` left the pointer. These two are
the same:

```
> vncdo click 1 100 100
> vncdo move 100 100 click 1
```

Split across two invocations, the same thing clicks at (0, 0): each
invocation is a new connection, which does not know where the last one
left the pointer.

```
> vncdo move 100 100
> vncdo click 1
```

So give every pointer action its position, in the invocation that sends it.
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

A capture leaves the mouse pointer out. TigerVNC and KasmVNC still paint
it into the screen of a connection that has not yet sent a pointer event,
so start with a `move` to where the pointer belongs, before any capture
you will later compare against:

```
> vncdo move 640 400 capture dialog.png
```

To capture the pointer instead, see [`--cursor`](vncdo.md#-cursor).
[`rcapture`](commands.md#rcapture-filename-x-y-w-h) captures a region: the
login window at x=100, y=200, 400 wide by 250 high, is

```
> vncdo rcapture region.png 100 200 400 250
```

## Wait for a Screen

When you know what the screen should look like, wait for it with
[`expect`](commands.md#expect-filename-fuzz), against an image captured
earlier. The number after it allows each pixel that far from the image;
start at 16 when an exact match is too strict, or set it for every
`expect` with [`--fuzz`](vncdo.md#-fuzz):

```
> vncdo expect somescreen.png
> vncdo expect somescreen.png 16
> vncdo --fuzz 16 expect somescreen.png
```

When you do not know yet what the screen will look like, wait for it to
stop changing with [`stable`](commands.md#stable-seconds-fuzz), giving the
quiet time to wait for:

```
> vncdo key f5 stable 1.5 capture loaded.png
```

`rexpect` and `rstable` do the same for a region, which is how to wait past
a clock or a blinking cursor that keeps the whole screen from settling:

```
> vncdo rexpect region.png 100 200
> vncdo rstable 1.5 100 200 400 250
```

Every wait gives up after [`--timeout`](vncdo.md#-t-timeout) seconds. A
lossy [`--jpeg-quality`](vncdo.md#-jpeg-quality) needs a looser bound,
since its frames are never exact:

```
> vncdo --encodings tight --jpeg-quality 5 --fuzz 64 expect somescreen.png
```

Put together, one line can drive a login and check where it ends up:

```
> vncdo type username key enter expect password_prompt.png
> vncdo type password move 100 150 click 1 expect welcome_screen.png
```

## Run a Script

A `.vdo` script holds the same commands, one or more to a line, with `#`
comments. Given login.vdo:

```
# select the name text box, enter your name and submit
move 100 100 click 1 type "my name" key tab key enter

# grab the result
capture screenshot.png
```

run it by name, or pipe commands to `-`:

```
> vncdo login.vdo
> echo "type hello" | vncdo -
```

[Reading commands from a file](commands.md#reading-commands-from-a-file-or-stdin)
says how a script is split into commands.

## Branch on the Result

The exit status says what went wrong, grouped by cause, so a script can tell
a server that is down from a wrong password. [Exit Status](vncdo.md#exit-status)
has the table:

```
> vncdo -s $HOST type hello
> case $? in
>   0)  echo "done" ;;
>   3)  echo "wrong password" ;;
>   1?) echo "cannot reach $HOST" ;;
>   *)  echo "failed" ;;
> esac
```

For a program reading the result, [`--json`](vncdo.md#-json) prints the
outcome, the screen size, the pointer and the files written as one object.

## Script for a Model

A computer-use model sees a screenshot within its pixel budget and answers
in that screenshot's coordinates. [`--scale-down auto`](vncdo.md#-scale-down)
shrinks the session to fit 1920x1080, and every coordinate is then in the
shrunk image's pixels. Set it in the environment, so no call leaves it out:

```
> export VNCDOTOOL_SCALE_DOWN=auto
> mkdir outputs
> vncdo -C outputs click 1 640 400
> vncdo -C outputs type "Grace Hopper"
> vncdo -C outputs move 640 400 capture dialog.png
```

[`-C`](vncdo.md#-c-workdir) reads and writes every relative path in
`outputs`. Writing each step that worked into `outputs/test.vdo`, with an
`expect` for each screen worth checking, leaves a test that replays with no
model:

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
the same mode. A script that opens with `expect` starts with the same
`move` its reference was captured after, for the reason
[Capture the Screen](#capture-the-screen) gives.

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
