from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from PIL import Image

MASTERS = {0x1A45DFA3, 0x18538067, 0x1549A966, 0x1654AE6B, 0xAE, 0xE0, 0x1F43B675, 0x1C53BB6B, 0xBB, 0xB7}
UNKNOWN_SIZE = (1 << 56) - 1
SEGMENT = 0x18538067
DOCTYPE = 0x4282
TIMESTAMP_SCALE = 0x2AD7B1
DATE_UTC = 0x4461
DURATION = 0x4489
CODEC = 0x86
WIDTH, HEIGHT = 0xB0, 0xBA
CLUSTER = 0x1F43B675
CLUSTER_TIME = 0xE7
SIMPLE_BLOCK = 0xA3
CUE_TIME = 0xB3
CUE_POSITION = 0xF1
VP8_KEY_FRAME_START = b"\x9d\x01\x2a"


@dataclass
class Element:
    ident: int
    start: int
    data: bytes
    unknown_size: bool = False
    children: list["Element"] = field(default_factory=list)


def _number(data: bytes, pos: int, keep_marker: bool) -> tuple[int, int]:
    length = 9 - data[pos].bit_length()
    value = int.from_bytes(data[pos:pos + length], "big")
    return (value if keep_marker else value & ((1 << 7 * length) - 1)), pos + length


def parse(data: bytes, base: int = 0) -> list[Element]:
    found = []
    pos = 0
    while pos < len(data):
        start = pos
        try:
            ident, pos = _number(data, pos, True)
            size, pos = _number(data, pos, False)
        except IndexError:
            break
        unknown = size == UNKNOWN_SIZE
        end = len(data) if unknown else pos + size
        if end > len(data):
            break
        element = Element(ident, base + start, data[pos:end], unknown)
        if ident in MASTERS:
            element.children = parse(element.data, base + pos)
        found.append(element)
        pos = end
    return found


@dataclass
class Video:
    elements: list[Element]

    @classmethod
    def read(cls, data: bytes) -> "Video":
        return cls(parse(data))

    def all(self, ident: int, within: list[Element] | None = None) -> list[Element]:
        found = []
        for element in self.elements if within is None else within:
            if element.ident == ident:
                found.append(element)
            found += self.all(ident, element.children)
        return found

    def uint(self, ident: int) -> int:
        return int.from_bytes(self.all(ident)[0].data, "big")

    @property
    def closed(self) -> bool:
        return not self.all(SEGMENT)[0].unknown_size

    @property
    def duration(self) -> float:
        return struct.unpack(">d", self.all(DURATION)[0].data)[0]

    @property
    def date(self) -> datetime:
        since = int.from_bytes(self.all(DATE_UTC)[0].data, "big", signed=True)
        return datetime(2001, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=since // 1000)

    @property
    def times(self) -> list[int]:
        return [int.from_bytes(element.data, "big") for element in self.all(CLUSTER_TIME)]

    @property
    def cues(self) -> list[tuple[int, int]]:
        times = [int.from_bytes(element.data, "big") for element in self.all(CUE_TIME)]
        positions = [int.from_bytes(element.data, "big") for element in self.all(CUE_POSITION)]
        return list(zip(times, positions, strict=True))

    @property
    def frames(self) -> list[Image.Image]:
        images = []
        for block in self.all(SIMPLE_BLOCK):
            payload = block.data[4:]
            assert block.data[:4] == b"\x81\x00\x00\x80", block.data[:4]
            assert payload[3:6] == VP8_KEY_FRAME_START, payload[:6]
            chunk = b"WEBPVP8 " + struct.pack("<I", len(payload)) + payload + b"\x00" * (len(payload) % 2)
            riff = b"RIFF" + struct.pack("<I", len(chunk)) + chunk
            images.append(Image.open(io.BytesIO(riff)).convert("RGB"))
        return images
