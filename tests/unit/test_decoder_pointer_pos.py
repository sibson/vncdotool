from __future__ import annotations

import io
import time
import unittest
from unittest import mock

from PIL import Image, ImageChops
from twisted.internet.defer import Deferred, maybeDeferred, succeed
from twisted.internet.task import Clock

from vncdotool.client import ConnectionLostError, VMWareClient, VNCDoToolClient
from vncdotool.const import Encoding
from vncdotool.cursor import CursorMode

from tests.unit.utils import (
    _pixel,
    framebuffer_update,
    handshake,
    make_client,
    rect,
)

POINTER_POS = rect(150, 120, 0, 0, Encoding.PSEUDO_POINTER_POS, b"")
MOVED_POINTER_POS = rect(10, 20, 0, 0, Encoding.PSEUDO_POINTER_POS, b"")
BLACK_PIXEL_AT_ORIGIN = rect(0, 0, 1, 1, Encoding.RAW, _pixel(0, 0, 0))

IMAGE_2X2 = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
MASK_2X2 = bytes([0b11000000, 0b11000000])


def cursor_rect(hotspot_x: int = 0, hotspot_y: int = 0) -> bytes:
    body = b"".join(_pixel(*p) for p in IMAGE_2X2) + MASK_2X2
    return rect(hotspot_x, hotspot_y, 2, 2, Encoding.PSEUDO_CURSOR, body)


def settled(client: VNCDoToolClient) -> None:
    """Age the client's last move out of POINTER_POS_SETTLE."""
    client._moved_at = time.monotonic() - client.POINTER_POS_SETTLE


class TestPointerPos(unittest.TestCase):
    def setUp(self) -> None:
        self.client = make_client()

    def test_position_is_recorded(self) -> None:
        handshake(self.client, 400, 400)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual((self.client.x, self.client.y), (150, 120))

    def test_rectangle_consumes_no_payload(self) -> None:
        """A following rectangle in the same update still decodes."""
        handshake(self.client, 400, 400)
        self.client.factory.cursor = CursorMode.LOCAL

        self.client.dataReceived(framebuffer_update([POINTER_POS, cursor_rect(1, 1)]))

        self.assertEqual((self.client.x, self.client.y), (150, 120))
        self.assertEqual(self.client.cfocus, (1, 1))

    def test_position_is_not_a_screen_change(self) -> None:
        """Nothing was painted, so the rectangle must not satisfy a refresh."""
        handshake(self.client, 400, 400)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual(self.client.rectanglePos, [])

    def test_a_move_by_the_script_supersedes_the_server(self) -> None:
        handshake(self.client, 400, 400)
        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.client.mouseMove(10, 20)

        self.assertEqual((self.client.x, self.client.y), (10, 20))

    def test_the_shape_is_drawn_where_the_server_says(self) -> None:
        """--localcursor composites at the server's position, not the script's."""
        handshake(self.client, 400, 400)
        self.client.factory.cursor = CursorMode.LOCAL
        self.client.screen = Image.new("RGB", (400, 400))
        self.client.mouseMove(10, 20)
        self.client.dataReceived(framebuffer_update([cursor_rect()]))
        settled(self.client)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual(self.client.renderScreen().getpixel((150, 120)), IMAGE_2X2[0])
        self.assertNotEqual(self.client.screen.getpixel((150, 120)), IMAGE_2X2[0])

    def test_the_shape_is_absent_without_localcursor(self) -> None:
        handshake(self.client, 400, 400)
        self.client.screen = Image.new("RGB", (400, 400))
        self.client.dataReceived(framebuffer_update([cursor_rect(), POINTER_POS]))

        self.assertIsNone(
            ImageChops.difference(
                self.client.renderScreen(), Image.new("RGB", (400, 400))
            ).getbbox()
        )

    def test_an_incremental_capture_holds_one_cursor(self) -> None:
        """A move leaves nothing behind for a later capture to pick up."""
        handshake(self.client, 400, 400)
        self.client.factory.cursor = CursorMode.LOCAL
        self.client.screen = Image.new("RGB", (400, 400))
        self.client.dataReceived(framebuffer_update([cursor_rect(), POINTER_POS]))

        fp = io.BytesIO()
        self.client.captureScreen(fp, incremental=True, format="PNG")
        # One update moving the pointer and repainting a rectangle that does
        # not cover where it was.
        self.client.dataReceived(framebuffer_update([MOVED_POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        expected = Image.new("RGB", (400, 400))
        for i, pixel in enumerate(IMAGE_2X2):
            expected.putpixel((10 + i % 2, 20 + i // 2), pixel)
        with Image.open(fp) as capture:
            difference = ImageChops.difference(capture.convert("RGB"), expected)
        self.assertIsNone(difference.getbbox(), "capture holds a stale cursor")

    def test_a_click_goes_where_the_pointer_is(self) -> None:
        """A pointer the desktop moved takes the next click with it, as a
        real mouse does; clicking where the script last aimed would put it
        somewhere the pointer is not.
        """
        handshake(self.client, 400, 400)
        self.client.mouseMove(10, 20)
        settled(self.client)
        self.client.dataReceived(framebuffer_update([POINTER_POS]))
        self.client.pointerEvent = mock.Mock()

        self.client.mouseDown(1)

        self.client.pointerEvent.assert_called_once_with(150, 120, buttonmask=1)

    def test_a_report_racing_our_own_move_is_ignored(self) -> None:
        """The position the client asked for wins over one that predates it."""
        handshake(self.client, 400, 400)
        self.client.mouseMove(10, 20)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual((self.client.x, self.client.y), (10, 20))

    def test_a_click_racing_our_own_move_goes_where_the_script_aimed(self) -> None:
        handshake(self.client, 400, 400)
        self.client.mouseMove(10, 20)
        self.client.dataReceived(framebuffer_update([POINTER_POS]))
        self.client.pointerEvent = mock.Mock()

        self.client.mouseDown(1)

        self.client.pointerEvent.assert_called_once_with(10, 20, buttonmask=1)

    def test_the_shape_is_drawn_where_the_script_aimed_while_a_move_settles(self) -> None:
        handshake(self.client, 400, 400)
        self.client.factory.cursor = CursorMode.LOCAL
        self.client.screen = Image.new("RGB", (400, 400))
        self.client.dataReceived(framebuffer_update([cursor_rect()]))
        self.client.mouseMove(10, 20)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual(self.client.renderScreen().getpixel((10, 20)), IMAGE_2X2[0])

    def test_a_settled_move_stops_guarding(self) -> None:
        """The window is measured from the move, not held open by the report."""
        handshake(self.client, 400, 400)
        self.client.mouseMove(10, 20)
        self.client.dataReceived(framebuffer_update([POINTER_POS]))
        settled(self.client)

        self.client.dataReceived(framebuffer_update([POINTER_POS]))

        self.assertEqual((self.client.x, self.client.y), (150, 120))


class PositionlessCommand:
    command: str
    args: tuple
    first_event: tuple[int, int, int]

    def setUp(self) -> None:
        self.client = make_client()
        handshake(self.client, 1, 1)
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.pointerEvent = mock.Mock()
        self.client.pause = lambda duration: succeed(self.client)

    def send(self) -> Deferred:
        return maybeDeferred(getattr(self.client, self.command), *self.args)

    def sent(self) -> list[tuple]:
        return [c.args + tuple(c.kwargs.values()) for c in self.client.pointerEvent.call_args_list]

    def test_waits_for_the_position_the_server_reports(self) -> None:
        done = self.send()
        self.client.framebufferUpdateRequest.assert_called_once_with(
            incremental=False, width=1, height=1
        )
        self.assertEqual(self.sent(), [])

        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.assertIs(done.result, self.client)
        self.assertEqual(self.sent()[0], self.first_event)

    def test_an_update_that_never_comes_times_out_and_sends_nothing(self) -> None:
        clock = Clock()
        failures: list = []
        self.client.factory.server_timeout = 5
        with mock.patch("vncdotool.client.reactor", clock):
            self.send().addErrback(failures.append)
            clock.advance(5)

        self.assertEqual([f.type for f in failures], [TimeoutError])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.client.buttons, 0)


POSITIONLESS_COMMANDS = (
    ("mousePress", (1,), (150, 120, 1)),
    ("mouseDown", (1,), (150, 120, 1)),
    ("mouseUp", (1,), (150, 120, 0)),
    ("mouseScroll", ("down",), (150, 120, 1 << 4)),
    ("mouseDrag", (160, 130), (151, 121, 0)),
)


class TestFirstClick(unittest.TestCase):
    def setUp(self) -> None:
        self.client = make_client()
        handshake(self.client, 1, 1)
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.pointerEvent = mock.Mock()

    def clicks(self) -> list[tuple[int, int]]:
        return [c.args for c in self.client.pointerEvent.call_args_list if c.kwargs["buttonmask"]]

    def test_a_server_that_reports_no_position_is_waited_on_once_and_clicked_at_the_origin(
        self,
    ) -> None:
        self.client.mousePress(1)
        self.client.dataReceived(framebuffer_update([BLACK_PIXEL_AT_ORIGIN]))

        self.assertIs(self.client.mousePress(1).result, self.client)

        self.assertEqual(self.clicks(), [(0, 0), (0, 0)])
        self.client.framebufferUpdateRequest.assert_called_once()

    def test_a_desktop_size_alone_does_not_stop_a_click_waiting_for_the_position(self) -> None:
        self.client.dataReceived(
            framebuffer_update([rect(0, 0, 200, 200, Encoding.PSEUDO_DESKTOP_SIZE)])
        )
        self.client.mousePress(1)
        self.assertEqual(self.clicks(), [])

        whole_screen = rect(0, 0, 200, 200, Encoding.RAW, _pixel(0, 0, 0) * (200 * 200))
        self.client.dataReceived(framebuffer_update([POINTER_POS, whole_screen]))

        self.assertEqual(self.clicks(), [(150, 120)])

    def test_the_pixel_asked_for_is_not_kept_as_a_screen(self) -> None:
        self.client.mousePress(1)
        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.assertIsNone(self.client.screen)

    def test_a_pixel_that_arrives_after_the_timeout_is_not_kept(self) -> None:
        self.client.mousePress(1).addErrback(lambda _: None).cancel()
        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.assertIsNone(self.client.screen)

    def test_a_second_answer_is_not_kept(self) -> None:
        self.client.mousePress(1)
        for _ in range(2):
            self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.assertIsNone(self.client.screen)

    def test_an_incremental_capture_next_asks_for_the_whole_screen(self) -> None:
        self.client.mousePress(1)
        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.client.captureScreen(io.BytesIO(), incremental=True, format="PNG")

        self.client.framebufferUpdateRequest.assert_called_with(incremental=False)

    def test_a_click_after_a_late_answer_does_not_ask_again(self) -> None:
        self.client.mousePress(1).addErrback(lambda _: None).cancel()
        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))

        self.client.mousePress(1)

        self.assertEqual(self.clicks(), [(150, 120)])

    def test_a_capture_waits_past_the_pixels_of_clicks_that_timed_out(self) -> None:
        self.client.width = self.client.height = 200
        for _ in range(2):
            self.client.mousePress(1).addErrback(lambda _: None).cancel()
        captured: list = []
        self.client.captureScreen(io.BytesIO(), format="PNG").addCallback(captured.append)

        for _ in range(2):
            self.client.dataReceived(framebuffer_update([BLACK_PIXEL_AT_ORIGIN]))
        self.assertEqual(captured, [])

        whole = rect(0, 0, 200, 200, Encoding.RAW, _pixel(0, 0, 0) * 200 * 200)
        self.client.dataReceived(framebuffer_update([whole]))
        self.assertEqual(captured, [self.client])

    def test_an_incremental_capture_after_one_that_timed_out_asks_for_the_whole_screen(
        self,
    ) -> None:
        self.client.mousePress(1).addErrback(lambda _: None).cancel()
        self.client.captureScreen(io.BytesIO(), format="PNG").addErrback(lambda _: None).cancel()

        self.client.captureScreen(io.BytesIO(), incremental=True, format="PNG")

        self.client.framebufferUpdateRequest.assert_called_with(incremental=False)

    def test_a_capture_that_times_out_leaves_no_pixel_behind(self) -> None:
        self.client.width = self.client.height = 200
        self.client.mousePress(1).addErrback(lambda _: None).cancel()
        capture = self.client.captureScreen(io.BytesIO(), format="PNG")
        self.client.dataReceived(framebuffer_update([BLACK_PIXEL_AT_ORIGIN]))

        capture.addErrback(lambda _: None).cancel()

        self.assertIsNone(self.client.screen)

    def test_vmware_asks_for_the_whole_screen(self) -> None:
        self.client = make_client(VMWareClient)
        handshake(self.client, 1, 1)
        self.client.framebufferUpdateRequest = mock.Mock()
        self.client.mousePress(1)

        self.client.framebufferUpdateRequest.assert_called_once_with(incremental=False)

    def test_a_desktop_size_first_still_asks_for_one_pixel(self) -> None:
        self.client.mousePress(1)
        size = rect(0, 0, 200, 200, Encoding.PSEUDO_DESKTOP_SIZE)
        self.client.dataReceived(framebuffer_update([size]))
        self.client.framebufferUpdateRequest.assert_called_with(
            incremental=False, width=1, height=1
        )

        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))
        self.assertEqual(self.clicks(), [(150, 120)])

    def test_a_click_after_one_that_timed_out_asks_again(self) -> None:
        self.client.mousePress(1).addErrback(lambda _: None).cancel()

        self.client.mousePress(1)
        self.assertEqual(self.clicks(), [])

        self.client.dataReceived(framebuffer_update([POINTER_POS, BLACK_PIXEL_AT_ORIGIN]))
        self.assertEqual(self.clicks(), [(150, 120)])

    def test_a_capture_overtaking_a_click_does_not_send_the_next_to_the_origin(self) -> None:
        self.client.mousePress(1)
        self.client.captureScreen(io.BytesIO(), format="PNG")

        self.client.mousePress(1)

        self.assertEqual(self.clicks(), [])

    def test_a_click_after_a_move_does_not_wait(self) -> None:
        self.client.mouseMove(10, 20)
        self.client.pointerEvent.reset_mock()

        self.assertIs(self.client.mousePress(1).result, self.client)

        self.assertEqual(self.clicks(), [(10, 20)])
        self.client.framebufferUpdateRequest.assert_not_called()

    def test_cursor_server_does_not_wait_for_a_position_it_never_asked_for(self) -> None:
        self.client.factory.cursor = CursorMode.SERVER

        self.assertIs(self.client.mousePress(1).result, self.client)

        self.assertEqual(self.clicks(), [(0, 0)])
        self.client.framebufferUpdateRequest.assert_not_called()

    def test_a_click_still_waiting_when_the_connection_drops_fails(self) -> None:
        failures: list = []
        self.client.mousePress(1).addErrback(failures.append)

        self.client.connectionLost(mock.Mock())

        self.assertEqual([f.type for f in failures], [ConnectionLostError])
        self.assertEqual(self.clicks(), [])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(tests)
    for command, args, first_event in POSITIONLESS_COMMANDS:
        case = type(
            f"TestPositionless_{command}",
            (PositionlessCommand, unittest.TestCase),
            {"command": command, "args": args, "first_event": first_event},
        )
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


if __name__ == "__main__":
    unittest.main()
