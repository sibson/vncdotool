from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tests import TestCaseMixin
from tests.goldens import scenes, video
from vncdotool import api, decoders, pixelformat
from vncdotool.client import VNCDoToolFactory

from .imagediff import assert_images_match
from .test_encodings import EMITTED, RECTANGLE_ENCODING
from .utils import HOST, TIGERVNC, FleetTestCase, run_vncdo

SOAK_TIMEOUT = float(os.environ.get("VNCDOTOOL_SOAK_TIMEOUT", "180"))
START_TIMEOUT = 10.0
SETTLE_SECONDS = 2.0
PLAY = "import sys; from tests.functional.video_soak import play; play(*sys.argv[1:])"


def play(encoding: str, pixel_format: str, started: str, out: str) -> None:
    logging.basicConfig(level=logging.DEBUG)
    offers = {
        "encodings": [decoders.ENCODING_NAMES[encoding]],
        "pixel_format": pixelformat.PIXEL_FORMATS[pixel_format],
    }
    factory = type("SoakFactory", (VNCDoToolFactory,), offers)
    left, top, _, _ = video.patch_box()
    lanes = video.LANES["marks"][1]
    with api.connect(f"{HOST}::{TIGERVNC.port}", factory_class=factory) as client:
        client.keyPress(video.PLAY_KEY)
        client.expectRegion(started, left, top, timeout=START_TIMEOUT)
        client.stableRegion(
            SETTLE_SECONDS, 0, lanes, video.WIDTH, video.HEIGHT - lanes, timeout=SOAK_TIMEOUT
        )
        client.renderScreen().save(out)
    api.shutdown()


class SoaksThroughTheVideo(TestCaseMixin):
    encoding: str
    pixel_format: str

    def tearDown(self) -> None:
        run_vncdo(TIGERVNC, "key", "0")

    def test_the_decoder_survives_the_whole_video(self) -> None:
        left, top, width, height = video.patch_box()
        label = f"video-soak-{self.encoding}-{self.pixel_format}"

        with tempfile.TemporaryDirectory() as tmp:
            started = Path(tmp) / "started.png"
            opening = video.to_image(video.frame(video.SEED, 0))
            opening.crop((left, top, left + width, top + height)).save(started)
            out = Path(tmp) / "soak.png"
            result = subprocess.run(
                [sys.executable, "-c", PLAY, self.encoding, self.pixel_format, started, out],
                capture_output=True,
                text=True,
                timeout=SOAK_TIMEOUT + 60,
            )
            if result.returncode != 0:
                self.fail(f"{label}: exited {result.returncode}:\n{result.stderr[-4000:]}")
            captured = Image.open(out).convert("RGB")

        reached = scenes.read_patch(captured, video.PATCH_AT)
        self.assertEqual(
            reached,
            video.TERMINAL_GLYPH,
            f"{label}: the video stopped at phase glyph {reached!r}, before frame {video.LENGTH}",
        )
        self.assertIn(
            decoders.ENCODING_NAMES[self.encoding].name,
            RECTANGLE_ENCODING.findall(result.stderr),
        )
        assert_images_match(
            self,
            captured,
            video.to_image(video.frame(video.SEED, video.LENGTH)),
            label,
            tolerance=pixelformat.channel_tolerance(pixelformat.PIXEL_FORMATS[self.pixel_format]),
            message=f"frame {video.LENGTH} of seed {video.SEED:#x}",
        )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: object
) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for encoding in sorted(EMITTED[TIGERVNC.name]):
        for pixel_format in sorted(pixelformat.PIXEL_FORMATS):
            case = type(
                f"TestSoak_{encoding}_{pixel_format}",
                (SoaksThroughTheVideo, FleetTestCase),
                {"server": TIGERVNC, "encoding": encoding, "pixel_format": pixel_format},
            )
            suite.addTests(loader.loadTestsFromTestCase(case))
    return suite
