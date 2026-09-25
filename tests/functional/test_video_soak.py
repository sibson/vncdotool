from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import TestCase

from PIL import Image

from tests.goldens import scenes, video
from vncdotool import pixelformat

from .imagediff import assert_images_match
from .test_encodings import EMITTED
from .utils import HOST, TIGERVNC, assert_fleet_current, port_open, run_vncdo

SOAK_TIMEOUT = float(os.environ.get("VNCDOTOOL_SOAK_TIMEOUT", "180"))
SETTLE_SECONDS = "2.0"


class SoaksThroughTheVideo:
    encoding: str
    pixel_format: str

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
        label = f"video-soak-{self.encoding}-{self.pixel_format}"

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
                options=[
                    "--incremental-refreshes",
                    "--encodings", self.encoding,
                    "--pixel-format", self.pixel_format,
                ],
                timeout=SOAK_TIMEOUT,
            )
            if result.returncode != 0:
                self.fail(f"{label}: vncdo exited {result.returncode}, stderr:\n{result.stderr}")

            captured = Image.open(out).convert("RGB")

        reached = scenes.read_patch(captured, video.PATCH_AT)
        self.assertEqual(
            reached,
            video.TERMINAL_GLYPH,
            f"{label}: the video stopped at phase glyph {reached!r} instead of reaching frame {video.LENGTH}",
        )

        assert_images_match(
            self,
            video.mask_ticker(captured),
            expected,
            label,
            tolerance=pixelformat.channel_tolerance(pixelformat.PIXEL_FORMATS[self.pixel_format]),
            message=f"frame {video.LENGTH} of seed {video.SEED:#x}",
        )


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: object) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for encoding in sorted(EMITTED[TIGERVNC.name]):
        for pixel_format in sorted(pixelformat.PIXEL_FORMATS):
            case = type(
                f"TestSoak_{encoding}_{pixel_format}",
                (SoaksThroughTheVideo, TestCase),
                {"encoding": encoding, "pixel_format": pixel_format},
            )
            suite.addTest(case("test_the_decoder_survives_the_whole_video"))
    return suite
