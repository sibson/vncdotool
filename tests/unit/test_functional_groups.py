import os
import unittest
from typing import Iterable, List, Union
from unittest import mock

from tests.functional import NO_SERVER, SERVER_ENV, by_server, select_server, split_by_server
from tests.functional.utils import TIGERVNC, X11VNC


def _suite() -> unittest.TestSuite:
    class OnTigerVNC(unittest.TestCase):
        server = TIGERVNC

        def runTest(self) -> None:
            pass

    class OnTigerVNCAtAnotherPort(OnTigerVNC):
        server = TIGERVNC._replace(port=1)

    class OnX11VNC(OnTigerVNC):
        server = X11VNC

    class OnNoServer(unittest.TestCase):
        server = None

        def runTest(self) -> None:
            pass

    return unittest.TestSuite(
        [unittest.TestSuite([OnTigerVNC(), OnX11VNC()]), OnNoServer(), OnTigerVNCAtAnotherPort()]
    )


def _names(tests: Iterable[Union[unittest.TestCase, unittest.TestSuite]]) -> List[str]:
    return [type(test).__name__ for test in tests]


class TestByServer(unittest.TestCase):
    def test_every_test_lands_in_the_group_of_the_server_it_drives(self) -> None:
        self.assertEqual(
            {server: _names(tests) for server, tests in by_server(_suite()).items()},
            {
                "tigervnc": ["OnTigerVNC", "OnTigerVNCAtAnotherPort"],
                "x11vnc": ["OnX11VNC"],
                NO_SERVER: ["OnNoServer"],
            },
        )

    def test_rejects_a_class_that_does_not_say_which_server_it_drives(self) -> None:
        class Undeclared(unittest.TestCase):
            def runTest(self) -> None:
                pass

        with self.assertRaisesRegex(TypeError, "Undeclared.*set `server`"):
            by_server(unittest.TestSuite([Undeclared()]))

    def test_keeps_a_module_that_failed_to_import(self) -> None:
        broken = unittest.TestLoader().loadTestsFromName("tests.functional.nosuch")
        self.assertEqual(list(by_server(broken)), [NO_SERVER])


class TestSplitByServer(unittest.TestCase):
    def test_a_server_stays_in_one_group_and_no_test_is_lost(self) -> None:
        self.assertEqual(
            [_names(group) for group in split_by_server(_suite(), 2)],
            [["OnTigerVNC", "OnTigerVNCAtAnotherPort"], ["OnX11VNC", "OnNoServer"]],
        )


class TestSelectServer(unittest.TestCase):
    def test_runs_one_group_when_a_server_is_named(self) -> None:
        with mock.patch.dict(os.environ, {SERVER_ENV: "x11vnc"}):
            self.assertEqual(_names(select_server(_suite())), ["OnX11VNC"])

    def test_runs_everything_when_none_is_named(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop(SERVER_ENV, None)
            self.assertEqual(select_server(_suite()).countTestCases(), 4)

    def test_rejects_a_server_no_test_drives(self) -> None:
        with mock.patch.dict(os.environ, {SERVER_ENV: "nosuch"}):
            with self.assertRaisesRegex(ValueError, "nosuch.*tigervnc"):
                select_server(_suite())
