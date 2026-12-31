import subprocess
import tempfile
import time
from pathlib import Path
from typing import Tuple

from tests.goldens.click_targets import click_target
from vncdotool.command import ExitStatus

from .utils import (
    KASMVNC,
    FleetTestCase,
    awaiting,
    reset_to_scene_zero,
    run_vncdo,
    terminate,
    vncdo_argv,
)


class TestKasmVNCInput(FleetTestCase):
    """SUPPORTED_SERVERS leaves KasmVNC out because its grids pass no --dialect.

    Without --dialect kasmvnc, a pointer event ends the session.
    """

    server = KASMVNC
    # Long enough that a served update arrives, short enough that the wedge
    # surfaces well before KasmVNC's own 20-second idle timeout drops the
    # socket.
    timeout = "5"

    def capture_after(self, *args: str) -> Tuple[subprocess.CompletedProcess, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        png = Path(tmp.name) / "after-input.png"
        result = run_vncdo(
            self.server, "--timeout", self.timeout,
            *args, "pause", "0.3", "capture", str(png),
        )  # fmt: skip
        return result, png

    def test_a_key_event_leaves_the_session_answering(self) -> None:
        result, png = self.capture_after("key", "x")
        self.assertEqual(
            result.returncode,
            0,
            f"KasmVNC: vncdo exited {result.returncode} after a KeyEvent, stderr:\n{result.stderr}",
        )
        self.assertTrue(
            png.exists(),
            "KasmVNC served no framebuffer update after a KeyEvent; only its "
            "PointerEvent is known to differ from RFB 6143",
        )

    def test_a_pointer_event_stops_the_session_answering(self) -> None:
        result, png = self.capture_after("move", "10", "10")
        self.assertFalse(
            png.exists(),
            "KasmVNC served a framebuffer update after a PointerEvent, so it "
            "now reads the RFB 6143 message: its skip_pointer_tests=True "
            "and what README.md says it does without the dialect are both wrong",
        )
        self.assertEqual(
            result.returncode,
            ExitStatus.TIMEOUT,
            f"KasmVNC: capture after a PointerEvent produced no PNG, but vncdo "
            f"exited {result.returncode} rather than timing out, stderr:\n"
            f"{result.stderr}",
        )

    def test_the_kasmvnc_dialect_keeps_the_session_answering(self) -> None:
        result, png = self.capture_after("--dialect", "kasmvnc", "move", "10", "10")
        self.assertEqual(
            result.returncode,
            0,
            f"KasmVNC: --dialect kasmvnc exited {result.returncode}, stderr:\n{result.stderr}",
        )
        self.assertTrue(
            png.exists(),
            "KasmVNC served no framebuffer update after an eleven-byte "
            "PointerEvent, so --dialect kasmvnc no longer matches its reader",
        )


class TestKasmVNCDialect(FleetTestCase):
    server = KASMVNC
    options = ("--timeout", "20", "--dialect", "kasmvnc")

    def test_a_click_reaches_an_application(self) -> None:
        reset_to_scene_zero(self, self.server)
        x, y = click_target("s")
        clicked = run_vncdo(
            self.server, "click", "1", str(x), str(y), *awaiting("s"), options=self.options
        )
        self.assertEqual(clicked.returncode, 0, clicked.stderr)

    def test_a_client_outlives_others_joining_and_leaving(self) -> None:
        reset_to_scene_zero(self, self.server)
        with tempfile.TemporaryDirectory() as tmp:
            connected = Path(tmp) / "connected.png"
            watcher = subprocess.Popen(
                vncdo_argv(
                    self.server, "capture", str(connected), *awaiting("d"), *awaiting("0"),
                    options=self.options,
                ),
                stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )  # fmt: skip
            self.addCleanup(watcher.stderr.close)
            self.addCleanup(terminate, watcher)
            while not connected.exists() and watcher.poll() is None:
                time.sleep(0.1)

            for key in ("d", "0"):
                visitor = run_vncdo(self.server, "key", key, *awaiting(key), options=self.options)
                self.assertEqual(visitor.returncode, 0, f"visitor: {visitor.stderr}")

            _, stderr = watcher.communicate(timeout=30)
        self.assertEqual(watcher.returncode, 0, f"watcher: {stderr}")
