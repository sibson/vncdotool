"""Functional test helpers and fixtures."""

import os
from pathlib import Path
from typing import Dict, List, Optional
from unittest import TestCase, TestLoader, TestSuite

from testtools import ConcurrentTestSuite, iterate_tests

SERVER_ENV = "FUNCTIONAL_SERVER"
JOBS_ENV = "FUNCTIONAL_JOBS"
NO_SERVER = "none"


def load_tests(loader: TestLoader, standard_tests: TestSuite, pattern: Optional[str]) -> TestSuite:
    from .utils import assert_cli_installed

    assert_cli_installed()
    here = Path(__file__).resolve().parent
    standard_tests.addTests(
        loader.discover(
            start_dir=str(here), pattern=pattern or "test*.py", top_level_dir=str(here.parents[1])
        )
    )
    suite = select_server(standard_tests)
    jobs = int(os.environ.get(JOBS_ENV, "1"))
    if jobs == 1:
        return suite
    return ConcurrentTestSuite(suite, lambda tests: split_by_server(tests, jobs))  # type: ignore[arg-type, return-value]


def by_server(suite: TestSuite) -> Dict[str, List[TestCase]]:
    groups: Dict[str, List[TestCase]] = {}
    for test in iterate_tests(suite):
        groups.setdefault(server_name(test), []).append(test)
    return groups


def server_name(test: TestCase) -> str:
    if type(test).__module__ == "unittest.loader":
        return NO_SERVER
    if not hasattr(test, "server"):
        raise TypeError(
            f"{test.id()}: set `server` on the class, to None if it drives no fleet server"
        )
    return test.server.name if test.server else NO_SERVER


class ServerGroup(TestSuite):
    __hash__ = object.__hash__  # type: ignore[assignment]


def split_by_server(suite: TestSuite, jobs: int) -> List[ServerGroup]:
    groups: List[List[TestCase]] = [[] for _ in range(jobs)]
    for tests in sorted(by_server(suite).values(), key=len, reverse=True):
        min(groups, key=len).extend(tests)
    return [ServerGroup(tests) for tests in groups]


def select_server(suite: TestSuite) -> TestSuite:
    wanted = os.environ.get(SERVER_ENV)
    if not wanted:
        return suite
    groups = by_server(suite)
    if wanted not in groups:
        raise ValueError(f"{SERVER_ENV}={wanted!r}: expected one of {', '.join(sorted(groups))}")
    return TestSuite(groups[wanted])
