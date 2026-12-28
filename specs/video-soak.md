# Video Soak: Design

Status: built, except for the Deferred items. `make soak` runs every encoding
tigervnc emits against every pixel format, fifteen cases at about 36 seconds
each. Extends the scene player of [decoder-goldens.md](decoder-goldens.md) and
depends on the polling loop of [screen-stability.md](screen-stability.md).

`make soak` is manual, as `make goldens` is. The cases live in
`tests/functional/video_soak.py`, a name that `make functional-test` and CI do
not collect. `make soak UNITTEST_ARGS="-k zrle_rgb565"` runs one of them.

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
changing, which `stableRegion` already detects.

L is a constant in `video.py`, read by the player in the container and the
oracle on the host from the same source. It is 2000, about 33 seconds of
playback. Making it larger is the deep soak, see
Deferred.

## The mark

**The phase glyph** is the scene player's patch, stamped through
`stamp_patch` and read through `read_patch`, moved from the center into the
marks lane. It holds a glyph for the retirement phase the video has reached:
`0`, `s`, `d`, `x` and `g` in order, then `f` once it holds at L.
One mark answers three questions: that video mode started at all, how far a
failing run got, and whether it finished.

A five-digit frame ordinal does not fit. At the established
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
| 0-39 | marks | the phase glyph | not content |
| 40-87 | scroll | shifts k pixels a frame, k in 1, 16, 64 across sub-lanes | hextile's 16-pixel and ZRLE's 64-pixel tile grids, which k=1 forces every tile across and k=16 and k=64 land exactly on |
| 88-127 | palette | a grid of flat cells recoloured each frame from a palette whose *size* cycles 1, 2, 4, 16, 17, 256 | RRE subrectangle lists; ZRLE's packed-palette branches and the 16-to-17 cliff into raw; Tight's palette filter |
| 128-159 | gradient | a smooth ramp, phase swept | ZRLE's raw-tile fallback; quantization under reduced-depth formats |
| 160-175 | noise | a 64x64 tile blitted at moving offsets | raw fallback; the worst case for zlib; bandwidth |
| 176-191 | confetti | rectangles of 4 to 12 pixels that appear and vanish at hashed positions | many-rectangle updates; decode ordering; how far the server coalesces under load |

Nothing here reaches Tight's gradient filter, which the decoder rejects with a
`DecodeError`, or CopyRect, which no case offers the server.

The phase glyph has a lane to itself because a change of phase repaints it. A
glyph inside a content lane would repaint that lane after it froze.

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
[decoder-goldens.md](decoder-goldens.md) sets. Inverting Tight's Basic
rectangles 300 through 1200 leaves 12288 wrong pixels in the scroll lane, whose
freeze falls inside that window, and none anywhere else. Inverting 2000 through
3300 instead damages the gradient and noise lanes alone. A defect confined to an
early stretch of the stream is still legible at the end, and the lane it lands
in says when it happened.

Freezing is permanent within a run. Thawing a lane would repaint it, with the
same effect.

Freezes are staggered across L at 0.25, 0.45, 0.6, 0.8 and 1.0, and the phase
glyph names which of those the run has passed.

**The last freeze is L itself.** Were it any earlier, the rest of the video
would move nothing. `stableRegion` cannot tell that from the end, so it would
settle early. Ending the video on its last freeze is what makes lanes
going quiet mean the video is over.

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

Pillow stays at the edges. `to_image` calls `Image.frombytes`, the test calls
`Image.open` on the capture, and `stamp_patch` draws the phase glyph. None of
those resample.

**Bulk operations, not per-pixel Python.** Hashing every one of 49152 pixels
costs around 500000 interpreter operations a frame, which caps playback near 5
to 20 frames a second and puts the bottleneck in the wrong place. So the noise
tile is hashed once, for the first frame, and afterwards blitted at
frame-varying offsets. Each scroll sub-lane's row is hashed once and rotated,
the gradient computes one row a frame and repeats it, and fills are slice
assignments. A frame takes about 0.5 ms on a laptop against the 16.7 ms between
frames, so the generator is not the bottleneck.

The canonical buffer is BGRX with the pad byte zeroed, which is what
`scene_player._to_zpixmap` hands X, so the player uploads it as it is.
`to_image()` turns it into the image the comparison takes.

## The player

`scene_player.py` has a video mode. `v` enters video mode from any scene, and any
scene key leaves. The video advances to L on its own and holds.

`run()` blocks in `display.next_event()`, which cannot drive a free-running
loop. Video mode polls `pending_events()` and paints between events instead.

**The player uploads only the lanes that changed.** X damages every row a
`PutImage` touches, changed or not, so uploading the whole frame would repaint
the frozen lanes and undo retirement. `advance` compares each lane with the
bytes last shown, which needs no second account of what moves when.

**The video is paced, and that is what sets the stress.** Left to run flat out,
the player shows all 2000 frames in about three seconds, the server samples a
small fraction of them, and the decoder sees 534 rectangles. Paced to 60 frames
a second the same 2000 frames take 33 seconds, and the decoder sees about 4500
Tight rectangles covering 35 million pixels.

Flat out, the server sent about 180 rectangles a second. Frames drawn faster
than it can send are drawn into a void, so stress scales with L and not with the
frame rate, and a deeper soak is a larger L rather than a faster player.

## Driving

One connection, and therefore one zlib stream, for the whole run. `play` in
`tests/functional/video_soak.py` drives it:

    client.keyPress("v")
    client.expectRegion(started, 115, 5)
    client.stableRegion(2.0, 0, 40, 256, 152)
    client.renderScreen().save(out)

**The soak drives the library, not `vncdo`.** `vncdo capture` asks the server
for the whole screen. That is right for a capture, and fatal here: the
accumulated framebuffer is the test subject, and a full repaint replaces it with
one the server drew fresh. The repaint is a single update with no history behind
it, so a decoder that handles a fresh full-screen rectangle and mishandles the
five-thousandth incremental one still produces a clean final screen.
`renderScreen` returns the framebuffer as it stands and asks the server for
nothing. Each case runs `play` in a subprocess, which contains a hang and gives
every case a reactor of its own.

**`pause` cannot drive a soak.** `VNCDoToolClient.pause` is a bare
`reactor.callLater`. RFB is client-pull, so a client that sends no
FramebufferUpdateRequest receives nothing, and a pause watches the video arrive
nowhere. `_StableWatch` is the loop that does pull, re-requesting incrementally
after every update it decodes, so `stableRegion` is both the pump and the
detector for the video having stopped.

**`expectRegion` guards the start.** `stableRegion` starting before the player
has repainted would settle on the outgoing scene and return early. So the drive
first waits for the opening phase glyph, cropped from `frame(seed, 0)` into a
temporary file. It waits for the glyph alone because the lanes have moved on by
the time a whole frame could be compared.

The `stableRegion` box is rows 40 to 191, every content lane.

## Comparison

Read the phase glyph. Anything but the terminal glyph means the video did not
finish, which is reported as itself rather than as a mismatch.

Then check that the encoding the case asked for arrived, since a server may
answer with Raw instead.

Then compare the capture against `frame(seed, L)` within
`pixelformat.channel_tolerance` for the negotiated format, the bound
[decoder-goldens.md](decoder-goldens.md) derives.
`assert_images_match` writes the capture, the expected frame, and their
difference on a mismatch. The lane the damage falls in dates the defect.

## Deferred

- **Recording a failing run.** The next run negotiates different rectangles, so
  a failure cannot be replayed from its bytes. Running `vnclog` alongside and
  keeping its archive when the test fails would give `vncdo-replay` something
  to replay.
- **A short run in CI**, to be decided from the soak's runtime and failure rate.
- **The deep soak**, a second key selecting a composition with a much larger L.
  The phase glyph is what tells the two apart in a capture. Deferred because
  one composition is enough to find out whether any of this holds.
- **A rectangle floor.** Nothing here catches a server coalescing so hard that
  the client reaches L in a handful of updates and the decoder is barely
  touched. The debug log names the encoding of every rectangle received, so
  counting those lines is the assertion that proves a run was stressful.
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
- **A badly broken decoder fails as a timeout, not as a mismatch.** One broken
  from the first rectangle never draws the patch `expectRegion` waits for.
  Inverting every Basic rectangle from the first did exactly this. No picture is
  written, and the message names the wait that expired.
- **The server may not keep up.** Heavy coalescing turns many frames into one
  update. That is a case worth having rather than a defect, but it means
  elapsed time says nothing about how many updates a run decoded. A rectangle
  floor, deferred for now, is what would.
