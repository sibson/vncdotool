""" Helpers to allow vncdotool to be intergrated into other applications.

.. warning::
    EXPERIMENTAL.
    This feature is under development, your help testing and debugging is appreciated.
"""

from __future__ import annotations

import logging
import os
import queue
import socket
import sys
import threading
from types import TracebackType
from typing import Any, TypeVar, overload

from twisted.internet import reactor
from twisted.internet.defer import Deferred, maybeDeferred
from twisted.internet.interfaces import IReactorThreads
from twisted.python.failure import Failure
from twisted.python.log import PythonLoggingObserver

from . import command, websocket
from .client import TClient, VNCDoToolClient, VNCDoToolFactory, factory_connect
from .cursor import CursorMode

try:
    from PIL import Image
except ImportError:
    pass
else:
    Image.preinit()
    Image.init()

V = TypeVar("V")
TProxy = TypeVar("TProxy", bound="ThreadedVNCClientProxy")

__all__ = ["shutdown", "connect", "ProxyTimeoutError"]

log = logging.getLogger(__name__)

_THREAD: threading.Thread | None = None


class ProxyTimeoutError(TimeoutError):
    pass


def _reset_reactor_in_child() -> None:
    # fork() copies the reactor but not the thread running it, so the child
    # sees ``reactor.running`` and never starts a thread; every call it makes
    # waits on a reactor nothing is driving. Build a fresh one in place so the
    # child's first connect() starts its own thread.
    global _THREAD
    if _THREAD is None:
        return
    _THREAD = None
    reactor.threadpool = None  # type: ignore[attr-defined]
    reactor._threadpoolStartupID = None  # type: ignore[attr-defined]
    reactor.threadpoolShutdownID = None  # type: ignore[attr-defined]
    type(reactor).__init__(reactor)  # type: ignore[call-arg]


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_reactor_in_child)


def shutdown() -> None:
    """Shutdown background thread running Twisted reactor."""
    if not reactor.running:
        return

    IReactorThreads(reactor).callFromThread(reactor.stop)
    global _THREAD
    if _THREAD is not None:
        _THREAD.join()
        _THREAD = None


class ThreadedVNCClientProxy:
    def __init__(
        self, factory: VNCDoToolFactory, timeout: float | None = 60 * 60
    ) -> None:
        self.factory = factory
        self.timeout = timeout
        self.protocol: VNCDoToolClient | None = None

    def __enter__(self: TProxy) -> TProxy:
        return self

    def __exit__(self, *_: Any) -> None:
        self.disconnect()

    def connect(
        self,
        host: str,
        port: int = 5900,
        family: websocket.AddressFamily = socket.AF_INET,
    ) -> None:
        def capture_protocol(protocol: TClient) -> TClient:
            self.protocol = protocol
            return protocol

        self.factory.deferred.addCallback(capture_protocol)
        IReactorThreads(reactor).callFromThread(factory_connect, self.factory, host, port, family)

    def disconnect(self) -> None:
        event = threading.Event()

        def on_disconnected(reason: Any) -> None:
            event.set()

        def disconnector(_: Any) -> None:
            if self.protocol is None:
                event.set()
                return
            self.factory._disconnect_callbacks.append(on_disconnected)
            self.protocol.transport.loseConnection()

        IReactorThreads(reactor).callFromThread(self.factory.deferred.addBoth, disconnector)
        event.wait(timeout=self.timeout)

    def __getattr__(self, attr: str) -> Any:
        method = getattr(self.factory.protocol, attr)
        if not callable(method):
            return getattr(self.protocol, attr)

        def callable_threaded_proxy(*args: Any, **kwargs: Any) -> Any:
            results: queue.Queue[Any] = queue.Queue()
            running: list[Deferred] = []
            abandoned = threading.Event()

            def threaded_call(
                protocol: VNCDoToolClient, *args: Any, **kwargs: Any
            ) -> Deferred | VNCDoToolClient:
                def deliver(result: Any) -> VNCDoToolClient:
                    results.put(result)
                    return protocol

                if abandoned.is_set():
                    return protocol
                d = maybeDeferred(method, protocol, *args, **kwargs).addBoth(deliver)
                running.append(d)
                return d

            def abandon() -> None:
                abandoned.set()
                for d in running:
                    d.cancel()

            def errback_not_connected(
                reason: Failure, *args: Any, **kwargs: Any
            ) -> Failure:
                results.put(reason)
                return reason

            IReactorThreads(reactor).callFromThread(
                self.factory.deferred.addCallbacks,  # ensure we're connected
                threaded_call,
                errback_not_connected,
                args,
                kwargs,
            )
            try:
                result = results.get(timeout=self.timeout)
            except queue.Empty:
                IReactorThreads(reactor).callFromThread(abandon)
                raise ProxyTimeoutError(f"{attr}: no response within {self.timeout:g}s; the call was cancelled")

            if isinstance(result, Failure):
                result.raiseException()

            return result

        return callable_threaded_proxy

    def __dir__(self) -> list[str]:
        return dir(self.__class__) + dir(self.factory.protocol)


@overload
def connect(
    server: str,
    password: str | None = ...,
    factory_class: type[VNCDoToolFactory] = ...,
    *,
    timeout: float | None = ...,
    username: str | None = ...,
    cursor: CursorMode | str = ...,
) -> ThreadedVNCClientProxy: ...
@overload  # noqa: E302
def connect(
    server: str,
    password: str | None = ...,
    factory_class: type[VNCDoToolFactory] = ...,
    proxy: type[TProxy] = ...,
    timeout: float | None = ...,
    username: str | None = ...,
    cursor: CursorMode | str = ...,
) -> TProxy: ...


def connect(
    server: str,
    password: str | None = None,
    factory_class: type[VNCDoToolFactory] = VNCDoToolFactory,
    proxy: type[ThreadedVNCClientProxy] = ThreadedVNCClientProxy,
    timeout: float | None = None,
    username: str | None = None,
    cursor: CursorMode | str = CursorMode.OMIT,
) -> ThreadedVNCClientProxy:
    """Connect to a VNCServer and return a Client instance that is usable
    in the main thread of non-Twisted Python Applications,

    >>> from vncdotool import api
    >>> with api.connect('host') as client
    >>>     client.keyPress('c')

    You may then call any regular :py:class:`VNCDoToolClient` method on client from your
    application code.

    If you are using a GUI toolkit or other major async library please read
    `Choosing a Reactor and GUI Toolkit Integration
    <https://docs.twistedmatrix.com/en/stable/core/howto/choosing-reactor.html>`_
    for a better method of intergrating vncdotool.
    """
    if not reactor.running:
        # ensure we kill reactor threads before trying to exit due to an Exception
        sys_excepthook = sys.excepthook

        def ensure_reactor_stopped(
            etype: type[BaseException],
            value: BaseException,
            traceback: TracebackType | None,
        ) -> None:
            shutdown()
            sys_excepthook(etype, value, traceback)

        sys.excepthook = ensure_reactor_stopped

        global _THREAD
        _THREAD = threading.Thread(
            target=reactor.run,
            name="Twisted",
            kwargs={"installSignalHandlers": False},
        )
        _THREAD.daemon = True
        _THREAD.name = "Twisted Reactor"
        _THREAD.start()

        observer = PythonLoggingObserver()
        observer.start()

    factory = factory_class()

    if username is not None:
        factory.username = username

    if password is not None:
        factory.password = password

    # ThreadedVNCClientProxy defines __getattr__ but no __setattr__, so
    # setting this on the returned client assigns a dead attribute on the
    # proxy and returns. It has to be set here or not at all.
    #
    # CursorMode(cursor) is a no-op on an existing member and a lookup on a
    # plain string ('local', not just CursorMode.LOCAL). Without it, a bare
    # string here would fail every `is`/`is not` check in client.py -- for
    # 'local' and 'server' that's silently wrong rather than a raised error,
    # since 'none' happens to come out the same way by coincidence.
    factory.cursor = CursorMode(cursor)

    family, host, port = command.parse_server(server)
    client = proxy(factory, timeout)
    client.connect(host, port=port, family=family)

    return client


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    server = sys.argv[1]
    password = sys.argv[2]
    client1 = connect(server, password)
    client2 = connect(server, password)

    client1.captureScreen("screenshot.png")

    for key in "username":
        client2.keyPress(key)

    for key in "passw0rd":
        client1.keyPress(key)

    client1.disconnect()
    client2.disconnect()
    shutdown()
