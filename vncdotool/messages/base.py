"""specs/decoder-architecture.md is the design this package mirrors."""

from __future__ import annotations

from typing import ClassVar, Generator, Protocol

from ..const import FenceFlags, MsgS2C


class MessageClient(Protocol):
    def requirePayload(self, length: int) -> None: ...

    def bell(self) -> None: ...

    def copy_text(self, text: str) -> None: ...

    def set_color_map(self, first: int, colors: list[tuple[int, int, int]]) -> None: ...

    def clientFence(self, flags: FenceFlags, payload: bytes = b"") -> None: ...


class MessageHandler:
    """One server-to-client message: RFC 6143 section 7.6."""

    MESSAGE: ClassVar[MsgS2C]

    def handle(self, client: MessageClient) -> Generator[int, bytes, None]:
        """Yield the byte counts this message needs, each satisfied in full.
        The message-type byte has already been read.
        """
        raise NotImplementedError
