import socket
import unittest
from unittest import TestCase, mock

from vncdotool.loggingproxy import VNCLoggingServerFactory, VNCLoggingServerProxy


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "needs AF_UNIX")
class TestIssue643(TestCase):
    """vnclog -s with a Unix socket path dials it over TCP.

    https://github.com/sibson/vncdotool/issues/643

    Expected: a socket path is dialled as a Unix socket, as `vncdo -s` does.
    Actual:   _connectOutbound calls reactor.connectTCP(path, port, ...),
              which fails once the first viewer connects.

    TRIAGE ARTIFACT -- this file is temporary. When the fix lands, move this
    test into tests/unit/test_loggingproxy.py (TestOutboundConnectDispatch),
    drop the expectedFailure marker, rename it for the behaviour it checks
    rather than the issue number, and delete this file.
    """

    def setUp(self) -> None:
        self.factory = VNCLoggingServerFactory("/tmp/vnc.sock", 0)
        self.factory.address_family = socket.AF_UNIX
        self.server_proxy = VNCLoggingServerProxy()
        self.server_proxy.transport = mock.Mock()
        self.server_proxy.factory = self.factory

    @unittest.expectedFailure
    def test_a_unix_socket_path_is_not_dialled_over_tcp(self) -> None:
        with mock.patch("vncdotool.loggingproxy.reactor") as mock_reactor, \
                mock.patch("vncdotool.loggingproxy.UNIXClientEndpoint", create=True):
            self.server_proxy._connectOutbound()

        mock_reactor.connectTCP.assert_not_called()
