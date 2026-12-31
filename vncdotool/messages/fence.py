from __future__ import annotations

from struct import unpack
from typing import TYPE_CHECKING, Generator

from ..const import FenceFlags, MsgS2C
from .base import MessageHandler

if TYPE_CHECKING:
    from ..rfb import RFBClient


class ServerFenceHandler(MessageHandler):
    MESSAGE = MsgS2C.SERVER_FENCE

    def handle(self, client: RFBClient) -> Generator[int, bytes, None]:
        flags, length = unpack("!xxxIB", (yield 8))
        payload = yield length
        if flags & FenceFlags.REQUEST:
            # Masking, not clearing REQUEST alone, is what lets the server
            # learn which flags this client understands.
            known = FenceFlags.BLOCK_BEFORE | FenceFlags.BLOCK_AFTER | FenceFlags.SYNC_NEXT
            client.clientFence(FenceFlags(flags) & known, payload)
