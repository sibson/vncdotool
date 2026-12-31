from __future__ import annotations

from typing import Dict, Type

from ..const import MsgS2C
from .base import MessageHandler
from .clipboard import ServerCutTextHandler
from .colourmap import SetColourMapEntriesHandler
from .fence import ServerFenceHandler
from .kasmvnc import UserJoinedHandler, UserLeftHandler
from .simple import BellHandler

HANDLERS: Dict[MsgS2C, Type[MessageHandler]] = {
    cls.MESSAGE: cls
    for cls in (
        SetColourMapEntriesHandler,
        BellHandler,
        ServerCutTextHandler,
        ServerFenceHandler,
    )
}

KASMVNC_HANDLERS: Dict[MsgS2C, Type[MessageHandler]] = {
    cls.MESSAGE: cls for cls in (UserJoinedHandler, UserLeftHandler)
}


def for_connection(
    handlers: Dict[MsgS2C, Type[MessageHandler]] = HANDLERS,
) -> Dict[int, MessageHandler]:
    return {message: cls() for message, cls in handlers.items()}


__all__ = [
    "HANDLERS",
    "KASMVNC_HANDLERS",
    "MessageHandler",
    "for_connection",
]
