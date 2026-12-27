from __future__ import annotations

import io
import logging
import os
import time
from pathlib import Path
from struct import pack, unpack_from
from typing import TYPE_CHECKING, NamedTuple

from PIL import Image, ImageDraw
from twisted.internet import reactor
from twisted.internet.task import LoopingCall

if TYPE_CHECKING:
    from .client import VNCDoToolClient

log = logging.getLogger(__name__)

FRAME_INTERVAL = 0.2
PRESS_SHOWN = 0.5
RING_RADIUS = 9
WEBP_QUALITY = 80

EBML = 0x1A45DFA3
EBML_VERSION = 0x4286
EBML_READ_VERSION = 0x42F7
EBML_MAX_ID_LENGTH = 0x42F2
EBML_MAX_SIZE_LENGTH = 0x42F3
DOC_TYPE = 0x4282
DOC_TYPE_VERSION = 0x4287
DOC_TYPE_READ_VERSION = 0x4285
SEGMENT = 0x18538067
INFO = 0x1549A966
TIMESTAMP_SCALE = 0x2AD7B1
DURATION = 0x4489
DATE_UTC = 0x4461
MUXING_APP = 0x4D80
WRITING_APP = 0x5741
TRACKS = 0x1654AE6B
TRACK_ENTRY = 0xAE
TRACK_NUMBER = 0xD7
TRACK_UID = 0x73C5
TRACK_TYPE = 0x83
CODEC_ID = 0x86
VIDEO = 0xE0
PIXEL_WIDTH = 0xB0
PIXEL_HEIGHT = 0xBA
CLUSTER = 0x1F43B675
CLUSTER_TIMESTAMP = 0xE7
SIMPLE_BLOCK = 0xA3
CUES = 0x1C53BB6B
CUE_POINT = 0xBB
CUE_TIME = 0xB3
CUE_TRACK_POSITIONS = 0xB7
CUE_TRACK = 0xF7
CUE_CLUSTER_POSITION = 0xF1

UNKNOWN_SIZE = b"\x01" + b"\xff" * 7
SIMPLE_BLOCK_KEY_FRAME = b"\x81\x00\x00\x80"
MATROSKA_EPOCH_NS = 978_307_200 * 10**9


def _size(length: int) -> bytes:
    return pack(">Q", length | 1 << 56)


def _ident(ident: int) -> bytes:
    return ident.to_bytes((ident.bit_length() + 7) // 8, "big")


def _element(ident: int, *payload: bytes) -> bytes:
    data = b"".join(payload)
    return _ident(ident) + _size(len(data)) + data


def _uint(ident: int, value: int) -> bytes:
    return _element(ident, value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big"))


def vp8_key_frame(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "WEBP", quality=WEBP_QUALITY, method=0)
    webp = out.getvalue()
    if webp[12:16] != b"VP8 ":
        raise ValueError(f"Pillow wrote a {webp[12:16]!r} chunk, not a plain VP8 frame")
    (length,) = unpack_from("<I", webp, 16)
    return webp[20:20 + length]


class WebMWriter:
    def __init__(self, path: Path, width: int, height: int, started_ns: int) -> None:
        self._cues: list[bytes] = []
        self._last = 0
        self._frame = b""
        self._file = open(path, "w+b", opener=lambda name, flags: os.open(name, flags, 0o600))
        self._file.write(_element(
            EBML,
            _uint(EBML_VERSION, 1), _uint(EBML_READ_VERSION, 1),
            _uint(EBML_MAX_ID_LENGTH, 4), _uint(EBML_MAX_SIZE_LENGTH, 8),
            _element(DOC_TYPE, b"webm"), _uint(DOC_TYPE_VERSION, 4), _uint(DOC_TYPE_READ_VERSION, 2),
        ))
        self._file.write(_ident(SEGMENT) + UNKNOWN_SIZE)
        self._segment = self._file.tell()
        duration = _element(DURATION, pack(">d", 0))
        info = _element(
            INFO,
            duration, _uint(TIMESTAMP_SCALE, 1_000_000),
            _element(DATE_UTC, pack(">q", started_ns - MATROSKA_EPOCH_NS)),
            _element(MUXING_APP, b"vncdotool"), _element(WRITING_APP, b"vncdotool"),
        )
        self._duration = self._segment + info.index(duration) + len(duration) - 8
        self._file.write(info)
        self._file.write(_element(TRACKS, _element(
            TRACK_ENTRY,
            _uint(TRACK_NUMBER, 1), _uint(TRACK_UID, 1), _uint(TRACK_TYPE, 1), _element(CODEC_ID, b"V_VP8"),
            _element(VIDEO, _uint(PIXEL_WIDTH, width), _uint(PIXEL_HEIGHT, height)),
        )))

    def write(self, frame: bytes, milliseconds: int) -> None:
        position = self._file.tell() - self._segment
        self._file.write(_element(
            CLUSTER, _uint(CLUSTER_TIMESTAMP, milliseconds), _element(SIMPLE_BLOCK, SIMPLE_BLOCK_KEY_FRAME, frame)
        ))
        self._file.flush()
        self._cues.append(_element(
            CUE_POINT,
            _uint(CUE_TIME, milliseconds),
            _element(CUE_TRACK_POSITIONS, _uint(CUE_TRACK, 1), _uint(CUE_CLUSTER_POSITION, position)),
        ))
        self._frame, self._last = frame, milliseconds

    def close(self, milliseconds: int) -> None:
        with self._file:
            if milliseconds > self._last:
                self.write(self._frame, milliseconds)
            self._file.write(_element(CUES, *self._cues))
            end = self._file.tell()
            self._file.seek(self._duration)
            self._file.write(pack(">d", self._last))
            self._file.seek(self._segment - 8)
            self._file.write(_size(end - self._segment))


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
        self.painted = False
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
        self._changed = self.painted = client.screen is not None
        self.painting = False
        self.asked = False
        self._ticking.start(FRAME_INTERVAL)

    def detach(self, client: VNCDoToolClient) -> None:
        if client is self._client:
            self._detach()

    def updated(self) -> None:
        self.asked = False
        if self.painting:
            self._changed = self.painted = True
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
        if self._closed or not self.painted or client.screen is None:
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
