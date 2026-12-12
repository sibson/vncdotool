import sys
import time

from vncdotool import client, command, rfb


def stamp(event: str) -> None:
    print(f"{time.time():.3f} {event}", file=sys.stderr, flush=True)


def wrap(cls, name, describe):
    original = getattr(cls, name)

    def wrapper(self, *args, **kwargs):
        stamp(describe(*args, **kwargs))
        return original(self, *args, **kwargs)

    setattr(cls, name, wrapper)


wrap(rfb.RFBClient, "setEncodings", lambda encodings: f"send SetEncodings {[int(e) for e in encodings]}")
wrap(rfb.RFBClient, "framebufferUpdateRequest", lambda *a, **k: f"send FramebufferUpdateRequest {a} {k}")
wrap(rfb.RFBClient, "pointerEvent", lambda x, y, buttonmask=0: f"send PointerEvent {x},{y} mask={buttonmask}")
wrap(rfb.RFBClient, "keyEvent", lambda key, down=True: f"send KeyEvent {int(key)} down={down}")
wrap(rfb.RFBClient, "_handleFramebufferUpdate",
     lambda block: f"recv FramebufferUpdate rects={int.from_bytes(block[1:3], 'big')}")
wrap(rfb.RFBClient, "_handleRectangle",
     lambda block: f"recv rect {int.from_bytes(block[4:6], 'big')}x{int.from_bytes(block[6:8], 'big')} "
     f"encoding={int.from_bytes(block[8:12], 'big', signed=True)}")
wrap(client.VNCDoToolClient, "connectionLost", lambda *a, **k: "connection lost")

stamp("start")
command.vncdo(sys.argv[1:])
