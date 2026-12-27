from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from twisted.internet.task import Clock

from tests.unit.utils import PIXEL_FORMAT, WatchedVideo, make_client, watch_videos
from vncdotool import rfb
from vncdotool.client import ConnectionLostError, KasmVNCClient, VNCDoToolClient
from vncdotool.recorder import FRAMES_PER_SECOND, RING_PRESS_SECONDS, Recorder

FRAME_INTERVAL = 1 / FRAMES_PER_SECOND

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
        self.videos = watch_videos(self)
        self.recorder = Recorder(self.path)
        self.addCleanup(self.recorder.close)
        self.client = self.connect()

    def connect(self) -> VNCDoToolClient:
        client = make_client(self.client_class)
        client.factory.recorder = self.recorder
        client.width, client.height = 160, 120
        return client

    def paint(self, colour: tuple[int, int, int], client: VNCDoToolClient | None = None) -> None:
        client = client or self.client
        size = client.width, client.height
        client.beginUpdate()
        data = Image.new("RGBX", size, colour).tobytes()
        client.updateRectangle(0, 0, *size, data, PIXEL_FORMAT)
        client.commitUpdate([(0, 0, *size)])

    def requests(self) -> list[bool]:
        written = [call.args[0] for call in self.client.transport.write.call_args_list]
        return [
            bool(data[1]) for data in written if data[0] == rfb.MsgC2S.FRAMEBUFFER_UPDATE_REQUEST
        ]

    def video(self) -> WatchedVideo:
        return self.videos[self.path]

    def ticks(self, count: int = 1) -> None:
        self.clock.pump([FRAME_INTERVAL] * count)

    def assertColour(
        self, image: Image.Image, position: tuple[int, int], colour: tuple[int, int, int]
    ) -> None:
        self.assertEqual(image.getpixel(position), colour)


class TestAsking(RecordsAScreen):
    def setUp(self) -> None:
        super().setUp()
        self.paint(BLUE)

    def test_an_unanswered_request_is_not_repeated(self) -> None:
        self.recorder.attach(self.client)
        self.ticks(5)
        self.assertEqual(self.requests(), [True])

    def test_nothing_is_asked_while_a_command_waits_for_the_screen(self) -> None:
        self.client.refreshScreen()
        self.recorder.attach(self.client)
        self.ticks(3)
        self.assertEqual(self.requests(), [False])

    def test_an_answer_that_paints_nothing_frees_the_next_request(self) -> None:
        self.recorder.attach(self.client)
        self.client.commitUpdate([])
        self.ticks()
        self.assertEqual(self.requests(), [True, True])

    def test_nothing_is_asked_after_the_recording_stops(self) -> None:
        self.recorder.attach(self.client)
        self.client.commitUpdate([])
        self.recorder.close()
        self.ticks(3)
        self.assertEqual(self.requests(), [True])


class TestConnecting(RecordsAScreen):
    def setUp(self) -> None:
        super().setUp()
        self.client.factory.server_timeout = 5
        self.outcome: list[object] = []
        self.client.factory.deferred.addBoth(self.outcome.append)
        self.client.vncConnectionMade()

    def paint_half(self, y: int) -> None:
        self.client.beginUpdate()
        data = Image.new("RGBX", (160, 60), BLUE).tobytes()
        self.client.updateRectangle(0, y, 160, 60, data, PIXEL_FORMAT)
        self.client.commitUpdate([(0, y, 160, 60)])

    def test_the_commands_and_the_video_wait_for_the_whole_screen(self) -> None:
        self.paint_half(0)
        self.ticks()
        self.assertEqual(self.requests(), [False, False])
        self.assertEqual(self.outcome, [])
        self.assertFalse(self.path.exists())
        self.paint_half(60)
        self.assertEqual(self.outcome, [self.client])
        self.assertColour(self.video().frames[0], (20, 100), BLUE)

    def test_a_screen_that_never_comes_fails_the_run_and_ends_the_connection(self) -> None:
        self.clock.advance(5)
        self.assertIsInstance(self.outcome[0].value, TimeoutError)
        self.client.transport.loseConnection.assert_called_once_with()
        self.assertFalse(self.path.exists())

    def test_a_connection_lost_before_the_screen_comes_fails_the_run(self) -> None:
        self.client.connectionLost()
        self.assertIsInstance(self.outcome[0].value, ConnectionLostError)


class TestFrames(RecordsAScreen):
    def test_a_screen_already_there_is_the_first_frame(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        video = self.video()
        self.assertEqual(video.times, [0])
        self.assertColour(video.frames[0], (80, 60), BLUE)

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
        self.paint(WHITE, again)
        self.recorder.attach(again)
        self.assertEqual(self.video().times, [0, 5000])

    def test_an_old_connection_ending_late_leaves_the_new_one_recording(self) -> None:
        self.paint(BLUE)
        self.recorder.attach(self.client)
        again = self.connect()
        self.paint(BLUE, again)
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
        self.clock.pump([FRAME_INTERVAL] * (int(RING_PRESS_SECONDS / FRAME_INTERVAL) + 1))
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
