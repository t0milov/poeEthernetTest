import threading
import unittest
from unittest.mock import Mock, patch

import eth_up_down_snr as app
from switches import CISCO, SNR, validate_config
from switches.cisco_iosxe import parse_links, parse_mac, parse_power
from switches.telnet_client import SwitchError
from tests.test_snr import config


class CiscoSocket:
    """Stateful switch with fragmented IAC negotiation, echo and mode changes."""
    def __init__(self, lab):
        self.lab = lab
        self.rx = bytearray(b"\xff\xfb\x01\xff\xfd\x18\xff\xfa\x18\x01\xff\xf0"
                            b"\r\nUser Access Verification\r\nUsername: ")
        self.mode = ""
        self.port = None
        self.closed = False

    def connect(self, address):
        assert address == ("192.0.2.1", 23)

    def settimeout(self, timeout):
        pass

    def close(self):
        self.closed = True

    def recv(self, size):
        n = min(size, 2 if self.rx.startswith(b"\xff") else 13)
        part = self.rx[:n]
        del self.rx[:n]
        return bytes(part)

    def sendall(self, data):
        if data.startswith(b"\xff"):
            self.lab.negotiations.add(data)
            return
        cmd = data.decode().strip()
        lab = self.lab
        lab.commands.append(cmd)
        output = ""
        if cmd == "tester":
            self.rx.extend(b"\r\nPassword: ")
            return
        if cmd == "private" and lab.auth != "direct":
            self.rx.extend(b"\r\nLab-1>")
            return
        if cmd == "enable" and lab.auth == "password":
            self.rx.extend(b"\r\nPassword: ")
            return
        if cmd in ("private", "enable", "secret", "terminal length 0"):
            pass
        elif cmd == "show version":
            output = f"Switch Ports Model SW Version\n* 2 28 {lab.model} 17.03.04"
        elif cmd == "show power inline":
            for p, mode in lab.modes.items():
                oper = "on" if mode == "auto" else "off"
                if lab.denied and mode == "auto":
                    oper = "power-deny"
                output += f"Gi2/0/{p} {mode} {oper} 0.0 n/a n/a 30.0\n"
        elif cmd == "show interfaces status":
            output = "Port Name Status Vlan Duplex Speed Type\n"
            for p in lab.modes:
                output += f"Gi2/0/{p} Test port {p} connected 1 a-full a-1000 10/100/1000BaseTX\n"
        elif cmd.startswith("show running-config interface "):
            p = int(cmd.split("/")[-1])
            output = f"interface GigabitEthernet2/0/{p}\n {lab.setting or 'power inline ' + lab.modes[p]}\nend"
        elif cmd.startswith("clear mac address-table dynamic interface Gi2/0/"):
            pass
        elif cmd.startswith("show mac address-table dynamic interface Gi2/0/"):
            p = int(cmd.split("/")[-1])
            if not lab.missing:
                output = f"   1    aabb.cc00.{p:04x}   DYNAMIC   Gi2/0/{p}"
        elif cmd == "configure terminal":
            self.mode = "(config)"
        elif cmd.startswith("interface GigabitEthernet2/0/"):
            assert self.mode == "(config)"
            self.port = int(cmd.split("/")[-1])
            self.mode = "(config-if)"
        elif cmd.startswith("power inline "):
            assert self.mode == "(config-if)"
            if lab.reject == cmd:
                output = "% Invalid input detected at '^' marker."
            else:
                lab.modes[self.port] = cmd.split()[-1]
                if cmd == lab.disconnect:
                    lab.disconnect = None
                    return
                if cmd == lab.stop:
                    lab.event.set()
        elif cmd == "exit":
            self.mode = "(config)"
        elif cmd == "end":
            self.mode = ""
        else:
            raise AssertionError(cmd)
        self.rx.extend(f"{cmd}\r\n{output}\r\nLab-1{self.mode}#".encode())


class CiscoTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["debug_snr"] = True
        self.cfg["devices_config"].update(switch_model=CISCO, stack_member=2,
                                          enable_password="secret", ports=[24, 1])
        self.auth = "password"
        self.model = "C9200L-24P-4G"
        self.modes = {1: "auto", 24: "never", 7: "auto"}
        self.original = self.modes.copy()
        self.sockets = []
        self.commands = []
        self.negotiations = set()
        self.report = Mock()
        self.disconnect = self.stop = self.reject = self.setting = None
        self.missing = self.denied = False
        self.event = threading.Event()

    def socket(self, *args):
        sock = CiscoSocket(self)
        self.sockets.append(sock)
        return sock

    def run_app(self):
        with patch("socket.socket", self.socket), patch("subprocess.run"), \
                patch.object(self.event, "wait", side_effect=lambda n: self.event.is_set()), \
                patch.object(app, "TSystemController", return_value=self.report):
            app.main(self.cfg, stop_event=self.event)
        return [c.args[0] for c in self.report.write_csv.call_args_list]

    def tearDown(self):
        self.assertTrue(all(s.closed for s in self.sockets))
        for secret in ("private", "secret"):
            self.assertNotIn(secret, str(self.report.write_log.call_args_list))

    def test_two_iterations(self):
        self.assertEqual(self.run_app(), [
            "#,param|dev,dev_24,dev_1,", "sn,serial,000024,000001,",
            "1,status,UP,UP,", ",total,1,1,", "2,status,UP,UP,", ",total,2,2,",
        ])
        self.assertEqual(self.negotiations, {b"\xff\xfd\x01", b"\xff\xfc\x18"})
        self.assertEqual(self.modes, {1: "never", 24: "never", 7: "auto"})
        self.assertEqual(self.commands.count("power inline auto"), 3)
        self.assertEqual(self.commands.count("power inline never"), 4)
        self.assertNotIn("shutdown", self.commands)
        self.assertEqual(self.commands.count("secret"), len(self.sockets))

    def test_direct_privileged_login(self):
        self.auth = "direct"
        self.run_app()
        self.assertNotIn("enable", self.commands)
        self.assertNotIn("secret", self.commands)

    def test_enable_no_password(self):
        self.auth = "enable"
        self.run_app()
        self.assertIn("enable", self.commands)
        self.assertNotIn("secret", self.commands)

    def test_password_required(self):
        self.cfg["devices_config"].pop("enable_password")
        with self.assertRaisesRegex(SwitchError, "enable password"):
            self.run_app()
        self.assertNotIn("configure terminal", self.commands)

    def test_unknown_model(self):
        self.model = "C9200L-48P-4G"
        with self.assertRaisesRegex(SwitchError, "stack member"):
            self.run_app()
        self.assertFalse(any(c.startswith(("clear", "configure")) for c in self.commands))

    def test_limit_rejected_before_writing(self):
        self.setting = "power inline auto max 15000"
        with self.assertRaisesRegex(SwitchError, "limited"):
            self.run_app()
        self.assertFalse(any(c.startswith(("clear", "configure")) for c in self.commands))

    def test_disconnect_rechecks_before_retry(self):
        self.disconnect = "power inline auto"
        self.run_app()
        self.assertEqual(self.commands.count("power inline auto"), 3)
        self.assertEqual(self.commands.count("tester"), len(self.sockets))

    def test_stop_restores_initial_modes(self):
        self.stop = "power inline never"
        self.run_app()
        self.assertTrue(self.event.is_set())
        self.assertEqual(self.modes, self.original)

    def test_no_mac_restores_without_isolation(self):
        self.missing = True
        self.cfg["devices_config"]["device_default_ip"] = "192.0.2.2"
        self.run_app()
        self.assertEqual(self.modes, self.original)
        self.assertNotIn("shutdown", self.commands)
        self.assertEqual(self.commands.count("show mac address-table dynamic interface Gi2/0/1"), 3)

    def test_cli_rejection_restores(self):
        self.reject = "power inline never"
        with self.assertRaisesRegex(SwitchError, "Check ports manually"):
            self.run_app()
        self.assertIn("CLI rejected", str(self.report.write_log.call_args_list))

    def test_denied_after_enable(self):
        self.modes = dict.fromkeys(self.modes, "never")
        self.denied = True
        with self.assertRaisesRegex(SwitchError, "power-deny"):
            self.run_app()
        self.assertEqual(set(self.modes.values()), {"never"})


class ParserTest(unittest.TestCase):
    def test_fixed_status_column_ignores_port_description(self):
        output = ("Port      Name               Status       Vlan       Duplex Speed Type\n"
                  "Gi1/0/1   connected          linkFault    1          auto   auto  copper\n"
                  "Gi1/0/2   backup line        connected    1          a-full 1000  copper")
        self.assertEqual(parse_links(output, 1, [1, 2]), {1: "linkfault", 2: "connected"})

    def test_link_descriptions_members_and_uplink(self):
        output = """Gi2/0/1   connected to desk   notconnect   1   auto auto
Gi2/0/24               connected    1   a-full a-1000
Gi2/0/3 Test err-disabled  1   auto auto
Gi2/1/1   connected  trunk auto auto
Gi1/0/1   connected  1 auto auto"""
        self.assertEqual(parse_links(output, 2, [1, 24, 3]),
                         {1: "notconnect", 24: "connected", 3: "err-disabled"})
        with self.assertRaises(SwitchError):
            parse_links(output, 2, [2])

    def test_power(self):
        self.assertEqual(parse_power("Gi1/0/1 off off 0", 1, [1]), {1: ("never", "off")})
        with self.assertRaises(SwitchError):
            parse_power("Gi1/1/1 auto on 10", 1, [1])

    def test_mac(self):
        output = "1 ABCD.EF00.0001 DYNAMIC Gi1/0/1\n1 0000.0000.0002 DYNAMIC Gi1/0/10"
        self.assertEqual(parse_mac(output, "Gi1/0/1"), "ab:cd:ef:00:00:01")
        with self.assertRaises(SwitchError):
            parse_mac(output + "\n2 0100.0200.0000 DYNAMIC Gi1/0/1", "Gi1/0/1")

    def test_config(self):
        cfg = config()
        self.assertEqual(validate_config(cfg), (SNR, [48]))
        devices = cfg["devices_config"]
        devices.update(switch_model=CISCO)
        for ports in ([25], [0], [True], [1, 1], [], ["1"], [48]):
            devices["ports"] = ports
            with self.assertRaises(ValueError):
                validate_config(cfg)
        devices["ports"] = [1]
        for field, value in (("switch_model", "unknown"), ("stack_member", "1/0"), ("username", "x\r")):
            with patch.dict(devices, {field: value}), self.assertRaises(ValueError):
                validate_config(cfg)
        cfg["test_config"]["iteration_time_limit"] = 70
        with self.assertRaises(ValueError):
            validate_config(cfg)
