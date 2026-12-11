from __future__ import annotations

import os
import shlex
from typing import IO

SETTLE = 0.5


def vdo_line(*tokens: object) -> str:
    return shlex.join(str(token) for token in tokens) + "\n"


class Recorder:
    def __init__(self, path: str, settle: float = SETTLE) -> None:
        self.path = path
        self.settle = settle
        self._file: IO[str] = open(path, "a")

    def write(self, *tokens: object) -> None:
        self._file.write(vdo_line(*tokens))
        self._file.flush()

    def acted(self, *tokens: object, settle: float | None = None) -> None:
        self.write(*tokens)
        self.write("stable", f"{self.settle if settle is None else settle:g}")

    def reference_path(self, name: str) -> str:
        return os.path.join(os.path.dirname(self.path), f"{name}.png")

    def close(self) -> None:
        self._file.close()
