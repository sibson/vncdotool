"""
Twisted based VNC client protocol and factory.
"""
# (c) 2010-2024 Marc Sibson
#
# MIT License

from __future__ import annotations

import logging
import socket
import time
from functools import partial
from pathlib import Path
from struct import pack
from typing import IO, Any, Callable, Generator, Iterable, NoReturn, Sequence, TypeVar, Union, cast

from twisted.internet import reactor
from twisted.internet.defer import Deferred, inlineCallbacks, returnValue, succeed
from twisted.internet.endpoints import HostnameEndpoint, UNIXClientEndpoint
from twisted.internet.interfaces import IAddress, IConnector, ITCPTransport, ITransport
from twisted.internet.protocol import connectionDone
from twisted.python.failure import Failure
from zope.interface import implementer

from . import decoders, pixelformat, rfb, websocket
from .const import JPEG_QUALITY_ENCODINGS
from .cursor import CursorMode
from .keys import KEYMAP  # noqa: F401
from .keys import TYPED_KEY_NAMES, Keyboard, MacKeyboard
from .security import SecurityError

TClient = TypeVar("TClient", bound="VNCDoToolClient")
TScaledClient = TypeVar("TScaledClient", bound="VNCDoToolScaledClient")
TFile = Union[str, Path, IO[bytes]]
ScaleDown = Union[int, tuple[int, int]]
SCALE_FACTOR_STAMP = "vncdotool-scale-factor"

log = logging.getLogger(__name__)

# Enable using vncdotool without PIL. Of course capture and expect
# won't work but at least we can still offer key, type, press and
# move.
try:
    from PIL import Image, PngImagePlugin

    from . import imagematch
except ImportError:
    class _RuntimeImportError:
        def __getattr__(self, _: str) -> Any:
            raise ImportError("PIL")

    Image = _RuntimeImportError()  # type: ignore[assignment]
    imagematch = _RuntimeImportError()  # type: ignore[assignment]
    PngImagePlugin = _RuntimeImportError()  # type: ignore[assignment]
    PIL = _RuntimeImportError()

SCROLL_BUTTONS = {"up": 4, "down": 5, "left": 6, "right": 7}
DRAG_STEPS = 10
DRAG_STEP_PAUSE = 0.02

APPLE_SCREEN_SHARING_VERSION = (3, 889)
APPLE_INPUT_WAIT_SECONDS = 3.0


class VNCDoException(Exception):
    pass


class AuthenticationError(VNCDoException):
    """VNC Server requires Authentication"""


class ProtocolError(VNCDoException):
    """VNC Server sent something we cannot handle"""


class RegionError(VNCDoException):
    """A region to compare or capture is not on the screen"""


class ScaleError(VNCDoException):
    pass


class DesktopResizeError(VNCDoException):
    """A server would not resize its desktop, or never said whether it had"""


class ConnectionLostError(VNCDoException):
    """The connection dropped before a command was sent, or while it was
    still waiting on the server"""


class _StableWatch:
    """Bookkeeping for one :meth:`VNCDoToolClient.stableScreen` call.

    Waits for a trailing window of ``seconds`` in which no framebuffer update
    moved the screen further than ``fuzz`` since the last change, a blinking
    text cursor aside.
    """

    LARGEST_CURSOR_IN_PIXELS = (32, 64)

    def __init__(
        self,
        client: "VNCDoToolClient",
        seconds: float,
        fuzz: int,
        blur: int,
        render: Callable[[], Image.Image],
    ) -> None:
        self.client = client
        self.seconds = seconds
        self.fuzz = fuzz
        self.blur = blur
        self.render = render
        self.baseline: Image.Image | None = None
        self.before_baseline: Image.Image | None = None
        self.settled: Deferred = Deferred(client._cancelRefresh)
        self.timer: Any = None

    def start(self) -> Deferred:
        if self.client.screen is not None:
            self.baseline = self.render()
            self._request(incremental=True)
            self._restart()
        else:
            # Nothing to compare against yet; ask for the whole screen and
            # start the window once a frame has arrived.
            self._request(incremental=False)
        return self.settled

    def _request(self, incremental: bool) -> None:
        self.client.refreshScreen(incremental).addCallbacks(self._update, self._disconnected)

    def _disconnected(self, failure: Failure) -> None:
        if self.settled.called:
            return
        if self.timer is not None and self.timer.active():
            self.timer.cancel()
        self.settled.errback(failure)

    def _update(self, _: object) -> None:
        if self.settled.called:
            return
        frame = self.render()
        if self.baseline is None:
            self.baseline = frame
            self._restart()
        else:
            changed = self._changedBox(self.baseline, frame)
            if changed:
                if self._contentChanged(changed, self.baseline, frame):
                    self._restart()
                self.before_baseline, self.baseline = self.baseline, frame
        self._request(incremental=True)

    def _changedBox(self, old: Image.Image, new: Image.Image) -> imagematch.Box | None:
        return imagematch.changed_box(new, old, self.fuzz, self.blur)

    def _contentChanged(self, box: imagematch.Box, old: Image.Image, new: Image.Image) -> bool:
        width, height = box[2] - box[0], box[3] - box[1]
        max_width, max_height = self.LARGEST_CURSOR_IN_PIXELS
        if self.before_baseline is None or width > max_width or height > max_height:
            return True
        fading_bar = height >= 3 * width
        if fading_bar:
            return self._changedBox(self.before_baseline, old) != box
        return bool(self._changedBox(self.before_baseline, new))

    def _restart(self) -> None:
        if self.timer is not None and self.timer.active():
            self.timer.reset(self.seconds)
        else:
            self.timer = reactor.callLater(self.seconds, self._settle)

    def _settle(self) -> None:
        self.settled.callback(self.client)


class _FullScreenReceived:
    """RFC 6143 section 7.5.3 has the server answer a non-incremental
    FramebufferUpdateRequest with the entire requested area, across as many
    FramebufferUpdate messages as it likes.
    """

    def __init__(self, width: int, height: int) -> None:
        self.painted = False
        self.requests = 1
        self.remaining = Image.new("1", (width, height), 1)
        self._unpainted_at_last_request = self._unpainted()

    @classmethod
    def awaiting(cls, width: int, height: int) -> "_FullScreenReceived":
        """For a non-incremental refresh, which is promised the whole area."""
        return cls(width, height)

    @classmethod
    def satisfied(cls) -> "_FullScreenReceived":
        """For an incremental refresh, which is promised no area."""
        return cls(0, 0)

    def _unpainted(self) -> int:
        return sum(self.remaining.histogram()[1:])

    def retry(self) -> bool:
        """Whether the server is worth asking again, counting this attempt."""
        if self.painted:
            unpainted = self._unpainted()
            if unpainted >= self._unpainted_at_last_request:
                return False
            self._unpainted_at_last_request = unpainted
        self.requests += 1
        return True

    def paintRect(self, x: int, y: int, width: int, height: int) -> None:
        self.painted = True
        # Image.paste clips a box that runs off the mask.
        self.remaining.paste(0, (x, y, x + width, y + height))

    @property
    def complete(self) -> bool:
        return self.remaining.getbbox() is None

    @property
    def pending(self) -> bool:
        """Whether a non-incremental refresh is still riding on this."""
        return self.remaining.size != (0, 0)

    def __str__(self) -> str:
        width, height = self.remaining.size
        return (
            f"the server left {self._unpainted()} of the {width}x{height} "
            f"framebuffer unpainted after {self.requests} full-screen update "
            f"requests; capturing it as black"
        )


class _PendingRefresh:
    def __init__(self, received: _FullScreenReceived, canceller: Callable[[Deferred], None]) -> None:
        self.deferred: Deferred = Deferred(canceller)
        self.received = received


class _PendingResize:
    """Bookkeeping for one in-flight `resizeScreen` call.

    `target` is cleared once SetDesktopSize is actually sent, so it also
    marks whether a repeated server-reason advertisement needs a resend.
    """

    def __init__(self, target: tuple[int, int], canceller: Callable[[Deferred], None]) -> None:
        self.deferred: Deferred = Deferred(canceller)
        self.target: tuple[int, int] | None = target


@implementer(ITransport)
class _ClosedTransport:
    def __init__(self, transport: Any) -> None:
        self._transport = transport

    def write(self, data: bytes) -> None:
        raise ConnectionLostError("connection lost before sending to the server")

    def writeSequence(self, data: Iterable[bytes]) -> None:
        self.write(b"".join(data))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._transport, name)


def _past(window: float, timeout: float | None) -> float | None:
    return None if timeout is None else window + timeout


class VNCDoToolClient(rfb.RFBClient):
    requested_encodings: list[rfb.Encoding] | None = None
    requested_pixel_format: rfb.PixelFormat | None = None
    requested_jpeg_quality: int | None = None
    fuzz: int | None = None
    blur: int = 0
    x = 0
    y = 0
    buttons = 0
    screen: Image.Image | None = None
    _image_mode = pixelformat.raw_mode(rfb.PixelFormat())
    _raw_mode_format: rfb.PixelFormat | None = None
    _raw_mode = ""
    _refresh: _PendingRefresh | None = None

    cursor: Image.Image | None = None
    cmask: Image.Image | None = None

    captured_size: tuple[int, int] | None = None

    screens: tuple[rfb.Screen, ...] = ()
    _resize: _PendingResize | None = None
    _saw_extended_desktop_size: bool = False
    _keyboard = Keyboard()

    SPECIAL_KEYS_US = '~!@#$%^&*()_+{}|:"<>?'
    MAX_DESKTOP_SIZE = 0x10000

    # A server can report a pointer position from before the move it has
    # already acted on. How long one is given to catch up before its reports
    # are believed again.
    POINTER_POS_SETTLE = 1.0
    _moved_at: float | None = None
    _pointer_waits: tuple[Deferred, ...] = ()

    def connectionMade(self) -> None:
        super().connectionMade()

        if isinstance(self.transport, ITCPTransport):
            self.transport.setTcpNoDelay(True)

    def connectionLost(self, reason: Failure = connectionDone) -> None:
        super().connectionLost(reason)
        self.transport = _ClosedTransport(self.transport)
        if self._resize is not None:
            self._resizeFailed("connection lost before the server answered")
        if self._refresh is not None:
            refresh, self._refresh = self._refresh, None
            refresh.deferred.errback(Failure(ConnectionLostError("connection lost while waiting for a screen update")))
        waits, self._pointer_waits = self._pointer_waits, ()
        for wait in waits:
            wait.errback(Failure(ConnectionLostError("connection lost while waiting for a screen update")))
        self.factory.clientConnectionLost(self, reason)

    def _forceCaps(self, key: str) -> str:
        if self.factory.force_caps and len(key) == 1:
            if key.isupper() or key in self.SPECIAL_KEYS_US:
                return "shift-" + key
        return key

    def pause(self, duration: float) -> Deferred:
        d: Deferred = Deferred()
        reactor.callLater(duration, d.callback, self)
        return d

    def keyPress(self, key: str) -> Deferred:
        """Send a key press to the server

        :param key: a character, a name from :const:`KEY_NAMES`, or several joined by - or +.
        """
        keys = self._keyboard.decode(self._forceCaps(key))
        log.debug("keyPress %s", keys)
        self._press(keys)
        return succeed(self)

    def _press(self, keys: list[int]) -> None:
        for k in keys:
            self.keyEvent(k, down=True)
        for k in reversed(keys):
            self.keyEvent(k, down=False)

    def typeSecret(self, text: str, delay: float = 0.0) -> Deferred:
        presses = [
            self._keyboard.decode(self._forceCaps(TYPED_KEY_NAMES.get(char, char)))
            for char in text if char != "\r"
        ]
        if not delay:
            for keys in presses:
                self._press(keys)
            return succeed(self)
        typed: Deferred = succeed(None)
        for index, keys in enumerate(presses):
            if index:
                typed.addCallback(lambda _: self.pause(delay))
            typed.addCallback(lambda _, pressed: self._press(pressed), keys)
        return typed.addCallback(lambda _: self)

    def keyDown(self, key: str) -> Deferred:
        keys = self._keyboard.hold(self._forceCaps(key))
        log.debug("keyDown %s", keys)
        for k in keys:
            self.keyEvent(k, down=True)

        return succeed(self)

    def keyUp(self, key: str) -> Deferred:
        keys = self._keyboard.release(self._forceCaps(key))
        log.debug("keyUp %s", keys)
        for k in keys:
            self.keyEvent(k, down=False)

        return succeed(self)

    def mousePress(self, button: int, timeout: float | None = None) -> Deferred:
        """Send a mouse click at the pointer's position

        :param button: [1-n]
        :param timeout: fail with :class:`TimeoutError` if the server has not
            sent a first screen update, which may say where the pointer is,
            within this many seconds.
        """
        log.debug("mousePress %s", button)
        mask = self._buttonMask(button)
        return self._afterPointerUpdate(partial(self._click, mask), timeout)

    def mouseScroll(
        self, direction: str, amount: int = 1, timeout: float | None = None
    ) -> Deferred:
        log.debug("mouseScroll %s %d", direction, amount)
        mask = self._buttonMask(SCROLL_BUTTONS[direction])
        return self._afterPointerUpdate(partial(self._click, mask, amount), timeout)

    def mouseDown(self, button: int, timeout: float | None = None) -> Deferred:
        """Send a mouse button down at the pointer's position

        :param button: [1-n]
        :param timeout: as for :meth:`mousePress`.
        """
        log.debug("mouseDown %s", button)
        mask = self._buttonMask(button)
        return self._afterPointerUpdate(partial(self._setButtons, mask, True), timeout)

    def mouseUp(self, button: int, timeout: float | None = None) -> Deferred:
        """Send mouse button released at the pointer's position

        :param button: [1-n]
        :param timeout: as for :meth:`mousePress`.
        """
        log.debug("mouseUp %s", button)
        mask = self._buttonMask(button)
        return self._afterPointerUpdate(partial(self._setButtons, mask, False), timeout)

    def _afterPointerUpdate(self, act: Callable[[], None], timeout: float | None) -> Deferred:
        if not self._needsPointerUpdate():
            act()
            return succeed(self)

        def updated(_: object) -> VNCDoToolClient:
            act()
            return self

        return self._pointerUpdate(timeout).addCallback(updated)

    def _needsPointerUpdate(self) -> bool:
        return (
            self._moved_at is None
            and self.screen is None
            and self.factory.cursor is not CursorMode.SERVER
        )

    def _pointerUpdate(self, timeout: float | None) -> Deferred:
        if self._refresh is None:
            self.refreshScreen().addErrback(lambda _: None)
        updated: Deferred = Deferred()
        self._pointer_waits += (updated,)
        return self._withTimeout(updated, timeout, "pointer position: no screen update")

    def _click(self, mask: int, count: int = 1) -> None:
        for _ in range(count):
            self._setButtons(mask, True)
            self._setButtons(mask, False)

    def _setButtons(self, mask: int, down: bool) -> None:
        if down:
            self.buttons |= mask
        else:
            self.buttons &= ~mask
        self.pointerEvent(self.x, self.y, buttonmask=self.buttons)

    @staticmethod
    def _buttonMask(button: int) -> int:
        if not 1 <= button <= 8:
            raise ValueError(f"button {button}: RFB pointer buttons are 1 to 8")
        return 1 << (button - 1)

    def captureScreen(
        self, fp: TFile, incremental: bool = False, format: str | None = None, timeout: float | None = None
    ) -> Deferred:
        """Capture and save the current VNC screen display to a file.

        :param incremental: if True, only wait for regions that have changed
            since the last capture, rather than the whole screen.
        :param format: a Pillow image format; see Pillow's list of `image
            file formats <https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html>`_.
            Defaults to whatever Pillow infers from ``fp``'s file name.
        :param timeout: fail with :class:`TimeoutError` and stop waiting if no
            screen update arrives within this many seconds.
        """
        log.debug("captureScreen %s", fp)
        d = self._capture(fp, incremental, format=format)
        return self._withTimeout(d, timeout, f"capture {fp}: no screen update")

    def captureRegion(
        self, fp: TFile, x: int, y: int, w: int, h: int, incremental: bool = False, timeout: float | None = None
    ) -> Deferred:
        """Save a region of the current display to filename"""
        log.debug("captureRegion %s", fp)
        self._requireOnScreen((x, y, x + w, y + h))
        d = self._capture(fp, incremental, (x, y, x + w, y + h))
        return self._withTimeout(d, timeout, f"rcapture {fp}: no screen update")

    def refreshScreen(self, incremental: bool = False) -> Deferred:
        if incremental:
            received = _FullScreenReceived.satisfied()
        else:
            received = _FullScreenReceived.awaiting(self.width, self.height)
        self.framebufferUpdateRequest(incremental=incremental)
        refresh = self._refresh = _PendingRefresh(received, self._abandonRefresh)
        return refresh.deferred

    def _abandonRefresh(self, d: Deferred) -> None:
        if self._refresh is not None and self._refresh.deferred is d:
            self._refresh = None

    def _withTimeout(self, d: Deferred, timeout: float | None, step: str) -> Deferred:
        if timeout is None:
            return d

        def expired(_: object, after: float) -> NoReturn:
            raise TimeoutError(f"{step} within {after:g}s")

        return d.addTimeout(timeout, reactor, onTimeoutCancel=expired)

    def _capture(
        self,
        fp: TFile,
        incremental: bool,
        box: tuple[int, int, int, int] | None = None,
        format: str | None = None,
    ) -> Deferred:
        d = self.refreshScreen(incremental)
        d.addCallback(self._captureSave, fp, box, format=format)
        return d

    def _requireOnScreen(self, box: tuple[int, int, int, int]) -> None:
        """Raise unless a region to crop lies on the screen.

        ``Image.crop`` pads whatever falls outside the image with black
        rather than failing, so an off-screen region compares against black
        and captures it.
        """
        width, height = self.screen.size if self.screen else (self.width, self.height)
        if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
            raise RegionError(f"region {box} is not inside the {width}x{height} screen")

    def renderScreen(self) -> Image.Image:
        """The display as a capture or a comparison sees it.

        Returns a new image of the framebuffer as it already stands, with the
        ``--cursor local`` pointer drawn on it. Nothing is asked of the
        server; call :meth:`refreshScreen` first for anything newer than the
        last update to arrive.
        """
        return self._render()

    def renderRegion(self, x: int, y: int, w: int, h: int) -> Image.Image:
        """A region of the display, as :meth:`renderScreen` gives the whole."""
        box = (x, y, x + w, y + h)
        self._requireOnScreen(box)
        return self._render(box)

    def _render(self, box: tuple[int, int, int, int] | None = None) -> Image.Image:
        assert self.screen is not None
        rendered = self.screen.crop(box) if box else self.screen.copy()

        if self.factory.cursor is not CursorMode.LOCAL or not self.cursor:
            return rendered

        x = self.x - self.cfocus[0]
        y = self.y - self.cfocus[1]
        if box:
            x -= box[0]
            y -= box[1]
        rendered.paste(self.cursor, (x, y), self.cmask)

        return rendered

    def _captureSave(
        self: TClient,
        data: object,
        fp: TFile,
        box: tuple[int, int, int, int] | None = None,
        format: str | None = None,
    ) -> TClient:
        log.debug("captureSave %s", fp)
        if box:
            self._requireOnScreen(box)
        image = self._captureImage(box)
        self._saveImage(image, fp, format)
        self.captured_size = image.size

        return self

    def _captureImage(self, box: tuple[int, int, int, int] | None) -> Image.Image:
        return self._render(box)

    def _saveImage(self, image: Image.Image, fp: TFile, format: str | None) -> None:
        image.save(fp, format=format)

    @staticmethod
    def _shrink(image: Image.Image, scale_factor: int) -> Image.Image:
        if scale_factor == 1:
            return image
        n = scale_factor
        return image.crop((0, 0, image.width // n * n, image.height // n * n)).reduce(n)

    def _referenceScaleFactor(self, image: Image.Image) -> int:
        stamp = image.info.get(SCALE_FACTOR_STAMP, "1")
        try:
            scale_factor = int(stamp)
        except ValueError:
            scale_factor = 0
        if scale_factor < 1:
            raise ScaleError(f"reference carries an unreadable scale stamp {stamp!r}")
        return scale_factor

    def expectScreen(
        self, filename: str, fuzz: int | None = None, blur: int | None = None, timeout: float | None = None
    ) -> Deferred:
        """Wait until the display matches a target image

        :param filename: an image file to read and compare against.
        :param fuzz: how far any one pixel may sit from the target, a whole
            number from 0 (exact) to 255, as a perceived colour difference
            where 255 is the furthest apart two pixels can be. Defaults to
            what the negotiated pixel format cannot express.
        :param blur: blur both screens by this radius before comparing, which
            is what carries a match through a lossy encoding.
        :param timeout: fail with :class:`TimeoutError` and stop waiting if the
            display has not matched within this many seconds.
        """
        log.debug("expectScreen %s", filename)
        d = self._expectFramebuffer(filename, 0, 0, fuzz, blur)
        return self._withTimeout(d, timeout, f"expect {filename}: no match")

    def expectRegion(
        self, filename: str, x: int, y: int, fuzz: int | None = None, blur: int | None = None, timeout: float | None = None
    ) -> Deferred:
        """Wait until a portion of the screen matches the target image

        The region compared is defined by the box
        (x, y), (x + image.width, y + image.height)

        :param fuzz: how far any one pixel may sit from the target, a whole
            number from 0 (exact) to 255, as a perceived colour difference
            where 255 is the furthest apart two pixels can be. Defaults to
            what the negotiated pixel format cannot express.
        :param blur: blur both screens by this radius before comparing, which
            is what carries a match through a lossy encoding.
        :param timeout: fail with :class:`TimeoutError` and stop waiting if the
            region has not matched within this many seconds.
        """
        log.debug("expectRegion %s (%s, %s)", filename, x, y)
        d = self._expectFramebuffer(filename, x, y, fuzz, blur)
        return self._withTimeout(d, timeout, f"rexpect {filename}: no match")

    def stableScreen(
        self, seconds: float, fuzz: int | None = None, blur: int | None = None, timeout: float | None = None
    ) -> Deferred:
        """Wait until the display stops changing

        A blinking text cursor does not count as change.

        :param seconds: length of the trailing window during which the screen
            must not have changed.  The call takes at least this long, and
            longer whenever an update restarts the window.
        :param fuzz: how far any one pixel may drift since the last change and
            still count as unchanged, on the scale :meth:`expectScreen` takes.
            The default is 0.
        :param blur: blur both frames by this radius before comparing.
        :param timeout: fail with :class:`TimeoutError` if the screen has not
            settled this many seconds after ``seconds`` could first have elapsed.
        """
        log.debug("stableScreen %f", seconds)
        d = _StableWatch(
            self, seconds, self._stableFuzz(fuzz), self._blur(blur), self.renderScreen
        ).start()
        return self._withTimeout(d, _past(seconds, timeout), f"stable {seconds:g}: never settled")

    def stableRegion(
        self,
        seconds: float,
        x: int,
        y: int,
        w: int,
        h: int,
        fuzz: int | None = None,
        blur: int | None = None,
        timeout: float | None = None,
    ) -> Deferred:
        """Wait until a region of the display stops changing"""
        log.debug("stableRegion %f (%s, %s)", seconds, x, y)
        self._requireOnScreen((x, y, x + w, y + h))
        d = _StableWatch(
            self,
            seconds,
            self._stableFuzz(fuzz),
            self._blur(blur),
            partial(self.renderRegion, x, y, w, h),
        ).start()
        return self._withTimeout(d, _past(seconds, timeout), f"rstable {seconds:g}: never settled")

    def _expectFramebuffer(
        self, filename: str, x: int, y: int, fuzz: int | None, blur: int | None
    ) -> Deferred:
        with Image.open(filename) as image:
            n = self._referenceScaleFactor(image)
            w, h = image.size
            self.expected_image = image.convert("RGB")

        box = (x * n, y * n, (x + w) * n, (y + h) * n)
        self._requireOnScreen(box)
        matched: Deferred = Deferred(self._cancelRefresh)
        succeed(None).addCallback(self._expectCompare, box, self._fuzz(fuzz), self._blur(blur), n).chainDeferred(matched)
        return matched

    def _cancelRefresh(self, _: Deferred) -> None:
        if self._refresh is not None:
            self._refresh.deferred.cancel()

    def _fuzz(self, fuzz: int | None) -> int:
        """A server sending 5-bit red cannot reproduce most 8-bit values, so an
        exact comparison never comes true however long it is polled for.
        """
        if fuzz is not None:
            return fuzz
        if self.fuzz is not None:
            return self.fuzz
        try:
            return imagematch.fuzz_for_format(self.pixel_format)
        except pixelformat.UnsupportedPixelFormat:
            return 0

    def _stableFuzz(self, fuzz: int | None) -> int:
        return (self.fuzz if fuzz is None else fuzz) or 0

    def _blur(self, blur: int | None) -> int:
        return self.blur if blur is None else blur

    def _expectCompare(
        self, data: object, box: tuple[int, int, int, int], fuzz: int, blur: int, scale_factor: int = 1
    ) -> Deferred | VNCDoToolClient:
        self._requireOnScreen(box)
        incremental = False
        if self.screen:
            incremental = True
            if imagematch.matches(self._shrink(self._render(box), scale_factor), self.expected_image, fuzz, blur):
                return self

        d = self.refreshScreen(incremental)
        d.addCallback(self._expectCompare, box, fuzz, blur, scale_factor)
        return d

    @property
    def pointer(self) -> tuple[int, int]:
        return self.x, self.y

    def mouseMove(self, x: int, y: int) -> Deferred:
        """Move the mouse pointer to position (x, y)"""
        log.debug("mouseMove %d,%d", x, y)
        self._movePointer(x, y)
        return succeed(self)

    def _movePointer(self, x: int, y: int) -> None:
        self._checkPosition(x, y)
        self.x, self.y = x, y
        self._moved_at = time.monotonic()
        self.pointerEvent(x, y, self.buttons)

    @staticmethod
    def _checkPosition(x: int, y: int) -> None:
        if not (0 <= x <= 0xFFFF and 0 <= y <= 0xFFFF):
            raise ValueError(f"pointer position {x},{y}: RFB coordinates are 0 to 65535")

    @inlineCallbacks
    def mouseDrag(
        self, x: int, y: int, step: int = DRAG_STEPS, timeout: float | None = None
    ) -> Generator[Deferred, Any, None]:
        """Move the mouse point to position (x, y) in `step` moves, whatever the distance"""
        log.debug("mouseDrag %d,%d", x, y)
        self._checkPosition(x, y)
        if step < 1:
            raise ValueError(f"drag step count {step}: must be at least 1")
        if self._needsPointerUpdate():
            yield self._pointerUpdate(timeout)
        ox, oy = self.x, self.y
        dx, dy = x - ox, y - oy
        for s in range(1, step + 1):
            self._movePointer(ox + dx * s // step, oy + dy * s // step)
            yield self.pause(DRAG_STEP_PAUSE)

        returnValue(self)

    def resizeScreen(self, width: int, height: int, timeout: float | None = None) -> Deferred:
        """Ask the server to change its desktop to `width` x `height`."""
        log.debug("resize %dx%d", width, height)
        if width <= 0 or width >= self.MAX_DESKTOP_SIZE or height <= 0 or height >= self.MAX_DESKTOP_SIZE:
            raise ValueError((width, height))
        if self._resize is not None:
            raise DesktopResizeError("a resize is already in flight")

        pending = self._resize = _PendingResize((width, height), self._abandonResize)
        if rfb.Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE in self.negotiated_encodings:
            self._sendResize()
        else:
            self.framebufferUpdateRequest(incremental=False)
        return self._withTimeout(pending.deferred, timeout, f"resize {width} {height}: no answer")

    def _abandonResize(self, _: Deferred) -> None:
        self._resize = None
        self.transport.loseConnection()

    def _sendResize(self) -> None:
        assert self._resize is not None and self._resize.target is not None
        width, height = self._resize.target
        self._resize.target = None
        if (self.width, self.height) == (width, height):
            self._resizeSucceeded()
            return
        first = self.screens[0] if self.screens else rfb.Screen(0, 0, 0, 0, 0, 0)
        layout = [rfb.Screen(first.id, 0, 0, width, height, first.flags)]
        self.setDesktopSize(width, height, layout)
        self.framebufferUpdateRequest(incremental=True)

    def _resizeSucceeded(self) -> None:
        pending, self._resize = self._resize, None
        if pending is None:
            return
        pending.deferred.callback(self)

    def _resizeFailed(self, reason: str) -> None:
        pending, self._resize = self._resize, None
        if pending is None:
            return
        pending.deferred.errback(Failure(DesktopResizeError(reason)))

    def updateExtendedDesktopSize(
        self,
        reason: int,
        result: int,
        width: int,
        height: int,
        screens: Sequence[rfb.Screen],
    ) -> None:
        self._saw_extended_desktop_size = True
        if reason != rfb.DesktopSizeReason.THIS_CLIENT:
            self.screens = tuple(screens)
            super().updateExtendedDesktopSize(reason, result, width, height, screens)
            if self._resize is not None and self._resize.target is not None:
                self._sendResize()
            return

        super().updateExtendedDesktopSize(reason, result, width, height, screens)
        if result != rfb.DesktopSizeResult.SUCCESS:
            self._resizeFailed(
                f"server refused the resize: {rfb.DesktopSizeResult.lookup(result)!r}"
            )
            return
        self.screens = tuple(screens)
        self._resizeSucceeded()

    def _rawModeFor(self, pixel_format: rfb.PixelFormat) -> str:
        # Called once per rectangle. A PixelFormat is a frozen dataclass, so
        # hashing one for a cache lookup costs more than the identity check
        # a decoder handing back the same instance every time satisfies.
        if pixel_format is not self._raw_mode_format:
            self._raw_mode_format = pixel_format
            self._raw_mode = pixelformat.raw_mode(pixel_format)
        return self._raw_mode

    def setImageMode(self) -> None:
        """Check support for PixelFormats announced by server or select client supported alternative."""
        pixel_format = self.requested_pixel_format
        if pixel_format is None:
            try:
                self._image_mode = pixelformat.raw_mode(self.pixel_format)
                return
            except pixelformat.UnsupportedPixelFormat as exc:
                log.debug("cannot unpack the server's format (%s), asking for another", exc)
                pixel_format = pixelformat.PIXEL_FORMATS["rgbx8888"]

        # Resolved before the request goes out: failing afterwards would
        # leave the server sending pixels in a format we cannot read.
        try:
            image_mode = pixelformat.raw_mode(pixel_format)
        except pixelformat.UnsupportedPixelFormat as exc:
            self.vncProtocolError(f"cannot decode the requested pixel format: {exc}")
            self.transport.loseConnection()
            return

        self.setPixelFormat(pixel_format)
        self._image_mode = image_mode

    def vncRequestPassword(self) -> None:
        self.requestCredentials(username=False)
        assert self.factory.password is not None
        self.sendPassword(self.factory.password)

    def requestCredentials(self, *, username: bool) -> None:
        try:
            self.factory.requireCredentials(username=username)
        except AuthenticationError as exc:
            self.factory.clientConnectionFailed(None, Failure(exc))
            raise SecurityError(str(exc)) from exc

    def vncAuthFailed(self, reason: bytes | str) -> None:
        super().vncAuthFailed(reason)
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", "replace")
        self.factory.clientConnectionFailed(None, Failure(AuthenticationError(reason)))

    def vncProtocolError(self, reason: str) -> None:
        super().vncProtocolError(reason)
        self.factory.clientConnectionFailed(None, Failure(ProtocolError(reason)))

    def vncConnectionMade(self) -> None:
        if self._version_server == APPLE_SCREEN_SHARING_VERSION:
            self._keyboard = MacKeyboard()
        self.setImageMode()
        encodings = list(self.requested_encodings or decoders.DEFAULT_ENCODINGS)
        # A server that paints the pointer into the framebuffer stops once a
        # client asks for Cursor, so `none` offers it too, and discards it.
        if self.factory.cursor is not CursorMode.SERVER:
            encodings.append(rfb.Encoding.PSEUDO_CURSOR)
            encodings.append(rfb.Encoding.PSEUDO_POINTER_POS)
        if self.factory.pseudodesktop:
            encodings.append(rfb.Encoding.PSEUDO_DESKTOP_SIZE)
            encodings.append(rfb.Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE)
        if self.factory.last_rect:
            encodings.append(rfb.Encoding.PSEUDO_LAST_RECT)
        if self.factory.qemu_extended_key:
            encodings.append(rfb.Encoding.PSEUDO_QEMU_EXTENDED_KEY_EVENT)
        if self.factory.fence:
            encodings.append(rfb.Encoding.PSEUDO_FENCE)
        if self.requested_jpeg_quality is not None:
            encodings.append(JPEG_QUALITY_ENCODINGS[self.requested_jpeg_quality])
        self.setEncodings(encodings)
        self.factory.clientConnectionMade(self)

    def bell(self) -> None:
        log.info("ding")

    def copy_text(self, text: str) -> None:
        log.info(f"clipboard copy {text!r}")

    def paste(self, message: str) -> Deferred:
        self.clientCutText(message)
        return succeed(self)

    def updateRectangle(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        data: bytes,
        pixel_format: rfb.PixelFormat,
    ) -> None:
        if not data:
            return

        size = (width, height)
        update = Image.frombytes(
            "RGB", size, data, "raw", self._rawModeFor(pixel_format)
        )
        if not self.screen:
            self.screen = Image.new("RGB", (self.width, self.height), "black")
            self.screen.paste(update, (x, y))
        # track upward screen resizes, often occurs during os boot of VMs
        # When the screen is sent in chunks (as observed on VMWare ESXi), the canvas
        # needs to be resized to fit all existing contents and the update.
        elif self.screen.size[0] < (x + width) or self.screen.size[1] < (y + height):
            new_size = (
                max(x + width, self.screen.size[0]),
                max(y + height, self.screen.size[1]),
            )
            new_screen = Image.new("RGB", new_size, "black")
            new_screen.paste(self.screen, (0, 0))
            new_screen.paste(update, (x, y))
            self.screen = new_screen
        else:
            self.screen.paste(update, (x, y))

        self._paintRect(x, y, width, height)

    def _paintRect(self, x: int, y: int, width: int, height: int) -> None:
        if self._refresh is not None:
            self._refresh.received.paintRect(x, y, width, height)

    def copyRectangle(
        self, srcx: int, srcy: int, x: int, y: int, width: int, height: int
    ) -> None:
        if self.screen is None:
            return
        region = self.screen.crop((srcx, srcy, srcx + width, srcy + height))
        self.screen.paste(region, (x, y))
        self._paintRect(x, y, width, height)

    def beginUpdate(self) -> None:
        self._saw_extended_desktop_size = False

    def commitUpdate(self, rectangles: list[tuple[int, int, int, int]] | None = None) -> None:
        refresh = self._refresh
        painted = bool(rectangles) and self.screen is not None
        if refresh is not None:
            if not painted:
                # No rectangle in this update painted self.screen; wait for
                # one that does before completing the refresh.
                self.framebufferUpdateRequest(
                    incremental=self._saw_extended_desktop_size
                )
                return
            if not refresh.received.complete:
                if refresh.received.retry():
                    self.framebufferUpdateRequest()
                    return
                log.warning("%s", refresh.received)
            self._refresh = None
        if not painted:
            return
        waits, self._pointer_waits = self._pointer_waits, ()
        if refresh is not None:
            refresh.deferred.callback(self)
        for wait in waits:
            wait.callback(self)

    def updateCursor(
        self, x: int, y: int, width: int, height: int, image: bytes, mask: bytes
    ) -> None:
        if self.factory.cursor is not CursorMode.LOCAL:
            return

        if not width or not height:
            self.cursor = None
            self.cmask = None
            return

        self.cursor = Image.frombytes(
            "RGB", (width, height), image, "raw", self._image_mode
        )
        self.cmask = Image.frombytes("1", (width, height), mask)
        self.cfocus = x, y

    def updatePointerPos(self, x: int, y: int) -> None:
        """The server moved the pointer to (x, y), unless we just did."""
        if self._moved_at is not None and time.monotonic() - self._moved_at < self.POINTER_POS_SETTLE:
            return

        self.x, self.y = x, y

    def updateDesktopSize(self, width: int, height: int) -> None:
        if not (
            0 <= width < self.MAX_DESKTOP_SIZE and 0 <= height < self.MAX_DESKTOP_SIZE
        ):
            raise ValueError((width, height))
        new_screen = Image.new("RGB", (width, height), "black")
        if self.screen:
            new_screen.paste(self.screen, (0, 0))
        self.screen = new_screen
        self.width, self.height = width, height
        if self._refresh is not None and self._refresh.received.pending:
            self._refresh.received = _FullScreenReceived.awaiting(width, height)


class VNCDoToolScaledClient(VNCDoToolClient):
    scale_down: ScaleDown | None = None
    scale_factor: int = 1

    def vncConnectionMade(self) -> None:
        self._fitScaleFactor()
        super().vncConnectionMade()

    def updateDesktopSize(self, width: int, height: int) -> None:
        super().updateDesktopSize(width, height)
        self._fitScaleFactor()

    def setScaleDown(self: TScaledClient, scale_down: ScaleDown | None) -> TScaledClient:
        self.scale_down = scale_down
        self._fitScaleFactor()
        return self

    def _fitScaleFactor(self) -> None:
        scale_down = self.scale_down
        if scale_down is None or isinstance(scale_down, int):
            self.scale_factor = scale_down or 1
            return
        box_width, box_height = scale_down
        n = 1
        while self.width // n > box_width or self.height // n > box_height:
            n += 1
        self.scale_factor = n

    def toNative(self, x: int, y: int) -> tuple[int, int]:
        n = self.scale_factor
        return x * n + n // 2, y * n + n // 2

    def toScaled(self, x: int, y: int) -> tuple[int, int]:
        return x // self.scale_factor, y // self.scale_factor

    def regionToNative(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        n = self.scale_factor
        return x * n, y * n, w * n, h * n

    def scaleImage(self, image: Image.Image) -> Image.Image:
        return self._shrink(image, self.scale_factor)

    @property
    def pointer(self) -> tuple[int, int]:
        return self.toScaled(self.x, self.y)

    def mouseMove(self, x: int, y: int) -> Deferred:
        return super().mouseMove(*self.toNative(x, y))

    def mouseDrag(self, x: int, y: int, step: int = DRAG_STEPS, timeout: float | None = None) -> Deferred:
        return super().mouseDrag(*self.toNative(x, y), step, timeout)

    def captureRegion(
        self, fp: TFile, x: int, y: int, w: int, h: int, incremental: bool = False, timeout: float | None = None
    ) -> Deferred:
        return super().captureRegion(fp, *self.regionToNative(x, y, w, h), incremental, timeout)

    def stableRegion(
        self,
        seconds: float,
        x: int,
        y: int,
        w: int,
        h: int,
        fuzz: int | None = None,
        blur: int | None = None,
        timeout: float | None = None,
    ) -> Deferred:
        return super().stableRegion(seconds, *self.regionToNative(x, y, w, h), fuzz, blur, timeout)

    def _captureImage(self, box: tuple[int, int, int, int] | None) -> Image.Image:
        if box is None and self.scale_factor > 1:
            assert self.screen is not None
            n = self.scale_factor
            box = (0, 0, self.screen.width // n * n, self.screen.height // n * n)
        return self.scaleImage(super()._captureImage(box))

    def _saveImage(self, image: Image.Image, fp: TFile, format: str | None) -> None:
        if self.scale_factor == 1:
            return super()._saveImage(image, fp, format)
        stamp = PngImagePlugin.PngInfo()
        stamp.add_text(SCALE_FACTOR_STAMP, str(self.scale_factor))
        image.save(fp, format=format, pnginfo=stamp)

    def _referenceScaleFactor(self, image: Image.Image) -> int:
        stamped = super()._referenceScaleFactor(image)
        if self.scale_factor > 1 and stamped not in (1, self.scale_factor):
            raise ScaleError(
                f"reference was captured at scale factor {stamped}, but this session is at {self.scale_factor}"
            )
        return stamped


def apply_scale_down(factory: VNCDoToolFactory | type[VNCDoToolFactory], scale_down: ScaleDown | None) -> None:
    _mixInto(factory, VNCDoToolScaledClient, scale_down=scale_down)


class KasmVNCDialect(rfb.RFBClient):
    def pointerEvent(self, x: int, y: int, buttonmask: int = 0) -> None:
        # KasmVNC reads a U16 button mask and a trailing pair of scroll deltas:
        # eleven bytes where RFB 6143 defines six.
        self.transport.write(
            pack("!BHHHhh", rfb.MsgC2S.POINTER_EVENT, buttonmask, x, y, 0, 0)
        )


class VMWareDialect(rfb.RFBClient):
    SINGLE_PIXEL_UPDATE = pack(
        "!BxHHHHHixxxx",
        rfb.MsgS2C.FRAMEBUFFER_UPDATE,  # message-type
        # padding
        1,  # number-of-rectangles
        0,  # x-position
        0,  # y.position
        1,  # width
        1,  # height
        rfb.Encoding.RAW,  # encoding-type
        # pixel-data
    )

    def dataReceived(self, data: bytes) -> None:
        # BUG: TCP is a *stream* orianted protocol with no *framing*.
        # Therefore there is no guarantee that these 20 bytes will arrive in one single chunk.
        # This might also match inside any other sequence if fragmentation by chance puts it at be start of a new packet.
        if (
            len(data) == 20
            and data[0] == self.SINGLE_PIXEL_UPDATE[0]
            and data[2:16] == self.SINGLE_PIXEL_UPDATE[2:16]
        ):
            self.framebufferUpdateRequest()
            self._handler()
        else:
            super().dataReceived(data)


class KasmVNCClient(KasmVNCDialect, VNCDoToolClient):
    pass


class VMWareClient(VMWareDialect, VNCDoToolClient):
    pass


DIALECTS: dict[str, type | None] = {
    "standard": None,
    "kasmvnc": KasmVNCDialect,
    "vmware": VMWareDialect,
}


def apply_dialect(factory: VNCDoToolFactory | type[VNCDoToolFactory], name: str) -> None:
    dialect = DIALECTS[name]
    if dialect is not None:
        _mixInto(factory, dialect)


def _mixInto(factory: VNCDoToolFactory | type[VNCDoToolFactory], mixin: type, **attrs: Any) -> None:
    """The CLI and the library each bring their own client subclass, so a
    dialect or `VNCDoToolScaledClient` mixes into `factory.protocol` rather than
    replacing it.
    """
    factory.protocol = cast(
        "type[VNCDoToolClient]",
        type(mixin.__name__ + factory.protocol.__name__, (mixin, factory.protocol), attrs),
    )


class VNCDoToolFactory(rfb.RFBFactory):
    username: str | None = None
    password: str | None = None

    def requireCredentials(self, *, username: bool) -> None:
        if username and (self.username is None or self.password is None):
            raise AuthenticationError("the server wants a username and password: pass username= and password=")
        if self.password is None:
            raise AuthenticationError("the server wants a password: pass password=")

    protocol = VNCDoToolClient
    shared = True

    cursor = CursorMode.OMIT
    pseudodesktop = True
    qemu_extended_key = True
    last_rect = True
    # Nothing here initiates a fence or waits on one, so offering the encoding
    # would only invite traffic the client discards.
    fence = False
    force_caps = False
    pixel_format: rfb.PixelFormat | None = None
    encodings: list[rfb.Encoding] | None = None
    jpeg_quality: int | None = None
    fuzz: int | None = None
    blur: int = 0
    apple_input_wait: float = APPLE_INPUT_WAIT_SECONDS

    def __init__(self) -> None:
        self.deferred: Deferred = Deferred()
        self.deferred.addCallback(self._waitForAppleInput)
        self._disconnect_callbacks: list[Callable[[Failure], None]] = []

    def _waitForAppleInput(self, protocol: VNCDoToolClient) -> VNCDoToolClient | Deferred:
        if protocol._version_server != APPLE_SCREEN_SHARING_VERSION or self.apple_input_wait <= 0:
            return protocol
        log.info("macOS Screen Sharing drops input as it starts sending the screen; waiting %gs", self.apple_input_wait)
        protocol.framebufferUpdateRequest(incremental=False)
        return protocol.pause(self.apple_input_wait)

    def buildProtocol(self, addr: IAddress | None) -> VNCDoToolClient:
        protocol = cast("VNCDoToolClient", super().buildProtocol(addr))
        protocol.requested_pixel_format = self.pixel_format
        protocol.requested_encodings = self.encodings
        protocol.requested_jpeg_quality = self.jpeg_quality
        protocol.fuzz = self.fuzz
        protocol.blur = self.blur
        return protocol

    def clientConnectionLost(self, connector: IConnector, reason: Failure) -> None:
        for cb in self._disconnect_callbacks:
            cb(reason)
        self._disconnect_callbacks.clear()

    def clientConnectionFailed(self, connector: IConnector | None, reason: Failure) -> None:
        if not self.deferred.called:
            self.deferred.errback(reason)

    def clientConnectionMade(self, protocol: VNCDoToolClient) -> None:
        self.deferred.callback(protocol)


class KasmVNCFactory(VNCDoToolFactory):
    protocol = KasmVNCClient


class VMWareFactory(VNCDoToolFactory):
    protocol = VMWareClient


def factory_connect(
    factory: VNCDoToolFactory, host: str, port: int, family: websocket.AddressFamily
) -> None:
    if family is websocket.WEBSOCKET:
        # host carries the whole URL: the path and query select the session.
        conn = websocket.connect(reactor, factory, host)
    elif family in {socket.AF_UNSPEC, socket.AF_INET, socket.AF_INET6}:
        # A connected transport keeps only the resolved address, so the name
        # an X509 certificate must be issued for is recorded before dialling.
        factory.tls_hostname = host
        conn = HostnameEndpoint(reactor, host, port).connect(factory)
    elif hasattr(socket, "AF_UNIX") and family == socket.AF_UNIX:
        conn = UNIXClientEndpoint(reactor, host).connect(factory)
    else:
        raise ValueError(family)

    # conn.addCallback(factory.clientConnectionMade) already called by VNCDoToolClient.vncConnectionMade()
    conn.addErrback(lambda reason: factory.clientConnectionFailed(None, reason))
