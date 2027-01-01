from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageDraw
from twisted.internet import reactor
from twisted.internet.defer import Deferred
from twisted.internet.protocol import connectionDone
from twisted.internet.task import LoopingCall
from twisted.python.failure import Failure

from .client import VNCDoToolClient
from .webm import WebMWriter

log = logging.getLogger(__name__)

FRAMES_PER_SECOND = 5
RING_PRESS_SECONDS = 0.5
RING_RADIUS = 9


class Ring(NamedTuple):
    x: int
    y: int
    filled: bool

    def draw(self, image: Image.Image) -> None:
        x, y, r = self.x, self.y, RING_RADIUS
        ImageDraw.Draw(image).ellipse(
            (x - r, y - r, x + r, y + r),
            outline="red",
            width=2,
            fill="red" if self.filled else None,
        )


class Recorder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.error: Exception | None = None
        self.seconds = 0.0
        self.closed = False
        self._writer: WebMWriter | None = None
        self._started = 0.0

    def write(self, image: Image.Image) -> None:
        now = time.monotonic()
        if self._writer is None:
            self._started = now
            self._writer = WebMWriter(self.path, image, started_ns=time.time_ns())
        else:
            self._writer.write(image, round((now - self._started) * 1000))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._writer is None:
            return
        self.seconds = time.monotonic() - self._started
        try:
            self._writer.close(round(self.seconds * 1000))
        except OSError as exc:
            self.failed(exc)

    def failed(self, error: Exception) -> None:
        self.error = error
        self.closed = True
        self._writer = None
        log.warning("the video %s stopped: %s", self.path, error)


class RecorderClient(VNCDoToolClient):
    recorder: Recorder | None = None
    _painted: bool = False
    _drawn: Ring | None = None
    _pressed_at: float | None = None

    def __init__(self) -> None:
        super().__init__()
        self.next_framebuffer_update: Deferred[Image.Image | None] = Deferred()

    def startVideo(self, recorder: Recorder) -> Deferred[RecorderClient]:
        log.debug("startVideo %s", recorder.path)
        screen = self._withServerTimeout(self.refreshScreen(), None, "video: no screen update")
        return screen.addCallback(self._record, recorder)

    def _record(self, _: object, recorder: Recorder) -> RecorderClient:
        self.stopVideo()
        self.recorder = recorder
        self._painted = True
        self._loops = [LoopingCall(self._ask), LoopingCall(self._tick)]
        for loop in self._loops:
            loop.clock = reactor
            loop.start(1.0 / FRAMES_PER_SECOND)
        return self

    def stopVideo(self) -> RecorderClient:
        log.debug("stopVideo")
        if self.recorder is None:
            return self
        for loop in self._loops:
            # Asking a closed WebSocket for an update raises, which ends the loop.
            if loop.running:
                loop.stop()
        self._draw(self.recorder)
        self.recorder = None
        return self

    def connectionLost(self, reason: Failure = connectionDone) -> None:
        self.stopVideo()
        super().connectionLost(reason)

    def commitUpdate(self, rectangles: list[tuple[int, int, int, int]] | None = None) -> None:
        self._painted = self._painted or bool(rectangles)
        updated, self.next_framebuffer_update = self.next_framebuffer_update, Deferred()
        updated.callback(self.screen)
        super().commitUpdate(rectangles)

    def _setButtons(self, _: object, mask: int, down: bool) -> RecorderClient:
        if down:
            self._pressed_at = time.monotonic()
        return super()._setButtons(_, mask, down)

    def _ask(self) -> Deferred[Image.Image | None]:
        self.framebufferUpdateRequest(incremental=True)
        return self.next_framebuffer_update

    def _tick(self) -> None:
        assert self.recorder is not None
        self._draw(self.recorder)
        if self.recorder.closed:
            self.stopVideo()

    def _draw(self, recorder: Recorder) -> None:
        ring = self._ring()
        if recorder.closed or not (self._painted or ring != self._drawn):
            return
        self._painted, self._drawn = False, ring
        try:
            image = self._renderDownscaled(None, self.scale_factor)
            if ring is not None:
                ring.draw(image)
            recorder.write(image)
        except Exception as exc:
            recorder.failed(exc)

    def _ring(self) -> Ring | None:
        if self._moved_at is None and self._pressed_at is None:
            return None
        just_pressed = (
            self._pressed_at is not None
            and time.monotonic() - self._pressed_at < RING_PRESS_SECONDS
        )
        return Ring(*self.pointer, filled=bool(self.buttons) or just_pressed)
