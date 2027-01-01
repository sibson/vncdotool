"""Replay committed decoder goldens. No fleet, no network, no reactor.

Capture these with `make goldens`; see specs/decoder-goldens.md.
"""

from __future__ import annotations

import gzip
import json
import random
import unittest
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image

from tests.unit.utils import make_client
from vncdotool import imagematch, pixelformat
from vncdotool.client import VNCDoToolClient

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "goldens"
SCENES_DIR = Path(__file__).resolve().parents[1] / "goldens" / "scenes"

TOLERANCE_KINDS = ("format-quantization", "jpeg-lossy")

CORRUPTIONS = 60
# The first rectangle's geometry, then its data. Damage to the encoding number
# between them would end almost every run at "unknown encoding". The first
# update opens with a pseudo-rectangle instead, so it is always sent intact.
NEAR_THE_START = (*range(4, 12), *range(16, 100))


class Fixture:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.name = path.name
        self.conditions = json.loads((path / "conditions.json").read_text())

    @property
    def tolerance(self) -> Tuple[int, int, int]:
        red, green, blue = self.conditions["tolerance"]
        return red, green, blue

    @property
    def fuzz(self) -> int:
        return self.conditions["fuzz"]

    @property
    def blur(self) -> int:
        return self.conditions["blur"]

    @property
    def tolerance_kind(self) -> str:
        return self.conditions["tolerance_kind"]

    def mismatch(self, actual: Image.Image, expected: Image.Image) -> Optional[str]:
        if self.tolerance_kind == "jpeg-lossy":
            if imagematch.matches(actual, expected, self.fuzz, self.blur):
                return None
            worst = imagematch.worst_delta(actual, expected, self.blur)
            return f"{worst:.1f} from its oracle, further than {self.fuzz} at blur {self.blur}"
        difference = first_difference(actual, expected, self.tolerance)
        if difference is None:
            return None
        x, y, got, want = difference
        return f"pixel ({x},{y}) decoded {got}, expected {want}"

    def steps(self) -> List[Path]:
        return sorted(self.path.glob("step-*.bin.gz"))

    def client(self) -> VNCDoToolClient:
        # The replay runs the handshake, so it offers what it is configured to
        # offer. A lossy fixture was captured by a client asking for JPEG, and
        # the decoder refuses a JPEG rectangle nobody asked for.
        client = make_client(
            pixel_format=self.conditions["pixel_format"],
            jpeg_quality=self.conditions.get("jpeg_quality"),
        )
        client.dataReceived(gzip.decompress((self.path / "init.bin.gz").read_bytes()))
        return client


def fixtures() -> List[Fixture]:
    return [
        Fixture(path)
        for path in sorted(FIXTURE_ROOT.iterdir())
        if (path / "conditions.json").exists()
    ]


def first_difference(
    actual: Image.Image, expected: Image.Image, tolerance: Tuple[int, int, int]
) -> Optional[Tuple[int, int, tuple, tuple]]:
    """The first pixel further from its oracle than the format can account for.

    Per channel: rgb565's 6-bit green permits half the error its 5-bit red and
    blue do.
    """
    left, right = actual.convert("RGB").tobytes(), expected.convert("RGB").tobytes()
    if actual.size != expected.size:
        raise AssertionError(f"decoded {actual.size}, expected {expected.size}")
    width, _ = actual.size
    for offset in range(0, len(left), 3):
        got, want = left[offset : offset + 3], right[offset : offset + 3]
        if any(abs(a - b) > bound for a, b, bound in zip(got, want, tolerance)):
            pixel = offset // 3
            return pixel % width, pixel // width, tuple(got), tuple(want)
    return None


class TestGoldens(unittest.TestCase):
    def test_at_least_one_fixture_is_committed(self) -> None:
        self.assertTrue(
            fixtures(), f"no golden fixtures under {FIXTURE_ROOT}; capture one with `make goldens`"
        )


class GoldenReplay:
    fixture: Fixture

    def test_says_which_kind_of_tolerance_it_carries(self) -> None:
        fixture = self.fixture
        self.assertIn(
            fixture.tolerance_kind,
            TOLERANCE_KINDS,
            "a fixture must say whether its tolerance bounds the format's "
            "quantization or a lossy encoding's error; the two are unrelated "
            "numbers and only one of them falls out of the pixel format",
        )
        if fixture.tolerance_kind == "format-quantization":
            self.assertEqual(
                fixture.tolerance,
                pixelformat.channel_tolerance(
                    pixelformat.PIXEL_FORMATS[fixture.conditions["pixel_format"]]
                ),
                "a format-quantization tolerance is the format's own, never a chosen number",
            )
        else:
            self.assertIsInstance(fixture.fuzz, (int, float))
            self.assertIsInstance(fixture.blur, int)

    def test_decodes_to_its_oracle(self) -> None:
        fixture = self.fixture
        client = fixture.client()
        for step in fixture.steps():
            client.dataReceived(gzip.decompress(step.read_bytes()))
            key = step.name.removesuffix(".bin.gz").split("-", 2)[2]
            expected = Image.open(SCENES_DIR / f"{key}.png")
            self.assertIsNotNone(client.screen, f"{step.name}: no framebuffer after the update")
            mismatch = fixture.mismatch(client.screen, expected)
            if mismatch is not None:
                self.fail(f"{fixture.name} {step.name}: {mismatch}")

    def test_corrupted_updates_raise_nothing(self) -> None:
        corrupt = random.Random(self.fixture.name)
        updates = [gzip.decompress(step.read_bytes()) for step in self.fixture.steps()]
        for index in range(CORRUPTIONS):
            client = self.fixture.client()
            client.MAX_DESKTOP_PIXELS = 1 << 20
            *intact, last = updates[: 2 + index % (len(updates) - 1)]
            damaged = bytearray(last)
            damaged[corrupt.choice(NEAR_THE_START)] = corrupt.randrange(256)
            damaged[corrupt.randrange(len(last))] = corrupt.randrange(256)
            client.dataReceived(b"".join(intact))
            client.dataReceived(bytes(damaged))


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: object
) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestGoldens))
    for fixture in fixtures():
        name = f"TestGolden_{fixture.name.replace('-', '_')}"
        case = type(name, (GoldenReplay, unittest.TestCase), {"fixture": fixture})
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


if __name__ == "__main__":
    unittest.main()
