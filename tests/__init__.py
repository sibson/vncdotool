"""Test suite package for vncdotool."""

import unittest
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    TestCaseMixin = unittest.TestCase
else:
    TestCaseMixin = object
