from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from PIL import Image, ImageDraw
from twisted.internet import reactor
from twisted.internet.task import LoopingCall

from .webm import WebMWriter, vp8_key_frame

if TYPE_CHECKING:
    from .client import VNCDoToolClient

log = logging.getLogger(__name__)

FRAME_INTERVAL = 0.2
PRESS_SHOWN = 0.5
RING_RADIUS = 9


class Ring(NamedTuple):
    x: int
    y: int
    filled: bool


class Recorder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.error: Exception | None = None
        self.seconds = 0.0
        self._changed = False
        self.asked = False
        self.painting = False
        self._client: VNCDoToolClient | None = None
        self._ring: Ring | None = None
        self._writer: WebMWriter | None = None
        self._started = 0.0
        self._closed = False
        self._ticking = LoopingCall(self._tick)
        self._ticking.clock = reactor

    def attach(self, client: VNCDoToolClient) -> None:
        if self._closed:
            return
        self._detach()
        self._client = client
        client.recorder = self
        self._changed = client.hasScreen
        self.painting = False
        self.asked = False
        self._ticking.start(FRAME_INTERVAL)

    def detach(self, client: VNCDoToolClient) -> None:
        if client is self._client:
            self._detach()

    def updated(self) -> None:
        self.asked = False
        if self.painting:
            self._changed = True
        self.painting = False

    def _detach(self) -> None:
        if self._client is None:
            return
        self._ticking.stop()
        self._write_if_changed(self._client)
        self._client.recorder = None
        self._client = None

    def close(self) -> None:
        if self._closed:
            return
        self._detach()
        self._closed = True
        if self._writer is not None:
            self.seconds = time.monotonic() - self._started
            writer, self._writer = self._writer, None
            try:
                writer.close(round(self.seconds * 1000))
            except OSError as exc:
                self._failed(exc)

    def _failed(self, error: Exception) -> None:
        self.error = error
        self._writer = None
        self._closed = True
        log.warning("the video %s stopped: %s", self.path, error)

    def _tick(self) -> None:
        client = self._client
        assert client is not None
        self._write_if_changed(client)
        if self._closed:
            self._detach()
        elif client._refresh is None and not self.asked:
            client.framebufferUpdateRequest(
                incremental=client.screen is not None or client._saw_extended_desktop_size
            )

    def _write_if_changed(self, client: VNCDoToolClient) -> None:
        if self._closed or not client.hasScreen:
            return
        ring = self._ring_on(client)
        if not self._changed and ring == self._ring:
            return
        self._changed, self._ring = False, ring
        try:
            self._write(client._renderDownscaled(None, client.scale_factor), ring)
        except Exception as exc:
            self._failed(exc)

    def _write(self, image: Image.Image, ring: Ring | None) -> None:
        if ring is not None:
            x, y, r = ring.x, ring.y, RING_RADIUS
            ImageDraw.Draw(image).ellipse(
                (x - r, y - r, x + r, y + r), outline="red", width=2, fill="red" if ring.filled else None
            )
        frame = vp8_key_frame(image)
        now = time.monotonic()
        if self._writer is None:
            self._started = now
            self._writer = WebMWriter(self.path, *image.size, started_ns=time.time_ns())
        self._writer.write(frame, round((now - self._started) * 1000))

    @staticmethod
    def _ring_on(client: VNCDoToolClient) -> Ring | None:
        pressed_at = client._pressed_at
        if client._moved_at is None and pressed_at is None:
            return None
        just_pressed = pressed_at is not None and time.monotonic() - pressed_at < PRESS_SHOWN
        return Ring(*client.pointer, filled=bool(client.buttons) or just_pressed)
