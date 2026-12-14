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

You can also make screen captures of the session:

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

You can wait for the screen to match a known image, allowing each pixel a
bound from 0 (exact) to 255; [`expect`](commands.md#expect-filename-fuzz)
says what the bound measures and what it is when left out. 16 is a
reasonable place to start:

```
> vncdo expect somescreen.png
> vncdo expect somescreen.png 16
> vncdo --fuzz 16 expect somescreen.png
```

`--jpeg-quality` also blurs both images before comparing, because a JPEG
frame is further from its target than any bound can separate from a wrong
screen. `--blur RADIUS` sets that radius, or `0` turns it off:

```
> vncdo --jpeg-quality 5 --fuzz 64 expect somescreen.png
```

Putting it all together you can specify multiple actions on a single
command line. You could automate a login with the following:

```
> vncdo type username key enter expect password_prompt.png
> vncdo type password move 100 150 click 1 expect welcome_screen.png
```

When you have no reference image -- because you do not yet know what the
screen looks like -- wait for the screen to stop changing instead.
`stable` takes the length of the quiet window, and returns once the screen
has gone that long without changing; [`stable`](commands.md#stable-seconds-fuzz)
says how long that can take:

```
> vncdo key f5 stable 1.5 capture loaded.png
```

Sometimes you only care about a portion of the screen, in which case you can
use rcapture, rexpect, and rstable. For instance, if your login window appears
at x=100, y=200 and is 400 pixels wide by 250 high you could do:

```
> vncdo rcapture region.png 100 200 400 250
> vncdo rexpect region.png 100 200
> vncdo rstable 1.5 100 200 400 250
```

The region has to lie on the screen; [commands](commands.md) says what each command
does with its arguments and how it fails.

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
