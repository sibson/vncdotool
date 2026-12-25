"""Run the functional suite with one worker process per server."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

from . import SERVER_ENV, by_server

ROOT = Path(__file__).resolve().parents[2]
SUITE = "tests/functional"
DEFAULT_JOBS = 4


class Result(NamedTuple):
    server: str
    tests: int
    returncode: int
    output: str
    seconds: float


def run_server(server: str, tests: int, verbose: bool) -> Result:
    argv = [sys.executable, "-m", "unittest", "discover", "-s", SUITE, "-t", "."]
    if verbose:
        argv.append("-v")
    started = time.monotonic()
    done = subprocess.run(
        argv, cwd=ROOT, env={**os.environ, SERVER_ENV: server}, text=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return Result(server, tests, done.returncode, done.stdout, time.monotonic() - started)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.functional", description=__doc__)
    parser.add_argument("-j", "--jobs", type=int, default=DEFAULT_JOBS, help="servers to test at once (default: %(default)s)")
    parser.add_argument("-v", "--verbose", action="store_true", help="name every test as it runs")
    args = parser.parse_args()

    suite = unittest.defaultTestLoader.discover(str(ROOT / SUITE), top_level_dir=str(ROOT))
    counts = {server: len(tests) for server, tests in by_server(suite).items()}
    started = time.monotonic()
    results = []
    pool = ThreadPoolExecutor(args.jobs)
    try:
        pending = [
            pool.submit(run_server, server, counts[server], args.verbose)
            for server in sorted(counts, key=lambda name: -counts[name])
        ]
        for future in as_completed(pending):
            result = future.result()
            results.append(result)
            print(f"===== {result.server}\n{result.output}", flush=True)
    finally:
        pool.shutdown(cancel_futures=True)

    for result in sorted(results, key=lambda result: -result.seconds):
        status = "ok" if result.returncode == 0 else "FAILED"
        print(f"{result.seconds:6.1f}s  {result.tests:3d} tests  {status:6s}  {result.server}")
    print(f"{sum(counts.values())} tests in {time.monotonic() - started:.1f}s, {args.jobs} servers at a time")
    return int(any(result.returncode for result in results))


if __name__ == "__main__":
    sys.exit(main())
