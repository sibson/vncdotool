"""
Twisted based VNC client protocol and factory.
"""
# (c) 2010-2024 Marc Sibson
#
# MIT License

from __future__ import annotations

import logging
import math
import socket
import time
from fractions import Fraction
from functools import partial
from pathlib import Path
from struct import pack
from typing import IO, Any, Callable, Generator, Iterable, NoReturn, Sequence, TypeVar, Union, cast

from PIL import Image, PngImagePlugin
from twisted.internet import reactor
from twisted.internet.defer import CancelledError, Deferred, inlineCallbacks, succeed
from twisted.internet.endpoints import HostnameEndpoint, UNIXClientEndpoint
from twisted.internet.interfaces import IAddress, IConnector, ITCPTransport, ITransport
from twisted.internet.protocol import connectionDone
from twisted.python.failure import Failure
from zope.interface import implementer

from . import decoders, imagematch, pixelformat, rfb, screensharing, websocket
from .address import format_address
from .const import (
    JPEG_QUALITY_ENCODINGS,
    DesktopSizeReason,
    DesktopSizeResult,
    Encoding,
    MsgC2S,
    MsgS2C,
    Screen,
)
from .cursor import CursorMode
from .keys import KEYMAP  # noqa: F401
from .keys import TYPED_KEY_NAMES, Keyboard, MacKeyboard
from .messages.simple import KasmVNCUserHandler
from .pixelformat import PixelFormat
from .security import SecurityError

T = TypeVar("T")
TClient = TypeVar("TClient", bound="VNCDoToolClient")
TFile = Union[str, Path, IO[bytes]]
SCALE_FACTOR_STAMP = "vncdotool-scale-factor="

log = logging.getLogger(__name__)

SCROLL_BUTTONS = {"up": 4, "down": 5, "left": 6, "right": 7}
DRAG_STEPS = 10
DRAG_STEP_PAUSE = 0.02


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
    """A server would not resize its desktop, or a resize was already in flight"""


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
        self.settled: Deferred[VNCDoToolClient] = Deferred(client._cancelRefresh)
        self.timer: Any = None

    def start(self) -> Deferred[VNCDoToolClient]:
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


Region = tuple[int, int, int, int]


class _FullScreenReceived:
    """RFC 6143 section 7.5.3 has the server answer a non-incremental
    FramebufferUpdateRequest with the entire requested area, across as many
    FramebufferUpdate messages as it likes.

    `region` is the part that was asked for, None for the whole screen.
    """

    # Servers can widen what they send to whole tiles: QEMU to 16 pixels, and
    # none is known to use more than 64.
    TILE = 64
    # How many updates in answer to an earlier region are waited past.
    PATIENCE = 20

    def __init__(
        self, width: int, height: int, region: Region | None = None, earlier: Iterable[Region] = ()
    ) -> None:
        self.painted = False
        self.requests = 0
        self.region = region
        self.earlier = [
            (x // self.TILE * self.TILE, y // self.TILE * self.TILE, x + w, y + h)
            for x, y, w, h in earlier
        ]
        self.patience = self.PATIENCE
        self.beginUpdate()
        self.remaining = Image.new("1", (width, height), 1 if region is None else 0)
        if region is not None:
            x, y, w, h = region
            self.remaining.paste(1, (x, y, x + w, y + h))
        self._unpainted_at_last_request = self._unpainted()

    @classmethod
    def satisfied(cls, region: Region | None = None) -> "_FullScreenReceived":
        """For a refresh that any painted rectangle completes."""
        return cls(0, 0, region)

    def _unpainted(self) -> int:
        return sum(self.remaining.histogram()[1:])

    def beginUpdate(self) -> None:
        # RFB never says which request an update answers: one that stays inside
        # regions asked for earlier may be the rest of those answers.
        self.late = bool(self.earlier)

    def retry(self) -> bool:
        """Whether the server is worth asking again."""
        if self.painted:
            unpainted = self._unpainted()
            if unpainted >= self._unpainted_at_last_request:
                if not self.late or not self.patience:
                    return False
                self.patience -= 1
            self._unpainted_at_last_request = unpainted
        return True

    def paintRect(self, x: int, y: int, width: int, height: int) -> None:
        self.painted = True
        self.late = self.late and any(
            left <= x
            and top <= y
            and x + width < right + self.TILE
            and y + height < bottom + self.TILE
            for left, top, right, bottom in self.earlier
        )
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
            f"requests; capturing it as green"
        )


class _PendingRefresh:
    def __init__(
        self, received: _FullScreenReceived, canceller: Callable[[Deferred[VNCDoToolClient]], None]
    ) -> None:
        self.deferred: Deferred[VNCDoToolClient] = Deferred(canceller)
        self.received = received


class _PendingResize:
    """Bookkeeping for one in-flight `resizeScreen` call.

    `target` is cleared once SetDesktopSize is actually sent, so it also
    marks whether a repeated server-reason advertisement needs a resend.
    """

    def __init__(
        self, target: tuple[int, int], canceller: Callable[[Deferred[VNCDoToolClient]], None]
    ) -> None:
        self.deferred: Deferred[VNCDoToolClient] = Deferred(canceller)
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


class VNCDoToolClient(rfb.RFBClient):
    factory: VNCDoToolFactory

    requested_encodings: list[Encoding] | None = None
    requested_pixel_format: PixelFormat | None = None
    requested_jpeg_quality: int | None = None
    fuzz: int | None = None
    blur: int = 0
    x = 0
    y = 0
    buttons = 0
    screen: Image.Image | None = None
    _image_mode = pixelformat.raw_mode(PixelFormat())
    _raw_mode_format: PixelFormat | None = None
    _raw_mode = ""
    _refresh: _PendingRefresh | None = None

    cursor: Image.Image | None = None
    cmask: Image.Image | None = None

    captured_size: tuple[int, int] | None = None
    downscale: tuple[int, int] | None = None

    screens: tuple[Screen, ...] = ()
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
    # The regions asked for since a whole screen last arrived. While there are
    # any, `screen` holds no more than those.
    _regions: tuple[Region, ...] = ()
    # A server may answer a region it has nothing for with no pixels, for ever.
    REGION_TRIES = 5

    def __init__(self) -> None:
        super().__init__()
        self.handshake: Deferred[None] = Deferred(lambda _: self.transport.loseConnection())

    def connectionMade(self) -> None:
        super().connectionMade()

        if isinstance(self.transport, ITCPTransport):
            self.transport.setTcpNoDelay(True)

    def _doClientInitialization(self) -> None:
        super()._doClientInitialization()
        screensharing.wake_if_stalled(self, self.handshake)

    def connectionLost(self, reason: Failure = connectionDone) -> None:
        super().connectionLost(reason)
        self.transport = _ClosedTransport(self.transport)
        waiting: filter[_PendingRefresh | _PendingResize] = filter(
            None, (self._refresh, self._resize)
        )
        self._refresh = self._resize = None
        for pending in waiting:
            pending.deferred.errback(
                Failure(ConnectionLostError("connection lost while waiting for the server"))
            )
        self._endHandshake()
        self.factory.clientConnectionLost(self, reason)

    def _endHandshake(self) -> None:
        if not self.handshake.called:
            self.handshake.callback(None)

    def _forceCaps(self, key: str) -> str:
        if self.factory.force_caps and len(key) == 1:
            if key.isupper() or key in self.SPECIAL_KEYS_US:
                return "shift-" + key
        return key

    @property
    def scale_factor(self) -> Fraction:
        if self.downscale is None:
            return Fraction(1)
        max_width, max_height = self.downscale
        return max(Fraction(1), Fraction(self.width, max_width), Fraction(self.height, max_height))

    def toNative(self, x: int, y: int) -> tuple[int, int]:
        scale_factor = self.scale_factor
        return (2 * x + 1) * scale_factor // 2, (2 * y + 1) * scale_factor // 2

    @staticmethod
    def _nativeBox(
        region: tuple[int, int, int, int], scale_factor: Fraction
    ) -> tuple[int, int, int, int]:
        x, y, w, h = region
        return (
            math.floor(x * scale_factor),
            math.floor(y * scale_factor),
            math.ceil((x + w) * scale_factor),
            math.ceil((y + h) * scale_factor),
        )

    def pause(self, duration: float) -> Deferred[VNCDoToolClient]:
        d: Deferred[VNCDoToolClient] = Deferred()
        reactor.callLater(duration, d.callback, self)
        return d

    def keyPress(self, key: str) -> Deferred[VNCDoToolClient]:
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

    def typeSecret(self, text: str, delay: float = 0.0) -> Deferred[VNCDoToolClient]:
        presses = [
            self._keyboard.decode(self._forceCaps(TYPED_KEY_NAMES.get(char, char)))
            for char in text
            if char != "\r"
        ]
        if not delay:
            for keys in presses:
                self._press(keys)
            return succeed(self)
        typed: Deferred[None] = succeed(None)
        for index, keys in enumerate(presses):
            if index:
                typed.addCallback(lambda _: self.pause(delay))
            typed.addCallback(lambda _, pressed: self._press(pressed), keys)
        return typed.addCallback(lambda _: self)

    def keyDown(self, key: str) -> Deferred[VNCDoToolClient]:
        keys = self._keyboard.hold(self._forceCaps(key))
        log.debug("keyDown %s", keys)
        for k in keys:
            self.keyEvent(k, down=True)

        return succeed(self)

    def keyUp(self, key: str) -> Deferred[VNCDoToolClient]:
        keys = self._keyboard.release(self._forceCaps(key))
        log.debug("keyUp %s", keys)
        for k in keys:
            self.keyEvent(k, down=False)

        return succeed(self)

    def mousePress(self, button: int) -> Deferred[VNCDoToolClient]:
        """Send a mouse click at the pointer's position

        :param button: [1-n]
        """
        log.debug("mousePress %s", button)
        return self.mouseDown(button).addCallback(lambda _: self.mouseUp(button))

    def mouseScroll(self, direction: str, amount: int = 1) -> Deferred[VNCDoToolClient]:
        log.debug("mouseScroll %s %d", direction, amount)
        button = SCROLL_BUTTONS[direction]
        scrolled = succeed(self)
        for _ in range(amount):
            scrolled.addCallback(lambda _: self.mousePress(button))
        return scrolled

    def mouseDown(self, button: int) -> Deferred[VNCDoToolClient]:
        """Send a mouse button down at the pointer's position

        :param button: [1-n]
        """
        log.debug("mouseDown %s", button)
        mask = self._buttonMask(button)
        return self._waitForPointer().addCallback(self._setButtons, mask, True)

    def mouseUp(self, button: int) -> Deferred[VNCDoToolClient]:
        """Send mouse button released at the pointer's position

        :param button: [1-n]
        """
        log.debug("mouseUp %s", button)
        mask = self._buttonMask(button)
        return self._waitForPointer().addCallback(self._setButtons, mask, False)

    def _waitForPointer(self) -> Deferred[VNCDoToolClient]:
        if (
            self._moved_at is not None
            or self.screen is not None
            or self.factory.cursor is CursorMode.SERVER
            or self._regions
        ):
            return succeed(self)
        if self.factory.partial_refresh:
            d = self._startRefresh(_FullScreenReceived.satisfied((0, 0, 1, 1)))
        else:
            d = self.refreshScreen()
        return self._withServerTimeout(d, None, "pointer position: no screen update")

    def _withServerTimeout(
        self, d: Deferred[VNCDoToolClient], timeout: float | None, step: str, window: float = 0
    ) -> Deferred[VNCDoToolClient]:
        if timeout is None:
            timeout = self.factory.server_timeout
        return _with_timeout(d, None if timeout is None else window + timeout, step)

    def _setButtons(self: TClient, _: object, mask: int, down: bool) -> TClient:
        if down:
            self.buttons |= mask
        else:
            self.buttons &= ~mask
        self.pointerEvent(self.x, self.y, buttonmask=self.buttons)
        return self

    @staticmethod
    def _buttonMask(button: int) -> int:
        if not 1 <= button <= 8:
            raise ValueError(f"button {button}: RFB pointer buttons are 1 to 8")
        return 1 << (button - 1)

    def captureScreen(
        self,
        fp: TFile,
        incremental: bool = False,
        format: str | None = None,
        timeout: float | None = None,
    ) -> Deferred[VNCDoToolClient]:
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
        return self._withServerTimeout(d, timeout, f"capture {fp}: no screen update")

    def captureRegion(
        self,
        fp: TFile,
        x: int,
        y: int,
        w: int,
        h: int,
        incremental: bool = False,
        timeout: float | None = None,
    ) -> Deferred[VNCDoToolClient]:
        """Save a region of the current display to filename"""
        log.debug("captureRegion %s", fp)
        region = (x, y, w, h)
        self._requireOnScreen(self._nativeBox(region, self.scale_factor))
        d = self._capture(fp, incremental, region)
        return self._withServerTimeout(d, timeout, f"rcapture {fp}: no screen update")

    def refreshScreen(self, incremental: bool = False) -> Deferred[VNCDoToolClient]:
        if incremental:
            received = _FullScreenReceived.satisfied()
        else:
            received = self._wholeScreen()
        return self._startRefresh(received, incremental)

    def _wholeScreen(self) -> _FullScreenReceived:
        return _FullScreenReceived(self.width, self.height, earlier=self._regions)

    def _refreshRegion(self, region: Region) -> Deferred[VNCDoToolClient]:
        received = _FullScreenReceived(self.width, self.height, region, self._regions)
        return self._startRefresh(received)

    def _startRefresh(
        self, received: _FullScreenReceived, incremental: bool = False
    ) -> Deferred[VNCDoToolClient]:
        if received.region is not None and received.region not in self._regions:
            self._regions += (received.region,)
        self._requestRefresh(received, incremental)
        refresh = self._refresh = _PendingRefresh(received, self._abandonRefresh)
        return refresh.deferred

    def _requestRefresh(self, received: _FullScreenReceived, incremental: bool = False) -> None:
        received.requests += 1
        if received.region is None:
            self.framebufferUpdateRequest(incremental=incremental)
        else:
            self.framebufferUpdateRequest(*received.region, incremental=incremental)

    def _dropPartialScreen(self: TClient, _: object) -> TClient:
        # Anything that finds a screen takes it for a whole one.
        if self._regions:
            self.screen = None
        return self

    def _abandonRefresh(self, d: Deferred[VNCDoToolClient]) -> None:
        if self._refresh is not None and self._refresh.deferred is d:
            self._refresh = None

    def _capture(
        self,
        fp: TFile,
        incremental: bool,
        region: tuple[int, int, int, int] | None = None,
        format: str | None = None,
    ) -> Deferred[VNCDoToolClient]:
        box = self._regionWorthAsking(region) if region and not incremental else None
        if box:
            d = self._refreshRegion(box)
        else:
            d = self.refreshScreen(incremental)
        d.addCallback(self._captureSave, fp, region, format=format)
        d.addCallback(self._dropPartialScreen)
        return d

    def _regionWorthAsking(self, region: Region) -> Region | None:
        if not self.factory.partial_refresh or self.screen is not None:
            return None
        x0, y0, x1, y1 = self._nativeBox(region, self.scale_factor)
        # Nothing answers an empty request. More than half the screen saves
        # little, and leaves too little outside it to tell a late answer by.
        worth = x0 < x1 and y0 < y1 and 2 * (x1 - x0) * (y1 - y0) <= self.width * self.height
        return (x0, y0, x1 - x0, y1 - y0) if worth else None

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
        region: tuple[int, int, int, int] | None = None,
        format: str | None = None,
    ) -> TClient:
        log.debug("captureSave %s", fp)
        self.saveImage(self._renderDownscaled(region, self.scale_factor), fp, format)
        return self

    def saveImage(self, image: Image.Image, fp: TFile, format: str | None = None) -> None:
        comment = image.info.get("comment")
        pnginfo = None
        if comment is not None:
            pnginfo = PngImagePlugin.PngInfo()
            pnginfo.add_text("comment", comment)
        image.save(fp, format=format, pnginfo=pnginfo, comment=comment)
        self.captured_size = image.size

    def _renderDownscaled(
        self, region: tuple[int, int, int, int] | None, scale_factor: Fraction
    ) -> Image.Image:
        assert self.screen is not None
        if region is None:
            region = (
                0,
                0,
                int(self.screen.width / scale_factor),
                int(self.screen.height / scale_factor),
            )
        box = self._nativeBox(region, scale_factor)
        self._requireOnScreen(box)
        image = self._render(box)
        if scale_factor == 1:
            return image
        x, y, w, h = region
        edges = (
            float(x * scale_factor - box[0]),
            float(y * scale_factor - box[1]),
            float((x + w) * scale_factor - box[0]),
            float((y + h) * scale_factor - box[1]),
        )
        image = image.resize((w, h), Image.Resampling.BOX, box=edges)
        image.info["comment"] = f"{SCALE_FACTOR_STAMP}{scale_factor}"
        return image

    def _referenceScaleFactor(self, image: Image.Image) -> Fraction:
        comment = image.info.get("comment", "")
        if isinstance(comment, bytes):
            comment = comment.decode("ascii", "replace")
        if not comment.startswith(SCALE_FACTOR_STAMP):
            return Fraction(1)
        stamp = comment.removeprefix(SCALE_FACTOR_STAMP)
        try:
            stamped_scale = Fraction(stamp)
        except (ValueError, ZeroDivisionError):
            stamped_scale = Fraction(0)
        if stamped_scale < 1:
            raise ScaleError(f"reference carries an unreadable scale stamp {stamp!r}")
        session_scale = self.scale_factor
        if session_scale != 1 and stamped_scale not in (1, session_scale):
            raise ScaleError(
                f"reference was captured at scale factor {stamped_scale}, but this session is at {session_scale}"
            )
        return stamped_scale

    def expectScreen(
        self,
        filename: TFile,
        fuzz: int | None = None,
        blur: int | None = None,
        timeout: float | None = None,
    ) -> Deferred[VNCDoToolClient]:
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
        return self._withServerTimeout(d, timeout, f"expect {filename}: no match")

    def expectRegion(
        self,
        filename: TFile,
        x: int,
        y: int,
        fuzz: int | None = None,
        blur: int | None = None,
        timeout: float | None = None,
    ) -> Deferred[VNCDoToolClient]:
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
        return self._withServerTimeout(d, timeout, f"rexpect {filename}: no match")

    def stableScreen(
        self,
        seconds: float,
        fuzz: int | None = None,
        blur: int | None = None,
        timeout: float | None = None,
    ) -> Deferred[VNCDoToolClient]:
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
        return self._withServerTimeout(
            d, timeout, f"stable {seconds:g}: never settled", window=seconds
        )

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
    ) -> Deferred[VNCDoToolClient]:
        """Wait until a region of the display stops changing"""
        log.debug("stableRegion %f (%s, %s)", seconds, x, y)
        left, top, right, bottom = box = self._nativeBox((x, y, w, h), self.scale_factor)
        self._requireOnScreen(box)
        d = _StableWatch(
            self,
            seconds,
            self._stableFuzz(fuzz),
            self._blur(blur),
            partial(self.renderRegion, left, top, right - left, bottom - top),
        ).start()
        return self._withServerTimeout(
            d, timeout, f"rstable {seconds:g}: never settled", window=seconds
        )

    def _expectFramebuffer(
        self, filename: TFile, x: int, y: int, fuzz: int | None, blur: int | None
    ) -> Deferred[VNCDoToolClient]:
        with Image.open(filename) as image:
            scale_factor = self._referenceScaleFactor(image)
            region = (x, y, *image.size)
            self.expected_image = image.convert("RGB")

        self._requireOnScreen(self._nativeBox(region, scale_factor))
        matched: Deferred[VNCDoToolClient] = Deferred(self._cancelRefresh)
        compared: Deferred[VNCDoToolClient] = succeed(None).addCallback(
            self._expectCompare, region, self._fuzz(fuzz), self._blur(blur), scale_factor, filename
        )
        compared.chainDeferred(matched)
        return matched

    def _cancelRefresh(self, _: Deferred[VNCDoToolClient]) -> None:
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
        self,
        data: object,
        region: tuple[int, int, int, int],
        fuzz: int,
        blur: int,
        scale_factor: Fraction = Fraction(1),
        reference: TFile = "",
    ) -> Deferred[VNCDoToolClient] | VNCDoToolClient:
        if self.screen:
            actual = self._renderDownscaled(region, scale_factor)
            if imagematch.matches(actual, self.expected_image, fuzz, blur):
                return self
            d = self.refreshScreen(incremental=True)
            d.addErrback(self._expectFailed, reference, actual)
        else:
            d = self.refreshScreen(incremental=False)
        d.addCallback(self._expectCompare, region, fuzz, blur, scale_factor, reference)
        return d

    def _expectFailed(self, reason: Failure, reference: TFile, actual: Image.Image) -> Failure:
        if reason.check(CancelledError):
            self.factory.expectCancelled(self, reference, actual)
        return reason

    @property
    def pointer(self) -> tuple[int, int]:
        scale_factor = self.scale_factor
        return (2 * self.x + 1) // (2 * scale_factor), (2 * self.y + 1) // (2 * scale_factor)

    def mouseMove(self, x: int, y: int) -> Deferred[VNCDoToolClient]:
        """Move the mouse pointer to position (x, y)"""
        log.debug("mouseMove %d,%d", x, y)
        self._movePointer(*self.toNative(x, y))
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
        self, x: int, y: int, step: int = DRAG_STEPS
    ) -> Generator[Deferred[VNCDoToolClient], Any, VNCDoToolClient]:
        """Move the mouse point to position (x, y) in `step` moves, whatever the distance"""
        log.debug("mouseDrag %d,%d", x, y)
        x, y = self.toNative(x, y)
        self._checkPosition(x, y)
        if step < 1:
            raise ValueError(f"drag step count {step}: must be at least 1")
        yield self._waitForPointer()
        ox, oy = self.x, self.y
        dx, dy = x - ox, y - oy
        for s in range(1, step + 1):
            self._movePointer(ox + dx * s // step, oy + dy * s // step)
            yield self.pause(DRAG_STEP_PAUSE)

        return self

    def resizeScreen(
        self, width: int, height: int, timeout: float | None = None
    ) -> Deferred[VNCDoToolClient]:
        """Ask the server to change its desktop to `width` x `height`."""
        log.debug("resize %dx%d", width, height)
        if (
            width <= 0
            or width >= self.MAX_DESKTOP_SIZE
            or height <= 0
            or height >= self.MAX_DESKTOP_SIZE
        ):
            raise ValueError((width, height))
        if self._resize is not None:
            raise DesktopResizeError("a resize is already in flight")

        pending = self._resize = _PendingResize((width, height), self._abandonResize)
        if Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE in self.negotiated_encodings:
            self._sendResize()
        else:
            self.framebufferUpdateRequest(incremental=False)
        return self._withServerTimeout(
            pending.deferred, timeout, f"resize {width} {height}: no answer"
        )

    def _abandonResize(self, _: Deferred[VNCDoToolClient]) -> None:
        self._resize = None
        self.transport.loseConnection()

    def _sendResize(self) -> None:
        assert self._resize is not None and self._resize.target is not None
        width, height = self._resize.target
        self._resize.target = None
        if (self.width, self.height) == (width, height):
            self._resizeSucceeded()
            return
        first = self.screens[0] if self.screens else Screen(0, 0, 0, 0, 0, 0)
        layout = [Screen(first.id, 0, 0, width, height, first.flags)]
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
        screens: Sequence[Screen],
    ) -> None:
        self._saw_extended_desktop_size = True
        if reason != DesktopSizeReason.THIS_CLIENT:
            self.screens = tuple(screens)
            super().updateExtendedDesktopSize(reason, result, width, height, screens)
            if self._resize is not None and self._resize.target is not None:
                self._sendResize()
            return

        super().updateExtendedDesktopSize(reason, result, width, height, screens)
        if result != DesktopSizeResult.SUCCESS:
            self._resizeFailed(f"server refused the resize: {DesktopSizeResult.lookup(result)!r}")
            return
        self.screens = tuple(screens)
        self._resizeSucceeded()

    def _rawModeFor(self, pixel_format: PixelFormat) -> str:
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
        image_mode = pixelformat.raw_mode(pixel_format)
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
        if self._version_server == screensharing.VERSION:
            self._keyboard = MacKeyboard()
        try:
            self.setImageMode()
        except pixelformat.UnsupportedPixelFormat as exc:
            self.abortConnection(f"cannot decode the requested pixel format: {exc}")
            return
        encodings = list(self.requested_encodings or decoders.DEFAULT_ENCODINGS)
        # A server that paints the pointer into the framebuffer stops once a
        # client asks for Cursor, so `none` offers it too, and discards it.
        if self.factory.cursor is not CursorMode.SERVER:
            encodings.append(Encoding.PSEUDO_CURSOR)
            encodings.append(Encoding.PSEUDO_POINTER_POS)
        if self.factory.pseudodesktop:
            encodings.append(Encoding.PSEUDO_DESKTOP_SIZE)
            encodings.append(Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE)
        if self.factory.last_rect:
            encodings.append(Encoding.PSEUDO_LAST_RECT)
        if self.factory.qemu_extended_key:
            encodings.append(Encoding.PSEUDO_QEMU_EXTENDED_KEY_EVENT)
        if self.factory.fence:
            encodings.append(Encoding.PSEUDO_FENCE)
        if self.requested_jpeg_quality is not None:
            encodings.append(JPEG_QUALITY_ENCODINGS[self.requested_jpeg_quality])
        self.setEncodings(encodings)
        self._endHandshake()
        self.factory.clientConnectionMade(self)

    def bell(self) -> None:
        log.info("ding")

    def copy_text(self, text: str) -> None:
        log.info(f"clipboard copy {text!r}")

    def paste(self, message: str) -> Deferred[VNCDoToolClient]:
        self.clientCutText(message)
        return succeed(self)

    def updateRectangle(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        data: bytes,
        pixel_format: PixelFormat,
    ) -> None:
        if not data:
            return

        size = (width, height)
        update = Image.frombytes("RGB", size, data, "raw", self._rawModeFor(pixel_format))
        if self.screen is None:
            self.screen = self._screenResizedTo((self.width, self.height))
        # track upward screen resizes, often occurs during os boot of VMs
        # When the screen is sent in chunks (as observed on VMWare ESXi), the canvas
        # needs to be resized to fit all existing contents and the update.
        old_width, old_height = self.screen.size
        new_size = (max(x + width, old_width), max(y + height, old_height))
        if self.screen.size != new_size:
            self.screen = self._screenResizedTo(new_size)
        self.screen.paste(update, (x, y))

        self._paintRect(x, y, width, height)

    def _screenResizedTo(self, size: tuple[int, int]) -> Image.Image:
        unpainted = "#008700"
        resized = Image.new("RGB", size, unpainted)
        if self.screen is not None:
            resized.paste(self.screen, (0, 0))
        return resized

    def _paintRect(self, x: int, y: int, width: int, height: int) -> None:
        if self._refresh is not None:
            self._refresh.received.paintRect(x, y, width, height)

    def copyRectangle(self, srcx: int, srcy: int, x: int, y: int, width: int, height: int) -> None:
        if self.screen is None:
            return
        region = self.screen.crop((srcx, srcy, srcx + width, srcy + height))
        self.screen.paste(region, (x, y))
        self._paintRect(x, y, width, height)

    def beginUpdate(self) -> None:
        self._saw_extended_desktop_size = False
        if self._refresh is not None:
            self._refresh.received.beginUpdate()

    def commitUpdate(self, rectangles: list[tuple[int, int, int, int]] | None = None) -> None:
        painted = bool(rectangles) and self.screen is not None
        refresh = self._refresh
        if refresh is None or not refresh.received.pending:
            self._dropPartialScreen(None)
        if refresh is not None:
            received = refresh.received
            if not painted:
                # No rectangle in this update painted self.screen; wait for
                # one that does before completing the refresh.
                if received.pending and received.region and received.requests >= self.REGION_TRIES:
                    received = refresh.received = self._wholeScreen()
                self._requestRefresh(received, self._saw_extended_desktop_size)
                return
            if not received.complete:
                again = received.retry()
                if received.region and not (again and received.late):
                    # The server answers in parts, or never paints all of it.
                    received = refresh.received = self._wholeScreen()
                    again = True
                if again:
                    self._requestRefresh(received)
                    return
                log.warning("%s", received)
            if received.pending and received.region is None:
                self._regions = ()
            self._refresh = None
            refresh.deferred.callback(self)

    def updateCursor(
        self, x: int, y: int, width: int, height: int, image: bytes, mask: bytes
    ) -> None:
        if self.factory.cursor is not CursorMode.LOCAL:
            return

        if not width or not height:
            self.cursor = None
            self.cmask = None
            return

        self.cursor = Image.frombytes("RGB", (width, height), image, "raw", self._image_mode)
        self.cmask = Image.frombytes("1", (width, height), mask)
        self.cfocus = x, y

    def updatePointerPos(self, x: int, y: int) -> None:
        """The server moved the pointer to (x, y), unless we just did."""
        if (
            self._moved_at is not None
            and time.monotonic() - self._moved_at < self.POINTER_POS_SETTLE
        ):
            return

        self.x, self.y = x, y

    def updateDesktopSize(self, width: int, height: int) -> None:
        if not (0 <= width < self.MAX_DESKTOP_SIZE and 0 <= height < self.MAX_DESKTOP_SIZE):
            raise ValueError((width, height))
        if self.screen is not None:
            self.screen = self._screenResizedTo((width, height))
        resized = (self.width, self.height) != (width, height)
        self.width, self.height = width, height
        refresh = self._refresh
        if refresh is not None and refresh.received.pending:
            if refresh.received.region is None or resized:
                # A new size can change the scale factor, which moves the region.
                refresh.received = self._wholeScreen()


class KasmVNCDialect(rfb.RFBClient):
    def __init__(self) -> None:
        super().__init__()
        # KasmVNC sends these unasked to the other authenticated clients. Each is a
        # U32 length, then that many bytes of username.

        # 253, a user joined. rfbproto gives the number to gii.
        self._messages[MsgS2C.GII_SERVER_MESSAGE] = KasmVNCUserHandler("joined")
        # 254, a user left. rfbproto gives the number to VMware.
        self._messages[MsgS2C.VMWARE_254] = KasmVNCUserHandler("left")

    def pointerEvent(self, x: int, y: int, buttonmask: int = 0) -> None:
        # KasmVNC reads a U16 button mask and a trailing pair of scroll deltas:
        # eleven bytes where RFB 6143 defines six.
        self.transport.write(pack("!BHHHhh", MsgC2S.POINTER_EVENT, buttonmask, x, y, 0, 0))


class VMWareDialect(rfb.RFBClient):
    SINGLE_PIXEL_UPDATE = pack(
        "!BxHHHHHixxxx",
        MsgS2C.FRAMEBUFFER_UPDATE,  # message-type
        # padding
        1,  # number-of-rectangles
        0,  # x-position
        0,  # y.position
        1,  # width
        1,  # height
        Encoding.RAW,  # encoding-type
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
        factory.protocol = cast(
            "type[VNCDoToolClient]",
            type(dialect.__name__ + factory.protocol.__name__, (dialect, factory.protocol), {}),
        )


class VNCDoToolFactory(rfb.RFBFactory):
    username: str | None = None
    password: str | None = None

    def requireCredentials(self, *, username: bool) -> None:
        if username and (self.username is None or self.password is None):
            raise AuthenticationError(
                "the server wants a username and password: pass username= and password="
            )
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
    pixel_format: PixelFormat | None = None
    encodings: list[Encoding] | None = None
    jpeg_quality: int | None = None
    fuzz: int | None = None
    blur: int = 0
    downscale: tuple[int, int] | None = None
    # Learn where the pointer is from one pixel, and capture a region from that
    # region alone, rather than from the whole screen. Unsafe for
    # a session that outlives a timeout or refreshes incrementally.
    partial_refresh = False
    apple_input_wait: float = screensharing.INPUT_WAIT_SECONDS
    server_timeout: float | None = None

    def __init__(self) -> None:
        self.deferred: Deferred[VNCDoToolClient] = Deferred()
        self.deferred.addCallback(
            lambda client: screensharing.wait_for_input(client, self.apple_input_wait)
        )
        self.disconnected: Deferred[None] = Deferred()

    def buildProtocol(self, addr: IAddress | None) -> VNCDoToolClient:  # type: ignore[override]
        protocol = cast("VNCDoToolClient", super().buildProtocol(addr))
        protocol.requested_pixel_format = self.pixel_format
        protocol.requested_encodings = self.encodings
        protocol.requested_jpeg_quality = self.jpeg_quality
        protocol.fuzz = self.fuzz
        protocol.blur = self.blur
        protocol.downscale = self.downscale
        return protocol

    def clientConnectionLost(
        self, connector: IConnector | VNCDoToolClient, reason: Failure
    ) -> None:
        lost = ConnectionLostError(
            f"connection lost during the handshake: {reason.getErrorMessage()}"
        )
        self.clientConnectionFailed(connector, Failure(lost))
        self.disconnected.callback(None)

    def clientConnectionFailed(
        self, connector: IConnector | VNCDoToolClient | None, reason: Failure
    ) -> None:
        if not self.deferred.called:
            self.deferred.errback(reason)

    def clientConnectionMade(self, protocol: VNCDoToolClient) -> None:
        self.deferred.callback(protocol)

    def expectCancelled(
        self, client: VNCDoToolClient, reference: TFile, actual: Image.Image
    ) -> None:
        pass


class KasmVNCFactory(VNCDoToolFactory):
    protocol = KasmVNCClient


class VMWareFactory(VNCDoToolFactory):
    protocol = VMWareClient


def _with_timeout(d: Deferred[T], timeout: float | None, step: str) -> Deferred[T]:
    if timeout is None:
        return d

    def expired(_: object, after: float) -> NoReturn:
        raise TimeoutError(f"{step} within {after:g}s")

    return d.addTimeout(timeout, reactor, onTimeoutCancel=expired)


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

    conn.addCallback(lambda client: cast(VNCDoToolClient, client).handshake)
    where = format_address(host, port, family)
    _with_timeout(conn, factory.server_timeout, f"connect to {where}: no handshake")
    # conn.addCallback(factory.clientConnectionMade) already called by VNCDoToolClient.vncConnectionMade()
    conn.addErrback(lambda reason: factory.clientConnectionFailed(None, reason))
