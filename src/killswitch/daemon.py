#!/usr/bin/env python3
"""Claude Kill Switch service.

Closes every Claude process as soon as the Mullvad tunnel fails, and keeps
Claude closed until the tunnel has been stable for a while.
"""
import argparse
import os
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from killswitch import common  # noqa: E402
from killswitch.common import log  # noqa: E402
from killswitch.control import ControlServer  # noqa: E402
from killswitch.guard import Guard  # noqa: E402
from killswitch.mullvad import StatusListener, StatusPoller  # noqa: E402
from killswitch.netwatch import NetWatcher  # noqa: E402
from killswitch.procs import Scanner  # noqa: E402


def sd_notify(message):
    """Send a message to systemd (sd_notify protocol). Does nothing outside systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(addr)
            sock.sendall(message.encode())
    except OSError:
        pass


class Watchdog:
    """Pings the systemd watchdog while every worker thread is alive.

    A dead watcher would leave the service running but blind. Going quiet
    makes systemd restart the whole service instead.
    """

    def __init__(self, workers):
        self.workers = workers
        self.last_ping = 0.0
        self.reported = False

    def __call__(self):
        now = time.monotonic()
        if now - self.last_ping < 2:
            return
        dead = [t.name for t in self.workers if not t.is_alive()]
        if dead:
            if not self.reported:
                log(f"thread(s) stopped: {', '.join(dead)}; waiting for systemd to restart the service")
                self.reported = True
            return
        self.last_ping = now
        sd_notify("WATCHDOG=1")


def print_scan():
    scanner = Scanner(common.load_config())
    t0 = time.perf_counter()
    procs, claude = scanner.scan()
    tree = scanner.tree(procs, claude)
    ms = (time.perf_counter() - t0) * 1000
    for pid in sorted(tree):
        print(f"{pid:>8}  {'claude' if pid in claude else 'child ':6}  {procs[pid].comm}")
    print(f"{len(claude)} Claude processes, {len(tree)} including children, scanned in {ms:.1f} ms")


def main():
    parser = argparse.ArgumentParser(description="Claude Kill Switch service")
    parser.add_argument("--dry-run", action="store_true", help="detect and log, but never send signals")
    parser.add_argument("--scan", action="store_true", help="list the processes treated as Claude and exit")
    args = parser.parse_args()

    if args.scan:
        print_scan()
        return

    guard = Guard(dry_run=args.dry_run)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log(f"started, pid {os.getpid()}, protection {'on' if guard.cfg['enabled'] else 'off'}"
        + (", dry run" if args.dry_run else ""))

    workers = [ControlServer(guard), NetWatcher(guard), StatusListener(guard), StatusPoller(guard)]
    for worker in workers:
        worker.start()
    sd_notify("READY=1")
    try:
        guard.run(heartbeat=Watchdog(workers))
    finally:
        try:
            os.unlink(common.SOCKET_PATH)
        except OSError:
            pass


if __name__ == "__main__":
    main()
