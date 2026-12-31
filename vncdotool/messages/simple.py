from __future__ import annotations

from typing import Generator

from ..const import MsgS2C
from .base import MessageClient, MessageHandler


class BellHandler(MessageHandler):
    MESSAGE = MsgS2C.BELL

    def handle(self, client: MessageClient) -> Generator[int, bytes, None]:
        client.bell()
        return
        yield  # pragma: no cover -- unreachable; keeps this a generator function
