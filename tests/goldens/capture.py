"""Capture a golden fixture from a running fleet server.

`make goldens` writes the committed fixtures with this.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image

from tests.functional.utils import (
    HOST,
    SCENE_SERVERS,
    VNCDO,
    VNCServer,
    start_vnclog,
    terminate,
    vnclog_can_reach,
)
from tests.goldens import distill, scenes
from vncdotool import decoders, imagematch, pixelformat
from vncdotool.command import LOSSY_BLUR

FIXTURE_ROOT = Path(__file__).resolve().parent.parent / "unit" / "fixtures" / "goldens"
SCENE_VDO = Path(__file__).resolve().parent / "scene.vdo"
PROXY_PORT = 5999
CAPTURE_DEADLINE = 60.0
SCENE_DEADLINE = 30.0

JPEG_FUZZ = 64
JPEG_FUZZ_MARGIN = 4

PROXYABLE = {server.name: server for server in SCENE_SERVERS if vnclog_can_reach(server)}


def _measured_fuzz(steps: list[distill.Step]) -> int:
    worst = max(
        imagematch.worst_delta(
            step.screen, Image.open(scenes.OUT_DIR / f"{step.key}.png"), LOSSY_BLUR
        )
        for step in steps
    )
    return math.ceil(worst) + JPEG_FUZZ_MARGIN


def fixture_name(server: VNCServer, encoding: str, pixel_format: str) -> str:
    return f"{server.name}-{encoding}-{pixel_format}"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--server",
        choices=sorted(PROXYABLE),
        default="tigervnc",
        help="fleet server to capture from [%(default)s]",
    )
    parser.add_argument(
        "--pixel-format",
        choices=sorted(pixelformat.PIXEL_FORMATS),
        required=True,
        help="format the capturing client asks the server for",
    )
    parser.add_argument(
        "--encoding",
        choices=sorted(decoders.ENCODING_NAMES),
        default="raw",
        help="encoding to offer the server, forcing it off Raw [raw]",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        help="offer this JPEG Quality Level, 0 (low) to 9 (high)",
    )
    parser.add_argument(
        "--name",
        help="fixture directory name [tigervnc-ENCODING-PIXEL_FORMAT]",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=FIXTURE_ROOT,
        help="write the fixture directory under here [%(default)s]",
    )
    parser.add_argument(
        "--proxy-port",
        type=int,
        default=PROXY_PORT,
        help="port the recording vnclog listens on [%(default)s]",
    )
    args = parser.parse_args(argv)
    lossy = args.jpeg_quality is not None
    server = PROXYABLE[args.server]
    name = args.name or fixture_name(server, args.encoding, args.pixel_format)

    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "capture.zip"
        proxy = start_vnclog(server, args.proxy_port, "--capture-raw", str(archive))

        # scene.vdo waits on `expect scenes/<key>.png`, named relative to
        # itself, so the driver runs from the directory holding both.
        try:
            with proxy.stdout, proxy.stderr:
                subprocess.run(
                    [VNCDO, "--timeout", str(SCENE_DEADLINE), "--encodings", args.encoding,
                     "--pixel-format", args.pixel_format]
                    + (
                        [
                            "--jpeg-quality", str(args.jpeg_quality),
                            "--fuzz", str(JPEG_FUZZ),
                        ] if lossy else []
                    )
                    + list(server.extra_args)
                    + ["-s", f"{HOST}::{args.proxy_port}", SCENE_VDO.name],
                    check=True, timeout=CAPTURE_DEADLINE, cwd=SCENE_VDO.parent,
                )  # fmt: skip
                proxy.wait(timeout=CAPTURE_DEADLINE)
        finally:
            terminate(proxy)

        with zipfile.ZipFile(archive) as zipped:
            s2c = zipped.read("s2c.bin")
            meta = zipped.read("meta.json").decode()

        init, steps = distill.split(s2c, args.pixel_format, args.jpeg_quality)
        if not steps:
            raise SystemExit("capture holds no framebuffer updates; the stream desynced")
        for step in steps:
            if step.key is None:
                raise SystemExit(f"step {step.index} carries no keysym patch; capture is unusable")

        directory = args.output_dir / name
        if directory.exists():
            shutil.rmtree(directory)
        conditions = {
            "server": server.name,
            "encoding": args.encoding,
            "pixel_format": args.pixel_format,
            "meta": json.loads(meta),
            "geometry": list(scenes.SIZE),
            "tolerance_kind": "jpeg-lossy" if lossy else "format-quantization",
        }
        if lossy:
            conditions["jpeg_quality"] = args.jpeg_quality
            conditions["fuzz"] = _measured_fuzz(steps)
            conditions["blur"] = LOSSY_BLUR
        else:
            conditions["tolerance"] = list(
                pixelformat.channel_tolerance(pixelformat.PIXEL_FORMATS[args.pixel_format])
            )
        distill.write_fixture(directory, init, steps, conditions)

        print(f"wrote {directory} ({len(steps)} steps)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
