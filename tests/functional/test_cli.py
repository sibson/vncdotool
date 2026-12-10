"""CLI-surface checks against the Docker Compose test fleet.

The smoke grid in utils.py covers the happy path per server; these
are the checks about vncdo's own behaviour, kept in one place rather than
duplicated per server.
"""

import random
import tempfile
from pathlib import Path
from unittest import TestCase

from PIL import Image

from vncdotool.command import ExitStatus

from .utils import (
    PNG_MAGIC,
    HOST,
    SCENES_DIR,
    TIGERVNC,
    TIGERVNC_AUTH,
    awaiting,
    port_open,
    run_vncdo,
    screenshot_dir,
)

# The one fleet server with a password, so the only one that can prove a
# wrong password is rejected rather than ignored.
_SERVER = TIGERVNC_AUTH


class TestCLI(TestCase):
    def setUp(self) -> None:
        if not port_open(HOST, _SERVER.port):
            self.fail(
                f"tigervnc-auth not reachable on {HOST}:{_SERVER.port} -- "
                "start the servers first with `make servers-up`"
            )

    def test_bad_password_exits_nonzero(self) -> None:
        """A rejected VNC-password auth attempt exits non-zero, not hangs."""
        wrong = _SERVER._replace(password="not-the-password")
        result = run_vncdo(wrong, "pause", "0")
        self.assertNotEqual(
            result.returncode,
            0,
            f"vncdo exited 0 against a wrong password, stderr:\n{result.stderr}",
        )

    def test_unknown_command_exits_nonzero(self) -> None:
        """An unrecognised command is a parse error, not a hang or a crash."""
        result = run_vncdo(_SERVER, "not-a-real-command")
        self.assertNotEqual(
            result.returncode,
            0,
            f"vncdo exited 0 for an unknown command, stderr:\n{result.stderr}",
        )

    def test_nocursor_capture_succeeds(self) -> None:
        """--nocursor is accepted and still produces a valid capture."""
        png = screenshot_dir() / f"{_SERVER.name}-nocursor.png"
        result = run_vncdo(_SERVER, "--nocursor", "move", "10", "10", "capture", str(png))
        self.assertEqual(
            result.returncode,
            0,
            f"vncdo --nocursor exited {result.returncode}, stderr:\n{result.stderr}",
        )
        data = png.read_bytes()
        self.assertEqual(data[:8], PNG_MAGIC, "--nocursor capture is not a valid PNG")


class TestExpect(TestCase):
    def setUp(self) -> None:
        if not port_open(HOST, TIGERVNC.port):
            self.fail(f"{TIGERVNC.name} is not listening on {TIGERVNC.port}; {TIGERVNC.how_to_start}")

    def test_exact_match_exits_success(self) -> None:
        result = run_vncdo(TIGERVNC, "key", "0", *awaiting("0"), "expect", str(SCENES_DIR / "0.png"), "0")
        self.assertEqual(
            result.returncode, ExitStatus.SUCCESS, f"expect with fuzz 0 exited {result.returncode}:\n{result.stderr}"
        )

    def test_mismatch_exits_timeout(self) -> None:
        noise = Image.frombytes("RGB", (8, 8), random.Random(371).randbytes(8 * 8 * 3))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "noise.png"
            noise.save(target)
            result = run_vncdo(TIGERVNC, "expect", str(target), "0", options=("--timeout", "1"))
        self.assertEqual(
            result.returncode, ExitStatus.TIMEOUT, f"mismatched expect exited {result.returncode}:\n{result.stderr}"
        )
