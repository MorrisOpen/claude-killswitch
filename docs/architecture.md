# Architecture

[Русский](architecture.ru.md)

The service is a single Python process with five threads, plus one for each open
window. Two of them watch the connection, one runs the main loop, one serves the
window, and one polls Mullvad as a backup. All of them share one `Guard` object.

```
             kernel (rtnetlink)          mullvad daemon
                    |                       |        |
                    v                       v        v
              +-----------+       +------------+ +------------+
              | NetWatcher|       |StatusListen| |StatusPoller|
              +-----------+       +------------+ +------------+
                    |   trigger()        |  on_status()  |
                    +--------------+-----+---------------+
                                   v
                             +-----------+        +--------+
   window (ui.py) <--------> |   Guard   | -----> | Killer |
      Unix socket            +-----------+        +--------+
   (ControlServer)                 ^                   |
                                   | run()             v
                              main thread         SIGSTOP / SIGKILL
                         (blocking loop, watchdog)    pidfd
```

| Module | Contents |
|---|---|
| `daemon.py` | Entry point, systemd notification and watchdog, `--scan` |
| `guard.py` | State machine, event log, main loop |
| `procs.py` | Reading `/proc`, recognising Claude, killing process trees |
| `netwatch.py` | rtnetlink parsing and the rules for what counts as a failure |
| `mullvad.py` | Parsing `mullvad status -j`, listener and poller threads |
| `control.py` | Unix socket server for the window |
| `common.py` | Paths, settings, socket client |
| `ui.py`, `style.css` | GTK 4 window |

## State

`Guard` is in one of three phases:

- **armed**: Mullvad is `connected` and nothing has gone wrong for
  `stable_seconds`. Claude may run.
- **blocking**: Mullvad is in any other state, or a failure happened less than
  `stable_seconds` ago. Any Claude process is killed within about 80 ms.
- **disabled**: protection is off.

The phase is not stored. It is computed from three values every time it is
needed:

```
connected_since   when Mullvad last became connected (None if it is not)
last_trigger      when the last failure was seen
stable_seconds    setting

armed  <=>  connected and now - max(connected_since, last_trigger) >= stable_seconds
```

This removes a class of bugs where a stored phase gets out of step with what
actually happened.

## Failure detection

Two sources feed the same `Guard.trigger()`.

**Mullvad.** `mullvad status -j listen` prints a JSON line on every state
change. Any change from `connected` to something else is a failure. A change of
relay or exit IP while still `connected` is also a failure. The listener
restarts if the CLI exits, and a once-a-second `mullvad status -j` poll covers
events the listener might miss.

**Kernel.** `NetWatcher` opens a `NETLINK_ROUTE` socket subscribed to link,
IPv4 address and IPv4 route groups. On start it dumps the current tables, then
keeps them up to date from the event stream. Every event is checked against the
previous state before being applied:

| Event | Failure when |
|---|---|
| link change | tunnel loses `IFF_UP`, or uplink loses `IFF_UP` / `IFF_LOWER_UP` |
| link removed | tunnel or uplink |
| address removed | an address we knew about, on tunnel or uplink |
| address added | an address we did not know about, on tunnel or uplink |
| default route removed | in the main table, or through the tunnel |
| default route added | one we did not know about |

The uplink is whatever interface carries the default route in the main table,
excluding virtual interfaces (docker, bridges, VPNs). Comparing against the
previous state is what filters out DHCP renewals, which re-announce the same
address and route.

The kernel usually reports a failure a few milliseconds before Mullvad does.
On a real reconnect the first trigger came from the tunnel's default route
being removed.

If the netlink socket returns `ENOBUFS`, the kernel dropped events. That is
treated as a failure and the tables are dumped again.

## Killing

Two problems make "kill every process named claude" insufficient.

1. **Orphans.** Claude Desktop and Claude Code start child processes: Electron
   helpers, shells, MCP servers. If the parent dies first, the children are
   reparented and no longer look like Claude.
2. **Races.** Between reading `/proc` and sending signals, a process can fork.

`Killer.kill_all()` handles both:

1. Send `SIGSTOP` to every process in the cached tree. Stopped processes cannot
   fork or send packets. The cache is refreshed every 300 ms by the main loop, so
   this step needs no scan.
2. Scan `/proc`, build the tree again from the Claude roots and the cached pids,
   and stop anything new.
3. Open a pidfd for each process and send `SIGKILL`.
4. Repeat 2 and 3 until a scan finds nothing alive (at most six rounds).
5. Wait on the pidfds with `poll()`. A pidfd becomes readable when its process
   has exited, which gives a confirmed "everything is gone" time.

Each signal is sent only if the process start time still matches what was read,
so a reused pid is never hit.

A process that has received `SIGKILL` but is still freeing memory keeps showing
up in `/proc` for a few milliseconds, in state `R`, with the `PF_EXITING` flag
set. Such processes are not counted or signalled again, but they stay in the tree
so their children can still be found.

Processes are recognised by name (`comm`), executable path, and, for `node`,
`bun` and `deno`, the command line. Only the current user's processes are
scanned. The service's own pid and its ancestors are never touched.

## Startup

When the service starts, the main loop waits up to four seconds for the first
Mullvad status:

- if the tunnel is already `connected`, `connected_since` is backdated by
  `stable_seconds`, so a restart on a healthy tunnel kills nothing;
- if it is not, or Mullvad does not answer, the service starts in blocking mode.

## Reliability

The unit runs with `Type=notify`, `Restart=always` and `WatchdogSec=15`. The
main loop pings the watchdog every two seconds, but only while every worker
thread is alive. A dead watcher would leave the service running without seeing
failures, so it stops pinging and systemd restarts the service.

## Window protocol

The window connects to `$XDG_RUNTIME_DIR/claude-killswitch.sock`. Each message
is one JSON object per line. The server checks the peer's uid with
`SO_PEERCRED` and refuses other users.

```
-> {"cmd": "subscribe"}
<- {"phase": "armed", "enabled": true, "mullvad": {...}, "events": [...], ...}
<- ...                           (on every change, at least every 0.5 s)

-> {"cmd": "set_enabled", "value": false}
<- {"phase": "disabled", ...}
```

## Design notes

**Why not a firewall rule per application?** Marking Claude's traffic with
nftables or a cgroup needs root and does not stop the app from continuing on a
new address once the tunnel is back. Mullvad's Lockdown mode already blocks
traffic outside the tunnel; this tool handles what Lockdown mode does not.

**Why not kill the whole cgroup?** Claude Desktop usually runs in its own scope, but Claude
Code runs inside the terminal's scope. Killing that would close the terminal.

**Why poll `/proc` while blocking instead of using the proc connector?** The
netlink proc connector, which reports every `exec`, needs `CAP_NET_ADMIN`. The
service runs without privileges. A scan takes about 3 ms, so polling every 80 ms
costs little and only happens while blocking.

**Why Python?** Most of the time is spent waiting on sockets and pipes. The
slowest part, a full `/proc` scan, takes about 3 ms. Python's standard library
covers netlink, pidfd and Unix sockets without extra dependencies.
