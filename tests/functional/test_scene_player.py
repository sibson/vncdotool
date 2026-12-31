"""The in-container scene player, exercised through a real server."""
from __future__ import annotations

import tempfile
from pathlib import Path

from PIL import Image

from tests import TestCaseMixin
from tests.goldens import click_targets, scenes, video

from .utils import (
    SCENE_SERVERS,
    TIGERVNC,
    FleetTestCase,
    VNCServer,
    awaiting,
    reset_to_scene_zero,
    run_vncdo,
)


class ShowsScenes(TestCaseMixin):
    server: VNCServer

    def _show(self, scene: str, *action: str) -> Image.Image:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "screen.png"
            result = run_vncdo(self.server, *action, *awaiting(scene), "capture", str(path))
            if result.returncode != 0:
                self.fail(f"{self.server.name}: vncdo failed ({result.returncode}): {result.stderr}")
            return Image.open(path).copy()


class TestScenePlayer(ShowsScenes, FleetTestCase):
    server = TIGERVNC

    def test_serves_the_golden_geometry(self) -> None:
        self.assertEqual(self._show("0", "key", "0").size, scenes.SIZE)

    def test_a_scene_key_changes_the_screen(self) -> None:
        reset = self._show("0", "key", "0")
        solid = self._show("s", "key", "s")
        self.assertNotEqual(reset.tobytes(), solid.tobytes())

    def test_the_patch_names_the_key_that_was_pressed(self) -> None:
        for key in ("0", "s", "d", "g"):
            with self.subTest(key=key):
                self.assertEqual(scenes.read_patch(self._show(key, "key", key)), key)

    def test_a_shifted_key_selects_the_same_scene(self) -> None:
        reset_to_scene_zero(self, self.server)
        self.assertEqual(scenes.read_patch(self._show("s", "key", "S")), "s")

    def test_a_scene_key_stops_the_video(self) -> None:
        action = ("key", video.PLAY_KEY, "pause", "0.5", "key", "s", "stable", "2")
        self.assertEqual(scenes.read_patch(self._show("s", *action)), "s")


CLICKED_SCENE = "s"


class ClickSelectsAScene(ShowsScenes):
    def test_a_click_selects_the_scene_under_it(self) -> None:
        reset_to_scene_zero(self, self.server)
        x, y = click_targets.click_target(CLICKED_SCENE)
        screen = self._show(CLICKED_SCENE, "move", str(x), str(y), "click", "1")
        self.assertEqual(scenes.read_patch(screen), CLICKED_SCENE)


for _server in SCENE_SERVERS:
    if _server.skip_pointer_tests:
        continue
    _name = "TestClick_" + _server.name.replace("-", "_")
    globals()[_name] = type(
        _name, (ClickSelectsAScene, FleetTestCase), {"server": _server, "__module__": __name__}
    )
