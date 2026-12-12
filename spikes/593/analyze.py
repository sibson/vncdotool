import re
import sys


def main(path: str) -> None:
    t0 = None
    moves = []
    seen = []
    notes = []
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
        elif what.startswith(("send SetEncodings", "send FramebufferUpdateRequest", "recv FramebufferUpdate")):
            notes.append((at, what))
    if t0 is None:
        print("no t0: connection failed")
        return

    for at, what in notes:
        print(f"  {at - t0:+7.2f}s {what[:80]}")

    runs = []
    for sent, x in moves:
        hit = next(
            (s for s, sx, sy in seen if s >= sent - 0.05 and (abs(sx - x) <= 1 or abs(2 * sx - x) <= 2)),
            None,
        )
        state = "landed" if hit is not None else "dropped"
        lag = hit - sent if hit is not None else 0.0
        if runs and runs[-1][0] == state:
            runs[-1][2] = sent - t0
            runs[-1][3] += 1
            runs[-1][4] = max(runs[-1][4], lag)
        else:
            runs.append([state, sent - t0, sent - t0, 1, lag])
    for state, start, end, count, lag in runs:
        extra = f", max lag {lag:.2f}s" if state == "landed" else ""
        print(f"  {start:+7.2f}s..{end:+.2f}s {state} {count} moves{extra}")


if __name__ == "__main__":
    main(sys.argv[1])
