"""Slicing a recorded server stream into labelled golden steps."""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from struct import pack

from PIL import Image

from tests.goldens import distill, scenes
from vncdotool import pixelformat, rfb
from vncdotool.const import AuthTypes, Encoding, MsgS2C
from vncdotool.decoders.tight import JPEG
from tests.unit.utils import framebuffer_update, rect

PIXEL_FORMAT = rfb.PixelFormat()
# Large enough for a whole glyph patch, which stamp_patch refuses to clip.
SIZE = (64, 64)


def handshake_bytes(pixel_format: rfb.PixelFormat = PIXEL_FORMAT) -> bytes:
    """What vnclog records before the first framebuffer update."""
    return (
        b"RFB 003.003\n"
        + pack("!I", AuthTypes.NONE)
        + pack("!HH16sI", SIZE[0], SIZE[1], pixel_format.to_bytes(), len(b"golden"))
        + b"golden"
    )


def raw_update(image: Image.Image) -> bytes:
    header = pack("!BxH", MsgS2C.FRAMEBUFFER_UPDATE, 1)
    rectangle = pack("!HHHHi", 0, 0, SIZE[0], SIZE[1], Encoding.RAW)
    return header + rectangle + image.convert("RGB").tobytes("raw", "RGBX")


def compact(length: int) -> bytes:
    """*length* in the wire's compact representation (specs/tight-wire.md
    section 6).
    """
    out = bytearray()
    while True:
        byte, length = length & 0x7F, length >> 7
        out.append(byte | (0x80 if length else 0))
        if not length:
            return bytes(out)


def tight_jpeg_update(image: Image.Image) -> bytes:
    payload = io.BytesIO()
    image.convert("RGB").save(payload, "JPEG", quality=100)
    jfif = payload.getvalue()
    header = pack("!BxH", MsgS2C.FRAMEBUFFER_UPDATE, 1)
    rectangle = pack("!HHHHi", 0, 0, SIZE[0], SIZE[1], Encoding.TIGHT)
    return header + rectangle + bytes([JPEG << 4]) + compact(len(jfif)) + jfif


def unknown_encoding_update() -> bytes:
    header = pack("!BxH", MsgS2C.FRAMEBUFFER_UPDATE, 1)
    return header + pack("!HHHHi", 0, 0, SIZE[0], SIZE[1], 0x4242)


def desktop_size_update() -> bytes:
    cursor = rect(0, 0, 0, 0, Encoding.PSEUDO_CURSOR)
    size = pack("!BxxxIHHHHI", 1, 0, 0, 0, SIZE[0], SIZE[1], 0)
    return framebuffer_update(
        [cursor, rect(0, 0, SIZE[0], SIZE[1], Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE, size)]
    )


def screen(key: str) -> Image.Image:
    image = Image.new("RGB", SIZE, (10, 20, 30))
    scenes.stamp_patch(image, key)
    return image


class TestSplit(unittest.TestCase):
    def test_init_stops_at_the_first_update(self) -> None:
        init, _ = distill.split(handshake_bytes() + raw_update(screen("0")), "rgbx8888")
        self.assertEqual(init, handshake_bytes())

    def test_one_step_per_update(self) -> None:
        stream = handshake_bytes() + raw_update(screen("0")) + raw_update(screen("s"))
        _, steps = distill.split(stream, "rgbx8888")
        self.assertEqual([step.index for step in steps], [1, 2])

    def test_a_scene_split_across_updates_is_one_step(self) -> None:
        # A server may answer one key with several updates, and the driver
        # polls for them, so the patch rather than the framing says where a
        # scene ends.
        first, second = raw_update(screen("0")), raw_update(screen("s"))
        stream = handshake_bytes() + first + raw_update(screen("0")) + second
        _, steps = distill.split(stream, "rgbx8888")
        self.assertEqual([step.key for step in steps], ["0", "s"])
        self.assertEqual(steps[0].data, first + raw_update(screen("0")))
        self.assertEqual(steps[1].data, second)

    def test_steps_are_labelled_by_the_patch(self) -> None:
        stream = handshake_bytes() + raw_update(screen("0")) + raw_update(screen("d"))
        _, steps = distill.split(stream, "rgbx8888")
        self.assertEqual([step.key for step in steps], ["0", "d"])

    def test_a_step_holds_exactly_its_own_update_bytes(self) -> None:
        first, second = raw_update(screen("0")), raw_update(screen("s"))
        _, steps = distill.split(handshake_bytes() + first + second, "rgbx8888")
        self.assertEqual([step.data for step in steps], [first, second])

    def test_an_unstamped_frame_has_no_key(self) -> None:
        _, steps = distill.split(
            handshake_bytes() + raw_update(Image.new("RGB", SIZE, (1, 2, 3))), "rgbx8888"
        )
        self.assertIsNone(steps[0].key)

    def test_updates_before_the_first_painted_one_join_its_step(self) -> None:
        sizes = desktop_size_update() + desktop_size_update()
        first, second = raw_update(screen("0")), raw_update(screen("s"))
        _, steps = distill.split(handshake_bytes() + sizes + first + second, "rgbx8888")
        self.assertEqual([step.key for step in steps], ["0", "s"])
        self.assertEqual([step.data for step in steps], [sizes + first, second])

    def test_the_requested_format_reads_the_bytes_the_server_sent(self) -> None:
        stream = handshake_bytes(pixelformat.PIXEL_FORMATS["bgrx8888"]) + raw_update(screen("s"))
        _, steps = distill.split(stream, "rgbx8888")
        self.assertEqual([step.key for step in steps], ["s"])

    def test_the_requested_quality_level_admits_a_jpeg_rectangle(self) -> None:
        stream = handshake_bytes() + tight_jpeg_update(screen("d"))
        _, steps = distill.split(stream, "rgbx8888", jpeg_quality=9)
        self.assertEqual([step.key for step in steps], ["d"])

    def test_a_jpeg_rectangle_without_a_quality_level_raises(self) -> None:
        stream = handshake_bytes() + tight_jpeg_update(screen("d"))
        with self.assertRaisesRegex(ValueError, "JPEG Quality Level"):
            distill.split(stream, "rgbx8888")

    def test_a_stream_that_stops_decoding_raises_rather_than_truncating(self) -> None:
        stream = handshake_bytes() + raw_update(screen("0")) + unknown_encoding_update()
        with self.assertRaisesRegex(ValueError, "stopped decoding after 1 updates"):
            distill.split(stream, "rgbx8888")


class TestWriteFixture(unittest.TestCase):
    def test_writes_one_pair_per_step_plus_conditions(self) -> None:
        stream = handshake_bytes() + raw_update(screen("0")) + raw_update(screen("s"))
        init, steps = distill.split(stream, "rgbx8888")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "fixture"
            distill.write_fixture(directory, init, steps, {"server": "tigervnc"})
            self.assertEqual(gzip.decompress((directory / "init.bin.gz").read_bytes()), init)
            self.assertTrue((directory / "step-01-0.bin.gz").exists())
            self.assertTrue((directory / "step-02-s.bin.gz").exists())
            self.assertEqual(
                json.loads((directory / "conditions.json").read_text())["server"], "tigervnc"
            )


if __name__ == "__main__":
    unittest.main()
