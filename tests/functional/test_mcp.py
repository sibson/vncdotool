from __future__ import annotations

import asyncio
import base64
import io
import json
import unittest
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from PIL import Image

from vncdotool.client import VNCDoToolClient

from .imagediff import assert_images_match
from .utils import (
    SCENE_SERVERS,
    SCENES_DIR,
    SUBPROCESS_TIMEOUT_HEADROOM,
    VNCDO,
    FleetTestCase,
    awaiting,
    run_vncdo,
    vncdo_argv,
)

VNCDO_MCP = str(Path(VNCDO).with_name(Path(VNCDO).name.replace("vncdo", "vncdo-mcp")))
SCALE_BOX = "128x128"
SCENES = ("c", "d")


class DrivesTheServer:
    def mcp_argv(self) -> list[str]:
        argv = vncdo_argv(self.server, options=("--scale-down", SCALE_BOX))
        return [VNCDO_MCP, *argv[1:]]

    async def drive(self, argv: list[str]) -> dict[str, tuple[dict[str, Any], Image.Image]]:
        shots = {}
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:])) as client:
            for key in SCENES:
                pressed = await client.call_tool("key", {"combo": key, "screenshot": False})
                self.assertFalse(pressed.is_error, f"{self.server.name}: key {key}: {pressed.content}")
                shot = await client.call_tool("wait_stable", {"seconds": 1.0})
                self.assertFalse(shot.is_error, f"{self.server.name}: wait_stable after {key}: {shot.content}")
                image = Image.open(io.BytesIO(base64.b64decode(shot.content[0].data))).convert("RGB")
                shots[key] = (json.loads(shot.content[1].text), image)
        return shots

    def test_screenshots_through_mcp_are_the_scene_scaled_down(self) -> None:
        reset = run_vncdo(self.server, "key", "0", *awaiting("0"))
        self.assertEqual(reset.returncode, 0, reset.stderr)
        budget = 4 * self.server.timeout + SUBPROCESS_TIMEOUT_HEADROOM
        shots = asyncio.run(asyncio.wait_for(self.drive(self.mcp_argv()), budget))
        for key, (summary, image) in shots.items():
            self.assertEqual(summary["scale_factor"], 2, f"{self.server.name}: {summary}")
            with Image.open(SCENES_DIR / f"{key}.png") as oracle:
                expected = VNCDoToolClient._shrink(oracle.convert("RGB"), 2)
            assert_images_match(self, image, expected, f"{self.server.name}-mcp-{key}")


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for server in SCENE_SERVERS:
        name = f"TestMCP_{server.name.replace('-', '_')}"
        case = type(name, (DrivesTheServer, FleetTestCase), {"server": server})
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite
