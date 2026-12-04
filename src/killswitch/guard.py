"""Decides when Claude is allowed to run, and kills it when it is not."""
import collections
import json
import os
import subprocess
import threading
import time

from . import common
from .common import log
from .procs import Killer, Scanner


class Guard:
    """Shared state of the service.

    Phases:
      armed     the tunnel has been up for stable_seconds with no failures; Claude may run
      blocking  the tunnel is down or recently failed; any Claude is killed on sight
      disabled  protection is switched off
    """

    def __init__(self, dry_run=False):
        self.cfg = common.load_config()
        self.dry_run = dry_run
        if self.cfg["arm_on_start"] and not self.cfg["enabled"] and not dry_run:
            self.cfg["enabled"] = True
            self.save_enabled(True)
            log("protection switched back on (arm_on_start)")

        self.scanner = Scanner(self.cfg)
        self.killer = Killer(self.scanner, dry_run)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.started = time.time()

        self.vpn = {"reachable": False, "state": "starting"}
        self.relay = None              # (hostname, ipv4) of the current good connection
        self.first_status = True
        self.connected_since = None    # time.monotonic()
        self.last_trigger = 0.0        # time.monotonic()
        self.last_logged_trigger = float("-inf")
        self.lockdown = None

        self.kills_total = 0
        self.last_kill_ms = None
        self.claude_running = 0
        self.events = collections.deque(maxlen=200)
        self.load_events()

    # state

    def tunnel_iface(self):
        return self.vpn.get("tunnel_if") or "wg0-mullvad"

    def connected(self, status=None):
        status = status or self.vpn
        return bool(status.get("reachable")) and status.get("state") == "connected"

    def stable_left(self, now=None):
        """Seconds until Claude is allowed again, or None if the tunnel is not up."""
        if not self.connected() or self.connected_since is None:
            return None
        now = now or time.monotonic()
        quiet_since = max(self.connected_since, self.last_trigger)
        return max(0.0, self.cfg["stable_seconds"] - (now - quiet_since))

    def is_safe(self):
        return self.stable_left() == 0

    def phase(self):
        if not self.cfg["enabled"]:
            return "disabled"
        return "armed" if self.is_safe() else "blocking"

    # input from the watchers

    def on_status(self, status):
        status = dict(status)
        reason = None
        with self.lock:
            prev = self.vpn
            first = self.first_status
            self.first_status = False
            now = time.monotonic()

            if self.connected(status):
                if not self.connected(prev):
                    # Starting up on a tunnel that is already connected: we have no
                    # history, and killing Claude on every service restart is pointless.
                    self.connected_since = now - self.cfg["stable_seconds"] if first else now
                    self.event("info", f"Mullvad connected: {status['hostname'] or 'relay pending'}")
                else:
                    reason = self.relay_change(status)
                    if not reason:
                        # location details can show up a little after the state change
                        for key in ("hostname", "ipv4", "ipv6", "country", "city"):
                            status[key] = status.get(key) or prev.get(key, "")
                if status.get("hostname"):
                    self.relay = (status["hostname"], status.get("ipv4", ""))
            else:
                self.connected_since = None
                if self.connected(prev):
                    reason = f"Mullvad {status['state']}"
                elif first:
                    self.event("info", f"Mullvad {status['state']}: Claude is blocked")
                elif status["state"] != prev.get("state"):
                    self.event("info", f"Mullvad {status['state']}")

            self.vpn = status
            self.changed.notify_all()

        if reason:
            self.trigger(reason, "mullvad")

    def relay_change(self, status):
        if not self.relay:
            return None
        host, ip = self.relay
        if host and status.get("hostname") and status["hostname"] != host:
            return f"relay changed {host} -> {status['hostname']}"
        if ip and status.get("ipv4") and status["ipv4"] != ip:
            return "exit IP changed"
        return None

    def trigger(self, reason, source):
        """The connection broke. Kill Claude right away, then record it."""
        now = time.monotonic()
        with self.lock:
            self.last_trigger = now
            enabled = self.cfg["enabled"]
        killed, signal_ms, dead_ms = self.killer.kill_all() if enabled else ({}, 0.0, None)

        if killed:
            self.record_kill("kill", reason, killed, signal_ms, dead_ms, source=source)
            self.notify("Claude closed", f"{reason}. Processes killed: {len(killed)}")
            self.last_logged_trigger = now
        elif now - self.last_logged_trigger > 3:
            # one failure usually arrives as several events within a few ms
            self.event("trigger", reason, source=source)
            self.last_logged_trigger = now
        with self.lock:
            self.changed.notify_all()

    def set_lockdown(self, value):
        with self.lock:
            if value != self.lockdown:
                self.lockdown = value
                self.changed.notify_all()

    def set_enabled(self, value):
        with self.lock:
            if self.cfg["enabled"] == value:
                return
            self.cfg["enabled"] = value
        self.save_enabled(value)
        self.event("info", "Protection on" if value else "Protection off")
        if value and not self.is_safe():
            self.enforce()

    def save_enabled(self, value):
        try:
            common.save_option("enabled", value)
        except OSError as e:
            log(f"cannot save config: {e!r}")

    # main loop

    def run(self, heartbeat):
        while True:
            heartbeat()
            try:
                self.step()
            except Exception as e:
                log(f"guard loop: {e!r}")
                time.sleep(0.5)

    def step(self):
        if self.first_status and time.time() - self.started < 4:
            # Wait for the first answer from Mullvad (normally a few ms) so that a
            # restart on a healthy tunnel kills nothing. No answer means blocking.
            time.sleep(0.02)
            return
        if self.cfg["enabled"] and not self.is_safe():
            self.enforce()
            with self.lock:
                self.claude_running = 0
            time.sleep(1 if self.dry_run else 0.08)
        else:
            procs, claude = self.killer.refresh()
            running = len(self.scanner.alive(procs, claude))
            with self.lock:
                if running != self.claude_running:
                    self.claude_running = running
                    self.changed.notify_all()
            time.sleep(0.3)

    def enforce(self):
        killed, signal_ms, dead_ms = self.killer.kill_all()
        if killed:
            self.record_kill("block", "Claude launch blocked: tunnel not stable", killed, signal_ms, dead_ms)
            self.notify("Claude blocked", "Mullvad is not stable. Launch denied.")

    # events and reporting

    def record_kill(self, kind, text, killed, signal_ms, dead_ms, **extra):
        with self.lock:
            self.kills_total += len(killed)
            self.last_kill_ms = round(signal_ms, 2)
        self.event(kind, text,
                   killed=len(killed),
                   ms=round(signal_ms, 2),
                   dead_ms=None if dead_ms is None else round(dead_ms, 2),
                   names=sorted(set(killed.values()))[:8],
                   dry=self.dry_run or None,
                   **extra)

    def load_events(self):
        try:
            with open(common.EVENTS_PATH) as f:
                lines = f.readlines()[-200:]
        except FileNotFoundError:
            return
        for line in lines:
            try:
                self.events.append(json.loads(line))
            except ValueError:
                pass
        self.kills_total = sum(e.get("killed", 0) for e in self.events)

    def event(self, kind, text, **extra):
        entry = {"t": time.time(), "kind": kind, "text": text, **extra}
        with self.lock:
            self.events.append(entry)
            self.changed.notify_all()
        log(f"[{kind}] {text}" + (f" {extra}" if extra else ""))
        try:
            os.makedirs(common.STATE_DIR, exist_ok=True)
            with open(common.EVENTS_PATH, "a") as f:
                f.write(json.dumps(entry) + "\n")
            if os.path.getsize(common.EVENTS_PATH) > 512 * 1024:
                with open(common.EVENTS_PATH) as f:
                    keep = f.readlines()[-300:]
                with open(common.EVENTS_PATH, "w") as f:
                    f.writelines(keep)
        except OSError:
            pass

    def notify(self, title, body):
        if not self.cfg["notify"]:
            return
        try:
            subprocess.Popen(
                ["notify-send", "-a", common.APP_NAME, "-u", "critical", "-i", common.APP_ID, title, body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass

    def snapshot(self):
        with self.lock:
            left = self.stable_left()
            return {
                "phase": self.phase(),
                "enabled": self.cfg["enabled"],
                "dry_run": self.dry_run,
                "mullvad": {k: self.vpn.get(k) for k in
                            ("reachable", "state", "hostname", "ipv4", "country", "city", "tunnel_if")},
                "lockdown": self.lockdown,
                "stable_remaining": round(left or 0.0, 1),
                "stable_seconds": self.cfg["stable_seconds"],
                "kills_total": self.kills_total,
                "last_kill_ms": self.last_kill_ms,
                "claude_running": self.claude_running,
                "uptime": int(time.time() - self.started),
                "events": list(self.events)[-80:],
            }
