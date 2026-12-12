import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from mcp import Client
from PIL import Image
from twisted.internet.error import ConnectionRefusedError

from vncdotool.client import AuthenticationError, ConnectionLostError
from vncdotool.command import ExitStatus
from vncdotool.mcp import (
    DEFAULT_MAX_SIZE,
    PROXY_MARGIN,
    Config,
    Session,
    UsageError,
    build_server,
    describe_call,
    error_kind,
    parse_args,
)


class FakeProtocol:
    x = 0
    y = 0
    width = 256
    height = 192
    name = b"desk"
    negotiated_encodings: list[Any] = []
    pixel_format = "rgbx8888"


class FakeClient:
    scale = 0.5

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.protocol = FakeProtocol()
        self.timeout: float | None = 60.0
        self.timeouts_seen: list[float | None] = []

    @property
    def pointer(self) -> tuple[int, int]:
        return self.protocol.x // 2, self.protocol.y // 2

    def regionToNative(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        return x * 2, y * 2, w * 2, h * 2

    def mouseMove(self, x: int, y: int) -> None:
        self.protocol.x, self.protocol.y = x * 2, y * 2
        self.calls.append(("mouseMove", x, y))

    never_settles = False

    def stableScreen(self, seconds: float, timeout: float | None = None) -> None:
        self.timeouts_seen.append(self.timeout)
        self.calls.append(("stableScreen", seconds, timeout))
        if self.never_settles:
            raise TimeoutError("never settled")

    def stableRegion(self, seconds: float, x: int, y: int, w: int, h: int, timeout: float | None = None) -> None:
        self.calls.append(("stableRegion", seconds, x, y, w, h, timeout))

    def renderScreen(self) -> Image.Image:
        return Image.new("RGB", (self.protocol.width, self.protocol.height))

    def renderRegion(self, x: int, y: int, w: int, h: int) -> Image.Image:
        return Image.new("RGB", (w, h))

    def scaleImage(self, image: Image.Image) -> Image.Image:
        return image.resize((image.width // 2, image.height // 2))

    def __getattr__(self, name: str) -> Any:
        return lambda *args: self.calls.append((name, *args))


def session_for(fake: FakeClient, **config: Any) -> Session:
    return Session(Config(**config), connect=lambda *args, **kwargs: fake)


class TestSession(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeClient()
        self.session = session_for(self.fake)

    def test_a_click_is_recorded_where_it_landed_natively(self) -> None:
        shot = self.session.click(10, 20, 1, 1, 0.5, True)
        self.assertIn(("mouseMove", 10, 20), self.fake.calls)
        self.assertIn(("mousePress", 1), self.fake.calls)
        self.assertIn(("stableScreen", 0.5, 60.5), self.fake.calls)
        self.assertEqual(self.session.export_script(), "click 1 20 40\nstable 0.5\n")
        assert shot is not None
        self.assertEqual((shot.width, shot.height, shot.scale), (128, 96, 0.5))

    def test_a_triple_click_records_a_dclick_and_a_click(self) -> None:
        self.session.click(1, 1, 1, 3, 0.5, False)
        self.assertEqual(self.fake.calls.count(("mousePress", 1)), 3)
        self.assertEqual(self.session.export_script(), "dclick 1 2 2\nclick 1 2 2\nstable 0.5\n")

    def test_settle_zero_neither_waits_nor_records_a_stable(self) -> None:
        self.assertIsNone(self.session.key("ctrl-c", 0, False))
        self.assertNotIn("stableScreen", [call[0] for call in self.fake.calls])
        self.assertEqual(self.session.export_script(), "key ctrl-c\n")

    def test_a_settle_wait_extends_the_timeout_only_while_it_runs(self) -> None:
        self.session.key("a", 2.0, False)
        self.assertEqual(self.fake.timeouts_seen, [62.0 + PROXY_MARGIN])
        self.assertEqual(self.fake.timeout, 60.0)

    def test_a_settle_that_times_out_keeps_the_action_and_says_so(self) -> None:
        self.fake.never_settles = True
        shot = self.session.click(1, 1, 1, 1, 0.5, True)
        assert shot is not None and not isinstance(shot, dict)
        self.assertIs(shot.settled, False)
        self.assertEqual(self.session.export_script(), "click 1 2 2\n")
        self.assertEqual(self.session.key("a", 0.5, False), {"settled": False})

    def test_a_drag_records_press_move_and_release(self) -> None:
        self.session.drag(1, 2, 11, 12, 1, 0, False)
        self.assertEqual(self.session.export_script(), "mousedown 1 2 4\ndrag 22 24\nmouseup 1 22 24\n")
        self.assertEqual(self.fake.calls[-1], ("mouseUp", 1))

    def test_typed_text_presses_named_keys_for_newline_and_minus(self) -> None:
        self.session.type_text("a-\n", 0, False)
        presses = [call[1] for call in self.fake.calls if call[0] == "keyPress"]
        self.assertEqual(presses, ["a", "minus", "enter"])

    def test_bad_arguments_raise_usage_errors(self) -> None:
        for attempt in (
            lambda: self.session.scroll(1, 1, "sideways", 1, 0, False),
            lambda: self.session.scroll(1, 1, "up", 0, 0, False),
            lambda: self.session.click(1, 1, 1, 4, 0, False),
            lambda: self.session.shot([1, 2, 3]),
        ):
            with self.subTest(attempt=attempt), self.assertRaises(UsageError):
                attempt()

    def test_a_region_shot_is_scaled_back(self) -> None:
        shot = self.session.shot([0, 0, 10, 8])
        self.assertEqual((shot.width, shot.height), (10, 8))

    def test_checkpoint_needs_record(self) -> None:
        with self.assertRaisesRegex(UsageError, "--record"):
            self.session.checkpoint("one", None)

    def test_checkpoint_saves_a_native_image_beside_the_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "session.vdo"
            session = session_for(self.fake, record=str(script))
            shot = session.checkpoint("one", None)
            session.checkpoint("part", [1, 1, 4, 4])
            session.recorder.close()
            self.assertIn(("stableRegion", 0.5, 1, 1, 4, 4, 60.5), self.fake.calls)
            reference = Path(tmp) / "one.png"
            with Image.open(reference) as saved:
                self.assertEqual(saved.size, (256, 192))
            self.assertEqual(script.read_text(), f"expect {reference}\nrexpect {Path(tmp) / 'part.png'} 2 2\n")
        self.assertEqual((shot.width, shot.height), (128, 96))

    def test_checkpoint_refuses_a_path_for_a_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = session_for(self.fake, record=str(Path(tmp) / "session.vdo"))
            self.addCleanup(session.recorder.close)
            for name in ("../one", "C:one"):
                with self.subTest(name=name), self.assertRaises(UsageError):
                    session.checkpoint(name, None)

    def test_info_reports_the_scaled_pointer(self) -> None:
        self.fake.protocol.x, self.fake.protocol.y = 100, 50
        info = self.session.info()
        self.assertEqual(info["pointer"], {"x": 50, "y": 25})
        self.assertEqual((info["name"], info["width"], info["scale"]), ("desk", 256, 0.5))


class TestErrors(unittest.TestCase):
    def test_error_kinds(self) -> None:
        for exc, kind in (
            (UsageError("x"), ExitStatus.USAGE),
            (TimeoutError(), ExitStatus.TIMEOUT),
            (ConnectionLostError("x"), ExitStatus.CONNECTION_LOST),
            (AuthenticationError("x"), ExitStatus.AUTHENTICATION_FAILED),
            (ConnectionRefusedError(), ExitStatus.CONNECTION_FAILED),
            (KeyError("x"), ExitStatus.COMMAND_FAILED),
        ):
            with self.subTest(exc=exc):
                self.assertEqual(error_kind(exc), kind)

    def test_typed_text_stays_out_of_the_described_call(self) -> None:
        self.assertEqual(describe_call("type_text", {"text": "hunter2"}), "type_text(text='<7 characters>')")
        self.assertEqual(describe_call("key", {"combo": "a"}), "key(combo='a')")


class TestParseArgs(unittest.TestCase):
    def test_defaults(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_PASSWORD": "pw"}, clear=True):
            config = parse_args([])
        self.assertEqual((config.server, config.password, config.max_size), ("127.0.0.1", "pw", DEFAULT_MAX_SIZE))

    def test_max_size_none_turns_scaling_off(self) -> None:
        self.assertIsNone(parse_args(["--max-size", "none"]).max_size)
        self.assertEqual(parse_args(["--max-size", "800x600"]).max_size, (800, 600))

    def test_negative_timeout_is_refused(self) -> None:
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            parse_args(["--timeout", "-1"])


def call_tools(session: Session, *calls: tuple[str, dict[str, Any]]) -> list[Any]:
    async def run() -> list[Any]:
        async with Client(build_server(session)) as client:
            listed = await client.list_tools()
            return [listed] + [await client.call_tool(name, args) for name, args in calls]
    return asyncio.run(run())


class TestServer(unittest.TestCase):
    def test_tools_answer_with_an_image_and_its_size(self) -> None:
        listed, shot = call_tools(session_for(FakeClient()), ("screenshot", {}))
        self.assertEqual(len(listed.tools), 12)
        self.assertFalse(shot.is_error)
        self.assertEqual([content.type for content in shot.content], ["image", "text"])
        self.assertEqual(json.loads(shot.content[1].text), {"width": 128, "height": 96, "scale": 0.5})

    def test_an_unsettled_action_is_not_a_tool_error(self) -> None:
        fake = FakeClient()
        fake.never_settles = True
        _, clicked = call_tools(session_for(fake), ("click", {"x": 1, "y": 1}))
        self.assertFalse(clicked.is_error)
        self.assertIs(json.loads(clicked.content[1].text)["settled"], False)

    def test_a_usage_error_is_a_tool_error_naming_the_call(self) -> None:
        _, result = call_tools(session_for(FakeClient()), ("scroll", {"x": 1, "y": 1, "direction": "sideways"}))
        self.assertTrue(result.is_error)
        error = json.loads(result.content[0].text)
        self.assertEqual(error["kind"], "USAGE")
        self.assertEqual(error["command"], "scroll(x=1, y=1, direction='sideways', amount=3)")

    def test_a_failed_connection_is_retried_on_the_next_call(self) -> None:
        fake = FakeClient()
        attempts = [ConnectionRefusedError(), fake]

        def connect(*args: Any, **kwargs: Any) -> FakeClient:
            outcome = attempts.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        _, failed, worked = call_tools(Session(Config(), connect=connect), ("info", {}), ("info", {}))
        self.assertEqual(json.loads(failed.content[0].text)["kind"], "CONNECTION_FAILED")
        self.assertFalse(worked.is_error)


if __name__ == "__main__":
    unittest.main()
