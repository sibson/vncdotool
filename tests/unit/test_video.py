from __future__ import annotations

import unittest
from typing import Dict, Tuple

from PIL import Image

from tests.goldens import scenes, video


class TestMix(unittest.TestCase):
    def test_stays_inside_64_bits(self) -> None:
        for value in (0, 1, 2 ** 63, 2 ** 64 - 1, 0x9E3779B97F4A7C15):
            with self.subTest(value=value):
                self.assertTrue(0 <= video.mix(value) < 2 ** 64)

    def test_separates_adjacent_counters(self) -> None:
        self.assertNotEqual(video.mix(0), video.mix(1))

    def test_is_a_pure_function_of_its_counter(self) -> None:
        self.assertEqual(video.mix(12345), video.mix(12345))

    def test_spreads_low_bits(self) -> None:
        low = [video.mix(counter) & 0xFF for counter in range(256)]
        self.assertGreater(len(set(low)), 128)


class TestFrameShape(unittest.TestCase):
    def test_is_bgrx_for_the_golden_geometry(self) -> None:
        width, height = scenes.SIZE
        self.assertEqual(len(video.frame(video.SEED, 0)), width * height * 4)

    def test_pad_byte_is_zero(self) -> None:
        buffer = video.frame(video.SEED, 7)
        self.assertEqual(set(buffer[3::4]), {0})

    def test_to_rgb_drops_the_pad_and_swaps(self) -> None:
        buffer = bytearray([1, 2, 3, 0, 4, 5, 6, 0])
        self.assertEqual(video.to_rgb(buffer), bytes([3, 2, 1, 6, 5, 4]))


class TestRandomAccess(unittest.TestCase):
    def test_frame_does_not_depend_on_call_order(self) -> None:
        late = video.frame(video.SEED, 900)
        for counter in range(0, 900, 137):
            video.frame(video.SEED, counter)
        self.assertEqual(video.frame(video.SEED, 900), late)

    def test_a_different_seed_draws_a_different_frame(self) -> None:
        self.assertNotEqual(video.frame(video.SEED, 40), video.frame(video.SEED + 1, 40))


class TestRetirement(unittest.TestCase):
    def test_every_lane_is_frozen_by_the_final_frame(self) -> None:
        self.assertTrue(all(freeze <= video.LENGTH for freeze in video.FREEZE.values()))

    def test_the_last_freeze_ends_the_video(self) -> None:
        self.assertEqual(max(video.FREEZE.values()), video.LENGTH)

    def test_freezes_are_staggered(self) -> None:
        freezes = sorted(video.FREEZE.values())
        self.assertEqual(len(set(freezes)), len(freezes))

    def test_a_frozen_lane_stops_changing(self) -> None:
        for name, freeze in video.FREEZE.items():
            with self.subTest(lane=name):
                rows = video.LANES[name]
                at_freeze = _rows(video.frame(video.SEED, freeze), rows)
                self.assertEqual(_rows(video.frame(video.SEED, video.LENGTH), rows), at_freeze)

    def test_a_lane_changes_before_it_freezes(self) -> None:
        for name, freeze in video.FREEZE.items():
            with self.subTest(lane=name):
                rows = video.LANES[name]
                self.assertNotEqual(
                    _rows(video.frame(video.SEED, freeze), rows),
                    _rows(video.frame(video.SEED, freeze // 2), rows),
                )

    def test_the_final_frame_is_reached_before_the_end(self) -> None:
        self.assertEqual(video.frame(video.SEED, video.LENGTH), video.frame(video.SEED, video.LENGTH + 500))


class TestQuietStretch(unittest.TestCase):
    def test_nothing_but_the_ticker_moves_during_it(self) -> None:
        first, last = video.QUIET
        held = video.frame(video.SEED, first)
        for counter in range(first, last + 1):
            with self.subTest(frame=counter):
                self.assertEqual(_without_ticker(video.frame(video.SEED, counter)), _without_ticker(held))

    def test_motion_resumes_after_it(self) -> None:
        _, last = video.QUIET
        self.assertNotEqual(
            _without_ticker(video.frame(video.SEED, last)),
            _without_ticker(video.frame(video.SEED, last + 1)),
        )

    def test_falls_before_the_first_freeze(self) -> None:
        self.assertLess(video.QUIET[1], min(video.FREEZE.values()))


class TestTicker(unittest.TestCase):
    def test_alternates_every_frame(self) -> None:
        shades = [_ticker_shade(video.frame(video.SEED, counter)) for counter in range(6)]
        self.assertEqual(shades, [shades[0], shades[1]] * 3)

    def test_is_black_and_white(self) -> None:
        self.assertEqual({_ticker_shade(video.frame(video.SEED, n)) for n in (0, 1)}, {(0, 0, 0), (255, 255, 255)})

    def test_keeps_running_after_the_video_holds(self) -> None:
        self.assertNotEqual(
            _ticker_shade(video.frame(video.SEED, video.LENGTH)),
            _ticker_shade(video.frame(video.SEED, video.LENGTH + 1)),
        )

    def test_sits_inside_the_marks_lane(self) -> None:
        left, top, width, height = video.TICKER_BOX
        self.assertGreaterEqual(top, video.LANES["marks"][0])
        self.assertLessEqual(top + height, video.LANES["marks"][1])
        self.assertLessEqual(left + width, scenes.SIZE[0])


class TestPhaseGlyph(unittest.TestCase):
    def test_every_phase_has_a_glyph(self) -> None:
        for phase in range(len(video.FREEZE) + 1):
            with self.subTest(phase=phase):
                self.assertIn(video.phase_glyph(phase), scenes.GLYPHS)

    def test_the_terminal_glyph_is_not_a_phase_glyph(self) -> None:
        phases = {video.phase_glyph(phase) for phase in range(len(video.FREEZE) + 1)}
        self.assertNotIn(video.TERMINAL_GLYPH, phases - {video.TERMINAL_GLYPH})

    def test_the_phase_counts_freezes_passed(self) -> None:
        self.assertEqual(video.phase_at(0), 0)
        for passed, freeze in enumerate(sorted(video.FREEZE.values()), start=1):
            with self.subTest(freeze=freeze):
                self.assertEqual(video.phase_at(freeze), passed)

    def test_the_final_frame_reads_as_terminal(self) -> None:
        self.assertEqual(_glyph_of(video.frame(video.SEED, video.LENGTH)), video.TERMINAL_GLYPH)

    def test_a_mid_run_frame_reads_as_its_phase(self) -> None:
        for freeze in sorted(video.FREEZE.values())[:-1]:
            with self.subTest(freeze=freeze):
                self.assertEqual(_glyph_of(video.frame(video.SEED, freeze)), video.phase_glyph(video.phase_at(freeze)))

    def test_is_stamped_over_the_lanes_it_crosses(self) -> None:
        frame = video.frame(video.SEED, 300)
        self.assertEqual(_glyph_of(frame), video.phase_glyph(video.phase_at(300)))


class TestLanes(unittest.TestCase):
    def test_tile_the_screen_without_gaps(self) -> None:
        edges = sorted(video.LANES.values())
        self.assertEqual(edges[0][0], 0)
        self.assertEqual(edges[-1][1], scenes.SIZE[1])
        for (_, end), (start, _) in zip(edges, edges[1:]):
            self.assertEqual(start, end)

    def test_one_boundary_lands_on_the_zrle_grid_and_one_does_not(self) -> None:
        starts = {start for start, _ in video.LANES.values()}
        self.assertTrue(any(start and start % 64 == 0 for start in starts))
        self.assertTrue(any(start and start % 64 for start in starts))

    def test_no_content_lane_holds_a_mark(self) -> None:
        left, top, _, height = video.TICKER_BOX
        marks = video.LANES["marks"]
        self.assertGreaterEqual(top, marks[0])
        self.assertLessEqual(top + height, marks[1])
        patch_top = video.PATCH_AT[1] - scenes.PATCH_SIZE[1] // 2
        self.assertGreaterEqual(patch_top, marks[0])
        self.assertLessEqual(patch_top + scenes.PATCH_SIZE[1], marks[1])
        self.assertGreaterEqual(left, 0)

    def test_each_content_lane_moves_while_it_is_hot(self) -> None:
        moving = {}
        for name, freeze in video.FREEZE.items():
            rows = video.LANES[name]
            moving[name] = any(
                _rows(video.frame(video.SEED, at), rows) != _rows(video.frame(video.SEED, at + 1), rows)
                for at in range(freeze - 20, freeze)
            )
        self.assertTrue(all(moving.values()), f"still lanes before freeze: {moving}")


class TestDirty(unittest.TestCase):
    def test_the_first_frame_is_wholly_dirty(self) -> None:
        self.assertEqual(video.dirty(0), ((0, scenes.SIZE[1]),))

    def test_nothing_outside_it_changed(self) -> None:
        for counter in _SAMPLE:
            with self.subTest(frame=counter):
                before = video.frame(video.SEED, counter - 1)
                after = video.frame(video.SEED, counter)
                for row in range(scenes.SIZE[1]):
                    if any(start <= row < end for start, end in video.dirty(counter)):
                        continue
                    self.assertEqual(_row(after, row), _row(before, row), f"row {row} changed outside dirty()")

    def test_a_frozen_lane_is_never_dirty_again(self) -> None:
        for name, freeze in video.FREEZE.items():
            top, bottom = video.LANES[name]
            for counter in (freeze + 1, freeze + 50, video.LENGTH + 1, video.LENGTH + 500):
                with self.subTest(lane=name, frame=counter):
                    overlap = [span for span in video.dirty(counter) if span[0] < bottom and top < span[1]]
                    self.assertEqual(overlap, [])

    def test_the_held_video_only_repaints_the_ticker(self) -> None:
        self.assertEqual(
            video.dirty(video.LENGTH + 1),
            ((video.TICKER_BOX[1], video.TICKER_BOX[1] + video.TICKER_BOX[3]),),
        )

    def test_the_quiet_stretch_only_repaints_the_ticker(self) -> None:
        first, last = video.QUIET
        for counter in range(first + 1, last + 1):
            with self.subTest(frame=counter):
                self.assertEqual(
                    video.dirty(counter),
                    ((video.TICKER_BOX[1], video.TICKER_BOX[1] + video.TICKER_BOX[3]),),
                )


class TestPaletteLane(unittest.TestCase):
    def test_cycles_through_the_sizes_that_branch_a_decoder(self) -> None:
        seen = set()
        for counter in range(0, 240):
            seen.add(len(_colours(video.frame(video.SEED, counter), video.LANES["palette"])))
        for size in (2, 4, 16, 17):
            with self.subTest(size=size):
                self.assertTrue(any(size - 1 <= count <= size + 1 for count in seen), f"saw {sorted(seen)}")


class TestScrollLane(unittest.TestCase):
    def test_shifts_by_its_own_stride(self) -> None:
        top, _ = video.LANES["scroll"]
        for stride, offset in video.SCROLL_STRIDES.items():
            with self.subTest(stride=stride):
                row = top + offset + 1
                before = _row(video.frame(video.SEED, 20), row)
                after = _row(video.frame(video.SEED, 21), row)
                self.assertEqual(after, before[-stride * 4:] + before[:-stride * 4])


_SAMPLE = (
    1, 2, 3, 60,
    video.QUIET[0], video.QUIET[0] + 1, video.QUIET[1], video.QUIET[1] + 1,
    *(freeze + step for freeze in video.FREEZE.values() for step in (0, 1, 2)),
    video.LENGTH - 1, video.LENGTH, video.LENGTH + 1,
)


def _rows(buffer: bytes, rows: Tuple[int, int]) -> bytes:
    stride = scenes.SIZE[0] * 4
    return bytes(buffer[rows[0] * stride:rows[1] * stride])


def _row(buffer: bytes, row: int) -> bytes:
    stride = scenes.SIZE[0] * 4
    return bytes(buffer[row * stride:(row + 1) * stride])


def _pixel(buffer: bytes, x: int, y: int) -> Tuple[int, int, int]:
    at = (y * scenes.SIZE[0] + x) * 4
    return buffer[at + 2], buffer[at + 1], buffer[at]


def _ticker_shade(buffer: bytes) -> Tuple[int, int, int]:
    left, top, _, _ = video.TICKER_BOX
    return _pixel(buffer, left + 1, top + 1)


def _colours(buffer: bytes, rows: Tuple[int, int]) -> Dict[bytes, int]:
    stride = scenes.SIZE[0] * 4
    band = buffer[rows[0] * stride:rows[1] * stride]
    counts: Dict[bytes, int] = {}
    for at in range(0, len(band), 4):
        pixel = bytes(band[at:at + 3])
        counts[pixel] = counts.get(pixel, 0) + 1
    return counts


def _without_ticker(buffer: bytes) -> bytes:
    left, top, width, height = video.TICKER_BOX
    stride = scenes.SIZE[0] * 4
    masked = bytearray(buffer)
    for row in range(top, top + height):
        at = row * stride + left * 4
        masked[at:at + width * 4] = bytes(width * 4)
    return bytes(masked)


def _glyph_of(buffer: bytes) -> str:
    image = Image.frombytes("RGB", scenes.SIZE, video.to_rgb(buffer))
    return scenes.read_patch(image, video.PATCH_AT) or ""
