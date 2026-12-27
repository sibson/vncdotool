from __future__ import annotations

import asyncio
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from PIL import Image, ImageChops, ImageStat

from tests import TestCaseMixin

from .imagediff import assert_images_match
from .test_mcp import VNCDO_MCP
from .utils import (
    SCENE_SERVERS,
    SCENES_DIR,
    SUBPROCESS_TIMEOUT_HEADROOM,
    TIGERVNC,
    FleetTestCase,
    VNCServer,
    awaiting,
    reset_to_scene_zero,
    run_vncdo,
    terminate,
    vncdo_argv,
)

SCENE = "c"
REPAINT_SECONDS = 2
LOSSY_MEAN_DIFFERENCE = 12
VP8_KEY_FRAME_START = b"\x9d\x01\x2a"


class PlaysVideos(TestCaseMixin):
    server: VNCServer

    def setUp(self) -> None:
        super().setUp()
        for program in ("ffmpeg", "ffprobe"):
            if shutil.which(program) is None:
                self.fail(f"{program} not found -- install ffmpeg, which plays the recordings back")

    def run_quietly(self, *argv: str) -> str:
        ran = subprocess.run(
            argv, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_HEADROOM
        )
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), f"{self.server.name}: {argv}")
        return ran.stdout.strip()

    def play(self, path: Path, start: float = 0) -> list[Image.Image]:
        with tempfile.TemporaryDirectory() as directory:
            self.run_quietly(
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(start),
                "-i",
                str(path),
                "-fps_mode",
                "passthrough",
                "-enc_time_base",
                "1:1000",
                str(Path(directory, "%04d.png")),
            )
            frames = []
            for frame in sorted(Path(directory).iterdir()):
                with Image.open(frame) as image:
                    frames.append(image.convert("RGB"))
        return frames

    def probe(self, path: Path) -> dict[str, Any]:
        return json.loads(
            self.run_quietly("ffprobe", "-v", "error", "-show_format", "-of", "json", str(path))
        )["format"]


class RecordsTheScreen(PlaysVideos):
    def setUp(self) -> None:
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        reset_to_scene_zero(self, self.server)

    def assertRecordedTheChange(self, path: Path) -> float:
        probed = self.probe(path)
        self.assertIn("duration", probed, f"{self.server.name}: the video was not closed")
        seconds = float(probed["duration"])
        started = datetime.fromisoformat(probed["tags"]["creation_time"].replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - started).total_seconds()
        self.assertTrue(
            0 < age < seconds + SUBPROCESS_TIMEOUT_HEADROOM,
            f"{self.server.name}: started {age}s ago",
        )
        self.assertGreater(seconds, REPAINT_SECONDS * 0.9, self.server.name)
        frames = self.play(path)
        near_the_end = self.play(path, start=seconds - 0.1)
        self.assertLess(len(near_the_end), len(frames), self.server.name)
        for frame, scene in ((frames[0], "0"), (frames[-1], SCENE), (near_the_end[0], SCENE)):
            with Image.open(SCENES_DIR / f"{scene}.png") as oracle:
                difference = ImageChops.difference(frame, oracle.convert("RGB"))
            self.assertLess(
                max(ImageStat.Stat(difference).mean),
                LOSSY_MEAN_DIFFERENCE,
                f"{self.server.name} {scene}",
            )
        return seconds

    def test_vncdo_records_a_change_no_command_waited_for(self) -> None:
        path = self.directory / "run.webm"
        script = ("pause", "1", "key", SCENE, "pause", str(REPAINT_SECONDS))
        ran = run_vncdo(self.server, *script, options=("--video", str(path)))
        self.assertEqual(ran.returncode, 0, f"{self.server.name}: {ran.stderr}")
        self.assertRecordedTheChange(path)

    def test_a_capture_while_recording_is_the_scene(self) -> None:
        shot = self.directory / "shot.png"
        script = ("key", SCENE, *awaiting(SCENE), "stable", "0.5", "capture", str(shot))
        ran = run_vncdo(self.server, *script, options=("--video", str(self.directory / "run.webm")))
        self.assertEqual(ran.returncode, 0, f"{self.server.name}: {ran.stderr}")
        self.assertNotIn("the video", ran.stderr, self.server.name)
        with Image.open(shot) as captured, Image.open(SCENES_DIR / f"{SCENE}.png") as oracle:
            assert_images_match(self, captured, oracle, f"{self.server.name}-video-{SCENE}")

    async def record(self, argv: list[str]) -> dict[str, Any]:
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:])) as client:
            answers = [
                await client.call_tool("video", {"save": "run.webm"}),
                await client.call_tool("key", {"combo": SCENE}),
            ]
            await asyncio.sleep(REPAINT_SECONDS)
            answers.append(await client.call_tool("video", {}))
        for answer in answers:
            self.assertFalse(answer.is_error, f"{self.server.name}: {answer.content}")
        stopped: Any = answers[-1].content[0]
        return json.loads(stopped.text)

    def test_the_mcp_tool_records_a_change_between_calls(self) -> None:
        argv = [VNCDO_MCP, *vncdo_argv(self.server, options=("-C", str(self.directory)))[1:]]
        budget = 2 * self.server.timeout + SUBPROCESS_TIMEOUT_HEADROOM
        stopped = asyncio.run(asyncio.wait_for(self.record(argv), budget))
        self.assertEqual(Path(stopped["saved"]).resolve(), (self.directory / "run.webm").resolve())
        seconds = self.assertRecordedTheChange(self.directory / "run.webm")
        self.assertAlmostEqual(seconds, stopped["seconds"], delta=0.1, msg=self.server.name)


class TestInterrupted(PlaysVideos, FleetTestCase):
    server = TIGERVNC

    def record_until(self, signum: int) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name, "run.webm")
        argv = vncdo_argv(self.server, "pause", "60", options=("--video", str(path)))
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(terminate, process)
        deadline = time.monotonic() + self.server.timeout
        while not (path.exists() and VP8_KEY_FRAME_START in path.read_bytes()):
            self.assertLess(time.monotonic(), deadline, f"{self.server.name}: no frame recorded")
            time.sleep(0.1)
        time.sleep(0.5)
        process.send_signal(signum)
        process.wait(timeout=SUBPROCESS_TIMEOUT_HEADROOM)
        return path

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_an_interrupted_run_closes_its_video(self) -> None:
        path = self.record_until(signal.SIGTERM)
        self.assertIn("duration", self.probe(path))
        self.assertTrue(self.play(path))

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_killed_run_leaves_the_frames_it_had(self) -> None:
        path = self.record_until(signal.SIGKILL)
        self.assertNotIn("duration", self.probe(path))
        self.assertTrue(self.play(path))


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for server in SCENE_SERVERS:
        name = f"TestVideo_{server.name.replace('-', '_')}"
        suite.addTests(
            loader.loadTestsFromTestCase(
                type(name, (RecordsTheScreen, FleetTestCase), {"server": server})
            )
        )
    suite.addTests(loader.loadTestsFromTestCase(TestInterrupted))
    return suite
