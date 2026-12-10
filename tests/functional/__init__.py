"""Functional test helpers and fixtures."""
import os
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple
from unittest import TestCase, TestLoader, TestSuite


def load_tests(loader: TestLoader, standard_tests: TestSuite, pattern: Optional[str]) -> TestSuite:
    from .utils import assert_cli_installed

    assert_cli_installed()
    here = Path(__file__).resolve().parent
    standard_tests.addTests(
        loader.discover(start_dir=str(here), pattern=pattern or "test*.py", top_level_dir=str(here.parents[1]))
    )
    shard = os.environ.get("FUNCTIONAL_SHARD")
    if shard:
        return select_shard(standard_tests, *parse_shard(shard))
    return standard_tests


def parse_shard(spec: str) -> Tuple[int, int]:
    try:
        index, count = (int(part) for part in spec.split("/"))
    except ValueError:
        raise ValueError(f"FUNCTIONAL_SHARD={spec!r}: expected INDEX/COUNT, such as 1/3") from None
    if not 1 <= index <= count:
        raise ValueError(f"FUNCTIONAL_SHARD={spec!r}: INDEX must run from 1 to COUNT")
    return index, count


def select_shard(suite: TestSuite, index: int, count: int) -> TestSuite:
    by_class: Dict[Tuple[str, str], List[TestCase]] = {}
    for test in _flatten(suite):
        by_class.setdefault((type(test).__module__, type(test).__qualname__), []).append(test)
    selected = TestSuite()
    for position, tests in enumerate(by_class.values()):
        if position % count == index - 1:
            selected.addTests(tests)
    return selected


def _flatten(suite: TestSuite) -> Iterator[TestCase]:
    for test in suite:
        if isinstance(test, TestSuite):
            yield from _flatten(test)
        else:
            yield test
