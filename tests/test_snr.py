"""Black-box regression for the original GUI/JSON entry point."""
import unittest
from unittest.mock import patch, Mock

import eth_up_down_snr as app


class SnrSocket:
    def __init__(self, device):
        self.device = device
        self.response = b"Username:"
        self.closed = False

    def connect(self, address):
        assert address == ("192.0.2.1", 23)

    def settimeout(self, timeout):
        pass

    def close(self):
        self.closed = True

    def recv(self, size):
        if not self.response:
            raise TimeoutError
        data, self.response = self.response[:size], self.response[size:]
        return data

    def sendall(self, data):
        cmd = data.decode().strip()
        self.device.commands.append(cmd)
        output = ""
        prompt = "SNR#"
        if cmd == "tester":
            prompt = "Password:"
        elif cmd == "config":
            prompt = "SNR(config)#"
        elif cmd.startswith("show mac-address-table"):
            output = self.device.mac()
        elif cmd == "show interface ethernet status":
            output = self.device.status()
        elif cmd.startswith("show running-config interface"):
            output = "interface Ethernet1/0/48\n!"
        self.response = (output + "\r\n" + prompt).encode()


def config():
    return {
        "devices_config": dict(poe_switch_host="192.0.2.1", username="tester",
                               password="private", ports=[48]),
        "test_config": dict(iteration_number=2, power_off_duration=10,
                            power_on_duration=70, iteration_time_limit=72, extra_time_limit=300)
    }


class SnrTest(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.mac = Mock(return_value="aa-bb-cc-00-00-01")
        self.status = Mock(return_value="1/0/48 UP/UP")
        self.report = Mock()
        self.now = 0
        self.cfg = config()

    def sleep(self, seconds):
        self.now += seconds

    def run_app(self):
        with patch("socket.socket", side_effect=lambda *a: SnrSocket(self)), \
                patch("subprocess.run"), patch("time.sleep", self.sleep), \
                patch("time.time", lambda: self.now), patch("time.monotonic", lambda: self.now), \
                patch.object(app, "TSystemController", return_value=self.report):
            app.main(self.cfg)
        return [c.args[0] for c in self.report.write_csv.call_args_list]

    def test_legacy_config_commands_and_csv(self):
        self.assertEqual(self.run_app(), [
            "#,param|dev,dev_48,", "sn,serial,000001,", "1,status,UP,", ",total,1,",
            "2,status,UP,", ",total,2,",
        ])
        commands = [c for c in self.commands if c not in
                    ("tester", "private", "enable", "terminal length 0", "config")]
        on = ["int eth1/0/48", "power inline enable", "exit"]
        cycle = on + ["show interface ethernet status", "int eth1/0/48",
                      "no power inline enable", "exit"]
        self.assertEqual(commands, ["clear mac-address-table dynamic interface ethernet 1/0/48"]
                         + on + ["show mac-address-table interface eth1/0/48"] + cycle * 2)

    def test_monitor_recovery_and_bad_devices(self):
        self.status.side_effect = ["1/0/48 DOWN/DOWN", "1/0/48 UP/UP"]
        self.assertEqual(self.run_app()[2:], [
            "1,status,DOWN,", ",total,0,", "2,status,UP,", ",total,1,",
            "bad_devices,#,port,sn,successful_iterations,", "1,48,000001,1,",
        ])
        self.assertNotIn("no power inline enable", self.commands)

    def test_three_attempts_without_device_ip(self):
        self.mac.return_value = ""
        self.assertEqual(self.run_app(), ["#,param|dev,dev_48,"])
        self.assertEqual(self.mac.call_count, 3)
        self.assertNotIn("shutdown", self.commands)

    def test_permanent_exclusion(self):
        self.status.return_value = "1/0/48 DOWN/DOWN"
        self.cfg["test_config"]["extra_time_limit"] = 0
        self.assertEqual(self.run_app()[-1], "1,48,000001,0,")
        self.assertEqual(self.status.call_count, 1)

    def test_recovery_after_tcp_refusal(self):
        self.cfg["devices_config"]["device_default_ip"] = "192.0.2.2"
        self.mac.side_effect = ["", "", "", "aa:bb:cc:00:00:11"]
        with patch("socket.create_connection", side_effect=ConnectionRefusedError) as connect:
            self.assertEqual(self.run_app()[1], "sn,serial,000017,")
        connect.assert_called_once_with(("192.0.2.2", 23), timeout=5)
        self.assertEqual([c for c in self.commands if "shutdown" in c],
                         ["shutdown", "no shutdown", "shutdown", "no shutdown"])

    def test_stop_during_isolation_restores_both_ports(self):
        from switches.snr import SnrSwitch
        from switches.telnet_client import StopRequested
        import threading

        event = threading.Event()
        driver = SnrSwitch(self.cfg["devices_config"], event, self.report.write_log)
        states = {1: True, 2: False}
        original = states.copy()

        def respond(cmd, *args):
            if cmd.startswith("show running-config interface"):
                port = int(cmd.split("/")[-1])
                return f"interface Ethernet1/0/{port}\n" + ("" if states[port] else " shutdown")
            if cmd.startswith("int eth"):
                self.port = int(cmd.split("/")[-1])
            if cmd in ("shutdown", "no shutdown"):
                states[self.port] = cmd == "no shutdown"
                if states == {1: False, 2: True}:
                    event.set()

        with patch("socket.socket", side_effect=lambda *a: SnrSocket(self)), \
                patch("switches.telnet_client.TelnetClient.command", side_effect=respond), \
                self.assertRaises(StopRequested):
            driver.recover_macs([1, 2], [2], "192.0.2.2")
        self.assertTrue(event.is_set())
        self.assertEqual(states, original)
