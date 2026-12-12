import re
import sys


def main(path: str) -> None:
    t0 = None
    moves = []
    seen = []
    notes = []
    rects = []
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

    print_stretches("cursor", moves, t0, landed, "landed", "dropped")
    if rects:
        print_stretches("framebuffer", moves, t0, painted, "painted", "unpainted")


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
