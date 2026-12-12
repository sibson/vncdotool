import os
import sys
import time

from struct import unpack

from vncdotool import api, client, rfb
from vncdotool.const import FenceFlags
from vncdotool.messages import fence

offered: list = []


def stamp(event: str) -> None:
    print(f"{time.time():.3f} {event}", file=sys.stderr, flush=True)


def wrap(cls, name, describe):
    original = getattr(cls, name)

    def wrapper(self, *args, **kwargs):
        stamp(describe(*args, **kwargs))
        return original(self, *args, **kwargs)

    setattr(cls, name, wrapper)


def record_offer(encodings):
    offered[:] = list(encodings)
    return f"send SetEncodings {[int(e) for e in encodings]}"


wrap(rfb.RFBClient, "setEncodings", record_offer)
wrap(rfb.RFBClient, "framebufferUpdateRequest", lambda *a, **k: f"send FramebufferUpdateRequest {a} {k}")
wrap(rfb.RFBClient, "pointerEvent", lambda x, y, buttonmask=0: f"send PointerEvent {x},{y} mask={buttonmask}")
wrap(rfb.RFBClient, "_handleFramebufferUpdate",
     lambda block: f"recv FramebufferUpdate rects={int.from_bytes(block[1:3], 'big')}")
wrap(rfb.RFBClient, "_handleRectangle",
     lambda block: f"recv rect {int.from_bytes(block[0:2], 'big')},{int.from_bytes(block[2:4], 'big')} "
     f"{int.from_bytes(block[4:6], 'big')}x{int.from_bytes(block[6:8], 'big')} "
     f"encoding={int.from_bytes(block[8:12], 'big', signed=True)}")

wrap(rfb.RFBClient, "clientFence",
     lambda flags, payload=b"": f"send ClientFence flags={int(flags):#x} payload={payload.decode()}")
wrap(client.VNCDoToolClient, "updatePointerPos", lambda x, y: f"recv PointerPos {x},{y}")


def stamped_fence(self, vnc):
    flags, length = unpack("!xxxIB", (yield 8))
    payload = yield length
    stamp(f"recv ServerFence flags={flags:#x} payload={payload.decode(errors='replace')}")
    if flags & FenceFlags.REQUEST:
        known = FenceFlags.BLOCK_BEFORE | FenceFlags.BLOCK_AFTER | FenceFlags.SYNC_NEXT
        vnc.clientFence(FenceFlags(flags) & known, payload)


fence.ServerFenceHandler.handle = stamped_fence

CASES = {
    "zrle-noreq": dict(encodings=None, request_at=None, reoffer_at=None, moves_from=0.2, moves_until=8.0),
    "raw-noreq": dict(encodings=[rfb.Encoding.RAW], request_at=None, reoffer_at=None, moves_from=0.2, moves_until=8.0),
    "raw-req": dict(encodings=[rfb.Encoding.RAW], request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0),
    "zrle-req": dict(encodings=None, request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0),
    "late-zrle": dict(encodings=[rfb.Encoding.RAW], request_at=None, reoffer_at=5.0, moves_from=0.2, moves_until=12.0),
    "settled": dict(encodings=None, request_at=[0.0, 11.0], reoffer_at=None, moves_from=6.0, moves_until=16.0),
    "raw-work-zrle": dict(encodings=[rfb.Encoding.RAW], request_at=[0.0, 3.0], reoffer_at=7.0, moves_from=0.2,
                          moves_until=13.0),
    "probe-raw": dict(encodings=[rfb.Encoding.RAW], request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0,
                      cursor="server", probe=True),
    "probe-zrle": dict(encodings=None, request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0,
                       cursor="server", probe=True),
    "pointerpos": dict(encodings=None, request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0,
                       probe=True),
    "dtrace": dict(encodings=[rfb.Encoding.RAW], request_at=[4.0], reoffer_at=None, moves_from=0.2, moves_until=9.0),
    "fence": dict(encodings=None, request_at=[0.0], reoffer_at=None, moves_from=0.2, moves_until=8.0,
                  fence=True),
}


class Factory(client.VNCDoToolFactory):
    pass


def main(case_name: str) -> None:
    case = CASES[case_name]
    Factory.encodings = case["encodings"]
    Factory.fence = bool(case.get("fence"))
    stamp(f"start case={case_name}")
    vnc = api.connect(
        sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1::5900",
        password=os.environ.get("VNCDOTOOL_PASSWORD"),
        username=os.environ.get("VNCDOTOOL_USERNAME"),
        factory_class=Factory,
        timeout=30,
        cursor=case.get("cursor", "none"),
    )
    vnc.mouseMove(50, 50)
    t0 = time.time()
    stamp("t0")

    events = []
    for at in case["request_at"] or []:
        events.append((at, "request"))
    if case["reoffer_at"] is not None:
        events.append((case["reoffer_at"], "reoffer"))
    at, i = case["moves_from"], 0
    while at < case["moves_until"]:
        events.append((at, f"move {100 + 5 * i}"))
        at += 0.1
        i += 1
    events.sort(key=lambda e: e[0])

    for at, what in events:
        delay = t0 + at - time.time()
        if delay > 0:
            time.sleep(delay)
        if what == "request":
            vnc.framebufferUpdateRequest(incremental=False)
        elif what == "reoffer":
            encodings = [e for e in offered if e != rfb.Encoding.RAW]
            vnc.setEncodings([rfb.Encoding.TIGHT, rfb.Encoding.ZRLE, rfb.Encoding.HEXTILE, rfb.Encoding.RAW] + encodings)
        else:
            x = int(what.split()[1])
            vnc.mouseMove(x, 300)
            if case.get("fence"):
                vnc.clientFence(FenceFlags.BLOCK_BEFORE | FenceFlags.REQUEST, str(x).encode())
            if case.get("probe"):
                vnc.framebufferUpdateRequest(incremental=True)

    time.sleep(2)
    vnc.disconnect()
    stamp("disconnected")
    api.shutdown()


if __name__ == "__main__":
    main(sys.argv[1])
