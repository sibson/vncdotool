# What `expect` Compares: Design

Status: built. `docs/commands.md` (`expect`) says what a script writes. What a
`jpeg-lossy` fixture records is in [decoder-goldens.md](decoder-goldens.md).

## Problem

`expect FILE FUZZ` blocks a script until the screen matches FILE. The comparison
has to see a small change on a large screen, and has to let a script leave out
the parts of the screen that never repeat.

A reference captured through vncdo comes back exactly. TigerVNC, x11vnc and
wayvnc, five pictures each, and a 1080p Firefox desktop on TigerVNC, captured,
switched away from and back to:

| mode | fresh full capture | fuzz a live `expect` needed |
|---|---|---|
| 32-bit | exact | 0 |
| `--pixel-format rgb565` | exact | 0 |
| `--jpeg-quality 9` | exact | up to 8 |
| `--jpeg-quality 5` | exact | up to 64 |
| `--jpeg-quality 0` | exact | up to 128 |

So the default is exact in every pixel format. JPEG is the exception because a
capture fetches the whole screen while `expect` patches in the parts that
changed, and those compress differently. The pictures were still and the network
local, and wayvnc did not seem to use JPEG for every one.

## The comparison

Per pixel, the perceived color difference in YIQ, from pixelmatch (Kotsarenko
& Ramos 2010):

    dY, dI, dQ  from the usual RGB -> YIQ matrix
    delta = 0.5053*dY^2 + 0.299*dI^2 + 0.1957*dQ^2

normalised by 35215, the largest delta two 8-bit pixels can produce, and scaled
to 0..255. Luma carries most of the weight, which is where a lossy encoder
spends least of its error budget and where the eye resolves most detail.

**A script writes a whole number.** The scale looks like a channel value and is
not one, so a percentage was considered; it buys nothing, because nothing
useful lives below 1. Shifting every pixel by one unit on every channel scores
0.97, and the tightest bound anyone needs under that is 0, which already means
exact. The score itself stays a float: a screen differing in one blue bit
scores 0.44, and rounding it would make `expect FILE 0` accept a screen that is
not the target.

The screen matches when **every** pixel is within the fuzz. Not a mean, not
a count: a mean cannot see a small change (a 16x16 patch moves the mean
absolute error by 0.73 while JPEG alone moves it by 1.45), and a count needs a
second threshold that absorbs the change along with the noise.

**Optionally low-pass first.** Both images through a box blur of radius R before
differencing. This is the only thing measured that survives a genuinely lossy
transport, and it is what os-autoinst does for the same reason (grayscale, then
a 3x3 Gaussian, in `ppmclibs/tinycv_impl.cc`).

Pillow computes all of it -- `ImageMath` over F-mode bands for the YIQ delta,
`ImageFilter.BoxBlur` for the low pass. No new dependency.

## Transparent pixels

`expect` keeps the reference as RGBA. A pixel with alpha 0 is not compared:
`imagematch.changed_box` copies the screen's own pixel there before it
differences or blurs, so nothing ignored bleeds into its neighbours through a
blur. Every reference goes through that copy, opaque ones too, for about
1.4 ms a comparison at 1920x1080. `stable` compares RGB frames and skips it.

- **Only alpha 0 counts.** A partly transparent pixel is compared by its color.
  Ignoring those too would forgive a soft-edged eraser, but an image saved with
  a uniform alpha of 254 would then match every screen. Compared, a soft edge
  over a clock times out, which the user sees.
- **A fully transparent reference is refused.** Screenshot tools that leave the
  unused fourth byte at zero write these, and it would match anything.
- **A shrunk reference needs no margin.** `Image.resize` with `BOX` gives each
  server pixel to the one shrunk pixel its centre falls in, so a server pixel
  that an erased edge runs through is either compared whole or ignored whole.
- **`NAME-actual.png` shows the whole region**, erased areas included: it is
  there to show what was on the screen.

## Text cursors

`expect` has no rule for a cursor, unlike
[`stable`](screen-stability.md#text-cursors). It compares after every update, so
a cursor blinking where the reference has one matches as soon as the blink
reaches the reference's phase.

The blinks left over are those where neither phase is the reference. For a block
that means the character under it is a different one, which is what `expect` must
report. For a bar it can also mean the reference caught macOS mid-fade, on a
shade that may not come round again. The box alone cannot tell that from a thin
letter such as `l` standing where the bar blinks. Erasing the cursor from the
reference covers it, and also a cursor that is somewhere else, or that has
stopped blinking in the other phase: nothing then tells it from content.

## What it costs

Per comparison, and `expect` runs one per framebuffer update:

| | 256x192 | 1920x1080 |
|---|---|---|
| histogram RMS | 0.09 ms | 3.2 ms |
| YIQ delta | 1.28 ms | 49.7 ms |
| YIQ delta, blurred | ~1.8 ms | ~68 ms |

50 ms per poll at 1080p is the cost of the float path. A per-channel RGB
maximum is 2.4 ms and, when it passes, the YIQ delta cannot fail -- so the
exact-match case, which is most of them, never enters the float path.

## Measurements

Worst accepted (a settled frame against its own scene) against best rejected (a
settled frame against the seven other scenes, plus every partially drawn frame
against the scene it was still drawing). Partial frames come from feeding each
step's bytes in 4 KB chunks and sampling the framebuffer between them; they are
the "do not unblock on a half-painted screen" case. Every candidate rejected
all of them, so blocking behaviour does not discriminate between metrics --
lossy tolerance does.

Captures are real wire bytes from tigervnc, `--jpeg-quality` as noted, compared
with the generated PNGs the server was shown. Those never went through VNC, so
the worst-accepted figures are higher than a captured reference would give:

| capture | histogram RMS | YIQ | YIQ + blur 2 |
|---|---|---|---|
| tight bgrx8888 | 0 / 25 | 0 / 127 | 0 / 87 |
| tight rgb565 | 4146 / 353 ✗ | 3 / 127 | 2 / 86 |
| tight JPEG level 9 | 274 / 178 ✗ | 2 / 127 | 1 / 87 |
| tight JPEG level 5 | 706 / 239 ✗ | **123 / 127** | 14 / 87 |
| tight JPEG level 0 | 1498 / 300 ✗ | **176 / 127** ✗ | 46 / 87 |

Unblurred YIQ is unusable below level 9: level 5 leaves a 3% margin and level 0
inverts. tigervnc drops to chroma subsampling at the lower levels, and chroma
error reaches 164 on saturated content -- more than YIQ's 3.5x chroma discount
absorbs. **Blur is not optional for a lossy transport.**

Blurred, one fuzz of 64 accepts every capture in the table (worst 46) and
rejects every wrong scene (best 86). Sensitivity survives it: a 2x2 pixel change
on a smooth screen reads 20 against a noise floor of 7.

## The surface

`expect` and `rexpect` keep their names and their arguments. Two options tune
them, alongside `--jpeg-quality` and the rest:

    --fuzz N   per-pixel bound, 0..255 [0]
    --blur R   box blur radius applied to both images [2 with
                      --jpeg-quality, 0 without]

**Asking for JPEG asks for the blur.** At the lower levels a lossy frame does
not match at any bound that still rejects a wrong screen. `--blur 0` turns
it back off for anyone who wants the strictness. Fuzz and blur are kept for
JPEG, and for references from another mode or tool. Two other answers for JPEG
are open: fetching the compared area afresh once the screen is quiet and then
matching exactly, or having `expect` require JPEG off.

**Fuzz, not tolerance.** `fuzz` is already the word in vncdo's own help text
(`expect FILE FUZZ`) and ImageMagick's for the same quantity, a per-pixel
color-distance allowance. `tolerance` is spoken for in this repository: it is
the RGB quantization triple in `pixelformat.channel_tolerance` and in a
fixture's `conditions.json`, a different number on a different scale, and
overloading it would leave `tolerance_kind` ambiguous.

The default fuzz is 0. A 32-bit reference against an rgb565 screen needs at
most 8: a channel tolerance of (7, 3, 7) admits a worst-case YIQ delta of 7.7.

`expect FILE FUZZ` keeps its optional third token, meaning that same bound and
**overriding `--fuzz` for that one command**. The option sets a run's
default; the token tunes one wait. One script can wait on a smooth login dialog
and then on a desktop playing video, which the option alone cannot express.

The Python API takes the same two as keyword arguments, each falling back to
the run's own setting:

    expectScreen(filename, fuzz=None, blur=None)
    expectRegion(filename, x, y, fuzz=None, blur=None)

Rejected: a deprecated alias for 1.x's `maxrms`. Accepting a root-mean-square
number under any spelling would mean keeping the histogram comparison.

## The level-5 fixture

`tigervnc-tight-jpeg5-bgrx8888` is what holds this comparison to a lossy
encoding. Level 9 is the one quality tigervnc encodes without chroma
subsampling, so a fixture captured there exercises none of what makes one hard.

Two independent captures of level 5, taken minutes apart from the same fleet,
produced identical separation figures across every candidate metric, so a
re-capture is a re-derivation, not a new experiment.

## Alternatives

**The root-mean-square difference of two histograms**, which 1.x used. It throws
away every spatial relationship before comparing. An 8x8 pixel patch changing on
a 256x192 screen moves it by 4.9, while re-encoding the same unchanged screen as
a high-quality JPEG moves it by 126. Under Measurements, no threshold accepts
every correct frame and rejects every wrong one at rgb565 or at any JPEG level.

**A per-channel RGB maximum**, one number. It works for the level-9 fixture
(worst correct 4, nearest wrong 180) and fails on level-5 bytes (229 against
180).

**Per-pixel threshold plus a count allowance**, as Playwright and pixelmatch do
(`threshold` with `maxDiffPixels`), and as ImageMagick does (`-fuzz` with the
`AE` metric, the only fuzz-affected one). The per-pixel half is what this design
takes, name included; what it rejects is the count allowance on top.

That
allowance survives every encoding measured, but it goes blind on noisy
content, because the count absorbing the compression noise absorbs a small
change with it. It suits whole-page screenshots over a lossless transport,
which is not this.

**A perceptual hash** (dhash, ImageMagick's `PHASH`). Cheap and robust to
compression, blind to changes below roughly 32x32 pixels, and it already
overlaps on the rgb565 fixture -- 5 for a correct frame against 3 for a wrong
one.

**Template matching against a region**, as os-autoinst and SikuliX both do:
match a needle somewhere in a search window rather than the whole screen. That
is `rexpect`'s job and this design leaves it alone, but the prior art is a
reminder that whole-screen matching is the unusual choice, and that a
whole-screen aggregate is where sensitivity goes to die.
