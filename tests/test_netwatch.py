import socket
import struct
import unittest

import helpers  # noqa: F401
from killswitch import common
from killswitch import netwatch as nw

UP = nw.IFF_UP | nw.IFF_LOWER_UP
MULLVAD_TABLE = 1836018789


class FakeGuard:
    cfg = common.DEFAULT_CONFIG

    @staticmethod
    def tunnel_iface():
        return "wg0-mullvad"


class CheckTest(unittest.TestCase):
    """eth0 is the uplink (index 2), wg0-mullvad the tunnel (index 9)."""

    def setUp(self):
        self.w = nw.NetWatcher(FakeGuard())
        self.w.links = {1: ["lo", UP], 2: ["eth0", UP], 9: ["wg0-mullvad", UP], 20: ["docker0", UP]}
        self.w.addrs = {(2, "192.168.1.50/24"), (9, "10.64.0.5/32")}
        self.w.routes = {(254, 2, "192.168.1.1", 100), (MULLVAD_TABLE, 9, "", 0)}
        self.watched = self.w.watched()

    def check(self, kind, **info):
        return self.w.check(kind, info, self.watched)

    def route(self, kind, table=254, oif=2, gw="192.168.1.1", prio=100):
        return self.check(kind, table=table, oif=oif, gw=gw, prio=prio)

    def test_watched(self):
        self.assertEqual(self.watched, {2: "uplink", 9: "tunnel"})

    def test_failures(self):
        self.assertTrue(self.check(nw.RTM_NEWLINK, idx=2, flags=nw.IFF_UP, name=""))
        self.assertTrue(self.check(nw.RTM_NEWLINK, idx=9, flags=0, name=""))
        self.assertTrue(self.check(nw.RTM_DELLINK, idx=9, flags=0, name="wg0-mullvad"))
        self.assertTrue(self.check(nw.RTM_DELADDR, idx=2, addr="192.168.1.50/24"))
        self.assertTrue(self.check(nw.RTM_NEWADDR, idx=2, addr="192.168.1.77/24"))
        self.assertTrue(self.route(nw.RTM_DELROUTE))
        self.assertTrue(self.route(nw.RTM_NEWROUTE, gw="192.168.1.254"))
        self.assertTrue(self.route(nw.RTM_DELROUTE, table=MULLVAD_TABLE, oif=9, gw="", prio=0))

    def test_noise(self):
        self.assertIsNone(self.check(nw.RTM_NEWLINK, idx=2, flags=UP, name=""))
        self.assertIsNone(self.check(nw.RTM_NEWADDR, idx=2, addr="192.168.1.50/24"))
        self.assertIsNone(self.route(nw.RTM_NEWROUTE))
        self.assertIsNone(self.check(nw.RTM_NEWLINK, idx=20, flags=0, name=""))
        self.assertIsNone(self.check(nw.RTM_DELADDR, idx=20, addr="172.17.0.1/16"))


def attr(kind, payload):
    length = 4 + len(payload)
    return struct.pack("HH", length, kind) + payload + b"\0" * (nw.align(length) - length)


def message(kind, body):
    return nw.NLMSGHDR.pack(nw.NLMSGHDR.size + len(body), kind, 0, 0, 0) + body


class ParseTest(unittest.TestCase):
    def test_link(self):
        body = nw.IFINFOMSG.pack(0, 1, 3, UP, 0) + attr(nw.IFLA_IFNAME, b"eth0\0")
        [(kind, info)] = nw.parse_messages(message(nw.RTM_NEWLINK, body))
        self.assertEqual(kind, nw.RTM_NEWLINK)
        self.assertEqual(info, {"idx": 3, "flags": UP, "name": "eth0"})

    def test_address(self):
        body = nw.IFADDRMSG.pack(socket.AF_INET, 24, 0, 0, 2) + attr(nw.IFA_LOCAL, socket.inet_aton("10.0.0.7"))
        [(_, info)] = nw.parse_messages(message(nw.RTM_NEWADDR, body))
        self.assertEqual(info, {"idx": 2, "addr": "10.0.0.7/24"})

    def test_default_route(self):
        body = (nw.RTMSG.pack(socket.AF_INET, 0, 0, 0, 254, 0, 0, nw.RTN_UNICAST, 0)
                + attr(nw.RTA_OIF, struct.pack("I", 2))
                + attr(nw.RTA_GATEWAY, socket.inet_aton("10.0.0.1"))
                + attr(nw.RTA_PRIORITY, struct.pack("I", 100)))
        [(_, info)] = nw.parse_messages(message(nw.RTM_NEWROUTE, body))
        self.assertEqual(info, {"table": 254, "oif": 2, "gw": "10.0.0.1", "prio": 100})

    def test_ignores_non_default_routes_and_ipv6(self):
        subnet = nw.RTMSG.pack(socket.AF_INET, 24, 0, 0, 254, 0, 0, nw.RTN_UNICAST, 0)
        ipv6 = nw.IFADDRMSG.pack(socket.AF_INET6, 64, 0, 0, 2) + attr(nw.IFA_ADDRESS, b"\0" * 16)
        data = message(nw.RTM_NEWROUTE, subnet) + message(nw.RTM_NEWADDR, ipv6)
        self.assertEqual([info for _, info in nw.parse_messages(data)], [None, None])


if __name__ == "__main__":
    unittest.main()
