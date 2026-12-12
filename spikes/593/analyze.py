import re
import sys


def main(path: str) -> None:
    t0 = None
    moves = []
    seen = []
    notes = []
    rects = []
    positions = []
    fence_sent = {}
    fence_back = {}
    traced = {}
    for line in open(path):
        parts = line.split(maxsplit=1)
        if len(parts) < 2:
            continue
        at, what = float(parts[0]), parts[1].strip()
        if what == "t0":
            t0 = at
        elif m := re.match(r"send PointerEvent (\d+),300 ", what):
            moves.append((at, int(m.group(1))))
        elif m := re.match(r"pointer (-?\d+),(-?\d+)", what):
            seen.append((at, int(m.group(1)), int(m.group(2))))
        elif what.startswith("dtrace attached"):
            notes.append((at, what))
        elif m := re.match(r"dtrace (\S+) (\S+)", what):
            traced.setdefault(f"{m.group(1)} {m.group(2)}", []).append(at)
        elif m := re.match(r"recv PointerPos (\d+),(\d+)", what):
            positions.append((at, int(m.group(1)), int(m.group(2))))
        elif m := re.match(r"send ClientFence flags=0x8\w+ payload=(\d+)", what):
            fence_sent[int(m.group(1))] = at
        elif m := re.match(r"recv ServerFence flags=(\w+) payload=(.*)", what):
            if m.group(2).isdigit():
                fence_back[int(m.group(2))] = at
            else:
                notes.append((at, what))
        elif m := re.match(r"recv rect (\d+),(\d+) (\d+)x(\d+) ", what):
            rects.append((at, *map(int, m.groups())))
            if int(m.group(3)) >= 500:
                notes.append((at, what))
        elif what.startswith("send FramebufferUpdateRequest") and "'incremental': True" in what:
            continue
        elif what.startswith(("send SetEncodings", "send FramebufferUpdateRequest", "recv FramebufferUpdate")):
            if not (rects and what.startswith("recv FramebufferUpdate")):
                notes.append((at, what))
    if t0 is None:
        print("no t0: connection failed")
        return

    for at, what in notes:
        print(f"  {at - t0:+7.2f}s {what[:80]}")

    def landed(sent, x):
        return next(
            (s for s, sx, sy in seen if s >= sent - 0.05 and (abs(sx - x) <= 1 or abs(2 * sx - x) <= 2)),
            None,
        )

    def painted(sent, x):
        return next(
            (at for at, rx, ry, w, h in rects
             if sent <= at <= sent + 0.5 and w < 500 and rx - 40 <= x <= rx + w + 40 and ry - 40 <= 300 <= ry + h + 40),
            None,
        )

    def echoed(sent, x):
        return next((at for at, px, py in positions if sent <= at <= sent + 0.5 and abs(px - x) <= 1), None)

    def fenced(sent, x):
        return fence_back.get(x) if x in fence_sent else None

    for name, times in sorted(traced.items()):
        bins = [0] * 24
        for at in times:
            index = int((at - t0) / 0.5)
            if 0 <= index < len(bins):
                bins[index] += 1
        print(f"  {name}: {len(times)} calls; per 0.5 s from t0: {' '.join(map(str, bins))}")

    print_stretches("cursor", moves, t0, landed, "landed", "dropped")
    if rects:
        print_stretches("framebuffer", moves, t0, painted, "painted", "unpainted")
    print(f"  PointerPos received: {len(positions)}")
    if positions:
        print_stretches("pointerpos", moves, t0, echoed, "echoed", "silent")
    if fence_sent:
        print_stretches("fence", moves, t0, fenced, "answered", "unanswered")
        if fence_back:
            cursor_state = {x: landed(sent, x) is not None for sent, x in moves}
            for state in (True, False):
                lags = sorted(fence_back[x] - fence_sent[x] for x in fence_back if x in fence_sent
                              and cursor_state.get(x) is state)
                if lags:
                    print(f"  fence lag for {'landed' if state else 'dropped'} moves: "
                          f"min {lags[0]:.3f}s median {lags[len(lags) // 2]:.3f}s max {lags[-1]:.3f}s")


def print_stretches(label, moves, t0, find, yes, no):
    runs = []
    for sent, x in moves:
        hit = find(sent, x)
        state = yes if hit is not None else no
        lag = hit - sent if hit is not None else 0.0
        if runs and runs[-1][0] == state:
            runs[-1][2] = sent - t0
            runs[-1][3] += 1
            runs[-1][4] = max(runs[-1][4], lag)
        else:
            runs.append([state, sent - t0, sent - t0, 1, lag])
    for state, start, end, count, lag in runs:
        extra = f", max lag {lag:.2f}s" if state == yes else ""
        print(f"  {label}: {start:+7.2f}s..{end:+.2f}s {state} {count} moves{extra}")


if __name__ == "__main__":
    main(sys.argv[1])
