import io
import struct
import unittest
from typing import Any, Callable
from unittest import mock

from PIL import Image
from twisted.internet.defer import Deferred, fail, succeed

from vncdotool import api
from vncdotool.client import VNCDoToolClient
from vncdotool.cursor import CursorMode


class _Protocol:
    def __init__(self) -> None:
        self.pending: list[Deferred] = []

    def slow(self) -> Deferred:
        d: Deferred = Deferred()
        self.pending.append(d)
        return d

    def fast(self) -> str:
        return "fast"

    def whoami(self) -> "_Protocol":
        return self

    def fail(self) -> None:
        raise ValueError("command failed")


class _Factory:
    protocol = _Protocol

    def __init__(self, protocol: _Protocol) -> None:
        self.deferred: Deferred = succeed(protocol)


class TestThreadedVNCClientProxy(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(api.reactor, "callFromThread", lambda f, *args, **kwargs: f(*args, **kwargs))
        patcher.start()
        self.addCleanup(patcher.stop)

    def proxy(self, factory: _Factory) -> api.ThreadedVNCClientProxy:
        return api.ThreadedVNCClientProxy(factory, timeout=0.01)  # type: ignore[arg-type]

    def test_a_timed_out_call_does_not_answer_the_next_one(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(TimeoutError):
            client.slow()
        protocol.pending[0].callback(protocol)

        self.assertEqual(client.fast(), "fast")

    def test_a_call_returning_something_else_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        self.assertEqual(client.fast(), "fast")

        self.assertIs(client.whoami(), protocol)

    def test_a_failed_call_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(ValueError):
            client.fail()

        self.assertIs(client.whoami(), protocol)

    def test_a_timed_out_call_that_finishes_with_something_else_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(TimeoutError):
            client.slow()
        protocol.pending[0].callback("late")

        self.assertIs(client.whoami(), protocol)

    def test_a_timeout_is_a_ProxyTimeoutError(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(api.ProxyTimeoutError):
            client.slow()

    def test_a_timed_out_call_is_cancelled_so_the_next_call_runs(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(TimeoutError):
            client.slow()

        self.assertTrue(protocol.pending[0].called)
        self.assertEqual(client.fast(), "fast")

    def test_a_call_that_timed_out_before_the_connection_never_runs(self) -> None:
        protocol = _Protocol()
        factory = _Factory(protocol)
        factory.deferred = Deferred()
        client = self.proxy(factory)

        with self.assertRaises(TimeoutError):
            client.slow()
        factory.deferred.callback(protocol)

        self.assertEqual(protocol.pending, [])
        self.assertEqual(client.fast(), "fast")

    def test_every_call_raises_when_the_connection_failed(self) -> None:
        factory = _Factory(_Protocol())
        factory.deferred = fail(ConnectionRefusedError("refused"))
        self.addCleanup(factory.deferred.addErrback, lambda _: None)
        client = self.proxy(factory)

        for _ in range(2):
            with self.assertRaises(ConnectionRefusedError):
                client.fast()


class TestInMemoryCapture(unittest.TestCase):
    """A real client behind the proxy, answering each update request by
    painting its whole 4x4 screen red once the request has been sent."""

    RED = (255, 0, 0)

    def setUp(self) -> None:
        self.answers: list[Callable[[], None]] = []

        def call_from_thread(f: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
            f(*args, **kwargs)
            while self.answers:
                self.answers.pop(0)()

        patcher = mock.patch.object(api.reactor, "callFromThread", call_from_thread)
        patcher.start()
        self.addCleanup(patcher.stop)

        protocol = VNCDoToolClient()
        protocol.transport = mock.Mock()
        protocol.factory = factory = mock.Mock(
            protocol=VNCDoToolClient, deferred=succeed(protocol), cursor=CursorMode.OMIT
        )
        protocol._packet = bytearray(b"RFB 003.003\n")
        protocol._handleInitial()
        protocol._handleServerInit(
            struct.pack("!HH", 4, 4)
            + b"\x20\x18\x00\x01\x00\xff\x00\xff\x00\xff\x00\x08\x10\x00\x00\x00"
            + b"\x00\x00\x00\x00"
        )
        protocol.framebufferUpdateRequest = mock.Mock(
            side_effect=lambda **_: self.answers.append(lambda: self.paint(protocol))
        )

        self.client = api.ThreadedVNCClientProxy(factory, timeout=1)
        with mock.patch.object(api, "factory_connect"):
            self.client.connect("vnchost")

    def paint(self, protocol: VNCDoToolClient) -> None:
        protocol.updateRectangle(0, 0, 4, 4, bytes(self.RED + (0,)) * 16, protocol.pixel_format)
        protocol.commitUpdate([(0, 0, 4, 4)])

    def test_captureScreen_writes_a_file_object_in_the_format_given(self) -> None:
        buffer = io.BytesIO()
        self.client.captureScreen(buffer, format="PNG")
        png = buffer.getvalue()

        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual((image.size, image.convert("RGB").getpixel((0, 0))), ((4, 4), self.RED))

    def test_screen_after_refreshScreen_is_the_screen_as_an_Image(self) -> None:
        self.client.refreshScreen()
        image = self.client.screen.copy()

        self.assertIsInstance(image, Image.Image)
        self.assertEqual((image.size, image.getpixel((3, 3))), ((4, 4), self.RED))
        self.assertIsNot(image, self.client.screen)
