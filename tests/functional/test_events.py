"""Event-sink checks: did the client's input actually arrive.

Two sinks, two questions: vncev answers "what did the client put on the
wire", the x11vnc container's `xev -root` answers "did the server turn
that into a real X event". Both are polled through `docker compose logs`,
the only handle either sink offers.
"""

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, List
from unittest import TestCase

from mcp import Client, StdioServerParameters

from .test_mcp import VNCDO_MCP
from .utils import HOST, SUBPROCESS_TIMEOUT_HEADROOM, VNCEV, X11VNC, port_open, run_vncdo, vncdo_argv

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "tests" / "servers" / "docker-compose.yml"

LOG_POLL_INTERVAL = 0.5
LOG_POLL_DEADLINE = 15.0


def _docker_compose_available() -> bool:
    return shutil.which("docker") is not None


def _compose_logs(service: str) -> str:
    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "logs", service],
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    return result.stdout + result.stderr


def wait_for_log_line(
    service: str, needle_patterns: List[str], deadline: float = LOG_POLL_DEADLINE, offset: int = 0
) -> str:
    """Poll `docker compose logs <service>` until every pattern has matched, or give up.

    `offset` is a character position into the accumulated log, so a line
    left over from an earlier test can't satisfy this one's assertion.
    Returns the log text past that offset.
    """
    remaining = set(needle_patterns)
    end = time.monotonic() + deadline
    logs = ""
    while time.monotonic() < end:
        logs = _compose_logs(service)[offset:]
        remaining = {p for p in remaining if not re.search(p, logs, re.MULTILINE)}
        if not remaining:
            return logs
        time.sleep(LOG_POLL_INTERVAL)
    return logs


class TestVNCEVSink(TestCase):
    """Client conformance: what vncev saw the client actually send."""

    def setUp(self) -> None:
        if not _docker_compose_available():
            self.fail("docker not available")
        if not port_open(HOST, VNCEV.port):
            self.fail(
                f"vncev not reachable on {HOST}:{VNCEV.port} -- "
                "start the servers first with `make servers-up`"
            )

    def test_keypress_seen_by_vncev(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "key", "x")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        # Asserting on 0x78 rather than the keysym name: vncev's name lookup
        # needs a readable keysym.h in its cwd, which the container lacks.
        logs = wait_for_log_line("vncev", [r"down:.*\(0x78\)", r"up:.*\(0x78\)"], offset=offset)
        down = re.search(r"down:.*\(0x78\)", logs)
        up = re.search(r"up:.*\(0x78\)", logs)
        self.assertIsNotNone(down, f"no keydown seen in vncev logs:\n{logs}")
        self.assertIsNotNone(up, f"no keyup seen in vncev logs:\n{logs}")
        self.assertLess(down.start(), up.start(), f"keyup seen before keydown in vncev logs:\n{logs}")

    def test_special_keys_seen_by_vncev(self) -> None:
        """A named key, a function key, and a modifier combo reach the wire
        with the keysyms KEYMAP says they should.

        Wire-level only. Whether a server then turns those keysyms into the
        right input is a separate, layout-sensitive question -- see
        specs/testing-framework.md's "Special keys across servers" TODO.
        """
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "key", "enter", "key", "f1", "key", "ctrl-c")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        # enter, f1, ctrl, c
        keysyms = ["0xff0d", "0xffbe", "0xffe3", "0x63"]
        patterns = [rf"down:.*\({k}\)" for k in keysyms]
        logs = wait_for_log_line("vncev", patterns, offset=offset)
        for keysym in keysyms:
            self.assertRegex(logs, rf"down:.*\({keysym}\)", f"no keydown for {keysym}:\n{logs}")
            self.assertRegex(logs, rf"up:.*\({keysym}\)", f"no keyup for {keysym}:\n{logs}")

        # The modifier has to wrap the key it modifies, or the combo is
        # three unrelated keystrokes as far as the server is concerned.
        ctrl_down = re.search(r"down:.*\(0xffe3\)", logs)
        c_down = re.search(r"down:.*\(0x63\)", logs)
        ctrl_up = re.search(r"up:.*\(0xffe3\)", logs)
        self.assertLess(ctrl_down.start(), c_down.start(), f"ctrl pressed after c:\n{logs}")
        self.assertLess(c_down.start(), ctrl_up.start(), f"ctrl released before c:\n{logs}")

    def test_mousemove_seen_by_vncev(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "move", "10", "20", "click", "1")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        logs = wait_for_log_line("vncev", [r"Ptr: mouse button mask 0x1 at 10,20"], offset=offset)
        self.assertRegex(
            logs,
            r"Ptr: mouse button mask 0x1 at 10,20",
            f"no matching pointer event seen in vncev logs:\n{logs}",
        )

    def test_click_button_two_seen_by_vncev(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "move", "10", "20", "click", "2")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        logs = wait_for_log_line("vncev", [r"Ptr: mouse button mask 0x2 at 10,20"], offset=offset)
        self.assertRegex(logs, r"Ptr: mouse button mask 0x2 at 10,20", f"no button-2 press in vncev logs:\n{logs}")

    def test_click_at_a_position_lands_there(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "click", "1", "31", "42")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        logs = wait_for_log_line("vncev", [r"Ptr: mouse button mask 0x1 at 31,42"], offset=offset)
        self.assertRegex(logs, r"Ptr: mouse button mask 0x1 at 31,42", f"no click at 31,42 in vncev logs:\n{logs}")

    def test_scroll_sends_wheel_buttons(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "scroll", "down", "2", "33", "44", "scroll", "up", "33", "44")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        points = [rf"Ptr: mouse button mask {mask} at 33,44\b" for mask in ("0x10", "0x10", "0x8")]
        logs = wait_for_log_line("vncev", points, offset=offset)
        self.assertInOrder(logs, points)

    def test_scale_maps_a_click_to_the_centre_of_its_block(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "click", "1", "10", "20", "pointer", options=("--scale-down", "2"))
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")
        self.assertEqual(result.stdout.strip(), "10 20")

        logs = wait_for_log_line("vncev", [r"Ptr: mouse button mask 0x1 at 21,41"], offset=offset)
        self.assertRegex(logs, r"Ptr: mouse button mask 0x1 at 21,41", f"no click at 21,41 in vncev logs:\n{logs}")

    def test_pointer_prints_where_the_pointer_was_put(self) -> None:
        result = run_vncdo(VNCEV, "move", "51", "62", "pointer")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")
        self.assertEqual(result.stdout.strip(), "51 62")

    def test_drag_sends_every_intermediate_point(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "move", "10", "20", "mousedown", "1", "drag", "15", "20", "mouseup", "1")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        points = [rf"Ptr: mouse button mask 0x1 at {x},20\b" for x in range(10, 16)]
        logs = wait_for_log_line("vncev", points, offset=offset)
        self.assertInOrder(logs, points)

    def test_a_long_drag_arrives_in_ten_steps(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "mousedown", "1", "10", "20", "drag", "410", "20", "mouseup", "1")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        points = [rf"Ptr: mouse button mask 0x1 at {x},20\b" for x in range(10, 411, 40)]
        logs = wait_for_log_line("vncev", points, offset=offset)
        self.assertInOrder(logs, points)

    def test_a_key_count_presses_the_key_that_many_times(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "key", "a", "3", "key", "b")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        events = [rf"{edge}:.*\({k}\)" for k in ("0x61", "0x61", "0x61", "0x62") for edge in ("down", "up")]
        logs = wait_for_log_line("vncev", events, offset=offset)
        self.assertInOrder(logs, events)

    def test_type_seen_by_vncev(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "type", "abc")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        events = [rf"{edge}:.*\({k}\)" for k in ("0x61", "0x62", "0x63") for edge in ("down", "up")]
        logs = wait_for_log_line("vncev", events, offset=offset)
        self.assertInOrder(logs, events)

    def test_typesecret_seen_by_vncev_and_not_logged(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "typesecret", "CI_LOGIN", options=("-vv",),
                           env={"VNCDOTOOL_SECRET_CI_LOGIN": "aZ-"})
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        events = [rf"{edge}:.*\({k}\)" for k in ("0x61", "0x5a", "0x2d") for edge in ("down", "up")]
        logs = wait_for_log_line("vncev", events, offset=offset)
        self.assertInOrder(logs, events)
        self.assertNotIn("keyPress", result.stderr)

    def test_type_secret_through_mcp_seen_by_vncev(self) -> None:
        offset = len(_compose_logs("vncev"))
        argv = [VNCDO_MCP, *vncdo_argv(VNCEV)[1:]]
        params = StdioServerParameters(command=argv[0], args=argv[1:], env={"VNCDOTOOL_SECRET_LOGIN": "bq"})

        async def type_secret() -> Any:
            async with Client(params) as client:
                return await client.call_tool("type_secret", {"name": "LOGIN", "screenshot": False, "settle": 0})

        typed = asyncio.run(asyncio.wait_for(type_secret(), VNCEV.timeout + SUBPROCESS_TIMEOUT_HEADROOM))
        self.assertFalse(typed.is_error, typed.content)
        self.assertEqual(json.loads(typed.content[0].text), {"vdo": "typesecret LOGIN"})

        events = [rf"{edge}:.*\({k}\)" for k in ("0x62", "0x71") for edge in ("down", "up")]
        logs = wait_for_log_line("vncev", events, offset=offset)
        self.assertInOrder(logs, events)

    def test_type_above_latin1_sends_unicode_keysyms(self) -> None:
        offset = len(_compose_logs("vncev"))
        result = run_vncdo(VNCEV, "type", "éα😀")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        downs = [rf"down:.*\({k}\)" for k in ("0xe9", "0x10003b1", "0x101f600")]
        logs = wait_for_log_line("vncev", downs, offset=offset)
        self.assertInOrder(logs, downs)

    def test_vdo_file_argument_runs_inline(self) -> None:
        offset = len(_compose_logs("vncev"))
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "middle.vdo"
            script.write_text("key y\n")
            result = run_vncdo(VNCEV, "key", "x", str(script), "key", "z")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        downs = [rf"down:.*\({k}\)" for k in ("0x78", "0x79", "0x7a")]
        logs = wait_for_log_line("vncev", downs, offset=offset)
        self.assertInOrder(logs, downs)

    def assertInOrder(self, logs: str, patterns: List[str]) -> None:
        position = 0
        for pattern in patterns:
            match = re.compile(pattern, re.MULTILINE).search(logs, position)
            self.assertIsNotNone(match, f"{pattern!r} not seen after offset {position} in vncev logs:\n{logs}")
            position = match.end()


class TestX11SideSink(TestCase):
    """Server processing: did x11vnc's X display see a real X event.

    Relies on the window-manager-less Xvfb display leaving focus on the
    root window xev listens on, which no window manager is there to steal.
    """

    def setUp(self) -> None:
        if not _docker_compose_available():
            self.fail("docker not available")
        if not port_open(HOST, X11VNC.port):
            self.fail(
                f"x11vnc not reachable on {HOST}:{X11VNC.port} -- start the servers first "
                "with `make servers-up`"
            )

    def test_keypress_seen_by_xev(self) -> None:
        offset = len(_compose_logs("x11vnc"))
        result = run_vncdo(X11VNC, "key", "x")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        logs = wait_for_log_line("x11vnc", [r"xev: KeyPress event"], offset=offset)
        self.assertRegex(
            logs,
            r"xev: KeyPress event",
            f"no KeyPress seen in x11vnc's xev log:\n{logs}",
        )

    def test_unicode_keysym_resolved_by_x(self) -> None:
        offset = len(_compose_logs("x11vnc"))
        result = run_vncdo(X11VNC, "type", "α")
        self.assertEqual(result.returncode, 0, f"vncdo failed: {result.stderr}")

        pattern = r"KeyPress event.*\n.*\n.*\(keysym 0x10003b1, U03B1\)"
        logs = wait_for_log_line("x11vnc", [pattern], offset=offset)
        self.assertRegex(logs, pattern, f"no KeyPress for U+03B1 in x11vnc's xev log:\n{logs}")
