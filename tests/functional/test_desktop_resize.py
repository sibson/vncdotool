from PIL import Image

from .utils import (
    HOST,
    LIBVNCSERVER_EXAMPLE,
    TIGERVNC_RESIZE,
    FleetTestCase,
    distinct_colours,
    has_expected_content,
    normalize_size,
    port_open,
    run_vncdo,
    screenshot_dir,
)

FLOOR_SIZE = (640, 480)
RESIZED_SIZE = (800, 600)


class TestDesktopResize(FleetTestCase):
    server = LIBVNCSERVER_EXAMPLE

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(normalize_size, LIBVNCSERVER_EXAMPLE)

    def test_mid_session_resize_is_decoded(self) -> None:
        """Each capture's size reflects the server's actual PSEUDO_DESKTOP_SIZE
        rectangle decoded onto the client's framebuffer, not the size
        ServerInit negotiated at connect time.
        """
        floor_png = screenshot_dir() / f"{LIBVNCSERVER_EXAMPLE.name}-resize-floor.png"
        resized_png = screenshot_dir() / f"{LIBVNCSERVER_EXAMPLE.name}-resize-grown.png"

        result = run_vncdo(
            LIBVNCSERVER_EXAMPLE,
            "key", "down",
            "key", "down",
            "pause", "0.5",
            "capture", str(floor_png),
            "key", "up",
            "pause", "0.5",
            "capture", str(resized_png),
        )
        self.assertEqual(
            result.returncode, 0,
            f"{LIBVNCSERVER_EXAMPLE.name}: vncdo exited {result.returncode}, stderr:\n{result.stderr}",
        )

        with Image.open(floor_png) as image:
            self.assertEqual(
                image.size, FLOOR_SIZE,
                f"{LIBVNCSERVER_EXAMPLE.name}: two Downs did not floor the framebuffer at {FLOOR_SIZE}",
            )
            colours = distinct_colours(image)

        self.assertTrue(
            has_expected_content(LIBVNCSERVER_EXAMPLE, colours),
            f"{LIBVNCSERVER_EXAMPLE.name}: floor capture is a single flat colour, no screen content was decoded",
        )

        with Image.open(resized_png) as image:
            self.assertEqual(
                image.size, RESIZED_SIZE,
                f"{LIBVNCSERVER_EXAMPLE.name}: one Up from the floor did not grow the framebuffer to {RESIZED_SIZE}",
            )
            colours = distinct_colours(image)

        self.assertTrue(
            has_expected_content(LIBVNCSERVER_EXAMPLE, colours),
            f"{LIBVNCSERVER_EXAMPLE.name}: resized capture is a single flat colour, no screen content was decoded",
        )


class TestClientInitiatedResize(FleetTestCase):
    """TigerVNC's Xvnc is the fleet's only server that grants SetDesktopSize."""

    server = TIGERVNC_RESIZE
    GROWN = (320, 240)
    SHRUNK = (288, 216)

    def resize_to(self, size: tuple, png_name: str) -> Image.Image:
        png = screenshot_dir() / png_name
        result = run_vncdo(
            self.server,
            "resize", str(size[0]), str(size[1]),
            "capture", str(png),
        )
        self.assertEqual(
            result.returncode, 0,
            f"{self.server.name}: vncdo exited {result.returncode}, stderr:\n{result.stderr}",
        )
        return Image.open(png)

    def test_resize_changes_the_framebuffer_the_server_serves(self) -> None:
        with self.resize_to(self.GROWN, "tigervnc-setdesktopsize-grown.png") as image:
            self.assertEqual(image.size, self.GROWN)

        with self.resize_to(self.SHRUNK, "tigervnc-setdesktopsize-shrunk.png") as image:
            self.assertEqual(image.size, self.SHRUNK)
            self.assertTrue(
                has_expected_content(self.server, distinct_colours(image)),
                f"{self.server.name}: capture after a resize is a single flat colour",
            )

    def test_a_refusing_server_reports_it_rather_than_going_quiet(self) -> None:
        if not port_open(HOST, LIBVNCSERVER_EXAMPLE.port):
            self.fail(
                f"{LIBVNCSERVER_EXAMPLE.name} not reachable on {HOST}:{LIBVNCSERVER_EXAMPLE.port} -- "
                f"{LIBVNCSERVER_EXAMPLE.how_to_start}"
            )
        result = run_vncdo(LIBVNCSERVER_EXAMPLE, "resize", "320", "240")

        self.assertNotEqual(
            result.returncode, 0,
            f"{LIBVNCSERVER_EXAMPLE.name}: vncdo reported a resize it did not get:\n"
            f"{result.stdout}",
        )
        self.assertIn("resize", result.stderr.lower())
