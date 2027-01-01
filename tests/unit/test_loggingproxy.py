"""Unit coverage for vnclog's proxy halves.

Both protocol classes are driven directly on mocked transports through a
scripted handshake, so the observer client runs for real without a reactor.
"""

from __future__ import annotations

import dataclasses
import io
import logging
import socket
import tempfile
import unittest
from pathlib import Path
from struct import pack
from unittest import TestCase, mock

from twisted.internet.defer import Deferred
from twisted.python.failure import Failure

from vncdotool import pixelformat, websocket
from vncdotool.const import AuthTypes, Encoding, MsgC2S, MsgS2C, QemuClientMessage
from vncdotool.loggingproxy import (
    VNCLoggingClientProxy,
    VNCLoggingServerFactory,
    VNCLoggingServerProxy,
)

VERSION_33 = b"RFB 003.003\n"
VERSION_38 = b"RFB 003.008\n"
NATIVE = pixelformat.PIXEL_FORMATS["bgrx8888"]
RGB565 = pixelformat.PIXEL_FORMATS["rgb565"]

RED_565 = b"\x00\xf8"
BLUE_565 = b"\x1f\x00"

AUTH_OK = bytes(4)
SERVER_INIT = pack("!HH16sI", 2, 1, NATIVE.to_bytes(), 4) + b"test"

KEY_A_DOWN = pack("!BBxxI", MsgC2S.KEY_EVENT, 1, ord("a"))
KEY_S_DOWN = pack("!BBxxI", MsgC2S.KEY_EVENT, 1, ord("s"))
QEMU_SHIFT_DOWN = pack(
    "!BBHII", MsgC2S.QEMU_CLIENT_MESSAGE, QemuClientMessage.EXTENDED_KEY_EVENT, 1, 0xFFE1, 42
)
SET_ENCODINGS = pack("!BxHii", MsgC2S.SET_ENCODING, 2, Encoding.TIGHT, Encoding.PSEUDO_CURSOR)
SET_DESKTOP_SIZE = pack("!BxHHBxIHHHHI", MsgC2S.SET_DESKTOP_SIZE, 800, 600, 1, 1, 0, 0, 800, 600, 0)


def raw_update(x: int, y: int, w: int, h: int, pixels: bytes) -> bytes:
    return (
        pack("!BxH", MsgS2C.FRAMEBUFFER_UPDATE, 1)
        + pack("!HHHHi", x, y, w, h, Encoding.RAW)
        + pixels
    )


class LoginPair(TestCase):
    def setUp(self) -> None:
        self.factory = VNCLoggingServerFactory("localhost", 5900)
        self.vdo = self.factory.output = io.StringIO()

        self.server_proxy = VNCLoggingServerProxy()
        self.server_proxy.transport = mock.Mock()
        self.server_proxy.factory = self.factory
        self.client_proxy = VNCLoggingClientProxy()
        self.client_proxy.transport = mock.Mock()
        self.server_proxy.peer = self.client_proxy
        self.client_proxy.peer = self.server_proxy

        self.server_proxy.connectionMade()

    def exchange(self, *steps: tuple[str, bytes]) -> None:
        proxies = {"s2c": self.client_proxy, "c2s": self.server_proxy}
        for direction, data in steps:
            proxies[direction].dataReceived(data)

    def recorded_keys(self) -> list[str]:
        words = self.vdo.getvalue().split()
        return [key for action, key in zip(words, words[1:]) if action == "keydown"]


class TestFilePerClient(TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.factory = VNCLoggingServerFactory("localhost", 5900)
        self.factory.output = directory.name
        clock = mock.patch("vncdotool.loggingproxy.time.strftime", return_value="241213-093000")
        clock.start()
        self.addCleanup(clock.stop)

    def viewer(self) -> VNCLoggingServerProxy:
        viewer = VNCLoggingServerProxy()
        viewer.factory = self.factory
        viewer.transport = mock.Mock()
        viewer.connectionMade()
        return viewer

    def test_overlapping_viewers_each_keep_their_own_recording(self) -> None:
        with mock.patch.object(VNCLoggingServerProxy, "_connectOutbound"):
            first, second = self.viewer(), self.viewer()
        first.handle_keyEvent(ord("a"), True)
        first.connectionLost()
        second.handle_keyEvent(ord("b"), True)
        second.connectionLost()

        self.assertIn("keydown a", (self.output / "241213-093000.vdo").read_text())
        self.assertIn("keydown b", (self.output / "241213-093000-2.vdo").read_text())


class TestLogin(LoginPair):
    def assert_only_the_session_is_recorded(
        self, security_type: AuthTypes, *login: tuple[str, bytes]
    ) -> None:
        with self.assertLogs("vncdotool.loggingproxy", level=logging.DEBUG) as logged:
            self.exchange(*login)
            self.exchange(("c2s", b"\x01"), ("s2c", SERVER_INIT), ("c2s", KEY_A_DOWN))

        self.assertEqual(
            [record.getMessage() for record in logged.records],
            [f"Client selected {security_type}", "Client shares: 1"],
        )
        self.assertEqual(self.recorded_keys(), ["a"])
        assert self.client_proxy.vnclog is not None
        self.assertEqual(self.client_proxy.vnclog.name, b"test")

    def test_ard_credentials_are_not_read_as_messages(self) -> None:
        key_len = 8
        self.assert_only_the_session_is_recorded(
            AuthTypes.DIFFIE_HELLMAN,
            ("s2c", VERSION_38),
            ("c2s", VERSION_38),
            ("s2c", bytes([1, AuthTypes.DIFFIE_HELLMAN])),
            ("c2s", bytes([AuthTypes.DIFFIE_HELLMAN])),
            ("s2c", pack("!HH", 2, key_len) + bytes(2 * key_len)),
            ("c2s", b"\x01" + KEY_S_DOWN * 16 + bytes(7)),
            ("s2c", AUTH_OK),
        )

    def test_a_33_vnc_auth_response_needs_no_option(self) -> None:
        self.assert_only_the_session_is_recorded(
            AuthTypes.VNC_AUTHENTICATION,
            ("s2c", VERSION_33),
            ("c2s", VERSION_33),
            ("s2c", pack("!I", AuthTypes.VNC_AUTHENTICATION) + bytes(16)),
            ("c2s", b"\x01" + KEY_S_DOWN + bytes(7)),
            ("s2c", AUTH_OK),
        )

    def test_a_33_login_without_a_password_is_recorded(self) -> None:
        self.assert_only_the_session_is_recorded(
            AuthTypes.NONE,
            ("s2c", VERSION_33),
            ("c2s", VERSION_33),
            ("s2c", pack("!I", AuthTypes.NONE)),
        )

    def test_a_38_vnc_auth_login_is_recorded(self) -> None:
        self.assert_only_the_session_is_recorded(
            AuthTypes.VNC_AUTHENTICATION,
            ("s2c", VERSION_38),
            ("c2s", VERSION_38),
            ("s2c", bytes([1, AuthTypes.VNC_AUTHENTICATION])),
            ("c2s", bytes([AuthTypes.VNC_AUTHENTICATION])),
            ("s2c", bytes(16)),
            ("c2s", b"\x01" + KEY_S_DOWN + bytes(7)),
            ("s2c", AUTH_OK),
        )

    def test_a_mac_viewer_version_is_followed(self) -> None:
        version = b"RFB 003.889\n"
        self.assert_only_the_session_is_recorded(
            AuthTypes.NONE,
            ("s2c", version),
            ("c2s", version),
            ("s2c", bytes([1, AuthTypes.NONE])),
            ("c2s", bytes([AuthTypes.NONE])),
            ("s2c", AUTH_OK),
        )

    def test_both_streams_split_where_client_init_was_sent_early(self) -> None:
        self.exchange(
            ("s2c", VERSION_38),
            ("c2s", VERSION_38 + bytes([AuthTypes.NONE]) + b"\x01" + KEY_A_DOWN),
            ("s2c", bytes([1, AuthTypes.NONE]) + AUTH_OK + SERVER_INIT),
        )

        self.assertEqual(self.recorded_keys(), ["a"])
        assert self.client_proxy.vnclog is not None
        self.assertEqual(self.client_proxy.vnclog.name, b"test")

    def test_a_login_it_cannot_follow_is_reported_once_and_records_nothing(self) -> None:
        response = b"\x01" + KEY_S_DOWN * 3
        with self.assertLogs("vncdotool.loggingproxy", level=logging.WARNING) as logged:
            self.exchange(
                ("s2c", VERSION_38),
                ("c2s", VERSION_38),
                ("s2c", bytes([1, AuthTypes.TIGHT])),
                ("c2s", bytes([AuthTypes.TIGHT])),
                ("s2c", bytes(8)),
                ("c2s", response),
                ("c2s", KEY_A_DOWN),
            )

        self.assertEqual(len(logged.records), 1)
        self.assertIn("tight(16)", logged.output[0])
        self.assertEqual(self.vdo.getvalue(), "")
        self.client_proxy.transport.write.assert_any_call(response)


class ProxyPair(LoginPair):
    def setUp(self) -> None:
        super().setUp()
        self.client_proxy.dataReceived(VERSION_38)
        self.server_proxy.dataReceived(VERSION_38)
        self.client_proxy.dataReceived(bytes([1, AuthTypes.NONE]))
        self.server_proxy.dataReceived(bytes([AuthTypes.NONE]))
        self.client_proxy.dataReceived(b"\x00\x00\x00\x00")
        self.server_proxy.dataReceived(b"\x01")  # ClientInit: starts the observer
        self.client_proxy.dataReceived(SERVER_INIT)

        self.observer = self.client_proxy.vnclog
        assert self.observer is not None

    def recorded(self) -> str:
        return self.vdo.getvalue()

    def setPixelFormat(self, pixel_format: pixelformat.PixelFormat) -> None:
        self.server_proxy.dataReceived(
            pack("!Bxxx16s", MsgC2S.SET_PIXEL_FORMAT, pixel_format.to_bytes())
        )


class TestObserverPixelFormat(ProxyPair):
    def test_observer_starts_at_the_format_serverinit_announced(self) -> None:
        self.assertEqual(self.observer.pixel_format, NATIVE)

    def test_observer_adopts_a_format_the_client_asks_for(self) -> None:
        self.setPixelFormat(RGB565)

        self.assertEqual(self.observer.pixel_format, RGB565)
        self.assertEqual(self.observer._image_mode, pixelformat.raw_mode(RGB565))

    def test_observer_decodes_the_stream_at_the_new_format(self) -> None:
        """Two updates, so the second only parses if the first consumed the
        right number of bytes: at the native 4 bytes per pixel the observer
        eats into the next message and desynchronises for good.
        """
        self.setPixelFormat(RGB565)

        self.client_proxy.dataReceived(raw_update(0, 0, 2, 1, RED_565 + BLUE_565))
        self.client_proxy.dataReceived(raw_update(0, 0, 2, 1, BLUE_565 + RED_565))

        self.assertFalse(self.observer._aborted)
        assert self.observer.screen is not None
        self.assertEqual(
            [self.observer.screen.getpixel((0, 0)), self.observer.screen.getpixel((1, 0))],
            [(0, 0, 255), (255, 0, 0)],
        )

    def test_a_format_the_observer_cannot_unpack_fails_it_cleanly(self) -> None:
        """The real client is free to ask for something vncdotool cannot
        decode; that must not raise out of the proxy's parser.
        """
        with self.assertLogs("vncdotool.loggingproxy", level=logging.ERROR):
            self.setPixelFormat(dataclasses.replace(RGB565, truecolor=False))

        self.assertTrue(self.observer._aborted)


class TestObserverEncodingsOffered(ProxyPair):
    def setEncodings(self, *encodings: int) -> None:
        self.server_proxy.dataReceived(
            pack("!BxH", MsgC2S.SET_ENCODING, len(encodings))
            + b"".join(pack("!i", e) for e in encodings)
        )

    def setUp(self) -> None:
        super().setUp()
        self.observer.encodingsOffered = mock.Mock()

    def test_a_pseudo_encoding_reaches_the_observer(self) -> None:
        """Encoding types are signed on the wire and every pseudo-encoding is
        negative, so reading them unsigned puts SetEncodings past the end of
        the enum and takes the proxy down with it.
        """
        self.setEncodings(Encoding.TIGHT, Encoding.PSEUDO_CURSOR)

        self.observer.encodingsOffered.assert_called_once_with(
            frozenset({Encoding.TIGHT, Encoding.PSEUDO_CURSOR})
        )

    def test_an_encoding_with_no_name_is_dropped_not_raised(self) -> None:
        """A client may offer a vendor encoding this enum has never heard of."""
        self.setEncodings(Encoding.RAW, 0x12345678)

        self.observer.encodingsOffered.assert_called_once_with(frozenset({Encoding.RAW}))


class TestObserverPerViewer(ProxyPair):
    def test_a_later_viewer_gets_an_observer_of_its_own(self) -> None:
        with self.assertNoLogs("vncdotool.loggingproxy", level=logging.WARNING):
            self.client_proxy.startLogging(self.server_proxy)
            self.client_proxy.dataReceived(SERVER_INIT[:-4] + b"next")

        assert self.client_proxy.vnclog is not None
        self.assertEqual(self.client_proxy.vnclog.name, b"next")
        self.assertIsNot(self.client_proxy.vnclog.factory, self.observer.factory)


class TestObserverFailureIsReported(ProxyPair):
    def test_an_unreadable_server_message_is_reported_not_raised(self) -> None:
        unknown_message = bytes([250])

        with self.assertLogs("vncdotool.loggingproxy", level=logging.ERROR) as logged:
            self.client_proxy.dataReceived(unknown_message)

        self.assertIn(
            "the server sent the XVP_SERVER_MESSAGE (250) message",
            "\n".join(logged.output),
        )
        self.assertTrue(self.observer._aborted)
        # The byte still reached the real client: only the observer gave up.
        self.server_proxy.transport.write.assert_any_call(unknown_message)


class TestClientCutText(ProxyPair):
    def test_parses_and_delivers_its_text(self) -> None:
        self.server_proxy.handle_clientCutText = mock.Mock()
        text = b"hello clipboard"

        self.server_proxy.dataReceived(pack("!BxxxI", MsgC2S.CLIENT_CUT_TEXT, len(text)) + text)

        self.server_proxy.handle_clientCutText.assert_called_once_with(text)
        self.assertEqual(self.server_proxy.buffer, bytearray())

    def test_text_arriving_after_the_header_is_still_delivered(self) -> None:
        self.server_proxy.handle_clientCutText = mock.Mock()
        text = b"split clipboard"

        self.server_proxy.dataReceived(pack("!BxxxI", MsgC2S.CLIENT_CUT_TEXT, len(text)))
        self.server_proxy.handle_clientCutText.assert_not_called()
        self.server_proxy.dataReceived(text)

        self.server_proxy.handle_clientCutText.assert_called_once_with(text)


class TestQemuClientMessage(ProxyPair):
    def test_extended_key_event_parses_without_raising(self) -> None:
        self.server_proxy.handle_keyEventExtended = mock.Mock()

        self.server_proxy.dataReceived(QEMU_SHIFT_DOWN)

        self.server_proxy.handle_keyEventExtended.assert_called_once_with(0xFFE1, 1, 42)

    def test_a_key_in_the_same_read_as_an_extended_key_event_is_recorded(self) -> None:
        self.server_proxy.dataReceived(QEMU_SHIFT_DOWN + KEY_A_DOWN)

        self.assertIn("keydown a", self.recorded())


class TestMessageSplitAcrossReads(ProxyPair):
    def test_a_message_split_across_two_reads_is_not_stalled_on_an_extra_byte(self) -> None:
        self.server_proxy.handle_keyEvent = mock.Mock()
        message = pack("!BBxxI", MsgC2S.KEY_EVENT, 1, 65)  # 8 bytes total

        self.server_proxy.dataReceived(message[:7])
        self.server_proxy.handle_keyEvent.assert_not_called()
        self.server_proxy.dataReceived(message[7:])

        self.server_proxy.handle_keyEvent.assert_called_once_with(65, 1)

    def test_a_key_after_a_split_set_encodings_is_recorded(self) -> None:
        self.server_proxy.dataReceived(SET_ENCODINGS[:6])
        self.server_proxy.dataReceived(SET_ENCODINGS[6:] + KEY_A_DOWN)

        self.assertIn("keydown a", self.recorded())

    def test_messages_arriving_a_byte_at_a_time_are_each_delivered_once(self) -> None:
        self.server_proxy.handle_setEncodings = mock.Mock()
        self.server_proxy.handle_clientFence = mock.Mock()
        fence = pack("!BxxxIB", MsgC2S.CLIENT_FENCE, 1, 3) + b"abc"

        for byte in SET_ENCODINGS + fence + SET_DESKTOP_SIZE + QEMU_SHIFT_DOWN + KEY_A_DOWN:
            self.server_proxy.dataReceived(bytes([byte]))

        self.server_proxy.handle_setEncodings.assert_called_once_with(
            (Encoding.TIGHT, Encoding.PSEUDO_CURSOR)
        )
        self.server_proxy.handle_clientFence.assert_called_once_with(1, b"abc")
        self.assertEqual(self.recorded().count("keydown"), 2)
        self.assertEqual(self.server_proxy.buffer, bytearray())


class TestKeyAfterAnUnrecordedMessage(ProxyPair):
    def assertKeyRecordedAfter(self, message: bytes) -> None:
        self.server_proxy.dataReceived(message)
        self.server_proxy.dataReceived(KEY_A_DOWN)

        self.assertIn("keydown a", self.recorded())

    def test_resize(self) -> None:
        self.assertKeyRecordedAfter(SET_DESKTOP_SIZE)

    def test_enable_continuous_updates(self) -> None:
        self.assertKeyRecordedAfter(
            pack("!BBHHHH", MsgC2S.ENABLE_CONTINUOUS_UPDATES, 1, 0, 0, 800, 600)
        )

    def test_extended_clipboard(self) -> None:
        self.assertKeyRecordedAfter(pack("!BxxxiI", MsgC2S.CLIENT_CUT_TEXT, -4, 1 << 25))

    def test_qemu_audio_format_then_enable(self) -> None:
        header = MsgC2S.QEMU_CLIENT_MESSAGE, QemuClientMessage.AUDIO
        self.assertKeyRecordedAfter(
            pack("!BBHBBI", *header, 2, 3, 2, 44100) + pack("!BBH", *header, 0)
        )


class TestOutboundConnectDispatch(TestCase):
    def setUp(self) -> None:
        self.factory = VNCLoggingServerFactory("localhost", 5900)
        self.server_proxy = VNCLoggingServerProxy()
        self.server_proxy.transport = mock.Mock()
        self.server_proxy.factory = self.factory

    def test_a_plain_host_dials_over_tcp(self) -> None:
        with mock.patch("vncdotool.loggingproxy.reactor") as mock_reactor:
            self.server_proxy._connectOutbound()

        mock_reactor.connectTCP.assert_called_once()
        host, port, client = mock_reactor.connectTCP.call_args.args
        self.assertEqual((host, port), ("localhost", 5900))
        self.assertIs(client.server, self.server_proxy)

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "needs AF_UNIX")
    def test_a_unix_socket_path_dials_through_a_unix_endpoint(self) -> None:
        self.factory.address_family = socket.AF_UNIX
        self.factory.host = "/tmp/vnc.sock"

        with (
            mock.patch("vncdotool.loggingproxy.reactor") as mock_reactor,
            mock.patch("vncdotool.loggingproxy.UNIXClientEndpoint") as mock_endpoint,
        ):
            self.server_proxy._connectOutbound()

        mock_reactor.connectTCP.assert_not_called()
        mock_endpoint.assert_called_once_with(mock_reactor, "/tmp/vnc.sock")
        (client,) = mock_endpoint.return_value.connect.call_args.args
        self.assertIs(client.server, self.server_proxy)

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "needs AF_UNIX")
    def test_a_unix_socket_connect_failure_reaches_clientConnectionFailed(self) -> None:
        self.factory.address_family = socket.AF_UNIX
        self.factory.host = "/tmp/vnc.sock"

        with (
            mock.patch("vncdotool.loggingproxy.reactor"),
            mock.patch("vncdotool.loggingproxy.UNIXClientEndpoint") as mock_endpoint,
        ):
            deferred: Deferred[None] = Deferred()
            mock_endpoint.return_value.connect.return_value = deferred
            self.server_proxy._connectOutbound()

            client = mock_endpoint.return_value.connect.call_args.args[0]
            client.clientConnectionFailed = mock.Mock()
            failure = Failure(FileNotFoundError("/tmp/vnc.sock"))
            deferred.errback(failure)

        client.clientConnectionFailed.assert_called_once_with(None, failure)

    def test_a_websocket_url_dials_through_websocket_connect(self) -> None:
        self.factory.address_family = websocket.WEBSOCKET
        self.factory.host = "ws://example.com/vnc"

        with (
            mock.patch("vncdotool.loggingproxy.reactor") as mock_reactor,
            mock.patch("vncdotool.loggingproxy.websocket.connect") as mock_connect,
        ):
            self.server_proxy._connectOutbound()

        mock_reactor.connectTCP.assert_not_called()
        mock_connect.assert_called_once()
        reactor_arg, client, url = mock_connect.call_args.args
        self.assertIs(reactor_arg, mock_reactor)
        self.assertEqual(url, "ws://example.com/vnc")
        self.assertIs(client.server, self.server_proxy)

    def test_the_capture_hides_the_login_and_query_of_its_server(self) -> None:
        self.factory.server_address = "ws://al:pw@h:1/x?password=y"
        self.factory.capture_path = "capture.zip"

        with mock.patch.object(self.server_proxy, "_connectOutbound"):
            self.server_proxy.connectionMade()

        assert self.server_proxy.capture is not None
        self.assertEqual(
            self.server_proxy.capture.meta("")["server"], "ws://<redacted>@h:1/x?<redacted>"
        )

    def test_a_websocket_connect_failure_reaches_clientConnectionFailed(self) -> None:
        self.factory.address_family = websocket.WEBSOCKET
        self.factory.host = "ws://example.com/vnc"

        with (
            mock.patch("vncdotool.loggingproxy.reactor"),
            mock.patch("vncdotool.loggingproxy.websocket.connect") as mock_connect,
        ):
            deferred: Deferred[None] = Deferred()
            mock_connect.return_value = deferred
            self.server_proxy._connectOutbound()

            client = mock_connect.call_args.args[1]
            client.clientConnectionFailed = mock.Mock()
            failure = Failure(ConnectionRefusedError("refused"))
            deferred.errback(failure)

        client.clientConnectionFailed.assert_called_once_with(None, failure)
