import threading
import unittest
from unittest import mock

from twisted.internet.defer import Deferred, fail, succeed

from vncdotool import api
from vncdotool.client import ConnectionLostError, VNCDoToolClient, VNCDoToolFactory


class _Protocol:
    screen: object = None

    def __init__(self) -> None:
        self.pending: list[Deferred] = []
        self.started = threading.Event()

    def slow(self) -> Deferred:
        d: Deferred = Deferred()
        self.pending.append(d)
        self.started.set()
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

    def test_a_call_from_another_thread_waits_for_the_running_one(self) -> None:
        protocol = _Protocol()
        factory = _Factory(protocol)
        patient = api.ThreadedVNCClientProxy(factory, timeout=5)  # type: ignore[arg-type]
        thread = threading.Thread(target=patient.slow)
        thread.start()
        self.assertTrue(protocol.started.wait(5))

        with self.assertRaises(TimeoutError):
            self.proxy(factory).fast()

        protocol.pending[0].callback(protocol)
        thread.join(5)
        self.assertEqual(patient.fast(), "fast")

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

    def test_disconnect_after_the_server_dropped_does_not_wait(self) -> None:
        protocol = VNCDoToolClient()
        factory = protocol.factory = VNCDoToolFactory()
        protocol.transport = mock.Mock()
        client = api.ThreadedVNCClientProxy(factory, timeout=5)
        with mock.patch.object(api, "factory_connect"):
            client.connect("vnchost")
        factory.clientConnectionMade(protocol)
        protocol.connectionLost()

        with mock.patch("threading.Event.wait", autospec=True) as wait:
            client.disconnect()

        self.assertTrue(wait.call_args.args[0].is_set())

    def test_a_call_after_disconnect_raises_ConnectionLostError(self) -> None:
        protocol = VNCDoToolClient()
        factory = protocol.factory = VNCDoToolFactory()
        protocol.transport = mock.Mock()
        protocol.transport.loseConnection.side_effect = protocol.connectionLost
        client = api.ThreadedVNCClientProxy(factory, timeout=5)
        with mock.patch.object(api, "factory_connect"):
            client.connect("vnchost")
        factory.clientConnectionMade(protocol)
        client.disconnect()

        with self.assertRaises(ConnectionLostError):
            client.keyPress("a")

    def test_an_attribute_is_read_from_the_connected_client(self) -> None:
        protocol = _Protocol()
        protocol.screen = "screen"
        client = self.proxy(_Factory(protocol))
        with mock.patch.object(api, "factory_connect"):
            client.connect("vnchost")

        self.assertEqual(client.screen, "screen")
