# Pluggable Decoders

`vncdotool/rfb.py` is 1229 lines and roughly half of it decodes encodings. Every
encoding added makes that worse, and Tight is the one users ask for (#264).
This document proposes an architecture that moves decoders out of `rfb.py`,
makes each one testable, and lays out the order to build it in.

## Only Raw works today

`VNCDoToolClient.vncConnectionMade` offers the server `[RAW]` plus the pseudo-encodings, there is no
command-line flag to change that (#167, #168), and a server may only use an encoding the
client asked for. So CopyRect, RRE, CoRRE, Hextile and ZRLE are unreachable in
normal use. They are compiled, not run.

This shapes everything below:

- The migration is far lower risk than the file size suggests. Only Raw and the
  pseudo-encodings have behaviour worth preserving.
- Their known defects (CoRRE's missing `f` prefix and `sz`/`end` loop bound,
  CopyRect's docstring-only `copyRectangle` stub, ZRLE's hardcoded pixel layout)
  cost users nothing today and fixing them in isolation wins nothing. The win
  arrives only when an encoding becomes selectable.
- Therefore selectable encodings, not bug fixes, is the milestone that makes
  this work user-visible.

## The problem is not file size

Decoders are continuation-passing state machines. `expect(handler, size, *args)`
parks a callback until N bytes arrive, so a decoder needing bytes in several
steps splits across several methods and threads its state through every hop as
arguments. Hextile is six mutually recursive `_handleDecodeHextile*` methods
passing `(bg, color, x, y, width, height, tx, ty)` between them.

The consequence is that a decoder cannot be driven without an `RFBClient` and a
working `expect`, so nothing gets tested, so the preceding unreachable code
rotted undisturbed. Splitting the file without changing the interface preserves all of
that. The interface is the design decision; file layout follows.

## Requirements

Stated independently of how. Each design decision should trace to one.

**Functional**

- **R1** Adding an encoding touches new files plus one registry entry; `rfb.py`
  is unchanged. This is the motivating requirement.
- **R2** Every decoder is unit-testable with no reactor, no transport, no
  server, and no `RFBClient`.
- **R3** The framebuffer a client sees does not depend on the pixel format the
  server negotiated. Stated over the framebuffer rather than over decoder
  output, because decoders emit the layout they were sent and name it; the
  format-independence is the client's paste, and what checks it is each golden
  fixture decoding to its scene PNG at the format it was captured at. Servers
  that ignore `SetPixelFormat` cause #90
  and #275.
- **R4** The user can choose which encodings are offered (#167, #168). Without
  this, every encoding except Raw is dead code and none of it can be tested
  end-to-end.
- **R5** Raw and the pseudo-encodings, the only paths in live use, behave
  exactly as they do today. The other encodings are carried across as-is,
  bug-for-bug, with no claim that they work; they are not in use, so there is no
  behaviour to regress.
- **R6** Malformed, oversized or unsupported input produces a diagnosed error
  and a closed connection, never an indefinite wait and never an unhandled
  `MemoryError` (#322, #284, #262, #146).
- **R7** Per-connection decoder state is isolated per connection and reset on
  reconnect, and rectangles are decoded strictly in order. RFC 6143 §7.7.6: "A
  single zlib 'stream' object is used for a given RFB protocol connection, so
  that ZRLE rectangles must be encoded and decoded strictly in order." The
  ordering half permanently rules out decoding rectangles concurrently.

**Non-functional**

- **N1** Raw's render time does not regress, measured. Raw is the only valid
  before-and-after baseline, being the only encoding in use.
- **N2** Each encoding added after Raw demonstrates fewer bytes over the wire
  than Raw on the content class it is designed for. The qualifier is not a
  hedge: RRE expands on dense detail and only wins on flat regions, so a flat
  "beats Raw everywhere" bar would fail an encoding that is working exactly as
  specified. Render time is recorded per encoding in `bench.jsonl` and must not
  regress against that encoding's own last measurement. It is not compared
  against Raw: the server picks the encoding, and every compressing one costs
  more than a blit by construction, so the only speed question left is whether
  vncdotool's implementation of it got slower.

**Inherited constraints**

- **C1** No unit test starts the Twisted reactor (`CLAUDE.md`).
- **C2** Anything touching the wire is checked against RFC 6143 or rfbproto, not
  inferred from surrounding code (`CLAUDE.md`).
- **C3** `flake8 --count --statistics vncdotool tests` is clean.
- **C4** Every user-visible fix gets a `CHANGELOG.md` entry under
  `(UNRELEASED)`.
- **C5** Functional tests fail loudly rather than skipping when the fleet is
  down.

R2 and C1 are one requirement from two directions: today the prohibition is
discipline, and R2 makes it structural.

## Decoders are generators

A decoder yields the number of bytes it wants and receives them back:

```python
class RawDecoder:
    def decode(self, target: RectBuffer, pf: PixelFormat) -> Iterator[int]:
        data = yield target.width * target.height * pf.bypp
        target.blit(0, 0, target.width, target.height, data)
```

`RFBClient` keeps one adapter, the pump, that drives the generator against
`expect`: send it bytes, take the yielded count, park with `expect`, repeat until
`StopIteration`.

Hextile and ZRLE become nested loops rather than callback chains. A unit test is
bytes in, buffer out: no Twisted, no transport, no reactor. The per-rectangle
cost is one generator plus a few `send()` calls, not per-pixel; Raw stays a
single yield.

Byte-starvation stops being a decoder concern entirely. The pump satisfies each
yielded count in full before resuming, so a decoder never observes a partial
buffer and cannot get segmentation wrong. That is a property of the pump, tested
once at the pump, not a per-decoder obligation.

Two alternatives rejected. Keeping continuation-passing and merely moving methods
into decoder classes is a file split dressed as an architecture: the tangle
survives and decoders still reach into `client.bypp`, `client._zlib_stream` and
`client._doConnection`. Handing a decoder the whole buffer and letting it raise
`NeedMoreData(n)` to be re-run works until zlib: ZRLE and Tight streams live for
the whole connection and cannot be replayed.

## Four decoder base classes, one entry point

Not every encoding produces pixels. A decoder subclasses whichever of these
describes what it produces, and overrides that base class' one method:

| Base class | Produces | Method it overrides | Encodings |
|---|---|---|---|
| `PixelDecoder` | fills a `RectBuffer` the pump allocates and pastes | `decodePixels` | RRE, CoRRE, Hextile, ZRLE, and Raw, which skips the buffer (see below) |
| `WholeRectDecoder` | the whole rectangle, in its own pixel format | `decodeRect` | Tight |
| `ClientDecoder` | calls `copyRectangle` or `updateCursor` | `decodeForClient` | CopyRect, Cursor |
| `ControlDecoder` | a side effect, and no screen change | `decodeForControl` | DesktopSize, QEMU extended key |

They are nominal base classes under one `Decoder`, which defines only `decode`
and `encodingsOffered`; each base declares its own hook, since nothing but that
base's `decode` calls it. Structural typing cannot express this: they take different arguments but
`Protocol` matching compares method names, so every `PixelDecoder` satisfies
`ClientDecoder` and the pump would have to guess from the methods an object
carries.

`LastRect` is still on `rfb.py`'s own path: it mutates the rectangle loop
counter, which is the pump's own state rather than anything a decoder produces.

Each decoder class also names the encoding-type it decodes (RFC 6143 §7.6.1) as
`ENCODING`, and the registry is built from a list of classes rather than a
hand-written mapping, so a key cannot drift from the class it points at.

### One pump path, whatever the decoder produces

What the four differ in is what the pump feeds the generator and what it does
with the result, not how the bytes are pumped. So each base class implements
`decode(client, rect, pixel_format)`, the one entry point the pump calls, in
terms of the method its subclasses override, and returns an `Outcome`: whether
the rectangle counts as a screen change, and the `Paste` (pixels and the format
they are in) the pump is left to make, or none. Pixels the pump cannot size
would be a rectangle recorded but never painted, so the two travel as one value
rather than as two fields that can disagree. A rectangle costs one dict lookup
and one call; the pump asks nothing about the class it holds.

That is what makes an encoding whose framing is new cost no `rfb.py` edit. The
earlier design gave each base class its own pump method and picked between them
with an `isinstance` chain at connect time, so `WholeRectDecoder`, a decoder
that hands over its own bytes in its own format, could not be added without one
(specs/tight-encoding.md, R1).

Decoders import nothing from `rfb.py`: driving generators, advancing the
connection and turning a failure into a disconnect stay with the pump. What a
decoder is handed is the client, and what it may ask of it is the vocabulary the
codebase already uses: `updateRectangle`, `copyRectangle`, `updateCursor`,
`updateDesktopSize`, plus `rectBuffer` and `requireFits`, which are the two
things only the pump can answer: a rectangle-sized buffer, reused across
rectangles, and whether a rectangle fits the framebuffer at all. Both raise
`DecodeError` rather than reporting a failure the caller has to check, so the
pump has one place that stops the connection on a bad rectangle.

There is no separate sink object.

CopyRect reads four bytes and no pixel data; it is a framebuffer-to-framebuffer
blit needing the screen, not a rect buffer. Cursor produces an image and a mask,
not a framebuffer rectangle. Collapsing either into "fills a buffer" would mean
inventing a fake buffer or reading the framebuffer back.

Cursor is otherwise an ordinary decoder. Its payload is `width * height` pixel
values followed by a bitmask of left-to-right, top-to-bottom scanlines, each
padded to a whole number of bytes (`floor((width + 7) / 8)`) with the most
significant bit of each byte representing the leftmost pixel and a 1-bit meaning
the corresponding cursor pixel is valid.

The genuine special case is `LastRect`, which mutates the rectangle loop
counter. DesktopSize and the QEMU extended key encoding are `ControlDecoder`s:
they consume no payload and return an `Outcome` that records no screen change,
which is why the QEMU one leaves nothing in `rectanglePos` to remove.

### A decoder can opt out of the buffer entirely

Raw writes its rectangle in one piece, in order, in one read, so it overrides
`decode` rather than `decodePixels`: it reads `width * height * bypp` bytes and
returns them as its outcome, never touching a buffer it would only copy back
out. Nothing in the pump knows this; the shortcut is Raw's own.

The dimension check malformed input must still get (R6) therefore cannot live in
buffer allocation alone. `requireFits` is that check, and a decoder that skips
the buffer calls it itself. See Benchmark below (N1) for the measurement that
motivated the shortcut.

## Pixel format is shared, not per-decoder

Almost nothing about pixel format varies between decoders, so it lives once in
`vncdotool/pixelformat.py`: the negotiated PIXEL width and its Pillow raw mode,
CPIXEL's three-byte rule and its two placements (RFC 6143 §7.7.5), TPIXEL's
narrower and differently ordered one (rfbproto §Tight), and color-map
indirection. [pixel-format.md](pixel-format.md) is the design.

ZRLE's `cpixel()` in `rfb.py` gets both CPIXEL cases wrong in one line: `next(i), next(i),
next(i)` implements the low placement, silently mis-decodes the high one, and
appends a fabricated fourth byte.

What varies per decoder is pixel *layout in the stream*: palettes, RLE runs,
subrect coordinates. That is decoding, not formatting.

### Decoders emit the bytes they were sent, and say what they are

A decoder returns pixel bytes in whatever layout it produced them, tagged with
the `PixelFormat` that describes it. `client.py` resolves that to a Pillow raw
mode and materializes each rectangle with one `Image.frombytes(..., "raw",
mode)`. Most decoders tag the negotiated format; Tight's JPEG and TPIXEL tag
24 bpp RGB, a color-mapped decoder tags the color-mapped format.

The tag is a `PixelFormat`, not a Pillow mode string: decoders implement a
specification written in shifts and maxima, so Pillow stays in `client.py` and
in `pixelformat.raw_mode`, and a decoder unit test needs no rendering library
(R2).

So a decoder never interprets a pixel. A background color, a Hextile
foreground, a ZRLE palette entry are opaque `bypp`-sized byte strings and a fill
is one repeated: no shifts, no masks, no endianness, so that class of bug
cannot be written. `client.PF2IM` goes with it: a computed raw
mode covers every layout Pillow can unpack, which is the bound this accepts.

[pixel-format.md](pixel-format.md) has the module, the coverage, and what
happens for a layout Pillow cannot unpack. Pixel format still comes early in the
build order: every decoder's output contract depends on it.

Cursor keeps its `(image, mask)` shape rather than folding the mask into alpha.
Folding would move bit-unpacking and interleaving into the decoder to save
`client.py` one attribute.

## One paste per rectangle

Decoders fill a rect-sized buffer and the pump makes a single `updateRectangle`
call, rather than one call per tile.

Today each tile becomes an `Image.frombytes` plus a `screen.paste`: for a
1920x1080 update that is roughly 8,100 PIL round-trips for Hextile's 16x16 tiles
and 510 for ZRLE's 64x64 tiles. Single paste makes both one. The replacement cost
is stride arithmetic concentrated in one shared helper:

```python
class RectBuffer:
    def blit(self, x, y, w, h, pixels) -> None: ...
    def fill(self, x, y, w, h, color) -> None: ...
```

The readability gain is larger than the code saved. **Decoders stop seeing screen
coordinates.** ZRLE's tile walk currently carries `tx`/`ty` in absolute screen
space and wraps with `tx += 64; if tx >= x + width: tx = x; ty += 64`; every tile
decoder repeats a variant and each is its own off-by-one opportunity. Against a
rect buffer the coordinates are rect-local and only the pump knows where the
rectangle lands.

Tests improve correspondingly: one expected byte array replaces an ordered log of
callbacks with absolute coordinates, which is a test that breaks when tile
iteration order changes even though the rendered result is identical.

The buffer is `w*h*bypp`, 8.3 MB for full-screen 1080p at the 32 bpp every
measured server sends, and is sized from
server-declared dimensions, so the pump validates those against
`MAX_DESKTOP_SIZE` before allocating. That is R6, not a separate concern: an
unhandled `MemoryError` is as undiagnosed a failure as an indefinite wait. The
pump owns the buffer and reuses a high-water-mark allocation across rectangles;
the client must not retain it, which `Image.frombytes` satisfies by copying.

Nothing paints until a rectangle completes. vncdotool has no live viewer, so this
costs nothing today.

## Errors, not hangs

The protocol layer's response to malformed data is to wait forever (#322, #284,
#262, #146). The pump gives one place to catch a `DecodeError` and turn it into a
diagnosed disconnect. This is a larger user-facing win than the split itself.

### Bounding what a server declares

R6 also means a server cannot make the client buffer or allocate in
proportion to a number it chose. Two kinds of bound do that, and only one of
them can live in a base class.

**Rectangle dimensions are checked by the base.** Every base class whose
rectangle fields are a width and a height calls `requireFits` before the
decoder runs: `PixelDecoder` through `rectBuffer`, `WholeRectDecoder` and
`ClientDecoder` in `decode`, and Raw, which overrides `decode`, itself.
Anything a decoder then sizes from the rectangle (Raw's read, Tight's Fill,
a cursor's pixels and mask) is bounded by the framebuffer without the decoder
doing anything. `ControlDecoder` and `ExtendedDesktopSizeDecoder` are
exempt: their fields are a new desktop size, a hotspot, or a reason code, not
a rectangle that must fit the current framebuffer.

**Everything else is per-decoder**, checked before the read or the
allocation it would size:

| Decoder | Server-declared count | Bound |
|---|---|---|
| RRE, CoRRE | U32 subrectangle count | at most `width * height` |
| Hextile | U8 subrectangle count, raw tile | 255, and a 16x16 tile |
| ZRLE | U32 compressed length | the deflate bound of the tile data a rectangle can need |
| ZRLE | inflated size | `max_length` to `decompress`, at that same ceiling |
| ZRLE | RLE run length | the pixels left in the tile, before the run is expanded |
| ZRLE | palette size | 127 (16 packed) |
| Tight | compressed and JPEG length | the 22-bit compact length, 4 MiB |
| Tight | inflated size | exactly `height * row_size`, through `_decompress` |
| Tight | JPEG image size | the rectangle's, read from the header before decoding |
| Tight | palette size | 256 |
| ExtendedDesktopSize | U8 screen count | 255 screens of 16 bytes |

A yield cap in the pump was considered and rejected. A ceiling derived from
`width * height * bypp` is wrong for half the decoders: RRE legitimately reads
`count * (bypp + 8)`, a ZRLE block can exceed its pixels by the deflate
overhead, a 1x1 JPEG is hundreds of bytes, a cursor adds its mask, and
ExtendedDesktopSize's rectangle fields are not dimensions at all. So each
decoder would have to declare its own ceiling, which is as forgettable as the
check it replaces. And it would catch only reads: of the five unbounded cases
the audit that added this section found, a yield cap covers two (ZRLE's
declared length and the cursor's dimensions); a zlib bomb, an RLE run and a
JPEG header all allocate in memory after every read has been satisfied. It
would also cost a comparison and per-rectangle state on every yield, which on
Hextile is thirty per rectangle.

A shared bounded-inflate helper was rejected too. Tight knows the exact size a
block must inflate to and rejects any other; ZRLE knows only a ceiling. The
bound in both is one argument, `max_length`, and a helper would no more force
a new decoder to use it than `zlib` does.

## Module layout

```
vncdotool/pixelformat.py         PixelFormat, its Pillow raw mode, CPIXEL/TPIXEL widths
vncdotool/decoders/__init__.py   registry, built from the decoder classes
vncdotool/decoders/base.py       Decoder and its four base classes, Outcome, Paste
vncdotool/decoders/buffer.py     RectBuffer
vncdotool/decoders/errors.py     DecodeError
vncdotool/decoders/{raw,rre,hextile,zrle,tight,copyrect,cursor}.py
vncdotool/decoders/control.py    DesktopSize, QEMU extended key
vncdotool/rfb.py                 negotiation, auth, message framing, the pump
```

`SUPPORTED_ENCODINGS` stops being the set literal in `RFBClient` and derives
from the registry, filterable per connection, which is R4. It is also what makes
R1's zero-line `rfb.py` diff possible. Registering an encoding means adding a
module beside the other decoders and naming its class in the list that
`decoders/__init__.py` builds `DECODERS` from; nothing tells `rfb.py` the
encoding exists.

Third-party decoder plugins via entry points are out of scope. Nobody ships
out-of-tree VNC encodings; the registry is a dict.

## Subclass compatibility: find out before deciding

`api.connect(..., factory_class=...)` and `RFBFactory.protocol` are a supported
extension point, so `CustomClient(VNCDoToolClient)` subclasses *may* exist.
There is no evidence that any do. Building compatibility machinery for a
population that cannot be observed is speculative, and so is breaking it
silently.

Two hooks change:

- `updateRectangle` gains the raw mode its bytes are in, and is called once per
  rectangle instead of once per tile. The bytes stay in the server's format for
  every encoding in use today, so a subclass that reads them with the session's
  format still reads them correctly; what changes is that the format now
  travels with the data rather than being assumed.
- `fillRectangle` stops being called, because decoders fill a rect buffer
  instead. Its docstring actively invites overriding it "for better
  performance", so a subclass that did so silently stops being invoked.

`copyRectangle`, `updateCursor` and the remaining hooks are unaffected. Anything
named `_handleDecode*` is private and disappears without replacement.

So Phase -1 ships a **survey, not a deprecation**, and ships it publicly before
anything else changes. At that point nothing has changed yet, so the warning
cannot say a method is no longer called; it says the contract is changing, and
asks the reader to say so on a tracking issue:

```python
_CHANGING_HOOKS = ("fillRectangle", "updateRectangle")

def __init_subclass__(cls, **kwargs) -> None:
    super().__init_subclass__(**kwargs)
    for name in _CHANGING_HOOKS:
        if not getattr(cls, name).__module__.startswith("vncdotool."):
            warnings.warn(f"...will change in a future release; please comment "
                          f"on <issue url> if you rely on it", FutureWarning,
                          stacklevel=2)
```

Testing `__module__` rather than comparing against `RFBClient.<method>` keeps
vncdotool's own subclasses quiet (`VNCDoToolClient` overrides `updateRectangle`
and `updateCursor`, and `loggingproxy` subclasses that in turn) with no
allowlist to maintain. Only the two changing hooks are listed: warning on unaffected ones
trains users to filter the category wholesale. The category is `FutureWarning`,
not `DeprecationWarning`, because the latter is hidden by default outside
`__main__`, which would leave a mechanism that looks implemented and does
nothing. `FutureWarning` is not in the default filter list either, so it falls
through to the `default` action and prints once per source location rather than
once per call.

Class-definition time beats connect time: it fires for a subclass that is never
connected, and `stacklevel` points at the definition. A decorator on the base
method cannot work, since an overridden method means the base is never invoked,
which is the failure mode being detected.

`self.image_mode` is the one break `__init_subclass__` cannot see, since reading
an attribute overrides nothing. It becomes a property that warns on access and
returns the mode the negotiated format resolves to, which stays truthful under
the new design for as long as one session has one format; `setImageMode` keeps
working unchanged.

**This machinery is temporary.** Once the contracts have actually changed the
warnings are reworded to past tense, since the audience for the survey is the
people upgrading across the change and they arrive at that moment; they are
removed after 2.0 ships, having cost one release if the survey turns up
nobody. If it turns up someone, there is a named user to design compatibility
with rather than a hypothetical one.

## Build order

**Phase -1: survey release.** The `__init_subclass__` warning, the `image_mode`
property, and a tracking issue. No other change. Ship it and wait.
*Done when:* released publicly and enough time has passed to hear from users.
This is the only phase whose completion is measured in elapsed time rather than
code, and the only one that gates on information not yet available.

**Phase 0: capture tooling and harness.** A `DecoderTestCase` driving a decoder
with no reactor, and the capture tooling described under Testing. Discharges R2,
C1.

**Phase 1: pixel format.** `pixelformat.py`: a negotiated format resolved to a
Pillow raw mode, both CPIXEL placements, TPIXEL's narrower rule, and the
`--pixel-format` flag that makes a second format reachable. `PF2IM` removed.
Designed in [pixel-format.md](pixel-format.md).
*Done when:* the same scene, captured at two negotiated formats, decodes to the
same framebuffer within the reduced format's quantization. Discharges R3 for
those two; color map and the formats Pillow cannot unpack follow with the
servers that need them. This comes before any decoder migrates so no decoder is
written twice.

**Phase 2: pump, Raw, CopyRect.** The pump lands with `DecodeError` handling and
`MAX_DESKTOP_SIZE` validation. Raw and CopyRect move; everything else stays on
the existing path behind the registry.
*Done when:* the functional suite is green, the pump's segmentation test passes,
and Raw has a recorded render-time baseline. Discharges R6, R7, N1; establishes
R1's shape.

**Phase 3: selectable encodings, proven on the two simplest.** `--encodings`
lands, and RRE and CoRRE are migrated and verified end-to-end against the fleet.
They are the simplest decoders available: a subrectangle count, a background
pixel, then a flat list of colored subrectangles, and CoRRE is RRE with U8
coordinates in place of U16, so the pair shares almost all its code. That makes
them the cheapest possible second exercise of the registry path, which is the
point: prove the architecture before investing in a hard decoder.

This phase is an architecture proof, not a user win. RRE and CoRRE are rarely
any server's preferred encoding and their bandwidth advantage is narrow. The
user-visible payoff starts at Phase 4.

The encoding probe lands here too, as a loop over the new flag, filling in the
UltraVNC and Screen Sharing columns of the preceding support table. Whether it
stays in CI or runs once and leaves its results in that table is the same
question the pixel-format probe answered by leaving: a measurement that only
moves when a runner image does is a record, not a test.

*Done when:* both render identically to Raw against every fleet server that
supports them, and `--encodings` can select them. Discharges R4.

**Phase 4: Hextile.** The first phase with a user-visible result: Hextile is
near-universally supported and wins substantially on real screen content.
*Done when:* it renders identically to Raw against every fleet server and meets
N2.

**Phase 5: ZRLE, Cursor, and the control encodings.** ZRLE carries the largest
bandwidth win and the CPIXEL defect now understood precisely, which is why it
comes after the architecture is proven rather than before. Its fix happens here,
as part of proving the encoding rather than as a standalone repair to
unreachable code.
*Done when:* no `_handleDecode*` remains in `rfb.py` and every migrated encoding
meets N2. Discharges R5.

**Phase 6: Tight.** A new encoding as new files plus tests.
*Done when:* it is added with a zero-line diff to `rfb.py`. The one line that
registers it goes in `decoders/__init__.py`, and `Encoding.TIGHT` already exists
in `const.py`, so `rfb.py` and `const.py` are both untouched. That is the test of
R1: today the same change edits `RFBClient.SUPPORTED_ENCODINGS`, and if it still
does, the architecture did not deliver what it exists for.
Every fleet server that implements Tight emits it, so the oracle can come from
any of `tigervnc`, `x11vnc` or `libvncserver-example`.

TRLE is **not** in this plan. No server in the fleet emits it (see Fleet
encoding support), so under the captured-fixture rule it cannot be tested at
all. Building it would mean either adding a server that speaks it or
hand-assembling fixtures from the specification, which is the practice this
design rejects. Revisit only if a real user asks for it, and then start by
finding a server that emits it.

Phase -1 can ship immediately and runs concurrently with Phases 0 and 1, which
touch no client callback. It must land publicly before Phase 2, which is where

`updateRectangle`'s contract first changes.

## Fleet encoding support

Because fixtures must come from a real server, an encoding no fleet server emits
cannot be tested, and therefore cannot be built. Measured by offering each server
exactly one encoding and reading back the encoding it actually used:

| Encoding | tigervnc | x11vnc | libvncserver-example | wayvnc | selenoid | kasmvnc | ultravnc | screen-sharing |
|---|---|---|---|---|---|---|---|---|
| RRE | yes | yes | yes | no [3] | yes [3] | yes [3] | ? | ? |
| CoRRE | no [1] | yes [1] | yes | no [3] | no [3] | no [3] | ? | ? |
| Hextile | yes | yes | yes | no [3] | yes [3] | yes [3] | ? | ? |
| ZRLE | yes | yes | yes | yes [3] | yes [3] | yes [3] | ? | ? |
| Tight | yes | yes [2] | yes [2] | yes [3] | yes [3] | yes [3] | ? | ? |
| TRLE | no | no | no | ? | ? | ? | ? | ? |

A "no" means the server answered a request for that encoding with Raw.

[1] Measured 2026-08-22 against `tigervnc-standalone-server 1.12.0+dfsg-8`
(Debian bookworm, the fleet image) with a socket-level RFB 3.8 probe that
offered CoRRE and nothing else, then asked for the full screen and three
sub-regions: every rectangle came back Raw. The same probe against x11vnc
returned CoRRE, so it can see a CoRRE rectangle when one arrives, and offering
RRE alone to tigervnc returned RRE, so tigervnc is not answering everything
with Raw. Upstream agrees: `EncodeManager::supported()` in TigerVNC 1.12.0
(`common/rfb/EncodeManager.cxx`) accepts Raw, RRE, Hextile, ZRLE, and Tight,
and nothing else. Every other cell predates this pass and remains uncited. The
probe itself was committed and then removed within #417, so `git show` against
that PR's history recovers the script without it living in the tree ahead of
the Phase 3 tooling below.

[2] Measured 2026-09-08 by offering one encoding at a time and reading back
the encoding of each rectangle from `vncdo -v -v`. LibVNCServer compiles Tight
out without `libjpeg-dev`, so a build lacking it answers with Raw.

[3] Measured 2026-09-08 the same way, and asserted on every run: these rows
are `EMITTED` in `tests/functional/test_encodings.py`, which the scene grid
holds each server to. wayvnc's three are neatvnc's whole set. The TRLE column
is unmeasured for them because `vncdo --encodings` cannot name an encoding the
client has no decoder for.

**The two Tier 2 columns are unmeasured**, and they are the servers users run.
That matters most for Tight, the encoding this whole document exists for (#264):
UltraVNC is the likeliest server in the fleet to speak it, and nothing here
knows whether it does. Both already authenticate in CI (`os-servers.yml`), so
the probe is what is missing, not access.

Read these asymmetrically. A "yes" is proof: the server really emitted that
encoding. A "no" is strong evidence but not certainty, because servers choose
per-rectangle and the probe reads only the first rectangle of a full-screen
update. A server could in principle pick Raw for that one rectangle while
supporting the encoding elsewhere. Do not delete an encoding on a "no" alone.
The tigervnc CoRRE "no" is the exception: [1] read four separate updates and
found upstream source saying the same thing.

Consequences already folded into the build order: RRE is universal, so Phase 3
is safe; CoRRE survives on two of three servers, TigerVNC having dropped it;
Hextile and ZRLE are universal; TRLE is emitted by nothing and is therefore out
of scope entirely.

The probe is not in the repository: the table came from a throwaway that no
longer exists, which is why two columns are blank. Building it waits for Phase 3
rather than being Phase 0 tooling: `--encodings` lands there, so the probe is
then a loop over a flag instead of a script reaching into `client.encoding`, and
Phase 3 is also the first phase whose scope the missing columns could change.
Until then the matrix is three servers nobody runs, and it drifts as their
images update.

## Testing

Fixtures are **captured from real servers**, never hand-assembled from the
specification. Hand-built bytes encode a particular reading of the spec, so a
misunderstanding produces a fixture and a decoder that agree with each other and
with nothing else: the test then pins the misunderstanding. This is the same
trap as reading goldens off the implementation.

**Capture tooling (Phase 0), built.** `loggingproxy.py` sits between client and
server at the byte level, which is the right place to record, and `vnclog
--capture-raw` is the recorder. A scene player pushes committed PNGs to a fleet
server's X framebuffer on keypress; the capture is distilled into per-step
fixtures under `tests/unit/fixtures/goldens/`.

**The oracle is the committed PNG the server was shown**, not a Raw replay. An
earlier revision proposed replaying each script with Raw negotiated and treating
that render as ground truth, which makes the oracle a second capture, subject
to the same server, the same session, and its own decode. Comparing against the
file that was displayed removes the server from the oracle entirely, and there
is nothing to keep in sync because the fixture names the scene and the scene is
the file. [decoder-goldens.md](decoder-goldens.md) has the scene source, the
capture path, the fixture format, and the matrix.

**Tier 1: unit, offline.** Captured wire bytes into the decoder, compare the
resulting framebuffer against the scene PNG. Fast, no fleet, no reactor. The
comparison is on the framebuffer after the client's paste, which is what makes
it hold across captures from servers that negotiated different formats.

**Tier 2: live, against the fleet.** Force `--encodings` to one encoding, drive
the same scene script, compare the captured screen to the same PNGs. Catches
everything the capture missed: negotiation, ordering, zlib stream continuity
across rectangles.

**Tier 3: screen-change stress.** Fixtures are only as good as the screen
changes that produced them, and a decoder that passes Tier 1 and Tier 2 on a
blank-ish screen has been barely tested. The scene catalogue in
[decoder-goldens.md](decoder-goldens.md) is this tier: solid fills for RRE and
ZRLE's single-color palette, dense detail for raw-tile fallback, scattered
rects for ordering and R7's stream continuity, a scrolled region for CopyRect:
the one encoding whose correctness depends on prior framebuffer contents.

Mid-session desktop resize is the case the catalogue cannot reach, since the
scene player cannot make a server change geometry; it is deferred there with the
libvncserver example that could.

**Segmentation.** One test at the pump feeding a capture one byte at a time and
asserting identical output. Because the pump satisfies every yielded byte count
in full, this is a property of the pump and does not need repeating per decoder.

## Benchmark

Two distinct measurements, because only Raw has a past to regress against.

**Raw, before and after (N1).** Decode a captured Raw frame N times with no
Twisted in the loop, recorded before Phase 2 and after. This is the only
regression test the migration can have.

Measured on `tigervnc-raw-bgrx8888`, 8 updates of 87 rectangles, 300 replays,
best and median in microseconds, before and after the whole-rectangle fast
path landed on top of Phase 2-4:

| | best | median |
|---|---|---|
| generator pump, no fast path | 634 | 680 |
| generator pump + `buffered = False` | 561 | 606 |

Collapsing the four pump methods into one entry point cost Raw that shortcut's
separate path: it now runs as a generator like every other decoder, one yield
long. Best microseconds, alternating between the two three times and taking the
best of each:

| fixture | before | after | |
|---|---|---|---|
| raw | 590 | 638 | +8% |
| hextile | 4656 | 4709 | +1% |
| tight | 1475 | 1504 | +2% |

Alternate them rather than running every baseline and then every after: measured
that way, all seven fixtures moved a uniform 4% and Raw moved 12%, which is the
machine drifting across a ten-minute run with the real difference on top of it.
Two of the three Hextile pairs came out with the branch ahead. The four fixtures
not listed are in `bench.jsonl`, from that blocked run.

Raw pays because it has the least work per rectangle to hide the generator
behind: creating one, two `send`s and a `StopIteration` per rectangle, against
`expect` called directly. Its recorded call count rises from 1188 to 1703 for
the same 87 rectangles, and that is the whole of the difference.

The pump then drains the receive buffer itself: while the bytes a generator
asks for are already buffered it slices and sends them in a loop, and parks
with `expect` only when it runs short. A yield used to cost an `expect`, a
trip round `_handleExpected` and an `*args` re-entry into `_pump`, which is
the decoder's own work for a Hextile tile's one-byte reads. Hextile, about 30
yields a rectangle, went from 5,602 to 5,034 us best (-10%); fixtures with a
handful of yields a rectangle moved within noise.

That left `RectBuffer.fill` the largest single cost in Hextile, at a quarter
of the run: 165,000 calls a replay set, most of them a background tile or a
subrectangle a row or a pixel high, each paying three helper calls before a
row loop. Inlining the in-bounds path and writing a one-row fill as one slice
took the fixture from about 5,200 to 4,800 us best (-7%), the checks
unchanged.

`make bench` runs this; `make bench-record` appends the run to `bench.jsonl`.

**Each new encoding (N2).** Bytes over the wire against Raw on identical screen
content, which should drop substantially, and that encoding's own render time,
which must not regress between runs. The bandwidth number is the reason users
want these encodings; the render-time number tracks vncdotool's implementation
of one, which is the only part of its cost vncdotool controls.

Single paste is expected to help, but that expectation is arithmetic (8,100 PIL
round-trips becoming one), not measurement. Readability and testability justify
the change on their own; if the benchmark comes back flat, that shows up as a
number.

**Where ZRLE's cost was.** ZRLE decoded at 33,000 us against
`tigervnc-zrle-bgrx8888` while Tight, at bandwidth identical to a tenth of a
percent, decoded at 1,500. Both are zlib-based, so compression could not be the
difference, and profiling confirmed it was not: `zlib.decompress` was 0.5% of
the run. The decoder walked the decompressed block one byte at a time through
`iter(data)`, so every CPIXEL, palette index and run length cost a Python-level
`next()`. `cpixel` alone was 55% of the run and 132,496 of its 132,759 calls came
from the raw-tile branch, which expanded one pixel per iteration.

Reading by index and widening whole runs of CPIXELs with one strided slice
assignment per byte lane took the fixture to 2,900 us, about 12x. The packed
palette went the same way Tight's `_unpalette` had: a cached 256-entry table per
`(palette, bits)`, one `bytes.join` per row. After it, no single line dominates:
`zlib.decompress` is the second-largest at 10%, so this is now spread cost

rather than a hot spot.

The fixture contains no RLE tiles at all: TigerVNC encoded it as 70 solid, 39
packed-palette and 67 raw tiles. The RLE branches were rewritten off the iterator
on the same reasoning rather than on a measurement, and no committed fixture
covers them.

## Protocol validation

C2 requires wire claims to come from the specifications rather than the
surrounding code.

**Verified against RFC 6143:** the CPIXEL rule and its two byte placements; the
single-zlib-stream-per-connection rule and the strict ordering it implies; ZRLE's
64x64 and TRLE's 16x16 tile sizes; the RRE subrectangle layout of a pixel value
followed by four U16 coordinates; ZRLE palette limits of 16 packed and 127
run-length.

**Verified against rfbproto:** the Cursor pseudo-encoding payload: pixel values
followed by a byte-padded, MSB-first scanline bitmask.

**Checked against the implementation while validating:** RRE parses
pixel-then-coordinates correctly (`_handleRRESubRectangles`) and the ZRLE run-length branch
already permits palettes to 127 (`subencoding & 127`). Neither needs changing;
the packed-palette cap of 16 is in the correct branch.

**Verified against rfbproto, since:** Tight's TPIXEL rule (narrower than
CPIXEL, fixed in red-green-blue order) and its four zlib streams; CPIXEL's
tie-break at depth ≤ 16, absent from RFC 6143; and that *bits-per-pixel* must be
8, 16, or 32. Detail in [pixel-format.md](pixel-format.md).

Per `DEVELOP.md`, rfbproto is a living document with no releases, so any comment
or test depending on its wording cites a commit permalink rather than `master`.

## Deliberate non-goals

- No new encodings before Phase 6. Tight is the motivation, not the first step.
- No changes to authentication, negotiation, or transport.
- No fix for cursor compositing being destructive — `drawCursor` pastes into
  `self.screen` and nothing erases the previous position, so stale pointers
  persist where the server does not resend. Pre-existing, and the boundary
  between decoder and client is drawn so fixing it later touches no decoder.
  Fixed since, in `specs/cursor.md`; it touched no decoder.
- No fix for `VNCDoToolClient.updateCursor`, where a zero-width or zero-height cursor sets
  `self.cursor = None` and then falls through to `Image.frombytes` with a zero
  dimension instead of returning. Worth a separate issue; it is a client bug, not
  a decoder one.
