from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Union

from twisted.internet import reactor
from twisted.internet.interfaces import IReactorThreads

from . import api
from .client import (
    DIALECTS,
    SCROLL_BUTTONS,
    ConnectionLostError,
    RegionError,
    ScaleDown,
    VNCDoToolFactory,
    apply_dialect,
    apply_scale_down,
)
from .command import AUTO_SCALE_BOX, EXIT_STATUS_FOR_ERROR, TYPED_KEY_NAMES, ExitStatus, parse_scale_down
from .cursor import CursorMode

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.types import CallToolResult, ImageContent, TextContent
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False

SETTLE = 0.5
DRAG_STEPS = 10
DRAG_STEP_PAUSE = 0.02
PROXY_MARGIN = 5.0
RECONNECT_AFTER = frozenset({
    ExitStatus.CONNECTION_FAILED,
    ExitStatus.CONNECTION_LOST,
    ExitStatus.AUTHENTICATION_FAILED,
    ExitStatus.PROTOCOL_ERROR,
})

INSTRUCTIONS = (
    "Drives one machine over VNC. Acting tools return a screenshot taken once the screen has gone "
    "`settle` seconds without changing; pass screenshot=false to batch actions and take one "
    "screenshot at the end. Coordinates are in the screenshot's pixels. Each tool that acts returns `vdo`, "
    "the step as a line of a vncdo script that replays it."
)

DESCRIPTIONS = {
    "screenshot": "The screen, or the [x, y, width, height] region of it, as a PNG, with its size and scale factor. "
                  "save writes it as a .png reference under the server's --output-dir and returns the expect line.",
    "click": "Click mouse button (1 left, 2 middle, 3 right) count times at x, y.",
    "move": "Move the pointer to x, y without clicking.",
    "drag": "Press button at x1, y1, move to x2, y2 and release it there.",
    "scroll": "Turn the mouse wheel amount notches up, down, left or right at x, y.",
    "type_text": "Type text as keypresses; a newline presses Enter and a tab Tab.",
    "key": "Press a key or combination: enter, tab, esc, f5, ctrl-c, ctrl-alt-del.",
    "wait_stable": "Wait until the screen, or the region, has gone seconds without changing; then screenshot it.",
    "resize": "Ask the server to make its desktop width x height, in its own pixels.",
    "info": "Desktop name, native size, screenshot scale factor, pointer position, encodings and pixel format.",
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
    scale_down: ScaleDown = AUTO_SCALE_BOX
    tls_ca_cert: str | None = None
    tls_insecure_skip_verify: bool = False
    dialect: str = "standard"
    force_caps: bool = False
    output_dir: str | None = None


@dataclass
class Shot:
    png: bytes
    width: int
    height: int
    scale_factor: int
    settled: bool | None = None
    saved: str | None = None


def error_kind(exc: BaseException) -> ExitStatus:
    if isinstance(exc, (UsageError, RegionError)):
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


def check_region(region: list[int] | None) -> None:
    if region is not None and len(region) != 4:
        raise UsageError(f"region takes [x, y, width, height], not {region}")


def check_button(button: int) -> None:
    if button not in (1, 2, 3):
        raise UsageError(f"button takes 1 (left), 2 (middle) or 3 (right), not {button}; scroll turns the wheel")


def vdo_line(*commands: list[Any]) -> str:
    return " ".join(
        shlex.join(format(word, "g") if isinstance(word, float) else str(word) for word in command)
        for command in commands
    )


def unsettled(value: Any) -> bool:
    return (value.settled if isinstance(value, Shot) else value) is False or value == {"settled": False}


def click_script(x: int, y: int, button: int, count: int) -> list[list[Any]]:
    script: list[list[Any]] = [["dclick" if count > 1 else "click", button, x, y]]
    if count == 3:
        script.append(["click", button])
    return script


def drag_script(x1: int, y1: int, x2: int, y2: int, button: int) -> list[list[Any]]:
    script: list[list[Any]] = [["move", x1, y1], ["mousedown", button]]
    for step in range(1, DRAG_STEPS + 1):
        script.append(["pause", DRAG_STEP_PAUSE])
        script.append(["move", x1 + (x2 - x1) * step // DRAG_STEPS, y1 + (y2 - y1) * step // DRAG_STEPS])
    script.append(["mouseup", button])
    return script


class MCPFactory(VNCDoToolFactory):
    lost = False

    def clientConnectionLost(self, connector: Any, reason: Any) -> None:
        self.lost = True
        super().clientConnectionLost(connector, reason)


def drop(proxy: Any) -> None:
    def lose(protocol: Any) -> Any:
        protocol.transport.loseConnection()
        return protocol

    if proxy.protocol is not None:
        IReactorThreads(reactor).callFromThread(proxy.protocol.transport.loseConnection)
    else:
        IReactorThreads(reactor).callFromThread(proxy.factory.deferred.addCallback, lose)


class Session:
    def __init__(self, config: Config, connect: Callable[..., Any] = api.connect) -> None:
        self.config = config
        self._connect = connect
        self.proxy: Any = None

    def factory_class(self) -> type[VNCDoToolFactory]:
        config = self.config
        factory = type("MCPSessionFactory", (MCPFactory,), {
            "tls_ca_certs": config.tls_ca_cert,
            "tls_allow_unverified": config.tls_insecure_skip_verify,
            "force_caps": config.force_caps,
        })
        apply_dialect(factory, config.dialect)
        apply_scale_down(factory, config.scale_down)
        return factory

    def client(self) -> Any:
        if self.proxy is not None and self.proxy.factory.lost:
            self.forget()
        if self.proxy is None:
            proxy = self._connect(
                self.config.server,
                self.config.password,
                self.factory_class(),
                timeout=self.proxy_timeout(0),
                username=self.config.username,
                cursor=CursorMode.OMIT,
            )
            self.proxy = proxy
            proxy.pause(0)
        return self.proxy

    def proxy_timeout(self, window: float) -> float | None:
        return window + self.config.timeout + PROXY_MARGIN if self.config.timeout else None

    def forget(self) -> None:
        proxy, self.proxy = self.proxy, None
        if proxy is not None:
            drop(proxy)

    def wait_for_quiet(self, seconds: float, region: list[int] | None = None) -> None:
        check_region(region)
        client = self.client()
        client.timeout = self.proxy_timeout(seconds)
        try:
            if region:
                client.stableRegion(seconds, *region, timeout=self.config.timeout or None)
            else:
                client.stableScreen(seconds, timeout=self.config.timeout or None)
        finally:
            client.timeout = self.proxy_timeout(0)

    def save_path(self, name: str) -> Path:
        if self.config.output_dir is None:
            raise UsageError("save needs vncdo-mcp started with --output-dir DIR")
        root = Path(self.config.output_dir).resolve()
        path = (root / name).resolve()
        if path == root or not path.is_relative_to(root):
            raise UsageError(f"save takes a path inside --output-dir {self.config.output_dir}, not {name!r}")
        if path.suffix.lower() != ".png":
            raise UsageError(f"save writes a PNG, the only format that carries the scale factor expect reads; "
                             f"name it .png, not {name!r}")
        return path

    def shot(self, region: list[int] | None = None, save: str | None = None) -> Shot:
        check_region(region)
        path = None if save is None else self.save_path(save)
        client = self.client()
        out = io.BytesIO()
        out.name = "screenshot.png"
        if region:
            client.captureRegion(out, *region, timeout=self.config.timeout or None)
        else:
            client.captureScreen(out, timeout=self.config.timeout or None)
        width, height = client.captured_size
        shot = Shot(out.getvalue(), width, height, client.scale_factor)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(shot.png)
            shot.saved = str(path)
        return shot

    def after_action(self, settle: float, screenshot: bool) -> Acted:
        settled = True
        if settle > 0:
            try:
                self.wait_for_quiet(settle)
            except api.ProxyTimeoutError:
                raise
            except TimeoutError:
                settled = False
        if screenshot:
            shot = self.shot()
            shot.settled = settled
            return shot
        return None if settled else {"settled": False}

    def on_screen(self, client: Any, *points: tuple[int, int]) -> None:
        width = client.protocol.width // client.scale_factor
        height = client.protocol.height // client.scale_factor
        for x, y in points:
            if not (0 <= x < width and 0 <= y < height):
                raise UsageError(f"({x}, {y}) is not on the {width}x{height} screen")

    def move(self, x: int, y: int) -> dict[str, int]:
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        sx, sy = client.pointer
        return {"x": sx, "y": sy}

    def click(self, x: int, y: int, button: int, count: int, settle: float, screenshot: bool) -> Acted:
        check_button(button)
        if count not in (1, 2, 3):
            raise UsageError(f"count takes 1, 2 or 3 clicks, not {count}")
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        for _ in range(count):
            client.mousePress(button)
        return self.after_action(settle, screenshot)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: int, settle: float, screenshot: bool) -> Acted:
        check_button(button)
        client = self.client()
        self.on_screen(client, (x1, y1), (x2, y2))
        client.mouseMove(x1, y1)
        client.mouseDown(button)
        for step in range(1, DRAG_STEPS + 1):
            client.pause(DRAG_STEP_PAUSE)
            client.mouseMove(x1 + (x2 - x1) * step // DRAG_STEPS, y1 + (y2 - y1) * step // DRAG_STEPS)
        client.mouseUp(button)
        return self.after_action(settle, screenshot)

    def scroll(self, x: int, y: int, direction: str, amount: int, settle: float, screenshot: bool) -> Acted:
        if direction not in SCROLL_BUTTONS:
            raise UsageError(f"direction takes {', '.join(SCROLL_BUTTONS)}, not {direction!r}")
        if amount < 1:
            raise UsageError(f"amount takes 1 or more notches, not {amount}")
        client = self.client()
        self.on_screen(client, (x, y))
        client.mouseMove(x, y)
        client.mouseScroll(direction, amount)
        return self.after_action(settle, screenshot)

    def type_text(self, text: str, settle: float, screenshot: bool) -> Acted:
        client = self.client()
        for char in text:
            if char != "\r":
                client.keyPress(TYPED_KEY_NAMES.get(char, char))
        return self.after_action(settle, screenshot)

    def key(self, combo: str, settle: float, screenshot: bool) -> Acted:
        self.client().keyPress(combo)
        return self.after_action(settle, screenshot)

    def wait_stable(self, seconds: float, region: list[int] | None) -> Shot:
        self.wait_for_quiet(seconds, region)
        return self.shot(region)

    def resize(self, width: int, height: int) -> dict[str, Any]:
        client = self.client()
        client.resizeScreen(width, height, timeout=self.config.timeout or None)
        protocol = client.protocol
        return {"width": protocol.width, "height": protocol.height, "scale_factor": client.scale_factor}

    def info(self) -> dict[str, Any]:
        client = self.client()
        protocol = client.protocol
        x, y = client.pointer
        return {
            "name": protocol.name.decode("utf-8", "replace"),
            "width": protocol.width,
            "height": protocol.height,
            "scale_factor": client.scale_factor,
            "pointer": {"x": x, "y": y},
            "encodings": sorted(getattr(e, "name", str(e)).lower() for e in protocol.negotiated_encodings),
            "pixel_format": str(protocol.pixel_format),
        }


def build_server(session: Session) -> Any:
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vncdo-mcp")
    server = MCPServer("vncdotool", instructions=INSTRUCTIONS)

    def result(value: Any, script: list[list[Any]], settle: float) -> CallToolResult:
        content: list[Any] = []
        summary = value
        if isinstance(value, Shot):
            content.append(ImageContent(
                type="image", data=base64.b64encode(value.png).decode(), mime_type="image/png"
            ))
            summary = {"width": value.width, "height": value.height, "scale_factor": value.scale_factor}
            if value.settled is not None:
                summary["settled"] = value.settled
            if value.saved is not None:
                summary["saved"] = value.saved
        if script:
            if settle > 0 and not unsettled(value):
                script = [*script, ["stable", settle]]
            summary = {**(summary or {}), "vdo": vdo_line(*script)}
        if summary is not None:
            content.append(TextContent(type="text", text=json.dumps(summary)))
        return CallToolResult(content=content)

    async def call(
        tool: str,
        arguments: dict[str, Any],
        fn: Callable[[], Any],
        script: list[list[Any]] | None = None,
        settle: float = 0,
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
            kind = error_kind(exc)
            error = {"kind": kind.name, "message": str(exc) or type(exc).__name__,
                     "command": describe_call(tool, arguments)}
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(error))], is_error=True)
        return result(value, script or [], settle)

    def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
        return server.tool(description=DESCRIPTIONS[fn.__name__], structured_output=False)(fn)

    @tool
    async def screenshot(region: list[int] | None = None, save: str | None = None) -> CallToolResult:
        script = None
        if save is not None:
            script = [["rexpect", save, *region[:2]] if region else ["expect", save]]
        arguments = {"region": region} if save is None else {"region": region, "save": save}
        return await call("screenshot", arguments, lambda: session.shot(region, save), script)

    @tool
    async def click(
        x: int, y: int, button: int = 1, count: int = 1, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("click", {"x": x, "y": y, "button": button, "count": count},
                          lambda: session.click(x, y, button, count, settle, screenshot),
                          click_script(x, y, button, count), settle)

    @tool
    async def move(x: int, y: int) -> CallToolResult:
        return await call("move", {"x": x, "y": y}, lambda: session.move(x, y), [["move", x, y]])

    @tool
    async def drag(
        x1: int, y1: int, x2: int, y2: int, button: int = 1, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button},
                          lambda: session.drag(x1, y1, x2, y2, button, settle, screenshot),
                          drag_script(x1, y1, x2, y2, button), settle)

    @tool
    async def scroll(
        x: int, y: int, direction: str, amount: int = 3, screenshot: bool = True, settle: float = SETTLE
    ) -> CallToolResult:
        return await call("scroll", {"x": x, "y": y, "direction": direction, "amount": amount},
                          lambda: session.scroll(x, y, direction, amount, settle, screenshot),
                          [["scroll", direction, amount, x, y]], settle)

    @tool
    async def type_text(text: str, screenshot: bool = True, settle: float = SETTLE) -> CallToolResult:
        return await call("type_text", {"text": text}, lambda: session.type_text(text, settle, screenshot),
                          [["type", text.replace("\r", "")]], settle)

    @tool
    async def key(combo: str, screenshot: bool = True, settle: float = SETTLE) -> CallToolResult:
        return await call("key", {"combo": combo}, lambda: session.key(combo, settle, screenshot),
                          [["key", combo]], settle)

    @tool
    async def wait_stable(seconds: float = 1.0, region: list[int] | None = None) -> CallToolResult:
        script = [["rstable", seconds, *region] if region else ["stable", seconds]]
        return await call("wait_stable", {"seconds": seconds, "region": region},
                          lambda: session.wait_stable(seconds, region), script)

    @tool
    async def resize(width: int, height: int) -> CallToolResult:
        return await call("resize", {"width": width, "height": height}, lambda: session.resize(width, height),
                          [["resize", width, height]])

    @tool
    async def info() -> CallToolResult:
        return await call("info", {}, session.info)

    return server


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
    parser.add_argument("-t", "--timeout", type=float, default=os.environ.get("VNCDOTOOL_TIMEOUT", "60"),
                        help="give up on any one wait on the server after SECONDS; 0 waits forever [%(default)s]")
    parser.add_argument("--scale-down", type=parse_scale_down, default=AUTO_SCALE_BOX, metavar="auto|WxH|N",
                        help="shrink screenshots by a whole scale factor N, the smallest that fits W x H "
                        "(auto is 1920x1080) or the one given, and read coordinates in that space; "
                        "1 is native [auto]")
    parser.add_argument("--tls-ca-cert", metavar="FILE")
    parser.add_argument("--tls-insecure-skip-verify", action="store_true")
    parser.add_argument("--dialect", choices=sorted(DIALECTS), default="standard",
                        help="speak the RFB variant used by this server [%(default)s]")
    parser.add_argument("--force-caps", action="store_true",
                        help="for non-compliant servers, send shift-LETTER, ensures capitalization works")
    parser.add_argument("--output-dir", metavar="DIR",
                        help="let screenshot save reference images, at paths inside DIR; without it nothing is written")
    options = parser.parse_args(argv)
    if options.timeout < 0:
        parser.error(f"--timeout takes 0 or more seconds, not {options.timeout:g}")
    return Config(
        server=options.server,
        password=options.password,
        username=options.username,
        timeout=options.timeout,
        scale_down=options.scale_down,
        tls_ca_cert=options.tls_ca_cert,
        tls_insecure_skip_verify=options.tls_insecure_skip_verify,
        dialect=options.dialect,
        force_caps=options.force_caps,
        output_dir=options.output_dir,
    )


def main(argv: list[str] | None = None) -> None:
    if not HAVE_MCP:
        sys.exit("vncdo-mcp needs the MCP SDK: pip install 'vncdotool[mcp]'")
    config = parse_args(argv)
    try:
        build_server(Session(config)).run("stdio")
    finally:
        api.shutdown()
