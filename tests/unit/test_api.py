import unittest
from unittest import mock

from twisted.internet.defer import Deferred, fail, succeed

from vncdotool import api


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

    def test_a_timed_out_call_does_not_answer_the_next_one(self) -> None:
        protocol = _Protocol()
        client = api.ThreadedVNCClientProxy(_Factory(protocol), timeout=0.01)

        with self.assertRaises(TimeoutError):
            client.slow()
        protocol.pending[0].callback(protocol)

        self.assertEqual(client.fast(), "fast")

    def test_a_call_returning_something_else_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = api.ThreadedVNCClientProxy(_Factory(protocol), timeout=0.01)

        self.assertEqual(client.fast(), "fast")

        self.assertIs(client.whoami(), protocol)

    def test_a_failed_call_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = api.ThreadedVNCClientProxy(_Factory(protocol), timeout=0.01)

        with self.assertRaises(ValueError):
            client.fail()

        self.assertIs(client.whoami(), protocol)

    def test_a_timed_out_call_that_finishes_with_something_else_leaves_the_next_call_on_the_client(self) -> None:
        protocol = _Protocol()
        client = api.ThreadedVNCClientProxy(_Factory(protocol), timeout=0.01)

        with self.assertRaises(TimeoutError):
            client.slow()
        protocol.pending[0].callback("late")

        self.assertIs(client.whoami(), protocol)

    def test_every_call_raises_when_the_connection_failed(self) -> None:
        factory = _Factory(_Protocol())
        factory.deferred = fail(ConnectionRefusedError("refused"))
        self.addCleanup(factory.deferred.addErrback, lambda _: None)
        client = api.ThreadedVNCClientProxy(factory, timeout=0.01)

        for _ in range(2):
            with self.assertRaises(ConnectionRefusedError):
                client.fast()
