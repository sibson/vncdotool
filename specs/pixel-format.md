# Pixel Format: Design

`vncdotool/pixelformat.py` resolves any byte-aligned truecolor `PixelFormat`
to a Pillow raw mode, gives the CPIXEL (ZRLE) and TPIXEL (Tight) widths, and
holds the registry of formats a user can request. This page owns that module
and the client's pixel-format negotiation;
[decoder-architecture.md](decoder-architecture.md) owns how decoders use it.

## Problem

A lookup table from whole `PixelFormat` values to raw modes covers only the
formats someone has met: a format outside it has no mode, and the only
recourse is to guess one to request, send `SetPixelFormat`, and assume it was
obeyed. A server that ignores the request keeps sending its own format,
decoded as the requested one: #90 and #275.

## Scope

Computing a Pillow mode from the format's fields, the CPIXEL and TPIXEL
rules, and three requestable formats (`bgrx8888`, `rgbx8888`, `rgb565`).
Color map, and the layouts Pillow cannot unpack, wait for a server that
needs them.

## What servers actually send

ServerInit read off each running server, not from documentation. Tier 1 locally,
Tier 2 from run
[32386264566](https://github.com/sibson/vncdotool/actions/runs/32386264566),
which ran a probe test that has since been removed: this table is the record, and
nothing re-derives it. It goes stale when a runner image changes its display
depth, and `vncdo -v` against any server reprints both the native format and the
one requested.

| Server | ServerInit format | Wire | `raw_mode` reads it? |
|---|---|---|---|
| tigervnc, x11vnc, ultravnc, screen-sharing | 32 bpp, depth 24, LE, max 255, shifts 16/8/0 | BGRX | yes |
| libvncserver-example | 32 bpp, **depth 32**, LE, max 255, shifts 0/8/16 | RGBX | yes |
| vncev | 8 bpp, depth 8, **color-mapped** | index | **no** |

libvncserver's example programs are in the fleet because they are scriptable,
not because anyone runs them. **Every server anyone runs sends BGRX at 32 bpp,
depth 24, little-endian**, and neither Tier 2 job logged a `Requesting` line:
the client reads both natives without renegotiating.

Three consequences:

- **The mode is computed from the fields and ignores `depth`, which does not
  affect byte layout.** libvncserver-example's format is RGBX, differing from
  the common one only by declaring depth 32 (the historical quirk rfbproto
  warns about). A table keyed on the whole format misses it and renegotiates
  to a byte-identical format.
- **There is no version-3.889 special case** (requesting `BGR;16` for Apple
  Remote Desktop). It traced to PR #243 fixing issue #205, a generic 16bpp
  black-screen report with no confirmation the reporter's server was ARD or
  that `rgb565` was what fixed it. Measured Screen Sharing sends the same BGRX
  every other server does, readable by `raw_mode`. If an older ARD server
  genuinely needs a non-default format, that comes back as a measurement, not
  a guess kept on file.
- **One dominant native is not a safe assumption**, which is why the mode is
  computed rather than looked up.

## Decoders emit what they were sent

A decoder returns bytes in the layout it produced them, tagged with the
`PixelFormat` describing that layout. `client.py` resolves the tag with
`raw_mode()` and materializes each rectangle with one `Image.frombytes(...,
"raw", mode)`. Raw, RRE, CoRRE, Hextile and ZRLE tag the negotiated format;
Tight's JPEG and TPIXEL tag 24 bpp RGB (`TPIXEL_FORMAT`). Color map, once
built, would tag the color-mapped format and resolve indices through the
palette the client holds.

The tag is a `PixelFormat` and not a Pillow mode string so that decoders speak
only RFB: they implement a specification written in shifts and maxima, and
naming `BGRX` there would put the rendering library inside code that has no
other reason to know it exists. Pillow stays in `client.py` and in `raw_mode`,
which is also the single place to change if the unsupported layouts below
ever need a converter. A decoder unit test asserts bytes and a `PixelFormat`,
with no Pillow in it (R2).

The one artefact: JPEG and TPIXEL tag a 24 bpp format, which the specification
does not permit on the wire. Internally that is the honest description of three
packed bytes, and the negotiation registry still refuses to ask a server for it.

Converting inside each decoder to one canonical layout was rejected. It materializes every rectangle twice (bytes, image, bytes, image, for
~1.2 ms per 1080p frame of copying) and forces JPEG, TPIXEL, and color map to
produce a layout that then has to be undone.

Tagging means **a decoder never interprets a pixel**. A background color, a
Hextile foreground, a ZRLE palette entry are opaque `bypp`-sized byte strings,
and a fill is one repeated. No shifts, no masks, no endianness in any decoder,
so that class of bug cannot be written: ZRLE widens a CPIXEL by placing its
three bytes at `cpixel_offset` in an otherwise zero PIXEL, never by reading
channel values.

R3 moves with it: stated over the framebuffer, not decoder output, and checked
by each golden fixture decoding to its scene PNG at the format it was captured
at.

## Surface

```python
class PixelFormat: ...                                   # RFC 6143 §7.4

def raw_mode(pixel_format: PixelFormat) -> str: ...      # raises UnsupportedPixelFormat
def cpixel_bytes(pixel_format: PixelFormat) -> int: ...  # 3 or bypp
def cpixel_offset(pixel_format: PixelFormat) -> int: ... # 0 or bypp - 3
def tpixel_bytes(pixel_format: PixelFormat) -> int: ...  # 3 or bypp
def channel_tolerance(pf: PixelFormat) -> tuple[int, int, int]:  # 8-bit error per channel

TPIXEL_FORMAT: PixelFormat                               # 24 bpp, bytes R, G, B
PIXEL_FORMATS: dict[str, PixelFormat]                    # the requestable names
```

`raw_mode` ignores `depth`: it does not affect where the channels sit.
`cpixel_bytes` must obey it, since the encoder used the same declaration.

`UnsupportedPixelFormat` rather than a guess, though under the policy below a
caller only reaches it when a server ignores what was requested.

**CPIXEL** (RFC 6143 §7.7.5) is three bytes when true color, 32 bpp, depth ≤ 24
and every color bit sits in either the low or the high three bytes; which
placement is a function of the shifts. rfbproto adds a tie-break the RFC omits:
at depth ≤ 16 both placements fit, and the low three bytes are sent.

Placement is in value space and `cpixel_offset` is in byte space, so big-endian
reverses which end of the pixel they sit at. Slicing at the wrong end takes the
pad byte and drops a channel.

**TPIXEL** is narrower and fixed (32 bpp, depth exactly 24, all channels
exactly 8 bits, bytes red, green, blue). At an eligible format a Tight Fill or
Basic rectangle tags `TPIXEL_FORMAT`; at any other it is a full PIXEL and tags
the negotiated format. A JPEG rectangle tags `TPIXEL_FORMAT` whatever was
negotiated.

## What Pillow can unpack

Probed by feeding known words through each mode:

| Negotiated layout | Pillow raw mode |
|---|---|
| 32 bpp, 8-bit channels, any order or endianness | `RGBX` `BGRX` `XRGB` `XBGR` |
| 24 bpp packed, either order | `RGB` `BGR` |
| 16 bpp 565 and 555, either order, **little-endian** | `BGR;16` `RGB;16` `BGR;15` `RGB;15` |
| 16 bpp 444, **blue-high only**, little-endian | `RGB;4B` |

`rgb565` is `BGR;16`: `0x00F8` little-endian yields `(255, 0, 0)`, so it is
red-in-the-high-bits 565, matching `PixelFormat(16, 16, False, True, 31, 63, 31,
11, 5, 0)`, the `rgb565` entry of `PIXEL_FORMATS`.

Five layouts fall outside: **big-endian 16 bpp** (big-endian 32 bpp is another
byte permutation, covered); **channel widths outside 8/8/8, 5/6/5, 5/5/5,
4/4/4**; **non-byte-aligned shifts at 32 bpp**; **444 with red in the high
nibble**, since Pillow has `RGB;4B` and no mirror of it; and **color-mapped**,
which is `P` plus `putpalette` rather than a raw mode.

None needs a converter, because none is reachable while a server honours
`SetPixelFormat`: an unreadable native means requesting `bgrx8888`. A converter
is for a server that sends an exotic native *and* ignores the request, which no
capture has shown. Measured for whenever one does: a 2^16-entry lookup table
converts a 1080p frame in 23.7 ms, per-pixel Python in 160 ms.

## Negotiation

`VNCDoToolClient.setImageMode` runs from `vncConnectionMade`, before the first
`FramebufferUpdateRequest`. Required, not tidy: rfbproto states a client **must
not** have an outstanding request when it sends `SetPixelFormat`, since the next
update would be undecidable between formats. There is no acknowledgement and no
fence, so `--pixel-format` is connect-time only: a later switch needs the
request drained, or a `SyncNext` fence around it. The client answers fences
but offers the encoding only when `VNCDoToolFactory.fence` is set, which it is
not by default, and never sends one, so nothing yet drives that.

1. A format was requested (`--pixel-format NAME`, or
   `VNCDoToolFactory.pixel_format`): send it.
2. Otherwise, if `raw_mode` resolves the native: send nothing.
3. Otherwise: request `rgbx8888`.

The requested format's raw mode is resolved before `SetPixelFormat` goes out,
so one `raw_mode` cannot read becomes a protocol error rather than a server
sending pixels the client cannot decode. `setImageMode` also stores the
negotiated format's mode for `updateCursor`; rectangles resolve their mode
per `Paste` through `_rawModeFor`.

Sending nothing is both the default and, for every measured server, the whole
policy. rfbproto is explicit that absent a `SetPixelFormat` the server sends its
ServerInit format, and that servers **must support** the message while clients
need not send one. #90 and #275 are servers that keep sending native after being
asked otherwise; a client that never asked cannot be bitten by them. Step 3 has
no measured caller.

Nothing detects a server ignoring the request: the protocol offers no way. What
changes is that an unreadable native is a diagnosed error rather than a silent
guess.

A color-mapped request leaves the map empty until `SetColourMapEntries`
arrives, whatever the server set before; that lands with the color-map slice.

## Command line

    vncdo --pixel-format rgb565 capture screen.png

Names from a registry, not a ten-field tuple: `bgrx8888`, `rgbx8888`, `rgb565`.
Channel order as the bytes arrive, per-channel widths, `x` for a pad byte,
naming the pad because it distinguishes the 32 bpp formats every server sends
from the 24 bpp ones the specification does not allow. Fixtures use the same
vocabulary, which is why `tigervnc-raw-rgb888` became `tigervnc-raw-bgrx8888`:
a fixture is named for the format it holds, never for how that format was
chosen.

Every requestable name is 8, 16, or 32 bpp, all the specification permits. The
24 bpp modes stay reachable by `raw_mode` and out of the registry: reading one
is tolerance for an out-of-spec server, never something vncdotool requests.

`api.connect` takes no pixel-format keyword: a library caller sets
`VNCDoToolFactory.pixel_format` to a `PixelFormat`, such as an entry of
`PIXEL_FORMATS`, through `factory_class`. `vnclog` gets no flag: the client
negotiates, the proxy records what it saw.

## Testing

**Unit.** `raw_mode` over a table of formats, including pairs differing only by
`depth` and only by endianness, plus `UnsupportedPixelFormat` for each uncovered
layout. Then, per mode, known bytes through `Image.frombytes` to
known RGB pixels: the mode string is a claim about Pillow, and that is the
claim that can be wrong. CPIXEL gets both placements, the depth ≤ 16 tie-break,
and the negative cases falling back to PIXEL width.

**Negotiation.** Mocked transport asserting the `SetPixelFormat` bytes, or their
absence, which is step 2 and the case a test would otherwise skip.

**Goldens.** A fixture's `conditions.json` names the format the capturing
client requested, and the replay requests it too; `tigervnc-tight-rgb565` is
the reduced-precision capture, compared at that format's
`channel_tolerance`.

**Functional.** `tests/functional/test_pixel_format.py` requests every
`PIXEL_FORMATS` entry from every scene server and holds the result to the
scene within the format's quantization; the full scene comparison runs at the
two 32 bpp formats only, since the scene player's key patch does not survive
5-bit quantization.

## Validated against the specs

C2. Read from a local rfbproto clone (`DEVELOP.md` says where) and RFC 6143.
- **Format fields** (rfbproto §ServerInit, RFC 6143 §7.4): bpp must be 8, 16 or
  32 and ≥ depth; big-endian is meaningless at 8 bpp; each max is 2^n - 1, each
  shift brings its channel to the least significant bit. Also that "some servers
  will send a *depth* identical to *bits-per-pixel* for historical reasons".
- **SetPixelFormat** (rfbproto §SetPixelFormat and §Client to Server Messages,
  RFC 6143 §7.5.1): optional for clients, mandatory for servers to support;
  absent it the ServerInit format applies; no acknowledgement; no outstanding
  `FramebufferUpdateRequest` when sent; color map empty immediately after.
- **CPIXEL** (rfbproto §ZRLE, RFC 6143 §7.7.5): the four conditions, both
  placements, the low-three-bytes tie-break at depth ≤ 16.
- **TPIXEL** (rfbproto §Tight): narrower, fixed RGB order.

Unverified: how a real server behaves when asked for a format it dislikes. No
document covers it; only a capture settles it.

## Deferred

- The four layouts Pillow cannot unpack, each waiting for a capture from a
  server that sends one and ignores `SetPixelFormat`.
- Color map: `P` plus a palette, and the `SetColourMapEntries` ordering
  described earlier. vncev is the server to build it against once a real one
  turns up behind it.
- A raw-tuple form of `--pixel-format`.

## Risks

- A tolerance wide enough for 5-bit quantization can hide a real defect, and
  nothing compensates: a cross-format comparison does not, for the reason in
  [decoder-goldens.md](decoder-goldens.md). What hides is narrower than the
  whole class: a channel swap moves a colored pixel much further than 255/31,
  so the tolerant comparison still fails on it, and what survives is a shift or
  rounding error smaller than one quantization step. Measured against the
  captured `tigervnc-tight-rgb565`: swapping the decoder's red and blue fails
  it on the first pixel of the first step, as does forcing TPIXEL to three
  bytes at a 16 bpp format.
- Tagging moves the trust from decoder arithmetic to Pillow's mode strings. A
  mode meaning something other than expected decodes silently wrong, where a
  bad shift would at least be visible on inspection, hence unit tests
  asserting Pillow's behaviour per mode, not only which mode was picked.
- Dropping the version-3.889 special case rests on one macOS version on a
  hosted runner. If an older ARD server announces something unreadable, it
  now gets a `SetPixelFormat` for `rgbx8888`, the correct fallback, untested
  against that server.
