"""Finding Claude processes and killing them."""
import collections
import os
import select
import signal
import threading
import time

# Set by the kernel once a task has started exiting. A large process can stay
# visible in /proc for several milliseconds after SIGKILL while its memory is freed.
PF_EXITING = 0x4


class ProcInfo:
    __slots__ = ("pid", "ppid", "start", "comm", "state", "exiting")

    def __init__(self, pid, ppid, start, comm, state, exiting):
        self.pid = pid
        self.ppid = ppid
        self.start = start
        self.comm = comm
        self.state = state
        self.exiting = exiting


def read_stat(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            data = f.read()
    except OSError:
        return None
    # comm is wrapped in parentheses and may itself contain spaces or ")"
    lp = data.find(b"(")
    rp = data.rfind(b")")
    if lp < 0 or rp < 0:
        return None
    comm = data[lp + 1:rp].decode("utf-8", "replace")
    fields = data[rp + 2:].split()
    try:
        return ProcInfo(
            pid=pid,
            ppid=int(fields[1]),
            start=int(fields[19]),
            comm=comm,
            state=fields[0].decode(),
            exiting=bool(int(fields[6]) & PF_EXITING),
        )
    except (IndexError, ValueError):
        return None


def ancestors(pid):
    out = set()
    while pid > 1:
        p = read_stat(pid)
        if not p:
            break
        out.add(pid)
        pid = p.ppid
    return out


class Scanner:
    def __init__(self, cfg):
        self.uid = os.getuid()
        # never touch ourselves or whatever started us
        self.protected = ancestors(os.getpid()) | {os.getpid(), 1}
        self.comm_names = frozenset(cfg["comm_names"])
        self.exe_names = frozenset(cfg["exe_basenames"])
        self.exe_parts = tuple(cfg["exe_substrings"])
        self.cmdline_parts = tuple(s.encode() for s in cfg["cmdline_substrings"])

    def is_claude(self, pid, comm):
        if comm in self.comm_names:
            return True
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return False
        exe = exe.removesuffix(" (deleted)")
        base = os.path.basename(exe)
        if base in self.exe_names or any(part in exe for part in self.exe_parts):
            return True
        # npm installs of Claude Code run as plain node
        if base.startswith(("node", "bun", "deno")) or comm in ("node", "bun", "MainThread"):
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmdline = f.read(8192)
            except OSError:
                return False
            return any(part in cmdline for part in self.cmdline_parts)
        return False

    def scan(self):
        """Return ({pid: ProcInfo}, claude_pids) for processes of the current user."""
        procs = {}
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat(follow_symlinks=False).st_uid != self.uid:
                    continue
            except OSError:
                continue
            p = read_stat(int(entry.name))
            if p and p.state != "Z":
                procs[p.pid] = p
        # An exiting Claude stays in the result: its children are still alive
        # and have to be found through it.
        claude = {pid for pid, p in procs.items()
                  if pid not in self.protected and self.is_claude(pid, p.comm)}
        return procs, claude

    def tree(self, procs, roots):
        children = collections.defaultdict(list)
        for p in procs.values():
            children[p.ppid].append(p.pid)
        out = set()
        stack = list(roots)
        while stack:
            pid = stack.pop()
            if pid in out or pid in self.protected:
                continue
            out.add(pid)
            stack.extend(children[pid])
        return out

    @staticmethod
    def alive(procs, pids):
        return {pid for pid in pids if not procs[pid].exiting}


class Killer:
    """Stops and kills every Claude process together with all of its descendants.

    Killing a parent first would let its children get reparented to init, where
    they no longer look like Claude. So the whole tree is frozen with SIGSTOP,
    re-read while nothing can fork, and only then killed.
    """

    def __init__(self, scanner, dry_run=False):
        self.scanner = scanner
        self.dry_run = dry_run
        self.lock = threading.Lock()
        self.known = {}  # pid -> start time, refreshed by the guard loop

    def send(self, pid, start, sig):
        if self.dry_run:
            return True
        p = read_stat(pid)
        # start time guards against the pid having been reused
        if not p or p.start != start or p.exiting or p.state == "Z":
            return False
        if pid in self.scanner.protected:
            return False
        try:
            os.kill(pid, sig)
        except OSError:
            return False
        return True

    def refresh(self):
        procs, claude = self.scanner.scan()
        tree = self.scanner.tree(procs, claude)
        with self.lock:
            self.known = {pid: procs[pid].start for pid in tree}
        return procs, claude

    def kill_all(self, confirm_timeout=0.5):
        """Returns (killed {pid: comm}, ms until signals sent, ms until all exited or None)."""
        t0 = time.perf_counter()
        killed = {}
        pidfds = []
        with self.lock:
            for pid, start in self.known.items():
                self.send(pid, start, signal.SIGSTOP)

            for _ in range(6):
                procs, claude = self.scanner.scan()
                roots = claude | (self.known.keys() & procs.keys())
                tree = self.scanner.tree(procs, roots)
                todo = [pid for pid in self.scanner.alive(procs, tree) if pid not in killed]
                if not todo:
                    break
                for pid in todo:
                    self.send(pid, procs[pid].start, signal.SIGSTOP)
                for pid in todo:
                    fd = self.open_pidfd(pid)
                    if self.send(pid, procs[pid].start, signal.SIGKILL):
                        killed[pid] = procs[pid].comm
                        if fd is not None:
                            pidfds.append(fd)
                    elif fd is not None:
                        os.close(fd)

            for pid, start in self.known.items():
                if pid not in killed and self.send(pid, start, signal.SIGKILL):
                    killed[pid] = "?"
            self.known = {}

            signal_ms = (time.perf_counter() - t0) * 1000
            dead_ms = self.wait_exit(pidfds, confirm_timeout, t0)
            if dead_ms is None and not pidfds:
                dead_ms = signal_ms
        return killed, signal_ms, dead_ms

    def open_pidfd(self, pid):
        if self.dry_run:
            return None
        try:
            return os.pidfd_open(pid)
        except OSError:
            return None

    @staticmethod
    def wait_exit(pidfds, timeout, t0):
        """A pidfd becomes readable when its process exits."""
        if not pidfds:
            return None
        poller = select.poll()
        for fd in pidfds:
            poller.register(fd, select.POLLIN)
        pending = set(pidfds)
        deadline = time.perf_counter() + timeout
        try:
            while pending:
                left = deadline - time.perf_counter()
                if left <= 0:
                    return None
                for fd, _ in poller.poll(left * 1000):
                    pending.discard(fd)
                    poller.unregister(fd)
            return (time.perf_counter() - t0) * 1000
        finally:
            for fd in pidfds:
                os.close(fd)
