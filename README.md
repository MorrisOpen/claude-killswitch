# Claude Kill Switch

[![CI](https://github.com/MorrisOpen/claude-killswitch/actions/workflows/ci.yml/badge.svg)](https://github.com/MorrisOpen/claude-killswitch/actions/workflows/ci.yml)

[Русский](README.ru.md)

A Linux kill switch that closes Claude Desktop and Claude Code the moment the
Mullvad VPN connection drops, reconnects or switches servers, and keeps them
from starting again until the tunnel is stable.

It runs as a systemd user service: starts with the system, restarts itself on
failure and needs no root. A small window shows the connection state, lets you
switch protection on and off, and lists recent events.

<p align="center">
  <img src="docs/screenshot.png" width="398" alt="Kill Switch window">
</p>

## Why

Mullvad can block traffic while the tunnel is down (Lockdown mode), but it does
not close applications. Once the tunnel is back, Claude carries on as if nothing
happened, possibly from a different address. This tool covers that gap: any
tunnel failure ends every Claude process, and Claude can only be started again
after the connection has held for a set time without a single failure.

It complements Lockdown mode rather than replacing it. See
[Limitations](#limitations).

## What counts as a failure

The service watches two independent sources.

Mullvad state (`mullvad status -j listen`, plus a once-a-second poll in case an
event is missed):

- any state other than `connected`: disconnect, reconnect, error;
- a relay or exit IP change without a reconnect in between;
- the Mullvad daemon not responding.

Kernel network events (rtnetlink), which usually arrive before Mullvad reports
anything:

- the tunnel interface `wg0-mullvad` going down, being removed, or losing its
  address or default route;
- the uplink interface losing carrier (cable, Wi-Fi), or losing or changing its
  IPv4 address;
- the default route being removed, changed or added.

DHCP lease renewals, repeated identical events and changes on docker and other
virtual interfaces are not treated as failures.

## How processes are stopped

Claude Desktop runs many helper processes, and Claude Code starts shells, MCP
servers and other programs. Killing only the parent leaves the children
running, so the kill goes like this:

1. Every known Claude process gets `SIGSTOP`. A stopped process can neither
   fork nor send a packet.
2. The process list is read again and extended with all descendants, including
   new ones, which are stopped as well.
3. The whole tree gets `SIGKILL`.
4. The service waits for the kernel to confirm each death (via pidfd) and logs
   two timings: signals sent and everything gone.

On a real Mullvad reconnect the signals went out 7 ms after the event and 17
processes were ended. In the tests a five-process tree, one of them holding
3 GB of memory, is fully gone in about 10 ms.

Claude processes are recognised by executable path and process name, and for
npm installs by command line. Only processes of the current user are touched.

The details, including the state machine and the netlink rules, are in
[docs/architecture.md](docs/architecture.md).

## Blocking until stable

After any failure the service switches to blocking mode, in which any Claude
process that starts is ended within 80 ms. Blocking is lifted once Mullvad has
been `connected` for 10 seconds in a row with no network events. The period is
configurable.

If the service starts while Mullvad is not connected or not responding, it
starts in blocking mode.

## Requirements

- Linux with systemd
- Python 3.11 or newer
- GTK 4.12 or newer, libadwaita and PyGObject for the window
- Mullvad VPN with the `mullvad` command-line tool

Arch Linux:

```sh
sudo pacman -S python python-gobject gtk4 libadwaita
```

Debian 12+, Ubuntu 23.04+:

```sh
sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
```

Fedora:

```sh
sudo dnf install python3 python3-gobject gtk4 libadwaita
```

Tested on Arch Linux with KDE Plasma 6 (Wayland), Mullvad 2026.5,
Claude Desktop 4.x and Claude Code 2.1.

## Installation

```sh
git clone https://github.com/MorrisOpen/claude-killswitch.git
cd claude-killswitch
./install.sh
```

The installer runs as your normal user and:

- copies the program to `~/.local/share/claude-killswitch`;
- installs the icon and a "Kill Switch" entry in the application menu;
- creates the `claude-killswitch` command in `~/.local/bin`;
- registers and starts `claude-killswitch.service`;
- runs `loginctl enable-linger` so the service starts at boot rather than at
  login. Use `./install.sh --no-linger` to skip this.

Running `install.sh` again updates the installed copy. Restarting the service
on a healthy tunnel does not close Claude.

### Arch Linux package

`packaging/arch` contains a PKGBUILD that installs the program system-wide
under `/usr/lib/claude-killswitch`:

```sh
cd packaging/arch
makepkg -si
systemctl --user enable --now claude-killswitch
```

## Usage

There is nothing to start by hand; the service runs in the background all the
time. The window is only for checking the state or switching protection off for
a while. Closing it does not affect protection.

The button in the middle switches protection on and off. Its colour shows the
state:

| State | Meaning |
|---|---|
| PROTECTED, blue | The tunnel is stable and Claude is allowed. Any failure will close it. |
| BLOCKING, red | The tunnel is down or still inside the stability period. Claude is closed as soon as it starts. |
| OFF, grey | Protection is off; the service only watches. |
| NO SERVICE | The service is not running. The window shows a button to start it. |

Switching protection off lasts until the next service start. After a reboot or
restart it is on again, as set by `arm_on_start`.

The exit IP is hidden so it does not show up when you share your screen. Click
it to reveal it.

If Lockdown mode is off in Mullvad, the window highlights it in yellow.

## Reliability

- The service is restarted one second after any crash (`Restart=always`).
- It reports to the systemd watchdog (`WatchdogSec=15`). If it hangs, or any of
  its worker threads (network watcher, Mullvad watcher, control socket) stops,
  systemd restarts it.
- A kernel report of lost network events (buffer overflow) counts as a failure.
- A Mullvad event that cannot be parsed counts as a failure.

In normal operation the service uses about 20 MB of memory and about 1% of one
CPU core. The window, while open, uses about 300 MB because of GPU rendering.

## Configuration

`~/.config/claude-killswitch/config.json` is created the first time protection
is toggled. List only the settings you want to change, then restart the
service:

```sh
systemctl --user restart claude-killswitch
```

| Setting | Default | Description |
|---|---|---|
| `enabled` | `true` | Protection on. Changed by the button in the window. |
| `arm_on_start` | `true` | Switch protection on at every service start. |
| `stable_seconds` | `10` | Seconds the tunnel must hold without failures before Claude is allowed again. |
| `watch_netlink` | `true` | Watch kernel network events. With `false` only Mullvad events are used. |
| `notify` | `true` | Show a desktop notification when Claude is closed. |
| `comm_names` | `claude`, `claude-desktop` | Process names treated as Claude. |
| `exe_basenames` | `claude`, `claude-desktop` | Executable file names. |
| `exe_substrings` | see `common.py` | Parts of the executable path. |
| `cmdline_substrings` | see `common.py` | Parts of the command line for node, bun and deno processes (Claude Code installed via npm). |
| `ignore_iface_prefixes` | `lo`, `wg`, `docker`, ... | Interfaces never treated as the uplink. |

## Troubleshooting

Service state and log:

```sh
systemctl --user status claude-killswitch
journalctl --user -u claude-killswitch -f
```

The event log, also shown in the window, in JSON Lines format:

```
~/.local/state/claude-killswitch/events.jsonl
```

List the processes that would be treated as Claude right now (nothing is
killed):

```sh
python3 -I ~/.local/share/claude-killswitch/killswitch/daemon.py --scan
```

The processes the check itself runs under are left out. Run it from inside
Claude Code and that Claude Code will not be listed.

Dry-run mode, to see how the service reacts to your network without killing
anything. Stop the main service first:

```sh
systemctl --user stop claude-killswitch
python3 -I ~/.local/share/claude-killswitch/killswitch/daemon.py --dry-run
systemctl --user start claude-killswitch
```

## Limitations

- This works at the process level, not the network level. A few milliseconds
  pass between a failure and the kill, and in that time an application could in
  principle send something. Only Mullvad's Lockdown mode guarantees nothing
  leaves outside the tunnel. Turn it on:

  ```sh
  mullvad lockdown-mode set on
  ```

- Processes are ended with `SIGKILL` and get no chance to save anything. A
  Claude Code session can be continued with `claude --resume`.
- Claude in a browser tab is not covered.
- Only Mullvad is supported. Kernel network events are watched for IPv4; IPv6
  is covered by Mullvad's own events.
- Only processes of the user the service runs as are watched.

## Uninstalling

```sh
./uninstall.sh            # keeps settings and the event log
./uninstall.sh --purge    # removes everything
```

Boot-time start for user services (linger) is left on, since other services may
rely on it. Turn it off with `loginctl disable-linger $USER`.

## Repository layout

```
src/killswitch/
  daemon.py         entry point, systemd notify and watchdog
  guard.py          state machine and main loop
  procs.py          finding and killing Claude processes
  netwatch.py       kernel network events (rtnetlink)
  mullvad.py        Mullvad status
  control.py        control socket for the window
  common.py         paths and settings
  ui.py, style.css  window (GTK 4, libadwaita)
data/               systemd unit, menu entry, icons
packaging/arch/     PKGBUILD
tests/              unit tests
tools/              icon and screenshot scripts
docs/               architecture notes, screenshot
```

## Development

The tests do not touch the network, Mullvad or a real Claude. The kill test only
starts and ends its own throwaway processes.

```sh
python3 -m unittest discover -s tests -v
```

To try changes without installing, stop the service and run the daemon from the
source tree:

```sh
systemctl --user stop claude-killswitch
python3 -I src/killswitch/daemon.py --dry-run
```

Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

MIT, see [LICENSE](LICENSE).

Not affiliated with Anthropic or Mullvad VPN. Claude is a trademark of
Anthropic. Mullvad is a trademark of Mullvad VPN AB.
