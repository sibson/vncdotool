from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import TestCase

from PIL import Image

from tests.goldens import scenes, video

from .imagediff import assert_images_match
from .utils import HOST, TIGERVNC, assert_fleet_current, port_open, run_vncdo

SOAK_TIMEOUT = float(os.environ.get("VNCDOTOOL_SOAK_TIMEOUT", "180"))
SETTLE_SECONDS = "2.0"


class TestVideoSoak(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        assert_fleet_current(TIGERVNC)

    def setUp(self) -> None:
        if not port_open(HOST, TIGERVNC.port):
            self.fail(f"{TIGERVNC.name} is not listening on {TIGERVNC.port}; {TIGERVNC.how_to_start}")

    def tearDown(self) -> None:
        run_vncdo(TIGERVNC, "key", "0")

    def test_the_decoder_survives_the_whole_video(self) -> None:
        expected = video.mask_ticker(video.to_image(video.frame(video.SEED, video.LENGTH)))
        left, top, width, height = video.patch_box()
        lanes = video.LANES["marks"][1]

        with tempfile.TemporaryDirectory() as tmp:
            started = Path(tmp) / "started.png"
            video.to_image(video.frame(video.SEED, 0)).crop(
                (left, top, left + width, top + height)
            ).save(started)
            out = Path(tmp) / "soak.png"

            result = run_vncdo(
                TIGERVNC,
                "key", video.PLAY_KEY,
                "rexpect", str(started), str(left), str(top),
                "rstable", SETTLE_SECONDS, "0", str(lanes), str(scenes.SIZE[0]), str(scenes.SIZE[1] - lanes),
                "capture", str(out),
                options=["--incremental-refreshes"],
                timeout=SOAK_TIMEOUT,
            )
            if result.returncode != 0:
                self.fail(f"vncdo exited {result.returncode}, stderr:\n{result.stderr}")

            captured = Image.open(out).convert("RGB")

        reached = scenes.read_patch(captured, video.PATCH_AT)
        self.assertEqual(
            reached,
            video.TERMINAL_GLYPH,
            f"the video stopped at phase glyph {reached!r} instead of reaching frame {video.LENGTH}",
        )

        assert_images_match(
            self,
            video.mask_ticker(captured),
            expected,
            "video-soak",
            message=f"frame {video.LENGTH} of seed {video.SEED:#x}",
        )
