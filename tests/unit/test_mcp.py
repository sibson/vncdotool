import asyncio
import contextlib
import dataclasses
import errno
import io
import itertools
import json
import logging
import os
import shlex
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest import mock

from mcp import Client
from PIL import Image
from twisted.internet.defer import Deferred, succeed
from twisted.internet.error import ConnectionRefusedError
from twisted.internet.task import Clock
from twisted.python.failure import Failure

from tests.unit.utils import WatchedVideo, watch_videos
from vncdotool.api import ProxyTimeoutError
from vncdotool.client import (
    AuthenticationError,
    ConnectionLostError,
    KasmVNCDialect,
    RegionError,
    VNCDoToolClient,
    VNCDoToolFactory,
)
from vncdotool.command import CommandParseError, ExitStatus
from vncdotool.keys import KEYMAP
from vncdotool.mcp import (
    ACTION_GAP,
    DESCRIPTIONS,
    PROXY_MARGIN,
    Config,
    Session,
    SessionClient,
    build_server,
    describe_call,
    drop,
    error_kind,
    main,
    parse_args,
)
from vncdotool.secret import Secrets


def proxy_timeout() -> ProxyTimeoutError:
    return ProxyTimeoutError("keyPress: no response within 65s; the call was cancelled")


class RecordingClient(SessionClient):
    def __init__(self, calls: list[tuple[Any, ...]]) -> None:
        super().__init__()
        self.calls = calls
        self.factory = VNCDoToolFactory()
        self.width, self.height = 256, 192
        self.downscale = (128, 96)

    def pointerEvent(self, x: int, y: int, buttonmask: int = 0) -> None:
        self.calls.append(("pointer", x, y, buttonmask))

    def keyEvent(self, key: int, down: bool = True) -> None:
        self.calls.append(("key", key, down))

    def clientCutText(self, message: str) -> None:
        self.calls.append(("cut", message))

    def pause(self, duration: float) -> Deferred:
        return succeed(self)


def press(key: str) -> list[tuple[Any, ...]]:
    keysym = KEYMAP.get(key) or ord(key)
    return [("key", keysym, True), ("key", keysym, False)]


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.protocol: Any = RecordingClient(self.calls)
        self.scale_factor = self.protocol.scale_factor
        self.factory = SimpleNamespace(disconnected=Deferred())
        self.timeout: float | None = 60.0
        self.timeouts_seen: list[float | None] = []
        self.copied: str | None = None

    @property
    def pointer(self) -> tuple[int, int]:
        return self.protocol.pointer

    @property
    def typed(self) -> list[int]:
        return [call[1] for call in self.calls if call[0] == "key" and call[2]]

    def runCommands(self, commands: Deferred) -> Any:
        outcome: list[Any] = []
        self.protocol.runCommands(commands).addBoth(outcome.append)
        if isinstance(outcome[0], Failure):
            outcome[0].raiseException()
        return outcome[0]

    never_settles = False

    def stableScreen(self, seconds: float) -> None:
        self.timeouts_seen.append(self.timeout)
        self.calls.append(("stableScreen", seconds))
        if self.never_settles:
            raise TimeoutError("never settled")

    def stableRegion(self, seconds: float, x: int, y: int, w: int, h: int) -> None:
        self.calls.append(("stableRegion", seconds, x, y, w, h))

    def captureScreen(self, fp: Any) -> None:
        self._capture(fp, self.protocol.width // 2, self.protocol.height // 2)

    def captureRegion(self, fp: Any, x: int, y: int, w: int, h: int) -> None:
        self._capture(fp, w, h)

    def readClipboard(self, timeout: float) -> str:
        if self.copied is None:
            raise TimeoutError(f"clipboard: the server copied no text within {timeout:g}s")
        return self.copied

    def _capture(self, fp: Any, w: int, h: int) -> None:
        Image.new("RGB", (w, h)).save(fp)
        self.captured_size = (w, h)

    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: self.calls.append((name, *args, *kwargs.values()))


def session_for(*connections: FakeClient | Exception, **config: Any) -> Session:
    session = Session(Config(**config))
    too_many = itertools.repeat(AssertionError("connected more often than the test allows"))
    session.connect = mock.Mock(side_effect=itertools.chain(connections, too_many))
    return session


class TestSession(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeClient()
        self.session = session_for(self.fake)

    def test_a_click_settles_and_returns_a_scaled_screenshot(self) -> None:
        png, summary = self.session.act(lambda: self.session.click(10, 20, 1, 1), 0.5, True)
        self.assertEqual(
            self.fake.calls[1:],
            [
                ("pointer", 21, 41, 0),
                ("pointer", 21, 41, 1),
                ("pointer", 21, 41, 0),
                ("stableScreen", 0.5),
            ],
        )
        self.assertIsNotNone(png)
        self.assertEqual(
            summary,
            {
                "width": 128,
                "height": 96,
                "scale_factor": 2,
                "stable": True,
                "vdo": "click 1 10 20 stable 0.5",
            },
        )

    def test_a_triple_click_presses_three_times(self) -> None:
        self.session.click(1, 1, 1, 3)
        self.assertEqual(self.fake.calls.count(("pointer", 3, 3, 1)), 3)

    def test_stable_zero_does_not_wait(self) -> None:
        _, summary = self.session.act(lambda: self.session.key("ctrl-c", 1), 0, True)
        self.assertNotIn("stable", summary)
        self.assertNotIn("stableScreen", [call[0] for call in self.fake.calls])

    def test_stable_without_a_screenshot_waits_and_returns_no_image(self) -> None:
        self.assertEqual(
            self.session.act(lambda: self.session.click(1, 1, 1, 1), 2.0),
            (None, {"stable": True, "vdo": "click 1 1 1 stable 2"}),
        )
        self.assertIn(("stableScreen", 2.0), self.fake.calls)

    def test_an_action_nobody_waits_for_leaves_a_gap_before_the_next(self) -> None:
        self.session.act(lambda: self.session.key("a", 1))
        self.session.move(1, 1)
        self.session.act(lambda: self.session.key("b", 1))
        self.assertEqual(self.fake.calls[1:], [
            *press("a"), ("pause", ACTION_GAP),
            ("pointer", 3, 3, 0), ("pause", ACTION_GAP),
            *press("b"), ("pause", ACTION_GAP),
        ])  # fmt: skip

    def test_an_unknown_key_sends_nothing(self) -> None:
        with self.assertRaisesRegex(CommandParseError, r'^unknown key "Foo": '):
            self.session.key("ctrl-Foo", 1)
        self.assertEqual(self.fake.calls, [])

    def test_a_stable_wait_extends_the_timeout_only_while_it_runs(self) -> None:
        self.session.act(lambda: self.session.key("a", 1), 2.0, True)
        self.assertEqual(self.fake.timeouts_seen, [62.0 + PROXY_MARGIN])
        self.assertEqual(self.fake.timeout, 60.0 + PROXY_MARGIN)

    def test_a_stable_wait_that_times_out_keeps_the_action_and_says_so(self) -> None:
        self.fake.never_settles = True
        _, summary = self.session.act(lambda: self.session.click(1, 1, 1, 1), 0.5, True)
        self.assertIs(summary["stable"], False)
        self.assertIn(("pointer", 3, 3, 1), self.fake.calls)

    def test_a_drag_presses_drags_and_releases(self) -> None:
        self.session.drag(1, 2, 11, 12, 1)
        moved, pressed, *dragged, released = self.fake.calls[1:]
        self.assertEqual((moved, pressed), (("pointer", 3, 5, 0), ("pointer", 3, 5, 1)))
        self.assertEqual({buttons for _, _, _, buttons in dragged}, {1})
        self.assertEqual(dragged[-1], ("pointer", 23, 25, 1))
        self.assertEqual(released, ("pointer", 23, 25, 0))

    def test_a_key_count_presses_that_many_times(self) -> None:
        self.session.key("right", 3)
        self.assertEqual(self.fake.calls[1:], press("right") * 3)

    def test_typed_text_presses_named_keys_for_newline_and_minus(self) -> None:
        self.session.type_("a-\n")
        self.assertEqual(self.fake.typed, [ord("a"), ord("-"), KEYMAP["enter"]])

    def test_a_secret_is_typed_by_name(self) -> None:
        session = session_for(self.fake, secrets=Secrets(values={"LOGIN": "hunter2"}))
        session.type_secret("LOGIN")
        self.assertEqual(self.fake.typed, [ord(char) for char in "hunter2"])

    def test_an_undeclared_secret_connects_to_nothing(self) -> None:
        session = session_for(secrets=Secrets(values={"DB": "x"}))
        with self.assertRaisesRegex(CommandParseError, "no secret 'LOGIN' was declared"):
            session.type_secret("LOGIN")
        session.connect.assert_not_called()

    def test_a_region_shot_is_scaled_back(self) -> None:
        _, summary = self.session.shot([0, 0, 10, 8])
        self.assertEqual((summary["width"], summary["height"]), (10, 8))

    def test_stable_passes_the_scaled_region_through(self) -> None:
        self.session.stable(1.0, [1, 1, 4, 4])
        self.assertIn(("stableRegion", 1.0, 1, 1, 4, 4), self.fake.calls)

    def test_a_wait_gives_up_before_the_proxy_does(self) -> None:
        self.assertEqual(self.session.factory_class().server_timeout, 60.0)
        self.assertEqual(self.session.proxy_timeout(0), 60.0 + PROXY_MARGIN)


BAD_ARGUMENTS: dict[str, Callable[[Session], Any]] = {
    "scroll_sideways": lambda session: session.scroll(1, 1, "sideways", 1),
    "scroll_no_notches": lambda session: session.scroll(1, 1, "up", 0),
    "click_four_times": lambda session: session.click(1, 1, 1, 4),
    "click_button_zero": lambda session: session.click(1, 1, 0, 1),
    "click_wheel_button": lambda session: session.click(1, 1, 4, 1),
    "drag_button_zero": lambda session: session.drag(1, 1, 2, 2, 0),
    "paste_outside_latin_1": lambda session: session.paste("5€"),
    "stable_negative": lambda session: session.stable(-1, None),
    "stable_nan": lambda session: session.stable(float("nan"), None),
    "action_stable_negative": lambda session: session.act(lambda: session.key("a", 1), -1),
    "action_stable_nan": lambda session: session.act(lambda: session.key("a", 1), float("nan")),
    "key_no_presses": lambda session: session.key("a", 0),
    "shot_three_numbers": lambda session: session.shot([1, 2, 3]),
    "stable_three_numbers": lambda session: session.stable(1.0, [1, 2, 3]),
    "move_negative": lambda session: session.move(-1, 5),
    "click_past_the_right_edge": lambda session: session.click(128, 5, 1, 1),
    "drag_ending_below_the_screen": lambda session: session.drag(1, 1, 5, 96, 1),
    "scroll_negative": lambda session: session.scroll(5, -3, "up", 1),
}


class RefusesBadArguments:
    attempt: Callable[[Session], Any]

    def test_raises_a_usage_error_and_sends_nothing(self) -> None:
        fake = FakeClient()
        with self.assertRaises(CommandParseError):
            self.attempt(session_for(fake))
        self.assertEqual([call for call in fake.calls if call[0] != "pause"], [])


ERROR_KINDS: dict[str, tuple[BaseException, ExitStatus]] = {
    "usage": (CommandParseError("x"), ExitStatus.USAGE),
    "off_screen_region": (RegionError("x"), ExitStatus.USAGE),
    "timeout": (TimeoutError(), ExitStatus.TIMEOUT),
    "connection_lost": (ConnectionLostError("x"), ExitStatus.CONNECTION_LOST),
    "authentication": (AuthenticationError("x"), ExitStatus.AUTHENTICATION_FAILED),
    "connection_refused": (ConnectionRefusedError(), ExitStatus.CONNECTION_FAILED),
    "anything_else": (KeyError("x"), ExitStatus.COMMAND_FAILED),
}


class NamesItsErrorKind:
    error: BaseException
    kind: ExitStatus

    def test_maps_to_its_exit_status(self) -> None:
        self.assertEqual(error_kind(self.error), self.kind)


REFUSED_ARGV: dict[str, list[str]] = {
    "negative_timeout": ["--timeout", "-1"],
    "downscale_without_a_size": ["--downscale", "2"],
    "unknown_dialect": ["--dialect", "rdp"],
    "unknown_secret_source": ["--secret", "LOGIN=vault:x"],
    "secret_without_a_source": ["--secret", "LOGIN"],
}


class RefusesBadOptions:
    argv: list[str]

    def test_exits_with_a_usage_error(self) -> None:
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as raised:
            parse_args(self.argv)
        self.assertEqual(raised.exception.code, 2)


REFUSED_SAVES: dict[str, str] = {
    "absolute": "/tmp/ref.png",
    "parent": "../ref.png",
    "nested_parent": "flow/../../ref.png",
    "the_directory_itself": ".",
    "jpeg": "ref.jpg",
    "no_extension": "ref",
}


class RefusesToSave:
    name: str

    def test_raises_a_usage_error_and_captures_nothing(self) -> None:
        fake = FakeClient()
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(CommandParseError):
                session_for(fake, workdir=root).shot(None, self.name)
            self.assertEqual(list(Path(root).iterdir()), [])
        self.assertEqual(fake.calls, [])


class TestSave(unittest.TestCase):
    def test_a_saved_screenshot_is_the_png_returned(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            png, summary = session_for(FakeClient(), workdir=root).shot(None, "flow/dialog.png")
            path = Path(root).resolve() / "flow" / "dialog.png"
            self.assertEqual(summary["saved"], str(path))
            self.assertEqual(path.read_bytes(), png)

    def test_saving_needs_a_workdir(self) -> None:
        fake = FakeClient()
        with self.assertRaisesRegex(CommandParseError, "--workdir"):
            session_for(fake).shot(None, "ref.png")
        self.assertEqual(fake.calls, [])

    def test_the_workdir_comes_from_the_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(parse_args(["--workdir", root]).workdir, root)
            self.assertEqual(parse_args(["-C", root]).workdir, root)
        self.assertIsNone(parse_args([]).workdir)

    def test_a_missing_workdir_is_refused_at_launch(self) -> None:
        with (
            tempfile.TemporaryDirectory() as root,
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            parse_args(["-C", str(Path(root) / "absent")])
        self.assertEqual(raised.exception.code, 2)


class TestVideo(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for patch in (
            mock.patch(
                "vncdotool.mcp.blockingCallFromThread", lambda reactor, fn, *args: fn(*args)
            ),
            mock.patch("vncdotool.recorder.reactor", Clock()),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.videos = watch_videos(self)
        self.fakes = [self.fake(), self.fake()]
        self.session = session_for(*self.fakes, workdir=str(self.root))
        self.addCleanup(self.session.close)

    def fake(self) -> FakeClient:
        fake = FakeClient()
        fake.protocol.transport = mock.Mock()
        fake.protocol.screen = Image.new("RGB", (256, 192), "blue")
        fake.startVideo = lambda recorder: fake.protocol._record(None, recorder)
        return fake

    def recorded(self, name: str) -> WatchedVideo:
        return self.videos[self.root / name]

    def answers(self, *calls: tuple[str, dict[str, Any]]) -> list[Any]:
        return [
            json.loads(answer.content[0].text) for answer in call_tools(self.session, *calls)[1:]
        ]

    def test_the_tool_is_offered_only_with_a_workdir(self) -> None:
        (with_workdir,) = call_tools(self.session)
        (without,) = call_tools(session_for(FakeClient()))
        self.assertIn("video", [tool.name for tool in with_workdir.tools])
        self.assertNotIn("video", [tool.name for tool in without.tools])

    def test_it_records_from_the_call_that_starts_it_to_the_one_that_stops_it(self) -> None:
        started, stopped = self.answers(("video", {"save": "flow/run.webm"}), ("video", {}))
        path = str(self.root / "flow" / "run.webm")
        self.assertEqual(started, {"saved": path})
        self.assertEqual(stopped["saved"], path)
        self.assertGreaterEqual(stopped["seconds"], 0)
        video = self.recorded("flow/run.webm")
        self.assertTrue(video.closed)
        self.assertEqual(video.frames[0].size, (128, 96))

    def test_a_connection_lost_before_it_starts_leaves_nothing_recording(self) -> None:
        self.session.video("first.webm")
        self.fakes[0].startVideo = mock.Mock(side_effect=ConnectionLostError("lost"))
        with self.assertRaises(ConnectionLostError):
            self.session.video("second.webm")
        self.assertIsNone(self.session.recorder)
        self.assertTrue(self.recorded("first.webm").closed)

    def test_a_change_just_before_it_stops_is_kept(self) -> None:
        self.session.video("run.webm")
        client = self.fakes[0].protocol
        client.screen = Image.new("RGB", (256, 192), "white")
        client.commitUpdate([(0, 0, 256, 192)])
        self.session.video(None)
        self.assertEqual(self.recorded("run.webm").frames[-1].getpixel((0, 0)), (255, 255, 255))

    def test_a_reconnect_does_not_go_on_with_a_video_that_failed(self) -> None:
        self.session.video("run.webm")
        assert self.session.recorder is not None
        with self.assertLogs("vncdotool.recorder", "WARNING"):
            self.session.recorder.failed(OSError(28, "No space left on device"))
        self.fakes[0].factory.disconnected.callback(None)
        self.fakes[1].startVideo = mock.Mock()
        with mock.patch("vncdotool.mcp.drop"):
            self.session.client()
        self.fakes[1].startVideo.assert_not_called()

    def test_starting_again_closes_the_first(self) -> None:
        self.session.video("first.webm")
        self.session.video("second.webm")
        self.assertTrue(self.recorded("first.webm").closed)
        self.assertFalse(self.recorded("second.webm").closed)

    def test_a_reconnect_hands_the_recorder_to_the_new_connection(self) -> None:
        self.session.video("run.webm")
        self.fakes[0].factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"):
            self.session.client()
        self.assertIs(self.fakes[1].protocol.recorder, self.session.recorder)
        self.assertFalse(self.recorded("run.webm").closed)

    def test_a_reconnect_that_cannot_record_is_dropped_and_tried_again(self) -> None:
        self.session.video("run.webm")
        self.fakes[0].factory.disconnected.callback(None)
        self.fakes[1].startVideo = mock.Mock(side_effect=TimeoutError("video: no screen update"))
        with mock.patch("vncdotool.mcp.drop") as drop:
            with self.assertRaises(TimeoutError):
                self.session.client()
        drop.assert_called_with(self.fakes[1])
        self.assertIsNone(self.session.proxy)
        self.assertIsNotNone(self.session.recorder)

    def test_the_end_of_the_session_closes_it(self) -> None:
        self.session.video("run.webm")
        self.session.close()
        self.assertTrue(self.recorded("run.webm").closed)

    def test_the_server_closes_its_session_once_the_reactor_has_stopped(self) -> None:
        order = mock.Mock()
        with (
            mock.patch("vncdotool.mcp.build_server"),
            mock.patch("vncdotool.mcp.api.shutdown", order.shutdown),
            mock.patch.object(Session, "close", order.close),
        ):
            main([])
        self.assertEqual(order.mock_calls, [mock.call.shutdown(), mock.call.close()])

    def test_stopping_with_nothing_recording_is_a_usage_error(self) -> None:
        (answer,) = self.answers(("video", {}))
        self.assertEqual(answer["kind"], "USAGE")
        self.session.connect.assert_not_called()

    def test_a_name_outside_the_workdir_or_not_webm_is_a_usage_error(self) -> None:
        for name in ("../run.webm", "run.mp4", "run"):
            with self.subTest(name=name), self.assertRaises(CommandParseError):
                self.session.video(name)
        self.session.connect.assert_not_called()

    def test_a_file_that_cannot_be_written_fails_the_call_that_starts_it(self) -> None:
        (self.root / "run.webm").mkdir()
        with self.assertLogs("vncdotool.recorder", "WARNING"), self.assertRaises(OSError):
            self.session.video("run.webm")
        with self.assertRaises(CommandParseError):
            self.session.video(None)

    def test_a_write_that_failed_midway_fails_the_call_that_stops_it(self) -> None:
        self.session.video("run.webm")
        recorder = self.session.recorder
        assert recorder is not None
        with self.assertLogs("vncdotool.recorder", "WARNING"):
            recorder.failed(OSError(28, "No space left on device"))
        with self.assertRaisesRegex(OSError, "No space"):
            self.session.video(None)
        self.assertIsNone(self.session.recorder)

    def test_a_write_that_failed_midway_fails_the_call_that_starts_another(self) -> None:
        self.session.video("first.webm")
        assert self.session.recorder is not None
        with self.assertLogs("vncdotool.recorder", "WARNING"):
            self.session.recorder.failed(OSError(28, "No space left on device"))
        with self.assertRaisesRegex(OSError, "No space"):
            self.session.video("second.webm")
        self.assertIsNone(self.session.recorder)


VDO_LINES: dict[str, tuple[str, dict[str, Any], str]] = {
    "click": ("click", {"x": 64, "y": 40}, "click 1 64 40"),
    "click_with_a_screenshot": ("click", {"x": 64, "y": 40, "screenshot": True}, "click 1 64 40 stable 0.5"),
    "double_click": ("click", {"x": 5, "y": 6, "button": 3, "count": 2}, "dclick 3 5 6"),
    "triple_click": ("click", {"x": 5, "y": 6, "count": 3, "screenshot": True, "stable": 0},
                     "dclick 1 5 6 click 1"),
    "move": ("move", {"x": 7, "y": 8}, "move 7 8"),
    "scroll": ("scroll", {"x": 1, "y": 2, "direction": "down"}, "scroll down 3 1 2"),
    "key": ("key", {"combo": "ctrl-c", "stable": 1.5}, "key ctrl-c stable 1.5"),
    "type": ("type", {"text": "it's #1\r\n"}, "type 'it'\"'\"'s #1\n'"),
    "type_secret": ("type_secret", {"name": "LOGIN"}, "typesecret LOGIN"),
    "paste": ("paste", {"text": "Grace Hopper"}, "paste 'Grace Hopper'"),
    "stable": ("stable", {"seconds": 2.0}, "stable 2"),
    "stable_region": ("stable", {"seconds": 1.0, "region": [1, 2, 3, 4]}, "rstable 1 1 2 3 4"),
    "resize": ("resize", {"width": 800, "height": 600}, "resize 800 600"),
}  # fmt: skip


class ReturnsItsVdoLine:
    tool: str
    arguments: dict[str, Any]
    line: str

    def test_the_summary_carries_the_script_line(self) -> None:
        _, called = call_tools(
            session_for(FakeClient(), secrets=Secrets(values={"LOGIN": "x"})),
            (self.tool, self.arguments),
        )
        self.assertFalse(called.is_error, called.content)
        self.assertEqual(json.loads(called.content[-1].text)["vdo"], self.line)


ACTING_TOOLS: dict[str, dict[str, Any]] = {
    "click": {"x": 1, "y": 2},
    "drag": {"x1": 1, "y1": 2, "x2": 3, "y2": 4},
    "scroll": {"x": 1, "y": 2, "direction": "up"},
    "type": {"text": "a"},
    "type_secret": {"name": "LOGIN"},
    "key": {"combo": "a"},
}


class TakesStableAndScreenshot:
    tool: str
    arguments: dict[str, Any]

    def test_it_waits_as_long_as_asked_then_returns_a_screenshot(self) -> None:
        fake = FakeClient()
        _, called = call_tools(
            session_for(fake, secrets=Secrets(values={"LOGIN": "x"})),
            (self.tool, {**self.arguments, "screenshot": True, "stable": 2}),
        )
        self.assertFalse(called.is_error, called.content)
        self.assertIn(("stableScreen", 2), fake.calls)
        self.assertEqual([content.type for content in called.content], ["image", "text"])
        summary = json.loads(called.content[-1].text)
        self.assertIs(summary["stable"], True)
        self.assertTrue(summary["vdo"].endswith(" stable 2"), summary["vdo"])


class TestErrors(unittest.TestCase):
    def test_typed_text_stays_out_of_the_described_call(self) -> None:
        self.assertEqual(describe_call("type", {"text": "hunter2"}), "type(text='<7 characters>')")
        self.assertEqual(
            describe_call("paste", {"text": "hunter2"}), "paste(text='<7 characters>')"
        )
        self.assertEqual(describe_call("key", {"combo": "a"}), "key(combo='a')")


class TestParseArgs(unittest.TestCase):
    def test_defaults(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_PASSWORD": "pw"}, clear=True):
            config = parse_args([])
        self.assertEqual(
            (config.server, config.password, config.downscale), ("127.0.0.1", "pw", (1920, 1080))
        )

    def test_a_bad_server_address_is_a_usage_error(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            parse_args(["-s", "ws://al:hunter2@h:abc"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("ws://<redacted>@h:abc is not a server address", stderr.getvalue())

    def test_downscale_takes_a_size_or_off(self) -> None:
        self.assertEqual(parse_args(["--downscale", "800x600"]).downscale, (800, 600))
        self.assertIsNone(parse_args(["--downscale", "off"]).downscale)

    def test_a_dialect_is_spoken_by_the_session_client(self) -> None:
        config = parse_args(["--dialect", "kasmvnc"])
        protocol = Session(config).factory_class().protocol
        self.assertTrue(issubclass(protocol, KasmVNCDialect))
        self.assertIs(
            Session(Config()).factory_class().protocol.pointerEvent, VNCDoToolClient.pointerEvent
        )

    def test_downscale_reaches_the_factory(self) -> None:
        self.assertEqual(
            Session(parse_args(["--downscale", "800x600"])).factory_class().downscale, (800, 600)
        )

    def test_force_caps_reaches_the_factory(self) -> None:
        config = parse_args(["--force-caps"])
        self.assertTrue(Session(config).factory_class().force_caps)
        self.assertFalse(Session(Config()).factory_class().force_caps)

    def test_secrets_are_declared_by_flag_and_by_environment(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_SECRET_CI_LOGIN": "hunter2"}, clear=True):
            secrets = parse_args(["--secret", "DB=cmd:true"]).secrets
        self.assertEqual(secrets.sources, {"DB": "cmd:true"})
        self.assertEqual(secrets.value("CI_LOGIN"), "hunter2")

    def test_a_vnc_url_is_split_into_server_and_credentials(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_PASSWORD": "env"}, clear=True):
            config = parse_args(["-s", "vnc://me:secret@h:5901"])
        self.assertEqual(
            (config.server, config.username, config.password), ("h::5901", "me", "secret")
        )

    def test_the_downscale_comes_from_the_environment_and_the_flag_beats_it(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_DOWNSCALE": "off"}, clear=True):
            self.assertIsNone(parse_args([]).downscale)
            self.assertEqual(parse_args(["--downscale", "800x600"]).downscale, (800, 600))

    def test_the_timeout_comes_from_the_environment_and_is_checked_there_too(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_TIMEOUT": "7"}, clear=True):
            self.assertEqual(parse_args([]).timeout, 7.0)
        with (
            mock.patch.dict("os.environ", {"VNCDOTOOL_TIMEOUT": "soon"}, clear=True),
            mock.patch("sys.stderr"),
            self.assertRaises(SystemExit) as raised,
        ):
            parse_args([])
        self.assertEqual(raised.exception.code, 2)


def call_tools(session: Session, *calls: tuple[str, dict[str, Any]]) -> list[Any]:
    async def run() -> list[Any]:
        async with Client(build_server(session)) as client:
            listed = await client.list_tools()
            return [listed] + [await client.call_tool(name, args) for name, args in calls]

    return asyncio.run(run())


class TestServer(unittest.TestCase):
    def test_tools_answer_with_an_image_and_its_size(self) -> None:
        listed, shot = call_tools(session_for(FakeClient()), ("screenshot", {}))
        self.assertEqual(
            sorted(tool.name for tool in listed.tools),
            [
                "click",
                "clipboard",
                "drag",
                "key",
                "move",
                "paste",
                "resize",
                "screenshot",
                "scroll",
                "stable",
                "type",
                "type_secret",
            ],
        )
        self.assertFalse(shot.is_error)
        self.assertEqual([content.type for content in shot.content], ["image", "text"])
        self.assertEqual(
            json.loads(shot.content[1].text), {"width": 128, "height": 96, "scale_factor": 2}
        )

    def test_every_tool_asks_to_be_loaded_without_a_search(self) -> None:
        (listed,) = call_tools(session_for(FakeClient()))
        self.assertEqual(
            {tool.name: (tool.meta or {}).get("anthropic/alwaysLoad") for tool in listed.tools},
            {name: True for name in DESCRIPTIONS if name != "video"},
        )

    def test_a_plain_screenshot_has_no_script_line(self) -> None:
        _, shot = call_tools(session_for(FakeClient()), ("screenshot", {"region": [0, 0, 4, 4]}))
        self.assertNotIn("vdo", json.loads(shot.content[1].text))

    def test_a_saved_screenshot_returns_the_expect_line_relative_to_the_workdir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            _, whole, part = call_tools(
                session_for(FakeClient(), workdir=root),
                ("screenshot", {"save": "whole.png"}),
                ("screenshot", {"region": [3, 4, 8, 8], "save": "shots/./part.png"}),
            )
            self.assertEqual(json.loads(whole.content[1].text)["vdo"], "expect whole.png")
            self.assertEqual(
                json.loads(whole.content[1].text)["saved"], str(Path(root).resolve() / "whole.png")
            )
            self.assertEqual(json.loads(part.content[1].text)["vdo"], "rexpect shots/part.png 3 4")

    def test_a_refused_save_names_it_in_the_error(self) -> None:
        _, refused = call_tools(session_for(FakeClient()), ("screenshot", {"save": "ref.png"}))
        self.assertTrue(refused.is_error)
        error = json.loads(refused.content[0].text)
        self.assertEqual(error["kind"], "USAGE")
        self.assertEqual(error["command"], "screenshot(save='ref.png')")

    def test_an_unsettled_action_leaves_the_stable_wait_out_of_its_line(self) -> None:
        fake = FakeClient()
        fake.never_settles = True
        _, pressed = call_tools(session_for(fake), ("key", {"combo": "a", "stable": 1}))
        self.assertEqual(
            [json.loads(content.text) for content in pressed.content],
            [{"stable": False, "vdo": "key a"}],
        )

    def test_an_action_returns_only_its_line_by_default(self) -> None:
        _, pressed = call_tools(session_for(FakeClient()), ("key", {"combo": "a"}))
        self.assertEqual(
            [json.loads(content.text) for content in pressed.content], [{"vdo": "key a"}]
        )

    def test_a_drag_line_is_the_cli_drag_recipe(self) -> None:
        _, dragged = call_tools(
            session_for(FakeClient()), ("drag", {"x1": 1, "y1": 2, "x2": 11, "y2": 12})
        )
        self.assertEqual(
            json.loads(dragged.content[-1].text)["vdo"], "mousedown 1 1 2 drag 11 12 mouseup 1"
        )

    def test_a_key_line_carries_its_count_only_when_repeated(self) -> None:
        _, once, many = call_tools(
            session_for(FakeClient()),
            ("key", {"combo": "right"}),
            ("key", {"combo": "right", "count": 50}),
        )
        self.assertEqual(json.loads(once.content[-1].text)["vdo"], "key right")
        self.assertEqual(json.loads(many.content[-1].text)["vdo"], "key right 50")

    def test_a_typed_line_reads_back_as_the_text_through_the_script_lexer(self) -> None:
        text = 'it\'s #1\n"quoted"\ttab'
        _, typed = call_tools(session_for(FakeClient()), ("type", {"text": text}))
        lex = shlex.shlex(json.loads(typed.content[-1].text)["vdo"], posix=True)
        lex.whitespace_split = True
        self.assertEqual(list(lex), ["type", text])

    def test_a_secret_value_reaches_no_result_error_or_log(self) -> None:
        fake = FakeClient()
        fake.protocol.keyEvent = mock.Mock(side_effect=[None] * 14 + [ConnectionLostError("gone")])
        session = session_for(fake, secrets=Secrets(values={"LOGIN": "hunter2"}))
        with self.assertLogs(level="DEBUG") as logs, mock.patch("vncdotool.mcp.drop"):
            logging.getLogger().debug("marker")
            listed, typed, undeclared, lost = call_tools(
                session,
                ("type_secret", {"name": "LOGIN", "screenshot": True}),
                ("type_secret", {"name": "ADMIN"}),
                ("type_secret", {"name": "LOGIN"}),
            )
        texts = [
            content.text
            for result in (typed, undeclared, lost)
            for content in result.content
            if content.type == "text"
        ]
        self.assertFalse(typed.is_error)
        self.assertEqual(json.loads(undeclared.content[0].text)["kind"], "USAGE")
        self.assertTrue(lost.is_error)
        self.assertEqual(json.loads(lost.content[0].text)["command"], "type_secret(name='LOGIN')")
        for text in texts + logs.output + [tool.description for tool in listed.tools]:
            self.assertNotIn("hunter2", text)

    def test_paste_puts_its_text_on_the_clipboard(self) -> None:
        fake = FakeClient()
        call_tools(session_for(fake), ("paste", {"text": "café"}))
        self.assertIn(("cut", "café"), fake.calls)

    def test_clipboard_returns_the_copied_text(self) -> None:
        fake = FakeClient()
        fake.copied = "café"
        _, read = call_tools(session_for(fake), ("clipboard", {}))
        self.assertEqual(json.loads(read.content[0].text), {"text": "café", "vdo": "clipboard"})

    def test_an_empty_clipboard_times_out_and_keeps_the_connection(self) -> None:
        _, read, key = call_tools(
            session_for(FakeClient()), ("clipboard", {}), ("key", {"combo": "a"})
        )
        self.assertEqual(
            json.loads(read.content[0].text),
            {
                "kind": "TIMEOUT",
                "message": "clipboard: the server copied no text within 5s",
                "command": "clipboard()",
            },
        )
        self.assertFalse(key.is_error, key.content)

    def test_an_unsettled_action_is_not_a_tool_error(self) -> None:
        fake = FakeClient()
        fake.never_settles = True
        _, clicked = call_tools(session_for(fake), ("click", {"x": 1, "y": 1, "screenshot": True}))
        self.assertFalse(clicked.is_error)
        self.assertIs(json.loads(clicked.content[1].text)["stable"], False)

    def test_a_usage_error_is_a_tool_error_naming_the_call(self) -> None:
        _, result = call_tools(
            session_for(FakeClient()), ("scroll", {"x": 1, "y": 1, "direction": "sideways"})
        )
        self.assertTrue(result.is_error)
        error = json.loads(result.content[0].text)
        self.assertEqual(error["kind"], "USAGE")
        self.assertEqual(error["command"], "scroll(x=1, y=1, direction='sideways')")

    def test_an_argument_of_the_wrong_type_is_a_usage_error_without_the_typed_text(self) -> None:
        fake = FakeClient()
        _, clicked, typed, misnamed = call_tools(
            session_for(fake),
            ("click", {"x": "left", "y": 1}),
            ("type", {"text": ["hunter2"]}),
            ("type", {"txt": "hunter2"}),
        )
        self.assertTrue(clicked.is_error)
        error = json.loads(clicked.content[0].text)
        self.assertEqual((error["kind"], error["command"]), ("USAGE", "click(x='left', y=1)"))
        self.assertRegex(error["message"], "^x: .*integer")
        self.assertEqual(json.loads(typed.content[0].text)["kind"], "USAGE")
        self.assertNotIn("hunter2", typed.content[0].text)
        self.assertEqual(json.loads(misnamed.content[0].text)["kind"], "USAGE")
        self.assertNotIn("hunter2", misnamed.content[0].text)
        self.assertEqual(fake.calls, [])

    def test_an_unknown_tool_is_a_usage_error(self) -> None:
        _, result = call_tools(session_for(FakeClient()), ("tap", {"x": 1}))
        self.assertTrue(result.is_error)
        self.assertEqual(
            json.loads(result.content[0].text),
            {"kind": "USAGE", "message": "Unknown tool: tap", "command": "tap(x=1)"},
        )

    def test_an_unknown_argument_is_a_usage_error_and_sends_nothing(self) -> None:
        fake = FakeClient()
        _, clicked = call_tools(session_for(fake), ("click", {"x": 1, "y": 1, "settle": 2}))
        self.assertTrue(clicked.is_error)
        self.assertEqual(
            json.loads(clicked.content[0].text),
            {
                "kind": "USAGE",
                "message": "click has no argument settle; it takes x, y, button, count, screenshot, stable",
                "command": "click(x=1, y=1, settle=2)",
            },
        )
        self.assertEqual(fake.calls, [])

    def test_an_unknown_argument_keeps_typed_text_and_secrets_out_of_the_error(self) -> None:
        fake = FakeClient()
        _, typed, secret = call_tools(
            session_for(fake),
            ("type", {"text": "hunter2", "settle": 2}),
            ("type_secret", {"name": "LOGIN", "value": "hunter2"}),
        )
        for result in (typed, secret):
            self.assertEqual(json.loads(result.content[0].text)["kind"], "USAGE")
            self.assertNotIn("hunter2", result.content[0].text)
        self.assertEqual(fake.calls, [])

    def test_a_failed_connection_is_retried_on_the_next_call(self) -> None:
        session = session_for(ConnectionRefusedError(), FakeClient())
        _, failed, worked = call_tools(session, ("key", {"combo": "a"}), ("key", {"combo": "a"}))
        self.assertEqual(json.loads(failed.content[0].text)["kind"], "CONNECTION_FAILED")
        self.assertFalse(worked.is_error)

    def test_a_failed_connection_names_the_server(self) -> None:
        refused = ConnectionRefusedError(61, "Connection refused")
        _, failed = call_tools(session_for(refused, server="127.0.0.1:5933"), ("screenshot", {}))
        self.assertEqual(
            json.loads(failed.content[0].text)["message"],
            "cannot connect to 127.0.0.1:11833: Connection was refused by other side."
            " Did you mean port 5933? If so use 127.0.0.1::5933.",
        )

    def test_a_lost_connection_is_closed_before_the_next_one_opens(self) -> None:
        first, second = FakeClient(), FakeClient()
        first.protocol.keyEvent = mock.Mock(side_effect=ConnectionLostError("gone"))
        with mock.patch("vncdotool.mcp.drop") as drop:
            _, lost, worked = call_tools(
                session_for(first, second),
                ("key", {"combo": "a"}),
                ("screenshot", {}),
            )
        self.assertEqual(json.loads(lost.content[0].text)["kind"], "CONNECTION_LOST")
        drop.assert_called_once_with(first)
        self.assertFalse(worked.is_error)

    def test_a_lost_connection_is_forgotten_on_the_worker_before_the_next_call_runs(self) -> None:
        first = FakeClient()
        first.protocol.keyEvent = mock.Mock(side_effect=ConnectionLostError("gone"))
        threads: list[str] = []
        with mock.patch(
            "vncdotool.mcp.drop",
            side_effect=lambda proxy: threads.append(threading.current_thread().name),
        ):
            call_tools(session_for(first), ("key", {"combo": "a"}))
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].startswith("vncdo-mcp"), threads)

    def test_a_connection_the_server_closed_while_idle_is_reopened_before_acting(self) -> None:
        first, second = FakeClient(), FakeClient()
        session = session_for(first, second)
        session.client()
        first.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop") as drop:
            session.key("a", 1)
        drop.assert_called_once_with(first)
        self.assertEqual((first.typed, second.typed), ([], [ord("a")]))

    def test_a_connection_lost_after_an_action_nobody_waited_for_is_reported_once(self) -> None:
        first, second = FakeClient(), FakeClient()
        session = session_for(first, second)
        session.act(lambda: session.key("a", 1))
        first.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop") as drop:
            with self.assertRaisesRegex(ConnectionLostError, "may not have reached the server"):
                session.act(lambda: session.key("b", 1))
            session.act(lambda: session.key("c", 1))
        drop.assert_called_once_with(first)
        self.assertEqual(second.typed, [ord("c")])

    def test_a_stable_wait_does_not_vouch_for_the_action_before_it(self) -> None:
        fake = FakeClient()
        session = session_for(fake)
        session.act(lambda: session.key("a", 1), 0.5)
        fake.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"), self.assertRaises(ConnectionLostError):
            session.act(lambda: session.key("b", 1))

    def test_a_connection_lost_before_the_stable_wait_is_reported(self) -> None:
        fake = FakeClient()
        fake.protocol.keyEvent = mock.Mock(
            side_effect=lambda key, down: down or fake.factory.disconnected.callback(None)
        )
        session = session_for(fake)
        with mock.patch("vncdotool.mcp.drop"), self.assertRaises(ConnectionLostError):
            session.act(lambda: session.key("a", 1), 0.5, True)

    def test_a_connection_lost_after_a_move_is_reported(self) -> None:
        fake = FakeClient()
        session = session_for(fake)
        session.move(1, 1)
        fake.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"), self.assertRaises(ConnectionLostError):
            session.act(lambda: session.key("a", 1))

    def test_a_resize_does_not_vouch_for_the_action_before_it(self) -> None:
        first, second = FakeClient(), FakeClient()
        session = session_for(first, second)
        session.act(lambda: session.key("a", 1))
        session.resize(256, 192)
        first.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"), self.assertRaises(ConnectionLostError):
            session.act(lambda: session.key("b", 1))

    def test_a_forgotten_session_leaves_nothing_unconfirmed_for_the_next(self) -> None:
        first, second, third = FakeClient(), FakeClient(), FakeClient()
        session = session_for(first, second, third)
        session.act(lambda: session.key("a", 1))
        with mock.patch("vncdotool.mcp.drop"):
            session.forget()
            session.client()
            second.factory.disconnected.callback(None)
            session.act(lambda: session.key("b", 1))
        self.assertEqual(third.typed, [ord("b")])

    def test_a_connection_lost_after_a_screenshot_is_reopened_without_an_error(self) -> None:
        first, second = FakeClient(), FakeClient()
        session = session_for(first, second)
        session.act(lambda: session.key("a", 1))
        session.shot()
        first.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"):
            session.act(lambda: session.key("b", 1))
        self.assertEqual(second.typed, [ord("b")])

    def test_a_call_the_proxy_gave_up_on_reconnects(self) -> None:
        first, second = FakeClient(), FakeClient()
        first.protocol.keyEvent = mock.Mock(side_effect=proxy_timeout())
        with mock.patch("vncdotool.mcp.drop") as drop:
            _, timed_out, worked = call_tools(
                session_for(first, second),
                ("key", {"combo": "a"}),
                ("screenshot", {}),
            )
        self.assertEqual(json.loads(timed_out.content[0].text)["kind"], "TIMEOUT")
        drop.assert_called_once_with(first)
        self.assertFalse(worked.is_error)

    def test_a_stable_wait_the_proxy_gave_up_on_is_an_error_not_unsettled(self) -> None:
        fake = FakeClient()
        fake.stableScreen = mock.Mock(side_effect=proxy_timeout())
        with mock.patch("vncdotool.mcp.drop"):
            _, clicked = call_tools(
                session_for(fake), ("click", {"x": 1, "y": 1, "screenshot": True})
            )
        self.assertTrue(clicked.is_error)
        self.assertEqual(json.loads(clicked.content[0].text)["kind"], "TIMEOUT")


class TestDrop(unittest.TestCase):
    def test_a_connected_proxy_stops_its_video_and_loses_its_transport(self) -> None:
        proxy = mock.Mock()
        with mock.patch("vncdotool.mcp.IReactorThreads") as threads:
            drop(proxy)
        self.assertEqual(
            threads.return_value.callFromThread.mock_calls,
            [
                mock.call(proxy.protocol.stopVideo),
                mock.call(proxy.protocol.transport.loseConnection),
            ],
        )


class TestConnecting(unittest.TestCase):
    def test_the_timeout_limits_each_wait_on_the_server(self) -> None:
        self.assertEqual(Session(Config(timeout=7)).factory_class().server_timeout, 7)

    def test_a_zero_timeout_waits_forever(self) -> None:
        self.assertIsNone(Session(Config(timeout=0)).factory_class().server_timeout)

    def test_a_handshake_that_timed_out_is_tried_again_by_the_next_call(self) -> None:
        first, second = FakeClient(), FakeClient()
        first.pause = mock.Mock(
            side_effect=TimeoutError("connect to vnchost:5900: no handshake within 60s")
        )
        _, timed_out, worked = call_tools(
            session_for(first, second),
            ("key", {"combo": "a"}),
            ("screenshot", {}),
        )
        self.assertEqual(json.loads(timed_out.content[0].text)["kind"], "TIMEOUT")
        self.assertFalse(worked.is_error)


class TestSessionLog(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "calls.jsonl"

    def session(self, *clients: FakeClient, **config: Any) -> Session:
        launched = dataclasses.replace(parse_args(["--session-log", str(self.path)]), **config)
        assert launched.session_log is not None
        self.addCleanup(launched.session_log.file.close)
        return session_for(*clients, **vars(launched))

    def session_with_a_full_disk(self, fake: FakeClient) -> Session:
        session = self.session(fake)
        assert session.config.session_log is not None
        session.config.session_log.file = mock.Mock(
            write=mock.Mock(side_effect=OSError(errno.ENOSPC, "disk full"))
        )
        return session

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def calls(self) -> list[dict[str, Any]]:
        return [line for line in self.lines() if "seqno" in line]

    def test_a_call_is_logged_with_its_arguments_and_result(self) -> None:
        fake = FakeClient()
        fake.stableScreen = lambda seconds: time.sleep(0.05)  # type: ignore[method-assign]
        call_tools(self.session(fake), ("click", {"x": 64, "y": 40, "screenshot": True}))
        connected, logged = self.lines()
        arrived = logged.pop("time")
        self.assertRegex(arrived, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertLessEqual(arrived, connected["time"])
        self.assertGreaterEqual(logged.pop("duration_ms"), 40)
        self.assertEqual(
            logged,
            {
                "seqno": 1,
                "tool": "click",
                "arguments": {"x": 64, "y": 40, "screenshot": True},
                "ok": True,
                "result": {
                    "width": 128,
                    "height": 96,
                    "scale_factor": 2,
                    "stable": True,
                    "vdo": "click 1 64 40 stable 0.5",
                },
            },
        )

    def test_calls_that_fail_before_and_inside_the_tool_are_logged(self) -> None:
        call_tools(
            self.session(FakeClient()),
            ("click", {"x": 1, "z": 2}),
            ("click", {"x": "left", "y": 1}),
            ("click", {"x": 999, "y": 1}),
            ("tap", {"x": 1}),
        )
        self.assertEqual([(line["seqno"], line["tool"], line["arguments"], line["result"]) for line in self.calls()], [
            (1, "click", {"x": 1, "z": 2}, {
                "kind": "USAGE",
                "message": "click has no argument z; it takes x, y, button, count, screenshot, stable",
                "command": "click(x=1, z=2)",
            }),
            (2, "click", {"x": "left", "y": 1}, {
                "kind": "USAGE",
                "message": "x: Input should be a valid integer, unable to parse string as an integer",
                "command": "click(x='left', y=1)",
            }),
            (3, "click", {"x": 999, "y": 1}, {
                "kind": "USAGE", "message": "(999, 1) is not on the 128x96 screen", "command": "click(x=999, y=1)",
            }),
            (4, "tap", {"x": 1}, {"kind": "USAGE", "message": "Unknown tool: tap", "command": "tap(x=1)"}),
        ])  # fmt: skip
        self.assertEqual([line["ok"] for line in self.calls()], [False] * 4)

    def test_typed_text_is_logged_and_a_secret_only_by_name(self) -> None:
        call_tools(
            self.session(FakeClient(), secrets=Secrets(values={"LOGIN": "hunter2"})),
            ("type", {"text": "report"}),
            ("type_secret", {"name": "LOGIN"}),
        )
        self.assertEqual(
            [(line["arguments"], line["result"]["vdo"]) for line in self.calls()],
            [
                ({"text": "report"}, "type report"),
                ({"name": "LOGIN"}, "typesecret LOGIN"),
            ],
        )
        self.assertNotIn("hunter2", self.path.read_text())

    def test_each_connection_is_logged_with_its_desktop(self) -> None:
        first, second = FakeClient(), FakeClient()
        session = self.session(first, second, server="ws://me:hunter2@vnchost/vnc")
        session.shot()
        first.factory.disconnected.callback(None)
        with mock.patch("vncdotool.mcp.drop"):
            session.shot()
        self.assertEqual(
            [line["connected"] for line in self.lines()],
            [
                {
                    "server": "ws://<redacted>@vnchost/vnc",
                    "width": 256,
                    "height": 192,
                    "scale_factor": 2,
                }
            ]
            * 2,
        )

    def test_a_cancelled_call_is_logged(self) -> None:
        started, release = threading.Event(), threading.Event()
        fake = FakeClient()

        def wait(seconds: float) -> None:
            started.set()
            release.wait(10)

        fake.stableScreen = wait  # type: ignore[method-assign]

        async def run() -> None:
            async with Client(build_server(self.session(fake))) as client:
                call = asyncio.create_task(client.call_tool("click", {"x": 1, "y": 1, "stable": 1}))
                await asyncio.to_thread(started.wait, 10)
                call.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await call
            release.set()

        asyncio.run(run())
        (logged,) = self.calls()
        self.assertIsNone(logged["result"])
        self.assertIs(logged["ok"], False)

    def test_overlapping_calls_keep_the_number_they_arrived_with(self) -> None:
        started, release = threading.Event(), threading.Event()
        fake = FakeClient()

        def wait(seconds: float) -> None:
            started.set()
            release.wait(10)

        fake.stableScreen = wait  # type: ignore[method-assign]

        async def run() -> None:
            async with Client(build_server(self.session(fake))) as client:
                slow = asyncio.create_task(client.call_tool("click", {"x": 1, "y": 1, "stable": 1}))
                await asyncio.to_thread(started.wait, 10)
                await client.call_tool("click", {"x": 1, "z": 2})
                release.set()
                await slow

        asyncio.run(run())
        self.assertEqual(
            [(line["seqno"], line["ok"]) for line in self.calls()], [(2, False), (1, True)]
        )

    def test_a_second_session_adds_to_the_file(self) -> None:
        for _ in range(2):
            call_tools(self.session(FakeClient()), ("key", {"combo": "a"}))
        self.assertEqual([line["seqno"] for line in self.calls()], [1, 1])

    @unittest.skipIf(os.name == "nt", "Windows has no owner-only mode")
    def test_the_file_is_private_to_its_owner(self) -> None:
        self.session()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_a_log_that_stops_being_writable_leaves_the_answer_alone(self) -> None:
        session = self.session_with_a_full_disk(FakeClient())
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            _, pressed = call_tools(session, ("key", {"combo": "a"}))
        self.assertFalse(pressed.is_error)
        self.assertIn(f"cannot write to --session-log {self.path}: disk full", stderr.getvalue())

    def test_a_warning_nobody_reads_leaves_the_answer_alone(self) -> None:
        fake = FakeClient()
        session = self.session_with_a_full_disk(fake)
        with contextlib.redirect_stderr(
            mock.Mock(write=mock.Mock(side_effect=BrokenPipeError("gone")))
        ):
            _, pressed = call_tools(session, ("key", {"combo": "a"}))
        self.assertFalse(pressed.is_error)
        self.assertEqual(fake.typed, [ord("a")])

    def test_a_log_that_cannot_be_opened_is_refused_at_launch(self) -> None:
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            parse_args(["--session-log", str(self.path / "calls.jsonl")])
        self.assertEqual(raised.exception.code, 2)


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    for name, attempt in BAD_ARGUMENTS.items():
        case = type(
            f"TestRefuses_{name}",
            (RefusesBadArguments, unittest.TestCase),
            {"attempt": staticmethod(attempt)},
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, (error, kind) in ERROR_KINDS.items():
        case = type(
            f"TestErrorKind_{name}",
            (NamesItsErrorKind, unittest.TestCase),
            {"error": error, "kind": kind},
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, argv in REFUSED_ARGV.items():
        case = type(
            f"TestRefusesOption_{name}", (RefusesBadOptions, unittest.TestCase), {"argv": argv}
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, saved in REFUSED_SAVES.items():
        case = type(
            f"TestRefusesToSave_{name}", (RefusesToSave, unittest.TestCase), {"name": saved}
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, (tool, arguments, line) in VDO_LINES.items():
        case = type(
            f"TestVdoLine_{name}",
            (ReturnsItsVdoLine, unittest.TestCase),
            {"tool": tool, "arguments": arguments, "line": line},
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    for tool, arguments in ACTING_TOOLS.items():
        case = type(
            f"TestActing_{tool}",
            (TakesStableAndScreenshot, unittest.TestCase),
            {"tool": tool, "arguments": arguments},
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    return tests


if __name__ == "__main__":
    unittest.main()
