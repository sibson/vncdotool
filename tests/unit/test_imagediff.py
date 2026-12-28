import os
import tempfile
import unittest
from typing import Tuple, Union
from unittest import mock

from PIL import Image

from tests.functional.imagediff import assert_images_match

BLACK = Image.new("RGB", (4, 4))


class TestAssertImagesMatch(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"VNCDOTOOL_SCREENSHOT_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def _match(
        self, colour: Tuple[int, int, int], tolerance: Union[int, Tuple[int, int, int]]
    ) -> None:
        captured = Image.new("RGB", BLACK.size, colour)
        assert_images_match(self, captured, BLACK, "test", tolerance=tolerance)

    def test_each_channel_may_differ_by_its_own_bound(self) -> None:
        self._match((7, 3, 7), (7, 3, 7))

    def test_a_channel_past_its_own_bound_fails(self) -> None:
        with self.assertRaises(AssertionError):
            self._match((0, 4, 0), (7, 3, 7))

    def test_one_number_bounds_every_channel(self) -> None:
        self._match((0, 7, 0), 7)
        with self.assertRaises(AssertionError):
            self._match((0, 8, 0), 7)
