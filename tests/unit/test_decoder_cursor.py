from __future__ import annotations

import unittest
from unittest import mock

from PIL import Image

from vncdotool.const import Encoding
from vncdotool.cursor import CursorMode

from tests.unit.utils import (
    _pixel,
    assert_pixels,
    framebuffer_update,
    handshake,
    make_client,
    rect,
)


class TestCursor(unittest.TestCase):
    def setUp(self) -> None:
        self.client = make_client()
        # Without --localcursor the shape is decoded and then discarded.
        self.client.factory.cursor = CursorMode.LOCAL

    # 2x2 image at hotspot (1, 1). MASK_2X2 is MSB-first, one bit per
    # pixel; 0b11000000 flags both columns of each row valid.
    IMAGE_2X2 = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
    MASK_2X2 = bytes([0b11000000, 0b11000000])

    def test_cursor_sets_image_mask_and_hotspot(self) -> None:
        handshake(self.client, 4, 4)

        body = b"".join(_pixel(*p) for p in self.IMAGE_2X2) + self.MASK_2X2
        cursor_rect = rect(1, 1, 2, 2, Encoding.PSEUDO_CURSOR, body)
        self.client.dataReceived(framebuffer_update([cursor_rect]))

        self.assertIsNotNone(self.client.cursor)
        assert_pixels(self, self.client.cursor, self.IMAGE_2X2)
        self.assertEqual(self.client.cfocus, (1, 1))
        self.assertEqual(self.client.rectanglePos, [(1, 1, 2, 2)])

    def test_a_cursor_larger_than_the_framebuffer_is_refused_before_buffering(self) -> None:
        self.client.vncProtocolError = mock.Mock()
        handshake(self.client, 4, 4)

        self.client.dataReceived(
            framebuffer_update([rect(0, 0, 0xFFFF, 0xFFFF, Encoding.PSEUDO_CURSOR, b"")])
        )

        self.client.vncProtocolError.assert_called_once()

    def test_the_hotspot_and_the_mask_place_the_shape(self) -> None:
        client = self.client
        handshake(client, 4, 4)
        red, green = (255, 0, 0), (0, 255, 0)
        body = b"".join(_pixel(*p) for p in (red, green, green, red)) + bytes([0x80, 0x40])
        client.dataReceived(
            framebuffer_update([
                rect(0, 0, 4, 4, Encoding.RAW, _pixel(0, 0, 0) * 16),
                rect(1, 1, 2, 2, Encoding.PSEUDO_CURSOR, body),
            ])
        )  # fmt: skip
        client.x, client.y = 2, 2
        expected = Image.new("RGB", (4, 4))
        expected.putpixel((1, 1), red)
        expected.putpixel((2, 2), red)
        self.assertEqual(client.renderScreen().convert("RGB").tobytes(), expected.tobytes())


if __name__ == "__main__":
    unittest.main()
