from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from PIL import Image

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
MAX_SIZE = (128, 128)
SCENES = ("c", "d")


class DrivesTheServer:
    def mcp_argv(self, script: Path) -> list[str]:
        argv = vncdo_argv(self.server, options=("--max-size", "x".join(map(str, MAX_SIZE)), "--record", str(script)))
        return [VNCDO_MCP, *argv[1:]]

    async def drive(self, argv: list[str]) -> dict[str, Any]:
        async with Client(StdioServerParameters(command=argv[0], args=argv[1:])) as client:
            shot = await client.call_tool("screenshot", {})
            self.assertFalse(shot.is_error, shot.content)
            for key in SCENES:
                for name, arguments in (("key", {"combo": key, "screenshot": False}),
                                        ("wait_stable", {"seconds": 1.0}),
                                        ("checkpoint", {"name": key})):
                    result = await client.call_tool(name, arguments)
                    self.assertFalse(result.is_error, f"{self.server.name}: {name} {arguments}: {result.content}")
            return json.loads(shot.content[1].text)

    def test_a_session_through_mcp_replays_with_vncdo(self) -> None:
        reset = run_vncdo(self.server, "key", "0", *awaiting("0"))
        self.assertEqual(reset.returncode, 0, reset.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "session.vdo"
            budget = 4 * self.server.timeout + SUBPROCESS_TIMEOUT_HEADROOM
            size = asyncio.run(asyncio.wait_for(self.drive(self.mcp_argv(script)), budget))
            self.assertLessEqual(size["width"], MAX_SIZE[0])
            self.assertLessEqual(size["height"], MAX_SIZE[1])
            for key in SCENES:
                with Image.open(Path(tmp) / f"{key}.png") as saved, Image.open(SCENES_DIR / f"{key}.png") as oracle:
                    assert_images_match(self, saved.convert("RGB"), oracle.convert("RGB"),
                                        f"{self.server.name}-mcp-checkpoint-{key}")
            recorded = script.read_text()

            run_vncdo(self.server, "key", "0", *awaiting("0"))
            replay = run_vncdo(self.server, str(script))
        self.assertEqual(replay.returncode, 0, f"{self.server.name}: replay of\n{recorded}\nfailed:\n{replay.stderr}")


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    for server in SCENE_SERVERS:
        name = f"TestMCP_{server.name.replace('-', '_')}"
        case = type(name, (DrivesTheServer, FleetTestCase), {"server": server})
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite
