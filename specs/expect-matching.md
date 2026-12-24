# What `expect` Compares: Design

`expect` compares through `vncdotool/imagematch.py`, pure Pillow with no
Twisted, so the client and the golden suite share one comparison and neither
reaches into the other. What a `jpeg-lossy` fixture records is in
[decoder-goldens.md](decoder-goldens.md).

## Why not histograms

`expect` once compared *histograms* and thresholded their root-mean-square
difference, which throws away every spatial relationship in the image before
deciding whether two images are the same. Two failures follow.

It cannot see a small change. An 8x8 pixel patch changing on a 256x192 screen
moves the histogram RMS by 4.9, while re-encoding the same unchanged screen as
a high-quality JPEG moves it by 126. Anything the encoding does swamps
everything the user is waiting for.

It has no usable threshold under a lossy encoding, and none under a reduced
pixel format either. Replaying the committed goldens, the worst correct match
and the nearest wrong scene are:

| fixture | worst correct | nearest wrong |
|---|---|---|
| tight, bgrx8888 | 0 | 25 |
| tight, rgb565 | **4146** | **353** |
| tight + JPEG level 9, bgrx8888 | **274** | **178** |

Two of the three overlap: no threshold accepts every correct frame and rejects
every wrong one.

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

Captures are real wire bytes from tigervnc, `--jpeg-quality` as noted:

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

    --fuzz N   per-pixel bound, 0..255 [derived from the format]
    --blur R   box blur radius applied to both images [2 with
                      --jpeg-quality, 0 without]

**Asking for JPEG asks for the blur.** A lossy frame does not match at any
bound that still rejects a wrong screen, so `--jpeg-quality` without a blur
would be a flag that quietly stops `expect` working. `--blur 0` turns
it back off for anyone who wants the strictness.

**Fuzz, not tolerance.** `fuzz` is already the word in vncdo's own help text
(`expect FILE FUZZ`) and ImageMagick's for the same quantity, a per-pixel
color-distance allowance. `tolerance` is spoken for in this repository: it is
the RGB quantization triple in `pixelformat.channel_tolerance` and in a
fixture's `conditions.json`, a different number on a different scale, and
overloading it would leave `tolerance_kind` ambiguous.

The default fuzz is computed from the negotiated pixel format, not chosen: a
format whose channel tolerance is (7, 3, 7) admits a worst-case YIQ delta of
7.7, so rgb565 defaults to 8 and an 8-bit-per-channel format to 0.

`expect FILE FUZZ` keeps its optional third token, meaning that same bound and
**overriding `--fuzz` for that one command**. The option sets a run's
default; the token tunes one wait. One script can wait on a smooth login dialog
and then on a desktop playing video, which the option alone cannot express.

`expect somescreen.png 0` -- the spelling in `docs/usage.md` and in every
script that copied it -- means "exact." A script passing a large RMS
number, from before 2.0, gets a lax match rather than the tight one it asked
for, since the scales differ. That breaking change was taken deliberately in a
major version.

The Python API takes the same two as keyword arguments, each falling back to
the run's own setting:

    expectScreen(filename, fuzz=None, blur=None)
    expectRegion(filename, x, y, fuzz=None, blur=None)

Rejected: a deprecated alias for `maxrms`, the keyword `fuzz` replaced. The
argument it named no longer exists, and accepting a root-mean-square number
under any spelling would mean keeping the histogram comparison.

## The level-5 fixture

Level 9 is the one quality tigervnc encodes without chroma subsampling, so a
fixture captured there exercises none of what makes a lossy encoding hard.
`tigervnc-tight-jpeg5-bgrx8888` holds the bytes the Measurements rest on, for
why histograms fail and why blur is not optional.

It records `{fuzz, blur}` rather than the RGB triple a `format-quantization`
fixture carries, because level-5 bytes miss the level-9 triple of `[8, 8, 8]`
by a wide margin: 229. Under blurred YIQ the same fixture reads 14 against a
nearest wrong scene of 87.

Two independent captures of level 5, taken minutes apart from the same fleet,
produced identical separation figures across every candidate metric -- the
encoder is deterministic enough that a re-capture is a re-derivation, not a new
experiment.

`tests/goldens/scene.vdo` gives its `expect` lines no number: a token beats the
option, so a `0` there would demand an exact match and time a lossy capture out.
Without it a lossless capture still gets exactness from its pixel format, and an
rgb565 capture the step its 5-bit red cannot express.

## Alternatives

**A per-channel RGB maximum with a caller-supplied bound**, the smallest
change: one number, no color model. It works for the committed level-9 fixture (worst correct 4, nearest
wrong 180) and fails on real level-5 bytes (229 against 180).

**Per-pixel threshold plus a count allowance**, as Playwright and pixelmatch do
(`threshold` with `maxDiffPixels`), and as ImageMagick does (`-fuzz` with the
`AE` metric, the only fuzz-affected one). The per-pixel half is what this design
takes, name included; what it rejects is the count allowance on top. That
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
