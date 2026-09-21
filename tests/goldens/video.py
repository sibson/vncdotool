from __future__ import annotations

from typing import Dict, Tuple

from PIL import Image

from tests.goldens import scenes

WIDTH, HEIGHT = scenes.SIZE
STRIDE = WIDTH * 4

SEED = 0x5643444F
LENGTH = 2000
PLAY_KEY = "v"
PLAY_INTERVAL = 1.0 / 60

MASK = (1 << 64) - 1

LANES: Dict[str, Tuple[int, int]] = {
    "marks": (0, 40),
    "scroll": (40, 88),
    "palette": (88, 128),
    "gradient": (128, 160),
    "noise": (160, 176),
    "confetti": (176, 192),
}

PATCH_AT = (WIDTH // 2, 22)

FREEZE: Dict[str, int] = {
    "scroll": int(LENGTH * 0.25),
    "palette": int(LENGTH * 0.45),
    "gradient": int(LENGTH * 0.6),
    "noise": int(LENGTH * 0.8),
    "confetti": LENGTH,
}

QUIET = (120, 180)

TICKER_BOX = (WIDTH - 8, 0, 4, 4)

PHASE_GLYPHS = ("0", "s", "d", "x", "g", "p")
TERMINAL_GLYPH = "f"

SCROLL_STRIDES: Dict[int, int] = {1: 0, 16: 16, 64: 32}
SCROLL_SUBLANE = 16

PALETTE_SIZES = (1, 2, 4, 16, 17, 256)
PALETTE_CELL = 8
PALETTE_HOLD = 40

NOISE_TILE = 64
CONFETTI_COUNT = 40

_BLACK = bytes((0, 0, 0, 0))
_WHITE = bytes((255, 255, 255, 0))


def mix(value: int) -> int:
    value = (value + 0x9E3779B97F4A7C15) & MASK
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & MASK
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & MASK
    return value ^ (value >> 31)


def _hash(*parts: int) -> int:
    value = 0
    for part in parts:
        value = mix((value ^ (part & MASK)) & MASK)
    return value


def to_rgb(buffer: bytes) -> bytes:
    out = bytearray(len(buffer) // 4 * 3)
    out[0::3] = buffer[2::4]
    out[1::3] = buffer[1::4]
    out[2::3] = buffer[0::4]
    return bytes(out)


def to_image(buffer: bytes) -> Image.Image:
    return Image.frombytes("RGB", scenes.SIZE, to_rgb(buffer))


def phase_at(counter: int) -> int:
    return sum(1 for freeze in FREEZE.values() if counter >= freeze)


def phase_glyph(phase: int) -> str:
    return PHASE_GLYPHS[min(phase, len(PHASE_GLYPHS) - 1)]


def _patch_rows() -> Tuple[int, int]:
    top = PATCH_AT[1] - scenes.PATCH_SIZE[1] // 2
    return top, top + scenes.PATCH_SIZE[1]


def patch_box() -> Tuple[int, int, int, int]:
    top, bottom = _patch_rows()
    left = PATCH_AT[0] - scenes.PATCH_SIZE[0] // 2
    return left, top, scenes.PATCH_SIZE[0], bottom - top


def mask_ticker(image: Image.Image) -> Image.Image:
    left, top, width, height = TICKER_BOX
    masked = image.copy()
    masked.paste((0, 0, 0), (left, top, left + width, top + height))
    return masked


def dirty(counter: int) -> Tuple[Tuple[int, int], ...]:
    if counter <= 0:
        return ((0, HEIGHT),)

    spans = [(TICKER_BOX[1], TICKER_BOX[1] + TICKER_BOX[3])]
    if phase_at(counter) != phase_at(counter - 1) or (counter >= LENGTH > counter - 1):
        spans.append(_patch_rows())
    for lane, freeze in FREEZE.items():
        if _clock(lane, counter) != _clock(lane, counter - 1):
            spans.append(LANES[lane])

    merged: list = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _clock(lane: str, counter: int) -> int:
    counter = min(counter, FREEZE[lane])
    first, last = QUIET
    if counter > last:
        return counter - (last - first)
    return min(counter, first)


def _bgr(value: int) -> bytes:
    return bytes(((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF, 0))


def _fill(buffer: bytearray, top: int, bottom: int, pixel: bytes) -> None:
    buffer[top * STRIDE:bottom * STRIDE] = pixel * (WIDTH * (bottom - top))


def _scroll(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["scroll"]
    clock = _clock("scroll", counter)
    for index, (stride, offset) in enumerate(sorted(SCROLL_STRIDES.items())):
        start = top + offset
        end = min(start + SCROLL_SUBLANE, bottom)
        pattern = bytearray()
        for x in range(WIDTH):
            pattern += _bgr(_hash(seed, 0x5C, index, x // 6) & 0xFFFFFF)
        shift = (stride * clock) % WIDTH
        row = bytes(pattern[-shift * 4:] + pattern[:-shift * 4]) if shift else bytes(pattern)
        for y in range(start, end):
            buffer[y * STRIDE:(y + 1) * STRIDE] = row


def _palette(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["palette"]
    clock = _clock("palette", counter)
    size = PALETTE_SIZES[(clock // PALETTE_HOLD) % len(PALETTE_SIZES)]
    colours = [_bgr(_hash(seed, 0x7A, size, index) & 0xFFFFFF) for index in range(size)]
    columns = WIDTH // PALETTE_CELL
    for cell_top in range(top, bottom, PALETTE_CELL):
        rows = min(PALETTE_CELL, bottom - cell_top)
        row = bytearray()
        for column in range(columns):
            pick = _hash(seed, 0x7B, clock, cell_top, column) % size if size > 1 else 0
            row += colours[pick] * PALETTE_CELL
        for y in range(cell_top, cell_top + rows):
            buffer[y * STRIDE:(y + 1) * STRIDE] = bytes(row)


def _gradient(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["gradient"]
    clock = _clock("gradient", counter)
    phase = clock % WIDTH
    row = bytearray()
    for x in range(WIDTH):
        ramp = ((x + phase) * 255) // (WIDTH - 1) % 256
        row += bytes((ramp, (ramp * 2) % 256, 255 - ramp, 0))
    for y in range(top, bottom):
        buffer[y * STRIDE:(y + 1) * STRIDE] = bytes(row)


def _noise(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["noise"]
    clock = _clock("noise", counter)
    tile = _noise_tile(seed)
    offset_x = (clock * 3) % NOISE_TILE
    offset_y = (clock * 5) % NOISE_TILE
    for index, y in enumerate(range(top, bottom)):
        source = ((index + offset_y) % NOISE_TILE) * NOISE_TILE * 4
        line = tile[source:source + NOISE_TILE * 4]
        line = line[offset_x * 4:] + line[:offset_x * 4]
        repeated = line * (WIDTH // NOISE_TILE + 1)
        buffer[y * STRIDE:(y + 1) * STRIDE] = bytes(repeated[:STRIDE])


_NOISE_CACHE: Dict[int, bytes] = {}


def _noise_tile(seed: int) -> bytes:
    cached = _NOISE_CACHE.get(seed)
    if cached is None:
        tile = bytearray()
        for cell in range(NOISE_TILE * NOISE_TILE):
            tile += _bgr(_hash(seed, 0x4E, cell) & 0xFFFFFF)
        cached = bytes(tile)
        _NOISE_CACHE[seed] = cached
    return cached


def _confetti(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["confetti"]
    clock = _clock("confetti", counter)
    _fill(buffer, top, bottom, _bgr(0x101820))
    height = bottom - top
    for index in range(CONFETTI_COUNT):
        value = _hash(seed, 0xC0, clock, index)
        if (value >> 60) & 1:
            continue
        size = 4 + (value % 9)
        x = (value >> 8) % max(1, WIDTH - size)
        y = top + ((value >> 24) % max(1, height - size))
        pixel = _bgr((value >> 32) & 0xFFFFFF)
        for row in range(y, min(y + size, bottom)):
            at = row * STRIDE + x * 4
            buffer[at:at + size * 4] = pixel * size


def _ticker(buffer: bytearray, counter: int) -> None:
    left, top, width, height = TICKER_BOX
    pixel = _WHITE if counter % 2 else _BLACK
    for row in range(top, top + height):
        at = row * STRIDE + left * 4
        buffer[at:at + width * 4] = pixel * width


def _stamp_phase(buffer: bytearray, counter: int) -> None:
    glyph = TERMINAL_GLYPH if counter >= LENGTH else phase_glyph(phase_at(counter))
    image = to_image(bytes(buffer))
    scenes.stamp_patch(image, glyph, PATCH_AT)
    buffer[:] = bytearray(image.tobytes("raw", "BGRX"))


def frame(seed: int, counter: int) -> bytes:
    buffer = bytearray(WIDTH * HEIGHT * 4)
    _fill(buffer, *LANES["marks"], _bgr(0x202830))
    _scroll(buffer, seed, counter)
    _palette(buffer, seed, counter)
    _gradient(buffer, seed, counter)
    _noise(buffer, seed, counter)
    _confetti(buffer, seed, counter)
    _stamp_phase(buffer, counter)
    _ticker(buffer, counter)
    return bytes(buffer)
