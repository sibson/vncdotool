from __future__ import annotations

import unittest
from struct import pack
from unittest import mock

from vncdotool.const import Encoding

from tests.unit.utils import (
    GRID_4X4,
    _pixel,
    assert_pixels,
    framebuffer_update,
    handshake,
    make_client,
    rect,
)


class TestCopyRect(unittest.TestCase):
    def setUp(self) -> None:
        self.client = make_client()

    def test_copyrect_copies_the_source_region_and_leaves_it_intact(self) -> None:
        width = height = 4
        handshake(self.client, width, height)

        raw_body = b"".join(_pixel(*p) for p in GRID_4X4)
        raw_rect = rect(0, 0, width, height, Encoding.RAW, raw_body)
        copy_body = pack("!HH", 0, 0)
        copy_rect = rect(2, 2, 2, 2, Encoding.COPY_RECTANGLE, copy_body)
        self.client.dataReceived(framebuffer_update([raw_rect, copy_rect]))

        expected = list(GRID_4X4)
        for sy in range(2):
            for sx in range(2):
                expected[(2 + sy) * width + (2 + sx)] = GRID_4X4[sy * width + sx]
        self.assertIsNotNone(self.client.screen)
        assert_pixels(self, self.client.screen, expected)

    def test_a_source_past_the_bottom_edge_is_refused(self) -> None:
        client = self.client
        handshake(client, 8, 8)
        client.vncProtocolError = mock.Mock()
        client.dataReceived(
            framebuffer_update([rect(0, 0, 4, 4, Encoding.COPY_RECTANGLE, pack("!HH", 0, 6))])
        )
        client.vncProtocolError.assert_called_once()

    def test_a_source_touching_the_bottom_and_right_edges_is_copied(self) -> None:
        client = self.client
        handshake(client, 8, 8)
        client.copyRectangle = mock.Mock()
        client.dataReceived(
            framebuffer_update([rect(0, 0, 4, 4, Encoding.COPY_RECTANGLE, pack("!HH", 4, 4))])
        )
        client.copyRectangle.assert_called_once_with(4, 4, 0, 0, 4, 4)


if __name__ == "__main__":
    unittest.main()
