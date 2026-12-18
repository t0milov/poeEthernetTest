import socket
import unittest
from unittest.mock import Mock, patch

from switches.telnet_client import SwitchError, TelnetClient


class TelnetTest(unittest.TestCase):
    def test_incomplete_data_is_not_a_successful_response(self):
        sock = Mock()
        sock.recv.side_effect = [b"Gi1/0/1 auto on 15.4\r\n", socket.timeout()]
        client = TelnetClient(sock, None, None)
        with patch("time.monotonic", side_effect=[0, 0, 1, 2, 16]):
            with self.assertRaises(TimeoutError):
                client.command("show power inline")
        sock.sendall.assert_called_once_with(b"show power inline\r")

    def test_login_denied(self):
        sock, log = Mock(), Mock()
        sock.recv.side_effect = [b"Username: ", b"Password: ", b"% Login invalid\r\nUsername: "]
        with self.assertRaisesRegex(SwitchError, "login failed"):
            TelnetClient(sock, None, log).login({"username": "tester", "password": "secret"})
        log.assert_not_called()
        self.assertEqual(sock.sendall.call_count, 2)

    def test_fragmented_negotiation_and_response(self):
        sock = Mock()
        sock.recv.side_effect = [b"\xff", b"\xfb", b"\x01", b"\xff\xfa\x18",
                                 b"\x01\xff", b"\xf0Gi1/0/1 Test #",
                                 b" connected 1\r\nLab", b"(config-if)#"]
        client = TelnetClient(sock, None, None)
        output = client.command("show interfaces status", "(config-if)#")
        self.assertEqual(output, "Gi1/0/1 Test # connected 1")
        self.assertEqual(sock.sendall.call_args_list[-1].args[0], b"\xff\xfd\x01")
