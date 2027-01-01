import contextlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.functional.utils import TIGERVNC, assert_fleet_current
from tests.servers import fleet


def make_worktrees(test: unittest.TestCase, *names: str) -> list:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    trees = [Path(tmp.name).resolve() / name for name in names]
    for tree in trees:
        (tree / "tests" / "servers").mkdir(parents=True)
    main, *linked = trees
    (main / ".git").mkdir()
    for tree in linked:
        (tree / ".git").write_text("gitdir: elsewhere\n")
    listing = "\n\n".join(f"worktree {tree}\nHEAD 0000\nbranch refs/heads/x" for tree in trees)
    environ = {name: value for name, value in os.environ.items() if name != "FLEET_PORTS"}
    for patcher in (
        mock.patch.object(fleet, "output", return_value=listing + "\n"),
        mock.patch.dict(os.environ, environ, clear=True),
    ):
        patcher.start()
        test.addCleanup(patcher.stop)
    return trees


class TestClaim(unittest.TestCase):
    def test_main_checkout_keeps_the_defaults(self) -> None:
        main, _ = make_worktrees(self, "main", "linked")
        fleet.claim(main)
        assert not (main / fleet.ENV).exists()

    def test_worktree_avoids_a_block_another_claimed(self) -> None:
        _, first, second = make_worktrees(self, "main", "first", "second")
        with mock.patch.object(fleet, "WORKTREE_BLOCKS", range(200, 202)):
            fleet.claim(first)
            fleet.claim(second)
        blocks = {fleet.read_block(tree / fleet.ENV) for tree in (first, second)}
        assert blocks == {"200", "201"}

    def test_a_block_in_the_environment_is_not_saved(self) -> None:
        _, linked = make_worktrees(self, "main", "linked")
        with mock.patch.dict(os.environ, FLEET_PORTS=""):
            fleet.claim(linked)
        assert not (linked / fleet.ENV).exists()

    def test_only_a_worktree_without_a_block_is_unclaimed(self) -> None:
        main, linked = make_worktrees(self, "main", "linked")
        before = fleet.unclaimed(main), fleet.unclaimed(linked)
        fleet.claim(linked)
        assert (*before, fleet.unclaimed(linked)) == (False, True, False)

    def test_worktree_keeps_its_block(self) -> None:
        _, linked = make_worktrees(self, "main", "linked")
        (linked / fleet.ENV).write_text("FLEET_PORTS=250\n")
        fleet.claim(linked)
        assert fleet.read_block(linked / fleet.ENV) == "250"


class TestUnclaimedWorktree(unittest.TestCase):
    def test_its_tests_are_refused(self) -> None:
        with mock.patch.object(fleet, "unclaimed", return_value=True):
            with self.assertRaisesRegex(AssertionError, "no servers of its own"):
                assert_fleet_current(TIGERVNC)


class TestCheck(unittest.TestCase):
    def setUp(self) -> None:
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.port = listener.getsockname()[1]

    def check(self, container: str) -> tuple:
        config = '{"services": {"qemu": {"ports": [{"published": "%d"}]}}}' % self.port
        stdout = io.StringIO()
        with mock.patch.object(fleet, "output", side_effect=[config, container]):
            with contextlib.redirect_stdout(stdout):
                return fleet.main(["fleet.py", "check"]), stdout.getvalue()

    def test_names_a_taken_port_and_its_holder(self) -> None:
        code, message = self.check("other-qemu-1 /src/other/tests/servers\n")
        assert code == 1
        assert f"port {self.port} (qemu) is taken by container other-qemu-1" in message
        assert "/src/other/tests/servers" in message

    def test_names_a_port_taken_outside_docker(self) -> None:
        code, message = self.check("")
        assert code == 1
        assert f"port {self.port} (qemu) is taken by a process outside Docker" in message

    def test_accepts_its_own_running_fleet(self) -> None:
        assert self.check(f"{fleet.PROJECT}-qemu-1 /here\n") == (0, "")


class TestBlock(unittest.TestCase):
    def ports(self, **env: str) -> str:
        code = "from tests.servers import fleet; print(fleet.PROJECT, fleet.fleet_port(31))"
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=fleet.REPO, env={**os.environ, **env}, capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip

    def test_no_block_is_the_default_fleet(self) -> None:
        assert self.ports(FLEET_PORTS="") == "vncdo-test-servers 5931"

    def test_a_block_moves_the_project_and_ports(self) -> None:
        assert self.ports(FLEET_PORTS="201") == "vncdo-test-servers-201 20131"
