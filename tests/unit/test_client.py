from unittest import TestCase, mock
import gc
import io
import os
import random
import socket
import struct
import sys
import tempfile
import unittest
import warnings
from fractions import Fraction

from PIL import Image, PngImagePlugin
from twisted.internet.address import IPv4Address, UNIXAddress
from twisted.internet.defer import Deferred, maybeDeferred, succeed
from twisted.internet.endpoints import HostnameEndpoint
from twisted.internet.error import ConnectionDone
from twisted.internet.task import Clock
from twisted.internet.testing import MemoryReactorClock, StringTransport
from twisted.python.failure import Failure

from tests.unit.utils import framebuffer_update, handshake, make_client
from vncdotool import decoders, keys, pixelformat, rfb, screensharing
from vncdotool.client import (
    AuthenticationError,
    ConnectionLostError,
    DesktopResizeError,
    DRAG_STEP_PAUSE,
    DRAG_STEPS,
    JPEG_QUALITY_ENCODINGS,
    KasmVNCClient,
    KasmVNCDialect,
    KasmVNCFactory,
    ProtocolError,
    RegionError,
    ScaleError,
    VMWareClient,
    VNCDoToolClient,
    VNCDoToolFactory,
    apply_dialect,
    factory_connect,
    log,
)
from vncdotool.cursor import CursorMode
from vncdotool.pixelformat import PIXEL_FORMATS
from vncdotool.keys import (
    Key,
    Keyboard,
    MacKeyboard,
    UnknownKeyError,
    UnsupportedKeyError,
    char_keysym,
)

COLOUR_MAPPED = rfb.PixelFormat(8, 8, False, False, 0, 0, 0, 0, 0, 0)
RGB24 = rfb.PixelFormat(24, 24, False, True, 255, 255, 255, 0, 8, 16)


class TestVNCDoToolClient(TestCase):
    MSG_HANDSHAKE = b"RFB 003.003\n"
    MSG_INIT = (
        b"\x03\x20"  # width
        b"\x02\x58"  # height
        b"\x20\x18\x00\x01\x00\xff\x00\xff\x00\xff\x00\x08\x10\x00\x00\x00"  # pixel-format
        b"\x00\x00\x00\x00"  # server-name-len
    )

    def setUp(self) -> None:
        self.client = VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock(server_timeout=None)

        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.pointerEvent = mock.Mock()
        self.client.keyEvent = mock.Mock()
        self.client.setEncodings = mock.Mock()

    def test_mouseScroll_presses_and_releases_the_wheel_button_per_notch(self) -> None:
        self.client.mouseMove(7, 8)
        self.client.pointerEvent.reset_mock()

        self.client.mouseScroll("down", 2)

        self.assertEqual(
            [c.args + tuple(c.kwargs.values()) for c in self.client.pointerEvent.call_args_list],
            [(7, 8, 1 << 4), (7, 8, 0)] * 2,
        )

    def test_mouseScroll_buttons_follow_rfbproto(self) -> None:
        self.client.mouseMove(7, 8)
        for direction, button in (("up", 4), ("down", 5), ("left", 6), ("right", 7)):
            self.client.pointerEvent.reset_mock()
            self.client.mouseScroll(direction)
            self.assertEqual(
                self.client.pointerEvent.call_args_list[0].kwargs["buttonmask"],
                1 << (button - 1),
                direction,
            )

    def test_mouseMove_refuses_a_position_the_wire_cannot_carry_and_keeps_the_last_one(
        self,
    ) -> None:
        self.client.mouseMove(7, 8)
        self.client.pointerEvent.reset_mock()

        for x, y in ((-1, 8), (7, -1), (65536, 8), (7, 65536)):
            with self.subTest(x=x, y=y), self.assertRaises(ValueError):
                self.client.mouseMove(x, y)

        self.assertEqual(self.client.pointer, (7, 8))
        self.client.pointerEvent.assert_not_called()
        self.client.mouseMove(65535, 0)
        self.client.pointerEvent.assert_called_once_with(65535, 0, 0)

    def test_mouseDown_refuses_a_button_outside_1_to_8_and_holds_nothing(self) -> None:
        for button in (0, 9, -1):
            with self.subTest(button=button), self.assertRaises(ValueError):
                self.client.mouseDown(button)

        self.assertEqual(self.client.buttons, 0)
        self.client.pointerEvent.assert_not_called()
        self.client.mouseMove(7, 8)
        self.client.mouseDown(8)
        self.assertEqual(self.client.pointerEvent.call_args.kwargs["buttonmask"], 0x80)

    def test_mouseUp_refuses_a_button_outside_1_to_8_and_releases_nothing(self) -> None:
        self.client.mouseMove(7, 8)
        self.client.mouseDown(1)
        self.client.pointerEvent.reset_mock()

        for button in (0, 9):
            with self.subTest(button=button), self.assertRaises(ValueError):
                self.client.mouseUp(button)

        self.assertEqual(self.client.buttons, 1)
        self.client.pointerEvent.assert_not_called()

    def test_mouseDrag_refuses_an_unreachable_target_before_moving(self) -> None:
        self.client.mouseMove(7, 8)
        self.client.mouseDown(1)
        self.client.pointerEvent.reset_mock()

        failures: list = []
        self.client.mouseDrag(-5, 8).addErrback(failures.append)

        self.assertEqual([f.type for f in failures], [ValueError])
        self.assertEqual(self.client.pointer, (7, 8))
        self.client.pointerEvent.assert_not_called()

    def drag_events(self, x: int, y: int, *step: int) -> tuple[list[tuple[int, int]], list[float]]:
        pauses: list[float] = []

        def pause(duration: float):
            pauses.append(duration)
            return succeed(self.client)

        self.client.pause = pause
        self.client.mouseMove(0, 0)
        self.client.pointerEvent.reset_mock()
        self.client.mouseDrag(x, y, *step)
        return [c.args[:2] for c in self.client.pointerEvent.call_args_list], pauses

    def test_mouseDrag_crosses_a_long_distance_in_even_steps(self) -> None:
        events, pauses = self.drag_events(400, 200)
        self.assertEqual(events, [(40 * s, 20 * s) for s in range(1, DRAG_STEPS + 1)])
        self.assertEqual(pauses, [DRAG_STEP_PAUSE] * DRAG_STEPS)

    def test_mouseDrag_takes_as_many_steps_over_a_short_distance(self) -> None:
        events, pauses = self.drag_events(3, 0)
        self.assertEqual((events[-1], len(events), len(pauses)), ((3, 0), DRAG_STEPS, DRAG_STEPS))

    def test_mouseDrag_still_sends_a_drag_that_goes_nowhere(self) -> None:
        self.assertEqual(
            self.drag_events(0, 0), ([(0, 0)] * DRAG_STEPS, [DRAG_STEP_PAUSE] * DRAG_STEPS)
        )

    def test_mouseDrag_step_sets_the_number_of_steps(self) -> None:
        self.assertEqual(
            self.drag_events(250, 0, 3), ([(83, 0), (166, 0), (250, 0)], [DRAG_STEP_PAUSE] * 3)
        )

    def test_mouseDrag_refuses_fewer_than_one_step_before_moving(self) -> None:
        failures: list = []
        self.client.mouseDrag(5, 5, 0).addErrback(failures.append)
        self.assertEqual([f.type for f in failures], [ValueError])
        self.client.pointerEvent.assert_not_called()

    def test_connectionLost_accepts_twisted_calling_it_with_no_reason(self):
        self.client.connectionLost()

        self.client.factory.clientConnectionLost.assert_called_once()

    def test_connectionLost_fails_a_pending_refreshScreen(self) -> None:
        fired: list = []
        self.client.refreshScreen().addErrback(fired.append)

        self.client.connectionLost(mock.Mock())

        (failure,) = fired
        self.assertIsInstance(failure.value, ConnectionLostError)

    def test_connectionLost_fails_a_pending_captureScreen(self) -> None:
        client = self.client
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)
        client.vncConnectionMade()

        fired: list = []
        client.captureScreen(io.BytesIO()).addErrback(fired.append)

        client.connectionLost(mock.Mock())

        (failure,) = fired
        self.assertIsInstance(failure.value, ConnectionLostError)

    @mock.patch("PIL.Image.open")
    def test_connectionLost_fails_a_pending_expectScreen(self, image_open) -> None:
        client = self.client
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)
        client.vncConnectionMade()
        image_open.return_value.__enter__.return_value = Image.new("RGB", (11, 22))

        fired: list = []
        client.expectScreen("something.png").addErrback(fired.append)

        client.connectionLost(mock.Mock())

        (failure,) = fired
        self.assertIsInstance(failure.value, ConnectionLostError)

    def test_connectionLost_leaves_no_pending_deferred_behind(self) -> None:
        self.client.refreshScreen().addErrback(lambda f: None)

        self.client.connectionLost(mock.Mock())

        assert self.client._refresh is None

    def test_vncConnectionMade(self):
        client = self.client
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)
        factory = client.factory
        factory.clientConnectionMade.assert_called_once_with(client)
        self.client.setEncodings.assert_called_once_with(
            [
                *decoders.DEFAULT_ENCODINGS,
                rfb.Encoding.PSEUDO_CURSOR,
                rfb.Encoding.PSEUDO_POINTER_POS,
                rfb.Encoding.PSEUDO_DESKTOP_SIZE,
                rfb.Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE,
                rfb.Encoding.PSEUDO_LAST_RECT,
                rfb.Encoding.PSEUDO_QEMU_EXTENDED_KEY_EVENT,
                rfb.Encoding.PSEUDO_FENCE,
            ]
        )

    def test_fence_is_not_offered_by_default(self):
        """The mocked factory above answers True to every flag, so the real
        one is needed to see what is actually offered. A server sends fences
        only to a client that asked for them, and nothing here waits on one.
        """
        client = self.client
        client.factory = VNCDoToolFactory()
        client.factory.clientConnectionMade = mock.Mock()
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)

        (offered,) = client.setEncodings.call_args[0]
        self.assertNotIn(rfb.Encoding.PSEUDO_FENCE, offered)

    def test_cursor_is_offered_by_default(self):
        """A server only stops painting the pointer into the framebuffer once
        a client asks for Cursor, so it is offered whether or not the shape
        will be drawn (see specs/cursor.md).
        """
        client = self.client
        client.factory = VNCDoToolFactory()
        client.factory.clientConnectionMade = mock.Mock()
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)

        (offered,) = client.setEncodings.call_args[0]
        self.assertIn(rfb.Encoding.PSEUDO_CURSOR, offered)

    def test_pointer_pos_is_offered_beside_cursor(self):
        """UltraVNC revokes Cursor unless PointerPos is offered too."""
        client = self.client
        client.factory = VNCDoToolFactory()
        client.factory.clientConnectionMade = mock.Mock()
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)

        (offered,) = client.setEncodings.call_args[0]
        self.assertIn(rfb.Encoding.PSEUDO_POINTER_POS, offered)

    def test_updateCursor_discards_the_shape_without_localcursor(self):
        client = self.client
        client.factory.cursor = CursorMode.OMIT
        client.screen = Image.new("RGB", (100, 100))

        client.updateCursor(0, 0, 2, 2, b"\0" * 12, b"\xc0\xc0")

        self.assertIsNone(client.cursor)

    def test_updateCursor_hides_pointer_on_zero_size(self):
        """RFC 6143 7.6.1: a Cursor pseudo-encoding update with width or
        height 0 means hide the pointer, not an empty image to decode.
        """
        client = self.client
        client.factory.cursor = CursorMode.LOCAL
        client.cursor = Image.new("RGB", (4, 4))
        client.cmask = Image.new("1", (4, 4))
        client.screen = Image.new("RGB", (100, 100))

        client.updateCursor(0, 0, 0, 0, b"", b"")

        self.assertIsNone(client.cursor)
        self.assertIsNone(client.cmask)
        client.renderScreen()

    def test_requested_encodings_replace_the_default_list(self):
        client = self.client
        client.requested_encodings = [rfb.Encoding.RAW]
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)

        (offered,) = client.setEncodings.call_args[0]
        self.assertNotIn(rfb.Encoding.TIGHT, offered)
        self.assertEqual(rfb.Encoding.RAW, offered[0])

    def test_no_jpeg_quality_is_offered_by_default(self):
        """Tight is now offered by default, and a JPEG quality level is what
        tells a conforming server it may send lossy rectangles.
        """
        client = self.client
        client.factory = VNCDoToolFactory()
        client.factory.clientConnectionMade = mock.Mock()
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)

        (offered,) = client.setEncodings.call_args[0]
        self.assertIn(rfb.Encoding.TIGHT, offered)
        for quality in JPEG_QUALITY_ENCODINGS:
            self.assertNotIn(quality, offered)

    def test_keyPress_single_alpha(self):
        client = self.client
        client.keyPress("a")
        client.keyEvent.assert_any_call(ord("a"), down=1)
        client.keyEvent.assert_any_call(ord("a"), down=0)

    def test_keyPress_multiple(self):
        client = self.client
        client.keyPress("ctrl-alt-del")

        # XXX doesn't ensure correct order
        client.keyEvent.assert_any_call(Key.ControlLeft, down=1)
        client.keyEvent.assert_any_call(Key.AltLeft, down=1)
        client.keyEvent.assert_any_call(Key.Delete, down=1)
        client.keyEvent.assert_any_call(Key.ControlLeft, down=0)
        client.keyEvent.assert_any_call(Key.AltLeft, down=0)
        client.keyEvent.assert_any_call(Key.Delete, down=0)

    def test_keyPress_slash_sends_forward_slash(self):
        client = self.client
        client.keyPress("slash")
        client.keyEvent.assert_any_call(Key.ForwardSlash, down=1)
        client.keyEvent.assert_any_call(Key.ForwardSlash, down=0)

    def test_keyPress_latin1_sends_its_code_point(self):
        client = self.client
        client.keyPress("é")
        client.keyEvent.assert_any_call(0xE9, down=1)
        client.keyEvent.assert_any_call(0xE9, down=0)

    def test_keyPress_above_latin1_sends_unicode_keysym(self):
        client = self.client
        client.keyPress("α")
        client.keyEvent.assert_any_call(0x10003B1, down=1)
        client.keyEvent.assert_any_call(0x10003B1, down=0)

    def test_keyPress_outside_bmp_sends_unicode_keysym(self):
        client = self.client
        client.keyPress("😀")
        client.keyEvent.assert_any_call(0x101F600, down=1)

    def test_keyPress_modifier_with_unicode_char(self):
        client = self.client
        client.keyPress("ctrl-ж")
        client.keyEvent.assert_any_call(Key.ControlLeft, down=1)
        client.keyEvent.assert_any_call(0x1000436, down=1)

    def test_keyPress_unknown_name_raises_and_sends_nothing(self):
        with self.assertRaisesRegex(UnknownKeyError, r'^unknown key "Foo": '):
            self.client.keyPress("ctrl-Foo")
        self.client.keyEvent.assert_not_called()

    def test_force_caps_leaves_a_capitalised_name_alone(self):
        self.client.factory.force_caps = True
        self.client.keyPress("ESC")
        self.client.keyEvent.assert_any_call(Key.Escape, down=1)
        self.client.keyEvent.assert_any_call(Key.Escape, down=0)

    def test_force_caps_shifts_a_capital(self):
        self.client.factory.force_caps = True
        self.client.keyPress("A")
        self.assertEqual(
            self.client.keyEvent.call_args_list[:2],
            [mock.call(Key.ShiftLeft, down=True), mock.call(ord("A"), down=True)],
        )

    def presses(self, act) -> list:
        self.client.keyEvent.reset_mock()
        act()
        return self.client.keyEvent.call_args_list

    def test_typeSecret_sends_what_typing_each_character_sends(self):
        typed = self.presses(
            lambda: [self.client.keyPress(key) for key in ("p", "minus", "W", "enter")]
        )
        self.assertEqual(self.presses(lambda: self.client.typeSecret("p-W\r\n")), typed)

    def test_typeSecret_logs_no_key(self):
        with self.assertLogs("vncdotool.client", "DEBUG") as logs:
            log.debug("marker")
            self.client.typeSecret("hunter2")
        self.assertEqual(logs.output, ["DEBUG:vncdotool.client:marker"])

    def test_typeSecret_shifts_a_capital_under_force_caps(self):
        self.client.factory.force_caps = True
        self.assertEqual(
            self.presses(lambda: self.client.typeSecret("A"))[:2],
            [mock.call(Key.ShiftLeft, down=True), mock.call(ord("A"), down=True)],
        )

    def test_typeSecret_pauses_between_keys_given_a_delay(self):
        clock = Clock()
        with mock.patch("vncdotool.client.reactor", clock):
            typed = self.client.typeSecret("ab", 0.5)
            self.assertEqual(
                [c.args[0] for c in self.client.keyEvent.call_args_list], [ord("a"), ord("a")]
            )
            clock.advance(0.5)
        self.assertEqual(
            [c.args[0] for c in self.client.keyEvent.call_args_list], [ord(c) for c in "aabb"]
        )
        self.assertIs(self.successResultOf(typed), self.client)

    def successResultOf(self, deferred):
        results: list = []
        deferred.addCallback(results.append)
        return results[0]

    def test_captureScreen_writes_the_screen_it_asked_for(self) -> None:
        client = self.client
        self._connect()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "shot.png")
            fired: list = []
            client.captureScreen(path).addCallback(fired.append)
            client.framebufferUpdateRequest.assert_called_once_with(incremental=False)

            client.dataReceived(self.MSG_FBU_DESKTOP_SIZE_ONLY)
            client.dataReceived(self.MSG_FBU_WHOLE_SCREEN)

            self.assertEqual(fired, [client])
            with Image.open(path) as saved:
                self.assertEqual((saved.format, saved.size), ("PNG", (4, 2)))
                self.assertEqual(saved.getcolors(), [(8, (255, 0, 0))])

    def test_captureSave(self) -> None:
        client = self.client
        client.screen = Image.new("RGB", (2, 2), "red")
        buffer = io.BytesIO()
        r = client._captureSave(None, buffer, format="PNG")
        with Image.open(buffer) as saved:
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (255, 0, 0))
        assert r == client

    @mock.patch("PIL.Image.open")
    @mock.patch("vncdotool.client.Deferred")
    def test_expectScreen(self, Deferred, image_open):
        client = self.client
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(self.MSG_INIT)
        client.vncConnectionMade()
        fname = "something.png"

        region = (0, 0, 11, 22)
        image = image_open.return_value.__enter__.return_value
        image.size = region[2:]
        image.info = {}

        _ = client.expectScreen(fname, 5)
        assert client.framebufferUpdateRequest.called

        image_open.assert_called_once_with(fname)
        image_open.return_value.__exit__.assert_called_once()

        assert client.expected_image == image.convert.return_value
        Deferred.return_value.addCallback.assert_called_once_with(
            client._expectCompare, region, 5, 0, 1, fname
        )

    def _comparing(self, target, screen):
        client = self.client
        client._refresh = mock.Mock()
        client.framebufferUpdateRequest = mock.Mock()
        client.expected_image = target
        client.screen = screen
        return client

    def test_expectCompareSuccess(self) -> None:
        target = self._swatch((0x2A, 0x2A, 0x2A))
        client = self._comparing(target, self._swatch((0x2C, 0x2A, 0x2A)))
        result = client._expectCompare(client, (0, 0, 1, 1), 5, 0)
        assert result == client

    def test_expectCompareExactSuccess(self) -> None:
        target = self._swatch((0x2A, 0x2A, 0x2A))
        client = self._comparing(target, target.copy())
        result = client._expectCompare(client, (0, 0, 1, 1), 0, 0)
        assert result == client

    @mock.patch("vncdotool.client.Deferred")
    def test_expectCompareFails(self, Deferred):
        target = self._swatch((0x2A, 0x2A, 0x2A))
        client = self._comparing(target, self._swatch((0x2B, 0x2A, 0x2A)))

        result = client._expectCompare(client, (0, 0, 1, 1), 0, 0)

        assert result != client
        assert result == client._refresh.deferred
        assert not client._refresh.deferred.callback.called

        client.framebufferUpdateRequest.assert_called_once_with(incremental=1)
        client._refresh.deferred.addCallback.assert_called_once_with(
            client._expectCompare, (0, 0, 1, 1), 0, 0, 1, ""
        )

    @mock.patch("vncdotool.client.Deferred")
    def test_expectCompareMismatch(self, Deferred):
        """A target the screen is not the size of never matches, however lax
        the fuzz."""
        client = self._comparing(
            self._swatch((0x2A, 0x2A, 0x2A), (0x2A, 0x2A, 0x2A)), self._swatch((0x2A, 0x2A, 0x2A))
        )

        result = client._expectCompare(client, (0, 0, 1, 1), 255, 0)

        assert result != client
        assert result == client._refresh.deferred
        assert not client._refresh.deferred.callback.called

        client.framebufferUpdateRequest.assert_called_once_with(incremental=1)

    def test_expectCompareBlurLetsALossyFrameThrough(self):
        target = self._swatch((0x2A, 0x2A, 0x2A), (0x2A, 0x2A, 0x2A), (0x2A, 0x2A, 0x2A))
        screen = self._swatch((0x2A, 0x2A, 0x2A), (0x6A, 0x6A, 0x6A), (0x2A, 0x2A, 0x2A))
        client = self._comparing(target, screen)
        assert client._expectCompare(client, (0, 0, 3, 1), 20, 0) == client._refresh.deferred
        client._refresh = mock.Mock()
        assert client._expectCompare(client, (0, 0, 3, 1), 20, 2) == client

    def _expectAgainst(self, pixel_format, target, screen):
        client = self._comparing(target, screen)
        client.pixel_format = pixel_format
        return client._expectCompare(client, (0, 0) + target.size, client._fuzz(None), 0)

    @staticmethod
    def _swatch(*pixels):
        image = Image.new("RGB", (len(pixels), 1))
        image.putdata(pixels)
        return image

    def test_expectCompareAllowsWhatTheFormatCannotExpress(self):
        """`expect FILE` at rgb565 would otherwise poll until it timed out: no
        5-bit red can carry 0x2A, so an exact match never comes.
        """
        target = self._swatch((0x2A, 0x2A, 0x2A), (0xC1, 0xC1, 0xC1))
        screen = self._swatch((0x29, 0x29, 0x29), (0xC6, 0xC3, 0xC6))
        result = self._expectAgainst(PIXEL_FORMATS["rgb565"], target, screen)
        assert result == self.client

    def test_expectCompareStillRejectsASwappedChannel(self):
        target = self._swatch((0xB4, 0x28, 0x28))
        screen = self._swatch((0x28, 0x28, 0xB4))
        result = self._expectAgainst(PIXEL_FORMATS["rgb565"], target, screen)
        assert result == self.client._refresh.deferred

    def test_expectCompareTolerates_nothing_at_8_bits_per_channel(self):
        target = self._swatch((0x2A, 0x2A, 0x2A))
        screen = self._swatch((0x2B, 0x2A, 0x2A))
        result = self._expectAgainst(PIXEL_FORMATS["bgrx8888"], target, screen)
        assert result == self.client._refresh.deferred

    def _screenOf(self, size):
        client = self.client
        client.width, client.height = size
        client.screen = Image.new("RGB", size, (200, 100, 50))
        return client

    def _expectRegionAt(self, x, y, size=(10, 10)):
        target = Image.new("RGB", size, (1, 2, 3))
        with mock.patch("PIL.Image.open", return_value=target):
            return self.client.expectRegion("target.png", x, y)

    def test_expectRegionRejectsARegionPastTheEdge(self):
        self._screenOf((100, 100))
        with self.assertRaises(RegionError) as caught:
            self._expectRegionAt(60, 60, (100, 100))
        assert "(60, 60, 160, 160)" in str(caught.exception)
        assert "100x100" in str(caught.exception)

    def test_expectRegionRejectsANegativeOrigin(self):
        self._screenOf((100, 100))
        with self.assertRaises(RegionError):
            self._expectRegionAt(-1, 0)

    def test_expectRegionAllowsARegionFlushWithTheEdge(self):
        self._screenOf((100, 100))
        self._expectRegionAt(90, 90)

    def test_expectRegionMeasuresTheNegotiatedSizeBeforeAnyUpdateArrives(self):
        client = self.client
        client.width, client.height = 100, 100
        self._expectRegionAt(90, 90)
        with self.assertRaises(RegionError):
            self._expectRegionAt(95, 95)

    def test_expectRegionRejectsARegionADesktopResizeShrankOff(self):
        client = self._screenOf((100, 100))
        client.expected_image = Image.new("RGB", (100, 100), (1, 2, 3))
        client.updateDesktopSize(50, 50)
        with self.assertRaises(RegionError):
            client._expectCompare(client, (0, 0, 100, 100), 0, 0)

    def test_captureRegionRejectsARegionPastTheEdge(self):
        client = self._screenOf((100, 100))
        with self.assertRaises(RegionError):
            client.captureRegion(io.BytesIO(), 60, 60, 100, 100)

    def test_captureRegionRejectsANegativeOrigin(self):
        client = self._screenOf((100, 100))
        with self.assertRaises(RegionError):
            client.captureRegion(io.BytesIO(), -1, 0, 10, 10)

    def test_renderRegionCropsToTheRegion(self):
        client = self._screenOf((100, 100))
        self.assertEqual(client.renderRegion(90, 90, 10, 10).size, (10, 10))

    def test_renderRegionRejectsARegionOffTheScreen(self):
        client = self._screenOf((100, 100))
        with self.assertRaises(RegionError):
            client.renderRegion(95, 95, 10, 10)

    def test_renderScreenIsAFreshImage(self):
        """_StableWatch holds one across the updates that paste into screen."""
        client = self._screenOf((100, 100))
        self.assertIsNot(client.renderScreen(), client.screen)

    def test_captureRegionAllowsARegionFlushWithTheEdge(self):
        client = self._screenOf((100, 100))
        fp = io.BytesIO()
        client._captureSave(None, fp, (90, 90, 10, 10), format="png")
        assert Image.open(fp).size == (10, 10)

    def test_updateRectangle_first_rect_not_at_origin(self) -> None:
        client = self.client
        client._packet = bytearray(self.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(struct.pack("!HH", 300, 200) + self.MSG_INIT[4:])

        color = (200, 150, 50)
        data = (bytes(color) + b"\x00") * (10 * 10)
        client.updateRectangle(50, 30, 10, 10, data, client.pixel_format)

        assert client.screen is not None
        assert client.screen.size == (300, 200)
        assert client.screen.getpixel((50, 30)) == color
        assert client.screen.getpixel((0, 0)) == (0, 135, 0)

    def test_commitUpdate(self) -> None:
        rects = mock.Mock()
        self.deferred = mock.Mock()
        self.client._refresh = mock.Mock(deferred=self.deferred)
        self.client.screen = Image.new("RGB", (100, 100))
        self.client.commitUpdate(rects)

        self.deferred.callback.assert_called_once_with(self.client)

    # A framebuffer update whose only rectangle is the DesktopSize
    # pseudo-encoding carries no pixel data.
    MSG_FBU_DESKTOP_SIZE_ONLY = (
        b"\x00"  # FRAMEBUFFER_UPDATE
        b"\x00"  # padding
        b"\x00\x01"  # number-of-rectangles
        b"\x00\x00\x00\x00\x00\x04\x00\x02"  # x=0 y=0 w=4 h=2
        b"\xff\xff\xff\x21"  # PSEUDO_DESKTOP_SIZE (-223)
    )
    # The Cursor pseudo-encoding carries a cursor image and its hotspot in
    # x/y, not a region of the framebuffer.
    MSG_FBU_CURSOR_ONLY = (
        b"\x00"  # FRAMEBUFFER_UPDATE
        b"\x00"  # padding
        b"\x00\x01"  # number-of-rectangles
        b"\x00\x00\x00\x00\x00\x01\x00\x01"  # hotspot 0,0 w=1 h=1
        b"\xff\xff\xff\x11"  # PSEUDO_CURSOR (-239)
        b"\x00\x00\xff\x00"  # one RGBX pixel
        b"\x80"  # one mask row
    )
    # The whole 4x2 framebuffer the DesktopSize rectangle above announces.
    MSG_FBU_WHOLE_SCREEN = (
        b"\x00"  # FRAMEBUFFER_UPDATE
        b"\x00"  # padding
        b"\x00\x01"  # number-of-rectangles
        b"\x00\x00\x00\x00\x00\x04\x00\x02"  # x=0 y=0 w=4 h=2
        b"\x00\x00\x00\x00"  # Encoding.RAW
        + b"\xff\x00\x00\x00" * 8  # eight RGBX pixels
    )  # fmt: skip

    def _connect(self) -> None:
        self.client._packet = bytearray(self.MSG_HANDSHAKE)
        self.client._handleInitial()
        self.client._handleServerInit(self.MSG_INIT)

    def test_desktop_size_only_update_rerequests_instead_of_completing(self) -> None:
        client = self.client
        self._connect()
        d = client.refreshScreen()
        fired: list = []
        d.addCallback(fired.append)
        client.framebufferUpdateRequest.reset_mock()

        client.dataReceived(self.MSG_FBU_DESKTOP_SIZE_ONLY)

        self.assertEqual(fired, [])
        client.framebufferUpdateRequest.assert_called_once_with(incremental=False)

    def test_cursor_only_update_rerequests_instead_of_completing(self) -> None:
        client = self.client
        client.factory.nocursor = False
        self._connect()
        d = client.refreshScreen()
        fired: list = []
        d.addCallback(fired.append)
        client.framebufferUpdateRequest.reset_mock()

        client.dataReceived(self.MSG_FBU_CURSOR_ONLY)

        self.assertEqual(fired, [])
        client.framebufferUpdateRequest.assert_called_once_with(incremental=False)

    MSG_FBU_EXTENDED_DESKTOP_SIZE_ONLY = (
        b"\x00"  # FRAMEBUFFER_UPDATE
        b"\x00"  # padding
        b"\x00\x01"  # number-of-rectangles
        b"\x00\x00\x00\x00\x02\x80\x01\xe0"  # reason=0 result=0 w=640 h=480
        b"\xff\xff\xfe\xcc"  # PSEUDO_EXTENDED_DESKTOP_SIZE (-308)
        b"\x01\x00\x00\x00"  # number-of-screens, padding
        b"\x00\x00\x00\x01\x00\x00\x00\x00\x02\x80\x01\xe0\x00\x00\x00\x00"
    )

    def test_extended_desktop_size_only_update_rerequests_incrementally(self) -> None:
        client = self.client
        self._connect()
        d = client.refreshScreen()
        fired: list = []
        d.addCallback(fired.append)
        client.framebufferUpdateRequest.reset_mock()

        client.dataReceived(self.MSG_FBU_EXTENDED_DESKTOP_SIZE_ONLY)

        self.assertEqual(fired, [])
        client.framebufferUpdateRequest.assert_called_once_with(incremental=True)

    def test_refresh_completes_once_pixel_data_arrives(self) -> None:
        client = self.client
        self._connect()
        d = client.refreshScreen()
        fired: list = []
        d.addCallback(fired.append)

        client.dataReceived(self.MSG_FBU_DESKTOP_SIZE_ONLY)
        client.dataReceived(self.MSG_FBU_WHOLE_SCREEN)

        self.assertEqual(fired, [client])
        assert client.screen is not None
        self.assertEqual(client.screen.size, (4, 2))
        self.assertEqual((client.width, client.height), (4, 2))

    def test_updateDesktopSize_updates_width_and_height(self) -> None:
        client = self.client
        client.width, client.height = 100, 200

        client.updateDesktopSize(300, 400)

        self.assertEqual((client.width, client.height), (300, 400))

    def test_vncRequestPassword_attribute(self):
        client = self.client
        client.sendPassword = mock.Mock()
        client.factory.password = "mushroommushroom"
        client.vncRequestPassword()
        client.sendPassword.assert_called_once_with(client.factory.password)

    def test_vncAuthFailed_reports_connection_failed(self):
        client = self.client
        client.vncAuthFailed(b"Authentication failure")

        assert client.factory.clientConnectionFailed.called
        reason = client.factory.clientConnectionFailed.call_args[0][1]
        assert isinstance(reason.value, AuthenticationError)

    def test_vncProtocolError_reports_connection_failed(self):
        client = self.client
        client.vncProtocolError("unknown encoding received")

        assert client.factory.clientConnectionFailed.called
        reason = client.factory.clientConnectionFailed.call_args[0][1]
        assert isinstance(reason.value, ProtocolError)
        assert "unknown encoding" in str(reason.value)


class TestScale(TestCase):
    @staticmethod
    def client(width: int, height: int, downscale=None) -> VNCDoToolClient:
        client = VNCDoToolClient()
        client.factory = mock.Mock(cursor=CursorMode.OMIT, server_timeout=None)
        client.transport = mock.Mock()
        client.downscale = downscale
        client.updateDesktopSize(width, height)
        client.screen = Image.new("RGB", (width, height), "white")
        client.pointerEvent = mock.Mock()
        return client

    def test_the_scale_factor_is_set_from_the_size_the_server_sends_on_connecting(self) -> None:
        client = VNCDoToolClient()
        client.factory = mock.Mock(cursor=CursorMode.OMIT, pseudodesktop=False)
        client.transport = mock.Mock()
        client.downscale = (1280, 1280)
        client.width, client.height = 2560, 1440
        client.vncConnectionMade()
        self.assertEqual(client.scale_factor, 2)

    def test_no_scale_is_native(self) -> None:
        client = self.client(2560, 1440)
        self.assertEqual(client.scale_factor, 1)
        self.assertEqual(client.toNative(100, 200), (100, 200))

    def test_a_screen_inside_the_box_is_not_enlarged(self) -> None:
        self.assertEqual(self.client(1280, 800, (1920, 1080)).scale_factor, 1)

    def test_the_scale_factor_fills_the_side_that_limits_it(self) -> None:
        self.assertEqual(self.client(2560, 1440, (1920, 1080)).scale_factor, Fraction(4, 3))
        self.assertEqual(self.client(3440, 1440, (1280, 800)).scale_factor, Fraction(43, 16))
        self.assertEqual(self.client(1080, 1920, (1920, 1080)).scale_factor, Fraction(16, 9))
        self.assertEqual(self.client(1920, 1080, (1920, 1080)).scale_factor, 1)

    def test_a_desktop_resize_recomputes_the_scale_factor(self) -> None:
        client = self.client(2560, 1440, (1280, 1280))
        client.updateDesktopSize(1280, 720)
        self.assertEqual(client.scale_factor, 1)

    def test_a_point_maps_to_the_centre_of_what_it_covers(self) -> None:
        client = self.client(3000, 1500, (1000, 1000))
        self.assertEqual(client.toNative(10, 20), (31, 61))
        client.x, client.y = 31, 61
        self.assertEqual(client.pointer, (10, 20))

    def test_a_negative_point_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "0 to 65535"):
            self.client(2560, 1440, (1920, 1080)).mouseMove(-1, 0)
        with self.assertRaisesRegex(ValueError, "0 to 65535"):
            self.client(2560, 1440).mouseMove(-1, 0)

    def test_a_capture_is_written_at_the_scaled_size(self) -> None:
        client = self.client(2560, 1440, (1920, 1080))
        out = io.BytesIO()
        client._captureSave(None, out, format="PNG")
        self.assertEqual(Image.open(out).size, (1920, 1080))
        self.assertEqual(client.captured_size, (1920, 1080))

    def test_a_capture_drops_the_partial_row_at_the_edge(self) -> None:
        client = self.client(3440, 1440, (1280, 800))
        out = io.BytesIO()
        client._captureSave(None, out, format="PNG")
        self.assertEqual(Image.open(out).size, (1280, 535))

    def test_a_region_capture_is_the_same_pixels_as_in_a_whole_one(self) -> None:
        client = self.client(172, 72, (64, 64))
        client.screen = Image.frombytes("RGB", (172, 72), random.Random(0).randbytes(172 * 72 * 3))
        whole, part = io.BytesIO(), io.BytesIO()
        client._captureSave(None, whole, format="PNG")
        client._captureSave(None, part, (5, 3, 21, 9), format="PNG")
        self.assertEqual(
            Image.open(part).tobytes(), Image.open(whole).crop((5, 3, 26, 12)).tobytes()
        )

    def test_a_scaled_capture_is_stamped_with_its_exact_scale_factor(self) -> None:
        client = self.client(3440, 1440, (1280, 800))
        out = io.BytesIO()
        client._captureSave(None, out, format="PNG")
        self.assertEqual(Image.open(out).info["comment"], "vncdotool-scale-factor=43/16")

    def test_a_region_capture_is_scaled_too(self) -> None:
        client = self.client(2000, 1000, (1000, 1000))
        out = io.BytesIO()
        client._captureSave(None, out, (10, 20, 30, 40), format="PNG")
        self.assertEqual(Image.open(out).size, (30, 40))

    def test_a_move_is_given_in_scaled_space(self) -> None:
        client = self.client(2000, 1000, (1000, 1000))
        client.mouseMove(300, 200)
        self.assertEqual((client.x, client.y), (601, 401))
        self.assertEqual(client.pointer, (300, 200))

    def test_a_drag_maps_its_target_once(self) -> None:
        client = self.client(2000, 1000, (1000, 1000))
        client.pause = lambda duration: succeed(client)
        client.mouseMove(0, 0)
        client.mouseDrag(10, 5)
        self.assertEqual((client.x, client.y), (21, 11))
        self.assertEqual(client.pointerEvent.call_args.args[:2], (21, 11))

    def test_a_region_is_given_in_scaled_space(self) -> None:
        client = self.client(2000, 1000, (1000, 1000))
        client.screen.paste("red", (20, 40, 80, 120))
        with mock.patch("vncdotool.client._StableWatch") as watch:
            client.stableRegion(1.0, 10, 20, 30, 40)
        watched = watch.call_args.args[-1]()
        self.assertEqual((watched.size, watched.getcolors()), ((60, 80), [(4800, (255, 0, 0))]))

    def test_a_watched_region_covers_every_pixel_it_touches(self) -> None:
        client = self.client(2560, 1440, (1920, 1080))
        with mock.patch("vncdotool.client._StableWatch") as watch:
            client.stableRegion(1.0, 1, 1, 1, 1)
        self.assertEqual(watch.call_args.args[-1].args, (1, 1, 2, 2))

    def test_the_factorys_downscale_reaches_the_client(self) -> None:
        factory = VNCDoToolFactory()
        factory.downscale = (800, 600)
        self.assertEqual(factory.buildProtocol(None).downscale, (800, 600))


class TestExpectAtTheReferenceScaleFactor(TestCase):
    def client(self, downscale=None) -> VNCDoToolClient:
        client = TestScale.client(40, 20, downscale)
        client.screen = Image.new("RGB", (40, 20), "black")
        client.screen.paste((255, 0, 0), (20, 0, 40, 20))
        client.framebufferUpdateRequest = mock.Mock()
        return client

    def reference(self, size, scale_factor=None) -> io.BytesIO:
        image = Image.new("RGB", size, "black")
        image.paste((255, 0, 0), (size[0] // 2, 0, size[0], size[1]))
        out = io.BytesIO()
        info = None
        if scale_factor is not None:
            info = PngImagePlugin.PngInfo()
            info.add_text("comment", f"vncdotool-scale-factor={scale_factor}")
        image.save(out, format="PNG", pnginfo=info)
        out.seek(0)
        return out

    def assertMatched(self, d, client) -> None:
        fired: list = []
        d.addBoth(fired.append)
        self.assertEqual(fired, [client])

    def test_an_unstamped_reference_compares_natively(self) -> None:
        client = self.client()
        self.assertMatched(client.expectScreen(self.reference((40, 20)), 0), client)  # type: ignore[arg-type]

    def test_a_stamped_reference_compares_shrunk_in_a_native_session(self) -> None:
        client = self.client()
        self.assertMatched(client.expectScreen(self.reference((20, 10), 2), 0), client)  # type: ignore[arg-type]

    def test_a_stamped_reference_compares_in_its_own_scaled_session(self) -> None:
        client = self.client((20, 20))
        self.assertMatched(client.expectScreen(self.reference((20, 10), 2), 0), client)  # type: ignore[arg-type]

    def test_an_unstamped_reference_still_compares_natively_in_a_scaled_session(self) -> None:
        client = self.client((20, 20))
        self.assertMatched(client.expectScreen(self.reference((40, 20)), 0), client)  # type: ignore[arg-type]

    def test_a_reference_at_another_scale_factor_is_refused_naming_both(self) -> None:
        client = self.client((20, 20))
        with self.assertRaisesRegex(ScaleError, r"scale factor 4.*at 2"):
            client.expectScreen(self.reference((10, 5), 4), 0)  # type: ignore[arg-type]

    def test_a_refused_reference_file_is_closed(self) -> None:
        client = self.client((20, 20))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "reference.png")
            with open(path, "wb") as f:
                f.write(self.reference((10, 5), 4).getvalue())
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                with self.assertRaises(ScaleError):
                    client.expectScreen(path, 0)
                gc.collect()
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

    def test_a_capture_at_a_fractional_scale_factor_matches_its_own_screen(self) -> None:
        for session in ((15, 15), None):
            for region in (None, (3, 1, 7, 4)):
                with self.subTest(session=session, region=region):
                    client = self.client((15, 15))
                    client.screen = Image.frombytes(
                        "RGB", (40, 20), random.Random(0).randbytes(40 * 20 * 3)
                    )
                    out = io.BytesIO()
                    client._captureSave(None, out, region, format="PNG")
                    client.downscale = session
                    x, y = region[:2] if region else (0, 0)
                    self.assertMatched(client.expectRegion(out, x, y, 0), client)  # type: ignore[arg-type]

    def test_a_lossy_capture_is_compared_at_the_scale_factor_it_was_taken_at(self) -> None:
        for format in ("JPEG", "GIF"):
            with self.subTest(format):
                client = self.client((15, 15))
                out = io.BytesIO()
                client._captureSave(None, out, format=format)
                client.downscale = None
                self.assertMatched(client.expectScreen(out, 30), client)  # type: ignore[arg-type]

    def test_a_native_capture_is_unstamped_in_every_format(self) -> None:
        for format in ("PNG", "JPEG", "GIF"):
            with self.subTest(format):
                out = io.BytesIO()
                self.client()._captureSave(None, out, format=format)
                self.assertNotIn("comment", Image.open(out).info)

    def test_another_programs_comment_is_not_a_stamp(self) -> None:
        out = io.BytesIO()
        client = self.client()
        client.screen.save(out, format="JPEG", quality=95, comment="made with something else")
        self.assertMatched(client.expectScreen(out, 30), client)  # type: ignore[arg-type]

    def test_a_png_text_named_comment_is_not_a_stamp(self) -> None:
        info = PngImagePlugin.PngInfo()
        info.add_text("comment", "made with something else")
        out = io.BytesIO()
        client = self.client()
        client.screen.save(out, format="PNG", pnginfo=info)
        self.assertMatched(client.expectScreen(out, 30), client)  # type: ignore[arg-type]

    def unmatched(self, client, size, scale_factor=None, x=0, y=0, paint=None):
        d = client.expectRegion(self.reference(size, scale_factor), x, y, 0)
        if paint is not None:
            client.screen.paste(paint, (0, 0, 40, 20))
        with mock.patch.object(client.factory, "expectCancelled") as cancelled:
            d.addErrback(lambda _: None)
            d.cancel()
        return cancelled.call_args.args[-1] if cancelled.called else None

    def test_an_unmatched_region_is_saved_as_its_reference_would_have_been(self) -> None:
        client = self.client()
        actual = io.BytesIO()

        client.saveImage(self.unmatched(client, (5, 5), 2, 5, 2), actual, "PNG")

        self.assertEqual(client.captured_size, (5, 5))
        self.assertMatched(client.expectRegion(actual, 5, 2, 0), client)  # type: ignore[arg-type]

    def test_the_unmatched_frame_is_the_one_compared_not_one_painted_since(self) -> None:
        client = self.client()
        actual = self.unmatched(client, (20, 10), paint=(255, 255, 255))
        self.assertEqual(actual.getpixel((0, 0)), (0, 0, 0))

    def test_no_frame_is_reported_when_none_was_compared(self) -> None:
        client = self.client()
        client.expectScreen(self.reference((20, 10)), 0)  # type: ignore[arg-type]
        client.screen = None
        self.assertIsNone(self.unmatched(client, (20, 10)))

    def test_an_unreadable_stamp_is_refused(self) -> None:
        for stamp in ("1/0", "0", "two"):
            with self.subTest(stamp), self.assertRaisesRegex(ScaleError, "unreadable"):
                self.client().expectScreen(self.reference((20, 10), stamp), 0)  # type: ignore[arg-type]

    def test_a_region_reference_is_placed_in_its_own_space(self) -> None:
        client = self.client()
        reference = Image.new("RGB", (5, 5), (255, 0, 0))
        out = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("comment", "vncdotool-scale-factor=2")
        reference.save(out, format="PNG", pnginfo=info)
        out.seek(0)
        self.assertMatched(client.expectRegion(out, 10, 0, 0), client)  # type: ignore[arg-type]


class TestVNCDoToolFactory(TestCase):
    def setUp(self) -> None:
        self.factory = VNCDoToolFactory()

    def test_init(self) -> None:
        assert self.factory.deferred

    def test_clientConnectionMade(self) -> None:
        deferred = mock.Mock()
        protocol = mock.Mock()
        self.factory.deferred = deferred

        self.factory.clientConnectionMade(protocol)

        deferred.callback.assert_called_once_with(protocol)

    def test_clientConnectionFailed(self) -> None:
        deferred = mock.Mock()
        self.factory.deferred = deferred
        reason = mock.Mock()
        connector = mock.Mock()

        self.factory.clientConnectionFailed(connector, reason)

        deferred.errback.assert_called_once_with(reason)

    def test_clientConnectionFailed_after_the_outcome_is_ignored(self) -> None:
        self.factory.clientConnectionFailed(None, Failure(AuthenticationError("first")))
        self.factory.clientConnectionFailed(None, Failure(ProtocolError("second")))

        failures: list = []
        self.factory.deferred.addErrback(failures.append)
        (failure,) = failures
        assert failure.check(AuthenticationError)

    def test_a_connection_lost_during_the_handshake_fails_the_commands_waiting_for_it(self) -> None:
        client = VNCDoToolClient()
        client.factory = self.factory
        client.transport = mock.Mock()
        client.connectionMade()

        client.connectionLost(Failure(ConnectionDone()))

        failures: list = []
        self.factory.deferred.addErrback(failures.append)
        assert [f.type for f in failures] == [ConnectionLostError]

    def test_the_factory_notes_a_lost_connection(self) -> None:
        self.factory.clientConnectionMade(mock.Mock())
        assert not self.factory.disconnected.called

        self.factory.clientConnectionLost(None, Failure(ConnectionDone()))

        assert self.factory.disconnected.called

    def _refused(self, security_type: bytes, *server: bytes) -> Failure:
        client = VNCDoToolClient()
        client.transport = mock.Mock()
        client.factory = self.factory
        client.connectionMade()
        with (
            mock.patch("builtins.input") as input_,
            mock.patch("getpass.getpass") as getpass_,
        ):
            for chunk in (b"RFB 003.008\n", b"\x01" + security_type, *server):
                client.dataReceived(chunk)
        input_.assert_not_called()
        getpass_.assert_not_called()
        client.transport.loseConnection.assert_called_with()
        failures: list = []
        self.factory.deferred.addErrback(failures.append)
        (failure,) = failures
        return failure

    def test_ard_without_credentials_is_refused_without_prompting(self) -> None:
        failure = self._refused(b"\x1e", struct.pack("!HH", 2, 1) + b"\x05" + b"\x03")

        assert failure.check(AuthenticationError)
        assert "username and password" in failure.getErrorMessage()

    def test_ard_without_a_password_is_refused_without_prompting(self) -> None:
        self.factory.username = "alice"

        failure = self._refused(b"\x1e", struct.pack("!HH", 2, 1) + b"\x05" + b"\x03")

        assert failure.check(AuthenticationError)

    def test_vnc_auth_without_a_password_is_refused_without_prompting(self) -> None:
        failure = self._refused(b"\x02", b"\x00" * 16)

        assert failure.check(AuthenticationError)
        assert "password=" in failure.getErrorMessage()

    def test_requestCredentials_given_both_proceeds(self) -> None:
        client = VNCDoToolClient()
        client.factory = self.factory
        self.factory.username = "alice"
        self.factory.password = "secret"

        client.requestCredentials(username=True)

        assert not self.factory.deferred.called


class TestImageMode(TestCase):
    def setUp(self) -> None:
        self.client = VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock()

    def patch_setPixelFormat(self) -> mock.Mock:
        """patch.object rather than assignment: it restores the method
        afterwards, and mypy does not read a bound method as assignable.
        """
        patcher = mock.patch.object(self.client, "setPixelFormat")
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_setImageMode_keeps_the_negotiated_mode(self):
        self.client.pixel_format = RGB24
        self.patch_setPixelFormat()

        self.client.setImageMode()

        assert self.client._image_mode == "RGB"

    def test_setImageMode_falls_back_when_the_server_format_cannot_be_unpacked(self):
        self.client.pixel_format = COLOUR_MAPPED
        setPixelFormat = self.patch_setPixelFormat()

        self.client.setImageMode()

        setPixelFormat.assert_called_once_with(PIXEL_FORMATS["rgbx8888"])
        assert self.client._image_mode == "RGBX"

    def test_setImageMode_keeps_a_server_format_pillow_can_unpack(self):
        self.client.pixel_format = rfb.PixelFormat(32, 24, False, True, 255, 255, 255, 24, 16, 8)
        setPixelFormat = self.patch_setPixelFormat()

        self.client.setImageMode()

        setPixelFormat.assert_not_called()
        assert self.client._image_mode == "XBGR"

    def test_setImageMode_asks_for_the_format_the_caller_requested(self):
        self.client.pixel_format = PIXEL_FORMATS["rgbx8888"]
        self.client.requested_pixel_format = PIXEL_FORMATS["rgb565"]
        setPixelFormat = self.patch_setPixelFormat()

        self.client.setImageMode()

        setPixelFormat.assert_called_once_with(PIXEL_FORMATS["rgb565"])
        assert self.client._image_mode == "BGR;16"

    def test_setImageMode_keeps_bypp_in_step_with_the_negotiated_format(self):
        # setPixelFormat is real here, not mocked like the tests above: bypp
        # is a read-through of the pixel_format it assigns, so a mock hides
        # any drift between it and the raw mode _image_mode negotiates.
        self.client.pixel_format = PIXEL_FORMATS["rgbx8888"]
        self.client.requested_pixel_format = PIXEL_FORMATS["rgb565"]

        self.client.setImageMode()

        assert self.client.bypp == PIXEL_FORMATS["rgb565"].bypp
        assert self.client._image_mode == pixelformat.raw_mode(PIXEL_FORMATS["rgb565"])

    def test_setImageMode_does_not_ask_for_a_format_it_cannot_read(self):
        self.client.pixel_format = PIXEL_FORMATS["rgbx8888"]
        self.client.requested_pixel_format = COLOUR_MAPPED
        setPixelFormat = self.patch_setPixelFormat()

        with self.assertRaises(pixelformat.UnsupportedPixelFormat):
            self.client.setImageMode()

        setPixelFormat.assert_not_called()

    def test_a_handshake_asking_for_a_format_it_cannot_read_fails_with_ProtocolError(self):
        client = make_client()
        client.requested_pixel_format = COLOUR_MAPPED
        failures = []
        client.factory.deferred.addErrback(failures.append)

        handshake(client, 8, 8)

        self.assertIsInstance(failures[0].value, ProtocolError)
        client.transport.loseConnection.assert_called_once()


class TestKasmVNCDialect(TestCase):
    def setUp(self) -> None:
        self.client = KasmVNCClient()
        self.client.transport = mock.Mock()

    def test_the_factory_serves_the_dialect(self) -> None:
        self.assertIs(KasmVNCFactory.protocol, KasmVNCClient)

    def test_pointer_event_carries_a_u16_mask_and_scroll_deltas(self) -> None:
        self.client.pointerEvent(20, 30, buttonmask=1)

        self.client.transport.write.assert_called_once_with(
            struct.pack("!BHHHhh", rfb.MsgC2S.POINTER_EVENT, 1, 20, 30, 0, 0)
        )

    def test_the_message_is_eleven_bytes(self) -> None:
        self.client.pointerEvent(20, 30)

        (payload,), _ = self.client.transport.write.call_args
        self.assertEqual(len(payload), 11)


class TestKasmVNCUserMessages(TestCase):
    JOINED = b"\xfd\x00\x00\x00\x09vncdotool"
    LEFT = b"\xfe\x00\x00\x00\x09vncdotool"
    BELL = b"\x02"

    def connect(self, protocol: type[VNCDoToolClient]) -> VNCDoToolClient:
        client = make_client(protocol)
        client.bell = mock.Mock()
        handshake(client, 8, 8)
        return client

    def test_the_dialect_reads_past_another_user_joining_and_leaving(self) -> None:
        client = self.connect(KasmVNCClient)

        client.dataReceived(self.JOINED + self.LEFT + self.BELL)

        client.bell.assert_called_once_with()
        client.transport.loseConnection.assert_not_called()

    def test_the_dialect_logs_who_joined_and_left(self) -> None:
        client = self.connect(KasmVNCClient)

        with self.assertLogs("vncdotool.messages.simple", "INFO") as logs:
            client.dataReceived(self.JOINED + self.LEFT)

        self.assertEqual(
            [record.getMessage() for record in logs.records],
            ["user 'vncdotool' joined", "user 'vncdotool' left"],
        )

    def test_an_unprintable_user_name_is_logged_on_one_line(self) -> None:
        client = self.connect(KasmVNCClient)

        with self.assertLogs("vncdotool.messages.simple", "INFO") as logs:
            client.dataReceived(b"\xfd\x00\x00\x00\x03a\n\xff" + self.BELL)

        self.assertEqual(logs.records[0].getMessage(), "user 'a\\n\ufffd' joined")
        client.bell.assert_called_once_with()

    def test_an_oversized_user_name_ends_the_session_before_it_is_read(self) -> None:
        client = self.connect(KasmVNCClient)

        client.dataReceived(b"\xfd" + struct.pack("!I", 1 << 30))

        client.transport.loseConnection.assert_called_once_with()

    def test_without_the_dialect_a_user_message_ends_the_session(self) -> None:
        client = self.connect(VNCDoToolClient)

        client.dataReceived(self.JOINED + self.BELL)

        client.bell.assert_not_called()
        client.transport.loseConnection.assert_called_once_with()


class TestApplyDialect(TestCase):
    def test_standard_leaves_the_client_class_alone(self) -> None:
        factory = VNCDoToolFactory()
        apply_dialect(factory, "standard")

        self.assertIs(factory.protocol, VNCDoToolClient)

    def test_a_dialect_mixes_into_whatever_client_the_factory_uses(self) -> None:
        class CLIClient(VNCDoToolClient):
            pass

        factory = VNCDoToolFactory()
        factory.protocol = CLIClient
        apply_dialect(factory, "kasmvnc")

        self.assertTrue(issubclass(factory.protocol, KasmVNCDialect))
        self.assertTrue(issubclass(factory.protocol, CLIClient))


class TestVMWareClient(TestCase):
    def setUp(self) -> None:
        self.client = VMWareClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock()
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client._handler = mock.Mock()

    def test_dataReceived_recognizes_single_pixel_update(self) -> None:
        payload = struct.pack(
            "!BxHHHHHixxxx",
            rfb.MsgS2C.FRAMEBUFFER_UPDATE,
            1,  # number-of-rectangles
            0,  # x-position
            0,  # y-position
            1,  # width
            1,  # height
            rfb.Encoding.RAW,
        )

        self.client.dataReceived(payload)

        self.client.framebufferUpdateRequest.assert_called_once_with()
        self.client._handler.assert_called_once_with()


class TestRequestedPixelFormat(TestCase):
    def test_factory_hands_its_format_to_each_client(self):
        factory = VNCDoToolFactory()
        factory.pixel_format = PIXEL_FORMATS["rgb565"]

        assert factory.buildProtocol(None).requested_pixel_format == PIXEL_FORMATS["rgb565"]

    def test_clients_ask_for_nothing_by_default(self):
        assert VNCDoToolFactory().buildProtocol(None).requested_pixel_format is None


class TestRequestedJpegQuality(TestCase):
    def test_factory_hands_its_level_to_each_client(self):
        factory = VNCDoToolFactory()
        factory.jpeg_quality = 9

        assert factory.buildProtocol(None).requested_jpeg_quality == 9

    def test_clients_offer_no_level_by_default(self):
        assert VNCDoToolFactory().buildProtocol(None).requested_jpeg_quality is None


class TestFullScreenRefresh(TestCase):
    """A non-incremental refresh waits for the whole framebuffer.

    RFC 6143 section 7.5.3 lets a server answer one request across several
    FramebufferUpdate messages.
    """

    WIDTH, HEIGHT = 8, 4

    def setUp(self) -> None:
        self.client = VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock()
        self.client.factory.nocursor = False
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.setEncodings = mock.Mock()

        self.client._packet = bytearray(TestVNCDoToolClient.MSG_HANDSHAKE)
        self.client._handleInitial()
        self.client._handleServerInit(
            struct.pack("!HH", self.WIDTH, self.HEIGHT) + TestVNCDoToolClient.MSG_INIT[4:]
        )

    def refresh(self, incremental: bool = False) -> list:
        outcome: list = []
        d = self.client.refreshScreen(incremental)
        d.addCallbacks(outcome.append, outcome.append)
        self.client.framebufferUpdateRequest.reset_mock()
        return outcome

    def update(self, *rects: bytes) -> None:
        self.client.dataReceived(
            struct.pack("!BxH", rfb.MsgS2C.FRAMEBUFFER_UPDATE, len(rects)) + b"".join(rects)
        )

    @staticmethod
    def raw(x: int, y: int, width: int, height: int) -> bytes:
        return struct.pack(
            "!HHHHi", x, y, width, height, rfb.Encoding.RAW
        ) + b"\xff\x80\x00\x00" * (width * height)

    @staticmethod
    def copyrect(srcx: int, srcy: int, x: int, y: int, width: int, height: int) -> bytes:
        return struct.pack(
            "!HHHHi", x, y, width, height, rfb.Encoding.COPY_RECTANGLE
        ) + struct.pack("!HH", srcx, srcy)

    @staticmethod
    def desktop_size(width: int, height: int) -> bytes:
        return struct.pack("!HHHHi", 0, 0, width, height, rfb.Encoding.PSEUDO_DESKTOP_SIZE)

    @staticmethod
    def cursor(width: int, height: int) -> bytes:
        return (
            struct.pack("!HHHHi", 0, 0, width, height, rfb.Encoding.PSEUDO_CURSOR)
            + b"\x00\x00\xff\x00" * (width * height)
            + b"\x80" * height
        )

    def test_a_partly_painted_framebuffer_does_not_complete_the_refresh(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2))

        self.assertEqual(outcome, [])
        self.client.framebufferUpdateRequest.assert_called_once_with()

    def test_the_refresh_completes_when_a_later_update_paints_the_rest(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2))
        self.update(self.raw(0, 2, self.WIDTH, 2))

        self.assertEqual(outcome, [self.client])

    def test_the_refresh_keeps_retrying_while_each_update_makes_progress(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 1))
        self.update(self.raw(0, 1, self.WIDTH, 1))
        self.assertEqual(outcome, [], "gave up while the server was still making progress")

        self.update(self.raw(0, 2, self.WIDTH, 1))
        self.update(self.raw(0, 3, self.WIDTH, 1))

        self.assertEqual(outcome, [self.client])

    def test_rectangles_overlapping_do_not_add_up_to_coverage(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2), self.raw(0, 1, self.WIDTH, 2))

        self.assertEqual(outcome, [])

    def test_a_copied_rectangle_counts_as_painted(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2))
        self.update(self.copyrect(0, 0, 0, 2, self.WIDTH, 2))

        self.assertEqual(outcome, [self.client])

    def test_a_cursor_rectangle_does_not_count_as_painted(self) -> None:
        outcome = self.refresh()
        self.update(self.raw(0, 0, self.WIDTH, 2))

        with self.assertLogs("vncdotool.client", "WARNING") as logs:
            self.update(self.cursor(2, 2))

        self.assertEqual(outcome, [self.client])
        self.assertIn("16 of the 8x4 framebuffer unpainted", logs.output[0])

    def test_pseudo_rectangles_alone_do_not_complete_an_unpainted_refresh(self) -> None:
        """TightVNC answers the first request on a fresh connection this way."""
        outcome = self.refresh()

        self.update(self.desktop_size(self.WIDTH, self.HEIGHT), self.cursor(2, 2))
        self.update(self.cursor(2, 2))

        self.assertEqual(outcome, [], "completed on a framebuffer nothing painted")
        self.assertEqual(self.client.framebufferUpdateRequest.call_count, 2)

    def test_the_refresh_completes_once_the_paint_follows_the_pseudo_rectangles(self) -> None:
        outcome = self.refresh()

        self.update(self.desktop_size(self.WIDTH, self.HEIGHT), self.cursor(2, 2))
        self.update(self.raw(0, 0, self.WIDTH, self.HEIGHT))

        self.assertEqual(outcome, [self.client])

    def test_an_incremental_refresh_completes_on_the_first_change(self) -> None:
        outcome = self.refresh(incremental=True)

        self.update(self.raw(0, 0, 1, 1))

        self.assertEqual(outcome, [self.client])

    def test_a_server_that_stays_short_completes_the_refresh_anyway(self) -> None:
        outcome = self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2))
        self.assertEqual(outcome, [], "gave up without re-requesting")

        with self.assertLogs("vncdotool.client", "WARNING") as logs:
            self.update(self.raw(0, 0, self.WIDTH, 2))

        self.assertEqual(outcome, [self.client])
        self.assertIn("16 of the 8x4 framebuffer unpainted", logs.output[0])

    def test_a_short_answer_is_re_requested_before_it_is_given_up_on(self) -> None:
        self.refresh()

        self.update(self.raw(0, 0, self.WIDTH, 2))

        self.client.framebufferUpdateRequest.assert_called_once_with()

    def test_a_covered_framebuffer_warns_about_nothing(self) -> None:
        outcome = self.refresh()

        with mock.patch.object(log, "warning") as warned:
            self.update(self.raw(0, 0, self.WIDTH, self.HEIGHT))

        self.assertEqual(outcome, [self.client])
        warned.assert_not_called()


class TestAppleVirtualization(TestCase):
    WIDTH, HEIGHT = TestFullScreenRefresh.WIDTH, TestFullScreenRefresh.HEIGHT
    raw = staticmethod(TestFullScreenRefresh.raw)
    cursor = staticmethod(TestFullScreenRefresh.cursor)
    desktop_size = staticmethod(TestFullScreenRefresh.desktop_size)

    def setUp(self) -> None:
        self.clock = Clock()
        self.enterContext(mock.patch("vncdotool.client.reactor", self.clock))
        self.connect(b"Virtualization")

    def connect(self, name: bytes) -> None:
        self.client = make_client()
        handshake(self.client, self.WIDTH, self.HEIGHT, name)

    def refresh(self, incremental: bool = False) -> list:
        outcome: list = []
        self.client.refreshScreen(incremental).addCallbacks(outcome.append, outcome.append)
        return outcome

    def update(self, *rects: bytes) -> None:
        self.client.dataReceived(framebuffer_update(list(rects)))

    def paint(self) -> None:
        self.update(self.raw(0, 0, self.WIDTH, self.HEIGHT))

    def held(self) -> None:
        self.refresh()
        self.paint()

    def test_capture_of_an_unchanged_screen_saves_the_held_one(self) -> None:
        self.held()
        out = io.BytesIO()
        self.client.captureScreen(out, format="png")

        self.clock.advance(self.client.UNCHANGED_AFTER)

        with Image.open(out) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 128, 0))

    def test_an_answer_ends_the_refresh_at_once(self) -> None:
        self.held()
        outcome = self.refresh()

        self.paint()

        self.assertEqual(outcome, [self.client])

    def test_the_first_refresh_waits_for_the_server(self) -> None:
        outcome = self.refresh()

        self.clock.advance(60)

        self.assertEqual(outcome, [])

    def test_a_half_read_update_is_waited_for(self) -> None:
        self.held()
        outcome = self.refresh()
        update = framebuffer_update([self.raw(0, 0, self.WIDTH, self.HEIGHT)])

        self.client.dataReceived(update[:20])
        self.clock.advance(60)
        self.assertEqual(outcome, [])

        self.client.dataReceived(update[20:])
        self.assertEqual(outcome, [self.client])

    def test_an_answer_without_the_screen_restarts_the_wait(self) -> None:
        self.held()
        for rect in (self.cursor(2, 2), self.raw(0, 0, self.WIDTH, 2)):
            outcome = self.refresh()
            self.update(rect)

            self.clock.advance(self.client.UNCHANGED_AFTER)
            self.assertEqual(outcome, [])
            self.clock.advance(self.client.UNCHANGED_AFTER)
            self.assertEqual(outcome, [self.client])

    def test_an_answer_split_across_the_end_of_the_wait_is_kept_whole(self) -> None:
        self.held()
        outcome = self.refresh()
        self.clock.advance(self.client.UNCHANGED_AFTER - 0.1)
        self.update(self.raw(0, 0, self.WIDTH, 2))
        self.clock.advance(0.2)
        self.assertEqual(outcome, [])

        self.update(self.raw(0, 2, self.WIDTH, 2))

        self.assertEqual(outcome, [self.client])

    def test_an_update_already_half_read_is_waited_for(self) -> None:
        self.held()
        update = framebuffer_update([self.raw(0, 0, self.WIDTH, self.HEIGHT)])
        self.client.dataReceived(update[:20])
        outcome = self.refresh()

        self.clock.advance(self.client.UNCHANGED_AFTER)
        self.assertEqual(outcome, [])

        self.client.dataReceived(update[20:])
        self.assertEqual(outcome, [self.client])

    def test_a_screen_resized_and_painted_between_captures_is_held(self) -> None:
        self.held()
        self.update(
            self.desktop_size(self.WIDTH, self.HEIGHT + 1),
            self.raw(0, 0, self.WIDTH, self.HEIGHT + 1),
        )
        outcome = self.refresh()

        self.clock.advance(self.client.UNCHANGED_AFTER)

        self.assertEqual(outcome, [self.client])

    def test_a_half_read_wait_can_be_timed_out(self) -> None:
        self.held()
        outcome: list = []
        self.client.captureScreen(io.BytesIO(), format="png", timeout=3).addBoth(outcome.append)
        self.client.dataReceived(framebuffer_update([b""]))

        self.clock.advance(self.client.UNCHANGED_AFTER)
        self.clock.advance(3)

        self.assertTrue(outcome[0].check(TimeoutError))
        self.assertEqual(self.clock.getDelayedCalls(), [])

    def test_a_resized_screen_is_waited_for(self) -> None:
        self.held()
        outcome = self.refresh()
        self.update(self.desktop_size(self.WIDTH, self.HEIGHT + 1))

        self.clock.advance(60)

        self.assertEqual(outcome, [])

    def test_a_later_refresh_is_not_ended_early(self) -> None:
        self.held()
        self.refresh()
        self.clock.advance(self.client.UNCHANGED_AFTER / 2)
        self.paint()
        outcome = self.refresh()

        self.clock.advance(self.client.UNCHANGED_AFTER / 2)

        self.assertEqual(outcome, [])

    def test_a_refresh_begun_inside_the_update_that_repaints_a_resize_ends(self) -> None:
        self.held()
        height = self.HEIGHT + 1
        update = framebuffer_update(
            [
                self.desktop_size(self.WIDTH, height),
                self.raw(0, 0, self.WIDTH, 1),
                self.raw(0, 1, self.WIDTH, height - 1),
            ]
        )
        self.client.dataReceived(update[:-4])
        outcome = self.refresh()
        self.client.dataReceived(update[-4:])

        self.clock.advance(self.client.UNCHANGED_AFTER)

        self.assertEqual(outcome, [self.client])

    def test_a_repeated_desktop_size_keeps_the_held_screen(self) -> None:
        self.held()
        self.update(self.desktop_size(self.WIDTH, self.HEIGHT))
        outcome = self.refresh()

        self.clock.advance(self.client.UNCHANGED_AFTER)

        self.assertEqual(outcome, [self.client])

    def test_an_incremental_refresh_waits_for_a_change(self) -> None:
        self.held()
        outcome = self.refresh(incremental=True)

        self.clock.advance(60)

        self.assertEqual(outcome, [])

    def test_another_server_is_waited_for(self) -> None:
        self.connect(b"QEMU")
        self.held()
        outcome = self.refresh()

        self.clock.advance(60)

        self.assertEqual(outcome, [])


class TestScreenSharingInputWait(TestCase):
    SCREEN_SHARING = b"RFB 003.889\n"

    def setUp(self) -> None:
        self.clock = Clock()
        patcher = mock.patch("vncdotool.screensharing.reactor", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = VNCDoToolClient()
        self.setClient()

    def setClient(self) -> None:
        self.wire = mock.Mock()
        self.client.transport = self.wire
        self.client.factory = VNCDoToolFactory()
        self.connected: list = []
        self.client.factory.deferred.addCallback(self.connected.append)
        self.client.setEncodings = mock.Mock()
        self.wait = screensharing.INPUT_WAIT_SECONDS

    def connect(self, handshake: bytes) -> None:
        self.client._packet = bytearray(handshake)
        self.client._handleInitial()
        self.client._handleServerInit(TestVNCDoToolClient.MSG_INIT)
        self.wire.reset_mock()

    def sent(self) -> bytes:
        return b"".join(c.args[0] for c in self.wire.write.call_args_list)

    def test_screen_sharing_is_asked_for_the_screen_and_connects_after_the_wait(self) -> None:
        self.client.framebufferUpdateRequest = mock.Mock()
        self.connect(self.SCREEN_SHARING)

        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=False)
        self.clock.advance(self.wait - 0.01)
        self.assertEqual(self.connected, [])

        self.clock.advance(0.01)
        self.assertEqual(self.connected, [self.client])

    def test_a_zero_wait_connects_at_once(self) -> None:
        self.client.factory.apple_input_wait = 0
        self.client.framebufferUpdateRequest = mock.Mock()
        self.connect(self.SCREEN_SHARING)

        self.client.framebufferUpdateRequest.assert_not_called()
        self.assertEqual(self.connected, [self.client])

    def test_zrle_is_still_offered_to_screen_sharing(self) -> None:
        self.connect(self.SCREEN_SHARING)

        (offered,) = self.client.setEncodings.call_args[0]
        self.assertIn(rfb.Encoding.ZRLE, offered)

    def test_other_servers_connect_at_once(self) -> None:
        self.connect(b"RFB 003.008\n")

        self.assertEqual(self.connected, [self.client])
        self.assertEqual(self.sent(), b"")


class TestScreenSharingWakeUp(TestCase):
    PEER = IPv4Address("TCP", "10.0.0.5", 5901)

    def setUp(self) -> None:
        self.reactor = MemoryReactorClock()
        self.enterContext(mock.patch("vncdotool.screensharing.reactor", self.reactor))

    def logIn(self, version: bytes = b"003.889", peer: object = PEER) -> VNCDoToolClient:
        client = VNCDoToolFactory().buildProtocol(None)
        client.makeConnection(StringTransport(peerAddress=peer))
        client.dataReceived(b"RFB " + version + b"\n" + b"\x01\x01" + bytes(4))
        assert client.transport.value().endswith(b"\x01\x01")
        return client

    def test_a_silent_server_is_sent_a_second_connection_that_closes(self) -> None:
        self.logIn()

        with mock.patch(
            "vncdotool.screensharing.HostnameEndpoint", wraps=HostnameEndpoint
        ) as endpoint:
            self.reactor.advance(screensharing.WAKE_SECONDS)

        endpoint.assert_called_once_with(self.reactor, "10.0.0.5", 5901)
        ((_, _, factory, _, _),) = self.reactor.tcpClients
        second = StringTransport()
        factory.buildProtocol(None).makeConnection(second)
        assert second.disconnecting

    def test_a_server_that_answers_is_left_alone(self) -> None:
        client = self.logIn()
        client.dataReceived(TestVNCDoToolClient.MSG_INIT)

        self.reactor.advance(screensharing.WAKE_SECONDS)

        assert not self.reactor.tcpClients

    def test_a_lost_connection_ends_the_wait(self) -> None:
        client = self.logIn()
        client.factory.deferred.addErrback(lambda _: None)
        client.connectionLost(Failure(ConnectionDone()))

        self.reactor.advance(screensharing.WAKE_SECONDS)

        assert not self.reactor.tcpClients

    def test_a_refused_second_connection_leaves_the_first_waiting(self) -> None:
        client = self.logIn()
        self.reactor.advance(screensharing.WAKE_SECONDS)

        ((_, _, factory, _, _),) = self.reactor.tcpClients
        factory.clientConnectionFailed(None, Failure(ConnectionRefusedError()))
        client.dataReceived(TestVNCDoToolClient.MSG_INIT)

        assert client.factory.deferred.called

    def test_other_servers_are_left_alone(self) -> None:
        self.logIn(version=b"003.008")

        self.reactor.advance(screensharing.WAKE_SECONDS)

        assert not self.reactor.tcpClients

    def test_a_unix_socket_is_left_alone(self) -> None:
        self.logIn(peer=UNIXAddress(b"/tmp/vnc"))

        self.reactor.advance(screensharing.WAKE_SECONDS)

        assert not self.reactor.tcpClients


class ClockedClient(TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        patcher = mock.patch("vncdotool.client.reactor", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock(server_timeout=None)
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.screen = Image.new("RGB", (4, 4), "black")


class TestStableScreen(ClockedClient):
    """`stable` waits out a window in which nothing changed.

    A `Clock` stands in for the reactor so the window can be advanced without
    running one.
    """

    def waitStable(self, seconds, fuzz, region=None):
        d = (
            self.client.stableRegion(seconds, *region, fuzz)
            if region
            else self.client.stableScreen(seconds, fuzz)
        )
        settled: list = []
        d.addCallback(settled.append)
        return settled

    def paint(self, colour, at=(0, 0), size=(4, 4)) -> None:
        assert self.client.screen is not None
        self.client.screen.paste(Image.new("RGB", size, colour), at)
        self.client.commitUpdate([(at[0], at[1], size[0], size[1])])

    def test_settles_once_the_window_passes_with_no_change(self) -> None:
        settled = self.waitStable(1.5, 0)

        self.clock.advance(1.4)
        assert settled == []

        self.clock.advance(0.2)
        assert settled == [self.client]

    def test_a_change_restarts_the_window(self) -> None:
        settled = self.waitStable(1.0, 0)

        self.clock.advance(0.9)
        self.paint("white")
        self.clock.advance(0.9)
        assert settled == []

        self.clock.advance(0.2)
        assert settled == [self.client]

    def test_a_repaint_within_the_fuzz_does_not_restart_the_window(self) -> None:
        settled = self.waitStable(1.0, 20)

        self.clock.advance(0.9)
        self.paint((5, 5, 5))
        self.clock.advance(0.2)

        assert settled == [self.client]

    def test_a_screen_that_never_settles_fails_at_the_timeout(self) -> None:
        failed: list = []
        self.client.stableScreen(1.0, 0, timeout=1.5).addErrback(failed.append)

        for colour in ("white", "red", "blue", "black"):
            self.clock.advance(0.5)
            self.paint(colour)
        assert failed == []

        self.clock.advance(0.6)
        assert len(failed) == 1 and failed[0].check(TimeoutError)
        assert not self.clock.getDelayedCalls()

    def test_a_screen_that_settles_cancels_its_timeout(self) -> None:
        settled: list = []
        self.client.stableScreen(1.0, 0, timeout=5.0).addCallback(settled.append)

        self.clock.advance(1.1)
        assert settled == [self.client]
        assert not self.clock.getDelayedCalls()

    def test_a_window_longer_than_the_timeout_is_waited_out(self) -> None:
        settled: list = []
        self.client.stableScreen(5.0, 0, timeout=1.0).addCallback(settled.append)

        self.clock.advance(5.1)
        assert settled == [self.client]

    def test_keeps_a_request_outstanding_while_it_waits(self) -> None:
        self.waitStable(1.0, 0)
        self.client.framebufferUpdateRequest.reset_mock()

        self.paint("white")

        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=True)

    def test_asks_for_a_whole_screen_when_it_has_only_a_desktop_size(self) -> None:
        self.client.screen = None
        self.client.updateDesktopSize(4, 4)

        self.waitStable(1.0, 0)

        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=False)
        assert not self.clock.getDelayedCalls()

    def test_starts_the_window_once_a_first_frame_arrives(self) -> None:
        self.client.screen = None
        settled = self.waitStable(1.0, 0)

        self.client.screen = Image.new("RGB", (4, 4), "black")
        self.client.commitUpdate([(0, 0, 4, 4)])
        self.clock.advance(1.1)

        assert settled == [self.client]

    def test_stops_requesting_once_it_has_settled(self) -> None:
        self.waitStable(1.0, 0)
        self.clock.advance(1.1)
        self.client.framebufferUpdateRequest.reset_mock()

        self.paint("white")

        assert not self.client.framebufferUpdateRequest.called

    def test_a_region_ignores_a_change_outside_it(self) -> None:
        self.client.screen = Image.new("RGB", (8, 8), "black")
        settled = self.waitStable(1.0, 0, region=(0, 0, 4, 4))

        self.clock.advance(0.9)
        self.paint("white", at=(4, 4))
        self.clock.advance(0.2)

        assert settled == [self.client]

    def test_a_region_sees_a_change_inside_it(self) -> None:
        self.client.screen = Image.new("RGB", (8, 8), "black")
        settled = self.waitStable(1.0, 0, region=(0, 0, 4, 4))

        self.clock.advance(0.9)
        self.paint("white", at=(0, 0))
        self.clock.advance(0.2)

        assert settled == []

    def test_a_lost_connection_fails_the_result_rather_than_hanging(self) -> None:
        fired: list = []
        self.client.stableScreen(1.0, 0).addErrback(fired.append)

        self.client.connectionLost(mock.Mock())

        (failure,) = fired
        self.assertIsInstance(failure.value, ConnectionLostError)
        assert not self.clock.getDelayedCalls()

        self.clock.advance(10)
        assert len(fired) == 1


class TestStablePastATextCursor(ClockedClient):
    BAR = (40, 20, 42, 33)
    CELL = (40, 20, 48, 36)

    def setUp(self) -> None:
        super().setUp()
        self.client.screen = Image.new("RGB", (200, 100), "white")
        self.settled: list = []

    def fill(self, box, colour) -> None:
        assert self.client.screen is not None
        self.client.screen.paste(colour, box)
        self.client.commitUpdate([(0, 0, 200, 100)])

    def settles_during(self, box, colours, step=0.4, fuzz=0) -> bool:
        self.client.stableScreen(1.0, fuzz).addCallback(self.settled.append)
        for colour in colours:
            self.clock.advance(step)
            self.fill(box, colour)
        return bool(self.settled)

    def test_settles_past_a_bar_that_fades(self) -> None:
        fade = [(level, level, level) for level in range(240, 0, -30)]
        assert self.settles_during(self.BAR, fade)

    def test_settles_past_a_block_that_blinks(self) -> None:
        assert self.settles_during(self.CELL, ["black", "white"] * 3)

    def test_settles_past_an_underline_that_blinks(self) -> None:
        assert self.settles_during((40, 34, 48, 36), ["black", "white"] * 3)

    def test_settles_past_a_blink_that_varies_within_the_fuzz(self) -> None:
        blink = ["black", (254, 254, 254), (2, 2, 2), "white", (1, 1, 1), (253, 253, 253)]
        assert self.settles_during(self.CELL, blink, fuzz=5)

    def test_settles_past_a_cursor_in_a_region(self) -> None:
        self.client.stableRegion(1.0, 30, 10, 60, 60, 0).addCallback(self.settled.append)
        for colour in ["black", "white"] * 3:
            self.clock.advance(0.4)
            self.fill(self.CELL, colour)
        assert self.settled == [self.client]

    def test_waits_for_a_spinner(self) -> None:
        assert not self.settles_during(self.CELL, ["red", "green", "blue", "black"] * 3)

    def test_waits_for_a_spinner_drawn_where_a_cursor_blinked(self) -> None:
        assert not self.settles_during(self.CELL, ["black", "white", "black"], step=0.2)
        for colour in ["red", "green", "blue", "black"] * 3:
            self.clock.advance(0.4)
            self.fill(self.CELL, colour)
        assert self.settled == []

    def test_any_change_counts_in_16_bit_colour(self) -> None:
        self.client.pixel_format = PIXEL_FORMATS["rgb565"]
        self.client.stableScreen(1.0).addCallback(self.settled.append)

        self.clock.advance(0.9)
        self.fill((100, 60, 180, 76), (248, 252, 248))
        self.clock.advance(0.9)
        assert self.settled == []

    def test_waits_for_a_blink_larger_than_a_character(self) -> None:
        assert not self.settles_during((40, 20, 100, 36), ["black", "white"] * 4)

    def test_waits_for_a_bar_taller_than_a_cursor(self) -> None:
        assert not self.settles_during((40, 10, 48, 90), ["black", "white"] * 4)

    def test_waits_for_text_still_being_typed(self) -> None:
        self.client.stableScreen(1.0, 0).addCallback(self.settled.append)
        for column in range(6):
            self.clock.advance(0.4)
            self.fill((column * 10, 20, column * 10 + 3, 33), "black")

        self.clock.advance(0.9)
        assert self.settled == []
        self.clock.advance(0.2)
        assert self.settled == [self.client]

    def test_waits_for_a_change_beside_a_blinking_cursor(self) -> None:
        assert not self.settles_during(self.BAR, ["black", "white"], step=0.3)
        self.fill((100, 60, 108, 76), "black")

        self.clock.advance(0.9)
        assert self.settled == []
        self.clock.advance(0.2)
        assert self.settled == [self.client]

    def test_waits_for_a_change_drawn_over_the_cursor(self) -> None:
        assert not self.settles_during(self.BAR, ["black", "white"], step=0.3)
        self.fill((0, 0, 120, 80), "grey")

        self.clock.advance(0.9)
        assert self.settled == []
        self.clock.advance(0.2)
        assert self.settled == [self.client]


class TestWaitTimeout(ClockedClient):
    def outcome(self, d):
        fired: list = []
        d.addBoth(fired.append)
        return fired

    def repaint(self) -> None:
        self.client.commitUpdate([(0, 0, 4, 4)])

    def assertTimedOut(self, fired, message) -> None:
        assert len(fired) == 1 and fired[0].check(TimeoutError), fired
        self.assertEqual(fired[0].getErrorMessage(), message)
        assert self.client._refresh is None
        self.assertEqual(self.clock.getDelayedCalls(), [])

    @mock.patch("vncdotool.client.Image.open")
    def test_an_expect_that_never_matches_times_out_and_stops_waiting(self, image_open) -> None:
        image_open.return_value = Image.new("RGB", (4, 4), "white")
        self.client.factory.server_timeout = 2
        fired = self.outcome(self.client.expectScreen("white.png", 0))

        self.clock.advance(1)
        self.repaint()
        assert fired == []

        self.clock.advance(1)
        self.assertTimedOut(fired, "expect white.png: no match within 2s")

    @mock.patch("vncdotool.client.Image.open")
    def test_an_expect_does_not_match_a_screen_nothing_painted(self, image_open) -> None:
        image_open.return_value = Image.new("RGB", (4, 4), (0, 135, 0))
        self.client.screen = None
        self.client.updateDesktopSize(4, 4)

        fired = self.outcome(self.client.expectScreen("blank.png", 0, timeout=2))

        assert fired == []
        self.clock.advance(2)
        self.assertTimedOut(fired, "expect blank.png: no match within 2s")

    @mock.patch("vncdotool.client.Image.open")
    def test_an_expect_through_more_rounds_than_the_recursion_limit_still_times_out(
        self, image_open
    ) -> None:
        image_open.return_value = Image.new("RGB", (4, 4), "white")
        fired = self.outcome(self.client.expectScreen("white.png", 0, timeout=2))

        for _ in range(sys.getrecursionlimit() * 2):
            self.repaint()
        self.clock.advance(2)

        self.assertTimedOut(fired, "expect white.png: no match within 2s")

    @mock.patch("vncdotool.client.Image.open")
    def test_an_expect_that_matches_cancels_its_timeout(self, image_open) -> None:
        image_open.return_value = Image.new("RGB", (4, 4), "white")
        fired = self.outcome(self.client.expectScreen("white.png", 0, timeout=2))

        assert self.client.screen is not None
        self.client.screen.paste(Image.new("RGB", (4, 4), "white"))
        self.repaint()

        self.assertEqual(fired, [self.client])
        self.assertEqual(self.clock.getDelayedCalls(), [])

    def test_a_capture_that_gets_no_update_times_out(self) -> None:
        self.client.factory.server_timeout = 2
        fired = self.outcome(self.client.captureScreen("shot.png"))

        self.clock.advance(2)

        self.assertTimedOut(fired, "capture shot.png: no screen update within 2s")

    def test_a_limit_on_one_call_wins_over_the_factory(self) -> None:
        self.client.factory.server_timeout = 60
        fired = self.outcome(self.client.captureScreen("shot.png", timeout=2))

        self.clock.advance(2)

        self.assertTimedOut(fired, "capture shot.png: no screen update within 2s")

    def test_a_region_that_never_settles_names_rstable(self) -> None:
        self.client.factory.server_timeout = 1.0
        fired = self.outcome(self.client.stableRegion(1.0, 0, 0, 2, 2, 0))

        for colour in ("white", "red", "blue"):
            self.clock.advance(0.6)
            assert self.client.screen is not None
            self.client.screen.paste(Image.new("RGB", (2, 2), colour))
            self.repaint()

        self.clock.advance(0.3)
        self.assertTimedOut(fired, "rstable 1: never settled within 2s")


class TestResize(TestCase):
    """`resize` sends SetDesktopSize and reports what the server answered.

    A `Clock` stands in for the reactor so tests can assert nothing gets
    scheduled on it.
    """

    SCREEN = rfb.Screen(0x6B8B4567, 0, 0, 256, 192, 0)

    def setUp(self) -> None:
        self.clock = Clock()
        patcher = mock.patch("vncdotool.client.reactor", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock(server_timeout=None)
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.width, self.client.height = 256, 192

    def advertise(self) -> None:
        self.client.negotiated_encodings.add(rfb.Encoding.PSEUDO_EXTENDED_DESKTOP_SIZE)
        self.client.screens = (self.SCREEN,)

    def answer(self, result, width=320, height=240):
        self.client.updateExtendedDesktopSize(
            rfb.DesktopSizeReason.THIS_CLIENT,
            result,
            width,
            height,
            [rfb.Screen(0x6B8B4567, 0, 0, width, height, 0)],
        )

    def outcome(self, d):
        fired: list = []
        d.addBoth(fired.append)
        return fired

    def test_an_unanswered_resize_times_out_and_drops_the_connection(self) -> None:
        self.advertise()
        self.client.factory.server_timeout = 5
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.clock.advance(5)

        assert len(fired) == 1 and fired[0].check(TimeoutError)
        self.assertEqual(fired[0].getErrorMessage(), "resize 320 240: no answer within 5s")
        self.assertEqual(self.clock.getDelayedCalls(), [])
        self.client.transport.loseConnection.assert_called_once_with()

    def test_an_answered_resize_keeps_the_connection(self) -> None:
        self.advertise()
        self.outcome(self.client.resizeScreen(320, 240, timeout=5))

        self.answer(rfb.DesktopSizeResult.SUCCESS)
        self.clock.advance(5)

        self.client.transport.loseConnection.assert_not_called()

    def test_a_granted_resize_fires_the_result(self) -> None:
        self.advertise()
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.assertEqual(fired, [])
        self.answer(rfb.DesktopSizeResult.SUCCESS)

        self.assertEqual(fired, [self.client])
        self.assertEqual(self.clock.getDelayedCalls(), [])

    def test_the_request_carries_the_advertised_screen_id(self) -> None:
        """Wire serialization of `Screen` is test_rfb.py's job; this is
        about `_sendResize` building the right one -- the advertised id
        preserved, x/y zeroed, the new size in place of the old.
        """
        self.advertise()
        self.client.setDesktopSize = mock.Mock()

        self.client.resizeScreen(320, 240)

        self.client.setDesktopSize.assert_called_once_with(
            320, 240, [rfb.Screen(0x6B8B4567, 0, 0, 320, 240, 0)]
        )
        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=True)

    def test_a_refused_resize_fails_rather_than_going_quiet(self) -> None:
        self.advertise()
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.answer(rfb.DesktopSizeResult.PROHIBITED)

        (failure,) = fired
        self.assertIsInstance(failure.value, DesktopResizeError)
        self.assertIn("PROHIBITED", str(failure.value))

    def test_an_unadvertised_server_is_asked_before_being_told(self) -> None:
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=False)
        self.client.transport.write.assert_not_called()

        self.client.updateExtendedDesktopSize(
            rfb.DesktopSizeReason.SERVER,
            rfb.DesktopSizeResult.SUCCESS,
            256,
            192,
            [self.SCREEN],
        )
        self.client.transport.write.assert_called_once()

        self.answer(rfb.DesktopSizeResult.SUCCESS)
        self.assertEqual(fired, [self.client])

    def test_repeated_server_rectangles_send_one_request(self) -> None:
        """TigerVNC sends three server-reason rectangles before the answer to
        a request of ours.
        """
        self.client.resizeScreen(320, 240)
        for _ in range(3):
            self.client.updateExtendedDesktopSize(
                rfb.DesktopSizeReason.SERVER,
                rfb.DesktopSizeResult.SUCCESS,
                256,
                192,
                [self.SCREEN],
            )

        self.client.transport.write.assert_called_once()

    def test_a_silent_server_is_left_pending_not_timed_out(self) -> None:
        """No command in this file manufactures its own deadline; a server
        that never answers leaves the Deferred unfired, same as
        `captureScreen`/`expectScreen`/`stableScreen`/`refreshScreen` do.
        """
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.assertEqual(self.clock.getDelayedCalls(), [])
        self.clock.advance(10_000)

        self.assertEqual(fired, [])

    def test_the_size_already_in_force_sends_nothing(self) -> None:
        self.advertise()
        fired = self.outcome(self.client.resizeScreen(256, 192))

        self.assertEqual(fired, [self.client])
        self.client.transport.write.assert_not_called()
        self.assertEqual(self.clock.getDelayedCalls(), [])

    def test_a_lost_connection_fails_a_pending_resize(self) -> None:
        self.advertise()
        fired = self.outcome(self.client.resizeScreen(320, 240))

        self.client.connectionLost(mock.Mock())

        (failure,) = fired
        self.assertIsInstance(failure.value, ConnectionLostError)


class TestHandshakeTimeout(TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.enterContext(mock.patch("vncdotool.client.reactor", self.clock))
        endpoint = self.enterContext(mock.patch("vncdotool.client.HostnameEndpoint"))
        self.attempt = endpoint.return_value.connect.return_value = Deferred()
        self.factory = VNCDoToolFactory()
        self.factory.server_timeout = 5
        self.failures: list = []
        self.factory.deferred.addErrback(self.failures.append)
        factory_connect(self.factory, "vnchost", 5900, socket.AF_INET)

    def connected(self) -> VNCDoToolClient:
        client = self.factory.buildProtocol(None)
        client.transport = mock.Mock()
        self.attempt.callback(client)
        return client

    def test_an_attempt_that_never_connects_is_cancelled(self) -> None:
        self.clock.advance(5)

        assert self.attempt.called
        assert [str(f.value) for f in self.failures] == [
            "connect to vnchost:5900: no handshake within 5s"
        ]

    def test_a_connection_whose_handshake_never_finishes_is_closed(self) -> None:
        client = self.connected()

        self.clock.advance(5)

        client.transport.loseConnection.assert_called_once_with()
        assert [f.type for f in self.failures] == [TimeoutError]

    def test_the_bound_ends_with_the_handshake(self) -> None:
        client = self.connected()

        client.vncConnectionMade()

        assert not self.clock.getDelayedCalls()

    def test_the_bound_ends_with_the_connection(self) -> None:
        client = self.connected()

        client.connectionLost(Failure(ConnectionDone()))

        assert not self.clock.getDelayedCalls()
        assert [f.type for f in self.failures] == [ConnectionLostError]


def _connected(jpeg_quality):
    client = VNCDoToolClient()
    client.transport = mock.Mock()
    client.factory = mock.Mock()
    for flag in ("pseudodesktop", "last_rect", "qemu_extended_key"):
        setattr(client.factory, flag, False)
    client.factory.cursor = CursorMode.OMIT
    client.setEncodings = mock.Mock()
    client.requested_jpeg_quality = jpeg_quality
    client.vncConnectionMade()
    return client.setEncodings.call_args.args[0]


class TestJpegQualityIsOptional(TestCase):
    def test_no_level_offers_no_pseudo_encoding(self):
        offered = _connected(None)

        assert not [enc for enc in offered if -32 <= enc <= -23]


class JpegQualityLevel:
    level: int

    def test_offers_the_pseudo_encoding_that_carries_it(self) -> None:
        # Level 0 is -32 (low) up to level 9 at -23 (specs/tight-wire.md section 8).
        offered = _connected(self.level)

        assert offered[-1] == -32 + self.level


class TestKeymapImport(TestCase):
    def test_client_exports_the_keymap(self) -> None:
        from vncdotool.client import KEYMAP

        self.assertIs(KEYMAP, keys.KEYMAP)


DECODED_KEYS = {
    "lowercase_name": ("return", [Key.Return]),
    "x_Return": ("Return", [Key.Return]),
    "x_BackSpace": ("BackSpace", [Key.BackSpace]),
    "x_Escape": ("Escape", [Key.Escape]),
    "x_Page_Down": ("Page_Down", [Key.PageDown]),
    "x_Prior": ("Prior", [Key.PageUp]),
    "x_KP_Enter": ("KP_Enter", [Key.KP_Enter]),
    "x_Control_R": ("Control_R", [Key.ControlRight]),
    "super": ("super", [Key.Super_L]),
    "mac_cmd": ("cmd-c", [Key.Super_L, ord("c")]),
    "mac_command": ("Command-c", [Key.Super_L, ord("c")]),
    "mac_option": ("option-left", [Key.MetaLeft, Key.Left]),
    "plus_combo": ("ctrl+s", [Key.ControlLeft, ord("s")]),
    "plus_combo_mixed_case": ("ctrl+Shift+T", [Key.ControlLeft, Key.ShiftLeft, ord("T")]),
    "dash_combo": ("ctrl-alt-del", [Key.ControlLeft, Key.AltLeft, Key.Delete]),
    "literal_minus_in_combo": ("ctrl--", [Key.ControlLeft, ord("-")]),
    "literal_plus_in_combo": ("shift-+", [Key.ShiftLeft, ord("+")]),
    "plus_name": ("ctrl+plus", [Key.ControlLeft, ord("+")]),
    "lone_minus": ("-", [ord("-")]),
    "lone_plus": ("+", [ord("+")]),
    "capital_letter": ("A", [ord("A")]),
}


class DecodesKey:
    combo: str
    keysyms: list[int]

    def test_decodes_to_its_keysyms(self) -> None:
        self.assertEqual(Keyboard().decode(self.combo), self.keysyms)


class TestMacKeyboard(TestCase):
    def setUp(self) -> None:
        self.keyboard = MacKeyboard()

    def test_option_sends_the_character_it_types(self) -> None:
        self.assertEqual(self.keyboard.decode("option-x"), [Key.MetaLeft, char_keysym("≈")])

    def test_command_with_option_sends_the_key_itself(self) -> None:
        self.assertEqual(
            self.keyboard.decode("cmd-option-x"), [Key.Super_L, Key.MetaLeft, ord("x")]
        )

    def test_option_with_a_named_key_sends_the_key_itself(self) -> None:
        self.assertEqual(self.keyboard.decode("option-left"), [Key.MetaLeft, Key.Left])

    def test_releases_what_it_held_after_command_goes_down(self) -> None:
        sent = self.keyboard.hold("option-x")
        self.keyboard.hold("cmd")
        self.assertEqual(self.keyboard.release("option-x"), sent)

    def test_releases_what_it_held_after_command_comes_up(self) -> None:
        self.keyboard.hold("cmd")
        sent = self.keyboard.hold("option-e")
        self.keyboard.release("cmd")
        self.assertEqual(self.keyboard.release("option-e"), sent)

    def test_refuses_a_key_that_would_lose_option(self) -> None:
        with self.assertRaisesRegex(UnsupportedKeyError, "option-e"):
            self.keyboard.decode("option-e")

    def test_command_held_separately_allows_the_key_until_released(self) -> None:
        self.keyboard.hold("cmd")
        self.assertEqual(self.keyboard.decode("option-e"), [Key.MetaLeft, ord("e")])
        self.keyboard.release("cmd")
        with self.assertRaises(UnsupportedKeyError):
            self.keyboard.decode("option-e")


class TestKeyboardForServer(TestCase):
    def connected(self, handshake: bytes) -> VNCDoToolClient:
        client = VNCDoToolClient()
        client.factory = VNCDoToolFactory()
        client.transport = mock.Mock()
        client.keyEvent = mock.Mock()
        client._packet = bytearray(handshake)
        client._handleInitial()
        client._handleServerInit(TestVNCDoToolClient.MSG_INIT)
        return client

    def test_screen_sharing_gets_a_mac_keyboard(self) -> None:
        client = self.connected(b"RFB 003.889\n")
        client.keyDown("cmd")
        client.keyPress("option-e")
        client.keyUp("cmd")
        with self.assertRaises(UnsupportedKeyError):
            client.keyPress("option-e")

    def test_another_server_gets_the_key_itself(self) -> None:
        client = self.connected(b"RFB 003.008\n")
        client.keyPress("option-x")
        client.keyEvent.assert_any_call(ord("x"), down=True)


SCALED_SCREENS = (
    ((3440, 1440), (1024, 768)),
    ((1600, 1200), (333, 333)),
    ((1024, 768), (333, 333)),
    ((1005, 1000), (1280, 720)),
    ((2560, 1440), (1920, 1080)),
)


class ScaledScreen:
    native: tuple[int, int]
    box: tuple[int, int]

    def test_the_whole_scaled_screen_maps_onto_the_screen(self) -> None:
        client = TestScale.client(*self.native, self.box)
        width, height = client._renderDownscaled(None, client.scale_factor).size
        self.assertLessEqual(width, self.box[0])
        self.assertLessEqual(height, self.box[1])
        _, _, right, bottom = client._nativeBox((0, 0, width, height), client.scale_factor)
        self.assertLessEqual(right, self.native[0])
        self.assertLessEqual(bottom, self.native[1])

    def test_every_scaled_point_maps_back_to_itself(self) -> None:
        client = TestScale.client(*self.native, self.box)
        width, height = client._renderDownscaled(None, client.scale_factor).size
        for i in range(max(width, height)):
            x, y = min(i, width - 1), min(i, height - 1)
            native = client.toNative(x, y)
            self.assertLess(native[0], self.native[0])
            self.assertLess(native[1], self.native[1])
            client.x, client.y = native
            self.assertEqual(client.pointer, (x, y))


COMMANDS_AFTER_CONNECTION_LOST = (
    ("refreshScreen", ()),
    ("captureScreen", (io.BytesIO(),)),
    ("expectScreen", ("something.png",)),
    ("stableScreen", (1.0,)),
    ("resizeScreen", (640, 480)),
    ("keyPress", ("a",)),
    ("keyDown", ("shift",)),
    ("keyUp", ("shift",)),
    ("mousePress", (1,)),
    ("mouseScroll", ("down",)),
    ("mouseDown", (1,)),
    ("mouseUp", (1,)),
    ("mouseMove", (10, 20)),
    ("mouseDrag", (10, 20)),
    ("paste", ("text",)),
)


class CommandAfterConnectionLost:
    command: str
    args: tuple

    @mock.patch("PIL.Image.open")
    def test_fails_with_ConnectionLostError_and_sends_nothing(self, image_open) -> None:
        image_open.return_value.__enter__.return_value = Image.new("RGB", (11, 22))
        client = VNCDoToolClient()
        transport = client.transport = mock.Mock()
        client.factory = mock.Mock(server_timeout=None)
        client.factory.force_caps = False
        client._packet = bytearray(TestVNCDoToolClient.MSG_HANDSHAKE)
        client._handleInitial()
        client._handleServerInit(TestVNCDoToolClient.MSG_INIT)
        client.vncConnectionMade()
        client.connectionLost(mock.Mock())
        transport.reset_mock()

        failed: list = []
        maybeDeferred(getattr(client, self.command), *self.args).addErrback(failed.append)

        (failure,) = failed
        self.assertIsInstance(failure.value, ConnectionLostError)
        transport.write.assert_not_called()


INPUT_COMMANDS = (
    ("keyPress", ("a",)),
    ("keyDown", ("shift",)),
    ("keyUp", ("shift",)),
    ("typeSecret", ("ab",)),
    ("mouseMove", (10, 20)),
    ("mousePress", (1,)),
    ("mouseDown", (1,)),
    ("mouseUp", (1,)),
    ("mouseScroll", ("down",)),
    ("paste", ("text",)),
)


class InputCommand:
    command: str
    args: tuple

    def test_is_sent_at_once_and_returns_a_deferred_with_the_client(self) -> None:
        client = VNCDoToolClient()
        client.transport = mock.Mock()
        client.factory = mock.Mock(force_caps=False)
        client.mouseMove(1, 1)
        client.transport.reset_mock()

        returned = getattr(client, self.command)(*self.args)

        client.transport.write.assert_called()
        self.assertIsInstance(returned, Deferred)
        self.assertIs(returned.result, client)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(tests)
    for command, args in COMMANDS_AFTER_CONNECTION_LOST:
        case = type(
            f"TestAfterConnectionLost_{command}",
            (CommandAfterConnectionLost, TestCase),
            {"command": command, "args": args},
        )
        suite.addTest(case("test_fails_with_ConnectionLostError_and_sends_nothing"))
    for command, args in INPUT_COMMANDS:
        case = type(
            f"TestInputCommand_{command}",
            (InputCommand, TestCase),
            {"command": command, "args": args},
        )
        suite.addTest(case("test_is_sent_at_once_and_returns_a_deferred_with_the_client"))
    for name, (combo, keysyms) in DECODED_KEYS.items():
        case = type(
            f"TestDecodesKey_{name}", (DecodesKey, TestCase), {"combo": combo, "keysyms": keysyms}
        )
        suite.addTest(case("test_decodes_to_its_keysyms"))
    for level in range(len(JPEG_QUALITY_ENCODINGS)):
        name = f"TestJpegQualityLevel_{level}"
        case = type(name, (JpegQualityLevel, TestCase), {"level": level})
        suite.addTest(case("test_offers_the_pseudo_encoding_that_carries_it"))
    for native, box in SCALED_SCREENS:
        name = f"TestScaledScreen_{native[0]}x{native[1]}_in_{box[0]}x{box[1]}"
        case = type(name, (ScaledScreen, TestCase), {"native": native, "box": box})
        suite.addTest(case("test_the_whole_scaled_screen_maps_onto_the_screen"))
        suite.addTest(case("test_every_scaled_point_maps_back_to_itself"))
    return suite
