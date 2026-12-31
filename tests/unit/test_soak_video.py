from __future__ import annotations

import unittest
from typing import Tuple

from tests.goldens import scenes, video


class TestMix(unittest.TestCase):
    def test_stays_inside_64_bits(self) -> None:
        for value in (0, 1, 2**63, 2**64 - 1, 0x9E3779B97F4A7C15):
            with self.subTest(value=value):
                self.assertTrue(0 <= video.mix(value) < 2**64)

    def test_spreads_low_bits(self) -> None:
        low = [video.mix(counter) & 0xFF for counter in range(256)]
        self.assertGreater(len(set(low)), 128)


class TestFrame(unittest.TestCase):
    def test_is_bgrx_for_the_golden_geometry(self) -> None:
        width, height = scenes.SIZE
        self.assertEqual(len(video.frame(video.SEED, 0)), width * height * 4)

    def test_pad_byte_is_zero(self) -> None:
        buffer = video.frame(video.SEED, 7)
        self.assertEqual(set(buffer[3::4]), {0})

    def test_does_not_depend_on_call_order(self) -> None:
        late = video.frame(video.SEED, 900)
        for counter in range(0, 900, 137):
            video.frame(video.SEED, counter)
        self.assertEqual(video.frame(video.SEED, 900), late)

    def test_a_different_seed_draws_a_different_frame(self) -> None:
        self.assertNotEqual(video.frame(video.SEED, 40), video.frame(video.SEED + 1, 40))


class TestRetirement(unittest.TestCase):
    def test_the_last_freeze_ends_the_video(self) -> None:
        self.assertEqual(max(video.FREEZE.values()), video.LENGTH)

    def test_freezes_are_staggered(self) -> None:
        self.assertEqual(len(set(video.FREEZE.values())), len(video.FREEZE))

    def test_a_lane_moves_until_it_freezes(self) -> None:
        for name, freeze in video.FREEZE.items():
            with self.subTest(lane=name):
                rows = video.LANES[name]
                last_move = _rows(video.frame(video.SEED, freeze - 1), rows)
                self.assertNotEqual(_rows(video.frame(video.SEED, freeze), rows), last_move)

    def test_a_frozen_lane_stops_changing(self) -> None:
        for name, freeze in video.FREEZE.items():
            rows = video.LANES[name]
            at_freeze = _rows(video.frame(video.SEED, freeze), rows)
            for counter in (freeze + 1, freeze + 50, video.LENGTH):
                with self.subTest(lane=name, frame=counter):
                    self.assertEqual(_rows(video.frame(video.SEED, counter), rows), at_freeze)


class TestQuietStretch(unittest.TestCase):
    def test_nothing_moves_during_it(self) -> None:
        first, last = video.QUIET
        held = video.frame(video.SEED, first)
        for counter in range(first, last + 1):
            with self.subTest(frame=counter):
                self.assertEqual(video.frame(video.SEED, counter), held)

    def test_motion_resumes_after_it(self) -> None:
        _, last = video.QUIET
        self.assertNotEqual(video.frame(video.SEED, last), video.frame(video.SEED, last + 1))

    def test_falls_before_the_first_freeze(self) -> None:
        self.assertLess(video.QUIET[1], min(video.FREEZE.values()))


class TestPhaseGlyph(unittest.TestCase):
    def test_every_phase_has_a_glyph_of_its_own(self) -> None:
        self.assertEqual(len(set(video.PHASE_GLYPHS)), len(video.FREEZE) + 1)

    def test_a_frame_reads_as_the_freezes_it_has_passed(self) -> None:
        for passed, freeze in enumerate(sorted([0, *video.FREEZE.values()])):
            with self.subTest(freeze=freeze):
                image = video.to_image(video.frame(video.SEED, freeze))
                glyph = scenes.read_patch(image, video.PATCH_AT)
                self.assertEqual(glyph, video.PHASE_GLYPHS[passed])


class TestLanes(unittest.TestCase):
    def test_tile_the_screen_without_gaps(self) -> None:
        edges = sorted(video.LANES.values())
        self.assertEqual(edges[0][0], 0)
        self.assertEqual(edges[-1][1], scenes.SIZE[1])
        for (_, end), (start, _) in zip(edges, edges[1:]):
            self.assertEqual(start, end)

    def test_no_content_lane_holds_the_glyph(self) -> None:
        _, top, _, bottom = scenes.patch_box(video.PATCH_AT)
        marks = video.LANES["marks"]
        self.assertTrue(marks[0] <= top < bottom <= marks[1])

    def test_the_palette_cycles_through_the_sizes_that_branch_a_decoder(self) -> None:
        seen = set()
        for counter in range(240):
            lane = _rows(video.frame(video.SEED, counter), video.LANES["palette"])
            seen.add(len({lane[at : at + 4] for at in range(0, len(lane), 4)}))
        self.assertLessEqual({1, 2, 4, 16, 17}, seen)

    def test_each_scroll_sublane_shifts_by_its_own_stride(self) -> None:
        top, _ = video.LANES["scroll"]
        for index, stride in enumerate(video.SCROLL_STRIDES):
            with self.subTest(stride=stride):
                row = top + index * video.SCROLL_SUBLANE
                before = _rows(video.frame(video.SEED, 20), (row, row + 1))
                after = _rows(video.frame(video.SEED, 21), (row, row + 1))
                self.assertEqual(after, before[-stride * 4 :] + before[: -stride * 4])


def _rows(buffer: bytes, rows: Tuple[int, int]) -> bytes:
    return buffer[rows[0] * video.STRIDE : rows[1] * video.STRIDE]
