from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from vncdotool.webm import CLUSTER, CUE_CLUSTER_POSITION, CUES, SEGMENT, UNKNOWN_SIZE, WebMWriter, _ident, _uint


class TestCues(unittest.TestCase):
    def test_each_frame_has_a_cue_that_points_at_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "run.webm")
            writer = WebMWriter(path, 160, 120, started_ns=0)
            for milliseconds, colour in enumerate(("red", "white", "blue")):
                writer.write(Image.new("RGB", (160, 120), colour), milliseconds * 200)
            writer.close(1000)
            data = path.read_bytes()

        segment = data.index(_ident(SEGMENT)) + len(_ident(SEGMENT)) + len(UNKNOWN_SIZE)
        clusters = [found.start() - segment for found in re.finditer(re.escape(_ident(CLUSTER)), data)]
        self.assertEqual(len(clusters), 4)
        cues = data[data.rindex(_ident(CUES)):]
        for position in clusters:
            self.assertIn(_uint(CUE_CLUSTER_POSITION, position), cues)
