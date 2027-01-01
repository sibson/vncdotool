# Screen Stability Design

Blocking until the screen stops changing, with no reference image. Sibling of
[expect-matching.md](expect-matching.md), which waits for one.

## Problem

`expect FILE FUZZ` blocks until the screen matches a picture you already have.
Nothing blocks until the screen merely stops changing.

The case is outside the test suite. An agent driving `vncdo` captures
a PNG and inspects it out of process; it cannot sit inside the reactor's
`expect` poll loop, because each turn through that loop costs it a model call.
What it needs before looking is "the screen has settled," which is a question
`expect` cannot ask without already knowing the answer.

## Command

    stable SECONDS [FUZZ]
    rstable SECONDS X Y W H [FUZZ]

FUZZ is optional and trails, as it does for `expect FILE [FUZZ]`, and is read
by the same `_trailing_fuzz`: a whole number in 0..255, or the next command
if it is not a number at all.

`SECONDS` is **the length of the trailing window during which the framebuffer
must have compared unchanged, within FUZZ, for the command to return.** It is
not a poll interval, not a delay, and not a timeout. `stable 1.5 0` returns
once 1.5 seconds have passed with no pixel change.

Two properties follow, and both belong in the user documentation:

- **Minimum runtime is always SECONDS.** Absence of change cannot be observed
  early. rfbproto's *FramebufferUpdateRequest* section says of an incremental
  request that "there may be an indefinite period between the
  *FramebufferUpdateRequest* and the *FramebufferUpdate*", so silence and
  slowness are the same observation. `stable 1.5` costs at least as much as a
  `pause 1.5`.
- **There is no upper bound.** Each qualifying change restarts the window, so
  the win over `pause` is at the top end, not the bottom: `pause 1.5` returns at
  1.5 s whether or not the repaint finished, where `stable 1.5` waits out however
  long the repaint actually takes and then proves 1.5 s of quiet.

### Why a region variant is not speculative

A server painting a clock or an animation never satisfies a whole-screen window.
Without `rstable` the only answer for those servers is "time out and fail";
with it, the caller excludes the noisy corner and waits on the region it cares
about. That is the recovery path, not a symmetry exercise.

`rstable` needs all four geometry numbers. `rexpect FILE X Y [FUZZ]` gets away
with two because the reference image's own dimensions supply the width and
height; `rcapture FILE X Y W H` spells out all four because nothing else says
how big the region is. `stable` has no reference image, so it is an `rcapture`
in that respect.

Where the geometry goes is not a free choice: an optional argument has to be
last, so FUZZ trails and the geometry is infixed. That is `rexpect`'s shape
rather than `rcapture`'s, which the two existing region commands disagree
about — `rcapture` appends its geometry after the base command's arguments,
`rexpect` wedges X and Y in ahead of the fuzz. Optionality settles it.

## What "unchanged" compares

`imagematch.changed_box` is the comparison `expect` uses, through `matches`, run
against the last frame that changed instead of against a file. See
[expect-matching.md](expect-matching.md) for the metric and the measurements
behind it.

Nothing here needs its own comparison. What `stable` asks of a comparator is
what `expect` asks: that it see a small change on a large screen, and that it
not mistake a lossy re-encoding for one. Sharing it means FUZZ carries one
meaning across both commands, `--fuzz` and `--blur` reach both,
and the goldens that calibrated the metric calibrate this too.

The default FUZZ differs. `expect` may compare the screen against a file written
in another pixel format, so it allows for what the negotiated format cannot
express. `stable` compares two frames from the same server in the same format,
where that rounding cancels, so a small difference is a real change and the
default is 0. A frame is scored only when a FUZZ or a blur is set: at 1920x1080
the exact comparison takes under 1 ms, and scoring a whole-screen change takes
about 60 ms.

## How the window is driven

Event-driven, on `commitUpdate`: the point where every rectangle of one
`FramebufferUpdate` message has been applied.
Nothing samples on a timer.

Per commit, against the last accepted frame:

- differs by more than FUZZ → adopt as the new baseline, and restart the window
  unless the change is a text cursor blinking (below)
- differs by FUZZ or less → discard, leave the window running
- window reaches SECONDS → fire the deferred

The middle branch is the reason for pixel comparison over counting updates. A
Tight server re-encoding a region whose pixels did not meaningfully change
keeps the wire busy over a screen that is visually frozen; FUZZ is what decides
whether an arriving update *counts as change*, rather than a tolerance against
a reference.

Rectangle-level completeness needs no work here. One update message may carry
many rects, but `RFBClient._handleFramebufferUpdate` reads the count, calls `beginUpdate()`, consumes
that many, and only then commits, so no consumer ever observes a half-applied
message. What no message boundary marks is the end of a *logical* redraw, which
may span several updates. That is the gap `stable` fills, and RFB offers no
marker for it.

### Text cursors

RFB reports the mouse pointer but not the text cursor, so a cursor has to be
recognised from the pixels it changes. `imagematch.changed_box` gives the box
around every pixel that moved further than FUZZ, and `_StableWatch` calls the
change a blink when that box is at most 32x64 pixels, is the same box as the
change before it, and either:

- undoes the change before it: a block or underline cursor; or
- is at least three times as high as it is wide: a bar. macOS fades its bar
  through more shades than repeat within a short window.

The first blink in a place restarts the window, since nothing yet tells it from
a late letter. So does the first blink after any other change, because only the
last two changes are compared. Remembering the cursor and leaving its box out of
the comparison would avoid that, but needs rules for when to look there again: a
spinner may start where the cursor was. The cost of not doing it is a late
answer, never an early one: usually one blink, but `stable 1` took 13 s in a
simulation where something else changed every 1.03 s.

RFB reports neither font size nor display scaling, so the size limit is a fixed
number of the server's pixels, whatever `--downscale` is. A larger cursor
restarts the window every time.

On macOS 15, an idle TextEdit window changed 87 times in 12 s, always the same
2x13 box, with no gap longer than 0.65 s. Without this rule `stable 1` never
returned there. With it, `stable 1` replayed from 90 start times took 1.64 s at
most.

Through `vncdo-mcp`, which waits for `stable 0.5` after each action, the same 14
actions in TextEdit on hosted macOS 15 Macs took 161 s and 225 s without the rule
and 20 to 24 s with it, over five runs. Returning sooner also gives a slow
application less time. In all five runs `stable` returned before Spotlight showed
its match for a typed name, and in three the Enter that followed did not open the
application. Enter failed in one of the two runs without the rule too, with the
match already showing. When the next step needs something to appear, wait for it
with `expect`.

A spinner is not a cursor, even when it is one character of `/ | \ -`. It means
work is still running, so ignoring it would let a script carry on too early,
with no error. The rule cannot tell these from a cursor:

- a spinner with only two pictures;
- something thin and upright that keeps changing in one place, such as a level
  meter.

`--blur` widens the box by its radius on each side, which can make a bar too
wide to pass for one.

### Keeping a request outstanding

A server answers an incremental request only when something changes. So an
implementation that lets its request lapse hears nothing and reads its own
silence as stability, returning early for the wrong reason. **The window is only
valid while an incremental `FramebufferUpdateRequest` is pending throughout
it.** Re-arm on every commit, exactly as `_expectCompare` does.

The client holds a single `self._refresh` slot, a `_PendingRefresh` fired by
`commitUpdate`, so `stable` re-arms the same way `_expectCompare` does rather than holding a
deferred of its own across rounds.

An update takes time to arrive, and on a slow link one can take longer than the
window. A window that passes while an update is part received therefore proves
nothing, so `_StableWatch._settle` waits on `next_framebuffer_update` first. It
waits for that one update only: a recording asks for updates of its own, and with
an animation elsewhere on the screen they can arrive back to back for ever. An
update the server has not begun to send is still invisible, as above.

With no baseline (`self.screen` is `None` on a fresh connection), the first
request is non-incremental to establish one, and the window starts after it
lands. `_expectCompare` already carries this shape.

`stable` chooses each request's `incremental` flag itself: its value is
dictated by correctness, not preference, so no option reaches it.

`--warp` does not scale SECONDS either, though it scales `pause`. A pause is a scripted delay and replaying it at speed is
the point of the flag; this window is a threshold below which the screen is
not known to have settled, and shrinking it silently reintroduces the race the
command exists to remove.

## Timeout

`--timeout` covers it: exit status 40 (`ExitStatus.TIMEOUT`), documented under
Exit Status in `docs/vncdo.md`. No second timeout argument on the command;
the Python API's `timeout=` is below.

From 2.0 `--timeout` bounds each wait rather than the run, defaulting to 60
seconds. `stable` and `rstable` are bounded at SECONDS plus `--timeout`: the
window is a floor the command cannot beat, so a bound of `--timeout` alone
would fail every window longer than it however quiet the screen.

A screen that changes more often than every SECONDS never satisfies the window
and waits until that fires. There is deliberately **no "quietest window seen"
fallback**: a command that sometimes returns a frame it knows to be unstable
gives the caller no way to tell the two outcomes apart, and the caller in the
motivating case is an agent that believes it. Fail loudly; the recovery is
`rstable` over a calmer region, or a longer `--timeout`.

## Python API

    VNCDoToolClient.stableScreen(seconds, fuzz=None, blur=None, timeout=None) -> Deferred
    VNCDoToolClient.stableRegion(seconds, x, y, w, h, fuzz=None, blur=None, timeout=None) -> Deferred

They fail with `TimeoutError` at `seconds + timeout`; `None`, the default,
takes `VNCDoToolFactory.server_timeout`, which waits forever unless set. A
caller through `api.connect()` can also rely on the proxy's `timeout`, which
cancels the watch, but that bound covers the whole call rather than the time
past `seconds`.

Beside `expectScreen`/`expectRegion`, with the same `_blur` but a `_stableFuzz`
that defaults to 0. `stableRegion` calls `_requireOnScreen`,
so an off-screen region fails at once rather than settling against the black
padding `Image.crop` supplies.

`stableScreen` is not a verb phrase, unlike every neighbour — `captureScreen`,
`refreshScreen`, `expectScreen`. It buys a 1:1 mapping from the script command,
which is the property callers actually use when moving between `vncdo` and the
library. `waitStableScreen` reads better in isolation and breaks that mapping.

State for one call lives in a `_StableWatch`, not on the client: a baseline
frame, a timer and the caller's `settled` Deferred outgrow the single
`self._refresh` slot `_expectCompare` threads its state through.

`_update` returns early once `settled.called` is true. A commit can still
arrive against the last armed deferred after the window fires, and without that
early return the watch would re-arm and request forever.

## Out of scope

**Fence (-312) and ContinuousUpdates (-313).** Fence is a barrier, not an idle
detector: it reports that everything queued before it has been delivered, and
says nothing about future updates. It could tighten the window's start: do not
begin counting until a fence returns.

`rfb.py` now answers a server-initiated fence and can send a `ClientFence`, but
nothing yet initiates one and waits for it, which is what gating a window would
need; the pseudo-encoding is not even offered until something uses a fence.
ContinuousUpdates remains unimplemented. Neither is in RFC 6143, so a stability
test could not depend on them in any case.

## Testing

Unit, `tests/unit/test_client.py`: drive the protocol class with the mocked
transport the file already uses, and a `twisted.internet.task.Clock` for the
window, calling `commitUpdate` directly with prepared frames. Never start the
reactor. Cases worth one test each: window restarts on a change beyond FUZZ,
survives a repaint within FUZZ, a request stays outstanding across the window,
no baseline means a non-incremental first request. `TestStablePastATextCursor`
covers each kind of cursor, and the changes that must not pass for one.

Functional, against the fleet (`tests/functional/test_stable.py`): the window
is really waited out, including one longer than `--timeout`.

What that suite cannot show is `stable` closing a race, because the fleet has
no such race to offer. The scene player repaints asynchronously to the key
event, but in one step: a window that starts before the repaint can end before
it too, and one that starts after it has nothing to wait out. Proving the
settling behaviour end to end needs a fixture that animates and then stops,
which the scene player is not. The two scene tests in the suite are therefore
smoke over a live server, and say so.

## Open questions

- Whether any common server sends periodic no-op updates that a pixel
  comparison would correctly ignore but that would still churn CPU on a large
  framebuffer. Not yet checked against the fleet.
- A fixture that animates and then stops, so the settling behaviour can be
  asserted end to end rather than only in unit tests.
