# Video Soak: Design

Status: phases 1 and 2 built. `make soak` runs every encoding tigervnc emits
against every pixel format, fifteen cases at about 36 seconds each, all green.
The digest manifest and the Deferred items are not built. Extends the scene
player of
[decoder-goldens.md](decoder-goldens.md) and depends on the polling loop of
[screen-stability.md](screen-stability.md).

## Problem

Decoders carry state across a whole connection. ZRLE runs one zlib stream per
connection, Tight runs four and picks between them per rectangle, hextile
carries background and foreground colours from tile to tile, and CopyRect is a
function of the framebuffer already decoded. A defect in any of that shows at
update four hundred, not update three.

The golden fixtures are eight steps each. They cannot reach it, and neither can
a longer fixture: a thousand frames of Raw at 256x192 is about 190 MB against a
22 MB repository, which is the same wall
[decoder-goldens.md](decoder-goldens.md) hit when it deferred a desktop-sized
scene.

So the long run cannot be a committed fixture. It runs live against the fleet,
writes no bytes, and is a functional test.

## What this trades

It gives up reproducible wire bytes. The server chooses its own rectangles
under load, and no two runs agree on them.

It does not give up a deterministic assertion. The video runs a fixed number of
frames and stops, so the framebuffer it stops on is known before the test
starts, whatever path the run took to reach it.

## The video ends, which is what removes the timing question

A capture lands whenever it lands, so a comparison against a frame chosen by
the clock cannot be arranged in advance. Rather than stamp an ordinal and read
it back, the video has a fixed length L and holds when it reaches it. The
oracle is `frame(seed, L)`, and there is no timing question left to answer.

The signal that L arrived needs nothing on screen either: the lanes stop
changing, which `rstable` already detects.

L is a constant in `video.py`, read by the player in the container and the
oracle on the host from the same source. It is 2000 for the test that runs by
default, about a minute of playback. Making it larger is the deep soak, see
Deferred.

## The marks

Two, and neither carries an ordinal.

**The phase glyph** is the existing center patch, stamped through
`stamp_patch` and read through `read_patch`, holding the digit of the
retirement phase the video has reached and a terminal glyph once it holds at L.
One mark answers three questions: that video mode started at all, how far a
failing run got, and whether it finished.

It replaces a five-digit ordinal, which does not fit. At the established
4-pixel cell five digits are 200 pixels wide before margins, against a
256-pixel screen, and stacking them onto two rows costs about 13% of the
screen. That area is worth more as evidence: a mark can never be retired, so
every pixel it holds is a pixel no lane can carry corruption in. The phase
glyph costs one patch, 26x34, and it is precise enough for the question it
answers. "Stalled in phase 2" and "stalled at frame 431" lead to the same
place.

Glyphs rather than a packed binary encoding because the machinery exists, it is
already proven to survive every pixel format and every JPEG quality tigervnc
offers, and a person looking at a failed run's PNG can read it.

**The ticker** is a 4x4 cell in the top strip that toggles black and white
every frame and keeps toggling after the video holds. It is not an identifier
and carries no glyph. Driving explains what it is for.

Black and white read back at any depth for the reason the glyph patch does:
they are every channel's extremes, and a pixel format reproduces its extremes
exactly however few bits it keeps.

## Shape of the video

**Lanes run at once, not in sequence.** Sequential phases make every
FramebufferUpdate homogeneous. Concurrent lanes put a scroll rectangle, a
palette rectangle and a noise rectangle in the same update, so the encoder
switches sub-encoding inside one update, and for ZRLE that means the palette
changing from tile to tile down a single zlib stream. A sequential design never
produces that case.

Lanes are horizontal strips because the framebuffer is row-major, which makes
every lane a contiguous byte range and every update a slice assignment.

The word collides with `scene_player.BAND_ROWS`, which chunks `PutImage`
requests under the X maximum request length and is unrelated. Lanes are the
video's; bands are the transport's.

### Geometry

At the golden geometry of 256x192.

| Rows | Lane | Motion | Exercises |
|---|---|---|---|
| 0-7 | marks | the ticker; the phase glyph sits lower, at the center | not content |
| 8-63 | scroll | shifts k pixels a frame, k in 1, 16, 64 across sub-lanes | CopyRect where the server emits one; hextile's 16-pixel and ZRLE's 64-pixel tile grids, which k=1 forces every tile across and k=16 and k=64 land exactly on |
| 64-103 | palette | a grid of flat cells recoloured each frame from a palette whose *size* cycles 1, 2, 4, 16, 17, 256 | RRE subrectangle lists; ZRLE's packed-palette branches and the 16-to-17 cliff into raw; Tight's palette filter |
| 104-135 | gradient | a smooth ramp, phase swept | Tight's gradient filter; ZRLE's raw-tile fallback; quantization under reduced-depth formats |
| 136-167 | noise | a 64x64 tile blitted at moving offsets | raw fallback; the worst case for zlib; bandwidth |
| 168-191 | confetti | rectangles of 4 to 12 pixels that appear and vanish at hashed positions | many-rectangle updates; decode ordering; how far the server coalesces under load |

Lane boundaries at 64 and 104 are deliberate: the first sits on the ZRLE tile
grid and the second does not, so both the aligned and the straddling case
appear in every run.

The phase glyph sits at the center and crosses the palette and gradient lanes.
Those lanes composite it last, so it changes only when the phase does.

### A quiet stretch

One phase holds every lane still for a stretch of frames and then resumes. The
server watches motion stop and start inside a single connection, which is the
transition a pause key would have produced, without a keysym in the drive path
and without depending on when a key lands.

### Retirement, and why it is the point

A lane runs hot for its phase and then freezes for the rest of the run.
`frame(seed, n)` renders lane *b* at `min(n, freeze[b])`, which keeps the
random access the next section requires.

Freezing is what makes the terminal comparison worth anything. The server
tracks damage against its own previous frame, not against the client's, so it
never repaints a region it considers clean. Each lane's last painted state
therefore survives to the capture, and a video ending on a full repaint would
launder every one of them.

What that buys is precise, and narrower than a claim that corruption
survives. A lane
still running is repainted constantly, so a defect decoded into it is
overwritten on the next frame. What reaches the capture is each lane's *final*
paint, and those happen at five separated points in one connection's history.
The capture is thus five samples of decoder correctness taken thousands of
rectangles apart, rather than one taken at the end.

Measured by mutation, which is the standard
[decoder-goldens.md](decoder-goldens.md) sets. Inverting every Basic rectangle
in the window from rectangle 300 to rectangle 1500 leaves 12288 wrong pixels in
the scroll lane, whose freeze falls inside that window, and none anywhere else.
Moving the window to rectangles 3000 through 4200 moves the damage to the
gradient lane alone. A defect confined to an early stretch of the stream is
still legible at the end, and the lane it lands in says when it happened.

Freezing is permanent within a run. Thawing a lane would repaint it, with the
same effect.

Freezes are staggered across L at 0.25, 0.45, 0.6, 0.8 and 1.0, and the phase
glyph names which of those the run has passed.

**The last freeze is L itself.** An earlier draft stopped the last lane at 0.8
and left 400 frames in which nothing but the ticker moved. `rstable` cannot
tell that from the end of the video, so it settled early and the capture found
the phase glyph rather than the terminal one, every run. Ending the video on
its last freeze is what makes lanes going quiet mean the video is over.

## The generator

`tests/goldens/video.py`, `frame(seed, n)`.

**Counter-based, not stateful.** `frame(seed, L)` computes without producing
the frames before it, and so does any frame a failure wants to look at. A
chained generator, xorshift among them, would replay n steps to get there.
Values come from hashing the coordinates instead, `mix(seed, n, x, y)`, which
makes random access O(1).

The mixer is splitmix64:

    MASK = (1 << 64) - 1

    def mix(x: int) -> int:
        x = (x + 0x9E3779B97F4A7C15) & MASK
        x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & MASK
        return x ^ (x >> 31)

Integer add, xor, shift and multiply, masked to 64 bits. No floats and nothing
platform-dependent, so any Python that runs it returns the same value.

**Not `random`.** CPython documents `random()` and `getrandbits()` as stable
across versions and documents nothing about the derived methods, which have
moved: `choice` changed from `int(random() * len)` to `_randbelow` in 3.2, and
`shuffle` lost its `random` argument in 3.11. The container and the host do not
run the same interpreter. An oracle resting on that reports a Python upgrade as
a decoder defect.

**Not Pillow, inside the generator.** The same failure, and this repository has
already paid it once: `scenes.GLYPHS` is a literal table because Pillow's
default font changed shape across releases. Anything that resamples, quantizes
or draws curves is an implementation detail, and the container and host
versions drift independently.

Pillow stays at the edges. The player calls `Image.frombytes`, the test calls
`Image.open` on the capture, and `stamp_patch` draws the phase glyph. None of
those resample.

**Bulk operations, not per-pixel Python.** Hashing every one of 49152 pixels
costs around 500000 interpreter operations a frame, which caps playback near 5
to 20 frames a second and puts the bottleneck in the wrong place. So the noise
tile is hashed once at import and afterwards blitted at frame-varying offsets,
gradients are one precomputed row repeated, scrolls are slice rotations, and
fills are slice assignments. Every lane costs O(rows touched). Playback is then
bounded by `PutImage` and by the encoder, which is where the stress belongs.

The canonical buffer is BGRX with the pad byte zeroed, which is what
`scene_player._to_zpixmap` hands X, so the player converts nothing per frame.
`to_rgb()` derives the comparison form, once per test run.

## The player

`scene_player.py` gains a mode. `v` enters video mode from any scene, and any
scene key leaves. The video advances to L on its own and holds, with the ticker
still running.

`run()` blocks in `display.next_event()`, which cannot drive a free-running
loop. Video mode polls `pending_events()` and paints between events instead.

**The video is paced, and that is what sets the stress.** Left to run flat out
the generator reaches about 800 frames a second, and the server samples a small
fraction of them: the first working run drew all 2000 frames in three seconds
and the decoder saw 534 rectangles. Paced to 60 frames a second the same 2000
frames take 33 seconds and the decoder sees 5301 rectangles and 27.9 MB of
pixels, ten times the work.

The rate the server sustains is the same 183 rectangles a second either way.
Frames drawn faster than that are drawn into a void, so stress scales with L
and not with the frame rate, and a deeper soak is a larger L rather than a
faster player.

## Driving

One `vncdo` process, and therefore one connection and one zlib stream, for the
whole run:

    vncdo --incremental-refreshes SERVER \
      key v \
      expect first.png \
      rstable 2.0 0 8 256 184 \
      capture out.png

**`pause` cannot drive a soak.** `VNCDoToolClient.pause` is a bare
`reactor.callLater`. RFB is client-pull, so a client that sends no
FramebufferUpdateRequest receives nothing, and `pause 20` watches twenty
seconds of video arrive nowhere. `_StableWatch` is the loop that does pull,
re-requesting incrementally after every update it decodes, so `rstable` is both
the pump and the detector for the video having stopped. The soak needs no new
command.

**`--incremental-refreshes` is required, not a tuning knob.** `captureScreen`
defaults to `refreshScreen(incremental=False)`, which asks the server for the
whole screen. That is the right default for `capture` generally, and fatal
here: the accumulated framebuffer is the test subject, and a full repaint
replaces it with one the server drew fresh. The repaint is decoded by the same
decoder, but it is a single update with no history behind it, so a decoder that
handles a fresh full-screen rectangle and mishandles the five-thousandth
incremental one still produces a clean final screen.

**The ticker is what lets the capture finish.** An incremental request on a
screen that has genuinely stopped may never be answered; rfbproto is explicit
that "there may be an indefinite period between the FramebufferUpdateRequest
and the FramebufferUpdate," which a server is free to take. `commitUpdate`
re-requests whenever an update
paints nothing, so the capture would block until the subprocess timeout. The
ticker keeps one 4x4 change always pending. Its box is masked out of the
comparison, since its phase at capture time is not a function of L.

**`expect` guards the start.** `rstable` starting before the player has
repainted would settle on the outgoing scene and return early. Waiting for
`frame(seed, 0)`, written to a temporary file, makes that a failure naming the
frame it waited for rather than a mismatch against `frame(seed, L)`. It is the
same guard `scene.vdo` uses between keys.

The `rstable` box is rows 8 to 191: every lane, and not the ticker.

## Comparison

Read the phase glyph. Anything but the terminal glyph means the video did not
finish, which is reported as itself rather than as a mismatch.

Then compare the capture against `frame(seed, L)` within
`pixelformat.channel_tolerance` for the negotiated format, the bound
[decoder-goldens.md](decoder-goldens.md) derives, with the ticker box masked.

A failure reports the phase reached, the lane the first differing pixel falls
in, its coordinates and both values, and writes the captured frame beside the
expected one.

## Failure diagnosis

A failing run is not reproducible from its own bytes: none are committed, and
the next run negotiates different rectangles. So the run records. `vnclog`
runs alongside, and its archive is deleted when the test passes and kept when
it does not, which gives `vncdo-replay --server` something to replay at a
viewer.

## Phasing

1. `video.py` with the lanes, retirement and `frame`, under unit test. The
   phase glyphs and the ticker in `scenes.py`. Video mode in the player.
   `make soak`, and one functional test against tigervnc at the default
   encoding and `bgrx8888`.
2. The encoding and pixel-format cross product, one case per pair through
   `load_tests`: the encodings are `test_encodings.EMITTED["tigervnc"]`, so
   the soak offers only what the server was measured to send. Each case
   compares within the format's per-channel `channel_tolerance`, which
   `assert_images_match` accepts as a triple for this.
3. The digest manifest.

`make soak` is manual, as `make goldens` is. Whether a short run belongs in CI
is decided once its runtime and its failure rate are known, and not before.

## Deferred

- **The deep soak**, a second key selecting a composition with a much larger L.
  The phase glyph is what tells the two apart in a capture. Deferred because
  one composition is enough to find out whether any of this holds.
- **A rectangle floor.** Nothing here catches a server coalescing so hard that
  the client reaches L in a handful of updates and the decoder is barely
  touched. `vncdo -v -v` names the encoding of every rectangle it receives, so
  parsing stderr for a count is the assertion that proves a run was stressful.
  It is the only check here that would, and it is deferred only because it is
  worth writing against a real run's numbers rather than a guess.
- **The digest manifest**: a `sha256` per frame of the canonical buffer for one
  fixed seed, about 20 KB for 300 frames, asserted by both interpreters. See
  Risks.
- **Larger geometries.** Every lane here is 256 pixels wide, and encoders
  choose differently at desktop sizes. Nothing is committed, so the cost is run
  time alone.

## Risks

- **The two interpreters disagree.** The player renders in the container and
  the oracle renders on the host, which is the property
  [decoder-goldens.md](decoder-goldens.md) avoided by committing the scene PNGs
  and which generative frames give up. A divergence reports as a whole-screen
  mismatch: unmistakable, and mislabelled as a decoder defect. The manifest is
  what labels it correctly, and until it lands the first comparison of a new
  run is read with this in mind.
- **Neither `rexpect` nor `rstable` has a timeout.** A decoder broken from the
  first rectangle never draws the patch `rexpect` waits for, and one corrupting
  a lane badly enough to keep it changing restarts `rstable`'s window every
  update. Both then run until `run_vncdo` reaps the subprocess, and the failure
  reads as a hang rather than as a mismatch. Observed, not predicted: inverting
  every Basic rectangle from the first hung the run. The containment is the
  test's own timeout, which is why it is minutes rather than tens of them.
- **The server may not keep up.** Heavy coalescing turns many frames into one
  update. That is a case worth having rather than a defect, but it means
  elapsed time says nothing about how many updates a run decoded. A rectangle
  floor, deferred for now, is what would.
