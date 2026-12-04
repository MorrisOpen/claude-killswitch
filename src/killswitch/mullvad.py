"""Mullvad tunnel state, from the mullvad CLI."""
import json
import subprocess
import threading
import time

from .common import log

UNREACHABLE = {"reachable": False, "state": "daemon unreachable"}


def parse_status(obj):
    """Turn `mullvad status -j` output into a flat dict.

    The shape depends on the state: "details" is an object while connected,
    a string such as "reconnect" while disconnecting, and null otherwise.
    """
    if isinstance(obj, str):
        obj = {"state": obj}
    if not isinstance(obj, dict):
        return {"reachable": True, "state": "unknown"}

    details = obj.get("details")
    details = details if isinstance(details, dict) else {}
    location = details.get("location")
    location = location if isinstance(location, dict) else {}
    endpoint = details.get("endpoint")
    endpoint = endpoint if isinstance(endpoint, dict) else {}

    return {
        "reachable": True,
        "state": str(obj.get("state", "unknown")).lower(),
        "hostname": location.get("hostname") or "",
        "ipv4": location.get("ipv4") or "",
        "ipv6": location.get("ipv6") or "",
        "country": location.get("country") or "",
        "city": location.get("city") or "",
        "tunnel_if": endpoint.get("tunnel_interface") or "",
    }


class StatusListener(threading.Thread):
    """Follows `mullvad status -j listen`, which prints a line on every state change."""

    def __init__(self, guard):
        super().__init__(daemon=True, name="mullvad-listen")
        self.guard = guard

    def run(self):
        while True:
            try:
                self.listen()
            except Exception as e:
                log(f"mullvad listen: {e!r}")
            self.guard.on_status(UNREACHABLE)
            time.sleep(1)

    def listen(self):
        proc = subprocess.Popen(["mullvad", "status", "-j", "listen"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                status = parse_status(json.loads(line))
            except ValueError:
                log(f"mullvad listen: cannot parse {line[:200]!r}")
                status = {"reachable": True, "state": "unparsed event"}
            self.guard.on_status(status)
        proc.wait()


class StatusPoller(threading.Thread):
    """Asks for the status once a second, in case the listener misses something."""

    def __init__(self, guard):
        super().__init__(daemon=True, name="mullvad-poll")
        self.guard = guard

    def run(self):
        tick = 0
        while True:
            self.guard.on_status(self.status())
            if tick % 15 == 0:
                self.guard.set_lockdown(self.lockdown())
            tick += 1
            time.sleep(1)

    @staticmethod
    def status():
        try:
            out = subprocess.run(["mullvad", "status", "-j"], capture_output=True, timeout=3).stdout
            return parse_status(json.loads(out))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return UNREACHABLE

    @staticmethod
    def lockdown():
        try:
            out = subprocess.run(["mullvad", "lockdown-mode", "get"],
                                 capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.strip().endswith("on")
