"""Fixture builders shared by the per-encoding decode tests.

Bytes are hand-derived from RFC 6143 and rfbproto, apart from the bounds
this implementation chose, which are noted where they are decided. That is
enough to pin a decoder against a picture, and is not enough to call an
encoding verified against a real server -- specs/decoder-goldens.md is
where that happens.
"""
from __future__ import annotations

import unittest
from collections.abc import Collection
from struct import pack
from unittest import mock

from vncdotool import rfb
from vncdotool.client import VNCDoToolClient
from vncdotool.cursor import CursorMode
from vncdotool.const import AuthTypes, Encoding, MsgS2C

# The default PixelFormat() maps to image_mode="RGBX", so every fixture
# below is written in that wire byte order: R, G, B, pad.
PIXEL_FORMAT = rfb.PixelFormat()
BYPP = PIXEL_FORMAT.bypp
if BYPP != 4:  # every fixture below hard-codes 4-byte pixels
    raise RuntimeError(f"default PixelFormat is no longer 32bpp (bypp={BYPP}); rewrite the fixtures")


def _pixel(r: int, g: int, b: int) -> bytes:
    return bytes((r, g, b, 0))


class _FixtureClient(VNCDoToolClient):
    def setEncodings(self, list_of_encodings: Collection[Encoding]) -> None:
        pass


def make_client() -> VNCDoToolClient:
    client = _FixtureClient()
    client.transport = mock.Mock()
    client.factory = mock.Mock()
    client.factory.shared = 0
    client.factory.password = None
    # A bare Mock's attributes are all truthy, so the pseudo-encoding flags
    # need pinning to real booleans.
    client.factory.cursor = CursorMode.OMIT
    client.factory.pseudodesktop = False
    client.factory.last_rect = False
    client.factory.qemu_extended_key = False
    return client


def handshake(client: VNCDoToolClient, width: int, height: int) -> None:
    """Drive an RFB 3.3 / AuthTypes.NONE handshake + ServerInit through dataReceived."""
    client.dataReceived(b"RFB 003.003\n")
    client.dataReceived(pack("!I", AuthTypes.NONE))
    server_init = pack("!HH16sI", width, height, PIXEL_FORMAT.to_bytes(), 0)
    client.dataReceived(server_init)


def rect(x: int, y: int, w: int, h: int, encoding: Encoding, body: bytes = b"") -> bytes:
    """One FramebufferUpdate rectangle: 12-byte header + encoding-specific body."""
    return pack("!HHHHi", x, y, w, h, int(encoding)) + body


def framebuffer_update(rects: list[bytes]) -> bytes:
    header = pack("!BxH", MsgS2C.FRAMEBUFFER_UPDATE, len(rects))
    return header + b"".join(rects)


def assert_pixels(test: unittest.TestCase, image, expected: list[tuple[int, int, int]]) -> None:
    """Compare a decoded PIL image against a flat, row-major RGB pixel list."""
    width, height = image.size
    if width * height != len(expected):
        test.fail(
            f"pixel count mismatch: image is {width}x{height} ({width * height} px), "
            f"expected {len(expected)} px"
        )
    rgb = image.convert("RGB")
    for i, want in enumerate(expected):
        x, y = i % width, i // width
        got = rgb.getpixel((x, y))
        if got != want:
            test.fail(f"pixel mismatch at ({x}, {y}): got {got} want {want}")
