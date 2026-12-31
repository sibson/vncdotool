from __future__ import annotations

from functools import lru_cache
from itertools import product

from .errors import DecodeError


@lru_cache(maxsize=64)
def packed_index_tables(
    palette: tuple[bytes, ...], bits: int
) -> tuple[tuple[bytes, ...], tuple[bytes, ...] | None]:
    """Each of the 256 bytes a packed-index row can hold, as its pixels.

    The second table flags the same pixels, one byte apiece, where the index
    behind one is undefined. It is None when the palette fills the index
    space, where no byte can hold a bad index.
    """
    spare = (1 << bits) - len(palette)
    per_byte = 8 // bits
    pixels = palette + (bytes(len(palette[0])),) * spare
    expanded = tuple(map(b"".join, product(pixels, repeat=per_byte)))
    if not spare:
        return expanded, None
    flags = (b"\0",) * len(palette) + (b"\1",) * spare
    return expanded, tuple(map(b"".join, product(flags, repeat=per_byte)))


class RectBuffer:
    def __init__(
        self, width: int, height: int, bypp: int, backing: bytearray | None = None
    ) -> None:
        self.width = width
        self.height = height
        self.bypp = bypp
        needed = width * height * bypp
        if backing is None:
            backing = bytearray(needed)
        elif len(backing) < needed:
            raise ValueError(f"backing too small: need {needed} bytes, got {len(backing)}")
        self._backing = backing
        self._nbytes = needed
        # A decoder that fills the whole rectangle in one blit -- a Hextile or
        # ZRLE rectangle of a single tile -- hands over a buffer we can pass
        # straight to the client, so hold the reference instead of copying it
        # in and back out.
        self._whole: bytes | None = None
        # The backing is reused across rectangles, so it arrives holding the
        # previous one. A write covering the whole buffer replaces all of it;
        # anything narrower has to clear it first.
        self._covered = False

    def _check_bounds(self, x: int, y: int, w: int, h: int) -> None:
        if x < 0 or y < 0 or w < 0 or h < 0:
            raise DecodeError(f"negative rect: x={x}, y={y}, w={w}, h={h}")
        if x + w > self.width or y + h > self.height:
            raise DecodeError(
                f"rect ({x}, {y}, {w}, {h}) extends past buffer bounds ({self.width}x{self.height})"
            )

    def blit(self, x: int, y: int, w: int, h: int, pixels: bytes) -> None:
        if x == 0 and y == 0 and w == self.width and h == self.height:
            expected = self._nbytes
            if len(pixels) != expected:
                raise DecodeError(f"blit expected {expected} bytes, got {len(pixels)}")
            self._whole = bytes(pixels)
            self._covered = True
            return

        self._check_bounds(x, y, w, h)
        expected = w * h * self.bypp
        if len(pixels) != expected:
            raise DecodeError(f"blit expected {expected} bytes, got {len(pixels)}")
        self._materialize()
        self._clear()

        stride = self.width * self.bypp
        row_bytes = w * self.bypp
        buf = self._backing

        if x == 0 and w == self.width:
            # Contiguous rows: one slice assignment instead of h separate copies.
            offset = y * stride
            buf[offset : offset + expected] = pixels
            return

        x_off = x * self.bypp
        for row in range(h):
            dst = (y + row) * stride + x_off
            src = row * row_bytes
            buf[dst : dst + row_bytes] = pixels[src : src + row_bytes]

    def fill(self, x: int, y: int, w: int, h: int, color: bytes) -> None:
        width = self.width
        bypp = self.bypp
        if x < 0 or y < 0 or w < 0 or h < 0 or x + w > width or y + h > self.height:
            self._check_bounds(x, y, w, h)
        if len(color) != bypp:
            raise DecodeError(f"fill color must be {bypp} bytes, got {len(color)}")
        if self._whole is not None:
            self._materialize()
        if not self._covered:
            if not (x == 0 and y == 0 and w == width and h == self.height):
                self._clear()
            self._covered = True

        stride = width * bypp
        row = color * w
        buf = self._backing
        dst = y * stride + x * bypp

        if h == 1:
            buf[dst : dst + len(row)] = row
        elif w == width:
            buf[dst : dst + h * stride] = row * h
        else:
            row_bytes = len(row)
            for dst in range(dst, dst + h * stride, stride):
                buf[dst : dst + row_bytes] = row

    def _clear(self) -> None:
        if self._covered:
            return
        self._backing[: self._nbytes] = bytes(self._nbytes)
        self._covered = True

    def _materialize(self) -> None:
        """Write a held whole-rectangle blit into the backing, so a later
        partial write has something to write into."""
        if self._whole is None:
            return
        self._backing[: self._nbytes] = self._whole
        self._whole = None

    def tobytes(self) -> bytes:
        if self._whole is not None:
            return self._whole
        return bytes(self._backing[: self._nbytes])
