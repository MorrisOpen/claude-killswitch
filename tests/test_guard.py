import os
import shutil
import tempfile
import unittest

import helpers  # noqa: F401
from killswitch import common, guard


def up(host="se-sto-wg-001", ip="185.65.135.1"):
    return {"reachable": True, "state": "connected", "hostname": host, "ipv4": ip}


def state(name, reachable=True):
    return {"reachable": reachable, "state": name}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved_paths = common.EVENTS_PATH, common.CONFIG_PATH, common.STATE_DIR
        common.EVENTS_PATH = os.path.join(self.tmp, "events.jsonl")
        common.CONFIG_PATH = os.path.join(self.tmp, "config.json")
        common.STATE_DIR = self.tmp
        self.saved_log = guard.log
        guard.log = lambda *_: None

        self.guard = guard.Guard(dry_run=True)
        self.guard.notify = lambda *_: None
        self.kills = 0

        def fake_kill_all():
            self.kills += 1
            return {}, 0.1, 0.1
        self.guard.killer.kill_all = fake_kill_all

    def tearDown(self):
        common.EVENTS_PATH, common.CONFIG_PATH, common.STATE_DIR = self.saved_paths
        guard.log = self.saved_log
        shutil.rmtree(self.tmp)

    def pass_stable_window(self):
        offset = self.guard.cfg["stable_seconds"] + 1
        self.guard.connected_since -= offset
        self.guard.last_trigger -= offset

    def test_start_on_connected_tunnel(self):
        self.guard.on_status(up())
        self.assertEqual(self.guard.phase(), "armed")
        self.assertEqual(self.kills, 0)

    def test_start_without_mullvad(self):
        self.guard.on_status(state("daemon unreachable", reachable=False))
        self.assertEqual(self.guard.phase(), "blocking")

    def test_failures(self):
        failures = [
            state("disconnecting"),
            state("connecting"),
            state("error"),
            state("daemon unreachable", reachable=False),
            up(host="de-ber-wg-001"),
            up(ip="185.65.135.99"),
        ]
        for failure in failures:
            with self.subTest(failure=failure):
                self.guard.on_status(up())
                self.pass_stable_window()
                self.kills = 0
                self.guard.on_status(failure)
                self.assertEqual(self.kills, 1)
                self.assertEqual(self.guard.phase(), "blocking")

    def test_repeated_status(self):
        self.guard.on_status(up())
        for _ in range(5):
            self.guard.on_status(up())
        self.guard.on_status({"reachable": True, "state": "connected", "hostname": "", "ipv4": ""})
        self.assertEqual(self.kills, 0)
        self.assertEqual(self.guard.vpn["hostname"], "se-sto-wg-001")

    def test_stable_window(self):
        self.guard.on_status(up())
        self.guard.on_status(state("connecting"))
        self.guard.on_status(up(host="se-sto-wg-003"))
        self.assertEqual(self.guard.phase(), "blocking")
        self.pass_stable_window()
        self.assertEqual(self.guard.phase(), "armed")

    def test_disabled(self):
        self.guard.on_status(up())
        self.guard.cfg["enabled"] = False
        self.guard.on_status(state("disconnected"))
        self.assertEqual(self.kills, 0)
        self.assertEqual(self.guard.phase(), "disabled")


if __name__ == "__main__":
    unittest.main()
