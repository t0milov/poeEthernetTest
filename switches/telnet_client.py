"""Synchronous Telnet CLI for the lab switches. No automatic command replay."""
import re
import socket
import time
from contextlib import contextmanager


class StopRequested(Exception):
    pass


class SwitchError(RuntimeError):
    pass


def check_stop(event):
    if event is not None and event.is_set():
        raise StopRequested()


def wait(seconds, event):
    if event is None:
        time.sleep(seconds)
    elif event.wait(seconds):
        raise StopRequested()


# Prompts must end a line. A '#' in a banner or an interface description
# must not be mistaken for the end of a command.
PROMPT = re.compile(
    r"(?:^|[\r\n])\s*(user *name\s*:|login\s*:|password\s*:|"
    r"[\w./:-]+(?:\([^()\r\n]*\))?[>#])\s*\Z", re.I)
CLI_ERROR = re.compile(
    r"^\s*%\s*(?:invalid|incomplete|ambiguous|unknown|unrecognized|error|"
    r"authorization|access denied|permission|bad |command |failed|not |no such)", re.I | re.M)

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class TelnetClient:
    def __init__(self, sock, event, log, deadline=None):
        self.sock = sock
        self.event = event
        self.log = log
        self.deadline = deadline
        self.state = None
        self.prompt = ""

    def _decode(self, chunk):
        # Negotiations may straddle TCP packets. Accept server echo and
        # suppress-go-ahead, decline other options and skip subnegotiation.
        data = bytearray()
        for b in chunk:
            if self.state is None:
                if b == IAC:
                    self.state = IAC
                elif b != 0:
                    data.append(b)
            elif self.state == IAC:
                if b == IAC:
                    data.append(b)
                self.state = b if b in (DO, DONT, WILL, WONT, SB) else None
            elif self.state == SB:
                if b == IAC:
                    self.state = "subcommand"
            elif self.state == "subcommand":
                self.state = None if b == SE else SB
            else:
                if self.state == WILL:
                    self.sock.sendall(bytes((IAC, DO if b in (1, 3) else DONT, b)))
                elif self.state == DO:
                    self.sock.sendall(bytes((IAC, WILL if b == 3 else WONT, b)))
                self.state = None
        return data

    def exchange(self, line=None):
        check_stop(self.event)
        end = time.monotonic() + 15
        if self.deadline is not None:
            end = min(end, self.deadline)
        if time.monotonic() >= end:
            raise TimeoutError("Telnet session deadline reached")
        if line is not None:
            self.sock.sendall((line + "\r").encode())
        buf = bytearray()
        while time.monotonic() < end:
            check_stop(self.event)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("Telnet connection closed before prompt")
            buf.extend(self._decode(chunk))
            if len(buf) > 2_000_000:
                raise SwitchError("Telnet response too large")
            if not buf.rstrip().endswith((b":", b"#", b">")):
                continue
            text = buf.decode(errors="replace")
            match = PROMPT.search(text)
            if match:
                self.prompt = match[1]
                return text[:match.start()].strip()
        raise TimeoutError("Telnet timeout waiting for CLI prompt")

    def login(self, devices, snr=False):
        # Keep the entire authentication exchange out of debug logs.
        self.exchange()
        if self.prompt.lower().startswith(("user", "login")) and self.prompt.endswith(":"):
            self.exchange(devices.get("username", ""))
        if self.prompt.endswith(":"):
            if not self.prompt.lower().startswith("password"):
                raise SwitchError("Telnet username rejected")
            self.exchange(devices.get("password", ""))
        if not self.prompt.endswith(("#", ">")):
            raise SwitchError("Telnet login failed")
        if snr or self.prompt.endswith(">"):
            self.exchange("enable")
            if self.prompt.lower().startswith("password"):
                secret = devices.get("enable_password")
                if not secret:
                    raise SwitchError("Switch requires an enable password")
                self.exchange(secret)
        if not self.prompt.endswith("#") or "(" in self.prompt:
            raise SwitchError("Privileged EXEC access denied")
        self.command("terminal length 0")

    def command(self, cmd, expected="#"):
        result = self.exchange(cmd)
        if not self.prompt.endswith(expected) or CLI_ERROR.search(result):
            raise SwitchError(f"CLI rejected {cmd!r} or returned an unexpected prompt")
        if self.log and not cmd.startswith("show running-config"):
            self.log(f"{cmd}\n{result}")
        return result


class TelnetSwitch:
    snr = False
    allow_isolation = False

    def __init__(self, devices, event, log, debug=False):
        self.devices = devices
        self.event = event
        self.log = log
        self.debug = debug
        self.host = devices["poe_switch_host"]

    def restore_ports(self, original, apply, label):
        """Try one batch, then isolate failures so one bad port cannot block the rest."""
        if not original:
            return
        deadline = time.monotonic() + 45
        pending = dict(original)
        batches = [original] + [{p: value} for p, value in original.items()]
        for batch in batches:
            if time.monotonic() >= deadline:
                break
            try:
                with self.session(deadline) as cli:
                    apply(cli, batch)
            except (OSError, SwitchError) as exc:
                self.log(f"{label} restore error: {exc}")
                continue
            for p in batch:
                pending.pop(p)
            if not pending:
                self.log(f"Restored {label}: {original}")
                return
        details = ", ".join(f"{self.interface(p)}={v}" for p, v in pending.items())
        raise SwitchError(f"Check ports manually. Unconfirmed original {label}: {details}")

    @contextmanager
    def session(self, deadline=None):
        # Cleanup must still work after Stop, but is bounded by its own deadline.
        event = self.event if deadline is None else None
        for attempt in range(3):
            check_stop(event)
            timeout = 5 if deadline is None else min(5, deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError("Telnet cleanup deadline reached")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                sock.connect((self.host, 23))
                sock.settimeout(0.5)
                client = TelnetClient(sock, event, self.log if self.debug else None, deadline)
                client.login(self.devices, self.snr)
            except OSError as exc:
                sock.close()
                if attempt == 2 or deadline is not None:
                    raise
                self.log(f"Telnet {self.host}: {exc}. Retrying login...")
                wait(3, event)
            except BaseException:
                sock.close()
                raise
            else:
                try:
                    yield client
                finally:
                    sock.close()
                return
