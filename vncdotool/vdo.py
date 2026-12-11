from __future__ import annotations

import os
import re
import shlex
from typing import IO

SETTLE = 0.5
CHECKPOINT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def is_checkpoint_name(name: str) -> bool:
    return CHECKPOINT_NAME.fullmatch(name) is not None


def vdo_line(*tokens: object) -> str:
    return shlex.join(str(token) for token in tokens) + "\n"


class Recorder:
    def __init__(self, path: str | None, settle: float = SETTLE) -> None:
        self.path = path
        self.settle = settle
        self.lines: list[str] = []
        self._file: IO[str] | None = open(path, "a") if path is not None else None

    def write(self, *tokens: object) -> None:
        line = vdo_line(*tokens)
        self.lines.append(line)
        if self._file is not None:
            self._file.write(line)
            self._file.flush()

    def acted(self, *tokens: object, settle: float | None = None) -> None:
        self.write(*tokens)
        settle = self.settle if settle is None else settle
        if settle > 0:
            self.write("stable", f"{settle:g}")

    def text(self) -> str:
        return "".join(self.lines)

    def reference_path(self, name: str) -> str:
        if self.path is None:
            raise ValueError("a checkpoint is saved beside the script, and nothing is being recorded to a file")
        return os.path.join(os.path.dirname(self.path), f"{name}.png")

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
