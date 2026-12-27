from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from twisted.internet import reactor
from twisted.internet.interfaces import IReactorThreads

from . import api
from .client import (
    SCROLL_BUTTONS,
    ConnectionLostError,
    RegionError,
    VNCDoToolFactory,
    apply_dialect,
)
from .command import (
    EXIT_STATUS_FOR_ERROR, ExitStatus, ServerArgumentParser, add_server_options, add_session_options,
    check_timeout, connect_failure_message, declared_secrets, parse_downscale,
    resolve_credentials,
)
from .cursor import CursorMode
from .keys import TYPED_KEY_NAMES, Keyboard, UnknownKeyError
from .secret import SecretError, Secrets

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
# Tool metadata from Claude Code's MCP docs: it loads the tool at session start.
# Without it, Claude Code hides the tool until the model searches for it.
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
PROXY_MARGIN = 5.0
RECONNECT_AFTER = frozenset({
    ExitStatus.CONNECTION_FAILED,
    ExitStatus.CONNECTION_LOST,
    ExitStatus.AUTHENTICATION_FAILED,
    ExitStatus.PROTOCOL_ERROR,
})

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
    "stable": "Wait until the screen, or the region, has gone seconds without changing; then screenshot it.",
    "resize": "Ask the server to make its desktop width x height, in its own pixels.",
}


class UsageError(ValueError):
    pass


DEFAULT_DOWNSCALE = "1920x1080"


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


@dataclass
class Shot:
    png: bytes
    width: int
    height: int
    scale_factor: float
    stable: bool | None = None
    saved: str | None = None


def error_kind(exc: BaseException) -> ExitStatus:
    if isinstance(exc, (UsageError, SecretError, RegionError, UnknownKeyError)):
        return ExitStatus.USAGE
    if isinstance(exc, TimeoutError):
        return ExitStatus.TIMEOUT
    for error_type, status in EXIT_STATUS_FOR_ERROR.items():
        if isinstance(exc, error_type):
            return status
    return ExitStatus.COMMAND_FAILED


SHOWN_ARGUMENTS = {
    "type": {"screenshot", "stable"},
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
        raise UsageError(f"region takes [x, y, width, height], not {region}")


def check_stable(seconds: float) -> None:
    if not seconds >= 0:
        raise UsageError(f"stable takes 0 or more seconds, not {seconds:g}")


def check_button(button: int) -> None:
    if button not in (1, 2, 3):
        raise UsageError(f"button takes 1 (left), 2 (middle) or 3 (right), not {button}; scroll turns the wheel")


def vdo_line(*commands: list[Any]) -> str:
    return " ".join(
        shlex.join(format(word, "g") if isinstance(word, float) else str(word) for word in command)
        for command in commands
    )


def click_script(x: int, y: int, button: int, count: int) -> list[list[Any]]:
    script: list[list[Any]] = [["dclick" if count > 1 else "click", button, x, y]]
    if count == 3:
        script.append(["click", button])
    return script


def drag_script(x1: int, y1: int, x2: int, y2: int, button: int) -> list[list[Any]]:
    return [["mousedown", button, x1, y1], ["drag", x2, y2], ["mouseup", button]]


def key_script(combo: str, count: int) -> list[list[Any]]:
    return [["key", combo, count] if count > 1 else ["key", combo]]


def drop(proxy: Any) -> None:
    IReactorThreads(reactor).callFromThread(proxy.protocol.transport.loseConnection)


class Session:
    def __init__(self, config: Config, connect: Callable[..., Any] = api.connect) -> None:
        self.config = config
        self._connect = connect
        self.proxy: Any = None
        self.unconfirmed = False

    def factory_class(self) -> type[VNCDoToolFactory]:
        config = self.config
        factory = type("MCPSessionFactory", (VNCDoToolFactory,), {
            "tls_ca_certs": config.tls_ca_cert,
            "tls_allow_unverified": config.tls_insecure_skip_verify,
            "force_caps": config.force_caps,
            "server_timeout": config.timeout or None,
            "downscale": config.downscale,
        })
        apply_dialect(factory, config.dialect)
        return factory

    def client(self) -> Any:
        if self.proxy is not None and self.proxy.factory.disconnected.called:
            unconfirmed = self.unconfirmed
            self.forget()
            if unconfirmed:
                raise ConnectionLostError(
                    "connection lost after the last action, which may not have reached the server; "
                    "the next call connects again"
                )
        if self.proxy is None:
            proxy = self._connect(
                self.config.server,
                self.config.password,
                self.factory_class(),
                timeout=self.proxy_timeout(0),
                username=self.config.username,
                cursor=CursorMode.OMIT,
            )
            proxy.pause(0)
            self.proxy = proxy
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

    def save_path(self, name: str) -> Path:
        if self.config.workdir is None:
            raise UsageError("save needs vncdo-mcp started with --workdir DIR")
        root = Path(self.config.workdir).resolve()
        path = (root / name).resolve()
        if path == root or not path.is_relative_to(root):
            raise UsageError(f"save takes a path inside --workdir {self.config.workdir}, not {name!r}")
        if path.suffix.lower() != ".png":
            raise UsageError(f"save writes a PNG, the only lossless format that carries the scale factor expect reads; "
                             f"name it .png, not {name!r}")
        return path

    def shot(self, region: list[int] | None = None, save: str | None = None) -> Shot:
        check_region(region)
        path = None if save is None else self.save_path(save)
        client = self.client()
        out = io.BytesIO()
        out.name = "screenshot.png"
        if region:
            client.captureRegion(out, *region)
        else:
            client.captureScreen(out)
        self.unconfirmed = False
        width, height = client.captured_size
        shot = Shot(out.getvalue(), width, height, float(client.scale_factor))
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(shot.png)
            shot.saved = str(path)
        return shot

    def went_quiet(self, seconds: float) -> bool:
        try:
            self.wait_for_quiet(seconds)
        except api.ProxyTimeoutError:
            raise
        except TimeoutError:
            return False
        return True

    def act(
        self, action: Callable[[], None], stable: float = 0, screenshot: bool = False
    ) -> Shot | dict[str, bool]:
        check_stable(stable)
        action()
        self.unconfirmed = True
        # A server need not answer an incremental update request while the screen is
        # still (RFC 6143, FramebufferUpdateRequest), so a quiet screen does not
        # show that the action arrived.
        quiet = self.went_quiet(stable) if stable > 0 else None
        if screenshot:
            shot = self.shot()
            shot.stable = quiet
            return shot
        if quiet is None:
            self.client().pause(ACTION_GAP)
            return {}
        return {"stable": quiet}

    def on_screen(self, client: Any, *points: tuple[int, int]) -> None:
        scale_factor = client.scale_factor
        width = int(client.protocol.width / scale_factor)
        height = int(client.protocol.height / scale_factor)
        for x, y in points:
            if not (0 <= x < width and 0 <= y < height):
                raise UsageError(f"({x}, {y}) is not on the {width}x{height} screen")

    def move(self, x: int, y: int) -> dict[str, int]:
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        self.unconfirmed = True
        sx, sy = client.pointer
        client.pause(ACTION_GAP)
        return {"x": sx, "y": sy}

    def click(self, x: int, y: int, button: int, count: int) -> None:
        check_button(button)
        if count not in (1, 2, 3):
            raise UsageError(f"count takes 1, 2 or 3 clicks, not {count}")
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        for _ in range(count):
            client.mousePress(button)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: int) -> None:
        check_button(button)
        client = self.client()
        self.on_screen(client, (x1, y1), (x2, y2))
        client.mouseMove(x1, y1)
        client.mouseDown(button)
        client.mouseDrag(x2, y2)
        client.mouseUp(button)

    def scroll(self, x: int, y: int, direction: str, amount: int) -> None:
        if direction not in SCROLL_BUTTONS:
            raise UsageError(f"direction takes {', '.join(SCROLL_BUTTONS)}, not {direction!r}")
        if amount < 1:
            raise UsageError(f"amount takes 1 or more notches, not {amount}")
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        client.mouseScroll(direction, amount)

    def type_(self, text: str) -> None:
        client = self.client()
        for char in text:
            if char != "\r":
                client.keyPress(TYPED_KEY_NAMES.get(char, char))

    def type_secret(self, name: str) -> None:
        value = self.config.secrets.value(name)
        self.client().typeSecret(value)

    def key(self, combo: str, count: int) -> None:
        if count < 1:
            raise UsageError(f"count takes 1 or more presses, not {count}")
        Keyboard().decode(combo)
        client = self.client()
        for _ in range(count):
            client.keyPress(combo)

    def stable(self, seconds: float, region: list[int] | None) -> Shot:
        self.wait_for_quiet(seconds, region)
        return self.shot(region)

    def resize(self, width: int, height: int) -> dict[str, Any]:
        client = self.client()
        client.resizeScreen(width, height)
        protocol = client.protocol
        return {"width": protocol.width, "height": protocol.height, "scale_factor": float(client.scale_factor)}


def failure(kind: ExitStatus, message: str, tool: str, arguments: dict[str, Any]) -> CallToolResult:
    error = {"kind": kind.name, "message": message, "command": describe_call(tool, arguments)}
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(error))], is_error=True)


class Server(MCPServer):
    """Answers bad arguments with the JSON error the tools give, and refuses ones the SDK would drop."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        parameters = {tool.name: list(tool.input_schema["properties"]) for tool in await self.list_tools()}
        takes = parameters.get(name, list(arguments))
        unknown = [argument for argument in arguments if argument not in takes]
        if unknown:
            message = f"{name} has no argument {', '.join(unknown)}; it takes {', '.join(takes)}"
            return failure(ExitStatus.USAGE, message, name, arguments)
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if not isinstance(exc.__cause__, ValidationError):
                raise
            message = "; ".join(
                f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.__cause__.errors()
            )
            return failure(ExitStatus.USAGE, message, name, arguments)


def build_server(session: Session) -> Any:
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vncdo-mcp")
    server = Server("vncdotool", instructions=INSTRUCTIONS)

    def result(value: Any, script: list[list[Any]], stable: float) -> CallToolResult:
        content: list[Any] = []
        summary = value
        if isinstance(value, Shot):
            content.append(ImageContent(
                type="image", data=base64.b64encode(value.png).decode(), mime_type="image/png"
            ))
            summary = {"width": value.width, "height": value.height, "scale_factor": value.scale_factor}
            if value.stable is not None:
                summary["stable"] = value.stable
            if value.saved is not None:
                summary["saved"] = value.saved
        if script:
            if summary.get("stable"):
                script = [*script, ["stable", stable]]
            summary = {**summary, "vdo": vdo_line(*script)}
        content.append(TextContent(type="text", text=json.dumps(summary)))
        return CallToolResult(content=content)

    async def call(
        tool: str,
        arguments: dict[str, Any],
        fn: Callable[[], Any],
        script: list[list[Any]] | None = None,
        stable: float = 0,
    ) -> CallToolResult:
        def run() -> Any:
            try:
                return fn()
            except Exception as exc:
                if error_kind(exc) in RECONNECT_AFTER or isinstance(exc, api.ProxyTimeoutError):
                    session.forget()
                raise

        try:
            value = await asyncio.get_running_loop().run_in_executor(worker, run)
        except Exception as exc:
            message = connect_failure_message(session.config.server, exc) or type(exc).__name__
            return failure(error_kind(exc), message, tool, arguments)
        return result(value, script or [], stable)

    async def act(
        tool: str,
        arguments: dict[str, Any],
        action: Callable[[], None],
        script: list[list[Any]],
        stable: float | None,
        screenshot: bool,
    ) -> CallToolResult:
        if stable is None:
            stable = STABLE_SECONDS if screenshot else 0
        return await call(tool, arguments, lambda: session.act(action, stable, screenshot), script, stable)

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        name = fn.__name__.rstrip("_")
        return server.tool(name=name, description=DESCRIPTIONS[name], meta=ALWAYS_LOAD, structured_output=False)(fn)

    @tool
    async def screenshot(region: list[int] | None = None, save: str | None = None) -> CallToolResult:
        script = None
        if save is not None:
            reference = os.path.normpath(save)
            script = [["rexpect", reference, *region[:2]] if region else ["expect", reference]]
        arguments = {"region": region} if save is None else {"region": region, "save": save}
        return await call("screenshot", arguments, lambda: session.shot(region, save), script)

    @tool
    async def click(
        x: int, y: int, button: int = 1, count: int = 1, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act("click", {"x": x, "y": y, "button": button, "count": count},
                         lambda: session.click(x, y, button, count),
                         click_script(x, y, button, count), stable, screenshot)

    @tool
    async def move(x: int, y: int) -> CallToolResult:
        return await call("move", {"x": x, "y": y}, lambda: session.move(x, y), [["move", x, y]])

    @tool
    async def drag(
        x1: int, y1: int, x2: int, y2: int, button: int = 1, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act("drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button},
                         lambda: session.drag(x1, y1, x2, y2, button),
                         drag_script(x1, y1, x2, y2, button), stable, screenshot)

    @tool
    async def scroll(
        x: int, y: int, direction: str, amount: int = 3, screenshot: bool = False, stable: float | None = None
    ) -> CallToolResult:
        return await act("scroll", {"x": x, "y": y, "direction": direction, "amount": amount},
                         lambda: session.scroll(x, y, direction, amount),
                         [["scroll", direction, amount, x, y]], stable, screenshot)

    @tool
    async def type_(text: str, screenshot: bool = False, stable: float | None = None) -> CallToolResult:
        return await act("type", {"text": text}, lambda: session.type_(text),
                         [["type", text.replace("\r", "")]], stable, screenshot)

    @tool
    async def type_secret(name: str, screenshot: bool = False, stable: float | None = None) -> CallToolResult:
        return await act("type_secret", {"name": name}, lambda: session.type_secret(name),
                         [["typesecret", name]], stable, screenshot)

    @tool
    async def key(combo: str, count: int = 1, screenshot: bool = False, stable: float | None = None) -> CallToolResult:
        return await act("key", {"combo": combo, "count": count},
                         lambda: session.key(combo, count), key_script(combo, count), stable, screenshot)

    @tool
    async def stable(seconds: float = 1.0, region: list[int] | None = None) -> CallToolResult:
        script = [["rstable", seconds, *region] if region else ["stable", seconds]]
        return await call("stable", {"seconds": seconds, "region": region},
                          lambda: session.stable(seconds, region), script)

    @tool
    async def resize(width: int, height: int) -> CallToolResult:
        return await call("resize", {"width": width, "height": height}, lambda: session.resize(width, height),
                          [["resize", width, height]])

    return server


def parse_args(argv: list[str] | None = None) -> Config:
    parser = ServerArgumentParser(
        prog="vncdo-mcp",
        description="MCP server over stdio that sees and drives one VNC server",
    )
    add_server_options(parser)
    add_session_options(parser, downscale=DEFAULT_DOWNSCALE)
    parser.add_argument("-C", "--workdir", metavar="DIR",
                        help="let screenshot save reference images, at paths inside DIR, the directory a replay "
                             "runs from with vncdo -C DIR; without it nothing is written")
    options = parser.parse_args(argv)
    secrets = declared_secrets(parser, options.secret)
    check_timeout(parser, options)
    resolve_credentials(parser, options)
    if options.workdir is not None and not os.path.isdir(options.workdir):
        parser.error(f"--workdir {options.workdir}: no such directory")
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
    )


def main(argv: list[str] | None = None) -> None:
    if not HAVE_MCP:
        sys.exit("vncdo-mcp needs the MCP SDK: pip install 'vncdotool[mcp]'")
    config = parse_args(argv)
    try:
        build_server(Session(config)).run("stdio")
    finally:
        api.shutdown()
