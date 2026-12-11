import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

from vncdotool import command
from vncdotool.client import apply_max_size
from vncdotool.cursor import CursorMode
from vncdotool.vdo import Recorder, is_checkpoint_name, vdo_line


class TestVdoLine(unittest.TestCase):

    def test_tokens_are_shell_quoted(self) -> None:
        self.assertEqual(vdo_line("type", "hello world"), "type 'hello world'\n")
        self.assertEqual(vdo_line("move", 1, 2), "move 1 2\n")
        self.assertEqual(vdo_line("keydown", "#"), "keydown '#'\n")


class RecorderTestCase(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, "session.vdo")
        self.recorder = Recorder(self.path)
        self.addCleanup(self.recorder.close)

    def script(self) -> str:
        with open(self.path) as fh:
            return fh.read()


class TestRecorder(RecorderTestCase):

    def test_an_action_is_followed_by_a_stable(self) -> None:
        self.recorder.acted("key", "enter")
        self.recorder.write("expect", "done.png")
        self.assertEqual(self.script(), "key enter\nstable 0.5\nexpect done.png\n")

    def test_an_action_records_the_settle_actually_waited(self) -> None:
        self.recorder.acted("key", "a", settle=2)
        self.assertEqual(self.script(), "key a\nstable 2\n")

    def test_a_second_recorder_appends(self) -> None:
        self.recorder.acted("key", "a")
        self.recorder.close()
        again = Recorder(self.path)
        again.acted("key", "b")
        again.close()
        self.assertEqual(self.script(), "key a\nstable 0.5\nkey b\nstable 0.5\n")

    def test_references_go_beside_the_script(self) -> None:
        self.assertEqual(self.recorder.reference_path("dialog"), os.path.join(self.dir, "dialog.png"))


class TestRecordedCommands(RecorderTestCase):
    """Runs the parsed command chain against a real client with its wire
    calls stubbed, so what is recorded is what the commands left behind."""

    def run_commands(self, commands: list[str], max_size=None) -> command.VNCDoCLIClient:
        factory = command.VNCDoCLIFactory()
        if max_size is not None:
            apply_max_size(factory, max_size)
        client = factory.protocol()
        client.factory = mock.Mock(cursor=CursorMode.OMIT, force_caps=False)
        client.transport = mock.Mock()
        client.pointerEvent = mock.Mock()  # type: ignore[method-assign]
        client.keyEvent = mock.Mock()  # type: ignore[method-assign]
        client.width, client.height = 200, 100
        client.screen = Image.new("RGB", (200, 100), "red")
        for waits in ("stableScreen", "stableRegion", "captureScreen"):
            patcher = mock.patch.object(command.VNCDoCLIClient, waits, autospec=True, side_effect=lambda client, *_: client)
            patcher.start()
            self.addCleanup(patcher.stop)
        command.build_command_list(factory, commands, recorder=self.recorder)
        failures: list = []
        factory.deferred.addErrback(failures.append)
        factory.deferred.callback(client)
        self.assertEqual(failures, [])
        return client

    def test_actions_get_a_stable_and_waits_do_not(self) -> None:
        self.run_commands(["key", "a", "type", "hi there", "stable", "1"])
        self.assertEqual(
            self.script(),
            "key a\nstable 0.5\ntype 'hi there'\nstable 0.5\nstable 1\n",
        )

    def test_clicks_record_the_position_they_happened_at(self) -> None:
        self.run_commands(["move", "10", "20", "click", "1", "dclick", "3", "30", "40"])
        self.assertEqual(
            self.script(),
            "move 10 20\nstable 0.5\nclick 1 10 20\nstable 0.5\ndclick 3 30 40\nstable 0.5\n",
        )

    def test_scaled_coordinates_are_recorded_native(self) -> None:
        self.run_commands(
            ["click", "1", "10", "20", "scroll", "down", "2", "rstable", "1", "5", "5", "10", "10"],
            max_size=(100, 100),
        )
        self.assertEqual(
            self.script(),
            "click 1 20 40\nstable 0.5\nscroll down 2 20 40\nstable 0.5\nrstable 1 10 10 20 20\n",
        )

    def test_captures_and_pointer_record_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("builtins.print"):
            self.run_commands(["capture", os.path.join(tmp, "s.png"), "pointer"])
        self.assertEqual(self.script(), "")

    def test_checkpoint_saves_the_screen_and_expects_it(self) -> None:
        self.run_commands(["checkpoint", "start"])
        reference = os.path.join(self.dir, "start.png")
        self.assertEqual(self.script(), f"expect {reference}\n")
        with Image.open(reference) as image:
            self.assertEqual(image.size, (200, 100))

    def test_a_region_checkpoint_saves_the_region_native(self) -> None:
        self.run_commands(["checkpoint", "corner", "5", "5", "10", "10"], max_size=(100, 100))
        reference = os.path.join(self.dir, "corner.png")
        self.assertEqual(self.script(), f"rexpect {reference} 10 10\n")
        with Image.open(reference) as image:
            self.assertEqual(image.size, (20, 20))


class TestCheckpointParsing(unittest.TestCase):

    def test_checkpoint_needs_record(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "--record"):
            command.build_command_list(mock.Mock(), ["checkpoint", "x"])

    def test_checkpoint_takes_a_name_not_a_path(self) -> None:
        for name in ("a/b", "a\\b", "C:b", "..", ".hidden", "", "a b"):
            with self.subTest(name=name), self.assertRaisesRegex(command.CommandParseError, "not a path"):
                command.build_command_list(mock.Mock(), ["checkpoint", name], recorder=mock.Mock())

    def test_checkpoint_names(self) -> None:
        for name in ("start", "step-2.done", "_x"):
            with self.subTest(name=name):
                self.assertTrue(is_checkpoint_name(name))

    def test_checkpoint_takes_a_whole_region(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "X Y W H"):
            command.build_command_list(mock.Mock(), ["checkpoint", "a", "1", "2"], recorder=mock.Mock())
