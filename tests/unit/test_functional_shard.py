import unittest
from typing import List

from tests.functional import _flatten, parse_shard, select_shard


def _suite() -> unittest.TestSuite:
    class A(unittest.TestCase):
        def test_1(self) -> None:
            pass

        def test_2(self) -> None:
            pass

    class B(unittest.TestCase):
        def test_1(self) -> None:
            pass

    class C(unittest.TestCase):
        def test_1(self) -> None:
            pass

    loader = unittest.TestLoader()
    return unittest.TestSuite(
        [unittest.TestSuite([loader.loadTestsFromTestCase(A), loader.loadTestsFromTestCase(B)]),
         loader.loadTestsFromTestCase(C)]
    )


def _ids(suite: unittest.TestSuite) -> List[str]:
    return [test.id() for test in _flatten(suite)]


class TestSelectShard(unittest.TestCase):
    def test_shards_partition_the_suite(self) -> None:
        first, second = (_ids(select_shard(_suite(), index, 2)) for index in (1, 2))
        self.assertCountEqual(first + second, _ids(_suite()))
        self.assertFalse(set(first) & set(second))

    def test_a_class_stays_in_one_shard(self) -> None:
        first = _ids(select_shard(_suite(), 1, 2))
        self.assertEqual(len([test_id for test_id in first if ".A." in test_id]), 2)

    def test_one_shard_is_the_whole_suite(self) -> None:
        self.assertEqual(_ids(select_shard(_suite(), 1, 1)), _ids(_suite()))


class TestParseShard(unittest.TestCase):
    def test_reads_index_and_count(self) -> None:
        self.assertEqual(parse_shard("2/3"), (2, 3))

    def test_rejects_a_spec_that_is_not_index_over_count(self) -> None:
        with self.assertRaises(ValueError):
            parse_shard("a/3")

    def test_rejects_an_index_beyond_the_count(self) -> None:
        with self.assertRaises(ValueError):
            parse_shard("4/3")
