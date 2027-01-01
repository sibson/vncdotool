from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import io
import json
import os
import shlex
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from twisted.internet import reactor
from twisted.internet.defer import Deferred
from twisted.internet.interfaces import IReactorThreads
from twisted.internet.threads import blockingCallFromThread

from . import api, websocket
from .client import (
    ConnectionLostError,
    RegionError,
    VNCDoToolClient,
    VNCDoToolFactory,
    apply_dialect,
)
from .command import (
    CommandParseError,
    ExitStatus,
    add_server_options,
    add_session_options,
    build_command_list,
    check_timeout,
    connect_failure_message,
    declared_secrets,
    exit_status_for,
    parse_downscale,
    resolve_server,
)
from .cursor import CursorMode
from .recorder import Recorder, RecorderClient
from .secret import Secrets

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, ImageContent, TextContent
    from pydantic import ValidationError

    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False
    MCPServer = object  # type: ignore[assignment,misc]

STABLE_SECONDS = 0.5
# Text typed after the click that focused its field arrived 10 times in 10 with
# this gap and 9 in 10 with 20 ms, on the eval desktop held to a quarter of a CPU.
ACTION_GAP = 0.05
CLIPBOARD_SECONDS = 5.0
# Tool metadata from Claude Code's MCP docs: it loads the tool at session start.
# Without it, Claude Code hides the tool until the model searches for it.
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
PROXY_MARGIN = 5.0

# Claude Code runs each call of a turn as the model finishes writing it, about
# 200 ms apart. A client that sends the calls together leaves only ACTION_GAP
# between them. On the eval desktop held to a quarter of a CPU, picking from a
# dropdown worked at most 4 times in 10 even with 100 ms.
INSTRUCTIONS = (
    "Drives one machine over VNC. Acting tools return without a screenshot. Pass screenshot=true to get one, taken "
    "once the screen has gone `stable` seconds (0.5 unless you say) without changing. When you already know the next "
    "few actions, call them together in one turn, with screenshot=true on the last, so you see the result without "
    "asking for it separately. An action that moves the focus, such as clicking a field to type into it, or that "
    "opens or closes a menu, dialog or page needs stable=0.5 when another follows it in the turn: input sent straight "
    "after it can be lost. The actions of a turn run in order, the rest still running if one fails; if the last one "
    "returns an error, call screenshot. Coordinates are in the screenshot's pixels. Each tool that acts returns "
    "`vdo`, the step as a line of a vncdo script that replays it."
)

DESCRIPTIONS = {
    "screenshot": "The screen, or the [x, y, width, height] region of it, as a PNG, with its size and scale factor. "
    "save writes it as a .png reference under the server's --workdir and returns the expect line, "
    "its path relative to that directory.",
    "click": "Click mouse button (1 left, 2 middle, 3 right) count times at x, y.",
    "move": "Move the pointer to x, y without clicking.",
    "drag": "Press button at x1, y1, move to x2, y2 and release it there.",
    "scroll": "Turn the mouse wheel amount notches up, down, left or right at x, y.",
    "type": "Type text as keypresses; a newline presses Enter and a tab Tab. Never a password: use type_secret.",
    "type_secret": "Type the secret the server was launched with as name, such as a password the user named, "
    "without its value passing through this conversation, the vdo line or the log.",
    "key": "Press a key or combination count times: enter, tab, esc, f5, Page_Down, ctrl-c, ctrl+shift+t, "
    "ctrl-alt-del.",
    "paste": "Put text on the machine's clipboard, Latin-1 only. It presses no key: follow it with the key that "
    "pastes there, such as ctrl-v.",
    "clipboard": "The newest text copied on the machine that this tool has not returned yet, or a TIMEOUT error when "
    "none arrives in 5 seconds. Give the copy before it stable=0.5, or this can return older text.",
    "stable": "Wait until the screen, or the region, has gone seconds without changing; then screenshot it.",
    "video": "Record the screen to a video, when the user asks for one: save starts it, writing a .webm under the "
    "server's --workdir, and a call without save stops it. The end of the session stops it too.",
    "resize": "Ask the server to make its desktop width x height, in its own pixels.",
}


DEFAULT_DOWNSCALE = "1920x1080"
Reply = tuple[bytes | None, dict[str, Any]]


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def open_private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


class SessionLog:
    def __init__(self, path: str) -> None:
        self.path = path
        self.seqno = 0
        self.file = open(path, "ab", buffering=0, opener=open_private)

    def connected(self, server: str, proxy: SessionProxy) -> None:
        self.write(
            {
                "time": timestamp(),
                "connected": {
                    "server": websocket.redact(server),
                    "width": proxy.protocol.width,
                    "height": proxy.protocol.height,
                    "scale_factor": float(proxy.scale_factor),
                },
            }
        )

    async def __call__(self, ctx: Any, call_next: Callable[[Any], Any]) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        self.seqno += 1
        params = ctx.params or {}
        entry = {
            "time": timestamp(),
            "seqno": self.seqno,
            "tool": params.get("name"),
            "arguments": params.get("arguments") or {},
            "ok": False,
            "result": None,
        }
        started = time.monotonic()
        try:
            reply = await call_next(ctx)
            entry["ok"] = not reply.get("isError")
            entry["result"] = json.loads(reply["content"][-1]["text"])
            return reply
        finally:
            entry["duration_ms"] = round((time.monotonic() - started) * 1000)
            self.write(entry)

    def write(self, entry: dict[str, Any]) -> None:
        try:
            self.file.write(json.dumps(entry).encode() + b"\n")
        except OSError as exc:
            with contextlib.suppress(OSError):
                print(f"cannot write to --session-log {self.path}: {exc.strerror}", file=sys.stderr)


@dataclass
class Config:
    server: str = "127.0.0.1"
    password: str | None = None
    username: str | None = None
    timeout: float = 60.0
    downscale: tuple[int, int] | None = parse_downscale(DEFAULT_DOWNSCALE)
    tls_ca_cert: str | None = None
    tls_insecure_skip_verify: bool = False
    dialect: str = "standard"
    force_caps: bool = False
    workdir: str | None = None
    secrets: Secrets = field(default_factory=Secrets)
    session_log: SessionLog | None = None


def error_kind(exc: BaseException) -> ExitStatus:
    if isinstance(exc, (CommandParseError, RegionError)):
        return ExitStatus.USAGE
    return exit_status_for(exc)


SHOWN_ARGUMENTS = {
    "type": {"screenshot", "stable"},
    "paste": set(),
    "type_secret": {"name", "screenshot", "stable"},
}


def describe_call(tool: str, arguments: dict[str, Any]) -> str:
    safe = SHOWN_ARGUMENTS.get(tool, arguments)
    shown = {
        name: value if name in safe else f"<{len(str(value))} characters>"
        for name, value in arguments.items()
    }
    return f"{tool}({', '.join(f'{name}={value!r}' for name, value in shown.items())})"


def check_region(region: list[int] | None) -> None:
    if region is not None and len(region) != 4:
        raise CommandParseError(f"region takes [x, y, width, height], not {region}")


def check_stable(seconds: float) -> None:
    if not seconds >= 0:
        raise CommandParseError(f"stable takes 0 or more seconds, not {seconds:g}")


def check_button(button: int) -> None:
    if button not in (1, 2, 3):
        raise CommandParseError(
            f"button takes 1 (left), 2 (middle) or 3 (right), not {button}; scroll turns the wheel"
        )


def vdo_line(*commands: list[Any]) -> str:
    return " ".join(
        shlex.join(format(word, "g") if isinstance(word, float) else str(word) for word in command)
        for command in commands
    )


def drop(proxy: SessionProxy) -> None:
    IReactorThreads(reactor).callFromThread(proxy.protocol.stopVideo)
    IReactorThreads(reactor).callFromThread(proxy.protocol.transport.loseConnection)


def on_reactor(fn: Callable[[], object]) -> None:
    blockingCallFromThread(IReactorThreads(reactor), fn)


class SessionClient(RecorderClient):
    def runCommands(self, commands: Deferred[VNCDoToolClient]) -> Deferred[VNCDoToolClient]:
        commands.callback(self)
        return commands


class SessionProxy(api.ThreadedVNCClientProxy):
    runCommands = api.blocking(SessionClient.runCommands)
    startVideo = api.blocking(SessionClient.startVideo)
    protocol: SessionClient


class Session:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.proxy: SessionProxy | None = None
        self.unconfirmed = False
        self.recorder: Recorder | None = None

    def factory_class(self) -> type[VNCDoToolFactory]:
        config = self.config
        factory = type(
            "MCPSessionFactory",
            (VNCDoToolFactory,),
            {
                "protocol": SessionClient,
                "tls_ca_certs": config.tls_ca_cert,
                "tls_allow_unverified": config.tls_insecure_skip_verify,
                "force_caps": config.force_caps,
                "server_timeout": config.timeout or None,
                "downscale": config.downscale,
            },
        )
        apply_dialect(factory, config.dialect)
        return factory

    def connect(self) -> SessionProxy:
        return api.connect(
            self.config.server,
            self.config.password,
            self.factory_class(),
            proxy=SessionProxy,
            timeout=self.proxy_timeout(0),
            username=self.config.username,
            cursor=CursorMode.OMIT,
        )

    def client(self) -> SessionProxy:
        if self.proxy is not None and self.proxy.factory.disconnected.called:
            unconfirmed = self.unconfirmed
            self.forget()
            if unconfirmed:
                raise ConnectionLostError(
                    "connection lost after the last action, which may not have reached the server; "
                    "the next call connects again"
                )
        if self.proxy is None:
            proxy = self.connect()
            proxy.pause(0)
            self.proxy = proxy
            if self.recorder is not None and not self.recorder.closed:
                try:
                    proxy.startVideo(self.recorder)
                except Exception:
                    self.forget()
                    raise
            if self.config.session_log is not None:
                self.config.session_log.connected(self.config.server, proxy)
        return self.proxy

    def proxy_timeout(self, window: float) -> float | None:
        return window + self.config.timeout + PROXY_MARGIN if self.config.timeout else None

    def forget(self) -> None:
        proxy, self.proxy = self.proxy, None
        self.unconfirmed = False
        if proxy is not None:
            drop(proxy)

    def wait_for_quiet(self, seconds: float, region: list[int] | None = None) -> None:
        check_region(region)
        check_stable(seconds)
        client = self.client()
        client.timeout = self.proxy_timeout(seconds)
        try:
            if region:
                client.stableRegion(seconds, *region)
            else:
                client.stableScreen(seconds)
        finally:
            client.timeout = self.proxy_timeout(0)

    def save_path(self, name: str, suffix: str, why: str) -> Path:
        if self.config.workdir is None:
            raise CommandParseError("save needs vncdo-mcp started with --workdir DIR")
        root = Path(self.config.workdir).resolve()
        path = (root / name).resolve()
        if path == root or not path.is_relative_to(root):
            raise CommandParseError(
                f"save takes a path inside --workdir {self.config.workdir}, not {name!r}"
            )
        if path.suffix.lower() != suffix:
            raise CommandParseError(f"save writes {why}; name it {suffix}, not {name!r}")
        return path

    def shot(self, region: list[int] | None = None, save: str | None = None) -> Reply:
        check_region(region)
        why = "a PNG, the only lossless format that carries the scale factor expect reads"
        path = None if save is None else self.save_path(save, ".png", why)
        client = self.client()
        out = io.BytesIO()
        out.name = "screenshot.png"
        if region:
            x, y, w, h = region
            client.captureRegion(out, x, y, w, h)
        else:
            client.captureScreen(out)
        self.unconfirmed = False
        assert client.captured_size is not None
        width, height = client.captured_size
        summary: dict[str, Any] = {
            "width": width,
            "height": height,
            "scale_factor": float(client.scale_factor),
        }
        png = out.getvalue()
        if save is not None and path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(png)
            reference = os.path.normpath(save)
            summary["saved"] = str(path)
            summary["vdo"] = vdo_line(
                ["rexpect", reference, *region[:2]] if region else ["expect", reference]
            )
        return png, summary

    def went_quiet(self, seconds: float) -> bool:
        try:
            self.wait_for_quiet(seconds)
        except api.ProxyTimeoutError:
            raise
        except TimeoutError:
            return False
        return True

    def act(self, action: Callable[[], str], stable: float = 0, screenshot: bool = False) -> Reply:
        check_stable(stable)
        vdo = action()
        # A server need not answer an incremental update request while the screen is
        # still (RFC 6143, FramebufferUpdateRequest), so a quiet screen does not
        # show that the action arrived.
        quiet = self.went_quiet(stable) if stable > 0 else None
        png, summary = self.shot() if screenshot else (None, {})
        if quiet is not None:
            summary["stable"] = quiet
        elif not screenshot:
            self.client().pause(ACTION_GAP)
        if quiet:
            vdo += " " + vdo_line(["stable", stable])
        return png, {**summary, "vdo": vdo}

    def on_screen(self, client: SessionProxy, *points: tuple[int, int]) -> None:
        scale_factor = client.scale_factor
        width = int(client.protocol.width / scale_factor)
        height = int(client.protocol.height / scale_factor)
        for x, y in points:
            if not (0 <= x < width and 0 <= y < height):
                raise CommandParseError(f"({x}, {y}) is not on the {width}x{height} screen")

    def run(self, *commands: list[Any], points: Sequence[tuple[int, int]] = ()) -> str:
        factory = self.factory_class()()
        factory.deferred = Deferred()
        words = [str(word) for command in commands for word in command]
        build_command_list(factory, words, secrets=self.config.secrets)
        client = self.client()
        self.on_screen(client, *points)
        client.runCommands(factory.deferred)
        self.unconfirmed = True
        return vdo_line(*commands)

    def move(self, x: int, y: int) -> Reply:
        vdo = self.run(["move", x, y], points=[(x, y)])
        client = self.client()
        sx, sy = client.pointer
        client.pause(ACTION_GAP)
        return None, {"x": sx, "y": sy, "vdo": vdo}

    def click(self, x: int, y: int, button: int, count: int) -> str:
        check_button(button)
        if count not in (1, 2, 3):
            raise CommandParseError(f"count takes 1, 2 or 3 clicks, not {count}")
        third = [["click", button]] if count == 3 else []
        return self.run(["dclick" if count > 1 else "click", button, x, y], *third, points=[(x, y)])

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: int) -> str:
        check_button(button)
        return self.run(
            ["mousedown", button, x1, y1],
            ["drag", x2, y2],
            ["mouseup", button],
            points=[(x1, y1), (x2, y2)],
        )

    def scroll(self, x: int, y: int, direction: str, amount: int) -> str:
        return self.run(["scroll", direction, amount, x, y], points=[(x, y)])

    def type_(self, text: str) -> str:
        return self.run(["type", text.replace("\r", "")])

    def type_secret(self, name: str) -> str:
        return self.run(["typesecret", name])

    def key(self, combo: str, count: int) -> str:
        return self.run(["key", combo] if count == 1 else ["key", combo, count])

    def paste(self, text: str) -> Reply:
        return self.act(lambda: self.run(["paste", text.replace("\r\n", "\n")]))

    def clipboard(self) -> Reply:
        text = self.client().readClipboard(timeout=CLIPBOARD_SECONDS)
        return None, {"text": text, "vdo": vdo_line(["clipboard"])}

    def stable(self, seconds: float, region: list[int] | None) -> Reply:
        self.wait_for_quiet(seconds, region)
        png, summary = self.shot(region)
        return png, {
            **summary,
            "vdo": vdo_line(["rstable", seconds, *region] if region else ["stable", seconds]),
        }

    def video(self, save: str | None) -> Reply:
        if save is None:
            return None, self.stop_video()
        path = self.save_path(save, ".webm", "a WebM video")
        client = self.client()
        if self.recorder is not None:
            self.stop_video()
        path.parent.mkdir(parents=True, exist_ok=True)
        recorder = Recorder(path)
        client.startVideo(recorder)
        if recorder.error:
            raise recorder.error
        self.recorder = recorder
        return None, {"saved": str(path)}

    def stop_video(self) -> dict[str, Any]:
        recorder, self.recorder = self.recorder, None
        if recorder is None:
            raise CommandParseError("no video is being recorded; save starts one")
        if self.proxy is not None:
            on_reactor(self.proxy.protocol.stopVideo)
        on_reactor(recorder.close)
        if recorder.error:
            raise recorder.error
        return {"saved": str(recorder.path), "seconds": round(recorder.seconds, 1)}

    def close(self) -> None:
        if self.recorder is not None:
            self.recorder.close()

    def resize(self, width: int, height: int) -> Reply:
        client = self.client()
        client.resizeScreen(width, height)
        protocol = client.protocol
        return None, {
            "width": protocol.width,
            "height": protocol.height,
            "scale_factor": float(client.scale_factor),
            "vdo": vdo_line(["resize", width, height]),
        }


def failure(kind: ExitStatus, message: str, tool: str, arguments: dict[str, Any]) -> CallToolResult:
    error = {"kind": kind.name, "message": message, "command": describe_call(tool, arguments)}
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(error))], is_error=True)


class Server(MCPServer):
    """Answers every failed call with one JSON error, and refuses arguments the SDK would drop."""

    def __init__(self, session: Session) -> None:
        super().__init__("vncdotool", instructions=INSTRUCTIONS)
        if session.config.session_log is not None:
            self.middleware.append(session.config.session_log)
        self.address = session.config.server

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        parameters = {
            tool.name: list(tool.input_schema["properties"]) for tool in await self.list_tools()
        }
        takes = parameters.get(name, list(arguments))
        unknown = [argument for argument in arguments if argument not in takes]
        if unknown:
            message = f"{name} has no argument {', '.join(unknown)}; it takes {', '.join(takes)}"
            return failure(ExitStatus.USAGE, message, name, arguments)
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            cause = exc.__cause__
            if cause is None:
                return failure(ExitStatus.USAGE, str(exc), name, arguments)
            if isinstance(cause, ValidationError):
                message = "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in cause.errors()
                )
                return failure(ExitStatus.USAGE, message, name, arguments)
            message = connect_failure_message(self.address, cause) or type(cause).__name__
            return failure(error_kind(cause), message, name, arguments)


def build_server(session: Session) -> Server:
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vncdo-mcp")
    server = Server(session)

    async def call(fn: Callable[[], Reply]) -> CallToolResult:
        def run() -> Reply:
            try:
                return fn()
            except Exception as exc:
                kind = error_kind(exc)
                if kind is ExitStatus.CONNECTION_LOST or isinstance(exc, api.ProxyTimeoutError):
                    session.forget()
                raise

        png, summary = await asyncio.get_running_loop().run_in_executor(worker, run)
        text = TextContent(type="text", text=json.dumps(summary))
        if png is None:
            return CallToolResult(content=[text])
        image = ImageContent(
            type="image", data=base64.b64encode(png).decode(), mime_type="image/png"
        )
        return CallToolResult(content=[image, text])

    async def act(
        action: Callable[[], str], stable: float | None, screenshot: bool
    ) -> CallToolResult:
        if stable is None:
            stable = STABLE_SECONDS if screenshot else 0
        return await call(lambda: session.act(action, stable, screenshot))

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        name = fn.__name__.rstrip("_")
        return server.tool(
            name=name, description=DESCRIPTIONS[name], meta=ALWAYS_LOAD, structured_output=False
        )(fn)

    @tool
    async def screenshot(
        region: list[int] | None = None, save: str | None = None
    ) -> CallToolResult:
        return await call(lambda: session.shot(region, save))

    @tool
    async def click(
        x: int,
        y: int,
        button: int = 1,
        count: int = 1,
        screenshot: bool = False,
        stable: float | None = None,
    ) -> CallToolResult:
        return await act(lambda: session.click(x, y, button, count), stable, screenshot)

    @tool
    async def move(x: int, y: int) -> CallToolResult:
        return await call(lambda: session.move(x, y))

    @tool
    async def drag(
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: int = 1,
        screenshot: bool = False,
        stable: float | None = None,
    ) -> CallToolResult:
        return await act(lambda: session.drag(x1, y1, x2, y2, button), stable, screenshot)

    @tool
    async def scroll(
        x: int,
        y: int,
        direction: str,
        amount: int = 3,
        screenshot: bool = False,
        stable: float | None = None,
    ) -> CallToolResult:
        return await act(lambda: session.scroll(x, y, direction, amount), stable, screenshot)

    @tool
    async def type_(
        text: str, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act(lambda: session.type_(text), stable, screenshot)

    @tool
    async def type_secret(
        name: str, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act(lambda: session.type_secret(name), stable, screenshot)

    @tool
    async def key(
        combo: str, count: int = 1, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act(lambda: session.key(combo, count), stable, screenshot)

    @tool
    async def paste(text: str) -> CallToolResult:
        return await call(lambda: session.paste(text))

    @tool
    async def clipboard() -> CallToolResult:
        return await call(session.clipboard)

    @tool
    async def stable(seconds: float = 1.0, region: list[int] | None = None) -> CallToolResult:
        return await call(lambda: session.stable(seconds, region))

    @tool
    async def resize(width: int, height: int) -> CallToolResult:
        return await call(lambda: session.resize(width, height))

    if session.config.workdir is not None:

        @tool
        async def video(save: str | None = None) -> CallToolResult:
            return await call(lambda: session.video(save))

    return server


def parse_args(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        prog="vncdo-mcp",
        description="MCP server over stdio that sees and drives one VNC server",
    )
    add_server_options(parser)
    add_session_options(parser, downscale=DEFAULT_DOWNSCALE)
    parser.add_argument(
        "-C",
        "--workdir",
        metavar="DIR",
        help="let screenshot save reference images and video record, at paths inside DIR, the "
        "directory a replay runs from with vncdo -C DIR; "
        "without it save is refused and there is no video tool",
    )
    parser.add_argument(
        "--session-log",
        metavar="FILE",
        help="append each tool call and its result to FILE as a line of JSON, typed and clipboard text included",
    )
    options = parser.parse_args(argv)
    secrets = declared_secrets(parser, options.secret)
    check_timeout(parser, options)
    resolve_server(parser, options)
    if options.workdir is not None and not os.path.isdir(options.workdir):
        parser.error(f"--workdir {options.workdir}: no such directory")
    try:
        session_log = None if options.session_log is None else SessionLog(options.session_log)
    except OSError as exc:
        parser.error(f"--session-log {options.session_log}: {exc.strerror}")
    return Config(
        server=options.server,
        password=options.password,
        username=options.username,
        timeout=options.timeout,
        downscale=options.downscale,
        tls_ca_cert=options.tls_ca_cert,
        tls_insecure_skip_verify=options.tls_insecure_skip_verify,
        dialect=options.dialect,
        force_caps=options.force_caps,
        workdir=options.workdir,
        secrets=secrets,
        session_log=session_log,
    )


def main(argv: list[str] | None = None) -> None:
    if not HAVE_MCP:
        sys.exit("vncdo-mcp needs the MCP SDK: pip install 'vncdotool[mcp]'")
    config = parse_args(argv)
    session = Session(config)
    try:
        build_server(session).run("stdio")
    finally:
        api.shutdown()
        session.close()
