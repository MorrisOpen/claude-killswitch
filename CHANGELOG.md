# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-04

Rewrite of the shell prototype as a Python service with a GTK window.

### Added

- Kernel rtnetlink watcher: tunnel or uplink going down, address changes and
  default route changes are caught before Mullvad reports them.
- Relay and exit IP changes count as a failure, as do the `connecting`,
  `disconnecting` and `error` states.
- Whole process tree is frozen with SIGSTOP and then killed, so helpers
  started by Claude (shells, MCP servers) cannot outlive it.
- Process exit is confirmed through pidfd; both timings are logged.
- Blocking mode: until the tunnel has been stable for `stable_seconds`,
  any Claude process that starts is killed.
- GTK 4 / libadwaita window with on/off switch, connection details,
  counters and event log.
- systemd watchdog support; the service is restarted if any worker thread stops.
- `arm_on_start` setting: protection is switched on at every service start.
- `--scan` and `--dry-run` options for troubleshooting.
- Installer, uninstaller, Arch Linux PKGBUILD, tests and CI.

## 0.1.0 - 2026-11-30

- Shell script prototype (not published): watches `mullvad status` and kills `claude` and
  `claude-desktop` when the tunnel is disconnected.

[1.0.0]: https://github.com/MorrisOpen/claude-killswitch/releases/tag/v1.0.0
