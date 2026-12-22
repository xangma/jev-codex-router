"""Loopback startup must work without a hostname resolver."""
import unittest
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch

from local_runtime import LocalServer


class LocalServerTests(unittest.TestCase):
    def test_bind_does_not_require_reverse_dns(self):
        with patch("socket.getfqdn", side_effect=AssertionError("unexpected reverse DNS")):
            with LocalServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
                self.assertEqual(server.server_name, "127.0.0.1")
                self.assertGreater(server.server_port, 0)
                self.assertEqual(server.server_address, (server.server_name, server.server_port))
