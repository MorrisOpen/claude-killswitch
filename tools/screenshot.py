"""Render the Kill Switch window to a PNG (used for docs/screenshot.png).

    python3 -I tools/screenshot.py docs/screenshot.png          # made-up demo data
    python3 -I tools/screenshot.py --live /tmp/mine.png         # your real service state

Demo data is the default so a published screenshot never shows your server or location.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from killswitch import ui  # noqa: E402  (selects GTK 4 / Adw 1 versions)

import gi  # noqa: E402

gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk  # noqa: E402

import time  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
live = "--live" in sys.argv
out = os.path.abspath(args[0] if args else "screenshot.png")


def demo_state():
    now = time.time()
    ev = [
        (now - 3700, "info", "Mullvad connected: se-sto-wg-001", {}),
        (now - 2100, "block", "Claude launch blocked: tunnel not stable",
         {"killed": 1, "ms": 3.1, "dead_ms": 7.8}),
        (now - 2090, "info", "Mullvad connected: se-sto-wg-001", {}),
        (now - 640, "kill", "tunnel default route removed",
         {"killed": 17, "ms": 6.9, "dead_ms": 13.4, "source": "net"}),
        (now - 639, "info", "Mullvad connecting", {}),
        (now - 638, "info", "Mullvad connected: se-sto-wg-004", {}),
    ]
    return {
        "phase": "armed", "enabled": True, "dry_run": False,
        "mullvad": {"reachable": True, "state": "connected", "hostname": "se-sto-wg-004",
                    "ipv4": "185.65.135.10", "country": "Sweden", "city": "Stockholm",
                    "tunnel_if": "wg0-mullvad"},
        "lockdown": True, "stable_remaining": 0, "stable_seconds": 10,
        "kills_total": 18, "last_kill_ms": 6.9, "claude_running": 2, "uptime": 3 * 86400 + 5 * 3600,
        "events": [{"t": t, "kind": k, "text": x, **extra} for t, k, x, extra in ev],
    }


if not live:
    ui.App.subscriber = lambda self: GLib.idle_add(self.win.apply, demo_state())
app = ui.App()


def shoot():
    win = app.win
    w, h = win.get_width(), win.get_height()
    paintable = Gtk.WidgetPaintable.new(win)
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, w, h)
    node = snap.to_node()
    texture = win.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w, h))
    texture.save_to_png(out)
    print("saved", out, f"{w}x{h}")
    app.quit()
    return False


app.connect("activate", lambda *_: GLib.timeout_add(2500, shoot))
app.run([sys.argv[0]])
