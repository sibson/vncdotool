import argparse
import contextlib
import io
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from struct import pack
from unittest import mock

from PIL import Image
from twisted.internet.defer import Deferred
from twisted.internet.address import IPv4Address
from twisted.internet.error import (
    CannotListenError,
    ConnectionDone,
    ConnectionRefusedError,
    DNSLookupError,
)
from twisted.internet.task import Clock
from twisted.python.failure import Failure

from vncdotool import command, pixelformat, screensharing
from vncdotool.client import (
    AuthenticationError,
    ConnectionLostError,
    ProtocolError,
    RegionError,
)
from vncdotool.const import AuthTypes
from vncdotool.cursor import CursorMode
from vncdotool.keys import UnsupportedKeyError
from vncdotool.loggingproxy import VNCLoggingServerProxy
from vncdotool.replay import Capture
from vncdotool.secret import Secrets
from vncdotool.security import SecurityError


class TestBuildCommandList(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.factory = mock.Mock(protocol=command.VNCDoToolClient, downscale=None)
        self.client = command.VNCDoToolClient
        self.deferred = self.factory.deferred

    def assertCalled(self, fn, *args, **kwargs) -> None:
        self.deferred.addCallback.assert_called_with(fn, *args, **kwargs)

    def call_build_commands_list(self, commands, **kwargs) -> None:
        command.build_command_list(self.factory, commands.split(), **kwargs)

    def test_alphanum_key(self) -> None:
        self.call_build_commands_list("key a")
        self.assertCalled(self.client.keyPress, "a")

    def test_control_key(self) -> None:
        self.call_build_commands_list("key ctrl-c")
        self.assertCalled(self.client.keyPress, "ctrl-c")

    def test_key_count_presses_that_many_times(self) -> None:
        self.call_build_commands_list("key right 3 key 5 2")
        self.assertEqual(
            self.added(), [(self.client.keyPress, "right")] * 3 + [(self.client.keyPress, "5")] * 2
        )

    def test_key_count_leaves_the_next_command_alone(self) -> None:
        self.call_build_commands_list("key a move 1 2")
        self.assertEqual(self.added(), [(self.client.keyPress, "a"), (self.client.mouseMove, 1, 2)])

    def test_key_count_of_zero_is_refused(self) -> None:
        with self.assertRaisesRegex(
            command.CommandParseError, "key takes a count of 1 or more, not 0"
        ):
            self.call_build_commands_list("key a 0")

    def test_key_count_is_paced_by_delay(self) -> None:
        self.call_build_commands_list("key a 2", delay=100)
        self.assertEqual(
            self.added(),
            [
                (self.client.keyPress, "a"),
                (self.client.pause, 0.1),
                (self.client.keyPress, "a"),
            ],
        )

    def test_keyup(self) -> None:
        self.call_build_commands_list("keyup a")
        self.assertCalled(self.client.keyUp, "a")

    def test_keydown(self) -> None:
        self.call_build_commands_list("keydown a")
        self.assertCalled(self.client.keyDown, "a")

    def test_x_key_names_are_accepted(self) -> None:
        self.call_build_commands_list("key Return keydown Control_L keyup ctrl+s")
        self.assertEqual(
            self.added(),
            [
                (self.client.keyPress, "Return"),
                (self.client.keyDown, "Control_L"),
                (self.client.keyUp, "ctrl+s"),
            ],
        )

    def test_unknown_key_name_is_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, r'^unknown key "Foo": '):
            self.call_build_commands_list("kup ctrl-Foo")

    def test_move(self) -> None:
        self.call_build_commands_list("move 100 200")
        self.assertCalled(self.client.mouseMove, 100, 200)

    def test_mousemove(self) -> None:
        self.call_build_commands_list("mousemove 100 200")
        self.assertCalled(self.client.mouseMove, 100, 200)

    def test_click(self) -> None:
        self.call_build_commands_list("click 1")
        self.assertCalled(self.client.mousePress, 1)

    def added(self) -> list[tuple]:
        return [
            c.args
            for c in self.deferred.addCallback.call_args_list
            if not isinstance(getattr(c.args[0], "__self__", None), command.Report)
        ]

    def test_click_at_a_position_moves_first(self) -> None:
        self.call_build_commands_list("click 1 640 400 key a")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseMove, 640, 400),
                (self.client.mousePress, 1),
                (self.client.keyPress, "a"),
            ],
        )

    def test_click_with_half_a_position_is_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "X Y"):
            self.call_build_commands_list("click 1 640")

    def test_mousedown_and_mouseup_take_a_position(self) -> None:
        self.call_build_commands_list("mousedown 1 10 20 mouseup 1 30 40")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseMove, 10, 20),
                (self.client.mouseDown, 1),
                (self.client.mouseMove, 30, 40),
                (self.client.mouseUp, 1),
            ],
        )

    def test_dclick_presses_twice(self) -> None:
        self.call_build_commands_list("dclick 1 5 6")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseMove, 5, 6),
                (self.client.mousePress, 1),
                (self.client.mousePress, 1),
            ],
        )

    def test_scroll_defaults_to_one_notch_where_the_pointer_is(self) -> None:
        self.call_build_commands_list("scroll down")
        self.assertEqual(self.added(), [(self.client.mouseScroll, "down", 1)])

    def test_scroll_with_a_count(self) -> None:
        self.call_build_commands_list("scroll up 3 key a")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseScroll, "up", 3),
                (self.client.keyPress, "a"),
            ],
        )

    def test_scroll_with_two_numbers_reads_a_position(self) -> None:
        self.call_build_commands_list("scroll left 100 200")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseMove, 100, 200),
                (self.client.mouseScroll, "left", 1),
            ],
        )

    def test_scroll_with_a_count_and_a_position(self) -> None:
        self.call_build_commands_list("scroll right 4 100 200")
        self.assertEqual(
            self.added(),
            [
                (self.client.mouseMove, 100, 200),
                (self.client.mouseScroll, "right", 4),
            ],
        )

    def test_scroll_in_an_unknown_direction_is_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "sideways"):
            self.call_build_commands_list("scroll sideways")

    def test_scroll_zero_notches_is_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "count"):
            self.call_build_commands_list("scroll up 0")

    def test_pointer_prints_the_clients_position(self) -> None:
        report = command.Report()
        self.call_build_commands_list("pointer", report=report)
        self.assertCalled(report.pointer)
        client = mock.Mock(pointer=(12, 34))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIs(report.pointer(client), client)
        self.assertEqual(out.getvalue(), "12 34\n")

    def test_pointer_under_scale_prints_the_scaled_position(self) -> None:
        client = scaled_cli_client((1000, 1000))
        client.updateDesktopSize(2000, 1000)
        client.x, client.y = 600, 401
        with contextlib.redirect_stdout(io.StringIO()) as out:
            command.Report().pointer(client)
        self.assertEqual(out.getvalue(), "300 200\n")

    def test_commands_run_on_the_factorys_protocol_class(self) -> None:
        class Subclass(command.VNCDoToolClient):
            mouseMove = mock.Mock()
            mouseDrag = mock.Mock()
            captureRegion = mock.Mock()
            stableRegion = mock.Mock()

        self.factory.protocol = Subclass
        self.call_build_commands_list(
            "move 1 2 click 1 3 4 drag 5 6 rcapture r.png 1 2 3 4 rstable 1 1 2 3 4"
        )
        called = [c.args[0] for c in self.deferred.addCallback.call_args_list]
        for overridden in (
            Subclass.mouseMove,
            Subclass.mouseDrag,
            Subclass.captureRegion,
            Subclass.stableRegion,
        ):
            self.assertIn(overridden, called)
        self.assertNotIn(self.client.mouseMove, called)

    def test_a_scale_line_sets_the_mode_of_the_session(self) -> None:
        self.call_build_commands_list("downscale 1280x800")
        self.assertEqual(self.factory.downscale, (1280, 800))

    def test_a_scale_line_scales_the_commands_before_it_too(self) -> None:
        factory = command.VNCDoCLIFactory()
        factory.deferred = mock.Mock()
        command.build_command_list(factory, "move 1 2 downscale 100x100 move 3 4".split())
        client = factory.buildProtocol(None)
        client.width, client.height = 200, 200
        client.pointerEvent = mock.Mock()
        for queued in factory.deferred.addCallback.call_args_list:
            queued.args[0](client, *queued.args[1:])
        self.assertEqual([c.args[:2] for c in client.pointerEvent.call_args_list], [(3, 5), (7, 9)])

    def test_a_scale_line_agreeing_with_the_flag_is_accepted(self) -> None:
        self.factory.downscale = (1920, 1080)
        self.call_build_commands_list("downscale 1920x1080")
        self.assertEqual(self.factory.downscale, (1920, 1080))

    def test_a_scale_line_contradicting_the_flag_is_a_parse_error(self) -> None:
        self.factory.downscale = (1920, 1080)
        for text in ("1280x800", "off"):
            with (
                self.subTest(text),
                self.assertRaisesRegex(command.CommandParseError, f"downscale {text}"),
            ):
                self.call_build_commands_list(f"downscale {text}")

    def test_two_scale_lines_that_disagree_are_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "downscale 1280x800 contradicts"):
            self.call_build_commands_list("downscale 1920x1080 move 1 2 downscale 1280x800")

    def test_a_scale_line_without_a_size_is_a_parse_error(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, "downscale takes a size"):
            self.call_build_commands_list("downscale 2")

    def test_type(self) -> None:
        self.call_build_commands_list("type foobar")
        call = self.factory.deferred.addCallback
        for key in "foobar":
            call.assert_any_call(self.client.keyPress, key)

    def test_type_sends_newline_and_tab_as_their_keys(self) -> None:
        command.build_command_list(self.factory, ["type", "a\tb\r\n-"])
        keys = [args[1] for args in self.added()]
        self.assertEqual(keys, ["a", "tab", "b", "enter", "minus"])

    def test_typesecret_types_the_declared_value(self) -> None:
        secrets = Secrets(values={"LOGIN": "hunter2"})
        command.build_command_list(
            self.factory, ["typesecret", "LOGIN", "key", "enter"], delay=20, secrets=secrets
        )
        self.assertEqual(self.added()[0], (self.client.typeSecret, "hunter2", 0.02))

    def test_typesecret_of_an_undeclared_name_is_refused_while_parsing(self) -> None:
        with self.assertRaisesRegex(
            command.CommandParseError, "^typesecret: no secret 'LOGIN' was declared"
        ):
            command.build_command_list(
                self.factory, ["typesecret", "LOGIN"], secrets=Secrets(values={"DB": "x"})
            )
        self.assertEqual(self.added(), [])

    def test_typesecret_of_a_failing_source_is_refused_while_parsing(self) -> None:
        secrets = Secrets({"LOGIN": "file:/nonexistent/615"})
        with self.assertRaisesRegex(
            command.CommandParseError, "^typesecret: secret LOGIN from file:/nonexistent/615: "
        ):
            command.build_command_list(self.factory, ["typesecret", "LOGIN"], secrets=secrets)

    def test_capture(self):
        command.SUPPORTED_FORMATS = ("png",)
        command.os.path.splitext.return_value = "capture", ".png"
        self.call_build_commands_list("capture foo.png")
        self.assertEqual(self.added(), [(self.client.captureScreen, "foo.png")])

    def test_capture_not_supported(self):
        command.SUPPORTED_FORMATS = ("png",)
        command.os.path.splitext.return_value = "capture", ".mpeg"
        with self.assertRaises(command.CommandParseError):
            self.call_build_commands_list("capture foo.mpeg")
        self.assertEqual(self.added(), [])

    def test_expect(self) -> None:
        self.call_build_commands_list("expect foo.png 10")
        self.assertCalled(self.client.expectScreen, "foo.png", 10)

    def test_expect_without_a_fuzz(self) -> None:
        self.call_build_commands_list("expect foo.png")
        self.assertCalled(self.client.expectScreen, "foo.png", None)

    def test_expect_without_a_fuzz_before_another_command(self) -> None:
        self.call_build_commands_list("expect foo.png key enter")
        call = self.factory.deferred.addCallback
        call.assert_any_call(self.client.expectScreen, "foo.png", None)
        call.assert_any_call(self.client.keyPress, "enter")

    def test_rexpect(self) -> None:
        self.call_build_commands_list("rexpect foo.png 10 20 30")
        self.assertCalled(self.client.expectRegion, "foo.png", 10, 20, 30)

    def test_rexpect_without_a_fuzz(self) -> None:
        self.call_build_commands_list("rexpect foo.png 10 20")
        self.assertCalled(self.client.expectRegion, "foo.png", 10, 20, None)

    def test_expect_rejects_a_fractional_fuzz(self) -> None:
        with self.assertRaises(command.CommandParseError):
            self.call_build_commands_list("expect foo.png 0.5")

    def test_expect_rejects_a_fuzz_off_the_scale(self) -> None:
        for fuzz in ("-1", "256"):
            with self.subTest(fuzz=fuzz):
                with self.assertRaises(command.CommandParseError):
                    self.call_build_commands_list(f"expect foo.png {fuzz}")

    def test_stable(self) -> None:
        self.call_build_commands_list("stable 1.5 10")
        self.assertCalled(self.client.stableScreen, 1.5, 10)

    def test_stable_without_a_fuzz(self) -> None:
        self.call_build_commands_list("stable 1.5")
        self.assertCalled(self.client.stableScreen, 1.5, None)

    def test_stable_without_a_fuzz_before_another_command(self) -> None:
        self.call_build_commands_list("stable 1.5 key enter")
        call = self.factory.deferred.addCallback
        call.assert_any_call(self.client.stableScreen, 1.5, None)
        call.assert_any_call(self.client.keyPress, "enter")

    def test_rstable(self) -> None:
        self.call_build_commands_list("rstable 1.5 100 200 400 250 10")
        self.assertCalled(self.client.stableRegion, 1.5, 100, 200, 400, 250, 10)

    def test_rstable_without_a_fuzz(self) -> None:
        self.call_build_commands_list("rstable 1.5 100 200 400 250")
        self.assertCalled(self.client.stableRegion, 1.5, 100, 200, 400, 250, None)

    def test_stable_rejects_a_fuzz_off_the_scale(self) -> None:
        with self.assertRaises(command.CommandParseError):
            self.call_build_commands_list("stable 1.5 256")

    def test_chain_key_commands(self) -> None:
        self.call_build_commands_list("type foobar key enter")
        call = self.factory.deferred.addCallback
        for key in "foobar":
            call.assert_any_call(self.client.keyPress, key)
        call.assert_any_call(self.client.keyPress, "enter")

    def test_chain_type_expect(self) -> None:
        self.call_build_commands_list("type username expect password.png 0")
        call = self.factory.deferred.addCallback
        for key in "username":
            call.assert_any_call(self.client.keyPress, key)

        call.assert_any_call(self.client.expectScreen, "password.png", 0)

    def test_pause(self) -> None:
        self.call_build_commands_list("pause 0.3")
        self.assertCalled(self.client.pause, 0.3)

    def test_sleep(self) -> None:
        self.call_build_commands_list("sleep 1")
        self.assertCalled(self.client.pause, 1)

    def test_pause_warp(self) -> None:
        self.call_build_commands_list("pause 10", warp=5)
        self.assertCalled(self.client.pause, 2.0)

    def test_mousedown(self) -> None:
        self.call_build_commands_list("mousedown 1")
        self.assertCalled(self.client.mouseDown, 1)

        self.call_build_commands_list("mdown 2")
        self.assertCalled(self.client.mouseDown, 2)

    def test_mouseup(self) -> None:
        self.call_build_commands_list("mouseup 1")
        self.assertCalled(self.client.mouseUp, 1)

        self.call_build_commands_list("mup 2")
        self.assertCalled(self.client.mouseUp, 2)

    def test_drag(self) -> None:
        self.call_build_commands_list("drag 100 200")
        self.assertCalled(self.client.mouseDrag, 100, 200)

    def test_resize(self) -> None:
        self.call_build_commands_list("resize 800 600")
        self.assertCalled(self.client.resizeScreen, 800, 600)

    def test_drag_rejects_a_prefix_of_itself(self) -> None:
        with self.assertRaises(command.CommandParseError):
            self.call_build_commands_list("dra 100 200")

    def test_drag_rejects_an_infix_of_itself(self) -> None:
        with self.assertRaises(command.CommandParseError):
            self.call_build_commands_list("ra 100 200")

    def test_trailing_option_says_options_go_first(self) -> None:
        with self.assertRaisesRegex(
            command.CommandParseError, r'^unknown cmd "--json": options go before the commands$'
        ):
            self.call_build_commands_list("capture foo.png --json")

    def test_unknown_word_gets_no_option_hint(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, r'^unknown cmd "json"$'):
            self.call_build_commands_list("json")

    def test_unknown_word_after_type_says_to_quote_the_text(self) -> None:
        with self.assertRaisesRegex(
            command.CommandParseError,
            r'^unknown cmd "Hopper". Did you mean type "Grace Hopper"$',
        ):
            self.call_build_commands_list("type Grace Hopper")

    def test_quote_hint_escapes_what_it_quotes(self) -> None:
        with self.assertRaises(command.CommandParseError) as raised:
            command.build_command_list(self.factory, ["type", "say", '"hi"'])
        self.assertTrue(str(raised.exception).endswith(r'type "say \"hi\""'))

    def test_unknown_word_after_another_command_gets_no_type_hint(self) -> None:
        with self.assertRaisesRegex(command.CommandParseError, r'^unknown cmd "Hopper"$'):
            self.call_build_commands_list("type Grace key a Hopper")

    def test_unknown_word_in_a_script_after_type_says_to_quote_the_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "test.vdo")
            with open(script, "w") as f:
                f.write("type Grace Hopper\n")
            with self.assertRaisesRegex(command.CommandParseError, 'type "Grace Hopper"'):
                command.build_command_list(self.factory, [script])

    def test_dash_argument_is_not_an_option(self) -> None:
        self.call_build_commands_list("key - type --json")
        self.assertEqual(self.added()[0], (self.client.keyPress, "-"))

    def test_insert_delay(self) -> None:
        self.call_build_commands_list("click 1 key a", delay=100)
        self.assertEqual(
            self.added(),
            [
                (self.client.mousePress, 1),
                (self.client.pause, 0.1),
                (self.client.keyPress, "a"),
            ],
        )


class TestSessionVdoRoundTrip(unittest.TestCase):
    """A session.vdo recorded by VNCLoggingServerProxy.handle_keyEvent must
    parse back cleanly through build_command_list's shlex(posix=True) file
    reader, including keysyms with no KEYMAP name (', ", #, backslash)."""

    def record_keys(self, chars: str) -> str:
        sp = VNCLoggingServerProxy()
        sp.last_event = 0.0
        recorded: list[str] = []
        sp.recorder = recorded.append
        for ch in chars:
            sp.handle_keyEvent(ord(ch), True)
            sp.handle_keyEvent(ord(ch), False)
        return "".join(recorded)

    def build_from_script(self, script_text: str) -> mock.Mock:
        factory = mock.Mock(protocol=command.VNCDoToolClient)
        with tempfile.NamedTemporaryFile("w", suffix=".vdo", delete=False) as fh:
            fh.write(script_text)
            path = fh.name
        self.addCleanup(os.unlink, path)
        command.build_command_list(factory, [path])
        return factory

    def test_a_unicode_keysym_is_recorded_as_its_character(self) -> None:
        sp = VNCLoggingServerProxy()
        sp.last_event = 0.0
        recorded: list[str] = []
        sp.recorder = recorded.append

        sp.handle_keyEvent(0x01000000 + ord("≈"), True)

        self.assertIn("keydown '≈'", recorded[0])

    def test_quote_and_hash_round_trip(self) -> None:
        factory = self.build_from_script(self.record_keys("'#"))

        call = factory.deferred.addCallback
        client = command.VNCDoToolClient
        call.assert_any_call(client.keyDown, "'")
        call.assert_any_call(client.keyUp, "'")
        call.assert_any_call(client.keyDown, "#")
        call.assert_any_call(client.keyUp, "#")


class TestConnectFailureMessage(unittest.TestCase):
    def test_refusal_names_the_address_once(self) -> None:
        message = command.connect_failure_message(
            "127.0.0.1::5933", ConnectionRefusedError(61, "Connection refused")
        )
        assert message == "cannot connect to 127.0.0.1:5933: Connection was refused by other side."

    def test_dns_failure_names_the_host_once(self) -> None:
        message = command.connect_failure_message(
            "nosuch.host", DNSLookupError("no results for hostname lookup: nosuch.host")
        )
        assert message == "cannot connect to nosuch.host:5900: DNS lookup failed."

    def test_display_that_looks_like_a_port_suggests_the_port_form(self) -> None:
        message = command.connect_failure_message(
            "127.0.0.1:5933", ConnectionRefusedError(61, "Connection refused")
        )
        assert message == (
            "cannot connect to 127.0.0.1:11833: Connection was refused by other side."
            " Did you mean port 5933? If so use 127.0.0.1::5933."
        )

    def test_hint_keeps_the_host_as_written(self) -> None:
        message = command.connect_failure_message("[::1]:5933", ConnectionRefusedError())
        assert message.endswith(" Did you mean port 5933? If so use [::1]::5933.")

    def test_low_display_gets_no_hint(self) -> None:
        message = command.connect_failure_message("127.0.0.1:99", ConnectionRefusedError())
        assert message == "cannot connect to 127.0.0.1:5999: Connection was refused by other side."

    def test_explicit_port_gets_no_hint(self) -> None:
        message = command.connect_failure_message("127.0.0.1::11833", ConnectionRefusedError())
        assert "Did you mean" not in message

    def test_other_errors_keep_their_own_message(self) -> None:
        error = AuthenticationError("Authentication failure")
        assert command.connect_failure_message("127.0.0.1:5933", error) == "Authentication failure"


class TestCLICredentials(unittest.TestCase):
    def setUp(self) -> None:
        self.client = command.VNCDoToolClient()
        self.client.factory = command.VNCDoCLIFactory()
        self.client.factory.clientConnectionFailed = mock.Mock()

    @mock.patch("sys.stdin", new_callable=io.StringIO)
    @mock.patch("vncdotool.command.has_terminal", return_value=True)
    @mock.patch("getpass.getpass")
    def test_vncRequestPassword_prompts_on_the_terminal_whatever_stdin_is(
        self, getpass, has_terminal, stdin
    ):
        client = self.client
        client.factory.password = None
        client.sendPassword = mock.Mock()
        client.vncRequestPassword()

        password = command.getpass.getpass.return_value
        assert command.getpass.getpass.called
        assert client.factory.password == password
        client.sendPassword.assert_called_once_with(password)

    @mock.patch("vncdotool.command.has_terminal", return_value=False)
    @mock.patch("getpass.getpass")
    def test_vncRequestPassword_without_a_terminal_fails_naming_the_options(
        self, getpass, has_terminal
    ):
        client = self.client
        client.transport = mock.Mock()
        client.factory.password = None
        client.sendPassword = mock.Mock()
        with self.assertRaises(SecurityError):
            client.vncRequestPassword()

        getpass.assert_not_called()
        client.sendPassword.assert_not_called()
        (_, reason), _ = client.factory.clientConnectionFailed.call_args
        assert reason.check(AuthenticationError)
        assert "-p/--password" in reason.getErrorMessage()
        assert "VNCDOTOOL_PASSWORD" in reason.getErrorMessage()

    @mock.patch("vncdotool.command.has_terminal", return_value=False)
    def test_vncRequestPassword_given_a_password_needs_no_terminal(self, has_terminal):
        client = self.client
        client.factory.password = "sekrit"
        client.sendPassword = mock.Mock()
        client.vncRequestPassword()

        client.sendPassword.assert_called_once_with("sekrit")
        client.factory.clientConnectionFailed.assert_not_called()

    @mock.patch("sys.stdin")
    @mock.patch("vncdotool.command.has_terminal", return_value=True)
    def test_requestCredentials_prompts_on_the_terminal(self, has_terminal, stdin):
        stdin.isatty.return_value = True
        client = self.client
        client.factory.username = None
        client.factory.password = None
        with (
            mock.patch("builtins.input", return_value="alice") as input_,
            mock.patch("getpass.getpass", return_value="secret"),
        ):
            client.requestCredentials(username=True)

        input_.assert_called_once()
        assert client.factory.username == "alice"
        assert client.factory.password == "secret"

    @mock.patch("sys.stdin", new_callable=lambda: io.StringIO("type script\n"))
    @mock.patch("vncdotool.command.has_terminal", return_value=True)
    def test_requestCredentials_never_reads_a_username_from_a_piped_script(
        self, has_terminal, stdin
    ):
        client = self.client
        client.factory.username = None
        client.factory.password = None
        with (
            mock.patch("getpass.getpass") as getpass_,
            self.assertRaises(SecurityError),
        ):
            client.requestCredentials(username=True)

        getpass_.assert_not_called()
        assert stdin.read() == "type script\n"
        (_, reason), _ = client.factory.clientConnectionFailed.call_args
        assert reason.check(AuthenticationError)
        for named in ("-u/--username", "-p/--password", "VNCDOTOOL_USERNAME", "VNCDOTOOL_PASSWORD"):
            assert named in reason.getErrorMessage(), named

    @mock.patch("vncdotool.command.has_terminal", return_value=True)
    def test_requestCredentials_given_a_username_prompts_only_for_the_password(self, has_terminal):
        client = self.client
        client.factory.username = "alice"
        client.factory.password = None
        with (
            mock.patch("builtins.input") as input_,
            mock.patch("getpass.getpass", return_value="secret"),
        ):
            client.requestCredentials(username=True)

        input_.assert_not_called()
        assert client.factory.password == "secret"

    @mock.patch("vncdotool.command.has_terminal", return_value=False)
    def test_requestCredentials_given_both_needs_no_terminal(self, has_terminal):
        client = self.client
        client.factory.username = "alice"
        client.factory.password = "secret"
        client.requestCredentials(username=True)

        client.factory.clientConnectionFailed.assert_not_called()


class TestHasTerminal(unittest.TestCase):
    @mock.patch("builtins.open", new_callable=mock.mock_open)
    def test_an_openable_terminal(self, open_) -> None:
        assert command.has_terminal()
        open_.assert_called_once_with(command.TERMINAL, "rb")

    @mock.patch("builtins.open", side_effect=OSError(6, "Device not configured"))
    def test_no_controlling_terminal(self, open_) -> None:
        assert not command.has_terminal()


class TestExitStatus(unittest.TestCase):
    def test_documented_values(self) -> None:
        # these are a published interface, see docs/usage.rst
        assert dict(command.ExitStatus.__members__.items()) == {
            "SUCCESS": 0,
            "ERROR": 1,
            "USAGE": 2,
            "AUTHENTICATION_FAILED": 3,
            "CONNECTION_FAILED": 10,
            "CONNECTION_LOST": 11,
            "PROTOCOL_ERROR": 20,
            "COMMAND_FAILED": 30,
            "TIMEOUT": 40,
        }


@mock.patch("vncdotool.command.reactor", new_callable=mock.Mock)
class TestVNCDoCLIFactory(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = command.VNCDoCLIFactory()
        self.stderr = io.StringIO()
        patcher = mock.patch("sys.stderr", self.stderr)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_auth_failure(self, reactor) -> None:
        self.factory.clientConnectionFailed(
            None, Failure(AuthenticationError("Authentication failure"))
        )

        assert self.factory.exit_status == command.ExitStatus.AUTHENTICATION_FAILED

    def test_protocol_error(self, reactor) -> None:
        self.factory.clientConnectionFailed(
            None, Failure(ProtocolError("unknown encoding received"))
        )

        assert self.factory.exit_status == command.ExitStatus.PROTOCOL_ERROR

    def test_connection_refused(self, reactor) -> None:
        self.factory.clientConnectionFailed(None, Failure(ConnectionRefusedError()))

        assert self.factory.exit_status == command.ExitStatus.CONNECTION_FAILED

    def test_dns_lookup_failure(self, reactor) -> None:
        self.factory.clientConnectionFailed(None, Failure(DNSLookupError()))

        assert self.factory.exit_status == command.ExitStatus.CONNECTION_FAILED

    def test_clean_close_before_commands_run(self, reactor) -> None:
        # the server hanging up cleanly is not evidence the commands ran
        self.factory.clientConnectionLost(None, Failure(ConnectionDone()))

        assert self.factory.exit_status == command.ExitStatus.CONNECTION_LOST

    def test_connection_lost_during_a_command(self, reactor) -> None:
        self.factory.error(
            Failure(ConnectionLostError("connection lost while waiting for the server"))
        )

        assert self.factory.exit_status == command.ExitStatus.CONNECTION_LOST

    def test_command_failure(self, reactor) -> None:
        self.factory.error(Failure(IOError("cannot write capture")))

        assert self.factory.exit_status == command.ExitStatus.COMMAND_FAILED

    def test_region_off_the_screen(self, reactor) -> None:
        self.factory.error(Failure(RegionError("region (0, 0, 1, 1) is not inside the 0x0 screen")))

        assert self.factory.exit_status == command.ExitStatus.COMMAND_FAILED

    def test_timeout(self, reactor) -> None:
        self.factory.error(Failure(TimeoutError("TIMEOUT Exceeded (5s)")))

        assert self.factory.exit_status == command.ExitStatus.TIMEOUT

    def test_clean_close_after_commands_run_keeps_success(self, reactor) -> None:
        self.factory.done(command.ExitStatus.SUCCESS)
        self.factory.clientConnectionLost(None, Failure(ConnectionDone()))

        assert self.factory.exit_status == command.ExitStatus.SUCCESS

    def test_failure_is_reported_as_a_cli_error(self, reactor) -> None:
        self.factory.clientConnectionFailed(None, Failure(ConnectionRefusedError()))

        self.assertEqual(self.stderr.getvalue().strip(), str(ConnectionRefusedError()))

    def test_failure_to_connect_names_the_server(self, reactor) -> None:
        self.factory.server = "127.0.0.1:5933"
        self.factory.clientConnectionFailed(None, Failure(ConnectionRefusedError()))

        self.assertEqual(
            self.stderr.getvalue().strip(),
            "cannot connect to 127.0.0.1:11833: Connection was refused by other side."
            " Did you mean port 5933? If so use 127.0.0.1::5933.",
        )

    def test_failure_traceback_is_a_verbose_diagnostic(self, reactor) -> None:
        with self.assertLogs(command.log, logging.DEBUG) as logged:
            self.factory.error(Failure(IOError("cannot write capture")))

        self.assertIn("Traceback", "\n".join(logged.output))
        self.assertEqual([r.levelno for r in logged.records], [logging.DEBUG])

    def test_first_outcome_wins(self, reactor) -> None:
        self.factory.error(Failure(AuthenticationError("denied")))
        self.factory.done(command.ExitStatus.SUCCESS)

        assert self.factory.exit_status == command.ExitStatus.AUTHENTICATION_FAILED


@mock.patch("vncdotool.command.has_terminal", return_value=False)
@mock.patch("vncdotool.command.reactor", new_callable=mock.Mock)
class TestNoTerminalExitStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.client = command.VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.factory = self.client.factory = command.VNCDoCLIFactory()
        self.stderr = io.StringIO()
        patcher = mock.patch("sys.stderr", self.stderr)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_vnc_authentication_exits_3(self, reactor, has_terminal) -> None:
        self.client.dataReceived(b"RFB 003.008\n")
        self.client.dataReceived(pack("!BB", 1, AuthTypes.VNC_AUTHENTICATION))
        self.client.dataReceived(bytes(16))

        assert self.factory.exit_status == command.ExitStatus.AUTHENTICATION_FAILED
        assert "VNCDOTOOL_PASSWORD" in self.stderr.getvalue()

    def test_apple_remote_desktop_exits_3_not_as_a_protocol_error(
        self, reactor, has_terminal
    ) -> None:
        self.client.dataReceived(b"RFB 003.008\n")
        self.client.dataReceived(pack("!BB", 1, AuthTypes.DIFFIE_HELLMAN))
        self.client.dataReceived(pack("!HH", 2, 1))
        self.client.dataReceived(b"\x17\x05")

        assert self.factory.exit_status == command.ExitStatus.AUTHENTICATION_FAILED
        assert "VNCDOTOOL_USERNAME" in self.stderr.getvalue()


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.Mock)
class TestBuildTool(unittest.TestCase):
    def setUp(self) -> None:
        self.options = mock.Mock(
            verbose=False,
            delay=None,
            warp=1.0,
            server="127.0.0.1",
            host="127.0.0.1",
            port=5900,
            address_family=socket.AF_INET,
            timeout=0,
            report=command.Report(),
            downscale=None,
            workdir=None,
            video=None,
        )

    def test_failure_to_connect_names_the_server(self, reactor, connect) -> None:
        report = self.options.report = mock.Mock()
        factory = command.build_tool(self.options, [])

        factory.clientConnectionFailed(None, Failure(ConnectionRefusedError()))

        report.failed.assert_called_once_with(
            command.ExitStatus.CONNECTION_FAILED,
            "cannot connect to 127.0.0.1:5900: Connection was refused by other side.",
        )

    def test_undecided_exit_status_starts_none(self, reactor, connect) -> None:
        factory = command.build_tool(self.options, [])

        assert factory.exit_status is None

    def test_completed_commands_close_connection_and_exit_zero(self, reactor, connect) -> None:
        factory = command.build_tool(self.options, [])
        client = mock.Mock()

        factory.deferred.callback(client)

        client.transport.loseConnection.assert_called_once_with()
        assert factory.exit_status == command.ExitStatus.SUCCESS

    def test_failed_command_exits_command_failed(self, reactor, connect) -> None:
        factory = command.build_tool(self.options, [])

        factory.deferred.errback(Failure(IOError("cannot write capture")))

        assert factory.exit_status == command.ExitStatus.COMMAND_FAILED

    def test_a_key_the_server_cannot_receive_exits_command_failed(self, reactor, connect) -> None:
        factory = command.build_tool(self.options, [])

        factory.deferred.errback(Failure(UnsupportedKeyError("option-e")))

        assert factory.exit_status == command.ExitStatus.COMMAND_FAILED

    def test_unparsable_command_exits_usage(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.build_tool(self.options, ["nosuchcommand"])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_missing_command_argument_exits_usage(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.build_tool(self.options, ["key"])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_script_scale_line_must_agree_with_the_session_scale(self, reactor, connect) -> None:
        self.options.downscale = (1920, 1080)
        command.build_tool(self.options, ["downscale", "1920x1080"])
        self.options.downscale = (1280, 800)
        with (
            contextlib.redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as raised,
        ):
            command.build_tool(self.options, ["downscale", "1920x1080"])
        assert raised.exception.code == command.ExitStatus.USAGE
        assert "VNCDOTOOL_DOWNSCALE" in stderr.getvalue()

    def test_unknown_key_exits_usage_before_connecting(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.build_tool(self.options, ["key", "Foo"])

        assert raised.exception.code == command.ExitStatus.USAGE
        connect.assert_not_called()

    def test_invalid_command_argument_exits_usage(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.build_tool(self.options, ["click", "notabutton"])

        assert raised.exception.code == command.ExitStatus.USAGE


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.Mock)
class TestVncdoArgvParameter(unittest.TestCase):
    """vncdo(argv) must feed the parser instead of mutating sys.argv, so a
    caller like _replay_client can build a synthetic invocation directly."""

    def test_argv_parameter_is_what_gets_parsed(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.vncdo(["nosuchcommand"])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_leading_option_looking_number_is_a_usage_error(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.vncdo(["-10", "20"])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_malformed_secret_is_a_usage_error(self, reactor, connect) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            command.vncdo(["--secret", "LOGIN=vault:x", "typesecret", "LOGIN"])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_an_env_secret_reads_the_prefixed_variable(self, reactor, connect) -> None:
        with (
            mock.patch.dict("os.environ", {"VNCDOTOOL_SECRET_CI_LOGIN": "hunter2"}),
            mock.patch("vncdotool.command.build_tool") as build_tool,
        ):
            with self.assertRaises(SystemExit):
                command.vncdo(["--secret", "LOGIN=env:CI_LOGIN", "typesecret", "LOGIN"])
            options = build_tool.call_args.args[0]
            self.assertEqual(options.secrets.value("LOGIN"), "hunter2")

    def test_the_environment_declares_a_secret_for_typesecret(self, reactor, connect) -> None:
        with (
            mock.patch.dict("os.environ", {"VNCDOTOOL_SECRET_CI_LOGIN": "hunter2"}),
            mock.patch("vncdotool.command.build_tool") as build_tool,
            self.assertRaises(SystemExit),
        ):
            command.vncdo(["typesecret", "CI_LOGIN"])

        options = build_tool.call_args.args[0]
        self.assertEqual(options.secrets.value("CI_LOGIN"), "hunter2")

    def options_for(self, argv, env) -> argparse.Namespace:
        with (
            mock.patch.dict("os.environ", env),
            mock.patch("vncdotool.command.build_tool") as build_tool,
            self.assertRaises(SystemExit),
        ):
            command.vncdo(argv + ["key", "a"])
        return build_tool.call_args.args[0]

    def run_with_video(self, name, *before) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            command.vncdo([*before, "--video", name, "key", "a"])
        self.status = raised.exception.code

    def test_video_records_to_the_file_and_closes_it_after_the_run(self, reactor, connect) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch("vncdotool.command.Recorder") as recorder,
        ):
            reactor.run.side_effect = lambda: recorder.return_value.close.assert_not_called()
            self.run_with_video(os.path.join(tmp, "run.webm"))
        recorder.assert_called_once_with(Path(tmp, "run.webm"))
        recorder.return_value.close.assert_called_once_with()

    def test_a_video_that_is_not_webm_is_a_usage_error(self, reactor, connect) -> None:
        self.run_with_video("run.mp4")
        self.assertEqual(self.status, command.ExitStatus.USAGE)
        reactor.run.assert_not_called()

    def test_a_video_in_a_missing_directory_is_a_usage_error(self, reactor, connect) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.run_with_video(os.path.join(tmp, "absent", "run.webm"))
        self.assertEqual(self.status, command.ExitStatus.USAGE)
        reactor.run.assert_not_called()

    def test_a_vnc_url_leaves_no_password_in_the_server(self, reactor, connect) -> None:
        options = self.options_for(
            ["-s", "vnc://:secret@127.0.0.1:5901"], {"VNCDOTOOL_PASSWORD": "env"}
        )

        self.assertEqual(
            (options.server, options.host, options.port), ("127.0.0.1::5901", "127.0.0.1", 5901)
        )
        self.assertEqual(options.password, "secret")

    def test_a_password_option_beats_the_vnc_url(self, reactor, connect) -> None:
        options = self.options_for(["-p", "flag"], {"VNCDOTOOL_SERVER": "vnc://:secret@h"})

        self.assertEqual(options.password, "flag")

    def test_a_vnc_url_without_a_password_uses_the_environment(self, reactor, connect) -> None:
        options = self.options_for(
            ["-s", "vnc://me@h"], {"VNCDOTOOL_PASSWORD": "env", "VNCDOTOOL_USERNAME": "env"}
        )

        self.assertEqual((options.username, options.password), ("me", "env"))

    def test_a_malformed_vnc_url_is_a_usage_error_without_the_password(
        self, reactor, connect
    ) -> None:
        with (
            contextlib.redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as raised,
        ):
            command.vncdo(["-s", "vnc://:hunter2/x@h", "key", "a"])

        self.assertEqual(raised.exception.code, command.ExitStatus.USAGE)
        self.assertNotIn("hunter2", stderr.getvalue())

    def test_help_does_not_print_the_configured_server(self, reactor, connect) -> None:
        with (
            mock.patch.dict("os.environ", {"VNCDOTOOL_SERVER": "vnc://:hunter2@h"}),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            self.assertRaises(SystemExit),
        ):
            command.vncdo(["--help"])

        self.assertIn("--server", stdout.getvalue())
        self.assertNotIn("hunter2", stdout.getvalue())

    def test_no_argv_reports_missing_command(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.vncdo([])

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_leading_mcp_hands_the_rest_to_the_mcp_server(self, reactor, connect) -> None:
        with mock.patch("vncdotool.mcp.main") as serve:
            command.vncdo(["mcp", "-s", "vncserver", "--downscale", "off"])

        serve.assert_called_once_with(["-s", "vncserver", "--downscale", "off"])
        connect.assert_not_called()


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.MagicMock)
class TestVncdoPixelFormatOption(unittest.TestCase):
    def test_pixel_format_option_sets_factory_pixel_format(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(["-s", "127.0.0.1::5900", "--pixel-format", "rgb565", "key", "a"])

        factory = connect.call_args.args[0]
        assert factory.pixel_format == pixelformat.PIXEL_FORMATS["rgb565"]


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.MagicMock)
class TestVncdoJpegQualityOption(unittest.TestCase):
    def test_a_level_reaches_the_factory(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(
                ["-s", "127.0.0.1::5900", "--encodings", "tight", "--jpeg-quality", "9", "key", "a"]
            )

        assert connect.call_args.args[0].jpeg_quality == 9

    def test_a_level_without_tight_is_a_usage_error(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.vncdo(
                ["-s", "127.0.0.1::5900", "--encodings", "zrle", "--jpeg-quality", "9", "key", "a"]
            )

        assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_level_needs_no_encodings_flag(self, reactor, connect) -> None:
        """Tight is on the default list, so --jpeg-quality alone applies."""
        with self.assertRaises(SystemExit):
            command.vncdo(["-s", "127.0.0.1::5900", "--jpeg-quality", "9", "key", "a"])

        assert connect.call_args.args[0].jpeg_quality == 9

    def test_without_the_flag_no_level_is_offered(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(["-s", "127.0.0.1::5900", "key", "a"])

        assert connect.call_args.args[0].jpeg_quality is None

    def test_a_level_outside_the_ten_is_a_usage_error(self, reactor, connect) -> None:
        for level in ("-1", "10"):
            with self.subTest(level=level):
                with self.assertRaises(SystemExit) as raised:
                    command.vncdo(["-s", "127.0.0.1::5900", "--jpeg-quality", level, "key", "a"])

                assert raised.exception.code == command.ExitStatus.USAGE


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.MagicMock)
class TestVncdoExpectOptions(unittest.TestCase):
    def test_both_reach_the_factory(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(["-s", "127.0.0.1::5900", "--fuzz", "64", "--blur", "2", "key", "a"])

        factory = connect.call_args.args[0]
        assert factory.fuzz == 64
        assert factory.blur == 2

    def test_without_the_flags_the_format_decides(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(["-s", "127.0.0.1::5900", "key", "a"])

        factory = connect.call_args.args[0]
        assert factory.fuzz is None
        assert factory.blur == 0

    def test_a_jpeg_quality_blurs_without_being_asked(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(
                ["-s", "127.0.0.1::5900", "--encodings", "tight", "--jpeg-quality", "5", "key", "a"]
            )

        assert connect.call_args.args[0].blur == command.LOSSY_BLUR

    def test_an_explicit_blur_beats_the_jpeg_default(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit):
            command.vncdo(['-s', '127.0.0.1::5900', '--encodings', 'tight',
                           '--jpeg-quality', '5', '--blur', '0', 'key', 'a'])  # fmt: skip

        assert connect.call_args.args[0].blur == 0

    def test_a_fuzz_off_the_scale_is_a_usage_error(self, reactor, connect) -> None:
        for fuzz in ("-1", "256"):
            with self.subTest(fuzz=fuzz):
                with self.assertRaises(SystemExit) as raised:
                    command.vncdo(["-s", "127.0.0.1::5900", "--fuzz", fuzz, "key", "a"])

                assert raised.exception.code == command.ExitStatus.USAGE

    def test_a_negative_blur_is_a_usage_error(self, reactor, connect) -> None:
        with self.assertRaises(SystemExit) as raised:
            command.vncdo(["-s", "127.0.0.1::5900", "--blur", "-1", "key", "a"])

        assert raised.exception.code == command.ExitStatus.USAGE


class TestReplayClient(unittest.TestCase):
    """_replay_client turns a loaded Capture into a `vncdo` invocation."""

    def setUp(self) -> None:
        self.op = mock.Mock()
        self.options = mock.Mock(connect="127.0.0.1::5999", password=None)

    def make_capture(self, session_vdo: bytes = b"", auth_preserved: bool = False) -> Capture:
        meta = {"auth": "preserved"} if auth_preserved else None
        return Capture(s2c=b"", session_vdo=session_vdo, meta=meta)

    @mock.patch("vncdotool.command.vncdo")
    def test_password_forwarded_when_given(self, vncdo) -> None:
        self.options.password = "secret"
        capture = self.make_capture(session_vdo=b"key a\n")

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        argv = vncdo.call_args.args[0]
        assert argv[:4] == ["-s", "127.0.0.1::5999", "-p", "secret"]

    @mock.patch("vncdotool.command.vncdo")
    def test_no_password_option_omits_flag(self, vncdo) -> None:
        capture = self.make_capture(session_vdo=b"key a\n")

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        argv = vncdo.call_args.args[0]
        assert "-p" not in argv

    @mock.patch("vncdotool.command.vncdo")
    def test_script_written_passed_and_cleaned_up(self, vncdo) -> None:
        capture = self.make_capture(session_vdo=b"key a\n")

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        argv = vncdo.call_args.args[0]
        script = argv[-1]
        assert os.path.basename(script) == "session.vdo"
        assert not os.path.exists(script), "TemporaryDirectory should clean up its workdir"

    @mock.patch("vncdotool.command.vncdo")
    def test_extra_commands_appended_without_script_when_session_empty(self, vncdo) -> None:
        capture = self.make_capture(session_vdo=b"   \n")

        command._replay_client(self.op, self.options, capture, "archive.zip", ["key", "a"])

        argv = vncdo.call_args.args[0]
        assert argv == ["-s", "127.0.0.1::5999", "key", "a"]

    @mock.patch("vncdotool.command.vncdo")
    def test_no_session_and_no_extra_is_a_usage_error(self, vncdo) -> None:
        capture = self.make_capture(session_vdo=b"")

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        assert self.op.error.called
        assert "archive.zip" in self.op.error.call_args.args[0]

    @mock.patch("vncdotool.command.log")
    @mock.patch("vncdotool.command.vncdo")
    def test_auth_preserved_warns_in_client_mode(self, vncdo, log) -> None:
        capture = self.make_capture(session_vdo=b"key a\n", auth_preserved=True)

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        assert log.warning.called
        args = log.warning.call_args.args
        message = args[0] % args[1:]
        assert "-p" in message or "password" in message

    @mock.patch("vncdotool.command.log")
    @mock.patch("vncdotool.command.vncdo")
    def test_auth_not_preserved_does_not_warn(self, vncdo, log) -> None:
        capture = self.make_capture(session_vdo=b"key a\n", auth_preserved=False)

        command._replay_client(self.op, self.options, capture, "archive.zip", [])

        assert not log.warning.called


class CLIParsingTestCase(unittest.TestCase):
    """Base for tests that watch what a parser produced.

    Every entry point ends in sys.exit(), so the helpers swallow SystemExit
    and report the parse. The reactor is a stand-in throughout: no test here
    may start one.
    """

    def patch(self, target, *args, **kwargs):
        patcher = mock.patch(target, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self) -> None:
        super().setUp()
        self.patch("vncdotool.command.reactor", new_callable=mock.MagicMock)
        self.patch("vncdotool.command.setup_logging")

    def assertUsageError(self, call) -> str:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                call()
        assert raised.exception.code == command.ExitStatus.USAGE, stderr.getvalue()
        return stderr.getvalue()


class TestVncdoArgumentParsing(CLIParsingTestCase):
    """Where `vncdo` stops reading options and starts reading commands.

    The trailing command list may hold anything a command takes -- negative
    coordinates, a bare `-`, a word starting with `--` -- so the boundary is
    part of the CLI contract rather than an accident of the parser.
    """

    def setUp(self) -> None:
        super().setUp()
        self.build_tool = self.patch("vncdotool.command.build_tool")

    def parse(self, argv):
        with self.assertRaises(SystemExit):
            command.vncdo(argv)
        return self.build_tool.call_args.args

    def usage_error(self, argv) -> str:
        return self.assertUsageError(lambda: command.vncdo(argv))

    def output_of(self, argv) -> str:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                command.vncdo(argv)
        assert raised.exception.code == 0
        return stdout.getvalue()

    def test_commands_reach_build_tool(self) -> None:
        options, args = self.parse(["key", "ctrl-c"])
        assert args == ["key", "ctrl-c"]

    def test_options_before_the_commands_are_parsed(self) -> None:
        options, args = self.parse(["-v", "-v", "-s", "1.2.3.4", "key", "a"])
        assert options.verbose == 2
        assert options.server == "1.2.3.4"
        assert args == ["key", "a"]

    def test_options_after_the_first_command_are_command_arguments(self) -> None:
        options, args = self.parse(["key", "a", "-v"])
        assert args == ["key", "a", "-v"]
        assert options.verbose == 0

    def test_double_dash_is_dropped_before_the_command_list(self) -> None:
        options, args = self.parse(["-v", "--", "key", "a"])
        assert args == ["key", "a"]

    def test_double_dash_after_a_command_is_a_command_argument(self) -> None:
        options, args = self.parse(["key", "--", "a"])
        assert args == ["key", "--", "a"]

    def test_negative_coordinates_are_command_arguments(self) -> None:
        options, args = self.parse(["move", "-10", "20"])
        assert args == ["move", "-10", "20"]

    def test_a_bare_dash_names_stdin(self) -> None:
        options, args = self.parse(["-"])
        assert args == ["-"]

    def test_password_short_and_long(self) -> None:
        for argv in (["-p", "sekrit", "key", "a"], ["--password", "sekrit", "key", "a"]):
            self.build_tool.reset_mock()
            options, args = self.parse(argv)
            assert options.password == "sekrit"
            assert args == ["key", "a"]

    def test_a_password_starting_with_a_dash_needs_the_attached_form(self) -> None:
        """optparse took `-p -dash`; argparse reads a separate argument that
        looks like an option as one, so the value has to be attached."""
        for argv in (["-p-dash", "key", "a"], ["--password=-dash", "key", "a"]):
            self.build_tool.reset_mock()
            options, args = self.parse(argv)
            assert options.password == "-dash", argv
            assert args == ["key", "a"]

        assert "--password" in self.usage_error(["-p", "-dash", "key", "a"])

    def test_a_password_that_is_a_negative_number(self) -> None:
        options, args = self.parse(["-p", "-123", "key", "a"])
        assert options.password == "-123"

    def test_numeric_options_are_converted(self) -> None:
        options, args = self.parse(["--delay", "25", "-w", "2.5", "-t", "1.5", "key", "a"])
        assert options.delay == 25
        assert options.warp == 2.5
        assert options.timeout == 1.5

    def test_the_delay_default_comes_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"VNCDOTOOL_DELAY": "25"}):
            options, args = self.parse(["key", "a"])
        assert options.delay == 25

    def test_the_timeout_defaults_to_a_minute(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("VNCDOTOOL_TIMEOUT", None)
            options, args = self.parse(["key", "a"])
        assert options.timeout == 60

    def test_the_timeout_default_comes_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"VNCDOTOOL_TIMEOUT": "2.5"}):
            options, args = self.parse(["key", "a"])
        assert options.timeout == 2.5

    def test_the_downscale_default_comes_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"VNCDOTOOL_DOWNSCALE": "1280x800"}):
            options, args = self.parse(["key", "a"])
        assert options.downscale == (1280, 800)

    def test_the_downscale_flag_beats_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"VNCDOTOOL_DOWNSCALE": "1280x800"}):
            options, args = self.parse(["--downscale", "off", "key", "a"])
        assert options.downscale is None

    def test_downscale_is_off_without_flag_or_environment(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("VNCDOTOOL_DOWNSCALE", None)
            options, args = self.parse(["key", "a"])
        assert options.downscale is None

    def test_a_bad_downscale_in_the_environment_is_a_usage_error(self) -> None:
        with mock.patch.dict(os.environ, {"VNCDOTOOL_DOWNSCALE": "1.5"}):
            assert "downscale" in self.usage_error(["key", "a"])

    def test_a_zero_timeout_is_accepted(self) -> None:
        options, args = self.parse(["-t", "0", "key", "a"])
        assert options.timeout == 0

    def test_a_negative_timeout_is_a_usage_error(self) -> None:
        assert "--timeout" in self.usage_error(["-t", "-1", "key", "a"])

    def test_a_zero_warp_is_a_usage_error(self) -> None:
        assert "--warp" in self.usage_error(["-w", "0", "pause", "1"])

    def test_a_negative_warp_is_a_usage_error(self) -> None:
        assert "--warp" in self.usage_error(["-w", "-1", "key", "a"])

    def test_incremental_refreshes_is_removed_with_a_pointer_to_the_docs(self) -> None:
        message = self.usage_error(["--incremental-refreshes", "capture", "x.png"])
        assert "removed" in message
        assert "upgrading/#vncdo-incremental-refreshes-is-removed" in message

    def test_the_short_incremental_flag_is_removed_too(self) -> None:
        assert "upgrading/#vncdo-incremental-refreshes-is-removed" in self.usage_error(
            ["-i", "capture", "x.png"]
        )

    def test_the_apple_input_wait_reaches_the_factory(self) -> None:
        self.parse(["--quirk-apple-input-wait", "4.5", "key", "a"])
        assert self.build_tool.return_value.apple_input_wait == 4.5

    def test_the_apple_input_wait_defaults_to_the_client_wait(self) -> None:
        options, args = self.parse(["key", "a"])
        assert options.quirk_apple_input_wait == screensharing.INPUT_WAIT_SECONDS

    def test_a_negative_apple_input_wait_is_a_usage_error(self) -> None:
        assert "--quirk-apple-input-wait" in self.usage_error(
            ["--quirk-apple-input-wait", "-1", "key", "a"]
        )

    def test_credentials_and_server_default_from_the_environment(self) -> None:
        env = {
            "VNCDOTOOL_PASSWORD": "sekrit",
            "VNCDOTOOL_USERNAME": "alice",
            "VNCDOTOOL_SERVER": "1.2.3.4::5901",
        }
        with mock.patch.dict(os.environ, env):
            options, args = self.parse(["key", "a"])
        assert options.password == "sekrit"
        assert options.username == "alice"
        assert options.server == "1.2.3.4::5901"

    def test_options_override_the_environment(self) -> None:
        env = {
            "VNCDOTOOL_PASSWORD": "sekrit",
            "VNCDOTOOL_USERNAME": "alice",
            "VNCDOTOOL_SERVER": "1.2.3.4::5901",
        }
        with mock.patch.dict(os.environ, env):
            options, args = self.parse(["-p", "other", "-u", "bob", "-s", "5.6.7.8", "key", "a"])
        assert options.password == "other"
        assert options.username == "bob"
        assert options.server == "5.6.7.8"

    def test_server_defaults_to_loopback(self) -> None:
        options, args = self.parse(["key", "a"])
        assert options.server == "127.0.0.1"

    def test_flags_default_off(self) -> None:
        options, args = self.parse(["key", "a"])
        assert not options.force_caps
        assert options.cursor is None
        assert not options.disable_desktop_resizing

    def test_no_command_is_a_usage_error(self) -> None:
        assert "no command provided" in self.usage_error([])

    def test_unknown_option_is_a_usage_error(self) -> None:
        assert "--nope" in self.usage_error(["--nope", "key", "a"])

    def test_a_non_numeric_delay_is_a_usage_error(self) -> None:
        assert "--delay" in self.usage_error(["--delay", "soon", "key", "a"])

    def test_a_non_numeric_display_is_a_usage_error(self) -> None:
        message = self.usage_error(["-s", "127.0.0.1:x", "pause", "0"])
        assert "127.0.0.1:x" in message

    def test_a_non_numeric_port_is_a_usage_error(self) -> None:
        message = self.usage_error(["-s", "127.0.0.1::y", "pause", "0"])
        assert "127.0.0.1::y" in message

    def test_a_display_before_a_port_is_a_usage_error(self) -> None:
        message = self.usage_error(["-s", "127.0.0.1:x:5901", "pause", "0"])
        assert "127.0.0.1:x:5901" in message

    def test_a_bad_websocket_address_redacts_its_query(self) -> None:
        message = self.usage_error(["-s", "ws://localhost:x/vnc?password=selenoid", "pause", "0"])
        assert "ws://localhost:x/vnc?<redacted>" in message
        assert "selenoid" not in message
        assert "port is not a number" in message

    def test_a_bad_websocket_address_redacts_its_query_in_json(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            stderr = self.usage_error(
                ["--json", "-s", "ws://localhost:x/vnc?password=selenoid", "pause", "0"]
            )
        payload = json.loads(stdout.getvalue())
        assert payload["exit_status"] == command.ExitStatus.USAGE
        assert payload["error"]["kind"] == "USAGE"
        assert "selenoid" not in payload["error"]["message"]
        assert "ws://localhost:x/vnc?<redacted>" in payload["error"]["message"]
        assert "selenoid" not in stderr

    def test_an_out_of_range_websocket_port_keeps_the_reason(self) -> None:
        message = self.usage_error(["-s", "wss://h:99999/", "pause", "0"])
        assert "wss://h:99999/" in message
        assert "port is not a number from 0 to 65535" in message

    def test_an_unknown_pixel_format_is_a_usage_error(self) -> None:
        assert "rgb999" in self.usage_error(["--pixel-format", "rgb999", "key", "a"])

    def test_downscale_takes_a_size_or_off(self) -> None:
        self.assertEqual(command.parse_downscale("1280X800"), (1280, 800))
        self.assertIsNone(command.parse_downscale("off"))

    def test_a_malformed_downscale_is_a_usage_error(self) -> None:
        for bad in ("0", "2", "1/2", "0x100", "axb", "1920x", "0.5", "-2"):
            assert "--downscale" in self.usage_error(["--downscale", bad, "key", "a"]), bad

    def test_help_lists_the_command_vocabulary(self) -> None:
        help_text = self.output_of(["--help"])
        assert "Common Commands (CMD):" in help_text
        assert "key KEY" in help_text
        assert "rstable SECONDS X Y W H [FUZZ]" in help_text

    def test_help_lists_every_exit_status(self) -> None:
        help_text = self.output_of(["--help"])
        listed = help_text.split("Exit Status:", 1)[1].split()
        for status in command.ExitStatus:
            assert str(int(status)) in listed, status

    def test_help_says_the_pointer_does_not_survive_an_invocation(self) -> None:
        assert "move 100 100 click 1" in self.output_of(["--help"])

    def test_help_expands_every_placeholder(self) -> None:
        help_text = self.output_of(["--help"])
        assert "[options] CMD CMDARGS|-|filename" in help_text
        for unexpanded in ("%prog", "%default", "%(prog)s", "%(default)s"):
            assert unexpanded not in help_text, unexpanded

    def test_version_is_reported(self) -> None:
        from vncdotool import __version__

        assert __version__ in self.output_of(["--version"])


class TestVnclogArgumentParsing(CLIParsingTestCase):
    """`vnclog`'s option checks, including the ones that turn a ValueError
    from check_capture_target into a usage error."""

    def setUp(self) -> None:
        super().setUp()
        self.build_proxy = self.patch("vncdotool.command.build_proxy")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def parse(self, argv):
        self.patch("sys.argv", ["vnclog"] + argv)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                command.vnclog()
        return self.build_proxy.call_args.args[0]

    def usage_error(self, argv) -> str:
        self.patch("sys.argv", ["vnclog"] + argv)
        return self.assertUsageError(command.vnclog)

    def test_output_and_options_reach_the_proxy(self) -> None:
        options = self.parse(["--listen", "5910", "-s", "1.2.3.4", "-"])
        assert options.listen == 5910
        assert options.host == "1.2.3.4"

    def test_the_recorded_server_address_has_no_password(self) -> None:
        options = self.parse(["-s", "vnc://:secret@1.2.3.4:5901", "-"])
        assert (options.server, options.port) == ("1.2.3.4::5901", 5901)

    def test_password_required_is_still_accepted(self) -> None:
        assert self.parse(["--password-required", "-s", "1.2.3.4", "-"]).host == "1.2.3.4"

    def test_missing_output_is_a_usage_error(self) -> None:
        assert "incorrect number of arguments" in self.usage_error([])

    def test_a_second_output_is_a_usage_error(self) -> None:
        assert "incorrect number of arguments" in self.usage_error(["one.vdo", "two.vdo"])

    def test_capture_raw_target_must_end_in_zip(self) -> None:
        target = os.path.join(self.tmp, "capture.tar")
        assert "must end in .zip" in self.usage_error(["--capture-raw", target])

    def test_capture_raw_target_directory_must_exist(self) -> None:
        target = os.path.join(self.tmp, "nowhere", "capture.zip")
        assert "does not exist" in self.usage_error(["--capture-raw", target])

    def test_capture_raw_takes_no_output(self) -> None:
        target = os.path.join(self.tmp, "capture.zip")
        assert "OUTPUT is implied" in self.usage_error(["--capture-raw", target, "out.vdo"])

    def test_one_shot_and_file_per_client_conflict(self) -> None:
        assert "--file-per-client" in self.usage_error(["--one-shot", "--file-per-client", "out"])

    def test_capture_raw_unsafe_alone_is_a_usage_error(self) -> None:
        assert "--capture-raw-unsafe" in self.usage_error(["--capture-raw-unsafe", "out.vdo"])

    def test_a_non_numeric_listen_port_is_a_usage_error(self) -> None:
        assert "--listen" in self.usage_error(["--listen", "soon", "out.vdo"])

    def test_viewer_arguments_reach_the_viewer(self) -> None:
        self.build_proxy.return_value.listen_port = 5910
        self.parse(["--viewer", "vncviewer -Encoding 'Raw'", "-"])
        _, executable, args = command.reactor.spawnProcess.call_args.args[:3]
        assert executable == "vncviewer"
        assert args == ["vncviewer", "-Encoding", "Raw", "127.0.0.1::5910"]

    def test_viewer_dials_an_ipv6_bind_address_in_brackets(self) -> None:
        self.build_proxy.return_value.listen_port = 5910
        self.parse(["--bind", "::1", "--viewer", "vncviewer", "-"])
        assert command.reactor.spawnProcess.call_args.args[2] == ["vncviewer", "[::1]::5910"]

    def test_viewer_dials_localhost_for_a_wildcard_bind(self) -> None:
        self.build_proxy.return_value.listen_port = 5910
        self.parse(["--bind", "0.0.0.0", "--viewer", "vncviewer", "-"])
        assert command.reactor.spawnProcess.call_args.args[2] == ["vncviewer", "localhost::5910"]

    def test_a_viewer_that_cannot_start_is_a_usage_error(self) -> None:
        self.build_proxy.return_value.listen_port = 5910
        command.reactor.spawnProcess.side_effect = FileNotFoundError(2, "No such file or directory")
        assert "--viewer" in self.usage_error(["--viewer", "novncviewer", "-"])

    def test_an_unbalanced_viewer_quote_is_a_usage_error(self) -> None:
        assert "--viewer" in self.usage_error(["--viewer", "vncviewer 'Raw", "-"])

    def test_a_non_numeric_server_display_is_a_usage_error(self) -> None:
        message = self.usage_error(["-s", "127.0.0.1:x", "out.vdo"])
        assert "127.0.0.1:x" in message

    def test_bind_defaults_to_loopback(self) -> None:
        assert self.parse(["-"]).bind == "127.0.0.1"

    def test_bind_reaches_the_proxy(self) -> None:
        assert self.parse(["--bind", "0.0.0.0", "-"]).bind == "0.0.0.0"


class TestVnclogListenAddress(unittest.TestCase):
    def test_build_proxy_listens_on_the_bind_address(self) -> None:
        options = argparse.Namespace(
            host="127.0.0.1",
            port=5900,
            server="127.0.0.1",
            address_family=socket.AF_INET,
            listen=5902,
            bind="127.0.0.1",
        )
        with mock.patch("vncdotool.command.reactor") as reactor:
            reactor.listenTCP.return_value.getHost.return_value = IPv4Address(
                "TCP", "127.0.0.1", 5902
            )
            command.build_proxy(options, argparse.ArgumentParser())

        reactor.listenTCP.assert_called_once()
        self.assertEqual(reactor.listenTCP.call_args.kwargs, {"interface": "127.0.0.1"})


class TestVncdoReplayArgumentParsing(CLIParsingTestCase):
    """`vncdo-replay` reads options on either side of the archive, but the
    command list has to run straight on from it: the functional suite starts
    it as `--server ARCHIVE --listen PORT --forever`, and docs/capture.md
    drives it as `ARCHIVE CMD ARGS...`."""

    def setUp(self) -> None:
        super().setUp()
        self.capture = Capture(s2c=b"", session_vdo=b"key a\n", meta=None)
        self.patch("vncdotool.replay.load_capture", return_value=self.capture)
        self.factory = self.patch("vncdotool.replay.ReplayFactory")
        self.replay_client = self.patch("vncdotool.command._replay_client")

    def run_replay(self, argv) -> None:
        self.patch("sys.argv", ["vncdo-replay"] + argv)
        command.vncdo_replay()

    def usage_error(self, argv) -> str:
        self.patch("sys.argv", ["vncdo-replay"] + argv)
        return self.assertUsageError(command.vncdo_replay)

    def test_server_options_follow_the_archive(self) -> None:
        self.run_replay(["--server", "capture.zip", "--listen", "5999", "--forever"])
        options = self.factory.call_args.kwargs
        assert options["forever"] is True
        assert command.reactor.listenTCP.call_args.args[0] == 5999

    def test_an_address_that_cannot_be_bound_is_a_usage_error(self) -> None:
        command.reactor.listenTCP.side_effect = CannotListenError(
            "10.255.255.1", 5999, OSError(49, "Can't assign requested address")
        )
        assert (
            "cannot listen on 10.255.255.1::5999: Can't assign requested address"
            in self.usage_error(["--server", "capture.zip", "--bind", "10.255.255.1"])
        )

    def test_commands_follow_the_archive(self) -> None:
        self.run_replay(["-s", "127.0.0.1::5999", "capture.zip", "capture", "out.png"])
        archive, extra = self.replay_client.call_args.args[3:]
        assert archive == "capture.zip"
        assert extra == ["capture", "out.png"]

    def test_an_option_between_the_archive_and_the_commands_is_a_usage_error(self) -> None:
        """optparse read the commands past the option; argparse matches one
        contiguous run of positionals, so the commands go unmatched."""
        assert "unrecognized arguments: capture out.png" in self.usage_error(
            ["capture.zip", "-v", "capture", "out.png"]
        )

    def test_no_archive_is_a_usage_error(self) -> None:
        assert "no capture archive" in self.usage_error([])

    def test_server_mode_refuses_commands(self) -> None:
        assert "takes no commands" in self.usage_error(["--server", "capture.zip", "key", "a"])


class TestVncdoCursorOptions(CLIParsingTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect = self.patch("vncdotool.command.factory_connect")

    def cursor(self, *options):
        with self.assertRaises(SystemExit):
            command.vncdo([*options, "key", "a"])
        return self.connect.call_args.args[0].cursor

    def assertExclusive(self, *options) -> None:
        assert "not allowed with" in self.assertUsageError(
            lambda: command.vncdo([*options, "key", "a"])
        )

    def test_the_default_omits_the_pointer(self) -> None:
        assert self.cursor() is CursorMode.OMIT

    def test_each_mode_survives(self) -> None:
        for mode in CursorMode:
            assert self.cursor("--cursor", str(mode)) is mode

    def test_localcursor_still_means_local(self) -> None:
        assert self.cursor("--localcursor") is CursorMode.LOCAL

    def test_nocursor_still_means_none(self) -> None:
        assert self.cursor("--nocursor") is CursorMode.OMIT

    def test_the_same_option_may_be_repeated(self) -> None:
        assert self.cursor("--nocursor", "--nocursor") is CursorMode.OMIT
        assert self.cursor("--cursor", "local", "--cursor", "server") is CursorMode.SERVER

    def test_an_alias_agreeing_with_cursor_is_a_usage_error(self) -> None:
        self.assertExclusive("--cursor", "local", "--localcursor")

    def test_the_two_aliases_cannot_both_be_given(self) -> None:
        self.assertExclusive("--localcursor", "--nocursor")

    def test_an_explicit_cursor_none_is_not_mistaken_for_the_default(self) -> None:
        self.assertExclusive("--cursor", "none", "--localcursor")


def scaled_cli_client(downscale: tuple[int, int] | None) -> command.VNCDoToolClient:
    factory = command.VNCDoCLIFactory()
    factory.downscale = downscale
    return factory.buildProtocol(None)


class TestJSONReport(unittest.TestCase):
    def rendered(self, report, status=command.ExitStatus.SUCCESS) -> dict:
        return json.loads(report.render(status))

    def connected_client(self, downscale=None):
        client = scaled_cli_client(downscale)
        client.updateDesktopSize(1280, 800)
        client.name, client.x, client.y = b"desk", 640, 400
        return client

    def test_a_scaled_run_reports_the_scale_and_a_scaled_pointer(self) -> None:
        report = command.JSONReport()
        report.connected(self.connected_client(downscale=(512, 512)))
        rendered = self.rendered(report)
        self.assertEqual(
            rendered["desktop"], {"name": "desk", "width": 1280, "height": 800, "scale_factor": 2.5}
        )
        self.assertEqual(rendered["pointer"], {"x": 256, "y": 160})

    def test_a_run_that_never_connected_has_no_desktop(self) -> None:
        self.assertEqual(
            self.rendered(command.JSONReport(), command.ExitStatus.CONNECTION_FAILED),
            {
                "exit_status": 10,
                "desktop": None,
                "pointer": None,
                "captures": [],
                "error": None,
            },
        )

    def test_a_connected_run_reports_desktop_and_pointer(self) -> None:
        report = command.JSONReport()
        report.connected(self.connected_client())
        rendered = self.rendered(report)
        self.assertEqual(
            rendered["desktop"], {"name": "desk", "width": 1280, "height": 800, "scale_factor": 1}
        )
        self.assertEqual(rendered["pointer"], {"x": 640, "y": 400})

    def test_a_capture_reports_the_size_written(self) -> None:
        report = command.JSONReport()
        client = self.connected_client()
        client.captured_size = (1024, 768)
        report.captured(client, "whole.png")
        client.captured_size = (10, 20)
        report.captured(client, "part.png")
        self.assertEqual(
            self.rendered(report)["captures"],
            [
                {"path": "whole.png", "width": 1024, "height": 768},
                {"path": "part.png", "width": 10, "height": 20},
            ],
        )

    def test_the_first_failure_is_the_one_reported(self) -> None:
        report = command.JSONReport()
        report.running(None, ["expect done.png 5"])
        report.failed(command.ExitStatus.TIMEOUT, "expect done.png: no match within 60s")
        report.failed(command.ExitStatus.CONNECTION_LOST, "gone")
        self.assertEqual(
            self.rendered(report, command.ExitStatus.TIMEOUT)["error"],
            {
                "kind": "TIMEOUT",
                "message": "expect done.png: no match within 60s",
                "command": "expect done.png 5",
            },
        )


@mock.patch("vncdotool.command.factory_connect")
@mock.patch("vncdotool.command.reactor", new_callable=mock.Mock)
class TestJSONReportThroughBuildTool(unittest.TestCase):
    def options(self, report) -> mock.Mock:
        return mock.Mock(
            verbose=False,
            delay=None,
            warp=1.0,
            host="127.0.0.1",
            port=5900,
            address_family=socket.AF_INET,
            timeout=0,
            report=report,
            downscale=None,
            workdir=None,
            video=None,
        )

    def test_a_script_is_read_from_the_workdir(self, reactor, connect) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "test.vdo"), "w") as script:
                script.write("move 3 4\n")
            report = command.JSONReport()
            options = self.options(report)
            options.workdir = tmp
            command.build_tool(options, ["test.vdo"])
            self.assertEqual(os.path.realpath(os.getcwd()), os.path.realpath(tmp))
        self.assertIsNone(report.error)

    def test_a_missing_file_to_type_is_a_usage_error(self, reactor, connect) -> None:
        report = command.JSONReport()
        with (
            self.assertRaises(SystemExit) as raised,
            mock.patch("sys.stdout"),
            mock.patch("sys.stderr"),
        ):
            command.build_tool(self.options(report), ["typefile", "absent.txt"])
        self.assertEqual(raised.exception.code, command.ExitStatus.USAGE)
        self.assertEqual(report.error["message"], "absent.txt: No such file or directory")  # type: ignore[index]
        connect.assert_not_called()

    def test_a_missing_workdir_is_a_usage_error(self, reactor, connect) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = command.JSONReport()
            options = self.options(report)
            options.workdir = os.path.join(tmp, "absent")
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                command.build_tool(options, ["pause", "0"])
            self.assertFalse(os.path.exists(options.workdir))
        self.assertEqual(report.error["kind"], "USAGE")
        self.assertIn("--workdir", report.error["message"])  # type: ignore[arg-type]

    def test_a_failing_command_is_named_as_typed(self, reactor, connect) -> None:
        report = command.JSONReport()
        factory = command.build_tool(
            self.options(report), ["move", "1", "2", "type", "a b", "key", "a"]
        )
        client = mock.Mock()
        client.name = b"desk"
        client.toNative.return_value = (1, 2)
        client._keyboard.decode.side_effect = [[0x61], [0x20], [0x62], ValueError("no such key")]

        with contextlib.redirect_stderr(io.StringIO()):
            factory.deferred.callback(client)

        self.assertEqual(
            report.error, {"kind": "COMMAND_FAILED", "message": "no such key", "command": "key a"}
        )
        self.assertIs(report.client, client)

    def test_a_failing_type_does_not_repeat_its_text(self, reactor, connect) -> None:
        report = command.JSONReport()
        factory = command.build_tool(self.options(report), ["type", "hunter2"])
        client = mock.Mock()
        client._keyboard.decode.side_effect = ValueError("no such key")

        with contextlib.redirect_stderr(io.StringIO()):
            factory.deferred.callback(client)

        self.assertEqual(report.error["command"], "type '<7 characters>'")

    def test_a_failing_typesecret_is_named_by_its_secret(self, reactor, connect) -> None:
        report = command.JSONReport()
        options = self.options(report)
        options.secrets = Secrets(values={"LOGIN": "hunter2"})
        factory = command.build_tool(options, ["typesecret", "LOGIN"])
        client = mock.Mock()
        client._keyboard.decode.side_effect = ValueError("refused")

        with contextlib.redirect_stderr(io.StringIO()):
            factory.deferred.callback(client)

        self.assertEqual(report.error["command"], "typesecret LOGIN")
        self.assertNotIn("hunter2", json.dumps(report.error))

    def test_an_undeclared_secret_exits_2_before_connecting(self, reactor, connect) -> None:
        report = command.JSONReport()
        options = self.options(report)
        options.secrets = Secrets(values={"DB": "hunter2"})
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as raised,
        ):
            command.build_tool(options, ["typesecret", "LOGIN"])
        self.assertEqual(raised.exception.code, command.ExitStatus.USAGE)
        connect.assert_not_called()
        self.assertNotIn("DB", err.getvalue())

    def test_pointer_prints_nothing_of_its_own(self, reactor, connect) -> None:
        factory = command.build_tool(self.options(command.JSONReport()), ["pointer"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            factory.deferred.callback(mock.Mock(name="client"))
        self.assertEqual(out.getvalue(), "")

    def test_an_unparsable_command_still_prints_the_object(self, reactor, connect) -> None:
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit):
                command.build_tool(self.options(command.JSONReport()), ["nosuchcommand"])
        rendered = json.loads(out.getvalue())
        self.assertEqual(rendered["exit_status"], 2)
        self.assertEqual(
            rendered["error"],
            {"kind": "USAGE", "message": 'unknown cmd "nosuchcommand"', "command": None},
        )


class TestVncdoJsonOption(CLIParsingTestCase):
    def test_a_bad_option_value_still_prints_the_object(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertUsageError(lambda: command.vncdo(["--json", "--timeout", "-1", "key", "a"]))
        self.assertEqual(json.loads(out.getvalue())["error"]["kind"], "USAGE")

    def test_without_json_stdout_stays_empty(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertUsageError(lambda: command.vncdo(["--timeout", "-1", "key", "a"]))
        self.assertEqual(out.getvalue(), "")

    def test_a_finished_run_prints_the_object(self) -> None:
        self.patch("vncdotool.command.factory_connect")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit):
                command.vncdo(["--json", "key", "a"])
        self.assertEqual(json.loads(out.getvalue())["exit_status"], int(command.ExitStatus.ERROR))


class TestErrorReporting(unittest.TestCase):
    REFUSED = ("-s", "127.0.0.1::1", "pause", "1")

    def setUp(self) -> None:
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_cli(self, program, *args, setup="pass", stderr=subprocess.PIPE):
        script = f"import sys; {setup}; from vncdotool.command import {program}; {program}()"
        return subprocess.run(
            [sys.executable, "-c", script, *args],
            cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
            text=True, timeout=10,
        )  # fmt: skip

    def run_broken(self, program, *args):
        reader, writer = os.pipe()
        os.close(reader)
        self.addCleanup(os.close, writer)
        return self.run_cli(program, *args, stderr=writer)

    def run_closed(self, program, *args):
        return self.run_cli(program, *args, setup="sys.stderr = sys.__stderr__ = None")

    def test_failed_connection_exits_when_stderr_is_broken(self) -> None:
        result = self.run_broken("vncdo", "--json", *self.REFUSED)

        assert result.returncode == command.ExitStatus.CONNECTION_FAILED
        assert json.loads(result.stdout)["error"]["kind"] == "CONNECTION_FAILED"

    def test_usage_error_keeps_its_status_when_stderr_is_broken(self) -> None:
        result = self.run_broken("vncdo", "--nosuch")

        assert result.returncode == command.ExitStatus.USAGE

    def test_unexpected_error_keeps_its_status_when_stderr_is_broken(self) -> None:
        result = self.run_broken("vnclog", "--listen", "0", "nodir/out.vdo")

        assert result.returncode == command.ExitStatus.ERROR

    def test_verbose_log_keeps_the_status_when_stderr_is_broken(self) -> None:
        result = self.run_broken("vncdo", "-vv", *self.REFUSED)

        assert result.returncode == command.ExitStatus.CONNECTION_FAILED

    @unittest.skipIf(os.name == "nt", "the viewer is a shell command")
    def test_viewer_outlives_a_broken_stderr(self) -> None:
        script = "echo one >&2; sleep 0.3; echo two >&2; touch finished"
        result = self.run_broken(
            "vnclog", "--listen", "0", "--viewer", f"sh -c '{script}'", "out.vdo"
        )

        assert result.returncode == command.ExitStatus.SUCCESS
        assert (self.cwd / "finished").exists()

    def test_json_is_all_of_stdout_when_stderr_is_closed(self) -> None:
        result = self.run_closed("vncdo", "--json", "nosuchcmd")

        assert result.returncode == command.ExitStatus.USAGE
        assert json.loads(result.stdout)["error"]["kind"] == "USAGE"

    @unittest.skipIf(os.name == "nt", "Windows arguments are always Unicode")
    def test_undecodable_argument_is_reported_when_stderr_is_closed(self) -> None:
        result = self.run_closed("vncdo", "--json", "\udcff")

        assert json.loads(result.stdout)["error"]["message"] == 'unknown cmd "\udcff"'

    def test_vnclog_leaves_stdout_alone_when_stderr_is_closed(self) -> None:
        result = self.run_closed("vnclog", "--listen", "0", "nodir/out.vdo")

        assert result.stdout == ""

    def test_replay_leaves_stdout_alone_when_stderr_is_closed(self) -> None:
        result = self.run_closed("vncdo_replay", "missing.zip")

        assert result.stdout == ""

    def test_unexpected_error_is_one_line_on_stderr_with_a_logfile(self) -> None:
        result = self.run_cli("vnclog", "--logfile", "x.log", "--listen", "99999999", "out.vdo")

        assert result.returncode == command.ExitStatus.ERROR
        assert result.stderr == "OverflowError: bind(): port must be 0-65535.\n"
        assert "Traceback" in (self.cwd / "x.log").read_text()

    def test_unexpected_error_is_reported_as_json(self) -> None:
        result = self.run_cli("vncdo", "--json", "--logfile", "nodir/x.log", "pause", "1")

        assert result.returncode == command.ExitStatus.ERROR
        error = json.loads(result.stdout)["error"]
        assert error["kind"] == "ERROR"
        assert error["message"].startswith("FileNotFoundError: ")
        assert "Traceback" in result.stderr


class ClockReactor(Clock):
    def stop(self) -> None:
        pass


@mock.patch("vncdotool.command.factory_connect")
class TestPerWaitTimeout(unittest.TestCase):
    def setUp(self) -> None:
        self.reactor = ClockReactor()
        for target in ("vncdotool.command.reactor", "vncdotool.client.reactor"):
            self.enterContext(mock.patch(target, self.reactor))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def run_for(self, seconds, timeout, args, workdir=None, report=None, screen=None):
        options = mock.Mock(
            verbose=False,
            delay=None,
            warp=1.0,
            timeout=timeout,
            downscale=None,
            workdir=workdir,
            video=None,
            report=report or command.Report(),
        )
        factory = command.build_tool(options, args)
        client = factory.buildProtocol(None)
        client.transport = mock.Mock()
        client.width, client.height = 800, 600
        client.screen = screen
        client.vncConnectionMade()
        self.reactor.advance(seconds)
        return factory

    def test_a_wait_that_times_out_exits_timeout_naming_the_step(self, connect) -> None:
        factory = self.run_for(60, 60, ["capture", "login.png"])

        assert factory.exit_status == command.ExitStatus.TIMEOUT
        assert "capture login.png: no screen update within 60s" in self.stderr.getvalue()

    def test_a_pause_is_not_bounded(self, connect) -> None:
        factory = self.run_for(119, 60, ["pause", "120"])
        assert factory.exit_status is None

        self.reactor.advance(1)
        assert factory.exit_status == command.ExitStatus.SUCCESS

    def test_a_zero_timeout_bounds_nothing(self, connect) -> None:
        factory = self.run_for(100000, 0, ["capture", "login.png"])

        assert factory.exit_status is None

    def run_in_workdir(self, args, workdir=".", screen=None) -> command.JSONReport:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("ref.png", "other.png"):
            Image.new("RGB", (8, 4), "white").save(name)
        report = command.JSONReport()
        factory = self.run_for(60, 60, args, workdir, report, screen)
        self.assertEqual(factory.exit_status, command.ExitStatus.TIMEOUT)
        return report

    def test_a_timed_out_expect_saves_the_screen_under_the_workdir(self, connect) -> None:
        for expect in (["expect", "ref.png"], ["rexpect", "ref.png", "10", "20"]):
            with self.subTest(expect[0]):
                black = Image.new("RGB", (800, 600), "black")
                report = self.run_in_workdir([*expect, "expect", "other.png"], screen=black)
                self.assertEqual(
                    report.captures, [{"path": "ref-actual.png", "width": 8, "height": 4}]
                )
                with Image.open("ref-actual.png") as image:
                    self.assertEqual(image.size, (8, 4))
                self.assertFalse(os.path.exists("other-actual.png"))

    def test_a_timed_out_expect_writes_nothing_without_a_workdir(self, connect) -> None:
        black = Image.new("RGB", (800, 600), "black")
        report = self.run_in_workdir(["expect", "ref.png"], workdir=None, screen=black)
        self.assertEqual(report.captures, [])
        self.assertEqual(sorted(os.listdir()), ["other.png", "ref.png"])

    def test_an_expect_that_saw_no_screen_lists_no_capture(self, connect) -> None:
        self.assertEqual(self.run_in_workdir(["expect", "ref.png"]).captures, [])

    def test_an_image_that_cannot_be_saved_leaves_the_timeout_reported(self, connect) -> None:
        black = Image.new("RGB", (800, 600), "black")
        with (
            mock.patch.object(
                command.VNCDoToolClient, "saveImage", side_effect=OSError(28, "full")
            ),
            self.assertLogs(level="WARNING") as logs,
        ):
            report = self.run_in_workdir(["expect", "ref.png"], screen=black)
        self.assertEqual(report.error["kind"], "TIMEOUT")  # type: ignore[index]
        self.assertIn("cannot save ref-actual.png: [Errno 28] full", logs.output[0])


@mock.patch("vncdotool.command.factory_connect")
class TestScreenSharingInputWait(unittest.TestCase):
    SERVER_INIT = (
        pack("!HH", 800, 600)
        + b"\x20\x18\x00\x01\x00\xff\x00\xff\x00\xff\x00\x08\x10\x00\x00\x00"
        + pack("!I", 0)
    )

    def setUp(self) -> None:
        self.reactor = ClockReactor()
        for module in ("command", "client", "screensharing"):
            patcher = mock.patch(f"vncdotool.{module}.reactor", self.reactor)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.options = mock.Mock(
            verbose=False,
            output_dir=None,
            delay=None,
            warp=1.0,
            host="10.0.0.5",
            port=5900,
            address_family=socket.AF_INET,
            timeout=60,
            downscale=None,
            workdir=None,
            video=None,
            report=command.Report(),
        )

    def connect(self, args):
        factory = command.build_tool(self.options, args)
        client = factory.buildProtocol(None)
        client.transport = mock.Mock()
        client._packet = bytearray(b"RFB 003.889\n")
        client._handleInitial()
        client._handleServerInit(self.SERVER_INIT)
        client.transport.reset_mock()
        return factory, client

    def test_a_key_is_sent_before_the_run_closes(self, connect) -> None:
        factory, client = self.connect(["key", "a"])

        self.reactor.advance(screensharing.INPUT_WAIT_SECONDS - 0.01)
        assert client.transport.method_calls == []
        assert factory.exit_status is None

        self.reactor.advance(0.01)
        assert [name for name, *_ in client.transport.method_calls] == [
            "write",
            "write",
            "loseConnection",
        ]
        assert factory.exit_status == command.ExitStatus.SUCCESS

    def test_a_capture_after_a_held_key_is_requested_after_it(self, connect) -> None:
        factory, client = self.connect(["key", "a", "capture", "shot.png"])
        client.commitUpdate([(0, 0, 800, 600)])
        assert client.transport.method_calls == []

        self.reactor.advance(screensharing.INPUT_WAIT_SECONDS)

        written = [c.args[0] for c in client.transport.write.call_args_list]
        assert [w[0] for w in written] == [4, 4, 3]


class TestHandshakeTimeout(unittest.TestCase):
    def setUp(self) -> None:
        self.reactor = ClockReactor()
        self.enterContext(mock.patch("vncdotool.client.reactor", self.reactor))
        self.enterContext(mock.patch("vncdotool.screensharing.reactor", self.reactor))
        endpoint = self.enterContext(mock.patch("vncdotool.client.HostnameEndpoint"))
        self.attempt = endpoint.return_value.connect.return_value = Deferred()
        self.options = mock.Mock(
            verbose=False,
            workdir=None,
            video=None,
            delay=None,
            warp=1.0,
            host="10.0.0.5",
            port=5900,
            address_family=socket.AF_INET,
            timeout=60,
            downscale=None,
            report=command.Report(),
        )

    def test_a_server_that_never_finishes_the_handshake_exits_timeout(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            factory = command.build_tool(self.options, ["key", "a"])
            self.reactor.advance(60)

        assert factory.exit_status == command.ExitStatus.TIMEOUT
        assert "connect to 10.0.0.5:5900: no handshake within 60s" in stderr.getvalue()

    def connected(self, factory):
        client = factory.buildProtocol(None)
        client.transport = mock.Mock()
        self.attempt.callback(client)
        return client

    def test_connecting_in_time_disarms_the_handshake_bound(self) -> None:
        factory = command.build_tool(self.options, [])

        self.reactor.advance(59)
        self.connected(factory).vncConnectionMade()

        assert not [c for c in self.reactor.getDelayedCalls() if c.func != self.reactor.stop]

    def test_a_video_holds_the_commands_until_there_is_a_screen(self) -> None:
        self.options.video = "run.webm"
        factory = command.build_tool(self.options, ["key", "a"])
        client = self.connected(factory)
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            client.vncConnectionMade()
            self.reactor.advance(60)

        assert factory.exit_status == command.ExitStatus.TIMEOUT
        assert "video: no screen update within 60s" in stderr.getvalue()
        assert not [c for c in client.transport.write.call_args_list if c.args[0][0] == 4]

    def test_the_apple_input_wait_does_not_count_as_handshake_time(self) -> None:
        self.options.timeout = 2
        factory = command.build_tool(self.options, [])
        client = self.connected(factory)
        client._version_server = screensharing.VERSION

        client.vncConnectionMade()
        self.reactor.advance(2.5)
        assert factory.exit_status is None

        self.reactor.advance(0.5)
        assert factory.exit_status == command.ExitStatus.SUCCESS
