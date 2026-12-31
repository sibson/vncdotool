from __future__ import annotations

from typing import TYPE_CHECKING, Generator

from ..const import AuthTypes
from .base import SecurityHandler, security_result

if TYPE_CHECKING:
    from ..rfb import RFBClient


class NoneHandler(SecurityHandler):
    SECURITY_TYPE = AuthTypes.NONE

    def handle(self, client: RFBClient) -> Generator[int, bytes, bool]:
        # rfbproto, security type None: 3.3 and 3.7 pass straight to
        # initialisation; only from 3.8 does a SecurityResult follow.
        if client._version < (3, 8):
            return True
        return (yield from security_result(client))
