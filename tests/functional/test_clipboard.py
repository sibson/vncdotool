import asyncio
import json
import subprocess
from typing import Any

from mcp import Client, StdioServerParameters

from .test_mcp import VNCDO_MCP
from .utils import (
    FLEET_PROJECT,
    SUBPROCESS_TIMEOUT_HEADROOM,
    TIGERVNC,
    FleetTestCase,
    vncdo_argv,
)

X_SETUP = """
import signal
from Xlib import X, Xatom, display
from Xlib.protocol.event import SelectionNotify

signal.alarm(10)
d = display.Display(":0")
window = d.screen().root.create_window(0, 0, 1, 1, 0, X.CopyFromParent)
CLIPBOARD, TARGETS = d.intern_atom("CLIPBOARD"), d.intern_atom("TARGETS")
"""

X_COPY = (
    X_SETUP
    + """
window.set_selection_owner(CLIPBOARD, X.CurrentTime)
while (e := d.next_event()).type != X.SelectionClear:
    if e.type != X.SelectionRequest:
        continue
    if e.target == TARGETS:
        e.requestor.change_property(e.property, Xatom.ATOM, 32, [TARGETS, Xatom.STRING])
    else:
        e.requestor.change_property(e.property, Xatom.STRING, 8, "caf\\xe9".encode("latin-1"))
    e.requestor.send_event(
        SelectionNotify(
            time=e.time,
            requestor=e.requestor,
            selection=e.selection,
            target=e.target,
            property=e.property,
        )
    )
    d.flush()
"""
)

X_READ = (
    X_SETUP
    + """
window.convert_selection(CLIPBOARD, Xatom.STRING, CLIPBOARD, X.CurrentTime)
while (e := d.next_event()).type != X.SelectionNotify:
    pass
print(ascii(window.get_full_property(CLIPBOARD, X.AnyPropertyType).value))
"""
)


class TestClipboard(FleetTestCase):
    server = TIGERVNC

    def start(self, argv) -> subprocess.Popen:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def start_vncdo(self, *args: str) -> subprocess.Popen:
        vncdo = self.start(vncdo_argv(self.server, *args, options=("-t", "10")))
        assert vncdo.stdout is not None
        self.assertRegex(vncdo.stdout.readline(), r"^\d+ \d+$")
        return vncdo

    def start_in_server(self, script: str) -> subprocess.Popen:
        container = f"{FLEET_PROJECT}-{self.server.name}-1"
        return self.start(["docker", "exec", container, "python3", "-c", script])

    def test_clipboard_prints_what_an_application_on_the_server_copies(self) -> None:
        vncdo = self.start_vncdo("pointer", "clipboard")
        self.start_in_server(X_COPY)
        out, err = vncdo.communicate(timeout=10 + SUBPROCESS_TIMEOUT_HEADROOM)
        self.assertEqual((vncdo.returncode, out), (0, "café\n"), err)

    def test_an_application_on_the_server_reads_what_paste_sends(self) -> None:
        self.start_vncdo("paste", "naïve", "pause", "0.5", "pointer", "pause", "20")
        out, err = self.start_in_server(X_READ).communicate(timeout=20)
        self.assertEqual(out, "b'na\\xefve'\n", err)

    def test_mcp_tools_send_and_return_clipboard_text(self) -> None:
        argv = vncdo_argv(self.server)[1:]

        async def paste_then_copy() -> tuple[tuple[str, str], Any]:
            async with Client(StdioServerParameters(command=VNCDO_MCP, args=argv)) as client:
                await client.call_tool("paste", {"text": "naïve"})
                reader = self.start_in_server(X_READ)
                read = await asyncio.to_thread(reader.communicate, timeout=20)
                self.start_in_server(X_COPY)
                return read, await client.call_tool("clipboard", {})

        (out, err), copied = asyncio.run(
            asyncio.wait_for(paste_then_copy(), 20 + SUBPROCESS_TIMEOUT_HEADROOM)
        )
        self.assertEqual(out, "b'na\\xefve'\n", err)
        self.assertEqual(json.loads(copied.content[0].text), {"text": "café", "vdo": "clipboard"})
