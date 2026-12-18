import re
import socket

from .telnet_client import SwitchError, TelnetSwitch, wait

MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}")


class SnrSwitch(TelnetSwitch):
    snr = True
    allow_isolation = True

    @staticmethod
    def interface(port):
        return f"1/0/{port}"

    def clear_dynamic_macs(self, ports):
        with self.session() as cli:
            for p in ports:
                cli.command(f"clear mac-address-table dynamic interface ethernet 1/0/{p}")

    @staticmethod
    def _mac(cli, port):
        result = cli.command(f"show mac-address-table interface eth1/0/{port}")
        match = MAC_RE.search(result)
        return match[0] if match else None

    def read_macs(self, ports):
        with self.session() as cli:
            return {p: self._mac(cli, p) for p in ports}

    @staticmethod
    def _configure(cli, port, command):
        cli.command(f"int eth1/0/{port}")
        cli.command(command)
        cli.command("exit")

    def set_poe(self, ports, enabled):
        with self.session() as cli:
            cli.command("config", "(config)#")
            for p in ports:
                self._configure(cli, p, "power inline enable" if enabled else "no power inline enable")

    def read_link_states(self, ports):
        with self.session() as cli:
            cli.command("config", "(config)#")
            result = cli.command("show interface ethernet status")
        return {int(p) for p in re.findall(r"^\s*1/0/(\d+)\s+UP/UP", result, re.M)} & set(ports)

    @staticmethod
    def read_admin_states(cli, ports):
        states = {}
        for p in ports:
            result = cli.command(f"show running-config interface ethernet 1/0/{p}")
            if not re.search(rf"(?im)^\s*interface\s+eth(?:ernet)?\s*1/0/{p}\s*$", result):
                raise SwitchError(f"Cannot determine original Ethernet state of 1/0/{p}")
            states[p] = not re.search(r"(?im)^\s*shutdown\s*$", result)
        return states

    def _restore_admin(self, cli, original):
        cli.command("config", "(config)#")
        for p, enabled in original.items():
            self._configure(cli, p, "no shutdown" if enabled else "shutdown")
        cli.command("exit")
        if self.read_admin_states(cli, original) != original:
            raise SwitchError("SNR Ethernet state differs from original")

    def recover_macs(self, ports, missing, device_ip):
        recovered = {}
        touched = {}
        try:
            with self.session() as cli:
                original = self.read_admin_states(cli, ports)
                cli.command("config", "(config)#")
                for p in ports:
                    touched[p] = original[p]
                    self._configure(cli, p, "shutdown")
                for p in missing:
                    self._configure(cli, p, "no shutdown")
                    wait(5, self.event)
                    try:
                        with socket.create_connection((device_ip, 23), timeout=5):
                            pass
                    except OSError as exc:
                        self.log(f"Port 1/0/{p}: {device_ip}:23 unreachable: {exc}")
                    recovered[p] = self._mac(cli, p)
                    self._configure(cli, p, "shutdown")
        finally:
            self.restore_ports(touched, self._restore_admin, "SNR Ethernet admin states")
        return recovered
