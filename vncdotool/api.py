"""Helpers to allow vncdotool to be intergrated into other applications.

.. warning::
    EXPERIMENTAL.
    This feature is under development, your help testing and debugging is appreciated.
"""

from __future__ import annotations

import functools
import logging
import queue
import socket
import sys
import threading
from fractions import Fraction
from types import TracebackType
from typing import Any, Callable, Concatenate, ParamSpec, TypeVar, overload

from PIL import Image
from twisted.internet import reactor
from twisted.internet.defer import Deferred, maybeDeferred
from twisted.internet.interfaces import IReactorThreads
from twisted.python.failure import Failure
from twisted.python.log import PythonLoggingObserver

from . import websocket
from .address import parse_server, split_vnc_url
from .client import TClient, VNCDoToolClient, VNCDoToolFactory, factory_connect
from .const import Screen
from .cursor import CursorMode

Image.preinit()
Image.init()

P = ParamSpec("P")
TProxy = TypeVar("TProxy", bound="ThreadedVNCClientProxy")

__all__ = ["shutdown", "connect", "blocking", "ProxyTimeoutError"]

log = logging.getLogger(__name__)

_THREAD: threading.Thread | None = None


class ProxyTimeoutError(TimeoutError):
    pass


def shutdown() -> None:
    """Shutdown background thread running Twisted reactor."""
    if not reactor.running:
        return

    IReactorThreads(reactor).callFromThread(reactor.stop)
    global _THREAD
    if _THREAD is not None:
        _THREAD.join()
        _THREAD = None


def blocking(
    command: Callable[Concatenate[Any, P], object],
) -> Callable[Concatenate[ThreadedVNCClientProxy, P], None]:
    @functools.wraps(command)
    def call(self: ThreadedVNCClientProxy, /, *args: P.args, **kwargs: P.kwargs) -> None:
        return self._call(command.__name__, *args, **kwargs)

    return call


class ThreadedVNCClientProxy:
    pause = blocking(VNCDoToolClient.pause)
    keyPress = blocking(VNCDoToolClient.keyPress)
    keyDown = blocking(VNCDoToolClient.keyDown)
    keyUp = blocking(VNCDoToolClient.keyUp)
    typeSecret = blocking(VNCDoToolClient.typeSecret)
    paste = blocking(VNCDoToolClient.paste)
    mouseMove = blocking(VNCDoToolClient.mouseMove)
    mouseDown = blocking(VNCDoToolClient.mouseDown)
    mouseUp = blocking(VNCDoToolClient.mouseUp)
    mousePress = blocking(VNCDoToolClient.mousePress)
    mouseScroll = blocking(VNCDoToolClient.mouseScroll)
    mouseDrag = blocking(VNCDoToolClient.mouseDrag)
    refreshScreen = blocking(VNCDoToolClient.refreshScreen)
    captureScreen = blocking(VNCDoToolClient.captureScreen)
    captureRegion = blocking(VNCDoToolClient.captureRegion)
    expectScreen = blocking(VNCDoToolClient.expectScreen)
    expectRegion = blocking(VNCDoToolClient.expectRegion)
    stableScreen = blocking(VNCDoToolClient.stableScreen)
    stableRegion = blocking(VNCDoToolClient.stableRegion)
    resizeScreen = blocking(VNCDoToolClient.resizeScreen)

    @property
    def _client(self) -> VNCDoToolClient:
        if self.protocol is None:
            raise AttributeError("not connected yet: pause(0) waits for the connection")
        return self.protocol

    @property
    def name(self) -> bytes:
        return self._client.name

    @property
    def width(self) -> int:
        return self._client.width

    @property
    def height(self) -> int:
        return self._client.height

    @property
    def x(self) -> int:
        return self._client.x

    @property
    def y(self) -> int:
        return self._client.y

    @property
    def buttons(self) -> int:
        return self._client.buttons

    @property
    def pointer(self) -> tuple[int, int]:
        return self._client.pointer

    @property
    def screen(self) -> Image.Image | None:
        return self._client.screen

    @property
    def screens(self) -> tuple[Screen, ...]:
        return self._client.screens

    @property
    def scale_factor(self) -> Fraction:
        return self._client.scale_factor

    @property
    def captured_size(self) -> tuple[int, int] | None:
        return self._client.captured_size

    def renderScreen(self) -> Image.Image:
        return self._call("renderScreen")

    def renderRegion(self, x: int, y: int, w: int, h: int) -> Image.Image:
        return self._call("renderRegion", x, y, w, h)

    def __init__(self, factory: VNCDoToolFactory, timeout: float | None = 60 * 60) -> None:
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

        def disconnector(_: Any) -> VNCDoToolClient | None:
            if self.protocol is None:
                event.set()
            else:
                self.factory.disconnected.addCallback(lambda _: event.set())
                self.protocol.transport.loseConnection()
            return self.protocol

        IReactorThreads(reactor).callFromThread(self.factory.deferred.addBoth, disconnector)
        event.wait(timeout=self.timeout)

    def _call(self, attr: str, /, *args: Any, **kwargs: Any) -> Any:
        method = getattr(self.factory.protocol, attr)
        results: queue.Queue[Any] = queue.Queue()
        running: list[Deferred[VNCDoToolClient]] = []
        abandoned = threading.Event()

        def threaded_call(
            protocol: VNCDoToolClient, *args: Any, **kwargs: Any
        ) -> Deferred[VNCDoToolClient] | VNCDoToolClient:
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

        def errback_not_connected(reason: Failure, *args: Any, **kwargs: Any) -> Failure:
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
            raise ProxyTimeoutError(
                f"{attr}: no response within {self.timeout:g}s; the call was cancelled"
            )

        if isinstance(result, Failure):
            result.raiseException()

        return result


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
@overload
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

    You may then call the commands of :py:class:`ThreadedVNCClientProxy` on client from
    your application code.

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

    server, url_username, url_password = split_vnc_url(server)
    if username is None:
        username = url_username
    if password is None:
        password = url_password

    if username is not None:
        factory.username = username

    if password is not None:
        factory.password = password

    # ThreadedVNCClientProxy has no `cursor`, so setting this on the returned
    # client assigns a dead attribute on the proxy and returns. It has to be
    # set here or not at all.
    #
    # CursorMode(cursor) is a no-op on an existing member and a lookup on a
    # plain string ('local', not just CursorMode.LOCAL). Without it, a bare
    # string here would fail every `is`/`is not` check in client.py -- for
    # 'local' and 'server' that's silently wrong rather than a raised error,
    # since 'none' happens to come out the same way by coincidence.
    factory.cursor = CursorMode(cursor)

    family, host, port = parse_server(server)
    client = proxy(factory, timeout)
    client.connect(host, port=port, family=family)

    return client
