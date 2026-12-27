from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from PIL import Image, ImageDraw
from twisted.internet import reactor
from twisted.internet.defer import Deferred
from twisted.internet.task import LoopingCall

from .webm import WebMWriter

if TYPE_CHECKING:
    from .client import VNCDoToolClient

log = logging.getLogger(__name__)

FRAMES_PER_SECOND = 5
RING_PRESS_SECONDS = 0.5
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
        self._client: VNCDoToolClient | None = None
        self._drawn: tuple[int, Ring | None] | None = None
        self._writer: WebMWriter | None = None
        self._started = 0.0
        self._closed = False
        self._drawing = LoopingCall(self._draw)
        self._drawing.clock = reactor

    def attach(self, client: VNCDoToolClient) -> VNCDoToolClient:
        if self._closed:
            return client
        self._detach()
        self._client = client
        self._drawn = None
        self._asking = LoopingCall(self._ask, client)
        self._asking.clock = reactor
        self._asking.start(1.0 / FRAMES_PER_SECOND)
        self._drawing.start(1.0 / FRAMES_PER_SECOND)
        return client

    def detach(self, client: VNCDoToolClient) -> None:
        if client is self._client:
            self._detach()

    def _detach(self) -> None:
        if self._client is None:
            return
        self._asking.stop()
        self._drawing.stop()
        self._write_if_changed(self._client)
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

    @staticmethod
    def _ask(client: VNCDoToolClient) -> Deferred:
        client.framebufferUpdateRequest(incremental=True)
        return client.next_update

    def _draw(self) -> None:
        assert self._client is not None
        self._write_if_changed(self._client)
        if self._closed:
            self._detach()

    def _write_if_changed(self, client: VNCDoToolClient) -> None:
        if self._closed:
            return
        ring = self._ring_on(client)
        drawn = client.screen_updates, ring
        if drawn == self._drawn:
            return
        self._drawn = drawn
        try:
            self._write(client._renderDownscaled(None, client.scale_factor), ring)
        except Exception as exc:
            self._failed(exc)

    def _write(self, image: Image.Image, ring: Ring | None) -> None:
        if ring is not None:
            x, y, r = ring.x, ring.y, RING_RADIUS
            ImageDraw.Draw(image).ellipse(
                (x - r, y - r, x + r, y + r),
                outline="red",
                width=2,
                fill="red" if ring.filled else None,
            )
        now = time.monotonic()
        if self._writer is None:
            self._started = now
            self._writer = WebMWriter(self.path, image, started_ns=time.time_ns())
        else:
            self._writer.write(image, round((now - self._started) * 1000))

    @staticmethod
    def _ring_on(client: VNCDoToolClient) -> Ring | None:
        pressed_at = client._pressed_at
        if client._moved_at is None and pressed_at is None:
            return None
        just_pressed = pressed_at is not None and time.monotonic() - pressed_at < RING_PRESS_SECONDS
        return Ring(*client.pointer, filled=bool(client.buttons) or just_pressed)
