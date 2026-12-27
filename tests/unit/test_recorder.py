from __future__ import annotations

import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from twisted.internet.task import Clock

from tests import webm
from vncdotool import rfb
from vncdotool.client import KasmVNCClient, VNCDoToolClient, VNCDoToolFactory
from vncdotool.recorder import FRAME_INTERVAL, PRESS_SHOWN, Recorder
from vncdotool.webm import CLUSTER, CODEC_ID, DOC_TYPE, PIXEL_HEIGHT, PIXEL_WIDTH, SEGMENT, TIMESTAMP_SCALE

RED = (255, 0, 0)
BLUE = (0, 0, 255)
WHITE = (255, 255, 255)


class RecordsAScreen(unittest.TestCase):
    client_class: type[VNCDoToolClient] = VNCDoToolClient

    def setUp(self) -> None:
        self.clock = Clock()
        for patch in (
            mock.patch("vncdotool.recorder.reactor", self.clock),
            mock.patch("vncdotool.client.reactor", self.clock),
            mock.patch("time.monotonic", self.clock.seconds),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "run.webm")
        self.recorder = Recorder(self.path)
        self.addCleanup(self.recorder.close)
        self.client = self.connect()

    def connect(self) -> VNCDoToolClient:
        client = self.client_class()
        client.factory = VNCDoToolFactory()
        client.factory.deferred.addErrback(lambda _: None)
        client.transport = mock.Mock()
        client.width, client.height = 160, 120
        return client

    def paint(self, colour: tuple[int, int, int], client: VNCDoToolClient | None = None) -> None:
        client = client or self.client
        size = client.width, client.height
        client.beginUpdate()
        client.updateRectangle(
            0, 0, *size, Image.new("RGBX", size, colour).tobytes(), rfb.PixelFormat(32, 24, False, True)
        )
        client.commitUpdate([(0, 0, *size)])

    def requests(self, client: VNCDoToolClient | None = None) -> list[bool]:
        written = [call.args[0] for call in (client or self.client).transport.write.call_args_list]
        return [bool(data[1]) for data in written if data[0] == rfb.MsgC2S.FRAMEBUFFER_UPDATE_REQUEST]

    def video(self) -> webm.Video:
        return webm.Video.read(self.path.read_bytes())

    def ticks(self, count: int = 1) -> None:
        self.clock.pump([FRAME_INTERVAL] * count)

    def assertColour(self, image: Image.Image, position: tuple[int, int], colour: tuple[int, int, int]) -> None:
        shown = image.getpixel(position)
        assert isinstance(shown, tuple)
        self.assertLess(max(abs(a - b) for a, b in zip(shown, colour)), 40, f"{shown} is not {colour}")


class TestAsking(RecordsAScreen):
    def test_the_whole_screen_is_asked_for_at_once_and_changes_after_that(self) -> None:
        self.recorder.attach(self.client)
        self.assertEqual(self.requests(), [False])
        self.paint(BLUE)
        self.ticks()
        self.assertEqual(self.requests(), [False, True])

    def test_an_unanswered_request_is_not_repeated(self) -> None:
        self.recorder.attach(self.client)
        self.ticks(5)
        self.assertEqual(self.requests(), [False])

    def test_nothing_is_asked_while_a_command_waits_for_the_screen(self) -> None:
        self.recorder.attach(self.client)
        self.paint(BLUE)
        self.client.refreshScreen()
        self.ticks(3)
        self.assertEqual(self.requests(), [False, False])

    def test_an_answer_that_paints_nothing_frees_the_next_request(self) -> None:
        self.recorder.attach(self.client)
        self.paint(BLUE)
        self.ticks()
        self.client.commitUpdate([])
        self.ticks()
        self.assertEqual(self.requests(), [False, True, True])

    def test_nothing_is_asked_after_the_recording_stops(self) -> None:
        self.recorder.attach(self.client)
        self.paint(BLUE)
        self.recorder.close()
        self.ticks(3)
        self.assertEqual(self.requests(), [False])


class TestWhileTheFirstScreenIsArriving(RecordsAScreen):
    def setUp(self) -> None:
        super().setUp()
        self.recorder.attach(self.client)
        self.client.beginUpdate()
        self.paint_half(0)

    def paint_half(self, y: int) -> None:
        data = Image.new("RGBX", (160, 60), BLUE).tobytes()
        self.client.updateRectangle(0, y, 160, 60, data, rfb.PixelFormat(32, 24, False, True))

    def finish(self) -> None:
        self.paint_half(60)
        self.client.commitUpdate([(0, 0, 160, 60), (0, 60, 160, 60)])

    def test_a_press_waits_to_learn_where_the_pointer_is(self) -> None:
        pressed = self.client.mouseDown(1)
        self.assertEqual(self.client.buttons, 0)
        self.client.updatePointerPos(80, 60)
        self.finish()
        self.assertEqual(self.requests()[-1], False)
        self.paint(BLUE)
        self.assertTrue(pressed.called)
        self.assertEqual((self.client.buttons, self.client.pointer), (1, (80, 60)))

    def test_stable_does_not_settle_on_half_a_screen(self) -> None:
        settled = self.client.stableScreen(0.5)
        self.clock.advance(1)
        self.assertFalse(settled.called)
        self.finish()
        self.assertEqual(self.requests()[-1], False)
        self.paint(BLUE)
        self.clock.advance(1)
        self.assertTrue(settled.called)

    def test_expect_does_not_match_half_a_screen(self) -> None:
        reference = self.path.with_name("half.png")
        Image.new("RGB", (160, 60), BLUE).save(reference)
        matched = self.client.expectScreen(str(reference))
        self.assertFalse(matched.called)
        self.finish()
        self.assertEqual(self.requests()[-1], False)
        self.paint(BLUE)
        self.assertTrue(matched.called)

    def test_a_pointer_move_does_not_write_half_a_screen(self) -> None:
        self.client.mouseMove(80, 30)
        self.ticks()
        self.assertFalse(self.path.exists())
        self.finish()
        self.ticks()
        self.assertColour(self.video().frames[0], (20, 100), BLUE)


class TestFrames(RecordsAScreen):
    def test_no_file_is_made_before_there_is_a_screen(self) -> None:
        self.recorder.attach(self.client)
        self.ticks(3)
        self.recorder.close()
        self.assertFalse(self.path.exists())

    def test_a_screen_already_there_is_the_first_frame(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        video = self.video()
        self.assertEqual(video.times, [0])
        self.assertColour(video.frames[0], (80, 60), BLUE)

    def test_a_desktop_size_sent_before_any_pixels_is_not_a_frame(self) -> None:
        self.recorder.attach(self.client)
        self.client.beginUpdate()
        self.client.updateExtendedDesktopSize(0, 0, 100, 90, [])
        self.client.commitUpdate([])
        self.client.mouseMove(80, 60)
        self.ticks()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.requests(), [False, True])
        self.paint(BLUE)
        self.ticks()
        self.assertColour(self.video().frames[0], (20, 20), BLUE)

    def test_a_connection_starts_the_recorder_its_factory_holds(self) -> None:
        self.client.factory.recorder = self.recorder
        self.client.vncConnectionMade()
        self.assertIs(self.client.recorder, self.recorder)
        self.paint(BLUE)
        self.ticks()
        self.assertEqual(len(self.video().frames), 1)

    def test_a_still_screen_adds_no_frames(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.ticks(20)
        self.assertEqual(self.video().times, [0])

    def test_a_change_is_a_frame_at_the_time_it_was_seen(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.ticks(10)
        self.paint(WHITE)
        self.ticks()
        video = self.video()
        self.assertEqual(video.times, [0, round(11 * FRAME_INTERVAL * 1000)])
        self.assertColour(video.frames[1], (80, 60), WHITE)

    def test_a_frame_is_in_the_downscaled_pixels_a_capture_has(self) -> None:
        self.client.downscale = (80, 80)
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.assertEqual(self.video().frames[0].size, (80, 60))

    def test_a_frame_after_a_resize_has_the_new_size(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.client.updateDesktopSize(100, 90)
        self.paint(BLUE)
        self.ticks()
        self.assertEqual([frame.size for frame in self.video().frames], [(160, 120), (100, 90)])

    def test_a_change_just_before_the_connection_ends_is_kept(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.clock.advance(FRAME_INTERVAL / 2)
        self.paint(WHITE)
        self.client.connectionLost()
        self.assertColour(self.video().frames[-1], (80, 60), WHITE)

    def test_another_connection_carries_on_in_the_same_file(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.client.connectionLost()
        self.clock.advance(5)
        again = self.connect()
        self.recorder.attach(again)
        self.paint(WHITE, again)
        self.ticks()
        self.assertEqual(self.video().times, [0, round((5 + FRAME_INTERVAL) * 1000)])

    def test_an_old_connection_ending_late_leaves_the_new_one_recording(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        again = self.connect()
        self.recorder.attach(again)
        self.client.connectionLost()
        self.paint(WHITE, again)
        self.ticks()
        self.assertColour(self.video().frames[-1], (80, 60), WHITE)


class TestRing(RecordsAScreen):
    def setUp(self) -> None:
        super().setUp()
        self.paint(WHITE)
        self.recorder.attach(self.client)

    def test_no_ring_is_drawn_before_the_pointer_is_used(self) -> None:
        self.assertColour(self.video().frames[0], (0, 8), WHITE)

    def test_a_move_draws_an_empty_ring_there(self) -> None:
        self.client.mouseMove(80, 60)
        self.ticks()
        frame = self.video().frames[-1]
        self.assertColour(frame, (80, 60), WHITE)
        self.assertLess(min(frame.crop((68, 48, 92, 72)).convert("L").tobytes()), 150)

    def test_a_click_fills_the_ring_then_empties_it(self) -> None:
        self.client.mouseMove(80, 60)
        self.client.mousePress(1)
        self.ticks()
        self.assertColour(self.video().frames[-1], (80, 60), RED)
        self.clock.pump([FRAME_INTERVAL] * (int(PRESS_SHOWN / FRAME_INTERVAL) + 1))
        frames = self.video().frames
        self.assertEqual(len(frames), 3)
        self.assertColour(frames[-1], (80, 60), WHITE)

    def test_a_held_button_keeps_the_ring_full(self) -> None:
        self.client.mouseMove(80, 60)
        self.client.mouseDown(1)
        self.ticks(20)
        self.assertColour(self.video().frames[-1], (80, 60), RED)

    def test_the_ring_is_not_in_a_capture(self) -> None:
        self.client.mouseMove(80, 60)
        self.client.mouseDown(1)
        self.ticks()
        self.assertEqual(self.client.renderScreen().getpixel((80, 60)), WHITE)


class TestKasmVNCRing(RecordsAScreen):
    client_class = KasmVNCClient

    def test_a_click_in_the_kasmvnc_dialect_fills_the_ring(self) -> None:
        self.paint(WHITE)
        self.recorder.attach(self.client)
        self.client.mouseMove(80, 60)
        self.client.mousePress(1)
        self.ticks()
        self.assertColour(self.video().frames[-1], (80, 60), RED)


class TestFile(RecordsAScreen):
    def record_two_frames(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        self.ticks(5)
        self.paint(WHITE)
        self.ticks()

    def test_the_header_says_webm_vp8_in_milliseconds_and_the_first_size(self) -> None:
        self.record_two_frames()
        video = self.video()
        self.assertEqual(video.all(DOC_TYPE)[0].data, b"webm")
        self.assertEqual(video.all(CODEC_ID)[0].data, b"V_VP8")
        self.assertEqual(video.uint(TIMESTAMP_SCALE), 1_000_000)
        self.assertEqual((video.uint(PIXEL_WIDTH), video.uint(PIXEL_HEIGHT)), (160, 120))

    def test_the_date_is_when_the_first_frame_was_taken(self) -> None:
        before = time.time()
        self.record_two_frames()
        self.assertAlmostEqual(self.video().date.timestamp(), before, delta=5)

    def test_closing_holds_the_last_frame_and_fills_in_the_duration(self) -> None:
        self.record_two_frames()
        self.clock.advance(3)
        self.recorder.close()
        video = self.video()
        end = round((6 * FRAME_INTERVAL + 3) * 1000)
        self.assertTrue(video.closed)
        self.assertEqual(video.duration, end)
        self.assertEqual(video.times[-1], end)
        self.assertColour(video.frames[-1], (80, 60), WHITE)

    def test_the_cues_point_at_the_clusters(self) -> None:
        self.record_two_frames()
        self.recorder.close()
        video = self.video()
        segment = video.all(SEGMENT)[0].start + 12
        clusters = [cluster.start - segment for cluster in video.all(CLUSTER)]
        self.assertEqual(video.cues, list(zip(video.times, clusters, strict=True)))

    def test_a_file_cut_short_keeps_every_whole_frame(self) -> None:
        self.record_two_frames()
        whole = self.path.read_bytes()
        video = webm.Video.read(whole[:-10])
        self.assertFalse(video.closed)
        self.assertEqual(len(video.frames), 1)
        self.assertEqual(len(webm.Video.read(whole).frames), 2)

    def test_closing_twice_changes_nothing(self) -> None:
        self.record_two_frames()
        self.recorder.close()
        first = self.path.read_bytes()
        self.clock.advance(1)
        self.recorder.close()
        self.assertEqual(self.path.read_bytes(), first)

    @unittest.skipIf(sys.platform == "win32", "Windows has no POSIX file modes")
    def test_only_the_user_can_read_a_new_file(self) -> None:
        self.record_two_frames()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_an_existing_file_is_replaced(self) -> None:
        self.path.write_bytes(b"x" * 1_000_000)
        self.record_two_frames()
        self.recorder.close()
        self.assertLess(self.path.stat().st_size, 100_000)


class TestFailure(RecordsAScreen):
    def test_a_failed_write_stops_the_recording_with_one_warning(self) -> None:
        self.recorder.path = self.path.parent / "missing" / "run.webm"
        with self.assertLogs("vncdotool.recorder", "WARNING") as logs:
            self.paint(BLUE)
            self.recorder.attach(self.client)
            self.paint(WHITE)
            self.ticks(5)
            self.recorder.close()
        self.assertEqual(len(logs.output), 1)
        self.assertIsInstance(self.recorder.error, FileNotFoundError)
        self.assertEqual(self.requests(), [])
