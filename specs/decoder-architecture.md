# Pluggable Decoders

`vncdotool/decoders/` holds one decoder per RFB encoding, outside `rfb.py`.
`ARCHITECTURE.md` places the package in the framebuffer-update path;
this page owns the contract a decoder meets, why it has that shape, and how
to add one.

The server-message handlers in `vncdotool/messages/` and the security
handlers in `vncdotool/security/` use the same model: a generator that yields
byte counts, driven by `RFBClient._pump`.
[security-handler-architecture.md](security-handler-architecture.md) covers
the security half.

## The interface is the design, not the file split

A decoder written against `expect(handler, size, *args)` parks a callback
until N bytes arrive, so a decoder needing bytes in several steps splits
across several methods and threads its state through every hop as arguments:
Hextile becomes six mutually recursive methods passing
`(bg, color, x, y, width, height, tx, ty)` between them. Such a decoder
cannot be driven without an `RFBClient` and a working `expect`, so it goes
untested. Moving those methods into other files preserves all of that; the
interface is what had to change.

## Requirements

Stated independently of how. Each design decision should trace to one.

**Functional**

- **R1** Adding an encoding touches new files plus one registry entry; `rfb.py`
  is unchanged.
- **R2** Every decoder is unit-testable with no reactor, no transport, no
  server, and no `RFBClient`.
- **R3** The framebuffer a client sees does not depend on the pixel format the
  server negotiated. Stated over the framebuffer rather than over decoder
  output, because decoders emit the layout they were sent and name it; the
  format-independence is the client's paste, and what checks it is each golden
  fixture decoding to its scene PNG at the format it was captured at. Servers
  that ignore `SetPixelFormat` cause #90 and #275.
- **R4** The user can choose which encodings are offered (#167, #168):
  `--encodings`.
- **R5** Raw and the pseudo-encodings behave as they did before decoders left
  `rfb.py`.
- **R6** Malformed, oversized or unsupported input produces a diagnosed error
  and a closed connection, never an indefinite wait and never an unhandled
  `MemoryError` (#322, #284, #262, #146).
- **R7** Per-connection decoder state is isolated per connection and reset on
  reconnect, and rectangles are decoded strictly in order. RFC 6143 §7.7.6: "A
  single zlib 'stream' object is used for a given RFB protocol connection, so
  that ZRLE rectangles must be encoded and decoded strictly in order." The
  ordering half permanently rules out decoding rectangles concurrently.

**Non-functional**

- **N1** Raw's render time does not regress, measured. Raw was the one encoding
  in use before the pump, so it is the only before-and-after baseline.
- **N2** Each encoding other than Raw demonstrates fewer bytes over the wire
  than Raw on the content class it is designed for. The qualifier is not a
  hedge: RRE expands on dense detail and only wins on flat regions, so a flat
  "beats Raw everywhere" bar would fail an encoding that is working exactly as
  specified. Render time is recorded per encoding in `bench.jsonl` and must not
  regress against that encoding's own last measurement. It is not compared
  against Raw: the server picks the encoding, and every compressing one costs
  more than a blit by construction, so the only speed question left is whether
  vncdotool's implementation of it got slower.

**Inherited constraints**

- **C1** No unit test starts the Twisted reactor (`AGENTS.md`).
- **C2** Anything touching the wire is checked against RFC 6143 or rfbproto, not
  inferred from surrounding code (`AGENTS.md`).
- **C3** The lint and format checks are clean (`AGENTS.md`).
- **C4** Every user-visible fix gets a changelog fragment in `changes.d/`.
- **C5** Functional tests fail loudly rather than skipping when the fleet is
  down.

R2 and C1 are one requirement from two directions: R2 makes the prohibition
structural rather than a matter of discipline.

## Decoders are generators

A decoder yields the number of bytes it wants and receives them back.
`RawDecoder` is the whole pattern in one yield:

```python
def decode(self, client, rect, pixel_format):
    client.requireFits(rect[2], rect[3])
    data = yield rect[2] * rect[3] * pixel_format.bypp
    return Outcome(True, Paste(data, pixel_format))
```

`RFBClient._pump` drives the generator: it sends bytes in, takes the yielded
count, slices it straight from the receive buffer while enough is buffered,
parks with `expect` only when it runs short, and repeats until
`StopIteration`, whose value it hands to a completion callback.

Hextile and ZRLE are nested loops rather than callback chains. A unit test is
bytes in, buffer out: no Twisted, no transport, no reactor. The per-rectangle
cost is one generator plus a few `send()` calls, not per-pixel.

Byte-starvation is not a decoder concern. The pump satisfies each yielded
count in full before resuming, so a decoder never observes a partial buffer and
cannot get segmentation wrong. That is a property of the pump, tested once at
the pump (`tests/unit/test_pump.py`), not a per-decoder obligation.

Two alternatives were rejected. Keeping continuation-passing and moving the
methods into decoder classes is a file split dressed as an architecture: the
tangle survives and decoders still reach into the client's private state.
Handing a decoder the whole buffer and letting it raise `NeedMoreData(n)` to be
re-run works until zlib: ZRLE and Tight streams live for the whole connection
and cannot be replayed.

## Four decoder base classes, one entry point

A decoder subclasses one of four bases, each of which implements `decode` and
names the one method to override:

| Base | Override | Used by |
|---|---|---|
| `PixelDecoder` | `decodePixels(target, pixel_format)` paints a `RectBuffer` | Hextile, RRE, CoRRE, ZRLE |
| `WholeRectDecoder` | `decodeRect(w, h, pixel_format)` returns bytes and their format | Tight |
| `ClientDecoder` | `decodeForClient(client, rect, pixel_format)` calls a client hook | CopyRect, Cursor |
| `ControlDecoder` | `decodeForControl(client, x, y, w, h)` reads no bytes | DesktopSize, PointerPos, QEMU extended key |

`RawDecoder` and `ExtendedDesktopSizeDecoder` override `decode` directly.
`Paste` carries its own `PixelFormat` because Tight's output is not always in
the connection's format: a JPEG rectangle is 3-byte RGB whatever was
negotiated, and so is every TPIXEL rectangle at a TPIXEL-eligible format. A
decoder may ask the client for `requireFits` and `rectBuffer`, and a message
handler for `requirePayload`; each bounds a server-declared size before
anything is read or allocated, and raises `DecodeError`.

They are nominal base classes under one `Decoder`, which defines only `decode`
and `encodingsOffered` (the encodings the client asked for, which Tight reads
to refuse a JPEG rectangle nobody requested). Each base declares its own hook,
since nothing but that base's `decode` calls it. Structural typing cannot
express this: the hooks take different arguments but `Protocol` matching
compares method names, so every `PixelDecoder` would satisfy `ClientDecoder`
and the pump would have to guess from the methods an object carries.

Each decoder class names the encoding-type it decodes (RFC 6143 §7.6.1) as
`ENCODING`, and `DECODERS` is built from a tuple of classes rather than a
hand-written mapping, so a key cannot drift from the class it points at.
`decoders.for_connection()` gives each `RFBClient` its own instances, so
ZRLE's and Tight's zlib streams never outlive their connection.

`LastRect` has no decoder: `_handleRectangle` handles it, because it zeroes
the rectangle loop counter, which is the pump's own state rather than
anything a decoder produces.

### One pump path, whatever the decoder produces

What the four differ in is what the pump feeds the generator and what it does
with the result, not how the bytes are pumped. So each base class implements
`decode(client, rect, pixel_format)`, the one entry point `_pumpRectangle`
calls, in terms of the method its subclasses override, and returns an
`Outcome`: whether the rectangle counts as a screen change, and the `Paste`
(pixels and the format they are in) left for `_finishRectangle` to make, or
none. Pixels the pump cannot size would be a rectangle recorded but never
painted, so the two travel as one value rather than as two fields that can
disagree. `_finishRectangle` checks the paste's length against the rectangle
at the paste's own `bypp`, calls `updateRectangle` once, and records the
rectangle in `rectanglePos` if it changed the screen. A rectangle costs one
dict lookup and one call; the pump asks nothing about the class it holds.

That is what makes an encoding whose framing is new cost no `rfb.py` edit. A
pump method per base class, chosen by an `isinstance` chain, would have needed
one for `WholeRectDecoder`, a decoder that hands over its own bytes in its own
format ([tight-wire.md](tight-wire.md), section 10).

Decoders import nothing from `rfb.py` at runtime (the `RFBClient` import is
for type checking only): driving generators, advancing the
connection and turning a failure into a disconnect stay with the pump. What a
decoder is handed is the client, and what it may ask of it is the hooks the
codebase already uses (`updateRectangle`, `copyRectangle`, `updateCursor`,
`updateDesktopSize`, `updateExtendedDesktopSize`, `updatePointerPos`) plus
`rectBuffer` and `requireFits`, the two things only the pump can answer: a
rectangle-sized buffer, reused across rectangles, and whether a rectangle fits
the framebuffer at all. Both raise `DecodeError` rather than reporting a
failure the caller has to check, so the pump has one place that stops the
connection on a bad rectangle. There is no separate sink object.

CopyRect reads four bytes and no pixel data; it is a framebuffer-to-framebuffer
blit needing the screen, not a rect buffer. Cursor produces an image and a mask,
not a framebuffer rectangle. Collapsing either into "fills a buffer" would mean
inventing a fake buffer or reading the framebuffer back.

Cursor is otherwise an ordinary decoder. Its payload is `width * height` pixel
values followed by a bitmask of left-to-right, top-to-bottom scanlines, each
padded to a whole number of bytes (`floor((width + 7) / 8)`) with the most
significant bit of each byte representing the leftmost pixel and a 1-bit meaning
the corresponding cursor pixel is valid.

DesktopSize, PointerPos and the QEMU extended key encoding are
`ControlDecoder`s: they consume no payload and return an `Outcome` that records
no screen change. ExtendedDesktopSize reads a screen list, so it overrides
`decode`, and likewise records no screen change.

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

What varies per decoder is pixel *layout in the stream*: palettes, RLE runs,
subrect coordinates. That is decoding, not formatting.

### Decoders emit the bytes they were sent, and say what they are

A decoder returns pixel bytes in whatever layout it produced them, tagged with
the `PixelFormat` that describes it. `client.py` resolves that to a Pillow raw
mode and materializes each rectangle with one `Image.frombytes(..., "raw",
mode)`. Most decoders tag the negotiated format; Tight's JPEG and TPIXEL tag
24 bpp RGB.

The tag is a `PixelFormat`, not a Pillow mode string: decoders implement a
specification written in shifts and maxima, so Pillow's raw modes stay in
`client.py` and in `pixelformat.raw_mode`, and a decoder unit test needs no
rendering library. Tight's JPEG branch is the one decoder use of Pillow,
to decode the JPEG itself.

So a decoder never interprets a pixel. A background color, a Hextile
foreground, a ZRLE palette entry are opaque `bypp`-sized byte strings and a fill
is one repeated: no shifts, no masks, no endianness, so that class of bug
cannot be written. A computed raw mode covers every layout Pillow can unpack,
which is the bound this accepts; [pixel-format.md](pixel-format.md) has the
coverage and what happens for a layout Pillow cannot unpack.

Cursor keeps its `(image, mask)` shape rather than folding the mask into alpha.
Folding would move bit-unpacking and interleaving into the decoder to save
`client.py` one attribute.

## One paste per rectangle

Decoders fill a rect-sized buffer and the pump makes a single `updateRectangle`
call, rather than one call per tile.

Pasting per tile would cost an `Image.frombytes` plus a `screen.paste` each:
for a 1920x1080 update that is roughly 8,100 PIL round-trips for Hextile's
16x16 tiles and 510 for ZRLE's 64x64 tiles. A single paste makes both one. The
cost is stride arithmetic concentrated in one shared helper, `RectBuffer`, with
`blit` and `fill`.

The readability gain is larger than the code saved. **Decoders do not see
screen coordinates.** A tile walk in absolute screen space wraps with
`tx += 64; if tx >= x + width: tx = x; ty += 64`, and every tile decoder would
repeat a variant, each its own off-by-one opportunity. Against a rect buffer
the coordinates are rect-local and only the pump knows where the rectangle
lands.

Tests improve correspondingly: one expected byte array replaces an ordered log of
callbacks with absolute coordinates, which is a test that breaks when tile
iteration order changes even though the rendered result is identical.

The buffer is `w*h*bypp`, 8.3 MB for full-screen 1080p at the 32 bpp every
measured server sends, and is sized from server-declared dimensions, so
`rectBuffer` validates those against the framebuffer (or `MAX_DESKTOP_SIZE`
before one is known) before allocating. This is the malformed-input requirement above: an
unhandled `MemoryError` is as undiagnosed a failure as an indefinite wait. The
pump owns the buffer and reuses a high-water-mark allocation across rectangles;
the client must not retain it, which `Image.frombytes` satisfies by copying.

Nothing paints until a rectangle completes. vncdotool has no live viewer of its
own, so this costs nothing.

## Errors, not hangs

`_pump` is the one place a `DecodeError` (or a zlib, struct or memory error) out of a
generator becomes a diagnosed disconnect through `abortConnection`, naming
what was being decoded. `_finishRectangle` does the same for the paste, which
runs once the generator is done.

### Bounding what a server declares

R6 also means a server cannot make the client buffer or allocate in
proportion to a number it chose. Three kinds of bound do that, and the last
cannot live in a base class.

**Rectangle dimensions are checked by the base.** Every base class whose
rectangle fields are a width and a height calls `requireFits` before the
decoder runs: `PixelDecoder` through `rectBuffer`, `WholeRectDecoder` and
`ClientDecoder` in `decode`, and Raw, which overrides `decode`, itself.
Anything a decoder then sizes from the rectangle (Raw's read, Tight's Fill,
a cursor's pixels and mask) is bounded by the framebuffer without the decoder
doing anything. `ControlDecoder` and `ExtendedDesktopSizeDecoder` are
exempt: their fields are a new desktop size, a pointer position, a hotspot, or
a reason code, not a rectangle that must fit the current framebuffer.

**The framebuffer has a bound of its own.** Its size is server-declared too, so
`requireDesktop` refuses more than `MAX_DESKTOP_PIXELS` wherever it is set:
ServerInit, a desktop resize, and `updateRectangle`, which grows the screen to
hold a rectangle that lands outside it. `requireFits` applies it too, for a
rectangle that arrives before any desktop size is known. The limit is an area
because memory is; a limit for each side would refuse a wide row of monitors
that costs little.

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
check it replaces. And it would catch only reads: a zlib bomb, an RLE run and a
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
vncdotool/decoders/__init__.py   DECODERS, ENCODING_NAMES, DEFAULT_ENCODINGS, for_connection
vncdotool/decoders/base.py       Decoder and its four base classes, Outcome, Paste
vncdotool/decoders/buffer.py     RectBuffer, packed_index_tables
vncdotool/decoders/errors.py     DecodeError
vncdotool/decoders/{raw,rre,hextile,zrle,tight,copyrect,cursor}.py
vncdotool/decoders/control.py    DesktopSize, ExtendedDesktopSize, PointerPos, QEMU extended key
vncdotool/messages/              one handler per server-to-client message
vncdotool/security/              one handler per security type
vncdotool/rfb.py                 version and handshake, message framing, the pump
```

`ENCODING_NAMES` is the set `--encodings` accepts, and `DEFAULT_ENCODINGS` the
list `VNCDoToolClient.vncConnectionMade` offers when none is given
([default-encodings.md](default-encodings.md)). Pseudo-encodings are not named
there: `vncConnectionMade` appends each one its factory flag asks for.

Third-party decoder plugins via entry points are out of scope. Nobody ships
out-of-tree VNC encodings; the registry is a dict.

## Adding an encoding

1. A `Decoder` subclass in a new module under `vncdotool/decoders/`, on the
   base that matches what it produces, with `ENCODING` set.
2. The `const.Encoding` member for its encoding-type, if `const.py` lacks one.
3. The class in the tuple `DECODERS` is built from in `decoders/__init__.py`.
   `rfb.py` needs no edit.
4. An `ENCODING_NAMES` entry if users may name it. That is also what lets
   `tests/goldens/capture.py --encoding` capture it and what enrolls it in the
   scene grid of `tests/functional/test_encodings.py`, whose `EMITTED` table
   then records which fleet servers must emit it. A pseudo-encoding instead
   gets a factory flag and a line in `vncConnectionMade`.
5. Golden fixtures captured from a fleet server that emits it, under
   `tests/unit/fixtures/goldens/`; `tests/unit/test_goldens.py` generates a case
   per fixture directory. [decoder-goldens.md](decoder-goldens.md) has the
   capture and fixture format.
6. Unit tests in `tests/unit/test_decoder_<name>.py`, one file per decoder,
   driving the generator with no client; pump behaviour belongs in
   `tests/unit/test_pump.py`.
7. A bound for every server-declared count it reads (the table above), and a
   bench run showing fewer bytes than Raw on its content class.

## Subclass compatibility

`api.connect(..., factory_class=...)` and `RFBFactory.protocol` are a supported
extension point, so `CustomClient(VNCDoToolClient)` subclasses may exist. Two
hooks differ from 1.x:

- `updateRectangle` takes the `PixelFormat` its bytes are in, and is called
  once per rectangle rather than once per tile.
- `fillRectangle` is never called, because decoders fill a rect buffer
  instead.

`copyRectangle`, `updateCursor` and the remaining hooks are unaffected.

`RFBClient.__init_subclass__` warns, with a `FutureWarning`, when a class
defined outside `vncdotool` overrides either hook, pointing at #385. It tests
`__module__` rather than comparing against `RFBClient.<method>`, so vncdotool's
own subclasses stay quiet with no allowlist. Only the two changed hooks are
listed: warning on unaffected ones trains users to filter the category
wholesale. The category is `FutureWarning`, not `DeprecationWarning`, because
the latter is hidden by default outside `__main__`. Class-definition time beats
connect time: it fires for a subclass that is never connected, and
`stacklevel` points at the definition. A decorator on the base method cannot
work, since an overridden method means the base is never invoked, which is the
failure mode being detected.

## Fleet encoding support

Because fixtures must come from a real server, an encoding no fleet server emits
cannot be tested, and therefore is not built. Measured by offering each server
exactly one encoding and reading back the encoding it actually used:

| Encoding | tigervnc | x11vnc | libvncserver-example | wayvnc | selenoid | kasmvnc | ultravnc | screen-sharing |
|---|---|---|---|---|---|---|---|---|
| RRE | yes | yes | yes | no [3] | yes [3] | yes [3] | ? | ? |
| CoRRE | no [1] | yes [1] | yes | no [3] | no [3] | no [3] | ? | ? |
| Hextile | yes | yes | yes | no [3] | yes [3] | yes [3] | ? | ? |
| ZRLE | yes | yes | yes | yes [3] | yes [3] | yes [3] | ? | ? |
| Tight | yes | yes [2] | yes [2] | yes [3] | yes [3] | yes [3] | yes [4] | ? |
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
and nothing else. Uncited cells come from a throwaway probe. That probe's
script is recoverable from #417's history with `git show`.

[2] Measured 2026-09-08 by offering one encoding at a time and reading back
the encoding of each rectangle from `vncdo -v -v`. LibVNCServer compiles Tight
out without `libjpeg-dev`, so a build lacking it answers with Raw.

[3] Measured 2026-09-08 the same way, and asserted on every run: these rows
are `EMITTED` in `tests/functional/test_encodings.py`, which the scene grid
holds each server to. wayvnc's three are neatvnc's whole set. The TRLE column
is unmeasured for them because `vncdo --encodings` cannot name an encoding the
client has no decoder for.

[4] Not from the probe: a CI capture held a Tight rectangle from UltraVNC
([cursor.md](cursor.md), UltraVNC requires PointerPos).

**The rest of the two Tier 2 columns is unmeasured**, and they are the servers
users run. Both already authenticate in CI (`os-servers.yml`), so the measurement is what is missing,
not access.

Read these asymmetrically. A "yes" is proof: the server really emitted that
encoding. A "no" is strong evidence but not certainty, because servers choose
per-rectangle and the probe reads only the first rectangle of a full-screen
update. A server could in principle pick Raw for that one rectangle while
supporting the encoding elsewhere. Do not delete an encoding on a "no" alone.
The tigervnc CoRRE "no" is the exception: [1] read four separate updates and
found upstream source saying the same thing.

RRE, Hextile and ZRLE are near-universal; CoRRE survives on x11vnc and
libvncserver, TigerVNC having dropped it. TRLE is emitted by nothing, so it is
not built: building it would mean either adding a server that speaks it or
hand-assembling fixtures from the specification, which the testing rule below
rejects. Revisit only if a real user asks for it, and then start by finding a
server that emits it.

## Testing

Fixtures are **captured from real servers**, never hand-assembled from the
specification. Hand-built bytes encode a particular reading of the spec, so a
misunderstanding produces a fixture and a decoder that agree with each other and
with nothing else: the test then pins the misunderstanding. This is the same
trap as reading goldens off the implementation.

**Capture tooling.** `loggingproxy.py` sits between client and server at the
byte level, which is the right place to record, and `vnclog --capture-raw` is
the recorder. A scene player pushes committed PNGs to a fleet server's X
framebuffer on keypress; the capture is distilled into per-step fixtures under
`tests/unit/fixtures/goldens/`.

**The oracle is the committed PNG the server was shown**, not a Raw replay.
Treating a Raw render as ground truth makes the oracle a second capture,
subject to the same server, the same session, and its own decode. Comparing
against the file that was displayed removes the server from the oracle
entirely, and there is nothing to keep in sync because the fixture names the
scene and the scene is the file. [decoder-goldens.md](decoder-goldens.md) has
the scene source, the capture path, the fixture format, and the matrix.

**Tier 1: unit, offline.** Captured wire bytes into the decoder, compare the
resulting framebuffer against the scene PNG. Fast, no fleet, no reactor. The
comparison is on the framebuffer after the client's paste, which is what makes
it hold across captures from servers that negotiated different formats.

**Tier 2: live, against the fleet.** `tests/functional/test_encodings.py`
forces `--encodings` to one encoding, drives the same scenes, and compares the
captured screen to the same PNGs. It catches what a capture misses:
negotiation, ordering, zlib stream continuity across rectangles.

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

**Raw, before and after the pump (N1).** Decode a captured Raw frame N times
with no Twisted in the loop.

Measured on `tigervnc-raw-bgrx8888`, 8 updates of 87 rectangles, 300 replays,
best and median in microseconds, with and without Raw's whole-rectangle fast
path:

| | best | median |
|---|---|---|
| generator pump, no fast path | 634 | 680 |
| generator pump, whole-rectangle fast path | 561 | 606 |

Collapsing per-base pump methods into the one `decode` entry point cost Raw a
separate path: it runs as a generator like every other decoder, one yield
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

The pump drains the receive buffer itself: while the bytes a generator asks for
are already buffered it slices and sends them in a loop, and parks with
`expect` only when it runs short. Otherwise a yield costs an `expect`, a trip
round `_handleExpected` and an `*args` re-entry into `_pump`, which is the
decoder's own work for a Hextile tile's one-byte reads. Draining took Hextile,
about 30 yields a rectangle, from 5,602 to 5,034 us best (-10%); fixtures with
a handful of yields a rectangle moved within noise.

That left `RectBuffer.fill` the largest single cost in Hextile, at a quarter
of the run: 165,000 calls a replay set, most of them a background tile or a
subrectangle a row or a pixel high, each paying three helper calls before a
row loop. Inlining the in-bounds path and writing a one-row fill as one slice
took the fixture from about 5,200 to 4,800 us best (-7%), the checks
unchanged.

`make bench` runs this; `make bench-record` appends the run to `bench.jsonl`.

**Each encoding other than Raw (N2).** Bytes over the wire against Raw on
identical screen content, which should drop substantially, and that encoding's
own render time, which must not regress between runs. The bandwidth number is
the reason users want these encodings; the render-time number tracks
vncdotool's implementation of one, which is the only part of its cost
vncdotool controls. At 256x192 Tight sends 820 bytes to Raw's 196,899 on flat
regions and 69,174 to 196,803 on dense noise, and at worst 0.68x, on the
gradient. Rejected: an absolute budget, N ms per 1920x1080 update.

**Where ZRLE's cost was.** ZRLE decoded at 33,000 us against
`tigervnc-zrle-bgrx8888` while Tight, at bandwidth identical to a tenth of a
percent, decoded at 1,500. Both are zlib-based, so compression could not be the
difference, and profiling confirmed it was not: `zlib.decompress` was 0.5% of
the run. Walking the decompressed block one byte at a time through
`iter(data)` made every CPIXEL, palette index and run length cost a
Python-level `next()`, and the raw-tile branch expanded one pixel per
iteration.

Reading by index and widening whole runs of CPIXELs with one strided slice
assignment per byte lane (`_expand_cpixels`) took the fixture to 2,900 us,
about 12x. The packed palette went the same way Tight's `_unpalette` had: a
cached 256-entry table per `(palette, bits)`, one `bytes.join` per row. After
it, no single line dominates: `zlib.decompress` is the second-largest at 10%,
so this is spread cost rather than a hot spot.

The fixture contains no RLE tiles at all: TigerVNC encoded it as 70 solid, 39
packed-palette and 67 raw tiles. The RLE branches are indexed the same way on
the same reasoning rather than on a measurement, and no committed fixture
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
followed by a byte-padded, MSB-first scanline bitmask. Tight's TPIXEL rule
(narrower than CPIXEL, fixed in red-green-blue order) and its four zlib
streams; CPIXEL's tie-break at depth ≤ 16, absent from RFC 6143; and that
*bits-per-pixel* must be 8, 16, or 32. Detail in
[pixel-format.md](pixel-format.md).

Per `DEVELOP.md`, rfbproto is a living document with no releases, so any comment
or test depending on its wording cites a commit permalink rather than `master`.
