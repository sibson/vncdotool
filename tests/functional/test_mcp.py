from __future__ import annotations

import asyncio
import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.types import ImageContent, TextContent
from PIL import Image

from tests import TestCaseMixin
from vncdotool.client import VNCDoToolClient

from .imagediff import assert_images_match
from .utils import (
    KASMVNC,
    SCENE_SERVERS,
    SCENES_DIR,
    SUBPROCESS_TIMEOUT_HEADROOM,
    VNCDO,
    FleetTestCase,
    VNCServer,
    awaiting,
    run_vncdo,
    vncdo_argv,
)

VNCDO_MCP = str(Path(VNCDO).with_name(Path(VNCDO).name.replace("vncdo", "vncdo-mcp")))
SCALE_BOX = "128x128"
SCENES = ("c", "d")


class DrivesTheServer(TestCaseMixin):
    server: VNCServer
    scene: str

    def mcp_argv(self) -> list[str]:
        argv = vncdo_argv(self.server, options=("--scale-down", SCALE_BOX))
        return [VNCDO_MCP, *argv[1:]]

    async def drive(self, argv: list[str]) -> tuple[dict[str, Any], Image.Image]:
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:])) as client:
            pressed = await client.call_tool("key", {"combo": self.scene, "screenshot": False})
            self.assertFalse(pressed.is_error, f"{self.server.name}: key {self.scene}: {pressed.content}")
            shot = await client.call_tool("stable", {"seconds": 1.0})
            self.assertFalse(shot.is_error, f"{self.server.name}: stable after {self.scene}: {shot.content}")
            picture, summary = shot.content[0], shot.content[1]
            assert isinstance(picture, ImageContent)
            assert isinstance(summary, TextContent)
            image = Image.open(io.BytesIO(base64.b64decode(picture.data))).convert("RGB")
            return json.loads(summary.text), image

    def test_a_screenshot_through_mcp_is_the_scene_scaled_down(self) -> None:
        reset = run_vncdo(self.server, "key", "0", *awaiting("0"))
        self.assertEqual(reset.returncode, 0, reset.stderr)
        budget = 2 * self.server.timeout + SUBPROCESS_TIMEOUT_HEADROOM
        summary, image = asyncio.run(asyncio.wait_for(self.drive(self.mcp_argv()), budget))
        self.assertEqual(summary["scale_factor"], 2, f"{self.server.name}: {summary}")
        with Image.open(SCENES_DIR / f"{self.scene}.png") as oracle:
            expected = VNCDoToolClient._shrink(oracle.convert("RGB"), 2)
        assert_images_match(self, image, expected, f"{self.server.name}-mcp-{self.scene}")

    async def record(self, argv: list[str], cwd: str) -> list[str]:
        steps = (
            ("key", {"combo": self.scene, "screenshot": False}),
            ("stable", {"seconds": 1.0}),
            ("screenshot", {"save": f"{self.scene}.png"}),
        )
        lines = []
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:], cwd=cwd)) as client:
            for tool, arguments in steps:
                called = await client.call_tool(tool, arguments)
                self.assertFalse(called.is_error, f"{self.server.name}: {tool}: {called.content}")
                summary = called.content[-1]
                assert isinstance(summary, TextContent)
                lines.append(json.loads(summary.text)["vdo"])
        return lines

    def test_the_vdo_lines_and_saved_reference_replay_through_vncdo(self) -> None:
        with tempfile.TemporaryDirectory() as project:
            reset = run_vncdo(self.server, "key", "0", *awaiting("0"))
            self.assertEqual(reset.returncode, 0, reset.stderr)
            budget = 3 * self.server.timeout + SUBPROCESS_TIMEOUT_HEADROOM
            Path(project, "outputs").mkdir()
            argv = [*self.mcp_argv(), "-C", "outputs"]
            lines = asyncio.run(asyncio.wait_for(self.record(argv, project), budget))
            Path(project, "outputs", "test.vdo").write_text("\n".join([f"scale-down {SCALE_BOX}", *lines, ""]))
            reset = run_vncdo(self.server, "key", "0", *awaiting("0"))
            self.assertEqual(reset.returncode, 0, reset.stderr)
            replayed = run_vncdo(self.server, "test.vdo", options=("-C", "outputs"), cwd=project)
            self.assertEqual(replayed.returncode, 0, f"{self.server.name}: {lines}: {replayed.stderr}")


class TestMCPKasmVNCPointer(FleetTestCase):
    server = KASMVNC
    dialect = "kasmvnc"

    async def move_then_screenshot(self) -> Any:
        options = ("--timeout", "5", "--dialect", self.dialect)
        argv = [VNCDO_MCP, *vncdo_argv(self.server, options=options)[1:]]
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:])) as client:
            moved = await client.call_tool("move", {"x": 10, "y": 10})
            self.assertFalse(moved.is_error, f"{self.server.name}: move: {moved.content}")
            return await client.call_tool("screenshot", {})

    def test_a_pointer_event_in_the_kasmvnc_dialect_leaves_the_session_answering(self) -> None:
        shot = asyncio.run(asyncio.wait_for(self.move_then_screenshot(), 10 + SUBPROCESS_TIMEOUT_HEADROOM))
        self.assertFalse(shot.is_error, f"{self.server.name}: screenshot after move: {shot.content}")


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for server in SCENE_SERVERS:
        for scene in SCENES:
            name = f"TestMCP_{server.name.replace('-', '_')}_{scene}"
            case = type(name, (DrivesTheServer, FleetTestCase), {"server": server, "scene": scene})
            suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(loader.loadTestsFromTestCase(TestMCPKasmVNCPointer))
    return suite
