import unittest
import warnings
from struct import pack
from typing import Callable
from unittest import TestCase, mock

from twisted.internet.error import ConnectionDone
from twisted.python.failure import Failure

from vncdotool import rfb, vencrypt
from vncdotool.keys import Key


# RFC 6143 section 7.5: what each client message is on the wire.
CLIENT_MESSAGES = {
    "setPixelFormat": (
        lambda c: c.setPixelFormat(rfb.PixelFormat(16, 16, False, True, 31, 63, 31, 11, 5, 0)),
        "00 000000 10 10 00 01 001f 003f 001f 0b 05 00 000000",
    ),
    "setEncodings": (
        lambda c: c.setEncodings([rfb.Encoding.ZRLE, rfb.Encoding.PSEUDO_CURSOR]),
        "02 00 0002 00000010 ffffff11",
    ),
    "framebufferUpdateRequest": (
        lambda c: c.framebufferUpdateRequest(1, 2, 3, 4, incremental=True),
        "03 01 0001 0002 0003 0004",
    ),
    "keyEvent_down": (lambda c: c.keyEvent(0xFF0D, down=True), "04 01 0000 0000ff0d"),
    "keyEvent_up": (lambda c: c.keyEvent(0xFF0D, down=False), "04 00 0000 0000ff0d"),
    "pointerEvent": (lambda c: c.pointerEvent(0x102, 0x304, 5), "05 05 0102 0304"),
    "clientCutText": (lambda c: c.clientCutText("h\u00e9"), "06 000000 00000002 68e9"),
}


class TestRFB(TestCase):
    def setUp(self) -> None:
        self.client = rfb.RFBClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock()

    def test_auth_invalid(self):
        self.client._packet += b"X"
        self.client._handler()
        self.client.transport.loseConnection.assert_called_once()

    def test_invalid_server_response_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._packet += b"X"
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        assert self.client._aborted

    def test_unknown_security_types_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._packet += (
            b"RFB 003.007\n"  # header
            b"\x01"  # num-auth-types
            b"\x7f"  # an auth type we do not support
        )
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        assert self.client._aborted

    def test_unknown_auth_type_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._packet += (
            b"RFB 003.003\n"  # header
            b"\x00\x00\x00\x7f"  # an auth type we do not support
        )
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        assert self.client._aborted

    def test_unknown_message_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._handleConnection(b"\x7f")
        self.client.vncProtocolError.assert_called_once()
        assert self.client._aborted

    def test_connection_refused_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._handleConnMessage(b"Too many security failures")
        self.client.vncProtocolError.assert_called_once_with(
            "the server refused the connection: Too many security failures"
        )
        self.client.transport.loseConnection.assert_called_once()
        assert self.client._aborted

    def test_unknown_encoding_stops_processing_buffered_rectangles(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._handler = self.client._handleExpected
        self.client.rectangles = 3
        self.client.expect(self.client._handleRectangle, 12)
        unknown_encoding = 0x7F
        header = pack("!HHHHi", 0, 0, 1, 1, unknown_encoding)
        self.client._packet += header * 3
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        self.client.transport.loseConnection.assert_called_once()
        assert self.client._aborted
        assert not self.client._packet

    def test_auth_incmplete(self):
        self.client._packet += b"RFB 000.000"
        self.client._handler()
        self.client.transport.loseConnection.assert_not_called()

    def test_auth_invalid33(self):
        self.client._packet += (
            b"RFB 003.003\n"  # header
            b"\x00\x00\x00\x00"  # AuthTypes.INVALID
            b"\x00\x00\x00\x1a"  # length
            b"Too many security failures"
        )
        self.client._handler()
        assert self.client._version_server == (3, 3)
        assert self.client._version == (3, 3)
        self.client.transport.loseConnection.assert_called_once()

    def test_auth_none33(self):
        self.client._packet += (
            b"RFB 003.003\n"  # header
            b"\x00\x00\x00\x01"  # AuthTypes.NONE
        )
        self.client.factory.shared = 0
        self.client._handler()
        assert self.client._version_server == (3, 3)
        self.client.transport.write.assert_has_calls(
            [
                mock.call(b"RFB 003.003\n"),
                mock.call(b"\x00"),  # shared
            ]
        )

    def test_auth_none37(self):
        self.client._packet += (
            b"RFB 003.007\n"  # header
            b"\x01"  # num-auth-types
            b"\x01"  # AuthTypes.NONE
        )
        self.client.factory.shared = 0
        self.client._handler()
        assert self.client._version_server == (3, 7)
        self.client.transport.write.assert_has_calls(
            [
                mock.call(b"RFB 003.007\n"),
                mock.call(b"\x01"),  # AuthTypes.NONE
                mock.call(b"\x00"),  # shared
            ]
        )

    def test_server_fence_dispatches_from_handleConnection(self):
        self.client._handleConnection(b"\xf8")  # SERVER_FENCE
        assert self.client._expected_handler == self.client._pump
        assert self.client._expected_len == 8

    def test_clientFence(self):
        self.client.clientFence(rfb.FenceFlags.SYNC_NEXT, b"abc")
        self.client.transport.write.assert_called_once_with(
            b"\xf8\x00\x00\x00\x00\x00\x00\x04\x03abc"
        )

    def test_setDesktopSize(self):
        """The request bytes TigerVNC 1.12 granted on a raw socket, not bytes
        read back off this client.
        """
        screen = rfb.Screen(0x6B8B4567, 0, 0, 320, 240, 0)
        self.client.setDesktopSize(320, 240, [screen])
        self.client.transport.write.assert_called_once_with(
            b"\xfb"  # SET_DESKTOP_SIZE
            b"\x00"  # padding
            b"\x01\x40"  # width 320
            b"\x00\xf0"  # height 240
            b"\x01"  # number-of-screens
            b"\x00"  # padding
            b"\x6b\x8b\x45\x67"  # screen id
            b"\x00\x00\x00\x00"  # x-position, y-position
            b"\x01\x40\x00\xf0"  # width, height
            b"\x00\x00\x00\x00"  # flags
        )

    def test_setDesktopSize_with_no_screens(self):
        self.client.setDesktopSize(320, 240, [])
        self.client.transport.write.assert_called_once_with(b"\xfb\x00\x01\x40\x00\xf0\x00\x00")

    def test_updateExtendedDesktopSize_applies_a_granted_resize(self):
        self.client.updateDesktopSize = mock.Mock()
        self.client.updateExtendedDesktopSize(
            rfb.DesktopSizeReason.THIS_CLIENT,
            rfb.DesktopSizeResult.SUCCESS,
            320,
            240,
            [rfb.Screen(0x6B8B4567, 0, 0, 320, 240, 0)],
        )
        self.client.updateDesktopSize.assert_called_once_with(320, 240)

    def test_updateExtendedDesktopSize_ignores_a_refused_resize(self):
        self.client.updateDesktopSize = mock.Mock()
        self.client.updateExtendedDesktopSize(
            rfb.DesktopSizeReason.THIS_CLIENT,
            rfb.DesktopSizeResult.INVALID_LAYOUT,
            256,
            192,
            [rfb.Screen(0x6B8B4567, 0, 0, 256, 192, 0)],
        )
        self.client.updateDesktopSize.assert_not_called()

    def test_updateExtendedDesktopSize_applies_another_clients_resize(self):
        self.client.updateDesktopSize = mock.Mock()
        self.client.updateExtendedDesktopSize(
            rfb.DesktopSizeReason.OTHER_CLIENT,
            rfb.DesktopSizeResult.SUCCESS,
            800,
            600,
            [],
        )
        self.client.updateDesktopSize.assert_called_once_with(800, 600)

    def test_auth_none38(self):
        self.client._packet += (
            b"RFB 003.008\n"  # header
            b"\x01"  # num-auth-types
            b"\x01"  # AuthTypes.NONE
            b"\x00\x00\x00\x00"  # OK
        )
        self.client.factory.shared = 0
        self.client._handler()
        assert self.client._version_server == (3, 8)
        self.client.transport.write.assert_has_calls(
            [
                mock.call(b"RFB 003.008\n"),
                mock.call(b"\x01"),  # AuthTypes.NONE
                mock.call(b"\x00"),  # shared
            ]
        )

    def test_oversized_server_cut_text_length_is_a_diagnosed_disconnect(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._handler = self.client._handleExpected
        self.client.expect(self.client._handleConnection, 1)
        oversized = self.client.MAX_MESSAGE_PAYLOAD + 1
        self.client._packet += bytes([rfb.MsgS2C.SERVER_CUT_TEXT]) + pack("!xxxI", oversized)
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        self.client.transport.loseConnection.assert_called_once()
        assert self.client._aborted
        # never grew a buffer waiting for the declared length
        assert not self.client._packet

    def test_oversized_connection_failed_reason_is_a_diagnosed_disconnect(self):
        self.client.vncProtocolError = mock.Mock()
        oversized = self.client.MAX_MESSAGE_PAYLOAD + 1
        self.client._packet += (
            b"RFB 003.008\n"  # header
            b"\x00"  # no security types on offer, so the connection is refused
            + pack("!I", oversized)
        )
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        self.client.transport.loseConnection.assert_called_once()
        assert self.client._aborted
        # never grew a buffer waiting for the declared length
        assert not self.client._packet

    def test_oversized_desktop_name_is_a_diagnosed_disconnect(self):
        self.client.vncProtocolError = mock.Mock()
        self.client.vncConnectionMade = mock.Mock()
        self.client.factory.shared = 0
        pixel_format = rfb.PixelFormat(32, 24, False, True, 255, 255, 255, 16, 8, 0)
        oversized = self.client.MAX_MESSAGE_PAYLOAD + 1
        self.client._packet += b"RFB 003.008\n\x01\x01\x00\x00\x00\x00" + pack(
            "!HH16sI", 640, 480, pixel_format.to_bytes(), oversized
        )
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        self.client.transport.loseConnection.assert_called_once()
        self.client.vncConnectionMade.assert_not_called()
        assert self.client._aborted
        assert not self.client._packet

    def test_auth_vnc38(self):
        challenge = bytes(range(16))
        self.client._packet += (
            b"RFB 003.008\n"  # header
            b"\x01"  # num-auth-types
            b"\x02"  # AuthTypes.VNC_AUTHENTICATION
        )
        self.client._packet += challenge
        self.client._packet += b"\x00\x00\x00\x00"  # OK
        self.client.factory.password = "secret"
        self.client.factory.shared = 0
        self.client._handler()
        self.client.transport.write.assert_has_calls(
            [
                mock.call(b"RFB 003.008\n"),
                mock.call(b"\x02"),  # AuthTypes.VNC_AUTHENTICATION
                mock.call(rfb.des_encrypt(rfb._vnc_des("secret"), challenge)),
                mock.call(b"\x00"),  # shared
            ]
        )

    def test_password_sent_after_the_handshake_still_answers_the_challenge(self):
        challenge = bytes(range(16))
        self.client._packet += (
            b"RFB 003.008\n"  # header
            b"\x01"  # num-auth-types
            b"\x02"  # AuthTypes.VNC_AUTHENTICATION
        )
        self.client._packet += challenge
        self.client.factory.password = None
        self.client._handler()
        self.client.sendPassword("secret")
        self.client.transport.write.assert_called_with(
            rfb.des_encrypt(rfb._vnc_des("secret"), challenge)
        )

    def test_security_type_without_a_handler_reports_protocol_error(self):
        self.client.vncProtocolError = mock.Mock()
        self.client.SUPPORTED_AUTHS = {rfb.AuthTypes.TIGHT}
        self.client._packet += (
            b"RFB 003.008\n"  # header
            b"\x01"  # num-auth-types
            b"\x10"  # AuthTypes.TIGHT
        )
        self.client._handler()
        self.client.vncProtocolError.assert_called_once()
        assert self.client._aborted

    def test_no_common_security_type_names_both_sides_of_the_mismatch(self):
        self.client.vncProtocolError = mock.Mock()
        self.client._packet += (
            b"RFB 003.008\n"
            b"\x03"  # num-auth-types
            b"\x05\x81\x10"
        )
        self.client._handler()

        (reason,), _ = self.client.vncProtocolError.call_args
        assert "RSA-AES (5), RSA-AES-256 (129), Tight (16)" in reason
        assert "VNC Authentication (2)" in reason
        assert self.client._aborted

    def test_auth_failure_with_empty_reason_ends_the_handshake_once(self):
        finish = mock.Mock()

        def stop_parser_if_reentered(proceed: bool) -> None:
            if finish.call_count > 1:
                self.client._aborted = True

        finish.side_effect = stop_parser_if_reentered
        self.client._finishSecurity = finish
        self.client.vncAuthFailed = mock.Mock()

        self.client.dataReceived(b"RFB 003.008\n")
        self.client.dataReceived(b"\x01\x01")  # one security type: None
        self.client.dataReceived(
            b"\x00\x00\x00\x01"  # SecurityResult: failed
            b"\x00\x00\x00\x00"  # reason-length 0
        )

        self.client.vncAuthFailed.assert_called_once_with(b"")
        finish.assert_called_once_with(False)

    def test_requestCredentials_prompts_when_factory_has_no_username(self):
        self.client.factory = rfb.RFBFactory()
        with (
            mock.patch("builtins.input", return_value="alice") as input_,
            mock.patch("getpass.getpass", return_value="secret") as getpass_,
        ):
            self.client.requestCredentials(username=True)
        input_.assert_called_once()
        getpass_.assert_called_once()
        assert self.client.factory.username == "alice"
        assert self.client.factory.password == "secret"


class ClientMessage:
    send: Callable[[rfb.RFBClient], None]
    wire: str

    def test_wire_bytes(self) -> None:
        client = rfb.RFBClient()
        client.transport = mock.Mock()
        type(self).send(client)
        written = b"".join(call.args[0] for call in client.transport.write.call_args_list)
        self.assertEqual(written.hex(" "), bytes.fromhex(self.wire).hex(" "))


class TestRFBClientSubclassWarning(TestCase):
    def test_overriding_updateRectangle_warns(self):
        with self.assertWarnsRegex(FutureWarning, r"updateRectangle changed in 2\.0.*issues/385"):

            class Sub(rfb.RFBClient):
                def updateRectangle(self, x, y, width, height, data):
                    pass

    def test_overriding_fillRectangle_warns(self):
        with self.assertWarnsRegex(FutureWarning, r"fillRectangle changed in 2\.0.*issues/385"):

            class Sub(rfb.RFBClient):
                def fillRectangle(self, x, y, width, height, color):
                    pass

    def test_overriding_unrelated_method_does_not_warn(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")

            class Sub(rfb.RFBClient):
                def bell(self):
                    pass

    def test_subclass_not_overriding_changing_hooks_does_not_warn(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")

            class Sub(rfb.RFBClient):
                pass

    def test_override_from_vncdotool_module_does_not_warn(self):
        def updateRectangle(self, x, y, width, height, data):
            pass

        updateRectangle.__module__ = "vncdotool.client"

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            type("Sub", (rfb.RFBClient,), {"updateRectangle": updateRectangle})


class TestDeprecatedKeyNames(TestCase):
    def test_old_key_name_warns_and_still_resolves(self) -> None:
        with self.assertWarnsRegex(DeprecationWarning, r"use vncdotool\.keys\.Key\.Return$"):
            assert getattr(rfb, "KEY_Return") == Key.Return


class TestDesEncrypt(TestCase):
    def test_matches_the_published_des_vector(self):
        """The FIPS SP 800-17 single-DES vector, so this checks against
        published DES rather than against whatever this implementation
        happens to produce."""
        key = bytes.fromhex("0123456789ABCDEF")
        plaintext = bytes.fromhex("4E6F772069732074")

        self.assertEqual(
            rfb.des_encrypt(key, plaintext).hex().upper(),
            "3FA40E8A984D4815",
        )

    def test_emits_no_deprecation_warning(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            rfb.des_encrypt(b"12345678", b"87654321")


VENCRYPT_HEADER = (
    b"RFB 003.008\n"
    b"\x01"  # num-auth-types
    b"\x13"  # AuthTypes.VENCRYPT
)


def vencrypt_offer(*subtypes, version=b"\x00\x02", ack=b"\x00"):
    return (
        VENCRYPT_HEADER
        + version
        + ack
        + pack("!B", len(subtypes))
        + pack(f"!{len(subtypes)}I", *subtypes)
    )


class TestVeNCrypt(TestCase):
    """The mocked transport's startTLS records the call and encrypts nothing,
    so what a real server would send inside the tunnel is fed straight in.
    """

    def setUp(self) -> None:
        self.client = rfb.RFBClient()
        self.client.transport = mock.Mock()
        self.client.factory = rfb.RFBFactory(password="s3kr1t")
        self.client.factory.username = "alice"
        self.client.factory.tls_hostname = "vnc.example.com"
        self.client.vncProtocolError = mock.Mock()
        self.client.vncAuthFailed = mock.Mock()

    def feed(self, data: bytes) -> None:
        self.client._packet += data
        self.client._handler()

    def written(self) -> bytes:
        return b"".join(call.args[0] for call in self.client.transport.write.call_args_list)

    def test_selects_x509_vnc_and_echoes_the_version_it_can_speak(self):
        self.feed(vencrypt_offer(261, 260, 258, 257))

        assert self.written() == (
            b"RFB 003.008\n"
            b"\x13"  # AuthTypes.VENCRYPT
            b"\x00\x02"  # VeNCrypt version the client speaks
            b"\x00\x00\x01\x05"  # VeNCryptSubtypes.X509_VNC
        )
        self.client.vncProtocolError.assert_not_called()

    def test_x509_starts_tls_then_answers_the_challenge_inside_it(self):
        self.feed(vencrypt_offer(261))
        self.feed(b"\x01")  # TLS go-ahead
        self.client.transport.startTLS.assert_called_once()

        self.feed(b"\x00" * 16)  # VNC authentication challenge

        assert self.written().endswith(rfb.des_encrypt(rfb._vnc_des("s3kr1t"), b"\x00" * 16))
        self.client.vncProtocolError.assert_not_called()

    def test_x509_none_finishes_at_the_security_result(self):
        self.client.factory.password = None
        self.feed(vencrypt_offer(261, 260))
        self.feed(b"\x01")  # TLS go-ahead
        self.feed(b"\x00\x00\x00\x00")  # SecurityResult OK

        assert self.written().endswith(
            b"\x00\x00\x01\x04"  # VeNCryptSubtypes.X509_NONE
            b"\x00"  # ClientInit shared flag
        )

    def test_plain_never_puts_the_credentials_on_an_unencrypted_socket(self):
        self.feed(vencrypt_offer(256))

        self.client.transport.startTLS.assert_not_called()
        assert b"alices3kr1t" not in self.written()
        assert "in the clear" in self.reason()
        assert self.client._aborted

    def test_an_anonymous_tunnel_is_refused_rather_than_downgraded_to_plain(self):
        self.feed(vencrypt_offer(258, 256))

        assert b"alices3kr1t" not in self.written()
        assert self.client._aborted

    def test_anonymous_tls_is_refused_without_the_insecure_flag(self):
        self.feed(vencrypt_offer(258, 257))

        assert "--tls-insecure-skip-verify" in self.reason()
        assert self.client._aborted

    def test_anonymous_tls_is_accepted_with_the_insecure_flag(self):
        self.client.factory.tls_allow_unverified = True

        self.feed(vencrypt_offer(258))
        self.feed(b"\x01")  # TLS go-ahead

        self.client.transport.startTLS.assert_called_once()
        self.client.vncProtocolError.assert_not_called()

    def test_a_vnc_subtype_asks_for_the_password_when_none_was_given(self):
        self.client.factory.password = None
        self.client.vncRequestPassword = mock.Mock()

        self.feed(vencrypt_offer(261))
        self.feed(b"\x01")  # TLS go-ahead
        self.feed(b"\x00" * 16)  # challenge

        self.client.vncRequestPassword.assert_called_once_with()
        self.client.vncProtocolError.assert_not_called()

    def test_a_subtype_needing_no_credentials_is_preferred_to_asking(self):
        self.client.factory.password = None

        self.feed(vencrypt_offer(261, 260))

        assert self.written().endswith(pack("!I", 260))

    def test_a_plain_subtype_asks_for_credentials_before_sending_them(self):
        self.client.factory.username = None

        def ask(*, username):
            self.client.factory.username = "bob"

        self.client.requestCredentials = mock.Mock(side_effect=ask)

        self.feed(vencrypt_offer(262))
        self.feed(b"\x01")  # TLS go-ahead

        self.client.requestCredentials.assert_called_once_with(username=True)
        assert self.written().endswith(pack("!II", 3, 6) + b"bobs3kr1t")

    def test_only_subtypes_we_do_not_implement_is_a_named_refusal(self):
        self.feed(vencrypt_offer(263, 264, 267))

        reason = self.reason()
        assert "X509SASL (264)" in reason and "not implemented" in reason
        assert self.client._aborted

    def test_an_empty_subtype_list_is_a_protocol_error(self):
        self.feed(VENCRYPT_HEADER + b"\x00\x02" + b"\x00" + b"\x00")

        assert self.client._aborted
        self.client.vncProtocolError.assert_called_once()

    def test_vencrypt_0_1_is_a_protocol_error(self):
        self.feed(VENCRYPT_HEADER + b"\x00\x01")

        assert "0.1" in self.reason()
        assert self.client._aborted

    def test_a_refused_version_is_a_protocol_error(self):
        self.feed(VENCRYPT_HEADER + b"\x00\x02" + b"\x01")

        assert self.client._aborted
        self.client.vncProtocolError.assert_called_once()

    def test_a_refused_subtype_is_a_protocol_error(self):
        self.feed(vencrypt_offer(261))
        self.feed(b"\x00")  # anything but 1 refuses

        self.client.transport.startTLS.assert_not_called()
        assert self.client._aborted

    def test_bytes_arriving_before_the_tls_handshake_are_a_protocol_error(self):
        self.feed(vencrypt_offer(261) + b"\x01" + b"unexpected")

        self.client.transport.startTLS.assert_not_called()
        assert self.client._aborted

    def test_a_failed_tls_handshake_is_reported_rather_than_waited_on(self):
        self.feed(vencrypt_offer(261))
        self.feed(b"\x01")  # TLS go-ahead

        self.client.connectionLost(Failure(ConnectionDone("certificate verify failed")))

        assert "TLS handshake" in self.reason()

    def test_failed_inner_authentication_is_reported(self):
        self.feed(vencrypt_offer(261))
        self.feed(b"\x01")  # TLS go-ahead
        self.feed(b"\x00" * 16)  # challenge
        self.feed(b"\x00\x00\x00\x01" + pack("!I", 6) + b"denied")

        self.client.vncAuthFailed.assert_called_once_with(b"denied")

    def test_vencrypt_is_taken_over_a_plain_vnc_authentication(self):
        self.feed(
            b"RFB 003.008\n"
            b"\x02"  # num-auth-types
            b"\x02\x13"  # VNC_AUTHENTICATION, VENCRYPT
        )

        assert self.written().endswith(b"\x13")
        # the 2-byte VeNCrypt version, not a 16-byte VNC challenge
        assert self.client._expected_len == 2

    def reason(self) -> str:
        self.client.vncProtocolError.assert_called_once()
        return self.client.vncProtocolError.call_args.args[0]

    def test_the_certificate_is_checked_against_the_dialled_name(self):
        self.feed(vencrypt_offer(261))
        with mock.patch.object(vencrypt, "optionsForClientTLS") as options:
            self.feed(b"\x01")  # TLS go-ahead

        self.assertEqual(options.call_args.args, ("vnc.example.com",))


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: object
) -> unittest.TestSuite:
    for name, (send, wire) in CLIENT_MESSAGES.items():
        case = type(
            f"TestClientMessage_{name}",
            (ClientMessage, unittest.TestCase),
            {"send": staticmethod(send), "wire": wire},
        )
        tests.addTests(loader.loadTestsFromTestCase(case))
    return tests
