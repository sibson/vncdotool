"""``vncdotool.api`` in a process that forks after the reactor thread has started.

The scenario runs in a subprocess, so a hang is contained by the timeout
rather than by the test run, and it talks to a minimal RFB server in this
process instead of the Docker fleet.
"""

import multiprocessing
import socket
import struct
import subprocess
import sys
import textwrap
import threading
import unittest

from .utils import HOST

SCENARIO_TIMEOUT = 60.0

PIXEL_FORMAT = struct.pack(">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)

PARENT_THEN_FORKED_CHILDREN = textwrap.dedent(
    """
    import multiprocessing
    import sys

    from vncdotool import api

    PORT = int(sys.argv[1])
    CHILDREN = 3


    def child(results):
        try:
            with api.connect(f"{sys.argv[2]}::{PORT}", timeout=10) as client:
                client.keyPress("a")
            results.put("ok")
        except BaseException as e:
            results.put(type(e).__name__)


    if __name__ == "__main__":
        multiprocessing.set_start_method("fork")
        with api.connect(f"{sys.argv[2]}::{PORT}", timeout=10) as client:
            client.keyPress("a")
        results = multiprocessing.Queue()
        procs = [multiprocessing.Process(target=child, args=(results,)) for _ in range(CHILDREN)]
        for p in procs:
            p.start()
        print(",".join(results.get(timeout=30) for _ in procs))
        for p in procs:
            p.join()
        with api.connect(f"{sys.argv[2]}::{PORT}", timeout=10) as client:
            client.keyPress("a")
        api.shutdown()
    """
)


def _serve(client: socket.socket) -> None:
    with client:
        client.sendall(b"RFB 003.008\n")
        client.recv(12)
        client.sendall(bytes([1, 1]))
        client.recv(1)
        client.sendall(struct.pack(">I", 0))
        client.recv(1)
        client.sendall(struct.pack(">HH", 16, 16) + PIXEL_FORMAT + struct.pack(">I", 1) + b"x")
        try:
            while client.recv(4096):
                pass
        except OSError:
            pass


def _accept_forever(listener: socket.socket) -> None:
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=_serve, args=(client,), daemon=True).start()


class TestApiAfterFork(unittest.TestCase):
    def setUp(self) -> None:
        self.listener = socket.socket()
        self.addCleanup(self.listener.close)
        self.listener.bind((HOST, 0))
        self.listener.listen(8)
        threading.Thread(target=_accept_forever, args=(self.listener,), daemon=True).start()

    @unittest.skipUnless("fork" in multiprocessing.get_all_start_methods(), "needs fork()")
    def test_forked_children_connect_after_the_parent_started_the_reactor(self) -> None:
        """A forked child gets its own reactor thread (#188), not the parent's dead one."""
        port = self.listener.getsockname()[1]

        try:
            result = subprocess.run(
                [sys.executable, "-c", PARENT_THEN_FORKED_CHILDREN, str(port), HOST],
                capture_output=True,
                text=True,
                timeout=SCENARIO_TIMEOUT,
            )
        except subprocess.TimeoutExpired as e:
            self.fail(f"forked children hung: {e.stdout!r} {e.stderr!r}")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok,ok,ok")
