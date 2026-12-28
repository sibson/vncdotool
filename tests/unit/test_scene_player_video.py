import importlib
import sys
import unittest
from typing import List, Tuple
from unittest import mock

from tests.goldens import video


def _uploads(first: int, last: int) -> List[Tuple[int, int]]:
    with mock.patch.dict(sys.modules, {"Xlib": mock.MagicMock()}):
        with mock.patch.object(sys, "path", list(sys.path)):
            scene_player = importlib.import_module("tests.goldens.scene_player")
        sys.modules.pop("tests.goldens.scene_player")

    uploads: List[Tuple[int, int]] = []

    class RecordingPlayer(scene_player.ScenePlayer):  # type: ignore[name-defined, misc]
        def __init__(self) -> None:
            self.shown = video.frame(video.SEED, first - 1)
            self.next_frame = 0.0

        def _put(self, top: int, bottom: int) -> None:
            uploads.append((top, bottom))

    player = RecordingPlayer()
    for counter in range(first, last + 1):
        player.advance(counter)
    return uploads


class TestUploads(unittest.TestCase):
    def test_a_frozen_lane_is_not_uploaded_again(self) -> None:
        for name, freeze in video.FREEZE.items():
            if freeze == video.LENGTH:
                continue
            with self.subTest(lane=name):
                uploads = _uploads(freeze, freeze + 5)
                self.assertEqual(uploads.count(video.LANES[name]), 1)

    def test_the_quiet_stretch_uploads_nothing(self) -> None:
        first, last = video.QUIET
        self.assertEqual(_uploads(first + 1, last), [])
