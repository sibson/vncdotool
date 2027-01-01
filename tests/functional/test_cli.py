"""CLI-surface checks against the Docker Compose test fleet.

The smoke grid in utils.py covers the happy path per server; these
are the checks about vncdo's own behaviour, kept in one place rather than
duplicated per server.
"""

import json
import random
import tempfile
from pathlib import Path
from unittest import TestSuite

from PIL import Image, ImageOps, PngImagePlugin

from tests import TestCaseMixin
from vncdotool.command import ExitStatus

from .utils import (
    PNG_MAGIC,
    LIBVNCSERVER_EXAMPLE,
    SCENES_DIR,
    TIGERVNC,
    TIGERVNC_AUTH,
    FleetTestCase,
    VNCServer,
    X11VNC,
    awaiting,
    run_vncdo,
    screenshot_dir,
)

# The one fleet server with a password, so the only one that can prove a
# wrong password is rejected rather than ignored.
_SERVER = TIGERVNC_AUTH


class TestCLI(FleetTestCase):
    server = _SERVER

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


class TestExpect(FleetTestCase):
    server = TIGERVNC

    def test_exact_match_exits_success(self) -> None:
        result = run_vncdo(
            TIGERVNC, "key", "0", *awaiting("0"), "expect", str(SCENES_DIR / "0.png"), "0"
        )
        self.assertEqual(
            result.returncode,
            ExitStatus.SUCCESS,
            f"expect with fuzz 0 exited {result.returncode}:\n{result.stderr}",
        )

    def test_mismatch_exits_timeout(self) -> None:
        noise = Image.frombytes("RGB", (8, 8), random.Random(371).randbytes(8 * 8 * 3))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "noise.png"
            noise.save(target)
            result = run_vncdo(TIGERVNC, "expect", str(target), "0", options=("--timeout", "1"))
        self.assertEqual(
            result.returncode,
            ExitStatus.TIMEOUT,
            f"mismatched expect exited {result.returncode}:\n{result.stderr}",
        )

    def test_ignores_what_was_erased_from_a_capture(self) -> None:
        box = (40, 40, 80, 60)
        with tempfile.TemporaryDirectory() as tmp:
            options = ("--timeout", "2", "-C", tmp)
            captured = run_vncdo(
                TIGERVNC, "key", "s", *awaiting("s"), "capture", "screen.png", options=options
            )
            self.assertEqual(captured.returncode, 0, captured.stderr)
            with Image.open(Path(tmp, "screen.png")) as image:
                edited = image.convert("RGBA")
            edited.paste((1, 2, 3, 255), box)
            edited.save(Path(tmp, "painted.png"))
            edited.paste((1, 2, 3, 0), box)
            edited.save(Path(tmp, "erased.png"))

            painted = run_vncdo(TIGERVNC, "expect", "painted.png", options=options)
            erased = run_vncdo(TIGERVNC, "expect", "erased.png", options=options)

        self.assertEqual(painted.returncode, ExitStatus.TIMEOUT, painted.stderr)
        self.assertEqual(erased.returncode, 0, erased.stderr)


class PositionlessClick(TestCaseMixin):
    server: VNCServer
    lands_at: str

    def pointer_after(self, *commands: str) -> str:
        result = run_vncdo(self.server, *commands, "pointer")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_a_click_from_a_new_connection_leaves_the_pointer_where_the_server_said_it_was(
        self,
    ) -> None:
        self.assertEqual(self.pointer_after("move", "35", "46"), "35 46")
        self.assertEqual(self.pointer_after("click", "1"), self.lands_at)
        self.assertEqual(self.pointer_after("click", "1"), self.lands_at)


POSITIONLESS_CLICKS = (
    (X11VNC, "35 46"),
    (LIBVNCSERVER_EXAMPLE, "35 46"),
    (TIGERVNC, "0 0"),
)


def load_tests(loader, tests, pattern):
    suite = TestSuite()
    suite.addTests(tests)
    for server, lands_at in POSITIONLESS_CLICKS:
        name = f"TestPositionlessClick_{server.name.replace('-', '_')}"
        case = type(
            name, (PositionlessClick, FleetTestCase), {"server": server, "lands_at": lands_at}
        )
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


class TestJSON(FleetTestCase):
    server = TIGERVNC

    def test_json_reports_a_failed_expect(self) -> None:
        noise = Image.frombytes("RGB", (8, 8), random.Random(371).randbytes(8 * 8 * 3))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "noise.png"
            noise.save(target)
            result = run_vncdo(
                TIGERVNC, "expect", str(target), "0", options=("--json", "--timeout", "1")
            )
        report = json.loads(result.stdout)
        self.assertEqual(report["exit_status"], ExitStatus.TIMEOUT)
        self.assertEqual(report["error"]["kind"], "TIMEOUT")
        self.assertEqual(report["error"]["command"], f"expect {target} 0")
        self.assertEqual(report["captures"], [])

    def test_a_failed_rexpect_saves_an_image_that_matches_the_screen_it_saw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = ("--json", "--timeout", "2", "-C", tmp)
            captured = run_vncdo(
                TIGERVNC, "move", "0", "0", "rcapture", "ref.png", "20", "30", "40", "24",
                options=("--downscale", "160x160", "-C", tmp),
            )  # fmt: skip
            self.assertEqual(captured.returncode, 0, captured.stderr)
            with Image.open(Path(tmp, "ref.png")) as image:
                pnginfo = PngImagePlugin.PngInfo()
                pnginfo.add_text("comment", image.info["comment"])
                ImageOps.invert(image.convert("RGB")).save(Path(tmp, "ref.png"), pnginfo=pnginfo)

            failed = run_vncdo(
                TIGERVNC, "move", "0", "0", "rexpect", "ref.png", "20", "30", options=options
            )
            report = json.loads(failed.stdout)
            matched = run_vncdo(
                TIGERVNC, "move", "0", "0", "rexpect", "ref-actual.png", "20", "30",
                options=options,
            )  # fmt: skip

        self.assertEqual(report["error"]["kind"], "TIMEOUT")
        self.assertEqual(
            report["captures"], [{"path": "ref-actual.png", "width": 40, "height": 24}]
        )
        self.assertEqual(matched.returncode, 0, matched.stderr)

    def test_a_successful_run_reports_desktop_pointer_and_captures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            whole, part = Path(tmp) / "whole.png", Path(tmp) / "part.png"
            result = run_vncdo(
                TIGERVNC, "move", "12", "34", "capture", str(whole), "rcapture", str(part), "0", "0", "16", "8",
                "pointer", options=("--json",),
            )  # fmt: skip
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            with Image.open(whole) as image:
                width, height = image.size
        self.assertEqual(report["exit_status"], 0)
        self.assertIsNone(report["error"])
        self.assertEqual(report["pointer"], {"x": 12, "y": 34})
        self.assertEqual((report["desktop"]["width"], report["desktop"]["height"]), (width, height))
        self.assertEqual(report["desktop"]["scale_factor"], 1)
        self.assertEqual(
            report["captures"],
            [
                {"path": str(whole), "width": width, "height": height},
                {"path": str(part), "width": 16, "height": 8},
            ],
        )

    def test_scale_shrinks_captures_and_reports_the_scale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            whole, part = Path(tmp) / "whole.png", Path(tmp) / "part.png"
            result = run_vncdo(
                TIGERVNC, "capture", str(whole), "rcapture", str(part), "8", "8", "32", "16",
                options=("--json", "--downscale", "160x160"),
            )  # fmt: skip
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(whole) as image:
                whole_size = image.size
            with Image.open(part) as image:
                part_size = image.size
        report = json.loads(result.stdout)
        self.assertEqual(report["desktop"]["scale_factor"], 1.6)
        self.assertEqual((report["desktop"]["width"], report["desktop"]["height"]), (256, 192))
        self.assertEqual(whole_size, (160, 120))
        self.assertEqual(part_size, (32, 16))
        self.assertEqual(
            [(c["width"], c["height"]) for c in report["captures"]], [whole_size, part_size]
        )

    def test_a_scaled_script_replays_with_no_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            capture = run_vncdo(
                TIGERVNC, "capture", "ref.png", options=("--downscale", "160x160", "-C", tmp)
            )
            self.assertEqual(capture.returncode, 0, capture.stderr)
            Path(tmp, "test.vdo").write_text("downscale 160x160\nexpect ref.png 10\n")
            replay = run_vncdo(TIGERVNC, "test.vdo", options=("-C", tmp))
            self.assertEqual(replay.returncode, 0, replay.stderr)

    def test_an_unreachable_server_has_no_desktop(self) -> None:
        closed = TIGERVNC._replace(port=1)
        result = run_vncdo(closed, "pause", "0", options=("--json",))
        report = json.loads(result.stdout)
        self.assertEqual(report["exit_status"], ExitStatus.CONNECTION_FAILED)
        self.assertIsNone(report["desktop"])
        self.assertEqual(report["error"]["kind"], "CONNECTION_FAILED")
        self.assertIsNone(report["error"]["command"])
