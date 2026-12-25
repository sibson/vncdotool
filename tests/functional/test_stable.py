"""`stable` and `rstable` against a real server.

The window and the timeout are what is actually asserted here. The scene
player repaints asynchronously to the key event, by more than half a second
on a loaded machine, and `stable` cannot tell a repaint that has not started
from one that has finished. So every test waits for its scene with `expect`
first, and the two scene tests are smoke over a live server, not proof that
`stable` closes a race. Demonstrating that needs a fixture that animates and
then stops, which the scene player is not.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from PIL import Image

from tests.goldens import scenes

from .utils import TIGERVNC, FleetTestCase, awaiting, reset_to_scene_zero, run_vncdo


class TestStable(FleetTestCase):
    server = TIGERVNC

    def setUp(self) -> None:
        super().setUp()
        reset_to_scene_zero(self, self.server)

    def run_ok(self, *args: str, timeout: float | None = None):
        result = run_vncdo(self.server, *args, timeout=timeout)
        self.assertEqual(
            result.returncode,
            0,
            f"`vncdo {' '.join(args)}` exited {result.returncode}, "
            f"stderr:\n{result.stderr}",
        )
        return result

    def capture(self, *args: str) -> Image.Image:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "screen.png"
            self.run_ok(*args, "capture", str(path))
            return Image.open(path).copy()

    def test_waits_out_the_window_it_was_given(self) -> None:
        started = time.monotonic()
        self.run_ok("stable", "1.5", "0")
        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 1.5)

    def test_a_capture_behind_stable_still_shows_the_scene(self) -> None:
        screen = self.capture("key", "s", *awaiting("s"), "stable", "0.5", "0")

        self.assertEqual(scenes.read_patch(screen), "s")

    def test_a_capture_behind_rstable_still_shows_the_scene(self) -> None:
        width, height = scenes.SIZE

        screen = self.capture(
            "key", "d", *awaiting("d"), "rstable", "0.5", "0", "0", str(width), str(height), "0"
        )

        self.assertEqual(scenes.read_patch(screen), "d")

    def test_a_window_longer_than_the_timeout_is_waited_out(self) -> None:
        result = run_vncdo(self.server, "--timeout", "1", "stable", "3", "0")

        self.assertEqual(
            result.returncode, 0, f"stderr:\n{result.stderr}"
        )
