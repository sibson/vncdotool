from __future__ import annotations

from struct import unpack
from typing import Generator

from ..const import MsgS2C
from .base import MessageClient, MessageHandler


# KasmVNC sends 253 (user joined) and 254 (user left) to every client, unasked,
# each a U32 length and a username. rfbproto gives those numbers to gii and VMware.
class UserJoinedHandler(MessageHandler):
    MESSAGE = MsgS2C.GII_SERVER_MESSAGE

    def handle(self, client: MessageClient) -> Generator[int, bytes, None]:
        (length,) = unpack("!I", (yield 4))
        client.requirePayload(length)
        yield length


class UserLeftHandler(UserJoinedHandler):
    MESSAGE = MsgS2C.VMWARE_254
