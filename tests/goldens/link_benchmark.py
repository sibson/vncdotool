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
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from struct import pack, unpack
from typing import Callable, NamedTuple

from PIL import Image, ImageDraw

from vncdotool.const import Encoding, MsgC2S
from vncdotool.pixelformat import PIXEL_FORMATS

SIZE = (1920, 1080)
POINTER = (700, 500)
BAND = 120
WHEEL_DOWN = 1 << 4
SCROLL_FRAMES = 3
SCROLL_FRAME_SECONDS = 0.05
PASTE_BYTES = 8_000_000
CHUNK = 16384
TIMEOUT = 60

Box = tuple[int, int, int, int]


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


class Link:
    """Delivers what it is given after the round trip, at the link's speed.

    The whole round trip is charged here, and none to what the client sends.
    """

    def __init__(self, sock: socket.socket, rtt: float, bytes_per_second: float) -> None:
        self.sock = sock
        self.rtt = rtt
        self.bytes_per_second = bytes_per_second
        self.sent = 0
        self._free_at = 0.0
        self._queue: queue.Queue[tuple[float, bytes]] = queue.Queue()
        threading.Thread(target=self._deliver, daemon=True).start()

    def send(self, data: bytes) -> None:
        for start in range(0, len(data), CHUNK):
            chunk = data[start : start + CHUNK]
            self._free_at = max(self._free_at, time.monotonic() + self.rtt)
            self._free_at += len(chunk) / self.bytes_per_second
            self._queue.put((self._free_at, chunk))

    @property
    def idle(self) -> bool:
        return self._queue.unfinished_tasks == 0

    def _deliver(self) -> None:
        while True:
            due, chunk = self._queue.get()
            time.sleep(max(0.0, due - time.monotonic()))
            try:
                self.sock.sendall(chunk)
            except OSError:
                return
            self.sent += len(chunk)
            self._queue.task_done()

    def receive(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = self.sock.recv(min(CHUNK, size - len(data)))
            if not chunk:
                raise EOFError
            data += chunk
            if size > CHUNK:
                time.sleep(len(chunk) / self.bytes_per_second)
        return bytes(data)


class Server:
    """Serves one client, and remembers what it asked for."""

    def __init__(self, page: Image.Image, rtt: float, bytes_per_second: float) -> None:
        self.page = page
        self.rtt = rtt
        self.bytes_per_second = bytes_per_second
        self.listener = socket.create_server(("127.0.0.1", 0))
        # Accepted sockets inherit it. A large one would take a paste in
        # faster than the link is meant to carry it.
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        self.port = self.listener.getsockname()[1]
        self.lock = threading.RLock()
        self.link: Link
        self.zlib = zlib.compressobj(1)
        self.scrolled = 0
        self.dirty: Box | None = None
        self.wanted: Box | None = None
        self.encodings: tuple[int, ...] = ()
        self.pointer_reported = False
        self.keys = 0
        self.key_saw_final_screen = False
        self.presses: list[tuple[int, int]] = []
        self.pasted = 0
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        sock, _ = self.listener.accept()
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.listener, sock:
            self.link = Link(sock, self.rtt, self.bytes_per_second)
            try:
                self._handshake()
                while True:
                    self.HANDLERS[self.link.receive(1)[0]](self)
            except (EOFError, ConnectionError):
                pass

    def _handshake(self) -> None:
        self.link.send(b"RFB 003.008\n")
        self.link.receive(12)
        self.link.send(b"\x01\x01")
        self.link.receive(1)
        self.link.send(bytes(4))
        self.link.receive(1)
        pixel_format = PIXEL_FORMATS["bgrx8888"].to_bytes()
        self.link.send(pack("!HH16sI", *SIZE, pixel_format, 5) + b"bench")

    def _set_encodings(self) -> None:
        (count,) = unpack("!xH", self.link.receive(3))
        self.encodings = unpack(f"!{count}i", self.link.receive(4 * count))

    def _update_request(self) -> None:
        incremental, x, y, w, h = unpack("!BHHHH", self.link.receive(9))
        with self.lock:
            self.wanted = (x, y, x + w, y + h)
            if not incremental:
                self.dirty = self.wanted
            self._answer()

    def _key(self) -> None:
        self.link.receive(7)
        with self.lock:
            self.keys += 1
            self.key_saw_final_screen = (
                self.scrolled == SCROLL_FRAMES and self.dirty is None and self.link.idle
            )

    def _pointer(self) -> None:
        buttons, x, y = unpack("!BHH", self.link.receive(5))
        if buttons:
            self.presses.append((x, y))
        if buttons == WHEEL_DOWN:
            threading.Thread(target=self._scroll, daemon=True).start()

    def _cut_text(self) -> None:
        (length,) = unpack("!3xI", self.link.receive(7))
        while self.pasted < length:
            self.pasted += len(self.link.receive(min(4 * CHUNK, length - self.pasted)))

    HANDLERS: dict[int, Callable[[Server], None]] = {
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
                self.dirty = (0, 0, *SIZE)
                self._answer()
            time.sleep(SCROLL_FRAME_SECONDS)

    def _answer(self) -> None:
        if self.wanted is None or self.dirty is None:
            return
        left, top, right, bottom = self.wanted
        self.wanted = self.dirty = None
        rects = [
            self._tight((left, y, right, min(bottom, y + BAND))) for y in range(top, bottom, BAND)
        ]
        if Encoding.PSEUDO_POINTER_POS in self.encodings and not self.pointer_reported:
            self.pointer_reported = True
            rects.insert(0, pack("!HHHHi", *POINTER, 0, 0, Encoding.PSEUDO_POINTER_POS))
        self.link.send(pack("!BxH", 0, len(rects)) + b"".join(rects))

    def _tight(self, box: Box) -> bytes:
        left, top, right, bottom = box
        offset = 100 * self.scrolled
        pixels = self.page.crop((left, top + offset, right, bottom + offset)).tobytes()
        header = pack("!HHHHi", left, top, right - left, bottom - top, Encoding.TIGHT)
        if len(pixels) < 12:
            return header + b"\0" + pixels
        data = self.zlib.compress(pixels) + self.zlib.flush(zlib.Z_SYNC_FLUSH)
        size = len(data)
        length = bytes((size & 0x7F | 0x80, size >> 7 & 0x7F | 0x80, size >> 14))
        return header + b"\0" + length + data


class Scenario(NamedTuple):
    name: str
    commands: str
    correct: Callable[[Server, Path], bool]


def _same_image(path: Path, page: Image.Image, box: Box) -> bool:
    with Image.open(path) as image:
        return image.convert("RGB").tobytes() == page.crop(box).tobytes()


SCENARIOS = [
    Scenario("one key", "key a", lambda server, _: server.keys == 2),
    Scenario(
        "capture",
        "capture out.png",
        lambda server, cwd: _same_image(cwd / "out.png", server.page, (0, 0, *SIZE)),
    ),
    Scenario(
        "rcapture 520x40",
        "rcapture out.png 1200 280 520 40",
        lambda server, cwd: _same_image(cwd / "out.png", server.page, (1200, 280, 1720, 320)),
    ),
    Scenario("click, no move", "click 1", lambda server, _: server.presses == [POINTER]),
    Scenario(
        "scroll, stable 0.5",
        "move 300 300 capture out.png click 5 stable 0.5 key a",
        lambda server, _: server.key_saw_final_screen,
    ),
    Scenario(
        f"paste {PASTE_BYTES // 1_000_000} MB",
        "pastefile paste.txt",
        lambda server, _: server.pasted == PASTE_BYTES,
    ),
]


class Result(NamedTuple):
    seconds: float
    sent: int
    correct: bool


def run(scenario: Scenario, page: Image.Image, rtt: float, bytes_per_second: float) -> Result:
    server = Server(page, rtt, bytes_per_second)
    vncdo = Path(sys.executable).parent / "vncdo"
    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory)
        (cwd / "paste.txt").write_bytes(b"a" * PASTE_BYTES)
        argv = [str(vncdo), "-s", f"127.0.0.1::{server.port}", *scenario.commands.split()]
        start = time.perf_counter()
        status = subprocess.run(argv, cwd=cwd, timeout=TIMEOUT).returncode
        seconds = time.perf_counter() - start
        server.thread.join(TIMEOUT)
        return Result(seconds, server.link.sent, status == 0 and scenario.correct(server, cwd))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtt", type=float, default=100, help="milliseconds [%(default)s]")
    parser.add_argument("--mbit", type=float, default=10, help="megabits a second [%(default)s]")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()

    page = draw_page()
    print(f"{args.rtt:g} ms round trip, {args.mbit:g} Mbit/s, median of {args.repeat}\n")
    print("| scenario | ms | kB received | correct |")
    print("|---|---:|---:|---:|")
    for scenario in SCENARIOS:
        results = [
            run(scenario, page, args.rtt / 1000, args.mbit * 1e6 / 8) for _ in range(args.repeat)
        ]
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
