from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
from struct import pack, unpack_from

from PIL import Image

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
    return webp[20 : 20 + length]


class WebMWriter:
    def __init__(self, path: Path, image: Image.Image, started_ns: int) -> None:
        frame = vp8_key_frame(image)
        self._cues: list[bytes] = []
        self._file = open(path, "w+b", opener=lambda name, flags: os.open(name, flags, 0o600))
        try:
            self._write_header(image, started_ns)
            self._write_frame(frame, 0)
        except OSError:
            self.abandon()
            raise

    def _write_header(self, image: Image.Image, started_ns: int) -> None:
        self._file.write(
            _element(
                EBML,
                _uint(EBML_VERSION, 1),
                _uint(EBML_READ_VERSION, 1),
                _uint(EBML_MAX_ID_LENGTH, 4),
                _uint(EBML_MAX_SIZE_LENGTH, 8),
                _element(DOC_TYPE, b"webm"),
                _uint(DOC_TYPE_VERSION, 4),
                _uint(DOC_TYPE_READ_VERSION, 2),
            )
        )
        self._file.write(_ident(SEGMENT) + UNKNOWN_SIZE)
        self._segment = self._file.tell()
        duration = _element(DURATION, pack(">d", 0))
        info = _element(
            INFO,
            duration,
            _uint(TIMESTAMP_SCALE, 1_000_000),
            _element(DATE_UTC, pack(">q", started_ns - MATROSKA_EPOCH_NS)),
            _element(MUXING_APP, b"vncdotool"),
            _element(WRITING_APP, b"vncdotool"),
        )
        self._duration = self._segment + info.index(duration) + len(duration) - 8
        self._file.write(info)
        self._file.write(
            _element(
                TRACKS,
                _element(
                    TRACK_ENTRY,
                    _uint(TRACK_NUMBER, 1),
                    _uint(TRACK_UID, 1),
                    _uint(TRACK_TYPE, 1),
                    _element(CODEC_ID, b"V_VP8"),
                    _element(
                        VIDEO, _uint(PIXEL_WIDTH, image.width), _uint(PIXEL_HEIGHT, image.height)
                    ),
                ),
            )
        )

    def write(self, image: Image.Image, milliseconds: int) -> None:
        self._write_frame(vp8_key_frame(image), milliseconds)

    def _write_frame(self, frame: bytes, milliseconds: int) -> None:
        position = self._file.tell() - self._segment
        self._file.write(
            _element(
                CLUSTER,
                _uint(CLUSTER_TIMESTAMP, milliseconds),
                _element(SIMPLE_BLOCK, SIMPLE_BLOCK_KEY_FRAME, frame),
            )
        )
        self._file.flush()
        self._cues.append(
            _element(
                CUE_POINT,
                _uint(CUE_TIME, milliseconds),
                _element(
                    CUE_TRACK_POSITIONS, _uint(CUE_TRACK, 1), _uint(CUE_CLUSTER_POSITION, position)
                ),
            )
        )
        self._frame, self._last = frame, milliseconds

    def abandon(self) -> None:
        # Closing flushes, which fails again on a full disk.
        with contextlib.suppress(OSError):
            self._file.close()

    def close(self, milliseconds: int) -> None:
        with self._file:
            if milliseconds > self._last:
                self._write_frame(self._frame, milliseconds)
            self._file.write(_element(CUES, *self._cues))
            end = self._file.tell()
            self._file.seek(self._duration)
            self._file.write(pack(">d", self._last))
            self._file.seek(self._segment - 8)
            self._file.write(_size(end - self._segment))
