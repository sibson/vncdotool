import importlib
import sys
import unittest
from typing import List, Tuple
from unittest import mock

from tests import TestCaseMixin
from tests.goldens import video


def _uploads(first: int, last: int) -> List[Tuple[int, int]]:
    with mock.patch.dict(sys.modules, {"Xlib": mock.MagicMock()}):
        with mock.patch.object(sys, "path", list(sys.path)):
            scene_player = importlib.import_module("tests.goldens.scene_player")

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


class FrozenLane(TestCaseMixin):
    lane: str
    freeze: int

    def test_is_not_uploaded_again(self) -> None:
        uploads = _uploads(self.freeze, self.freeze + 5)
        self.assertEqual(uploads.count(video.LANES[self.lane]), 1)


class TestQuiet(unittest.TestCase):
    def test_the_quiet_stretch_uploads_nothing(self) -> None:
        first, last = video.QUIET
        self.assertEqual(_uploads(first + 1, last), [])


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: object
) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestQuiet))
    for name, freeze in video.FREEZE.items():
        if freeze == video.LENGTH:
            continue
        case = type(
            f"TestFrozen_{name}",
            (FrozenLane, unittest.TestCase),
            {"lane": name, "freeze": freeze},
        )
        suite.addTest(case("test_is_not_uploaded_again"))
    return suite
