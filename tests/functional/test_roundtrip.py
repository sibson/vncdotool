"""Capture tigervnc (password-protected), replay without a password, and
compare screenshots: the stripped archive should decode identically."""

import subprocess
from pathlib import Path
from tempfile import mkdtemp

from PIL import Image

from .test_proxy import PROXY_SHUTDOWN_TIMEOUT, _await_capture
from .utils import (
    HOST,
    TIGERVNC_AUTH,
    VNCDO_REPLAY,
    FleetTestCase,
    start_replay_server,
    start_vnclog,
    terminate,
    vncdo_argv,
)

ROUNDTRIP_PROXY_PORT = 5996
REPLAY_PORT = 5997
REPLAY_STARTUP_DEADLINE = 10.0
TIMEOUT = 60.0
SCREENSHOT = "screen.png"


class TestCaptureReplayRoundtrip(FleetTestCase):
    server = TIGERVNC_AUTH

    def setUp(self) -> None:
        super().setUp()
        self.tmp = Path(mkdtemp())
        self.live = self.tmp / "live"
        self.replayed = self.tmp / "replayed"
        self.live.mkdir()
        self.replayed.mkdir()
        self.capture = self.tmp / "roundtrip.zip"
        self.proxy = start_vnclog(
            self.server, ROUNDTRIP_PROXY_PORT, "--capture-raw", str(self.capture)
        )
        self.addCleanup(terminate, self.proxy, PROXY_SHUTDOWN_TIMEOUT)

    def test_replayed_capture_decodes_to_the_same_screenshot(self) -> None:
        # Relative, from its own directory: an absolute path would have the
        # replay overwrite the file it is compared against.
        proxied = TIGERVNC_AUTH._replace(port=ROUNDTRIP_PROXY_PORT)
        result = subprocess.run(
            vncdo_argv(proxied, "capture", SCREENSHOT),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            cwd=self.live,
        )
        self.assertEqual(
            result.returncode, 0, f"vncdo via the capture proxy failed: {result.stderr}"
        )

        _await_capture(self.capture).close()

        server = start_replay_server(
            self, self.capture, REPLAY_PORT, deadline=REPLAY_STARTUP_DEADLINE
        )
        try:
            # No -p: tigervnc demanded a password, the capture of it does not.
            replayed = subprocess.run(
                [
                    VNCDO_REPLAY,
                    "-s",
                    f"{HOST}::{REPLAY_PORT}",
                    str(self.capture),
                    "capture",
                    SCREENSHOT,
                ],
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
                stdin=subprocess.DEVNULL,
                cwd=self.replayed,
            )
        finally:
            server.terminate()
            stdout, stderr = server.communicate(timeout=TIMEOUT)

        self.assertEqual(
            replayed.returncode,
            0,
            f"vncdo-replay against the replayed capture failed: {replayed.stderr}\n"
            f"the replay server said:\n{stderr}",
        )

        with (
            Image.open(self.live / SCREENSHOT) as live,
            Image.open(self.replayed / SCREENSHOT) as replay,
        ):
            self.assertEqual(
                live.size, replay.size, "replayed capture decoded to a different geometry"
            )
            self.assertEqual(
                live.convert("RGB").tobytes(),
                replay.convert("RGB").tobytes(),
                "replayed capture decoded to different pixels than the session it recorded",
            )
