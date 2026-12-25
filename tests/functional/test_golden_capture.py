from __future__ import annotations

import tempfile
from pathlib import Path

from tests import TestCaseMixin
from tests.goldens import capture
from tests.unit.test_goldens import FIXTURE_ROOT, Fixture

from .utils import TIGERVNC, X11VNC, FleetTestCase, VNCServer

PIXEL_FORMAT = "bgrx8888"


class GoldenCapture(TestCaseMixin):
    server: VNCServer
    encoding: str

    def test_captures_a_fixture_that_replays_to_its_scenes(self) -> None:
        name = capture.fixture_name(self.server, self.encoding, PIXEL_FORMAT)
        committed = Fixture(FIXTURE_ROOT / name)
        with tempfile.TemporaryDirectory() as tmp:
            capture.main([
                "--server", self.server.name,
                "--encoding", self.encoding,
                "--pixel-format", PIXEL_FORMAT,
                "--output-dir", tmp,
            ])
            captured = Fixture(Path(tmp) / name)

            self.assertEqual(
                [step.name for step in captured.steps()],
                [step.name for step in committed.steps()],
            )
            self.assertIn(
                self.encoding,
                [seen["name"] for seen in captured.conditions["meta"]["encodings_seen"]],
            )
            mismatch = captured.replay_mismatch()
            if mismatch is not None:
                self.fail(mismatch)


class TestTigerVNCGoldenCapture(GoldenCapture, FleetTestCase):
    server = TIGERVNC
    encoding = "raw"


class TestX11VNCGoldenCapture(GoldenCapture, FleetTestCase):
    server = X11VNC
    encoding = "corre"
