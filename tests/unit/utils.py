"""Fixture builders shared by the per-encoding decode tests.

Bytes are hand-derived from RFC 6143 and rfbproto, apart from the bounds
this implementation chose, which are noted where they are decided. That is
enough to pin a decoder against a picture, and is not enough to call an
encoding verified against a real server -- specs/decoder-goldens.md is
where that happens.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from struct import pack
from unittest import mock

from PIL import Image

from vncdotool import pixelformat, rfb
from vncdotool.client import VNCDoToolClient, VNCDoToolFactory
from vncdotool.const import AuthTypes, Encoding, MsgS2C
from vncdotool.webm import WebMWriter

# The default PixelFormat() maps to image_mode="RGBX", so every fixture
# below is written in that wire byte order: R, G, B, pad.
PIXEL_FORMAT = rfb.PixelFormat()
BYPP = PIXEL_FORMAT.bypp
if BYPP != 4:  # every fixture below hard-codes 4-byte pixels
    raise RuntimeError(
        f"default PixelFormat is no longer 32bpp (bypp={BYPP}); rewrite the fixtures"
    )

GRID_4X4 = [
    (10, 20, 30), (40, 50, 60), (70, 80, 90), (100, 110, 120),
    (130, 140, 150), (160, 170, 180), (190, 200, 210), (220, 230, 240),
    (5, 15, 25), (35, 45, 55), (65, 75, 85), (95, 105, 115),
    (125, 135, 145), (155, 165, 175), (185, 195, 205), (215, 225, 235),
]  # fmt: skip


def _pixel(r: int, g: int, b: int) -> bytes:
    return bytes((r, g, b, 0))


def make_client(
    protocol: type[VNCDoToolClient] = VNCDoToolClient,
    pixel_format: str | None = None,
    jpeg_quality: int | None = None,
) -> VNCDoToolClient:
    factory = VNCDoToolFactory()
    factory.protocol = protocol
    factory.pixel_format = pixelformat.PIXEL_FORMATS[pixel_format] if pixel_format else None
    factory.jpeg_quality = jpeg_quality
    client = factory.buildProtocol(None)
    client.transport = mock.Mock()
    return client


def handshake(
    client: rfb.RFBClient, width: int, height: int, banner: bytes = b"RFB 003.003\n"
) -> None:
    """Drive an AuthTypes.NONE handshake + ServerInit through dataReceived."""
    client.dataReceived(banner)
    if banner < b"RFB 003.007\n":
        client.dataReceived(pack("!I", AuthTypes.NONE))
    else:
        client.dataReceived(bytes([1, AuthTypes.NONE]))
        client.dataReceived(bytes(4))  # SecurityResult: OK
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


class WatchedVideo(WebMWriter):
    def __init__(self, path: Path, image: Image.Image, started_ns: int) -> None:
        super().__init__(path, image, started_ns)
        self.frames = [image]
        self.times = [0]
        self.closed = False

    def write(self, image: Image.Image, milliseconds: int) -> None:
        super().write(image, milliseconds)
        self.frames.append(image)
        self.times.append(milliseconds)

    def close(self, milliseconds: int) -> None:
        super().close(milliseconds)
        self.closed = True


def watch_videos(case: unittest.TestCase) -> dict[Path, WatchedVideo]:
    videos: dict[Path, WatchedVideo] = {}

    def make(path: Path, image: Image.Image, started_ns: int) -> WatchedVideo:
        videos[path] = WatchedVideo(path, image, started_ns)
        return videos[path]

    patch = mock.patch("vncdotool.recorder.WebMWriter", make)
    patch.start()
    case.addCleanup(patch.stop)
    return videos
