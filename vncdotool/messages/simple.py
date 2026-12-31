from __future__ import annotations

from typing import TYPE_CHECKING, Generator

from ..const import MsgS2C
from .base import MessageHandler

if TYPE_CHECKING:
    from ..rfb import RFBClient


class BellHandler(MessageHandler):
    MESSAGE = MsgS2C.BELL

    def handle(self, client: RFBClient) -> Generator[int, bytes, None]:
        client.bell()
        return
        yield  # pragma: no cover -- unreachable; keeps this a generator function
