from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from vncdotool.webm import (
    CLUSTER,
    CUE_CLUSTER_POSITION,
    CUE_POINT,
    CUE_TIME,
    CUE_TRACK,
    CUE_TRACK_POSITIONS,
    CUES,
    DOC_TYPE,
    PIXEL_HEIGHT,
    PIXEL_WIDTH,
    SEGMENT,
    UNKNOWN_SIZE,
    WebMWriter,
    _element,
    _ident,
    _uint,
)


class TestWhatPlaybackDoesNotShow(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "run.webm")

    def record(self) -> bytes:
        writer = WebMWriter(self.path, Image.new("RGB", (160, 120), "red"), started_ns=0)
        writer.write(Image.new("RGB", (160, 120), "white"), 200)
        writer.write(Image.new("RGB", (160, 120), "blue"), 400)
        writer.close(1000)
        return self.path.read_bytes()

    def test_the_header_says_webm_and_the_size(self) -> None:
        data = self.record()
        self.assertIn(_element(DOC_TYPE, b"webm"), data)
        self.assertIn(_uint(PIXEL_WIDTH, 160) + _uint(PIXEL_HEIGHT, 120), data)

    def test_each_frame_has_a_cue_with_its_time_and_place(self) -> None:
        data = self.record()
        segment = data.index(_ident(SEGMENT)) + len(_ident(SEGMENT)) + len(UNKNOWN_SIZE)
        clusters = [
            found.start() - segment for found in re.finditer(re.escape(_ident(CLUSTER)), data)
        ]
        cues = [
            _element(
                CUE_POINT,
                _uint(CUE_TIME, milliseconds),
                _element(
                    CUE_TRACK_POSITIONS, _uint(CUE_TRACK, 1), _uint(CUE_CLUSTER_POSITION, position)
                ),
            )
            for milliseconds, position in zip((0, 200, 400, 1000), clusters, strict=True)
        ]
        self.assertTrue(data.endswith(_element(CUES, *cues)))

    def test_a_screen_too_big_to_encode_leaves_an_existing_file_alone(self) -> None:
        self.path.write_bytes(b"an older video")
        with self.assertRaises(ValueError):
            WebMWriter(self.path, Image.new("RGB", (16400, 10)), started_ns=0)
        self.assertEqual(self.path.read_bytes(), b"an older video")

    def test_a_first_write_that_fails_closes_the_file(self) -> None:
        file = mock.Mock(**{"write.side_effect": OSError(28, "No space left on device")})
        with (
            mock.patch("vncdotool.webm.open", create=True, return_value=file),
            self.assertRaisesRegex(OSError, "No space"),
        ):
            WebMWriter(self.path, Image.new("RGB", (160, 120)), started_ns=0)
        file.close.assert_called_once_with()
