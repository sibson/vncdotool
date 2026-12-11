from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Union

from . import api
from .client import SCROLL_BUTTONS, ConnectionLostError, VNCDoToolFactory
from .command import EXIT_STATUS_FOR_ERROR, TYPED_KEY_NAMES, ExitStatus, parse_size
from .cursor import CursorMode
from .vdo import SETTLE, Recorder, is_checkpoint_name

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.types import CallToolResult, ImageContent, TextContent
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False

DEFAULT_MAX_SIZE = (1920, 1080)
DRAG_STEPS = 10
DRAG_STEP_PAUSE = 0.02
PROXY_MARGIN = 5.0
RECONNECT_AFTER = frozenset({
    ExitStatus.CONNECTION_FAILED,
    ExitStatus.CONNECTION_LOST,
    ExitStatus.AUTHENTICATION_FAILED,
    ExitStatus.PROTOCOL_ERROR,
    ExitStatus.ERROR,
})

INSTRUCTIONS = (
    "Drives one machine over VNC. Acting tools return a screenshot taken once the screen has gone "
    "`settle` seconds without changing; pass screenshot=false to batch actions and take one "
    "screenshot at the end. Coordinates are in the screenshot's pixels."
)

DESCRIPTIONS = {
    "screenshot": "The screen, or the [x, y, width, height] region of it, as a PNG, with its size and scale.",
    "click": "Click mouse button (1 left, 2 middle, 3 right) count times at x, y.",
    "move": "Move the pointer to x, y without clicking.",
    "drag": "Press button at x1, y1, move to x2, y2 and release it there.",
    "scroll": "Turn the mouse wheel amount notches up, down, left or right at x, y.",
    "type_text": "Type text as keypresses; a newline presses Enter and a tab Tab.",
    "key": "Press a key or combination: enter, tab, esc, f5, ctrl-c, ctrl-alt-del.",
    "wait_stable": "Wait until the screen, or the region, has gone seconds without changing; then screenshot it.",
    "resize": "Ask the server to make its desktop width x height, in its own pixels.",
    "info": "Desktop name, size, screenshot scale, pointer position, encodings and pixel format.",
    "checkpoint": "Save the settled screen, or region, as NAME.png beside the recorded script, "
    "and expect it there on replay.",
    "export_script": "This session as a .vdo script that vncdo replays; --record FILE also writes it to FILE.",
}


Acted = Union["Shot", dict[str, bool], None]


class UsageError(ValueError):
    pass


@dataclass
class Config:
    server: str = "127.0.0.1"
    password: str | None = None
    username: str | None = None
    timeout: float = 60.0
    max_size: tuple[int, int] | None = DEFAULT_MAX_SIZE
    tls_ca_cert: str | None = None
    tls_insecure_skip_verify: bool = False
    record: str | None = None


@dataclass
class Shot:
    png: bytes
    width: int
    height: int
    scale: float
    settled: bool | None = None


def error_kind(exc: BaseException) -> ExitStatus:
    if isinstance(exc, UsageError):
        return ExitStatus.USAGE
    if isinstance(exc, ConnectionLostError):
        return ExitStatus.CONNECTION_LOST
    if isinstance(exc, TimeoutError):
        return ExitStatus.TIMEOUT
    for error_type, status in EXIT_STATUS_FOR_ERROR.items():
        if isinstance(exc, error_type):
            return status
    return ExitStatus.COMMAND_FAILED


def describe_call(tool: str, arguments: dict[str, Any]) -> str:
    shown = {
        name: f"<{len(value)} characters>" if tool == "type_text" and name == "text" else value
        for name, value in arguments.items()
    }
    return f"{tool}({', '.join(f'{name}={value!r}' for name, value in shown.items())})"


class Session:
    def __init__(self, config: Config, connect: Callable[..., Any] = api.connect) -> None:
        self.config = config
        self._connect = connect
        self.proxy: Any = None
        self.recorder = Recorder(config.record)

    def factory_class(self) -> type[VNCDoToolFactory]:
        config = self.config
        return type("MCPFactory", (VNCDoToolFactory,), {
            "max_size": config.max_size,
            "tls_ca_certs": config.tls_ca_cert,
            "tls_allow_unverified": config.tls_insecure_skip_verify,
        })

    def client(self) -> Any:
        if self.proxy is None:
            proxy = self._connect(
                self.config.server,
                self.config.password,
                self.factory_class(),
                timeout=self.config.timeout or None,
                username=self.config.username,
                cursor=CursorMode.OMIT,
            )
            proxy.refreshScreen(False)
            self.proxy = proxy
        return self.proxy

    def forget(self) -> None:
        self.proxy = None

    def wait_for_quiet(self, seconds: float, native: tuple[int, int, int, int] | None = None) -> None:
        client = self.client()
        limit = seconds + self.config.timeout if self.config.timeout else None
        client.timeout = limit + PROXY_MARGIN if limit is not None else None
        try:
            if native:
                client.stableRegion(seconds, *native, timeout=limit)
            else:
                client.stableScreen(seconds, timeout=limit)
        finally:
            client.timeout = self.config.timeout or None

    def native_region(self, region: list[int] | None) -> tuple[int, int, int, int] | None:
        if region is None:
            return None
        if len(region) != 4:
            raise UsageError(f"region takes [x, y, width, height], not {region}")
        return self.client().regionToNative(*region)

    def shot(self, region: list[int] | None = None) -> Shot:
        client = self.client()
        native = self.native_region(region)
        client.refreshScreen(False)
        image = client.renderRegion(*native) if native else client.renderScreen()
        return self.encode(client.scaleImage(image))

    def encode(self, image: Any) -> Shot:
        out = io.BytesIO()
        image.save(out, format="PNG")
        return Shot(out.getvalue(), image.width, image.height, self.client().scale)

    def after_action(self, tokens: list[object], settle: float, screenshot: bool) -> Acted:
        settled = True
        if settle > 0:
            try:
                self.wait_for_quiet(settle)
            except TimeoutError:
                settled = False
        self.recorder.acted(*tokens, settle=settle if settled else 0)
        if screenshot:
            shot = self.shot()
            shot.settled = settled
            return shot
        return None if settled else {"settled": False}

    def position(self) -> tuple[int, int]:
        protocol = self.client().protocol
        return protocol.x, protocol.y

    def move(self, x: int, y: int) -> dict[str, int]:
        client = self.client()
        client.mouseMove(*client.toNative(x, y))
        self.recorder.acted("move", *self.position(), settle=0)
        sx, sy = client.toScaled(*self.position())
        return {"x": sx, "y": sy}

    def click(self, x: int, y: int, button: int, count: int, settle: float, screenshot: bool) -> Acted:
        if count not in (1, 2, 3):
            raise UsageError(f"count takes 1, 2 or 3 clicks, not {count}")
        client = self.client()
        client.mouseMove(*client.toNative(x, y))
        for _ in range(count):
            client.mousePress(button)
        tokens: list[object] = ["dclick" if count == 2 else "click", button, *self.position()]
        if count == 3:
            self.recorder.write("dclick", button, *self.position())
        return self.after_action(tokens, settle, screenshot)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: int, settle: float, screenshot: bool) -> Acted:
        client = self.client()
        (nx1, ny1), (nx2, ny2) = client.toNative(x1, y1), client.toNative(x2, y2)
        client.mouseMove(nx1, ny1)
        client.mouseDown(button)
        for step in range(1, DRAG_STEPS + 1):
            client.pause(DRAG_STEP_PAUSE)
            client.mouseMove(nx1 + (nx2 - nx1) * step // DRAG_STEPS, ny1 + (ny2 - ny1) * step // DRAG_STEPS)
        client.mouseUp(button)
        self.recorder.write("mousedown", button, nx1, ny1)
        self.recorder.write("drag", nx2, ny2)
        return self.after_action(["mouseup", button, nx2, ny2], settle, screenshot)

    def scroll(self, x: int, y: int, direction: str, amount: int, settle: float, screenshot: bool) -> Acted:
        if direction not in SCROLL_BUTTONS:
            raise UsageError(f"direction takes {', '.join(SCROLL_BUTTONS)}, not {direction!r}")
        if amount < 1:
            raise UsageError(f"amount takes 1 or more notches, not {amount}")
        client = self.client()
        client.mouseMove(*client.toNative(x, y))
        client.mouseScroll(direction, amount)
        return self.after_action(["scroll", direction, amount, *self.position()], settle, screenshot)

    def type_text(self, text: str, settle: float, screenshot: bool) -> Acted:
        client = self.client()
        for char in text:
            if char != "\r":
                client.keyPress(TYPED_KEY_NAMES.get(char, char))
        return self.after_action(["type", text], settle, screenshot)

    def key(self, combo: str, settle: float, screenshot: bool) -> Acted:
        self.client().keyPress(combo)
        return self.after_action(["key", combo], settle, screenshot)

    def wait_stable(self, seconds: float, region: list[int] | None) -> Shot:
        native = self.native_region(region)
        self.wait_for_quiet(seconds, native)
        if native:
            self.recorder.write("rstable", f"{seconds:g}", *native)
        else:
            self.recorder.write("stable", f"{seconds:g}")
        return self.shot(region)

    def resize(self, width: int, height: int) -> dict[str, Any]:
        client = self.client()
        client.resizeScreen(width, height)
        self.recorder.acted("resize", width, height)
        return {"width": client.protocol.width, "height": client.protocol.height, "scale": client.scale}

    def info(self) -> dict[str, Any]:
        client = self.client()
        protocol = client.protocol
        x, y = client.toScaled(protocol.x, protocol.y)
        return {
            "name": protocol.name.decode("utf-8", "replace"),
            "width": protocol.width,
            "height": protocol.height,
            "scale": client.scale,
            "pointer": {"x": x, "y": y},
            "encodings": sorted(getattr(e, "name", str(e)).lower() for e in protocol.negotiated_encodings),
            "pixel_format": str(protocol.pixel_format),
        }

    def checkpoint(self, name: str, region: list[int] | None) -> Shot:
        if not is_checkpoint_name(name):
            raise UsageError(f"checkpoint takes a name of letters, digits, '_', '.' and '-', not a path: {name!r}")
        if self.config.record is None:
            raise UsageError("checkpoint saves NAME.png beside the script: start vncdo-mcp with --record FILE")
        client = self.client()
        native = self.native_region(region)
        self.wait_for_quiet(SETTLE, native)
        image = client.renderRegion(*native) if native else client.renderScreen()
        path = self.recorder.reference_path(name)
        image.save(path)
        if native:
            self.recorder.write("rexpect", path, native[0], native[1])
        else:
            self.recorder.write("expect", path)
        return self.encode(client.scaleImage(image))

    def export_script(self) -> str:
        return self.recorder.text()


def build_server(session: Session) -> Any:
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vncdo-mcp")
    server = MCPServer("vncdotool", instructions=INSTRUCTIONS)

    def result(value: Any) -> CallToolResult:
        content: list[Any] = []
        if isinstance(value, Shot):
            content.append(ImageContent(
                type="image", data=base64.b64encode(value.png).decode(), mime_type="image/png"
            ))
            summary: dict[str, Any] = {"width": value.width, "height": value.height, "scale": value.scale}
            if value.settled is not None:
                summary["settled"] = value.settled
            value = summary
        if isinstance(value, str):
            content.append(TextContent(type="text", text=value))
        elif value is not None:
            content.append(TextContent(type="text", text=json.dumps(value)))
        return CallToolResult(content=content)

    async def call(tool: str, arguments: dict[str, Any], fn: Callable[[], Any]) -> CallToolResult:
        try:
            value = await asyncio.get_running_loop().run_in_executor(worker, fn)
        except Exception as exc:
            kind = error_kind(exc)
            if kind in RECONNECT_AFTER:
                session.forget()
            error = {"kind": kind.name, "message": str(exc) or type(exc).__name__,
                     "command": describe_call(tool, arguments)}
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(error))], is_error=True)
        return result(value)

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        return server.tool(description=DESCRIPTIONS[fn.__name__], structured_output=False)(fn)

    @tool
    async def screenshot(region: list[int] | None = None) -> CallToolResult:
        return await call("screenshot", {"region": region}, lambda: session.shot(region))

    @tool
    async def click(
        x: int, y: int, button: int = 1, count: int = 1, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("click", {"x": x, "y": y, "button": button, "count": count},
                          lambda: session.click(x, y, button, count, settle, screenshot))

    @tool
    async def move(x: int, y: int) -> CallToolResult:
        return await call("move", {"x": x, "y": y}, lambda: session.move(x, y))

    @tool
    async def drag(
        x1: int, y1: int, x2: int, y2: int, button: int = 1, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button},
                          lambda: session.drag(x1, y1, x2, y2, button, settle, screenshot))

    @tool
    async def scroll(
        x: int, y: int, direction: str, amount: int = 3, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("scroll", {"x": x, "y": y, "direction": direction, "amount": amount},
                          lambda: session.scroll(x, y, direction, amount, settle, screenshot))

    @tool
    async def type_text(text: str, screenshot: bool = True, settle: float = SETTLE) -> CallToolResult:
        return await call("type_text", {"text": text}, lambda: session.type_text(text, settle, screenshot))

    @tool
    async def key(combo: str, screenshot: bool = True, settle: float = SETTLE) -> CallToolResult:
        return await call("key", {"combo": combo}, lambda: session.key(combo, settle, screenshot))

    @tool
    async def wait_stable(seconds: float = 1.0, region: list[int] | None = None) -> CallToolResult:
        return await call("wait_stable", {"seconds": seconds, "region": region},
                          lambda: session.wait_stable(seconds, region))

    @tool
    async def resize(width: int, height: int) -> CallToolResult:
        return await call("resize", {"width": width, "height": height}, lambda: session.resize(width, height))

    @tool
    async def info() -> CallToolResult:
        return await call("info", {}, session.info)

    @tool
    async def checkpoint(name: str, region: list[int] | None = None) -> CallToolResult:
        return await call("checkpoint", {"name": name, "region": region}, lambda: session.checkpoint(name, region))

    @tool
    async def export_script() -> CallToolResult:
        return await call("export_script", {}, session.export_script)

    return server


def parse_max_size(text: str) -> tuple[int, int] | None:
    return None if text.lower() == "none" else parse_size(text)


def parse_args(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        prog="vncdo-mcp",
        description="MCP server over stdio that sees and drives one VNC server",
    )
    parser.add_argument("-s", "--server", default=os.environ.get("VNCDOTOOL_SERVER", "127.0.0.1"),
                        help="VNC server, in any form vncdo -s takes [%(default)s]")
    parser.add_argument("-p", "--password", default=os.environ.get("VNCDOTOOL_PASSWORD"),
                        help="password; prefer VNCDOTOOL_PASSWORD, which stays out of ps")
    parser.add_argument("-u", "--username", default=os.environ.get("VNCDOTOOL_USERNAME"))
    parser.add_argument("-t", "--timeout", type=float, default=float(os.environ.get("VNCDOTOOL_TIMEOUT", 60)),
                        help="give up on any one wait on the server after SECONDS; 0 waits forever [%(default)g]")
    parser.add_argument("--max-size", type=parse_max_size, default=DEFAULT_MAX_SIZE, metavar="WxH",
                        help="shrink screenshots to fit W x H and read coordinates in that space, or none "
                        "[1920x1080]")
    parser.add_argument("--record", metavar="FILE",
                        help="append each tool call to the .vdo script FILE; enables checkpoint")
    parser.add_argument("--tls-ca-cert", metavar="FILE")
    parser.add_argument("--tls-insecure-skip-verify", action="store_true")
    options = parser.parse_args(argv)
    if options.timeout < 0:
        parser.error(f"--timeout takes 0 or more seconds, not {options.timeout:g}")
    return Config(
        server=options.server,
        password=options.password,
        username=options.username,
        timeout=options.timeout,
        max_size=options.max_size,
        tls_ca_cert=options.tls_ca_cert,
        tls_insecure_skip_verify=options.tls_insecure_skip_verify,
        record=options.record,
    )


def main(argv: list[str] | None = None) -> None:
    if not HAVE_MCP:
        sys.exit("vncdo-mcp needs the MCP SDK: pip install 'vncdotool[mcp]'")
    config = parse_args(argv)
    try:
        build_server(Session(config)).run("stdio")
    finally:
        api.shutdown()
