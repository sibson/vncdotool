# Offering more than Raw by default

`vncdo` offers `DEFAULT_ENCODING_NAMES` (`vncdotool/decoders/__init__.py`)
unless `--encodings` says otherwise. This is the measurement behind that list
and the reasoning behind its order.

## What the encodings actually cost

Measured off the committed goldens — the same eight scenes, recorded from
tigervnc 1.12.0 at bgrx8888. Wire bytes are the server's own, read back out of
the fixtures. Decode medians are one run on one machine, d03c66b in
`bench.jsonl`; Hextile has since come down to about 5,060 us.

| encoding | wire bytes | vs Raw | decode | vs Raw |
|---|---:|---:|---:|---:|
| Raw | 1,172,928 | 1.000x | 722 us | 1.0x |
| CoRRE | 1,172,928 | 1.000x | as Raw | 1.0x |
| RRE | 536,616 | 0.458x | 1079 us | 1.5x |
| Hextile | 410,330 | 0.350x | 7373 us | 10.2x |
| ZRLE | 278,750 | 0.238x | 3130 us | 4.3x |
| Tight | 279,025 | 0.238x | 1694 us | 2.3x |
| Tight, JPEG level 9 | 281,600 | 0.240x | 2487 us | 3.4x |

Three things fall out of that table.

**Tight dominates ZRLE outright here.** Same bytes to a tenth of a percent,
and about half the decode time. Wherever a server offers both, we want Tight.

**CoRRE is Raw.** tigervnc answers a CoRRE request with Raw, which is why
`EMITTED` in `tests/functional/test_encodings.py` omits it. Its cost is Raw's,
because what arrives is Raw rectangles. It has no place in a default
list.

**JPEG buys nothing on this catalogue and costs exactness.** It is 2,575 bytes
*larger* than lossless Tight. That is a property of these scenes — flat fills
and palettes, which lossless filters handle better than a DCT — and would
invert on photographic content. It is why JPEG stays opt-in behind
`--jpeg-quality`, and why a JPEG rectangle nobody asked for is refused rather
than decoded: a silently lossy capture is the wrong failure for a tool whose
main job is capturing screens for comparison.

## The default list

Ordered by preference, and every entry earns its place by covering servers the
one before it does not:

- **Tight** — best bandwidth and the cheapest compressed decode. Confirmed
  emitted by tigervnc, x11vnc and libvncserver-example.
- **ZRLE** — Tight's bandwidth at about twice the decode cost, and in RFB 3.8
  core, so it is the natural second ask for a server without Tight.
- **Hextile** — older and in wider reach than Tight, and the last stop before
  giving up on compression.
- **Raw** — mandatory, and explicit here so the list reads as the full
  preference order rather than relying on the server's fallback.

Dropped: CoRRE and RRE. CoRRE is Raw in practice. RRE sends more than
Hextile (0.458x against 0.350x), and both are old enough that a server offering RRE almost certainly offers
Hextile too, so listing RRE would only change what happens on a server that
has RRE and nothing else — which the fleet has no example of.

The list is ordered by bytes, not by decode cost. RRE decodes far cheaper than
Hextile (1.5x Raw against 10.2x), and ZRLE cheaper than Hextile, so an ordering
that optimised CPU would look different. Bandwidth is why a user reaches for
these encodings; the CPU is ours to keep reasonable, and the place to do that
is our implementation, not the preference list.

`copyrect` is deliberately left out pending measurement. It is not an
alternative to the others but a complement — it encodes a moved rectangle as a
source offset — so it neither competes with Tight nor is exercised by the
scene catalogue, which never scrolls. Most viewers enable it always. It should
be added once there is a scene that moves content and a number to point at.

## What it costs users

`vncdo` sends less data and uses more CPU. Captures stay exact: every encoding
on the list is lossless. Scripts that pass `--encodings` are unaffected.

The standing risk is a server that mis-implements an encoding now requested by
default, where before everyone got Raw. CI offers the default list to every
server it runs: the functional suite's readiness probe uses it, which is how
libvncserver-example's CPIXEL quirk surfaced
([cpixel-depth-quirk.md](cpixel-depth-quirk.md)). Which servers answer with
Tight is in [decoder-architecture.md](decoder-architecture.md), and QEMU does too.
