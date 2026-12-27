# A video of a session

Status: built. Issue #770.

`vncdo --video FILE.webm` writes a video of the screen for the whole run. In
`vncdo-mcp`, a `video` tool starts and stops one. It is off unless asked for.

It is for a person reviewing a run: where an agent hesitated, what the screen
did between two actions, what a failed replay looked like before its timeout.
It is not a script (`specs/agent-friendly.md` item 6), and not evidence of
what was on the wire, which is `vnclog --capture-raw`.

## What the screen does between commands

vncdotool asks for a framebuffer update only when a command needs one. During
a `pause`, and between two MCP calls, nothing is asked for and nothing
arrives. Measured on the eval desktop, over the same 6 s of clicks, moves and
pauses:

| Client | Updates received |
|---|---|
| as it is today | 0 |
| asking again after each update | 9 |

So the recorder has to ask. A recording made only of what a session already
receives would miss what the issue wants to see.

A recorded session therefore sends more requests than an unrecorded one, and
its framebuffer is fresher. A capture may be satisfied by the answer to a
request the recorder sent before it, a round trip older than the capture's own.
RFB does not pair answers with requests, so the client cannot tell them apart. A
fault that depends on the timing of updates may not reproduce with
`--video`.

## Recording

`vncdotool/recorder.py` holds a `Recorder`, which owns the clock and
writes each frame through `vncdotool/webm.py`. `vncdo` makes one and sets it on its factory as `recorder`, by
the route in ARCHITECTURE.md's Settings, and the factory starts recording to
it when it connects, before the first command. `vncdo-mcp` starts one on a connection already open, through a
call onto the reactor thread, and sets it on that connection's factory and on a reconnect's. Recording is
two `LoopingCall`s, each at most five times a second:

- One asks for an incremental update, and waits for the client's `next_update`, a deferred
  that the next update fires, before asking again. `framebufferUpdateRequest` does not return
  it: `api` waits on what a method returns, so a Python caller would block until the screen
  changed.
- One writes a frame, if an update painted pixels since the last one or the pointer's
  ring (below) moved, filled or emptied. It does not wait for the server, which may have
  nothing to send while the ring changes.

The first screen can arrive as many rectangles, in one update or in several. So
`VNCDoToolFactory._startVideo` waits for a full `refreshScreen` before it attaches the
recorder and lets the commands run: none of them can act on half a screen, and the first
frame shows the screen before the first action. If no screen comes within
`server_timeout`, the run fails and the connection is closed. A run without a video does not
wait.

The client only detaches the recorder. It counts the updates that carried rectangles in
`screen_updates`, which tells the recorder whether there is something to draw. The factory holds the recorder, for a connection to start it
and to end it.

Any update fires the deferred, since RFB does not say which request it answers. So the
recorder may ask while a command's own request is unanswered. The loop's interval bounds a
server that answers every incremental request at once.

Frames are encoded on the reactor thread: 25 ms at worst for 1920x1080 in a
27 s MCP session, 4% of its time. A 1280x800 screen full of text took 55 ms.
That does not earn a thread.

A frame can show half of an update still arriving. The next one corrects it.

- **Time** is real time from the first frame. A still screen writes nothing, so
  idle time costs no space. The video still lasts as long as the session did, and
  the viewer seeks or speeds it up.
- **Downscale**: a frame is what `capture` would save, so its pixels are the
  coordinates the script or the agent used.
- **Resize**: each frame carries its own size. Chromium and ffmpeg both play a
  change from 1280x800 to 1024x768.
- **Pointer**: the recorder draws a red ring at the client's pointer position,
  once it has moved, filled for half a second after a button press. MCP
  captures leave the pointer out, and most servers never send its shape, so
  without the ring a viewer cannot see where a click went. It is drawn on the
  video only, never on a capture. Mark it from `_movePointer` and `_setButtons`:
  the KasmVNC dialect replaces `pointerEvent`.
- **Keys** are not shown, since they may be a password.

## The format

WebM holding VP8, with no new dependency. A lossy WebP image is one VP8 key
frame, and Pillow writes WebP: the recorder saves each frame as WebP, takes the
`VP8 ` chunk's payload and puts it in a Matroska cluster. Whammy and
webm-writer-js do the same in JavaScript. Quality 80, method 0.

`WebMWriter` writes, in this order:

| Element | |
|---|---|
| EBML header | DocType `webm`, version 4, read version 2 |
| Segment | unknown size until closed |
| Info | TimestampScale 1000000 (ms), DateUTC, and Duration written as 0 |
| Tracks | one `V_VP8` video track, sized as the first frame |
| Cluster, one for each frame | Timestamp, and a SimpleBlock flagged as a key frame |
| Cues, on close | one for each frame |

Closing writes the last frame again at the closing time, so the end is held,
then the Cues, then fills in Duration and the Segment size. Each cluster is
flushed as it is written.

The MCP session above came to 1.9 MB for 49 frames in 27 s. Busy screens cost
more, up to about 300 to 400 KB a frame for one packed with text. There is no
size limit; the documentation gives these figures. `ffmpeg -i run.webm run.mp4`
took that session to 0.1 MB.

Checked in Chromium: duration, seeking, playing to the end, a resize, and a file
cut off mid-cluster. Firefox and Safari have not been checked.

## How a run can end

| End | What is left |
|---|---|
| `vncdo` succeeds, fails a command or loses the connection; an MCP client closes the session | a closed file, up to the end |
| Ctrl-C or SIGTERM to `vncdo` | the same |
| `kill -9`, or a client that kills `vncdo-mcp` | every frame written so far. It plays and seeks, but a browser shows no duration until it reaches the end |
| never connected, or no first screen | no file: it is created with the first frame |

`Recorder.close` runs when the `video` tool stops it, and once the reactor has
stopped: after `reactor.run` in `vncdo`, which Ctrl-C and SIGTERM end too, and after
`api.shutdown` in `vncdo-mcp`. A second call does nothing. A dropped connection writes a last frame, if one
is due, and leaves the file open: an MCP session may reconnect.

If a write fails, the recording stops with one warning on stderr, and the run
carries on with its own exit status. Under MCP the call that stops it reports the
failure.

## `vncdo --video FILE`

FILE must end in `.webm` and its directory must exist; anything else is a usage
error at launch. It is relative to `-C`, and an existing file is overwritten, both as
captures are.

`vncdo-replay` and `vnclog` do not take it. A capture is recorded by replaying it
with `vncdo --video` against `vncdo-replay --server`.

## The `video` tool

An MCP client's launch command is fixed, so a launch option would record every
session or none. The agent starts a recording when its user asks for one:

| Call | |
|---|---|
| `video(save="signup.webm")` | starts, and returns `{"saved": PATH}`. It connects first if it has to |
| `video()` | stops, and returns `{"saved": PATH, "seconds": N}` |

- `save` is a path inside `-C DIR`, under the rules `screenshot(save=...)` has
  (`Session.save_path`), but for the suffix: outside DIR is a usage error, and an
  existing file is overwritten. The launch command grants the write, as it does for
  screenshots, so there is no new launch option.
- The tool is offered only when the server has a `-C`, which keeps it out of every other
  session's context.
- It asks for the whole screen first, so the first frame is the screen as recording starts.
- Starting while a recording runs closes that one and starts the new one. If the first had
  failed, the call reports that instead, and nothing is recording. `video()` with
  none running is a usage error.
- The end of the session stops it. A reconnect does not: the same `Recorder` carries on,
  and the gap holds the last frame.
- It returns no `vdo`: recording is not a step of a script.

An agent can forget to start it, or stop it. A user who wants every session recorded
says so in the agent's instructions, which is a request and not a guarantee.

The name is `video`, for the option and the tool, because "record" already means other
things here: item 6's rejected script recording, `vnclog`, and the call log of #771.

## Secrets

A video shows whatever the screen showed, all the time it runs and not only at
the points somebody chose to capture. A secret typed into a field that does not
mask it is in it. Files are created `0600`, and `docs/vncdo.md` and `docs/mcp.md`
say this next to the option and the tool.

## With the call log (#771)

Neither needs the other. With both, the `video` calls are lines of the log, `saved`
path included. The log's lines carry UTC time to the millisecond; the video carries
its first frame's in DateUTC, which `ffprobe` shows as `creation_time`. A log line's
place in the video is the difference.

## Prior art

Surveyed 2026-12-26.

- **VNC recorders** keep the server's bytes with a clock, and convert to video
  afterwards: [rfbproxy](https://rfbproxy.sourceforge.net/manpage.html) (FBS
  files), [vncrec](https://wiki.ubuntu.com/ScreenCasts/VNCREC), and
  [websockify](https://github.com/novnc/websockify) `--record`, which noVNC's test
  player reads. [vnc2flv](https://pypi.org/project/vnc2flv/) is Python and writes
  FLV, which browsers do not play. Others pipe frames to ffmpeg.
- **[Guacamole](https://guacamole.apache.org/doc/gug/recording-playback.html)**
  records its own protocol, plays it in its own web player, and has `guacenc` to
  convert.
- **[Playwright](https://playwright.dev/docs/videos)** writes WebM through an ffmpeg
  it ships. Each frame carries its own time, and closing repeats the last frame for
  at least a second. Off by default.
- **[Playwright MCP](https://playwright.dev/mcp/tools/video)** leaves it to the agent too:
  `browser_start_video` and `browser_stop_video`, offered only when the launch command
  has `--caps=devtools`.
- **Pillow** writes animated GIF, PNG and WebP, but each only once every frame is
  known, so a killed run leaves nothing. Browsers give an animated image no controls.

## Rejected

- **Timestamps in `vnclog --capture-raw`, rendered to video afterwards.**
  `vncdo-mcp` does work through `vnclog`. But the proxy sees only what the client
  asked for, so it has the same gaps, and would have to add requests to a
  conversation it promises not to change. With `--capture-raw` it serves one session
  and exits, so an MCP reconnect is refused; it writes its archive at the end, so a
  killed run leaves nothing; and it is a second program to run, followed by a third
  step to get something to watch. The renderer would need the same WebM writer.
- **Recording only the updates a session already receives.** No change to the wire,
  but it is a slideshow of the moments a command was waiting.
- **Piping frames to ffmpeg.** Files a fraction of the size, for a program that
  must be installed wherever the run is. The user can convert afterwards.
- **A directory of timestamped PNGs**, the issue's fallback. Less code, but nothing
  plays it until ffmpeg has joined it.
- **A launch option on `vncdo-mcp`**, naming a file or a directory. The agent could not
  forget it or stop it, but it records every session until someone edits the client's
  configuration. It can be added if someone needs a recording that is guaranteed.
- **Separate tools to start and stop**, as Playwright MCP has. Two tools in the agent's
  context for one switch.
- **Options for frame rate, quality or a size limit.** Nobody has asked.

## Tests

- Unit: only what `ffmpeg` ignores is checked in the file's bytes, so that playing
  a file back does not show that they are right. The recorder, with a mocked transport and Twisted's `Clock`, is checked by the
  images and times it hands the writer: no second request before an update,
  no frame while nothing changes, a frame after a press, and a failed write that
  leaves the run alone; the `video` tool's start, stop, restart,
  refusal outside `-C`, absence without it, and carrying on after a reconnect.
- Functional: `vncdo --video` and the `video` tool against each scene server, played back by
  `ffmpeg`, which must report no error, find the duration and seek near the end. The
  first and last frames are compared with the scenes either side of a change that no
  command waited for, and a capture taken while recording. An interrupted and a killed
  `vncdo`, against TigerVNC.
- Not yet done, by hand before release: Firefox, Safari, and a macOS Screen Sharing server, which
  drops input as it starts sending the screen.

`docs/vncdo.md` gets the option, `docs/mcp.md` the tool and ARCHITECTURE.md the module.
The `-C` help in `vncdotool/mcp.py` says that it allows videos too.
