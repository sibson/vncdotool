import argparse
import json
from pathlib import Path

HISTORY = Path(__file__).resolve().parent / "history.jsonl"
ERRORS = ("usage_errors", "connection_errors", "timeouts", "other_errors")


def load(path):
    with path.open() as rows:
        return [json.loads(line) for line in rows if line.strip()]


def summarize(rows):
    n = len(rows)
    return {
        "met": f"{sum(bool(r['goal_met']) for r in rows)}/{n}",
        "turns": f"{sum(r.get('turns') or 0 for r in rows) / n:.1f}",
        "cost": f"{sum(r.get('cost_usd') or 0 for r in rows) / n:.4f}",
        "secs": f"{sum(r.get('seconds') or 0 for r in rows) / n:.0f}",
        "errors": str(sum(r.get(k) or 0 for r in rows for k in ERRORS)),
        "usage": str(sum(r.get("usage_errors") or 0 for r in rows)),
        "unsettled": str(sum(r.get("unsettled") or 0 for r in rows)),
        "denied": str(sum(r.get("denied") or 0 for r in rows)),
    }


def main():
    parser = argparse.ArgumentParser(description="Compare recorded eval runs across commits")
    parser.add_argument("--by-task", action="store_true", help="a row per task rather than per condition")
    parser.add_argument("--history", type=Path, default=HISTORY)
    options = parser.parse_args()

    groups = {}
    for row in sorted(load(options.history), key=lambda r: r["timestamp"]):
        key = (row["batch"], row["commit"][:7] + ("+" if row["dirty"] else ""), row["vncdotool"],
               row["model"], row["surface"], row["task"] if options.by_task else "all")
        groups.setdefault(key, []).append(row)

    head = ["batch", "commit", "vncdotool", "model", "surface", "task"]
    cols = head + list(summarize([{"goal_met": True}]))
    table = [cols] + [list(key) + list(summarize(rows).values()) for key, rows in groups.items()]
    widths = [max(len(row[i]) for row in table) for i in range(len(cols))]
    for row in table:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)))


if __name__ == "__main__":
    main()
