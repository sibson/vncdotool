from __future__ import annotations

from functools import lru_cache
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

PHASE_GLYPHS = ("0", "s", "d", "x", "g", "f")
TERMINAL_GLYPH = PHASE_GLYPHS[-1]

SCROLL_STRIDES = (1, 16, 64)
SCROLL_SUBLANE = 16

PALETTE_SIZES = (1, 2, 4, 16, 17, 256)
PALETTE_CELL = 8
PALETTE_HOLD = 40

NOISE_TILE = 64
CONFETTI_COUNT = 40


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


def to_image(buffer: bytes) -> Image.Image:
    return Image.frombytes("RGB", scenes.SIZE, buffer, "raw", "BGRX")


def phase_at(counter: int) -> int:
    return sum(1 for freeze in FREEZE.values() if counter >= freeze)


def _clock(lane: str, counter: int) -> int:
    counter = min(counter, FREEZE[lane])
    first, last = QUIET
    if counter > last:
        return counter - (last - first)
    return min(counter, first)


def _bgr(value: int) -> bytes:
    return bytes(((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF, 0))


def _fill(buffer: bytearray, top: int, bottom: int, row: bytes) -> None:
    buffer[top * STRIDE : bottom * STRIDE] = row * (bottom - top)


@lru_cache(maxsize=None)
def _scroll_row(seed: int, index: int) -> bytes:
    return b"".join(_bgr(_hash(seed, 0x5C, index, x // 6)) for x in range(WIDTH))


def _scroll(buffer: bytearray, seed: int, counter: int) -> None:
    top, _ = LANES["scroll"]
    clock = _clock("scroll", counter)
    for index, stride in enumerate(SCROLL_STRIDES):
        start = top + index * SCROLL_SUBLANE
        row = _scroll_row(seed, index)
        shift = (stride * clock) % WIDTH * 4
        _fill(buffer, start, start + SCROLL_SUBLANE, row[-shift:] + row[:-shift])


def _palette(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["palette"]
    clock = _clock("palette", counter)
    size = PALETTE_SIZES[(clock // PALETTE_HOLD) % len(PALETTE_SIZES)]
    colours = [_bgr(_hash(seed, 0x7A, size, index)) for index in range(size)]
    for cell_top in range(top, bottom, PALETTE_CELL):
        row = b"".join(
            colours[_hash(seed, 0x7B, clock, cell_top, column) % size] * PALETTE_CELL
            for column in range(WIDTH // PALETTE_CELL)
        )
        _fill(buffer, cell_top, cell_top + PALETTE_CELL, row)


def _gradient(buffer: bytearray, counter: int) -> None:
    phase = _clock("gradient", counter) % WIDTH
    row = bytearray()
    for x in range(WIDTH):
        ramp = ((x + phase) * 255) // (WIDTH - 1) % 256
        row += bytes((ramp, (ramp * 2) % 256, 255 - ramp, 0))
    _fill(buffer, *LANES["gradient"], bytes(row))


@lru_cache(maxsize=None)
def _noise_tile(seed: int) -> bytes:
    return b"".join(_bgr(_hash(seed, 0x4E, cell)) for cell in range(NOISE_TILE * NOISE_TILE))


def _noise(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["noise"]
    clock = _clock("noise", counter)
    tile = _noise_tile(seed)
    shift = (clock * 3) % NOISE_TILE * 4
    for index, y in enumerate(range(top, bottom)):
        source = ((index + clock * 5) % NOISE_TILE) * NOISE_TILE * 4
        line = tile[source : source + NOISE_TILE * 4]
        _fill(buffer, y, y + 1, (line[shift:] + line[:shift]) * (WIDTH // NOISE_TILE))


def _confetti(buffer: bytearray, seed: int, counter: int) -> None:
    top, bottom = LANES["confetti"]
    clock = _clock("confetti", counter)
    _fill(buffer, top, bottom, _bgr(0x101820) * WIDTH)
    for index in range(CONFETTI_COUNT):
        value = _hash(seed, 0xC0, clock, index)
        if (value >> 60) & 1:
            continue
        size = 4 + (value % 9)
        x = (value >> 8) % (WIDTH - size)
        y = top + (value >> 24) % (bottom - top - size)
        for row in range(y, y + size):
            at = row * STRIDE + x * 4
            buffer[at : at + size * 4] = _bgr(value >> 32) * size


def _stamp_phase(buffer: bytearray, counter: int) -> None:
    image = to_image(bytes(buffer))
    scenes.stamp_patch(image, PHASE_GLYPHS[phase_at(counter)], PATCH_AT)
    buffer[:] = image.tobytes("raw", "BGRX")


def frame(seed: int, counter: int) -> bytes:
    buffer = bytearray(STRIDE * HEIGHT)
    _fill(buffer, *LANES["marks"], _bgr(0x202830) * WIDTH)
    _scroll(buffer, seed, counter)
    _palette(buffer, seed, counter)
    _gradient(buffer, counter)
    _noise(buffer, seed, counter)
    _confetti(buffer, seed, counter)
    _stamp_phase(buffer, counter)
    return bytes(buffer)
