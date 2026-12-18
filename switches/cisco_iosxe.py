"""IOS XE commands for one C9200L-24P-4G stack member."""
import re
import time
from functools import partial

from .telnet_client import SwitchError, TelnetSwitch, wait


def _require_ports(rows, ports, command):
    missing = sorted(set(ports) - rows.keys())
    if missing:
        raise SwitchError(f"Incomplete {command} response for ports {missing}")
    return {p: rows[p] for p in ports}


def parse_power(output, member, ports):
    rows = {}
    pattern = rf"^[ \t]*Gi{member}/0/(\d+)[ \t]+(\S+)[ \t]+(\S+)"
    for port, admin, oper in re.findall(pattern, output, re.M | re.I):
        admin = admin.lower()
        rows[int(port)] = ("never" if admin == "off" else admin, oper.lower())
    return _require_ports(rows, ports, "show power inline")


def parse_links(output, member, ports):
    rows = {}
    # A port description may itself contain 'connected'. Prefer the Status
    # column in the IOS XE table, including for unfamiliar down states.
    header = re.search(r"(?im)^Port +Name {2,}Status +Vlan\b", output)
    column = header[0].lower().index("status") if header else None
    vlan_column = header[0].lower().index("vlan") if header else None
    interface = re.compile(rf"^Gi{member}/0/(\d+)\s", re.I)
    compact = re.compile(
        r"(?:^|\s)(connected|notconnect|disabled|err-disabled|inactive|suspended|monitor|"
        r"nooper|channelDo|sfpAbsent|link-flap|faulty)(?=\s+(?:\d+|trunk|routed|unassigned)\b|$)", re.I)
    for line in output.splitlines():
        line = line.strip()
        match = interface.match(line)
        if not match:
            continue
        if column is not None:
            status = line[column:vlan_column].strip()
            if status:
                rows[int(match[1])] = status.lower()
        else:
            states = compact.findall(line)
            if states:
                rows[int(match[1])] = states[-1].lower()
    return _require_ports(rows, ports, "show interfaces status")


def parse_mac(output, interface):
    addresses = set()
    for line in output.splitlines():
        fields = line.lower().split()
        if "dynamic" not in fields or interface.lower() not in fields:
            continue
        match = re.search(r"\b[0-9a-fA-F]{4}(?:\.[0-9a-fA-F]{4}){2}\b", line)
        if match:
            raw = match[0].replace(".", "").lower()
            addresses.add(":".join(raw[i:i + 2] for i in range(0, 12, 2)))
    if len(addresses) > 1:
        raise SwitchError(f"{interface}: multiple dynamic MAC addresses, cannot identify device")
    return next(iter(addresses), None)


class CiscoSwitch(TelnetSwitch):
    def __init__(self, devices, event, log, debug=False):
        super().__init__(devices, event, log, debug)
        self.member = devices.get("stack_member", 1)
        self.original = {}
        self.touched = set()

    def interface(self, port):
        return f"Gi{self.member}/0/{port}"

    def _verify_member(self, cli):
        version = cli.command("show version")
        row = rf"^\s*\*?\s*{self.member}\s+\d+\s+C9200L-24P-4G(?:-E)?\s+"
        if not re.search(row, version, re.I | re.M):
            raise SwitchError(f"Cannot verify C9200L-24P-4G on stack member {self.member}")

    def _power(self, cli, ports):
        return parse_power(cli.command("show power inline"), self.member, ports)

    def clear_dynamic_macs(self, ports):
        # Finish all read-only checks before clearing or configuring any port.
        with self.session() as cli:
            self._verify_member(cli)
            power = self._power(cli, ports)
            links = parse_links(cli.command("show interfaces status"), self.member, ports)
            for p in ports:
                interface = self.interface(p)
                config = cli.command(f"show running-config interface {interface}")
                header = rf"(?im)^\s*interface\s+Gi(?:gabitEthernet)?{self.member}/0/{p}\s*$"
                if not re.search(header, config):
                    raise SwitchError(f"{interface}: cannot verify interface configuration")
                if links[p] in ("disabled", "err-disabled") or re.search(r"(?m)^\s*shutdown\s*$", config):
                    raise SwitchError(f"{interface}: Ethernet disabled")
                mode, oper = power[p]
                settings = [line.strip() for line in config.splitlines()
                            if line.strip().startswith("power inline ")]
                if mode not in ("auto", "never") or any(s != f"power inline {mode}" for s in settings):
                    raise SwitchError(f"{interface}: unsupported or limited PoE configuration")
                if oper not in ("on", "off"):
                    raise SwitchError(f"{interface}: PoE {oper}")
                self.original[p] = mode
            for p in ports:
                cli.command(f"clear mac address-table dynamic interface {self.interface(p)}")

    def read_macs(self, ports):
        with self.session() as cli:
            result = {}
            for p in ports:
                interface = self.interface(p)
                output = cli.command(f"show mac address-table dynamic interface {interface}")
                result[p] = parse_mac(output, interface)
            return result

    def read_link_states(self, ports):
        with self.session() as cli:
            rows = parse_links(cli.command("show interfaces status"), self.member, ports)
        for p, status in rows.items():
            if status != "connected":
                self.log(f"{self.interface(p)}: {status}")
        return {p for p, status in rows.items() if status == "connected"}

    def _apply(self, cli, desired, restoring=False):
        # On reconnect re-read the actual mode before deciding which commands to issue.
        self._verify_member(cli)
        current = self._power(cli, desired)
        changes = []
        for p, mode in desired.items():
            if p not in self.original or current[p][0] not in ("auto", "never"):
                raise SwitchError(f"{self.interface(p)}: unexpected PoE configuration")
            if current[p][0] != mode:
                changes.append(p)
        if changes:
            cli.command("configure terminal", "(config)#")
            for p in changes:
                cli.command(f"interface GigabitEthernet{self.member}/0/{p}", "(config-if)#")
                self.touched.add(p)  # The switch can apply the command before losing the connection.
                cli.command(f"power inline {desired[p]}", "(config-if)#")
                cli.command("exit", "(config)#")
            cli.command("end")
            current = self._power(cli, desired)

        # During rollback, restore admin mode even when no PD is connected.
        end = time.monotonic() + 15
        while True:
            pending = []
            for p, mode in desired.items():
                admin, oper = current[p]
                if not restoring and oper not in ("on", "off"):
                    raise SwitchError(f"{self.interface(p)}: PoE {oper}")
                target = "on" if mode == "auto" else "off"
                if admin != mode or (not restoring and oper != target):
                    pending.append(f"{self.interface(p)} {admin}/{oper}")
            if not pending:
                return
            if restoring or time.monotonic() >= end:
                raise SwitchError(f"PoE state not confirmed: {', '.join(pending)}")
            wait(1, self.event)
            current = self._power(cli, desired)

    def set_poe(self, ports, enabled):
        mode = "auto" if enabled else "never"
        for attempt in range(2):
            try:
                with self.session() as cli:
                    self._apply(cli, dict.fromkeys(ports, mode))
                return
            except OSError as exc:
                if attempt:
                    raise
                self.log(f"Telnet interrupted ({exc}). Reconnecting to check PoE state.")

    def restore(self):
        desired = {p: self.original[p] for p in sorted(self.touched)}
        self.restore_ports(desired, partial(self._apply, restoring=True), "Cisco PoE modes")
