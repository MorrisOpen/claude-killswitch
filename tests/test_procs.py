"""Kills a real process tree, but only throwaway processes this test starts itself."""
import os
import subprocess
import sys
import time
import unittest

import helpers  # noqa: F401
from killswitch import common
from killswitch.procs import Killer, Scanner, read_stat

NAME = "ks-test-target"

CHILD = """
import ctypes, subprocess, time
ctypes.CDLL(None).prctl(15, b"%s", 0, 0, 0)  # PR_SET_NAME: the scanner matches by comm
subprocess.Popen(["sleep", "60"])
subprocess.Popen(["sh", "-c", "sleep 61 & sleep 62 & wait"])
block = bytearray(256 * 1024 * 1024)
for i in range(0, len(block), 4096):
    block[i] = 1
time.sleep(60)
""" % NAME


def config():
    return dict(common.DEFAULT_CONFIG, comm_names=[NAME], exe_basenames=[],
                exe_substrings=[], cmdline_substrings=[])


class ReadStatTest(unittest.TestCase):
    def test_self(self):
        p = read_stat(os.getpid())
        self.assertEqual(p.pid, os.getpid())
        self.assertEqual(p.ppid, os.getppid())
        self.assertFalse(p.exiting)

    def test_missing(self):
        self.assertIsNone(read_stat(2 ** 31 - 1))


class KillerTest(unittest.TestCase):
    def setUp(self):
        self.proc = subprocess.Popen([sys.executable, "-I", "-c", CHILD])
        time.sleep(1.5)

    def tearDown(self):
        subprocess.run(["pkill", "-KILL", "-x", NAME], check=False)
        self.proc.wait(timeout=5)

    def test_kills_whole_tree_in_one_pass(self):
        killer = Killer(Scanner(config()))
        procs, claude = killer.refresh()
        self.assertEqual(len(claude), 1)
        self.assertEqual(len(killer.known), 5)  # target, sleep, sh and two more sleeps

        killed, signal_ms, dead_ms = killer.kill_all()
        self.assertEqual(len(killed), 5)
        self.assertIsNotNone(dead_ms)
        self.assertLess(signal_ms, 100)

        # later events of the same failure must not find anything left
        for _ in range(5):
            self.assertEqual(killer.kill_all()[0], {})
        self.assertEqual(self.proc.wait(timeout=2), -9)


if __name__ == "__main__":
    unittest.main()
