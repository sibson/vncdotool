#!/usr/bin/env python3
"""Fullscreen X client that blits a committed scene PNG per keypress."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Optional

from PIL import Image
from Xlib import X, display

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

DEFAULT_SCENE_DIR = Path(__file__).resolve().parent / "scenes"
# Keeps each PutImage request under the server's maximum request length.
BAND_ROWS = 32


def _to_zpixmap(image: Image.Image) -> bytes:
    """Depth-24 ZPixmap data: B, G, R, pad per pixel on an LSBFirst server."""
    return image.convert("RGB").tobytes("raw", "BGRX")


class ScenePlayer:
    def __init__(self, scene_dir: Path) -> None:
        self.scene_dir = scene_dir
        self.video: Optional[int] = None
        self.next_frame = 0.0
        self.display = display.Display()
        if self.display.display.info.image_byte_order != 0:
            raise SystemExit("scene_player: X server is not LSBFirst; ZPixmap byte order would be wrong")
        screen = self.display.screen()
        self.screen_image: Image.Image = Image.open(self.scene_dir / "0.png")
        width, height = self.screen_image.size
        self.window = screen.root.create_window(
            0, 0, width, height, 0, screen.root_depth,
            X.InputOutput, X.CopyFromParent,
            background_pixel=screen.black_pixel,
            override_redirect=True,
            event_mask=X.ExposureMask | X.ButtonPressMask,
        )
        # Register the player to receive key presses.
        failures = []
        screen.root.change_attributes(
            event_mask=X.KeyPressMask,
            onerror=lambda failure, request: failures.append(failure),
        )
        self.display.sync()
        if failures:
            raise SystemExit(f"scene_player: cannot watch the root window for keys: {failures[0]}")
        self.gc = self.window.create_gc()
        self.window.map()
        self.paint()

    def paint(self) -> None:
        self._put(_to_zpixmap(self.screen_image), 0, self.screen_image.size[1])

    def _put(self, data: bytes, first: int, last: int) -> None:
        width = self.screen_image.size[0]
        stride = width * 4
        for top in range(first, last, BAND_ROWS):
            rows = min(BAND_ROWS, last - top)
            self.window.put_image(
                self.gc, 0, top, width, rows, X.ZPixmap, self.display.screen().root_depth, 0,
                data[top * stride:(top + rows) * stride],
            )
        self.display.flush()

    def handle_key(self, keycode: int) -> None:
        keysym = self.display.keycode_to_keysym(keycode, 0)
        self.show(self.keysym_to_key(keysym))

    def handle_button(self, x: int, y: int) -> None:
        from tests.goldens import click_targets

        self.show(click_targets.scene_at(x, y) or "")

    def show(self, key: str) -> None:
        from tests.goldens import video as video_module

        if key == video_module.PLAY_KEY:
            self.video = 0
            self.next_frame = time.monotonic()
            return
        path = self.scene_dir / f"{key}.png"
        if not key or not path.exists():
            return
        self.video = None
        self.screen_image = Image.open(path)
        self.paint()

    def advance(self) -> None:
        from tests.goldens import video as video_module

        counter = self.video
        buffer = video_module.frame(video_module.SEED, counter)
        for first, last in video_module.dirty(counter):
            self._put(buffer, first, last)
        if counter == video_module.LENGTH:
            self.video = None
            self.screen_image = video_module.to_image(buffer)
            return
        self.video = counter + 1
        self.next_frame = max(time.monotonic(), self.next_frame + video_module.PLAY_INTERVAL)

    def dispatch(self, event) -> None:
        if event.type == X.Expose:
            if self.video is not None:
                self.video = 0
            else:
                self.paint()
        elif event.type == X.KeyPress:
            self.handle_key(event.detail)
        elif event.type == X.ButtonPress:
            self.handle_button(event.event_x, event.event_y)

    def run(self) -> None:
        while True:
            if self.video is None:
                self.dispatch(self.display.next_event())
                continue
            for _ in range(self.display.pending_events()):
                self.dispatch(self.display.next_event())
            if self.video is None:
                continue
            wait = self.next_frame - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.advance()

    @staticmethod
    def keysym_to_key(keysym: int) -> str:
        """XK.keysym_to_string() returns None for plain letters and digits, whose
        keysym value is already their ASCII code.

        Folded to lower case: a server that translates a keysym to its
        shifted twin still selects the scene it asked for, rather than none
        at all.
        """
        return chr(keysym).lower() if 0x20 <= keysym < 0x7F else ""


def _scene_dir() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    return Path(os.environ.get("SCENE_DIR", str(DEFAULT_SCENE_DIR)))


if __name__ == "__main__":
    ScenePlayer(_scene_dir()).run()
