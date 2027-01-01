import socket
import threading
import unittest
from importlib.resources import files
from typing import Any
from unittest import mock

from PIL import Image
from twisted.internet.defer import Deferred, fail, succeed

from vncdotool import api
from vncdotool.client import ConnectionLostError, VNCDoToolClient, VNCDoToolFactory


class _Protocol:
    def __init__(self) -> None:
        self.pending: list[Deferred] = []

    def slow(self) -> Deferred:
        d: Deferred = Deferred()
        self.pending.append(d)
        return d

    def fast(self) -> Deferred:
        return succeed("fast")

    def whoami(self) -> Deferred:
        return succeed(self)

    def fail(self) -> Deferred:
        raise ValueError("command failed")

    async def coroutine(self, callback: str) -> str:
        return await succeed(callback)


class _Factory:
    protocol = _Protocol
    server_timeout = None

    def __init__(self, protocol: _Protocol | VNCDoToolClient) -> None:
        self.deferred: Deferred = succeed(protocol)


class _Proxy(api.ThreadedVNCClientProxy):
    slow = api.blocking(_Protocol.slow)
    fast = api.blocking(_Protocol.fast)
    whoami = api.blocking(_Protocol.whoami)
    fail = api.blocking(_Protocol.fail)
    coroutine = api.blocking(_Protocol.coroutine)


class TestPackage(unittest.TestCase):
    def test_type_checkers_may_read_its_annotations(self) -> None:
        self.assertTrue(files("vncdotool").joinpath("py.typed").is_file())


class TestConnectAddress(unittest.TestCase):
    def connect(self, server: str, **kwargs: Any) -> mock.Mock:
        proxy = mock.Mock()
        with mock.patch.object(api, "reactor", mock.Mock(running=True)):
            api.connect(server, proxy=proxy, **kwargs)
        proxy.return_value.connect.assert_called_once_with(
            "127.0.0.1", port=5901, family=socket.AF_INET
        )
        return proxy.call_args.args[0]

    def test_a_vnc_url_carries_its_credentials(self) -> None:
        factory = self.connect("vnc://me:secret@127.0.0.1:5901")
        self.assertEqual((factory.username, factory.password), ("me", "secret"))

    def test_an_argument_beats_the_url(self) -> None:
        factory = self.connect("vnc://me:secret@127.0.0.1:5901", password="other", username="you")
        self.assertEqual((factory.username, factory.password), ("you", "other"))


class TestConnectTimeout(unittest.TestCase):
    def connect(self, **kwargs: Any) -> api.ThreadedVNCClientProxy:
        with (
            mock.patch.object(api, "reactor", mock.Mock(running=True)),
            mock.patch.object(api.ThreadedVNCClientProxy, "connect"),
        ):
            return api.connect("vnchost", **kwargs)

    def assertLimits(
        self, client: api.ThreadedVNCClientProxy, *, server: float | None, call: float | None
    ) -> None:
        self.assertEqual((client.factory.server_timeout, client.timeout), (server, call))

    def test_each_wait_on_the_server_is_limited_by_default(self) -> None:
        self.assertLimits(self.connect(), server=60, call=None)

    def test_None_waits_without_limit(self) -> None:
        self.assertLimits(self.connect(timeout=None), server=None, call=None)

    def test_a_timeout_argument_replaces_the_default(self) -> None:
        self.assertLimits(self.connect(timeout=300), server=None, call=300)

    def test_a_timeout_set_on_the_client_replaces_the_default(self) -> None:
        client = self.connect()
        client.timeout = 300
        self.assertLimits(client, server=None, call=300)

    def test_a_factory_keeps_its_own_server_timeout(self) -> None:
        class Factory(VNCDoToolFactory):
            server_timeout = 60

        client = self.connect(factory_class=Factory)
        client.timeout = 300
        self.assertLimits(client, server=60, call=300)

    def test_a_server_timeout_set_after_connecting_outlives_a_client_timeout(self) -> None:
        client = self.connect()
        client.factory.server_timeout = 60.0
        client.timeout = 300
        self.assertLimits(client, server=60, call=300)


class TestThreadedVNCClientProxy(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(
            api.reactor, "callFromThread", lambda f, *args, **kwargs: f(*args, **kwargs)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def proxy(self, factory: Any) -> Any:
        return _Proxy(factory, timeout=0.01)

    def connected(self) -> tuple[api.ThreadedVNCClientProxy, VNCDoToolClient]:
        protocol = VNCDoToolClient()
        factory = protocol.factory = VNCDoToolFactory()
        protocol.transport = mock.Mock()
        client = api.ThreadedVNCClientProxy(factory, timeout=5)
        with mock.patch.object(api, "factory_connect"):
            client.connect("vnchost")
        factory.clientConnectionMade(protocol)
        return client, protocol

    def test_a_command_reaches_the_override_on_the_factorys_client(self) -> None:
        class Client(VNCDoToolClient):
            captureRegion = mock.Mock()

        factory = VNCDoToolFactory()
        factory.protocol = Client
        protocol = Client()
        factory.deferred.callback(protocol)

        self.proxy(factory).captureRegion("a.png", 1, 2, w=3, h=4)

        Client.captureRegion.assert_called_once_with(protocol, "a.png", 1, 2, w=3, h=4)

    def test_renderRegion_returns_the_region_asked_for(self) -> None:
        factory = VNCDoToolFactory()
        protocol = VNCDoToolClient()
        protocol.factory = factory
        protocol.screen = Image.radial_gradient("L").convert("RGB")
        factory.deferred.callback(protocol)

        region = self.proxy(factory).renderRegion(10, 20, 30, 40)

        self.assertEqual(region.tobytes(), protocol.screen.crop((10, 20, 40, 60)).tobytes())

    def test_a_timed_out_call_does_not_answer_the_next_one(self) -> None:
        protocol = _Protocol()
        client = self.proxy(_Factory(protocol))

        with self.assertRaises(TimeoutError):
            client.slow()
        protocol.pending[0].callback(protocol)

        self.assertEqual(client.fast(), "fast")

    def test_a_call_from_another_thread_waits_for_the_running_one(self) -> None:
        protocol = _Protocol()
        factory = _Factory(protocol)
        running = threading.Event()

        def callFromThread(f: Any, *args: Any) -> None:
            f(*args)
            running.set()

        with mock.patch.object(api.reactor, "callFromThread", callFromThread):
            thread = threading.Thread(target=_Proxy(factory, timeout=5).slow)  # type: ignore[arg-type]
            thread.start()
            self.assertTrue(running.wait(5))

            with self.assertRaises(TimeoutError):
                self.proxy(factory).fast()

            protocol.pending[0].callback(protocol)
            thread.join(5)

        self.assertEqual(self.proxy(factory).fast(), "fast")

    def test_an_async_command_returns_its_result(self) -> None:
        client = self.proxy(_Factory(_Protocol()))

        self.assertEqual(client.coroutine(callback="done"), "done")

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

    def test_a_timed_out_call_that_finishes_with_something_else_leaves_the_next_call_on_the_client(
        self,
    ) -> None:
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

    def test_disconnect_after_the_server_dropped_does_not_wait(self) -> None:
        client, protocol = self.connected()
        protocol.connectionLost()

        with mock.patch("threading.Event.wait", autospec=True) as wait:
            client.disconnect()

        self.assertTrue(wait.call_args.args[0].is_set())

    def test_disconnect_waits_no_longer_than_the_server_timeout(self) -> None:
        client, _ = self.connected()
        client.timeout = None
        client.factory.server_timeout = 2

        with mock.patch("threading.Event.wait") as wait:
            client.disconnect()

        wait.assert_called_once_with(timeout=2)

    def test_a_call_after_disconnect_raises_ConnectionLostError(self) -> None:
        client, protocol = self.connected()
        protocol.transport.loseConnection.side_effect = protocol.connectionLost
        client.disconnect()

        with self.assertRaises(ConnectionLostError):
            client.keyPress("a")

    def test_an_attribute_before_the_connection_says_so(self) -> None:
        client = self.proxy(_Factory(_Protocol()))

        with self.assertRaisesRegex(AttributeError, "not connected yet"):
            client.screen

    def test_attributes_are_read_from_the_connected_client(self) -> None:
        protocol = VNCDoToolClient()
        protocol.name, protocol.width, protocol.height = b"desktop", 800, 600
        protocol.screen = Image.new("RGB", (800, 600))
        client = self.proxy(_Factory(protocol))
        with mock.patch.object(api, "factory_connect"):
            client.connect("vnchost")

        self.assertEqual((client.name, client.width, client.height), (b"desktop", 800, 600))
        self.assertIs(client.screen, protocol.screen)
