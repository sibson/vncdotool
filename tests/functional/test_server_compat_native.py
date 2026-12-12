"""Functional tests against the VNC server native to the machine running them.

Unlike the Docker servers in test_server_compat_docker.py, these run raw on
the host rather than in a container: UltraVNC installed as a Windows
service, Apple Screen Sharing / Remote Management on macOS, or a raw QEMU
started directly on Linux. The setup scripts live next to each server's
notes in tests/servers/ultravnc, tests/servers/screen-sharing, and
tests/servers/qemu-kvm, and are what CI runs before this module.

On a platform with no native server described there is simply nothing to
register. On a platform that has one but hasn't set it up, these skip off
CI and fail on it -- see utils.absent_server_skips().
"""

import ctypes
import sys
import time
import unittest
from typing import Tuple

from .utils import (
    SCREEN_SHARING,
    absent_server_skips,
    os_servers,
    register_server_tests,
    run_vncdo,
    server_is_up,
)

# Every scenario shells out to the vncdo CLI (see utils.run_vncdo), so
# no reactor ever starts in this process and no api.shutdown() is needed.
register_server_tests(os_servers(), globals())


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _core_graphics() -> ctypes.CDLL:
    cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _Point
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGWarpMouseCursorPosition.argtypes = [_Point]
    cg.CFRelease.argtypes = [ctypes.c_void_p]
    return cg


@unittest.skipUnless(sys.platform == "darwin", "Screen Sharing runs on macOS only")
class TestScreenSharingInput(unittest.TestCase):
    server = SCREEN_SHARING

    def setUp(self) -> None:
        if not server_is_up(self.server):
            unreachable = f"{self.server.name} not reachable -- {self.server.how_to_start}"
            if absent_server_skips(self.server):
                self.skipTest(unreachable)
            self.fail(unreachable)
        self.cg = _core_graphics()

    def cursor(self) -> Tuple[int, int]:
        event = self.cg.CGEventCreate(None)
        point = self.cg.CGEventGetLocation(event)
        self.cg.CFRelease(event)
        return round(point.x), round(point.y)

    def test_a_move_sent_half_a_second_in_lands(self) -> None:
        """Offering ZRLE made Screen Sharing drop this move (#593)."""
        for attempt in range(3):
            self.cg.CGWarpMouseCursorPosition(_Point(50, 50))
            result = run_vncdo(self.server, "move", "200", "200", "pause", "0.5", "move", "700", "500", "pause", "0.3")
            self.assertEqual(result.returncode, 0, result.stderr)
            deadline = time.monotonic() + 2
            while self.cursor() != (700, 500) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertEqual((700, 500), self.cursor(), f"attempt {attempt + 1}")
