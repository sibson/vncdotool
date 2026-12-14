#!/usr/bin/env python
"""
Command line interface to interact with a VNC Server.
"""
# (c) 2010-2024 Marc Sibson
#
# MIT License

from __future__ import annotations

import argparse
import getpass
import ipaddress
import enum
import json
import logging
import logging.handlers
import os
import shlex
import socket
import sys
import tempfile
from collections.abc import Callable
from typing import NoReturn, cast
from types import TracebackType

from twisted.internet import protocol, reactor
from twisted.internet.address import IPv4Address, IPv6Address
from twisted.internet.error import CannotListenError, ConnectError, ConnectionClosed, DNSLookupError
from twisted.internet.interfaces import IConnector, IDelayedCall, IListeningPort
from twisted.python.failure import Failure
from twisted.python.log import PythonLoggingObserver

from . import decoders, pixelformat, websocket
from .capture import check_capture_target
from .cursor import CursorMode
from .client import (
    DIALECTS,
    JPEG_QUALITY_ENCODINGS,
    APPLE_INPUT_WAIT_SECONDS,
    SCROLL_BUTTONS,
    AuthenticationError,
    ProtocolError,
    ScaleDown,
    TClient,
    VNCDoToolClient,
    VNCDoToolFactory,
    VNCDoToolScaledClient,
    apply_dialect,
    apply_scale_down,
    factory_connect,
)
from .keys import TYPED_KEY_NAMES, Keyboard, UnknownKeyError
from .loggingproxy import VNCLoggingServerFactory
from .replay import DEFAULT_BIND, Capture
from .secret import SecretError, Secrets

log = logging.getLogger()

SUPPORTED_FORMATS = ("png", "jpg", "jpeg", "gif", "bmp")

# A JPEG frame is further from its target than any per-pixel bound can
# separate from a wrong screen; asking for a quality level asks for this too.
LOSSY_BLUR = 2


class ExitStatus(enum.IntEnum):
    """Exit codes returned by :program:`vncdo`, grouped by cause."""

    SUCCESS = 0
    ERROR = 1
    # bad input from whoever invoked us, credentials included
    USAGE = 2
    AUTHENTICATION_FAILED = 3

    CONNECTION_FAILED = 10
    CONNECTION_LOST = 11

    PROTOCOL_ERROR = 20

    COMMAND_FAILED = 30

    TIMEOUT = 40


# more specific causes first; the first match decides the exit status
EXIT_STATUS_FOR_ERROR: dict[type[BaseException], ExitStatus] = {
    AuthenticationError: ExitStatus.AUTHENTICATION_FAILED,
    ProtocolError: ExitStatus.PROTOCOL_ERROR,
    TimeoutError: ExitStatus.TIMEOUT,
    ConnectError: ExitStatus.CONNECTION_FAILED,
    DNSLookupError: ExitStatus.CONNECTION_FAILED,
    ConnectionClosed: ExitStatus.CONNECTION_LOST,
}


def log_exceptions(
    type_: type[BaseException], value: BaseException, tb: TracebackType | None
) -> None:
    log.critical("Unhandled exception:", exc_info=(type_, value, tb))


def log_connected(pcol: TClient) -> TClient:
    log.info("connected to %s", pcol.name)
    return pcol


TERMINAL = "CONIN$" if os.name == "nt" else "/dev/tty"


def has_terminal() -> bool:
    try:
        with open(TERMINAL, "rb"):
            return True
    except OSError:
        return False


class VNCDoCLIFactory(VNCDoToolFactory):
    exit_status: ExitStatus | None = None
    server: str | None = None

    def __init__(self) -> None:
        super().__init__()
        self.report: Report = Report()

    def requireCredentials(self, *, username: bool) -> None:
        ask_username = username and self.username is None
        if ask_username and not (sys.stdin and sys.stdin.isatty()):
            raise AuthenticationError(
                "the server wants a username and password, and stdin is not a terminal "
                "to ask on: pass -u/--username and -p/--password, or set "
                "VNCDOTOOL_USERNAME and VNCDOTOOL_PASSWORD"
            )
        if self.password is None and not has_terminal():
            raise AuthenticationError(
                "the server wants a password and there is no terminal to ask "
                "for one on: pass -p/--password or set VNCDOTOOL_PASSWORD"
            )
        if ask_username:
            self.username = input("username: ")
        if self.password is None:
            self.password = getpass.getpass("VNC password:")

    def clientConnectionLost(self, connector: IConnector, reason: Failure) -> None:
        # losing the connection is never itself a success: the command chain
        # reports the outcome, and closing the transport is its last step, so
        # a close arriving first means the commands never finished
        self.error(reason, ExitStatus.CONNECTION_LOST)

    def clientConnectionFailed(self, connector: IConnector | None, reason: Failure) -> None:
        message = None if self.server is None else connect_failure_message(self.server, reason.value)
        self.error(reason, ExitStatus.CONNECTION_FAILED, message)

    def error(
        self, reason: Failure, default: ExitStatus = ExitStatus.COMMAND_FAILED, message: str | None = None
    ) -> None:
        if self.exit_status is not None:
            return
        status = self.status_for(reason, default)
        self.report.failed(status, message or reason.getErrorMessage())
        log.debug(reason.getTraceback())
        self.done(status)

    @staticmethod
    def status_for(reason: Failure, default: ExitStatus) -> ExitStatus:
        for error_type, status in EXIT_STATUS_FOR_ERROR.items():
            if reason.check(error_type):
                return status
        return default

    def done(self, exit_code: ExitStatus) -> None:
        # first outcome wins; the expected close follows a completed run
        if self.exit_status is not None:
            return
        self.exit_status = exit_code
        reactor.callLater(0.1, reactor.stop)


class Report:
    def connected(self, client: VNCDoToolClient) -> VNCDoToolClient:
        return client

    def running(self, client: VNCDoToolClient, label: list[str]) -> VNCDoToolClient:
        return client

    def captured(self, client: VNCDoToolClient, path: str) -> VNCDoToolClient:
        return client

    def pointer(self, client: VNCDoToolClient) -> VNCDoToolClient:
        print(*client.pointer, flush=True)
        return client

    def failed(self, status: ExitStatus, message: str) -> None:
        print(message, file=sys.stderr)

    def emit(self, status: ExitStatus) -> None:
        pass


class JSONReport(Report):
    def __init__(self) -> None:
        self.client: VNCDoToolClient | None = None
        self.command: str | None = None
        self.captures: list[dict[str, object]] = []
        self.error: dict[str, object] | None = None

    def connected(self, client: VNCDoToolClient) -> VNCDoToolClient:
        self.client = client
        return client

    def running(self, client: VNCDoToolClient, label: list[str]) -> VNCDoToolClient:
        self.command = label[0]
        return client

    def captured(self, client: VNCDoToolClient, path: str) -> VNCDoToolClient:
        assert client.captured_size is not None
        width, height = client.captured_size
        self.captures.append({"path": path, "width": width, "height": height})
        return client

    def pointer(self, client: VNCDoToolClient) -> VNCDoToolClient:
        return client

    def failed(self, status: ExitStatus, message: str) -> None:
        super().failed(status, message)
        if self.error is None:
            self.error = {"kind": status.name, "message": message, "command": self.command}

    def render(self, status: ExitStatus) -> str:
        client = self.client
        desktop = pointer = None
        if client is not None:
            desktop = {
                "name": client.name.decode("utf-8", "replace"),
                "width": client.width,
                "height": client.height,
                "scale_factor": client.scale_factor if isinstance(client, VNCDoToolScaledClient) else 1,
            }
            x, y = client.pointer
            pointer = {"x": x, "y": y}
        return json.dumps({
            "exit_status": int(status),
            "desktop": desktop,
            "pointer": pointer,
            "captures": self.captures,
            "error": self.error,
        })

    def emit(self, status: ExitStatus) -> None:
        print(self.render(status), flush=True)


def usage_exit(report: Report, message: str) -> NoReturn:
    report.failed(ExitStatus.USAGE, message)
    report.emit(ExitStatus.USAGE)
    sys.exit(ExitStatus.USAGE)


class ExitingProcess(protocol.ProcessProtocol):
    def processExited(self, reason: Failure) -> None:
        reactor.callLater(0.1, reactor.stop)

    def errReceived(self, data: bytes) -> None:
        sys.stderr.buffer.write(data)
        sys.stderr.buffer.flush()


class VNCDoToolArgumentParser(argparse.ArgumentParser):
    report: Report = Report()

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        usage_exit(self.report, f"{self.prog}: error: {message}")

    def format_help(self) -> str:
        result = super().format_help()
        result += (
            "\n"
            "Common Commands (CMD):\n"
            "  key KEY [N]\t\tpress KEY N times, alphanumeric or keysym: ctrl-c, del\n"
            "  type TEXT\t\tsend alphanumeric string of TEXT\n"
            "  typefile FILENAME\t\ttype out the contents of FILENAME\n"
            "  typesecret NAME\t\ttype the secret --secret declared as NAME\n"
            "  move X Y\t\tmove the mouse cursor to position X,Y\n"
            "  click BUTTON [X Y]\tsend a mouse BUTTON click, at X,Y if given\n"
            "  scroll DIR [N] [X Y]\tturn the wheel N notches up, down, left or right\n"
            "  capture FILE\t\tsave current screen as FILE\n"
            "  expect FILE [FUZZ]\twait until screen matches FILE\n"
            "  stable SECONDS [FUZZ]\twait until screen stops changing\n"
            "  pause SECONDS\t\twait SECONDS before sending next command\n"
            "\n"
            "Other Commands (CMD):\n"
            "  keyup KEY\t\tsend KEY released\n"
            "  keydown KEY\t\tsend KEY pressed\n"
            "  dclick BUTTON [X Y]\tdouble-click BUTTON, at X,Y if given\n"
            "  mousedown BUTTON [X Y]\tsend BUTTON down\n"
            "  mousemove X Y\t\talias for move\n"
            "  mouseup BUTTON [X Y]\tsend BUTTON up\n"
            "  pointer\t\tprint where this client last put or saw the pointer, as X Y\n"
            "  drag X Y\t\tmove the mouse to X,Y in steps, so a held button drags\n"
            "  resize W H\t\task the server for a W x H desktop\n"
            "  scale-down auto|WxH|N\tfrom here on, work as --scale-down does\n"
            "  rcapture FILE X Y W H\tcapture a region of the screen\n"
            "  rexpect FILE X Y [FUZZ]\texpect that matches a region of the screen\n"
            "  rstable SECONDS X Y W H [FUZZ]\tstable for a region of the screen\n"
            "\n"
            "If a filename is given commands will be read from it, or stdin `-`\n"
            "\n"
            "Each invocation is a new connection that forgets where the pointer was:\n"
            "put move and click in the same invocation (move 100 100 click 1).\n"
            "\n"
            "Exit Status:\n"
            "  0\tall actions completed\n"
            "  1\tunexpected error\n"
            "  2\tbad command line or unknown action\n"
            "  3\tauthentication failed, or no terminal to ask for credentials on\n"
            "  10\tcould not connect: refused, unreachable, or name lookup failed\n"
            "  11\tconnection closed before the actions finished\n"
            "  20\tserver spoke something vncdo could not understand\n"
            "  30\tan action failed, such as a capture to an unwritable path\n"
            "  40\ta wait on the server took longer than --timeout\n"
        )
        return result


class CommandParseError(RuntimeError):
    pass


def _trailing_fuzz(args: list[str], cmd: str = "expect") -> int | None:
    if not args:
        return None
    try:
        # Parsed as a float so that a script written against the old metric,
        # which took one, says what is wrong with it rather than having its
        # number read as the next command.
        fuzz = float(args[0])
    except ValueError:
        return None
    written = args.pop(0)
    if fuzz != int(fuzz) or not 0 <= fuzz <= 255:
        raise CommandParseError(
            f"{cmd} takes a whole-number fuzz from 0 (exact) to 255, not {written}"
        )
    return int(fuzz)


def _leading_ints(args: list[str], most: int) -> list[int]:
    found: list[int] = []
    while args and len(found) < most:
        try:
            found.append(int(args[0]))
        except ValueError:
            break
        args.pop(0)
    return found


def _trailing_position(args: list[str], cmd: str) -> tuple[int, int] | None:
    position = _leading_ints(args, 2)
    if len(position) == 1:
        raise CommandParseError(f"{cmd} takes a position as X Y, not just {position[0]}")
    return (position[0], position[1]) if position else None


def _parse_scroll(args: list[str]) -> tuple[str, int, tuple[int, int] | None]:
    direction = args.pop(0)
    if direction not in SCROLL_BUTTONS:
        raise CommandParseError(
            f'scroll takes a direction of {", ".join(SCROLL_BUTTONS)}, not "{direction}"'
        )
    numbers = _leading_ints(args, 3)
    amount = numbers.pop(0) if len(numbers) in (1, 3) else 1
    if amount < 1:
        raise CommandParseError(f"scroll takes a count of 1 or more, not {amount}")
    position = (numbers[0], numbers[1]) if numbers else None
    return direction, amount, position


BUTTON_ACTIONS: dict[str, tuple[Callable[..., object], ...]] = {
    "click": (VNCDoToolClient.mousePress,),
    "dclick": (VNCDoToolClient.mousePress, VNCDoToolClient.mousePress),
    "mdown": (VNCDoToolClient.mouseDown,),
    "mousedown": (VNCDoToolClient.mouseDown,),
    "mup": (VNCDoToolClient.mouseUp,),
    "mouseup": (VNCDoToolClient.mouseUp,),
}


KEY_ACTIONS: dict[str, Callable[..., object]] = {
    "key": VNCDoToolClient.keyPress,
    "kdown": VNCDoToolClient.keyDown,
    "keydown": VNCDoToolClient.keyDown,
    "kup": VNCDoToolClient.keyUp,
    "keyup": VNCDoToolClient.keyUp,
}


def _type_text(factory: VNCDoCLIFactory, text: str, delay: float | None) -> None:
    for char in text:
        if char == "\r":
            continue
        key = TYPED_KEY_NAMES.get(char, char)
        factory.deferred.addCallback(VNCDoToolClient.keyPress, key)
        if delay:
            factory.deferred.addCallback(VNCDoToolClient.pause, delay)


def _arm_timeout(
    factory: VNCDoCLIFactory, timeout: float, step: str
) -> IDelayedCall:
    failure = Failure(TimeoutError(f"{step} within {timeout:g}s"))
    return reactor.callLater(timeout, factory.error, failure)


def _disarm_timeouts(result: object, timers: list[IDelayedCall]) -> object:
    for timer in timers:
        if timer is not None and timer.active():
            timer.cancel()
    timers.clear()
    return result


def build_command_list(
    factory: VNCDoCLIFactory,
    args: list[str],
    delay: float | None = None,
    warp: float = 1.0,
    timeout: float | None = None,
    report: Report = Report(),
    secrets: Secrets | None = None,
) -> None:
    client = factory.protocol
    secrets = secrets or Secrets()
    bound = timeout or None

    if delay:
        delay = float(delay) / 1000.0

    typed_text: str | None = None
    while args:
        unparsed = list(args)
        label: list[str] = []
        factory.deferred.addCallback(report.running, label)
        cmd = args.pop(0)
        if cmd in KEY_ACTIONS:
            key = args.pop(0)
            try:
                Keyboard().decode(key)
            except UnknownKeyError as exc:
                raise CommandParseError(str(exc)) from exc
            count = (_leading_ints(args, 1) or [1]) if cmd == "key" else [1]
            if count[0] < 1:
                raise CommandParseError(f"key takes a count of 1 or more, not {count[0]}")
            for press in range(count[0]):
                if press and delay:
                    factory.deferred.addCallback(client.pause, delay)
                factory.deferred.addCallback(KEY_ACTIONS[cmd], key)
        elif cmd in ("move", "mousemove"):
            x, y = int(args.pop(0)), int(args.pop(0))
            factory.deferred.addCallback(client.mouseMove, x, y)
        elif cmd in BUTTON_ACTIONS:
            button = int(args.pop(0))
            position = _trailing_position(args, cmd)
            if position is not None:
                factory.deferred.addCallback(client.mouseMove, position[0], position[1])
            for action in BUTTON_ACTIONS[cmd]:
                factory.deferred.addCallback(action, button, timeout=bound)
        elif cmd == "scroll":
            direction, amount, position = _parse_scroll(args)
            if position is not None:
                factory.deferred.addCallback(client.mouseMove, position[0], position[1])
            factory.deferred.addCallback(client.mouseScroll, direction, amount, timeout=bound)
        elif cmd == "scale-down":
            scale_down = _parse_scale_down_command(args.pop(0) if args else "", client)
            if not issubclass(client, VNCDoToolScaledClient):
                apply_scale_down(factory, None)
                client = factory.protocol
            factory.deferred.addCallback(VNCDoToolScaledClient.setScaleDown, scale_down)
        elif cmd == "pointer":
            factory.deferred.addCallback(report.pointer)
        elif cmd == "type":
            _type_text(factory, args.pop(0), delay)
        elif cmd == "typesecret":
            try:
                secret = secrets.value(args.pop(0))
            except SecretError as exc:
                raise CommandParseError(f"typesecret: {exc}") from None
            factory.deferred.addCallback(VNCDoToolClient.typeSecret, secret, delay or 0.0)
        elif cmd == "typefile":
            filename = args.pop(0)
            with open(filename) if filename != "-" else sys.stdin as f:
                _type_text(factory, f.read(), delay)
        elif cmd == "pastefile":
            filename = args.pop(0)
            with open(filename) if filename != "-" else sys.stdin as f:
                content = f.read().replace("\r\n", "\n")
                factory.deferred.addCallback(client.paste, content)
        elif cmd == "capture":
            filename = args.pop(0)
            imgformat = os.path.splitext(filename)[1][1:]
            if imgformat not in SUPPORTED_FORMATS:
                raise CommandParseError(
                    f'unsupported image format "{imgformat}", choose one of {SUPPORTED_FORMATS}'
                )
            factory.deferred.addCallback(
                client.captureScreen, filename, timeout=bound
            )
            factory.deferred.addCallback(report.captured, filename)
        elif cmd == "expect":
            filename = args.pop(0)
            factory.deferred.addCallback(
                client.expectScreen, filename, _trailing_fuzz(args), timeout=bound
            )
        elif cmd == "rcapture":
            filename = args.pop(0)
            x = int(args.pop(0))
            y = int(args.pop(0))
            w = int(args.pop(0))
            h = int(args.pop(0))
            imgformat = os.path.splitext(filename)[1][1:]
            if imgformat not in SUPPORTED_FORMATS:
                raise CommandParseError(
                    f'unsupported image format "{imgformat}", choose one of {SUPPORTED_FORMATS}'
                )
            factory.deferred.addCallback(client.captureRegion, filename, x, y, w, h, timeout=bound)
            factory.deferred.addCallback(report.captured, filename)
        elif cmd == "rexpect":
            filename = args.pop(0)
            x = int(args.pop(0))
            y = int(args.pop(0))
            factory.deferred.addCallback(
                client.expectRegion, filename, x, y, _trailing_fuzz(args), timeout=bound
            )
        elif cmd == "stable":
            seconds = float(args.pop(0))
            factory.deferred.addCallback(
                client.stableScreen, seconds, _trailing_fuzz(args, cmd), timeout=bound
            )
        elif cmd == "rstable":
            seconds = float(args.pop(0))
            x = int(args.pop(0))
            y = int(args.pop(0))
            w = int(args.pop(0))
            h = int(args.pop(0))
            factory.deferred.addCallback(
                client.stableRegion, seconds, x, y, w, h, _trailing_fuzz(args, cmd), timeout=bound
            )
        elif cmd in ("pause", "sleep"):
            duration = float(args.pop(0)) / warp
            factory.deferred.addCallback(client.pause, duration)
        elif cmd == "resize":
            width, height = int(args.pop(0)), int(args.pop(0))
            factory.deferred.addCallback(client.resizeScreen, width, height, timeout=bound)
        elif cmd == "drag":
            x, y = int(args.pop(0)), int(args.pop(0))
            factory.deferred.addCallback(client.mouseDrag, x, y, timeout=bound)
        elif os.path.isfile(cmd):
            with open(cmd) as script:
                lex = shlex.shlex(script, posix=True)
                lex.whitespace_split = True
                args = list(lex) + args
            unparsed = [cmd] + args
        elif cmd.startswith("-"):
            raise CommandParseError(f'unknown cmd "{cmd}": options go before the commands')
        elif typed_text is not None:
            quoted = f"{typed_text} {cmd}".replace("\\", "\\\\").replace('"', '\\"')
            raise CommandParseError(
                f'unknown cmd "{cmd}". Did you mean type "{quoted}"'
            )
        else:
            raise CommandParseError('unknown cmd "%s"' % cmd)
        typed_text = unparsed[1] if cmd == "type" else None
        typed = unparsed[: len(unparsed) - len(args)]
        if cmd == "type":
            typed = [cmd, f"<{len(typed[1])} characters>"]
        label.append(shlex.join(typed))

        if delay and args:
            factory.deferred.addCallback(client.pause, delay)


def resolve_cursor_mode(
    parser: argparse.ArgumentParser, options: argparse.Namespace
) -> CursorMode:
    """--cursor, or whichever of the two flags it replaced was given.

    Both spellings stay accepted: they are in scripts, and turning a working
    script into a usage error is a worse trade than carrying two aliases.

    `--cursor` defaults to `None`, not `CursorMode.OMIT`, precisely so this
    can tell "not given" from "given as `none`" -- otherwise
    `--cursor none --localcursor` would read as no `--cursor` at all and
    silently return `LOCAL` instead of erroring like every other
    contradicting pair does.
    """
    asked = [
        (flag, mode)
        for flag, mode in (
            ("--localcursor", CursorMode.LOCAL),
            ("--nocursor", CursorMode.OMIT),
        )
        if getattr(options, flag.lstrip("-"))
    ]
    if len(asked) > 1:
        parser.error("--localcursor and --nocursor contradict each other")
    if not asked:
        return options.cursor if options.cursor is not None else CursorMode.OMIT

    flag, mode = asked[0]
    if options.cursor is not None and options.cursor is not mode:
        parser.error(f"--cursor {options.cursor} contradicts {flag}")
    return mode


def build_tool(options: argparse.Namespace, args: list[str]) -> VNCDoCLIFactory:
    factory = VNCDoCLIFactory()
    factory.tls_ca_certs = options.tls_ca_cert
    factory.tls_allow_unverified = options.tls_insecure_skip_verify

    if options.timeout:
        where = format_address(options.host, options.port, options.address_family)
        handshake = [_arm_timeout(factory, options.timeout, f"connect to {where}: no handshake")]
        factory.deferred.addBoth(_disarm_timeouts, handshake)

    if options.verbose:
        factory.deferred.addCallbacks(log_connected)

    if options.workdir:
        try:
            os.chdir(options.workdir)
        except OSError as exc:
            usage_exit(options.report, f"--workdir {options.workdir}: {exc.strerror}")
    if options.scale_down is not None:
        apply_scale_down(factory, options.scale_down)
    factory.report = options.report
    factory.server = options.server
    factory.deferred.addCallback(factory.report.connected)

    if args == ["-"]:
        lex = shlex.shlex(posix=True)
        lex.whitespace_split = True
        args = list(lex)

    try:
        build_command_list(
            factory,
            args,
            options.delay,
            options.warp,
            options.timeout,
            factory.report,
            getattr(options, "secrets", None),
        )
    except CommandParseError as exc:
        usage_exit(factory.report, str(exc))
    except (IndexError, ValueError) as exc:
        usage_exit(factory.report, f"invalid command arguments: {exc}")

    factory_connect(factory, options.host, options.port, options.address_family)

    factory.deferred.addCallback(lambda client: client.transport.loseConnection())
    factory.deferred.addCallback(lambda _: factory.done(ExitStatus.SUCCESS))
    factory.deferred.addErrback(factory.error)

    return factory


def listen(
    options: argparse.Namespace, parser: argparse.ArgumentParser, factory: protocol.ServerFactory
) -> IListeningPort:
    try:
        return reactor.listenTCP(options.listen, factory, interface=options.bind)
    except CannotListenError as exc:
        where = format_address(options.bind, options.listen, sep="::")
        parser.error(f"cannot listen on {where}: {exc.socketError.strerror}")


def build_proxy(options: argparse.Namespace, parser: argparse.ArgumentParser) -> VNCLoggingServerFactory:
    factory = VNCLoggingServerFactory(options.host, int(options.port))
    factory.password_required = options.password_required
    factory.server_address = options.server
    factory.address_family = options.address_family
    address = listen(options, parser, cast(protocol.ServerFactory, factory)).getHost()
    assert isinstance(address, (IPv4Address, IPv6Address))
    factory.listen_port = address.port

    return factory


def add_standard_options(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "-p",
        "--password",
        default=os.environ.get("VNCDOTOOL_PASSWORD"),
        help="use password to access server",
    )
    parser.add_argument(
        "-u",
        "--username",
        default=os.environ.get("VNCDOTOOL_USERNAME"),
        help="use username to access server",
    )
    parser.add_argument(
        "-s",
        "--server",
        default=os.environ.get("VNCDOTOOL_SERVER", "127.0.0.1"),
        help="connect to VNC server at ADDRESS[:DISPLAY|::PORT], a Unix socket "
        "path, or a ws://HOST:PORT/PATH or wss:// URL [%(default)s]",
    )
    parser.add_argument(
        "--logfile",
        metavar="FILE",
        help="output logging information to FILE",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="increase verbosity, use multiple times",
    )
    # REMAINDER stops option parsing at the first positional, which is what
    # optparse's disable_interspersed_args did.
    parser.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    return parser


def trailing_args(options: argparse.Namespace) -> list[str]:
    """The command list, without the `--` that may have introduced it.

    argparse hands REMAINDER the `--` that ended option parsing; optparse
    dropped it, and a command list starting with `--` is not a command.
    """
    args = options.args
    return args[1:] if args and args[0] == "--" else args


def setup_logging(options: argparse.Namespace) -> None:
    # route Twisted log messages via stdlib logging
    if options.logfile:
        handler = logging.handlers.RotatingFileHandler(
            options.logfile, maxBytes=5 << 20, backupCount=5
        )
        logging.getLogger().addHandler(handler)
        sys.excepthook = log_exceptions

    logging.basicConfig(format="%(levelname)s: %(message)s")
    if options.verbose > 1:
        logging.getLogger().setLevel(logging.DEBUG)
    elif options.verbose:
        logging.getLogger().setLevel(logging.INFO)

    PythonLoggingObserver().start()


AUTO_SCALE_BOX = (1920, 1080)


def parse_scale_down(text: str) -> ScaleDown:
    text = text.lower()
    if text == "auto":
        return AUTO_SCALE_BOX
    if text.isdigit() and int(text) >= 1:
        return int(text)
    width, x, height = text.partition("x")
    if x and width.isdigit() and height.isdigit() and int(width) >= 1 and int(height) >= 1:
        return int(width), int(height)
    raise argparse.ArgumentTypeError(
        f"takes auto, a box WIDTHxHEIGHT such as 1280x800, or a whole scale factor N such as 2, not {text!r}"
    )


def add_secret_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--secret",
        action="append",
        default=[],
        metavar="NAME=SOURCE",
        help="declare a secret to type by NAME, read from env:VAR (VNCDOTOOL_SECRET_VAR), file:PATH, "
        "keychain:SERVICE/ACCOUNT or cmd:COMMAND; VNCDOTOOL_SECRET_NAME declares one by its value",
    )


def declared_secrets(parser: argparse.ArgumentParser, declarations: list[str]) -> Secrets:
    try:
        return Secrets.declared(declarations)
    except SecretError as exc:
        parser.error(str(exc))


def _parse_scale_down_command(text: str, client: type[VNCDoToolClient]) -> ScaleDown:
    try:
        scale_down = parse_scale_down(text)
    except argparse.ArgumentTypeError as exc:
        raise CommandParseError(f"scale-down {exc}") from exc
    if issubclass(client, VNCDoToolScaledClient) and client.scale_down not in (None, scale_down):
        raise CommandParseError(f"the script says scale-down {text}, but --scale-down or VNCDOTOOL_SCALE_DOWN says otherwise")
    return scale_down


DISPLAY_BASE_PORT = 5900
PORT_LIKE_DISPLAY = 100


def format_address(
    host: str, port: int, family: websocket.AddressFamily | None = None, sep: str = ":"
) -> str:
    """Render a parsed address for a log line, with any URL credentials removed."""
    if websocket.is_websocket_url(host):
        return websocket.redact(host)
    if family is not None and family == getattr(socket, "AF_UNIX", None):
        return host
    if ":" in host:
        host = f"[{host}]"
    return f"{host}{sep}{port}"


def connect_failure_message(server: str, error: BaseException) -> str:
    if isinstance(error, DNSLookupError):
        cause = "DNS lookup failed."
    elif isinstance(error, ConnectError) and type(error) is not ConnectError:
        cause = f"{error.MESSAGE}."
    elif isinstance(error, ConnectError):
        cause = str(error)
    else:
        return str(error)

    family, host, port = parse_server(server)
    message = f"cannot connect to {format_address(host, port, family)}: {cause}"
    display = str(port - DISPLAY_BASE_PORT)
    if (
        family is not websocket.WEBSOCKET
        and port - DISPLAY_BASE_PORT >= PORT_LIKE_DISPLAY
        and server.endswith(f":{display}")
        and not server.endswith(f"::{display}")
    ):
        message += f" Did you mean port {display}? If so use {server[:-len(display)]}:{display}."
    return message


def parse_server(server: str) -> tuple[websocket.AddressFamily, str, int]:
    if websocket.is_websocket_url(server):
        try:
            url, port = websocket.parse_url(server)
        except ValueError as exc:
            redacted = websocket.redact(server)
            reason = str(exc)
            if reason and reason != server:
                raise ValueError(f"{redacted} is not a server address: {reason}") from None
            raise ValueError(f"{redacted} is not a server address") from None
        return websocket.WEBSOCKET, url, port

    if server.startswith("["):
        host, sep, rest = server[1:].partition("]")
        if not sep:
            raise ValueError(f"{server} is not a server address")
        try:
            ipaddress.IPv6Address(host)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"{server} is not a server address: {exc}") from None
        if rest and not rest.startswith(":"):
            raise ValueError(f"{server} is not a server address")
        split = rest.split(":")
        address_family = socket.AF_INET6
    else:
        split = server.split(":")
        if not split[0]:
            host = "127.0.0.1"
        else:
            host = split[0]

        if hasattr(socket, "AF_UNIX") and os.path.exists(host):
            address_family = socket.AF_UNIX
        else:
            try:
                ipaddress.IPv4Address(host)
            except ipaddress.AddressValueError:
                address_family = socket.AF_UNSPEC
            else:
                address_family = socket.AF_INET

    if len(split) == 3:  # ::port
        if split[1]:
            raise ValueError(f"{server} is not a server address")
        try:
            port = int(split[2])
        except ValueError:
            raise ValueError(f"{server} is not a server address: port is not a number") from None
    elif len(split) == 2:  # :display
        try:
            port = int(split[1]) + DISPLAY_BASE_PORT
        except ValueError:
            raise ValueError(f"{server} is not a server address: display is not a number") from None
    elif len(split) == 1:  # default
        port = DISPLAY_BASE_PORT
    else:
        raise ValueError(f"{server} is not a server address")

    return address_family, host, port


def vnclog() -> None:
    from vncdotool import __version__

    usage = "%(prog)s [options] [OUTPUT]"
    description = "Capture user interactions with a VNC Server"

    parser = argparse.ArgumentParser(usage=usage, description=description)
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    add_standard_options(parser)
    parser.add_argument(
        "--listen",
        metavar="PORT",
        default=5902,
        type=int,
        help="listen for client connections on PORT [%(default)s]",
    )
    parser.add_argument(
        "--bind",
        metavar="ADDR",
        default=DEFAULT_BIND,
        help="listen for client connections on ADDR [%(default)s]; 0.0.0.0 or :: lets "
        "other hosts reach the server through vnclog",
    )
    parser.add_argument(
        "--file-per-client",
        action="store_true",
        default=False,
        help="record each client connection to its own .vdo in OUTPUT, which must "
        "be a directory (was --forever, which never controlled how long vnclog ran)",
    )
    parser.add_argument(
        "--viewer",
        metavar="CMD",
        help="launch a viewer: CMD, split as a shell would, with vnclog's HOST::PORT appended",
    )
    # ideally we wouldn't need this, VNCLoggingClient should sniff and set this properly
    parser.add_argument(
        "--password-required",
        action="store_true",
        default=False,
        help="a VNC password is required to connect to the server",
    )
    parser.add_argument(
        "--one-shot",
        action="store_true",
        default=False,
        help="serve a single session, then exit; implied by --capture-raw",
    )
    parser.add_argument(
        "--capture-raw",
        metavar="FILE.zip",
        help="write a raw wire capture (auth stripped, replaced by a none-auth "
        "handshake) to FILE.zip, ready to attach to an issue -- see docs/capture.md. "
        "FILE.zip must not exist; OUTPUT is implied (session.vdo inside the archive) "
        "and should be omitted.",
    )
    parser.add_argument(
        "--capture-raw-unsafe",
        action="store_true",
        default=False,
        help="record the handshake verbatim instead of stripping it, credential exchange "
        "and all. Needed for auth types vncdotool cannot follow, and for a bug in the "
        "negotiation itself. Use a disposable password and rotate it afterwards.",
    )
    options = parser.parse_args()
    args = trailing_args(options)

    setup_logging(options)

    try:
        options.address_family, options.host, options.port = parse_server(options.server)
    except ValueError as exc:
        parser.error(str(exc))

    output = ""
    # The error names only --one-shot; --capture-raw implies it.
    if (options.one_shot or options.capture_raw) and options.file_per_client:
        parser.error("--file-per-client records several clients, so it cannot be combined with --one-shot")
    if options.capture_raw:
        if args:
            parser.error("OUTPUT is implied by --capture-raw (session.vdo in the archive); do not also pass OUTPUT")
        try:
            check_capture_target(options.capture_raw)
        except ValueError as exc:
            parser.error(str(exc))
    elif options.capture_raw_unsafe:
        parser.error("--capture-raw-unsafe is only meaningful with --capture-raw")
    elif len(args) != 1:
        parser.error("incorrect number of arguments")
    else:
        output = args[0]

    viewer: list[str] = []
    if options.viewer:
        try:
            viewer = shlex.split(options.viewer)
        except ValueError as exc:
            parser.error(f"--viewer: {exc}")

    factory = build_proxy(options, parser)
    # stderr, because stdout may carry the recorded session (OUTPUT of `-`)
    print(
        f"accepting connections on {format_address(options.bind, factory.listen_port, sep='::')}",
        file=sys.stderr,
        flush=True,
    )

    factory.one_shot = options.one_shot or bool(options.capture_raw)

    if options.capture_raw:
        factory.capture_path = options.capture_raw
        factory.capture_preserve_auth = options.capture_raw_unsafe
    elif options.file_per_client and os.path.isdir(output):
        factory.output = output
    elif options.file_per_client:
        parser.error("--file-per-client requires OUTPUT to be a directory")
    elif output == "-":
        factory.output = sys.stdout
    else:
        factory.output = open(output, "w")

    factory.password = options.password

    if viewer:
        host = "localhost" if options.bind in ("", "0.0.0.0", "::") else options.bind
        try:
            reactor.spawnProcess(
                ExitingProcess(),
                viewer[0],
                viewer + [format_address(host, factory.listen_port, sep="::")],
                env=os.environ,
            )
        except OSError as exc:
            parser.error(f"--viewer: cannot start {viewer[0]}: {exc.strerror}")
    reactor.run()
    if factory.capture_failed:
        # Aborted or unwritable capture: the contributor has no archive, so
        # exiting 0 would tell a script the capture succeeded.
        sys.exit(ExitStatus.COMMAND_FAILED)
    sys.exit(ExitStatus.SUCCESS)


def vncdo(argv: list[str] | None = None) -> None:
    from vncdotool import __version__

    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["mcp"]:
        from . import mcp

        mcp.main(argv[1:])
        return

    usage = "%(prog)s [options] CMD CMDARGS|-|filename"
    description = "Command line control of a VNC server"

    parser = VNCDoToolArgumentParser(usage=usage, description=description)
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    add_standard_options(parser)

    parser.add_argument(
        "--delay",
        metavar="MILLISECONDS",
        default=os.environ.get("VNCDOTOOL_DELAY", 10),
        type=int,
        help="delay MILLISECONDS between actions [%(default)sms]",
    )
    parser.add_argument(
        "--dialect",
        choices=sorted(DIALECTS),
        default="standard",
        help="speak the RFB variant used by this server [%(default)s]",
    )
    parser.add_argument(
        "--force-caps",
        action="store_true",
        help="for non-compliant servers, send shift-LETTER, ensures capitalization works",
    )
    parser.add_argument(
        "--cursor",
        type=CursorMode,
        choices=list(CursorMode),
        # None, not CursorMode.OMIT: resolve_cursor_mode() needs to tell
        # "not given" from "given as none" so --cursor none contradicting an
        # alias is caught the same way --cursor local contradicting one is.
        default=None,
        help="what a capture does about the mouse pointer: omit it (none, the "
        "default), let the server paint it (server), or draw the shape the "
        "server sends (local)",
    )
    parser.add_argument(
        "--localcursor",
        action="store_true",
        help=argparse.SUPPRESS,  # superseded by --cursor local
    )
    parser.add_argument(
        "--nocursor",
        action="store_true",
        help=argparse.SUPPRESS,  # superseded by --cursor none
    )
    parser.add_argument(
        "--disable-desktop-resizing",
        action="store_true",
        help="disable desktop resizing, this was default behaviour < 0.11",
    )
    parser.add_argument(
        "-t",
        "--timeout",
        type=float,
        metavar="SECONDS",
        default=os.environ.get("VNCDOTOOL_TIMEOUT", 60),
        help="give up on connecting, or on any expect, stable, capture or resize, "
        "that waits longer than SECONDS; 0 waits forever [%(default)ss]",
    )
    parser.add_argument(
        "--quirk-apple-input-wait",
        type=float,
        metavar="SECONDS",
        default=APPLE_INPUT_WAIT_SECONDS,
        help="against macOS Screen Sharing, wait SECONDS after connecting before "
        "running any command, since it drops input while it starts sending the "
        "screen; 0 runs at once [%(default)ss]",
    )
    parser.add_argument(
        "-w",
        "--warp",
        type=float,
        metavar="FACTOR",
        default=1.0,
        help="pause time is accelerated by FACTOR [x%(default)s]",
    )
    parser.add_argument(
        "--encodings",
        metavar="LIST",
        help="comma-separated encodings to offer the server, in preference "
        "order (%s) [%s]"
        % (
            ", ".join(decoders.ENCODING_NAMES),
            ",".join(decoders.DEFAULT_ENCODING_NAMES),
        ),
    )
    parser.add_argument(
        "--pixel-format",
        metavar="FORMAT",
        choices=sorted(pixelformat.PIXEL_FORMATS),
        help="ask the server for FORMAT (%s) instead of accepting the one it "
        "announces" % ", ".join(sorted(pixelformat.PIXEL_FORMATS)),
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        metavar="LEVEL",
        help="offer the JPEG Quality Level pseudo-encoding for LEVEL, 0 (low) "
        "to 9 (high). Lossy [none]",
    )
    parser.add_argument(
        "--fuzz",
        type=int,
        metavar="N",
        help="how far any one pixel may sit from the target image for expect "
        "or stable to call it a match, 0 (exact) to 255 [what the pixel "
        "format cannot express]",
    )
    parser.add_argument(
        "--blur",
        type=int,
        metavar="RADIUS",
        help="blur both screens by RADIUS before expect or stable compares "
        "them, which is what carries a match through a lossy encoding "
        "[%d with --jpeg-quality, 0 without]" % LOSSY_BLUR,
    )
    parser.add_argument(
        "--tls-ca-cert",
        metavar="FILE",
        help="verify a VeNCrypt X509 server certificate against the PEM trust "
        "roots in FILE instead of the system trust store",
    )
    parser.add_argument(
        "--tls-insecure-skip-verify",
        action="store_true",
        default=False,
        help="INSECURE: accept a VeNCrypt server whose identity cannot be "
        "established -- an unverifiable certificate, or an anonymous TLS "
        "subtype that carries none. Traffic is encrypted but a "
        "man-in-the-middle cannot be detected",
    )
    parser.add_argument(
        "-i",
        "--incremental-refreshes",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--scale-down",
        type=parse_scale_down,
        default=os.environ.get("VNCDOTOOL_SCALE_DOWN"),
        metavar="auto|WxH|N",
        help="work in a shrunk copy of the screen: captures are reduced by a whole "
        "scale factor N, the smallest that fits W x H (auto is 1920x1080) or the one given, "
        "and every coordinate, the pointer, and expect are in that image's pixels; "
        "captures are stamped with N, and expect compares at its reference's N [VNCDOTOOL_SCALE_DOWN, else off]",
    )
    parser.add_argument(
        "-C",
        "--workdir",
        metavar="DIR",
        help="run from DIR, which must exist: relative script, capture and expect "
        "paths are read and written there [current directory]",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="when the run ends, print one JSON object on stdout: exit_status, "
        "desktop, pointer, captures and error",
    )
    add_secret_option(parser)

    options = parser.parse_args(args=argv)
    options.report = parser.report = JSONReport() if options.json else Report()
    options.secrets = declared_secrets(parser, options.secret)
    args = trailing_args(options)
    if options.incremental_refreshes:
        parser.error(
            "-i/--incremental-refreshes has been removed; see "
            "https://vncdotool.readthedocs.io/en/latest/upgrading/#vncdo-incremental-refreshes-is-removed"
        )
    if not len(args):
        parser.error("no command provided")

    setup_logging(options)
    try:
        options.address_family, options.host, options.port = parse_server(options.server)
    except ValueError as exc:
        parser.error(str(exc))

    if options.timeout < 0:
        parser.error(f"--timeout takes 0 (wait forever) or more seconds, not {options.timeout:g}")
    if options.quirk_apple_input_wait < 0:
        parser.error(f"--quirk-apple-input-wait takes 0 or more seconds, not {options.quirk_apple_input_wait:g}")
    if not options.warp > 0:
        parser.error(f"--warp takes a factor greater than 0, not {options.warp:g}")

    log.info("connecting to %s", format_address(options.host, options.port, options.address_family))

    factory = build_tool(options, args)
    factory.username = options.username
    factory.password = options.password
    factory.apple_input_wait = options.quirk_apple_input_wait

    apply_dialect(factory, options.dialect)

    factory.cursor = resolve_cursor_mode(parser, options)

    if options.disable_desktop_resizing:
        factory.pseudodesktop = False

    if options.force_caps:
        factory.force_caps = True

    if options.encodings:
        try:
            factory.encodings = [
                decoders.ENCODING_NAMES[name.strip()]
                for name in options.encodings.split(",")
            ]
        except KeyError as exc:
            parser.error(f"unknown encoding {exc.args[0]!r}; known: {', '.join(decoders.ENCODING_NAMES)}")

    if options.pixel_format:
        factory.pixel_format = pixelformat.PIXEL_FORMATS[options.pixel_format]

    if options.jpeg_quality is not None:
        if options.jpeg_quality not in range(len(JPEG_QUALITY_ENCODINGS)):
            parser.error(
                f"--jpeg-quality takes a level from 0 (low) to "
                f"{len(JPEG_QUALITY_ENCODINGS) - 1} (high), not "
                f"{options.jpeg_quality}"
            )
        offered = factory.encodings or decoders.DEFAULT_ENCODINGS
        if decoders.ENCODING_NAMES["tight"] not in offered:
            parser.error("--jpeg-quality only applies to Tight; add --encodings tight")
        factory.jpeg_quality = options.jpeg_quality

    if options.fuzz is not None:
        if not 0 <= options.fuzz <= 255:
            parser.error(
                f"--fuzz takes a bound from 0 (exact) to 255, not "
                f"{options.fuzz}"
            )
        factory.fuzz = options.fuzz

    if options.blur is None:
        factory.blur = LOSSY_BLUR if options.jpeg_quality is not None else 0
    elif options.blur < 0:
        parser.error(f"--blur takes a radius of 0 or more, not {options.blur}")
    else:
        factory.blur = options.blur

    reactor.run()

    status = ExitStatus.ERROR if factory.exit_status is None else factory.exit_status
    factory.report.emit(status)
    sys.exit(status)


def vncdo_replay() -> None:
    """Replay a `vnclog --capture-raw` archive: serve it, or drive it.

    Two processes: --server serves the recorded bytes, and any client (this
    command without --server, a GUI viewer, or a hand-written vncdo line)
    can drive the session against it. See docs/vncdo-replay.md."""
    from vncdotool import __version__
    from .replay import (
        DEFAULT_CLIENT_TIMEOUT,
        DEFAULT_PORT,
        DEFAULT_SERVER,
        ReplayFactory,
        load_capture,
    )

    parser = VNCDoToolArgumentParser(
        usage="%(prog)s [options] CAPTURE.zip [CMD CMDARGS...]",
        description="Replay a vnclog --capture-raw archive. Without --server, runs the "
        "session.vdo recorded inside CAPTURE.zip through vncdo, plus any commands given "
        "after it. See docs/vncdo-replay.md.",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument(
        "--server",
        action="store_true",
        default=False,
        help="serve the archive's recorded bytes to whatever client connects, instead of "
        "being the client",
    )
    parser.add_argument(
        "-s",
        "--connect",
        metavar="ADDRESS",
        default=DEFAULT_SERVER,
        help="client mode: the replay server to drive the session against [%(default)s]",
    )
    parser.add_argument(
        "-p",
        "--password",
        help="client mode: password for a --capture-raw-unsafe archive whose original "
        "handshake demands one",
    )
    parser.add_argument(
        "--listen",
        type=int,
        metavar="PORT",
        default=DEFAULT_PORT,
        help="--server: TCP port to listen on [%(default)s]",
    )
    parser.add_argument(
        "--bind",
        metavar="ADDR",
        default=DEFAULT_BIND,
        help="--server: interface to listen on [%(default)s], i.e. local connections only. A "
        "--capture-raw-unsafe archive replays whatever credentials it carried, so opening "
        "this up is a deliberate call to make.",
    )
    parser.add_argument(
        "--client-timeout",
        type=float,
        metavar="SECONDS",
        default=DEFAULT_CLIENT_TIMEOUT,
        help="--server: warn if the client sends nothing for this long, "
        "0 disables the warning [%(default)s]",
    )
    parser.add_argument(
        "--forever",
        action="store_true",
        default=False,
        help="--server: keep accepting a new client after each connection ends",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="hexdump client->server bytes")
    parser.add_argument("args", nargs="*", help=argparse.SUPPRESS)

    # argparse matches one contiguous run of positionals, so an option placed
    # after CAPTURE.zip leaves the commands behind it unmatched.
    options = parser.parse_args()
    args = options.args
    if not args:
        parser.error("no capture archive given")
    archive, extra = args[0], args[1:]

    logging.basicConfig(
        level=logging.DEBUG if options.verbose else logging.INFO,
        format="vncdo-replay: %(levelname)s: %(message)s",
    )

    try:
        capture = load_capture(archive)
    except ValueError as exc:
        parser.error(str(exc))

    if not options.server:
        _replay_client(parser, options, capture, archive, extra)
        return

    if extra:
        parser.error("--server serves bytes and takes no commands; run those from a client instead")
    if capture.auth_preserved:
        log.warning(
            "%s was recorded with --capture-raw-unsafe, so its original handshake is served "
            "verbatim: the client has to be configured the way the original one was, and "
            "whatever credentials that exchange carried are on the wire again",
            archive,
        )

    factory = ReplayFactory(
        capture=capture,
        client_timeout=options.client_timeout,
        forever=options.forever,
    )
    listen(options, parser, factory)
    log.info("listening on %s", format_address(options.bind, options.listen, sep="::"))
    reactor.run()


def _replay_client(
    parser: argparse.ArgumentParser,
    options: argparse.Namespace,
    capture: Capture,
    archive: str,
    extra: list[str],
) -> None:
    """Run the archive's recorded session through `vncdo`.

    Runs the archive's own recorded events rather than commands typed by
    hand: a replay driven by different input is a different session, which
    proves nothing about the one that was captured."""
    session_vdo = capture.session_vdo.strip()
    if not session_vdo and not extra:
        parser.error(
            f"{archive} records no session.vdo (a GUI-driven capture records events, not "
            "vncdo commands), and no commands were given to run instead"
        )
    if capture.auth_preserved:
        log.warning(
            "%s was recorded with --capture-raw-unsafe, so its original handshake demands "
            "real credentials again: pass -p/--password to match how the original client "
            "was configured, or the run will prompt for one, and fail with no terminal",
            archive,
        )

    with tempfile.TemporaryDirectory(prefix="vncdo-replay-") as workdir:
        built_argv = ["-s", options.connect]
        if options.password:
            built_argv += ["-p", options.password]
        if session_vdo:
            script = os.path.join(workdir, "session.vdo")
            with open(script, "wb") as fh:
                fh.write(capture.session_vdo)
            built_argv.append(script)
        built_argv += extra
        vncdo(built_argv)


if __name__ == "__main__":
    vncdo()
