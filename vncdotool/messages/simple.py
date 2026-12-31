from __future__ import annotations

import logging
from struct import unpack
from typing import Generator

from ..const import MsgS2C
from .base import MessageClient, MessageHandler

log = logging.getLogger(__name__)


class BellHandler(MessageHandler):
    MESSAGE = MsgS2C.BELL

    def handle(self, client: MessageClient) -> Generator[int, bytes, None]:
        client.bell()
        return
        yield  # pragma: no cover -- unreachable; keeps this a generator function


class KasmVNCUserHandler(MessageHandler):
    def __init__(self, action: str) -> None:
        self.action = action

    def handle(self, client: MessageClient) -> Generator[int, bytes, None]:
        (length,) = unpack("!I", (yield 4))
        client.requirePayload(length)
        username = yield length
        log.info("user %r %s", username.decode("utf-8", "replace"), self.action)
