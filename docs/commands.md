# Command Reference

A `vncdo` invocation is a list of commands, run in order against one
connection. Each command consumes the arguments that follow it, so several
can be written on a single line:

```
> vncdo move 100 100 click 1 type hello key enter
```

[`--delay`](vncdo.md#-delay) sets the pause between commands, and
[`--warp`](vncdo.md#-w-warp) scales every `pause`. A command that fails ends the session at that
point; see [the exit status table](vncdo.md#exit-status) for what the codes mean.

## capture FILENAME

Save the whole screen to FILENAME. The extension chooses the image format
and must be one of `png`, `jpg`, `jpeg`, `gif` or `bmp`; anything
else is rejected before connecting, exit 2. A path that cannot be written
exits 30.

## click BUTTON [X Y]

Press and release mouse BUTTON, a number from 1. Given X and Y, the pointer
moves there first, so `click 1 640 400` is the same as
`move 640 400 click 1`. Without them it clicks at the pointer's current
position: whatever a previous `move` set, or the server last reported, in
this invocation. A single number after BUTTON is half a position and exits 2.

With no position and no `move` before it, the first `click`, `dclick`,
`mousedown`, `mouseup`, `scroll` or `drag` of an invocation waits for a
screen update, for up to [`--timeout`](vncdo.md#-t-timeout) seconds, because
a server that reports its pointer's position does so with one. x11vnc and
libvncserver do. TigerVNC and KasmVNC never report it, and
[`--cursor server`](vncdo.md#-cursor) does not ask for it: there the action
is sent at (0, 0), the top-left corner, so give it a position.

## dclick BUTTON [X Y]

Double-click: press and release BUTTON twice with nothing between, at X,Y if
given, as for `click`.

## downscale WxH|off

Run the whole script as `--downscale` does (see
[`--downscale`](vncdo.md#-downscale)), the commands before this line included.
A script written in that mode starts with it, so it replays with no flag. A
size that differs from `--downscale`'s, or from another `downscale` line's, is a
usage error.

## drag X Y

Move the pointer from its [current position](#click-button-x-y) to X,Y in ten steps, whatever the distance, pausing 0.02 seconds after each, so a server sees a drag rather than a jump
and a drag of any length takes 0.2 seconds. `drag` presses no button: hold
one around it, `mousedown 1 X1 Y1 drag X2 Y2 mouseup 1`. The pauses are not
scaled by `--warp`.

## expect FILENAME [FUZZ]

Wait until the screen matches the image in FILENAME. An image smaller than
the screen is compared with the screen's top-left corner; use
[`rexpect`](#rexpect-filename-x-y-fuzz) to compare it anywhere else.

FUZZ is how far any one pixel may sit from the target, a whole number from 0
(exact, the common case) to 255, measured as a perceived color difference
where 255 is the furthest two pixels can be apart. Left out, the bound is
whatever the negotiated pixel format cannot express, so a server sending
5-bit red is not waited on to reproduce an 8-bit value. `--fuzz`
sets the same bound for every `expect`. A FUZZ that is not a whole number
in 0..255 exits 2; a trailing argument that is not a number at all is read as
the next command rather than reported.

A screen that never matches gives up after `--timeout` seconds (60 unless
set; `0` waits forever), exit 40, and [`-C`](vncdo.md#-c-workdir) saves what
it showed. A target image larger than
the screen can never match and fails immediately, exit 30.

A FUZZ written for vncdotool 1.x measured the root-mean-square difference
of two histograms, on another scale, and cannot be converted: pick it again.
`0` still means exact. The per-pixel bound is far stricter than the old
number suggests -- a 2x2 patch changing color scores 126 where the old
measure scored 0.4.

### or, exit STATUS

Join `expect` and `rexpect` commands with `or` to wait until any one of them
matches. `exit STATUS` after one ends the run there when it is the one that
matched, and its STATUS is vncdo's [exit status](vncdo.md#exit-status). With no
`exit`, the run carries on with the next command:

```
> vncdo key enter expect desktop.png or rexpect denied.png 200 150 exit 50 or expect expired.png 16 exit 51 type hello
> case $? in
>   0)  echo "logged in and typed hello" ;;
>   40) echo "none of the three appeared" ;;
>   50) echo "wrong password" ;;
>   51) echo "password expired" ;;
> esac
```

STATUS is from 50 to 125, which vncdo never uses for a failure of its own;
anything else exits 2. In a script the alternatives can go on lines of their
own. Each has its own FUZZ and position, and if several match at once the
first one written wins. If none matches, the `--timeout` covers the whole
wait, not each image. Every image must fit on the screen from the start, as
for a single `expect`.

To check the screen rather than wait for it, give a short
[`--timeout`](vncdo.md#-t-timeout): `vncdo -t 2 expect login.png` exits 40
within about two seconds of connecting. It limits connecting and every other wait in
that run too.

## key KEY [N]

Press and release KEY, N times if given: `key right 50`. N is a whole
number of 1 or more; `--delay` paces the presses as it does `type`. A
single character is sent as itself, by the
same rule as `type`; longer names come from the keysym table, matched
without regard to case -- `enter`, `tab`, `del`, `f1` -- and also take the
X keysym names that xdotool and computer-use agents send: `Return`,
`BackSpace`, `Escape`, `Page_Down`, `Prior`, `Control_L`, `super`.
`-` or `+` joins modifiers to a key: `ctrl-c`, `ctrl+s`, `shift-a`,
`ctrl-alt-del`.

A `-` or `+` at either end of a part is the key itself, so `key ctrl--`
and `key shift-+` send a hyphen and a plus with their modifier; `minus` and
`plus` name them too. An unrecognised name exits 2 before connecting,
naming the part it could not read.

For a Mac, `cmd` or `command` names the Command key and `option` the Option
key: `cmd-c`, `option-left`. They send the same keysyms as `super` and
`meta`. macOS Screen Sharing reads `alt` as Command too, not as Option.

macOS Screen Sharing drops Option before a character unless Command is also
held, so for `option-x` vncdo sends `≈`, the character those keys type on a
US layout, and the Mac receives Option-x. A Mac set to another layout may
receive a different key. Option with `e`, `i`, `n`, `u`, `6`, a backtick, or
a character that takes Shift (`option-X`, `option-?`, `option-shift-x`)
cannot be sent this way, and fails with exit 30. After a separate `keydown
option`, vncdo sends each character as it is, and the Mac receives it without
Option. Shift is dropped the same way: send `X`, not `shift-x`.

A server that types capitals in lowercase needs
[`--force-caps`](vncdo.md#-force-caps).

## keydown KEY, kdown KEY

Press KEY and leave it held. Nothing releases it but a matching `keyup`
or the end of the session, so a held modifier applies to every command after
it. `kdown` is an alias.

## keyup KEY, kup KEY

Release KEY. Releasing a key that was never pressed is sent to the server
like any other event, and most servers ignore it. `kup` is an alias.

## mousedown BUTTON [X Y], mdown BUTTON [X Y]

Press mouse BUTTON and leave it held, for dragging or for chording with
`drag`; at X,Y if given, as for `click`, otherwise at the current position.
`mdown` is an alias.

## mouseup BUTTON [X Y], mup BUTTON [X Y]

Release mouse BUTTON, at X,Y if given, as for `click`. `mup` is an alias.

## move X Y, mousemove X Y

Move the pointer to X,Y in one step. This is the position `click`,
`mousedown`, `mouseup` and `drag` work from. `mousemove` is an alias.

## pastefile FILENAME

Send the contents of FILENAME to the server's clipboard in one message,
rather than as keypresses -- much faster than `typefile` for a large body of
text, and it needs the far side to paste. CRLF line endings are converted to
LF. The text is encoded Latin-1, as RFB requires, so a character outside it
fails. `-` reads from stdin. A server is free to ignore the message, and
nothing reports that it did.

## pointer

Print the pointer's position as `X Y` on a line of stdout: where this
invocation last moved it, or where the server last reported it, for a server
that sends the cursor-position pseudo-encoding (a report within a second of
this client's own `move` is ignored, since a server can answer with where the
pointer was before it). Nothing is asked of the server, so it is never more
current than the last update received.

## pause SECONDS, sleep SECONDS

Wait SECONDS, which may be fractional, before the next command. `--warp
FACTOR` divides it, so `--warp 2` halves every pause in a script.
`sleep` is an alias.

## rcapture FILENAME X Y W H

Save the W by H region of the screen at X,Y to FILENAME. Formats and write
failures are as for `capture`. The region must lie on the screen: one that
runs off an edge, or that a mid-session desktop resize leaves off the screen,
fails with a message naming the region and the screen size, exit 30.

## rexpect FILENAME X Y [FUZZ]

Wait until the region of the screen at X,Y matches the image in FILENAME.
The region is the size of that image, so only X and Y are given. FUZZ, the
default bound and the timeout behaviour are as for `expect`, and an
off-screen region fails as for `rcapture`, exit 30.

## resize WIDTH HEIGHT

Ask the server to make its desktop WIDTH by HEIGHT, and wait until it says
whether it did.

Only servers offering the ExtendedDesktopSize pseudo-encoding can be asked,
and one that offers it is still free to refuse every request. A server that
refuses fails with a message naming the reason, exit 30. Asking for the size
the desktop already has sends nothing and succeeds. A server that never
answers at all gives up after `--timeout` seconds, exit 40, the same as
`expect`.

A single screen covering the whole framebuffer is requested, so a multi-head
layout collapses to one head.

`--disable-desktop-resizing` turns the encoding off, and with it this
command.

## rstable SECONDS X Y W H [FUZZ]

Wait until the W by H region of the screen at X,Y stops changing. SECONDS,
FUZZ and the timeout behaviour are as for `stable`, and an off-screen
region fails as for `rcapture`, exit 30.

Waiting on a region is the way past a server that never goes quiet: exclude
the clock or the animation, and the rest of the screen can settle.

## scroll DIRECTION [N] \[X Y\]

Turn the mouse wheel N notches (1 if left out) `up`, `down`, `left` or
`right`, at X,Y if given, as for `click`. Each notch is a press and release
of button 4, 5, 6 or 7, which is how RFB carries a wheel, so `scroll down 3`
is `click 5` three times. One number is N, two are X Y, three are N X Y. An
unknown direction or an N below 1 exits 2.

## stable SECONDS [FUZZ]

Wait until the screen has gone SECONDS without changing. Each framebuffer
update is compared against the screen as it last changed, and any difference
starts the wait again.

FUZZ allows each pixel to differ that much, on the scale `expect` uses.
Unlike `expect`, the default is 0 in every pixel format; `--fuzz` and
`--blur` apply to both.

The wait takes at least SECONDS, because the absence of a change cannot be
observed before the window has passed, and longer whenever a late update
restarts it. A blinking text cursor does not: once it has blinked in one
place, `stable` ignores it there, whether it is a bar, a block or an
underline, up to 32x64 pixels. A spinner still counts as change, even one
character of `/ | \ -`, since it usually means work is still running.

A screen that changes more often than that never settles, and gives up
`--timeout` seconds after the window, exit 40; a window longer than
`--timeout` is still waited out.

## type TEXT

Send TEXT as one keypress per character, with `--delay` between them.
Newlines are sent as `enter`, tabs as `tab`, `-` as `minus`, and carriage
returns are dropped. Use `key` for named keys and combinations, and
[`typesecret`](#typesecret-name) for a password.

TEXT is one argument, on the command line and in a script alike, so text
with spaces is quoted: `type "Grace Hopper"`. Unquoted, the second word is
read as a command and exits 2, the message showing the quoted form.

A character up to U+00FF is sent as its Latin-1 keysym; anything above, as
the X11 Unicode keysym, `0x01000000` plus its code point. X-based servers
(TigerVNC, KasmVNC, x11vnc) type either. A server that maps keysyms through
a fixed keyboard layout, as wayvnc and QEMU do, drops a character its layout
has no key for.

## typefile FILENAME

Type out the contents of FILENAME exactly as `type` would, with `--delay`
between keypresses, so a CRLF file types the same as an LF one. `-` reads
from stdin. Slow for anything large; `pastefile` sends the same text in one
message, if it is all Latin-1.

## typesecret NAME

Type the secret declared as NAME when `vncdo` started, exactly as `type`
would type its value, `--delay` and `--force-caps` included. The script
holds only the name, and the keys it sends are not logged, even with `-vv`.
The value comes from [`--secret`](vncdo.md#-secret) or
`VNCDOTOOL_SECRET_NAME`, so a script written against the keychain on one
machine replays in CI from an environment variable. A NAME nothing declared
exits 2 before connecting. `--json` names the command `typesecret NAME`.

## Reading commands from a file or stdin

An argument in command position that names an existing file is read as
commands and spliced in where it appeared, so a script can be mixed with
commands on the same line:

```
> vncdo login.vdo capture after-login.png
```

The file is split like a shell command line: quotes group an argument, and
`#` begins a comment that runs to the end of the line. Line breaks are
whitespace, so a script may be written one command per line or all on one.

A lone `-` reads commands from stdin instead:

```
> echo "type hello key enter" | vncdo -
```

This only works when `-` is the whole command list; elsewhere it is treated
as a filename or a command and fails, exit 2.
