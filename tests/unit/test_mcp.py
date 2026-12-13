import asyncio
import json
import queue
import threading
import unittest
from types import SimpleNamespace
from typing import Any, Callable
from unittest import mock

from mcp import Client
from PIL import Image
from twisted.internet.error import ConnectionRefusedError
from twisted.internet.task import Clock
from twisted.python.failure import Failure

from vncdotool.client import AuthenticationError, ConnectionLostError, KasmVNCDialect
from vncdotool.command import AUTO_SCALE_BOX, ExitStatus
from vncdotool.mcp import (
    PROXY_MARGIN,
    Config,
    MCPClient,
    MCPFactory,
    Session,
    UsageError,
    build_server,
    describe_call,
    drop,
    error_kind,
    parse_args,
    proxy_gave_up,
)


def proxy_timeout() -> TimeoutError:
    try:
        try:
            raise queue.Empty()
        except queue.Empty:
            raise TimeoutError("Timeout while waiting for client response")
    except TimeoutError as exc:
        return exc


class FakeProtocol:
    x = 0
    y = 0
    width = 256
    height = 192
    name = b"desk"
    negotiated_encodings: list[Any] = []
    pixel_format = "rgbx8888"


class FakeClient:
    scale_factor = 2

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.protocol = FakeProtocol()
        self.factory = SimpleNamespace(lost=False)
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
        return image.reduce(2)

    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: self.calls.append((name, *args, *kwargs.values()))


def session_for(fake: FakeClient, **config: Any) -> Session:
    return Session(Config(**config), connect=lambda *args, **kwargs: fake)


class TestSession(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeClient()
        self.session = session_for(self.fake)

    def test_a_click_settles_and_returns_a_scaled_screenshot(self) -> None:
        shot = self.session.click(10, 20, 1, 1, 0.5, True)
        self.assertIn(("mouseMove", 10, 20), self.fake.calls)
        self.assertIn(("mousePress", 1), self.fake.calls)
        self.assertIn(("stableScreen", 0.5, 60.0), self.fake.calls)
        assert shot is not None and not isinstance(shot, dict)
        self.assertEqual((shot.width, shot.height, shot.scale_factor, shot.settled), (128, 96, 2, True))

    def test_a_triple_click_presses_three_times(self) -> None:
        self.session.click(1, 1, 1, 3, 0.5, False)
        self.assertEqual(self.fake.calls.count(("mousePress", 1)), 3)

    def test_settle_zero_does_not_wait(self) -> None:
        self.assertIsNone(self.session.key("ctrl-c", 0, False))
        self.assertNotIn("stableScreen", [call[0] for call in self.fake.calls])

    def test_a_settle_wait_extends_the_timeout_only_while_it_runs(self) -> None:
        self.session.key("a", 2.0, False)
        self.assertEqual(self.fake.timeouts_seen, [62.0 + PROXY_MARGIN])
        self.assertEqual(self.fake.timeout, 60.0 + PROXY_MARGIN)

    def test_a_settle_that_times_out_keeps_the_action_and_says_so(self) -> None:
        self.fake.never_settles = True
        shot = self.session.click(1, 1, 1, 1, 0.5, True)
        assert shot is not None and not isinstance(shot, dict)
        self.assertIs(shot.settled, False)
        self.assertIn(("mousePress", 1), self.fake.calls)
        self.assertEqual(self.session.key("a", 0.5, False), {"settled": False})

    def test_a_drag_presses_moves_in_steps_and_releases(self) -> None:
        self.session.drag(1, 2, 11, 12, 1, 0, False)
        moves = [call[1:] for call in self.fake.calls if call[0] == "mouseMove"]
        self.assertEqual((moves[0], moves[-1], len(moves)), ((1, 2), (11, 12), 11))
        self.assertEqual(self.fake.calls[-1], ("mouseUp", 1))

    def test_a_drag_that_fails_midway_still_releases_its_button(self) -> None:
        moves = mock.Mock(side_effect=[None, ConnectionLostError("gone")])
        self.fake.mouseMove = moves
        with self.assertRaises(ConnectionLostError):
            self.session.drag(1, 2, 11, 12, 1, 0, False)
        self.assertEqual(self.fake.calls[-1], ("mouseUp", 1))

    def test_typed_text_presses_named_keys_for_newline_and_minus(self) -> None:
        self.session.type_text("a-\n", 0, False)
        presses = [call[1] for call in self.fake.calls if call[0] == "keyPress"]
        self.assertEqual(presses, ["a", "minus", "enter"])

    def test_a_region_shot_is_scaled_back(self) -> None:
        shot = self.session.shot([0, 0, 10, 8])
        self.assertEqual((shot.width, shot.height), (10, 8))

    def test_wait_stable_passes_the_scaled_region_through(self) -> None:
        self.session.wait_stable(1.0, [1, 1, 4, 4])
        self.assertIn(("stableRegion", 1.0, 1, 1, 4, 4, 60.0), self.fake.calls)

    def test_a_resize_gives_up_before_the_proxy_does(self) -> None:
        self.session.resize(800, 600)
        self.assertIn(("resizeScreen", 800, 600, 60.0), self.fake.calls)
        self.assertEqual(self.session.proxy_timeout(0), 60.0 + PROXY_MARGIN)

    def test_info_reports_the_scaled_pointer(self) -> None:
        self.fake.protocol.x, self.fake.protocol.y = 100, 50
        info = self.session.info()
        self.assertEqual(info["pointer"], {"x": 50, "y": 25})
        self.assertEqual((info["name"], info["width"], info["scale_factor"]), ("desk", 256, 2))


BAD_ARGUMENTS: dict[str, Callable[[Session], Any]] = {
    "scroll_sideways": lambda session: session.scroll(1, 1, "sideways", 1, 0, False),
    "scroll_no_notches": lambda session: session.scroll(1, 1, "up", 0, 0, False),
    "click_four_times": lambda session: session.click(1, 1, 1, 4, 0, False),
    "click_button_zero": lambda session: session.click(1, 1, 0, 1, 0, False),
    "click_wheel_button": lambda session: session.click(1, 1, 4, 1, 0, False),
    "drag_button_zero": lambda session: session.drag(1, 1, 2, 2, 0, 0, False),
    "shot_three_numbers": lambda session: session.shot([1, 2, 3]),
    "wait_stable_three_numbers": lambda session: session.wait_stable(1.0, [1, 2, 3]),
    "move_negative": lambda session: session.move(-1, 5),
    "click_past_the_right_edge": lambda session: session.click(128, 5, 1, 1, 0, False),
    "drag_ending_below_the_screen": lambda session: session.drag(1, 1, 5, 96, 1, 0, False),
    "scroll_negative": lambda session: session.scroll(5, -3, "up", 1, 0, False),
}


class RefusesBadArguments:
    attempt: Callable[[Session], Any]

    def test_raises_a_usage_error_and_sends_nothing(self) -> None:
        fake = FakeClient()
        with self.assertRaises(UsageError):
            self.attempt(session_for(fake))
        self.assertEqual([call for call in fake.calls if call[0] != "refreshWithin"], [])


ERROR_KINDS: dict[str, tuple[BaseException, ExitStatus]] = {
    "usage": (UsageError("x"), ExitStatus.USAGE),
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
    "fractional_scale_factor": ["--scale-down", "1.5"],
    "unknown_dialect": ["--dialect", "rdp"],
}


class RefusesBadOptions:
    argv: list[str]

    def test_exits_with_a_usage_error(self) -> None:
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as raised:
            parse_args(self.argv)
        self.assertEqual(raised.exception.code, 2)


class TestErrors(unittest.TestCase):
    def test_typed_text_stays_out_of_the_described_call(self) -> None:
        self.assertEqual(describe_call("type_text", {"text": "hunter2"}), "type_text(text='<7 characters>')")
        self.assertEqual(describe_call("key", {"combo": "a"}), "key(combo='a')")


class TestParseArgs(unittest.TestCase):
    def test_defaults(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_PASSWORD": "pw"}, clear=True):
            config = parse_args([])
        self.assertEqual((config.server, config.password, config.scale_down), ("127.0.0.1", "pw", AUTO_SCALE_BOX))

    def test_scale_down_takes_a_box_or_a_factor(self) -> None:
        self.assertEqual(parse_args(["--scale-down", "800x600"]).scale_down, (800, 600))
        self.assertEqual(parse_args(["--scale-down", "1"]).scale_down, 1)

    def test_a_dialect_is_spoken_by_the_session_client(self) -> None:
        config = parse_args(["--dialect", "kasmvnc"])
        protocol = Session(config).factory_class().protocol
        self.assertTrue(issubclass(protocol, KasmVNCDialect))
        self.assertTrue(issubclass(protocol, MCPClient))
        self.assertIs(Session(Config()).factory_class().protocol.pointerEvent, MCPClient.pointerEvent)

    def test_force_caps_reaches_the_factory(self) -> None:
        config = parse_args(["--force-caps"])
        self.assertTrue(Session(config).factory_class().force_caps)
        self.assertFalse(Session(Config()).factory_class().force_caps)

    def test_the_timeout_comes_from_the_environment_and_is_checked_there_too(self) -> None:
        with mock.patch.dict("os.environ", {"VNCDOTOOL_TIMEOUT": "7"}, clear=True):
            self.assertEqual(parse_args([]).timeout, 7.0)
        with mock.patch.dict("os.environ", {"VNCDOTOOL_TIMEOUT": "soon"}, clear=True), \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit) as raised:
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
        self.assertEqual(len(listed.tools), 10)
        self.assertFalse(shot.is_error)
        self.assertEqual([content.type for content in shot.content], ["image", "text"])
        self.assertEqual(json.loads(shot.content[1].text), {"width": 128, "height": 96, "scale_factor": 2})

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

    def test_a_lost_connection_is_closed_before_the_next_one_opens(self) -> None:
        first, second = FakeClient(), FakeClient()
        first.keyPress = mock.Mock(side_effect=ConnectionLostError("gone"))
        clients = [first, second]
        with mock.patch("vncdotool.mcp.drop") as drop:
            _, lost, worked = call_tools(
                Session(Config(), connect=lambda *args, **kwargs: clients.pop(0)), ("key", {"combo": "a"}), ("info", {})
            )
        self.assertEqual(json.loads(lost.content[0].text)["kind"], "CONNECTION_LOST")
        drop.assert_called_once_with(first)
        self.assertFalse(worked.is_error)

    def test_a_lost_connection_is_forgotten_on_the_worker_before_the_next_call_runs(self) -> None:
        first = FakeClient()
        first.keyPress = mock.Mock(side_effect=ConnectionLostError("gone"))
        clients = [first, FakeClient()]
        threads: list[str] = []
        with mock.patch("vncdotool.mcp.drop", side_effect=lambda proxy: threads.append(threading.current_thread().name)):
            call_tools(Session(Config(), connect=lambda *args, **kwargs: clients.pop(0)), ("key", {"combo": "a"}))
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].startswith("vncdo-mcp"), threads)

    def test_a_first_refresh_that_fails_still_leaves_its_connection_to_close(self) -> None:
        fake = FakeClient()
        fake.refreshWithin = mock.Mock(side_effect=ConnectionLostError("gone"))
        session = session_for(fake)
        with self.assertRaises(ConnectionLostError):
            session.client()
        with mock.patch("vncdotool.mcp.drop") as drop:
            session.forget()
        drop.assert_called_once_with(fake)

    def test_a_connection_the_server_closed_while_idle_is_reopened_before_acting(self) -> None:
        first, second = FakeClient(), FakeClient()
        clients = [first, second]
        session = Session(Config(), connect=lambda *args, **kwargs: clients.pop(0))
        session.info()
        first.factory.lost = True
        with mock.patch("vncdotool.mcp.drop") as drop:
            session.key("a", 0, False)
        drop.assert_called_once_with(first)
        self.assertNotIn(("keyPress", "a"), first.calls)
        self.assertIn(("keyPress", "a"), second.calls)

    def test_a_call_the_proxy_gave_up_on_reconnects(self) -> None:
        first, second = FakeClient(), FakeClient()
        first.keyPress = mock.Mock(side_effect=proxy_timeout())
        clients = [first, second]
        with mock.patch("vncdotool.mcp.drop") as drop:
            _, timed_out, worked = call_tools(
                Session(Config(), connect=lambda *args, **kwargs: clients.pop(0)), ("key", {"combo": "a"}), ("info", {})
            )
        self.assertEqual(json.loads(timed_out.content[0].text)["kind"], "TIMEOUT")
        drop.assert_called_once_with(first)
        self.assertFalse(worked.is_error)

    def test_a_settle_the_proxy_gave_up_on_is_an_error_not_unsettled(self) -> None:
        fake = FakeClient()
        fake.stableScreen = mock.Mock(side_effect=proxy_timeout())
        with mock.patch("vncdotool.mcp.drop"):
            _, clicked = call_tools(session_for(fake), ("click", {"x": 1, "y": 1}))
        self.assertTrue(clicked.is_error)
        self.assertEqual(json.loads(clicked.content[0].text)["kind"], "TIMEOUT")

    def test_a_timeout_on_the_reactor_is_not_the_proxy_giving_up(self) -> None:
        self.assertTrue(proxy_gave_up(proxy_timeout()))
        self.assertFalse(proxy_gave_up(TimeoutError("stable 0.5: never settled within 60s")))


class TestLostConnection(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = MCPFactory()
        self.client = MCPClient()
        self.client.transport = mock.Mock()
        self.client.factory = self.factory

    def test_a_missing_credential_is_refused_rather_than_prompted_for(self) -> None:
        self.factory.password = "pw"
        with mock.patch("builtins.input") as prompt, self.assertRaises(AuthenticationError):
            self.factory.requireCredentials()
        prompt.assert_not_called()
        self.factory.username = "me"
        self.factory.requireCredentials()

    def test_the_factory_marks_a_lost_connection(self) -> None:
        self.factory.clientConnectionLost(self.client, Failure(ConnectionLostError("gone")))
        self.assertTrue(self.factory.lost)

    def test_a_refresh_on_a_lost_connection_fails_at_once(self) -> None:
        self.factory.lost = True
        with self.assertRaises(ConnectionLostError):
            self.client.refreshWithin(5)

    def test_a_refresh_the_server_never_answers_times_out(self) -> None:
        self.client.framebufferUpdateRequest = mock.Mock()  # type: ignore[method-assign]
        clock = Clock()
        with mock.patch("vncdotool.client.reactor", clock):
            refresh = self.client.refreshWithin(5)
        clock.advance(5)
        failures: list[Failure] = []
        refresh.addErrback(failures.append)
        self.assertIsInstance(failures[0].value, TimeoutError)
        self.assertIsNone(self.client._refresh)


class TestDrop(unittest.TestCase):
    def test_a_connected_proxy_loses_its_transport(self) -> None:
        proxy = mock.Mock()
        with mock.patch("vncdotool.mcp.IReactorThreads") as threads:
            drop(proxy)
        threads.return_value.callFromThread.assert_called_once_with(proxy.protocol.transport.loseConnection)

    def test_a_proxy_still_connecting_closes_once_it_connects(self) -> None:
        proxy = mock.Mock(protocol=None)
        with mock.patch("vncdotool.mcp.IReactorThreads") as threads:
            drop(proxy)
        add_callback, lose = threads.return_value.callFromThread.call_args.args
        self.assertIs(add_callback, proxy.factory.deferred.addCallback)
        protocol = mock.Mock()
        self.assertIs(lose(protocol), protocol)
        protocol.transport.loseConnection.assert_called_once_with()


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    for name, attempt in BAD_ARGUMENTS.items():
        case = type(f"TestRefuses_{name}", (RefusesBadArguments, unittest.TestCase), {"attempt": staticmethod(attempt)})
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, (error, kind) in ERROR_KINDS.items():
        case = type(f"TestErrorKind_{name}", (NamesItsErrorKind, unittest.TestCase), {"error": error, "kind": kind})
        tests.addTests(loader.loadTestsFromTestCase(case))
    for name, argv in REFUSED_ARGV.items():
        case = type(f"TestRefusesOption_{name}", (RefusesBadOptions, unittest.TestCase), {"argv": argv})
        tests.addTests(loader.loadTestsFromTestCase(case))
    return tests


if __name__ == "__main__":
    unittest.main()
