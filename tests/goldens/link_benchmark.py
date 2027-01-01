"""Time the real ``vncdo`` against a fake server at the far end of a slow link.

One line per scenario: how long it took, how much the server sent, and
whether it did what was asked. The server and the link are both in this file,
so the screen is the same on every run and nothing needs the fleet.
"""

from __future__ import annotations

import argparse
import queue
import random
import socket
import statistics
import sys
import tempfile
import threading
import time
import zlib
from functools import cache
from pathlib import Path
from struct import pack, unpack
from typing import Any, Callable, NamedTuple

from PIL import Image, ImageDraw

from tests.functional.utils import VNCServer, run_vncdo
from tests.unit.utils import framebuffer_update, rect
from vncdotool.const import Encoding, MsgC2S
from vncdotool.decoders.tight import MIN_TO_COMPRESS
from vncdotool.pixelformat import PIXEL_FORMATS

SIZE = (1920, 1080)
POINTER = (700, 500)
BAND = 120
WHEEL_DOWN = 1 << 4
SCROLL_FRAMES = 3
SCROLL_PIXELS = 100
SCROLL_FRAME_SECONDS = 0.05
PASTE = b"0123456789abcdef" * 500_000
CHUNK = 16384
TIMEOUT = 60

Box = tuple[int, int, int, int]
Input = tuple[Any, ...]


@cache
def draw_page() -> Image.Image:
    """Text, flat colour and a photo's worth of noise: about 0.9 MB in Tight."""
    image = Image.new("RGB", (SIZE[0], SIZE[1] * 2), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, SIZE[0], 160), fill="#223355")
    for line in range(100):
        draw.text((20, 180 + 20 * line), f"{line} The quick brown fox jumps over the lazy dog")
    noise = random.Random(0).randbytes(600 * 450 * 3)
    for top in (300, 1000, 1600):
        image.paste(Image.frombytes("RGB", (600, 450), noise), (1200, top))
    return image


def bands(box: Box) -> list[Box]:
    left, top, right, bottom = box
    return [(left, y, right, min(bottom, y + BAND)) for y in range(top, bottom, BAND)]


@cache
def tight(scrolled: int, box: Box) -> bytes:
    """One rectangle of the page. Cached, so that no run is timed encoding it."""
    left, top, right, bottom = box
    offset = SCROLL_PIXELS * scrolled
    pixels = draw_page().crop((left, top + offset, right, bottom + offset)).tobytes()
    if len(pixels) < MIN_TO_COMPRESS:
        body = b"\0" + pixels
    else:
        # Each rectangle resets stream 0, so any order of them decodes.
        data = zlib.compress(pixels, 1)
        size = len(data)
        body = bytes((1, size & 0x7F | 0x80, size >> 7 & 0x7F | 0x80, size >> 14)) + data
    return rect(left, top, right - left, bottom - top, Encoding.TIGHT, body)


class Link:
    """Delivers what it is given after the round trip, at the link's speed.

    The whole round trip is charged here, and none to what the client sends.
    """

    sock: socket.socket

    def __init__(self, rtt: float, bytes_per_second: float) -> None:
        self.rtt = rtt
        self.bytes_per_second = bytes_per_second
        self.sent = 0
        self.sent_at = 0.0
        self._free_at = 0.0
        self._queue: queue.Queue[tuple[float, bytes]] = queue.Queue()

    def open(self, sock: socket.socket) -> None:
        self.sock = sock
        threading.Thread(target=self._deliver, daemon=True).start()

    def send(self, data: bytes) -> None:
        for start in range(0, len(data), CHUNK):
            chunk = data[start : start + CHUNK]
            self._free_at = max(self._free_at, time.monotonic() + self.rtt)
            self._free_at += len(chunk) / self.bytes_per_second
            self._queue.put((self._free_at, chunk))

    def close(self) -> None:
        self._queue.put((0.0, b""))

    def quiet_for(self) -> float:
        """Seconds since the client was sent the last of what there was to send."""
        return 0.0 if self._queue.unfinished_tasks else time.monotonic() - self.sent_at

    def _deliver(self) -> None:
        while True:
            due, chunk = self._queue.get()
            if not chunk:
                return
            time.sleep(max(0.0, due - time.monotonic()))
            try:
                self.sock.sendall(chunk)
            except OSError:
                return
            self.sent += len(chunk)
            self.sent_at = time.monotonic()
            self._queue.task_done()

    def receive(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = self.sock.recv(min(CHUNK, size - len(data)))
            if not chunk:
                raise EOFError
            data += chunk
            time.sleep(len(chunk) / self.bytes_per_second)
        return bytes(data)


class Server:
    """Serves one client, and remembers what it asked for."""

    def __init__(self, rtt: float, bytes_per_second: float) -> None:
        self.link = Link(rtt, bytes_per_second)
        self.listener = socket.create_server(("127.0.0.1", 0))
        # Accepted sockets inherit it. A large one would take a paste in
        # faster than the link is meant to carry it.
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        self.port = self.listener.getsockname()[1]
        self.lock = threading.Lock()
        self.scrolled = 0
        # Whether the screen holds anything the client has not been sent.
        self.dirty = True
        self.wanted: Box | None = None
        self.encodings: tuple[int, ...] = ()
        self.pointer_reported = False
        self.input: list[Input] = []
        # How long the client had had the last scrolled frame at the first key.
        self.settled_for: float | None = None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        sock, _ = self.listener.accept()
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.listener, sock:
            self.link.open(sock)
            try:
                self._handshake()
                while True:
                    message = self.link.receive(1)[0]
                    if message not in self.HANDLERS:
                        # Its length is unknown, so nothing after it can be read.
                        self.input.append(("unknown message", message))
                        raise ConnectionError
                    self.HANDLERS[message](self)
            except (EOFError, ConnectionError):
                self.link.close()

    def _handshake(self) -> None:
        self.link.send(b"RFB 003.008\n")
        self.link.receive(12)
        self.link.send(b"\x01\x01")
        self.link.receive(1)
        self.link.send(bytes(4))
        self.link.receive(1)
        pixel_format = PIXEL_FORMATS["bgrx8888"].to_bytes()
        self.link.send(pack("!HH16sI", *SIZE, pixel_format, 5) + b"bench")

    def _set_pixel_format(self) -> None:
        # No scenario asks for one, and the page is only ever sent as bgrx8888.
        self.input.append(("pixel format", self.link.receive(19)[3:]))

    def _set_encodings(self) -> None:
        (count,) = unpack("!xH", self.link.receive(3))
        self.encodings = unpack(f"!{count}i", self.link.receive(4 * count))

    def _update_request(self) -> None:
        incremental, x, y, w, h = unpack("!BHHHH", self.link.receive(9))
        with self.lock:
            self.wanted = (x, y, x + w, y + h)
            if self.dirty or not incremental:
                self._answer()

    def _key(self) -> None:
        down, keysym = unpack("!B2xI", self.link.receive(7))
        self.input.append(("key", keysym, down))
        with self.lock:
            if self.settled_for is None:
                finished = self.scrolled == SCROLL_FRAMES and not self.dirty
                self.settled_for = self.link.quiet_for() if finished else 0.0

    def _pointer(self) -> None:
        buttons, x, y = unpack("!BHH", self.link.receive(5))
        self.input.append(("pointer", buttons, x, y))
        if buttons == WHEEL_DOWN:
            threading.Thread(target=self._scroll, daemon=True).start()

    def _cut_text(self) -> None:
        (length,) = unpack("!3xI", self.link.receive(7))
        self.input.append(("paste", self.link.receive(length)))

    HANDLERS: dict[int, Callable[[Server], None]] = {
        MsgC2S.SET_PIXEL_FORMAT: _set_pixel_format,
        MsgC2S.SET_ENCODING: _set_encodings,
        MsgC2S.FRAMEBUFFER_UPDATE_REQUEST: _update_request,
        MsgC2S.KEY_EVENT: _key,
        MsgC2S.POINTER_EVENT: _pointer,
        MsgC2S.CLIENT_CUT_TEXT: _cut_text,
    }

    def _scroll(self) -> None:
        for _ in range(SCROLL_FRAMES):
            with self.lock:
                self.scrolled += 1
                self.dirty = True
                self._answer()
            time.sleep(SCROLL_FRAME_SECONDS)

    def _answer(self) -> None:
        if self.wanted is None:
            return
        rects = [tight(self.scrolled, band) for band in bands(self.wanted)]
        self.dirty = self.dirty and self.wanted != (0, 0, *SIZE)
        self.wanted = None
        if Encoding.PSEUDO_POINTER_POS in self.encodings and not self.pointer_reported:
            self.pointer_reported = True
            rects.insert(0, rect(*POINTER, 0, 0, Encoding.PSEUDO_POINTER_POS))
        self.link.send(framebuffer_update(rects))


class Scenario(NamedTuple):
    name: str
    commands: str
    input: list[Input]
    capture: Box | None = None
    settled_for: float = 0.0

    def correct(self, server: Server, cwd: Path) -> bool:
        return (
            server.input == self.input
            and (server.settled_for or 0.0) >= self.settled_for
            and (self.capture is None or shows(cwd / "out.png", self.capture))
        )


def shows(path: Path, box: Box) -> bool:
    try:
        with Image.open(path) as image:
            return image.convert("RGB").tobytes() == draw_page().crop(box).tobytes()
    except OSError:
        return False


KEY_A: list[Input] = [("key", ord("a"), 1), ("key", ord("a"), 0)]

SCENARIOS = [
    Scenario("one key", "key a", KEY_A),
    Scenario("capture", "capture out.png", [], (0, 0, *SIZE)),
    Scenario(
        "rcapture 520x40",
        "rcapture out.png 1200 280 520 40",
        [],
        (1200, 280, 1720, 320),
    ),
    Scenario("click, no move", "click 1", [("pointer", 1, *POINTER), ("pointer", 0, *POINTER)]),
    Scenario(
        "scroll, stable 0.5",
        "move 300 300 capture out.png click 5 stable 0.5 key a",
        [
            ("pointer", 0, 300, 300),
            ("pointer", WHEEL_DOWN, 300, 300),
            ("pointer", 0, 300, 300),
            *KEY_A,
        ],
        (0, 0, *SIZE),
        settled_for=0.5,
    ),
    Scenario(f"paste {len(PASTE) // 1_000_000} MB", "pastefile paste.txt", [("paste", PASTE)]),
]


class Result(NamedTuple):
    seconds: float
    sent: int
    correct: bool


def run(scenario: Scenario, rtt: float, bytes_per_second: float) -> Result:
    server = Server(rtt, bytes_per_second)
    paste_seconds = len(PASTE) / bytes_per_second
    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory)
        (cwd / "paste.txt").write_bytes(PASTE)
        start = time.perf_counter()
        try:
            done = run_vncdo(
                VNCServer(scenario.name, server.port),
                *scenario.commands.split(),
                timeout=TIMEOUT + paste_seconds,
                cwd=directory,
            )
            succeeded, complaint = done.returncode == 0, done.stderr
        except AssertionError as hung:
            succeeded, complaint = False, f"{hung}\n"
        seconds = time.perf_counter() - start
        # The server may still be taking in a paste that vncdo has sent. It is
        # waiting for a client if vncdo never connected.
        server.thread.join(5 + paste_seconds)
        sys.stderr.write(complaint)
        correct = succeeded and scenario.correct(server, cwd)
        return Result(seconds, server.link.sent, correct)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtt", type=float, default=100, help="milliseconds [%(default)s]")
    parser.add_argument("--mbit", type=float, default=10, help="megabits a second [%(default)s]")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()

    for scrolled in range(SCROLL_FRAMES + 1):
        for band in bands((0, 0, *SIZE)):
            tight(scrolled, band)
    print(f"{args.rtt:g} ms round trip, {args.mbit:g} Mbit/s, median of {args.repeat}\n")
    print("| scenario | ms | kB received | correct |")
    print("|---|---:|---:|---:|")
    for scenario in SCENARIOS:
        results = [run(scenario, args.rtt / 1000, args.mbit * 1e6 / 8) for _ in range(args.repeat)]
        print(
            f"| {scenario.name}"
            f" | {statistics.median(r.seconds for r in results) * 1000:.0f}"
            f" | {statistics.median(r.sent for r in results) / 1000:.1f}"
            f" | {sum(r.correct for r in results)}/{len(results)} |",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
