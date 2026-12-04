"""Watching the kernel routing tables over rtnetlink.

Link, IPv4 address and IPv4 route changes arrive here directly from the kernel,
usually before Mullvad itself reports that something is wrong.
"""
import errno
import socket
import struct
import threading
import time

from .common import log

NETLINK_ROUTE = 0
RTMGRP_LINK = 0x1
RTMGRP_IPV4_IFADDR = 0x10
RTMGRP_IPV4_ROUTE = 0x40

NLMSG_ERROR = 2
NLMSG_DONE = 3
NLM_F_REQUEST = 0x1
NLM_F_DUMP = 0x300

RTM_NEWLINK, RTM_DELLINK, RTM_GETLINK = 16, 17, 18
RTM_NEWADDR, RTM_DELADDR, RTM_GETADDR = 20, 21, 22
RTM_NEWROUTE, RTM_DELROUTE, RTM_GETROUTE = 24, 25, 26

IFF_UP = 0x1
IFF_LOWER_UP = 0x10000
IFLA_IFNAME = 3
IFA_ADDRESS = 1
IFA_LOCAL = 2
RTA_OIF = 4
RTA_GATEWAY = 5
RTA_PRIORITY = 6
RTA_TABLE = 15
RTN_UNICAST = 1
RT_TABLE_MAIN = 254

NLMSGHDR = struct.Struct("IHHII")
IFINFOMSG = struct.Struct("BxHiII")
IFADDRMSG = struct.Struct("BBBBI")
RTMSG = struct.Struct("BBBBBBBBI")


def align(n):
    return (n + 3) & ~3


def parse_attrs(buf, off, end):
    attrs = {}
    while off + 4 <= end:
        length, kind = struct.unpack_from("HH", buf, off)
        if length < 4:
            break
        attrs[kind & 0x3FFF] = buf[off + 4:off + length]
        off += align(length)
    return attrs


def u32(raw):
    return struct.unpack("I", raw[:4])[0]


def parse_messages(buf):
    """Yield (message type, info) for every message in a netlink datagram.

    info is None for messages we do not care about (IPv6, non-default routes).
    """
    off = 0
    while off + NLMSGHDR.size <= len(buf):
        length, kind, _, _, _ = NLMSGHDR.unpack_from(buf, off)
        if length < NLMSGHDR.size or off + length > len(buf):
            break
        body = off + NLMSGHDR.size
        end = off + length
        info = None

        if kind in (RTM_NEWLINK, RTM_DELLINK):
            _, _, index, flags, _ = IFINFOMSG.unpack_from(buf, body)
            attrs = parse_attrs(buf, body + IFINFOMSG.size, end)
            name = attrs.get(IFLA_IFNAME, b"").rstrip(b"\0").decode(errors="replace")
            info = {"idx": index, "flags": flags, "name": name}

        elif kind in (RTM_NEWADDR, RTM_DELADDR):
            family, prefix, _, _, index = IFADDRMSG.unpack_from(buf, body)
            attrs = parse_attrs(buf, body + IFADDRMSG.size, end)
            raw = attrs.get(IFA_LOCAL) or attrs.get(IFA_ADDRESS)
            if family == socket.AF_INET and raw:
                info = {"idx": index, "addr": f"{socket.inet_ntop(family, raw)}/{prefix}"}

        elif kind in (RTM_NEWROUTE, RTM_DELROUTE):
            family, dst_len, _, _, table, _, _, rtype, _ = RTMSG.unpack_from(buf, body)
            attrs = parse_attrs(buf, body + RTMSG.size, end)
            if RTA_TABLE in attrs:
                table = u32(attrs[RTA_TABLE])
            if family == socket.AF_INET and dst_len == 0 and rtype == RTN_UNICAST:
                info = {
                    "table": table,
                    "oif": u32(attrs[RTA_OIF]) if RTA_OIF in attrs else 0,
                    "gw": socket.inet_ntop(family, attrs[RTA_GATEWAY]) if RTA_GATEWAY in attrs else "",
                    "prio": u32(attrs[RTA_PRIORITY]) if RTA_PRIORITY in attrs else 0,
                }

        yield kind, info
        off += align(length)


def route_key(info):
    return info["table"], info["oif"], info["gw"], info["prio"]


class NetWatcher(threading.Thread):
    def __init__(self, guard):
        super().__init__(daemon=True, name="netlink")
        self.guard = guard
        self.links = {}      # ifindex -> [name, flags]
        self.addrs = set()   # (ifindex, "a.b.c.d/len")
        self.routes = set()  # default routes, see route_key()

    def run(self):
        while True:
            try:
                self.watch()
            except Exception as e:
                log(f"netlink: {e!r}, reopening")
                time.sleep(1)

    def watch(self):
        sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_ROUTE)
        with sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 21)
            sock.bind((0, RTMGRP_LINK | RTMGRP_IPV4_IFADDR | RTMGRP_IPV4_ROUTE))
            self.load_state()
            log(f"netlink: watching {self.watched()}")
            while True:
                try:
                    data = sock.recv(1 << 20)
                except OSError as e:
                    if e.errno != errno.ENOBUFS:
                        raise
                    # the kernel dropped events we never saw
                    self.guard.trigger("netlink buffer overflow", "net")
                    self.load_state()
                    continue
                watched = self.watched()
                for kind, info in parse_messages(data):
                    if self.guard.cfg["watch_netlink"]:
                        reason = self.check(kind, info, watched)
                        if reason:
                            self.guard.trigger(reason, "net")
                    self.apply(kind, info)

    def load_state(self):
        """Read current links, addresses and routes with dump requests."""
        self.links.clear()
        self.addrs.clear()
        self.routes.clear()
        requests = [
            (RTM_GETLINK, IFINFOMSG.pack(0, 0, 0, 0, 0)),
            (RTM_GETADDR, IFADDRMSG.pack(socket.AF_INET, 0, 0, 0, 0)),
            (RTM_GETROUTE, RTMSG.pack(socket.AF_INET, 0, 0, 0, 0, 0, 0, 0, 0)),
        ]
        sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_ROUTE)
        with sock:
            sock.settimeout(2)
            for seq, (kind, body) in enumerate(requests, 1):
                header = NLMSGHDR.pack(NLMSGHDR.size + len(body), kind, NLM_F_REQUEST | NLM_F_DUMP, seq, 0)
                sock.send(header + body)
                done = False
                while not done:
                    data = sock.recv(1 << 20)
                    for msg_kind, info in parse_messages(data):
                        if msg_kind in (NLMSG_DONE, NLMSG_ERROR):
                            done = True
                        self.apply(msg_kind, info)

    def apply(self, kind, info):
        if info is None:
            return
        if kind == RTM_NEWLINK:
            self.links[info["idx"]] = [info["name"], info["flags"]]
        elif kind == RTM_DELLINK:
            self.links.pop(info["idx"], None)
        elif kind == RTM_NEWADDR:
            self.addrs.add((info["idx"], info["addr"]))
        elif kind == RTM_DELADDR:
            self.addrs.discard((info["idx"], info["addr"]))
        elif kind == RTM_NEWROUTE:
            self.routes.add(route_key(info))
        elif kind == RTM_DELROUTE:
            self.routes.discard(route_key(info))

    def ignored(self, name):
        return name.startswith(tuple(self.guard.cfg["ignore_iface_prefixes"]))

    def watched(self):
        """{ifindex: "tunnel" | "uplink"}: the Mullvad interface and whatever carries the main default route."""
        tunnel = self.guard.tunnel_iface()
        out = {idx: "tunnel" for idx, (name, _) in self.links.items() if name == tunnel}
        for table, oif, _, _ in self.routes:
            if table == RT_TABLE_MAIN and oif in self.links and not self.ignored(self.links[oif][0]):
                out.setdefault(oif, "uplink")
        return out

    def check(self, kind, info, watched):
        """Return why this event breaks the connection, or None if it does not.

        Must be called before apply(), since it compares against the previous state.
        """
        if info is None:
            return None

        if kind in (RTM_NEWLINK, RTM_DELLINK):
            role = watched.get(info["idx"])
            if not role:
                return None
            name = info["name"] or self.links.get(info["idx"], ["?"])[0]
            if kind == RTM_DELLINK:
                return f"{role} {name} removed"
            old_flags = self.links.get(info["idx"], [name, 0])[1]
            need = IFF_UP if role == "tunnel" else IFF_UP | IFF_LOWER_UP
            if old_flags & need == need and info["flags"] & need != need:
                return f"{role} {name} went down"
            return None

        if kind in (RTM_NEWADDR, RTM_DELADDR):
            role = watched.get(info["idx"])
            if not role:
                return None
            name = self.links.get(info["idx"], ["?"])[0]
            known = (info["idx"], info["addr"]) in self.addrs
            if kind == RTM_DELADDR and known:
                return f"{role} {name} lost address"
            if kind == RTM_NEWADDR and not known:
                return f"{role} {name} got new address"
            return None

        if kind in (RTM_NEWROUTE, RTM_DELROUTE):
            tunnel_idx = next((idx for idx, role in watched.items() if role == "tunnel"), None)
            via_tunnel = tunnel_idx is not None and info["oif"] == tunnel_idx
            if info["table"] != RT_TABLE_MAIN and not via_tunnel:
                return None
            if not via_tunnel and self.ignored(self.links.get(info["oif"], [""])[0]):
                return None
            what = "tunnel default route" if via_tunnel else "default route"
            known = route_key(info) in self.routes
            if kind == RTM_DELROUTE and known:
                return f"{what} removed"
            if kind == RTM_NEWROUTE and not known:
                return f"{what} changed"
        return None
