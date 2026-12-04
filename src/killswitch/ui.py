#!/usr/bin/env python3
"""Kill Switch window."""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from killswitch import common  # noqa: E402

STYLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "style.css")

PHASE_TEXT = {
    "armed": ("PROTECTED", "Tunnel is stable. Claude is allowed."),
    "blocking": ("BLOCKING", "Tunnel is not stable. Claude is killed on sight."),
    "disabled": ("OFF", "Kill switch is disabled. Claude is not guarded."),
    "offline": ("NO SERVICE", "Background service is not running."),
}


def fmt_dur(s):
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60:02d}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


class Row(Gtk.Box):
    def __init__(self, key):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.add_css_class("row")
        k = Gtk.Label(label=key, xalign=0, hexpand=True)
        k.add_css_class("key")
        self.val = Gtk.Label(xalign=1, ellipsize=Pango.EllipsizeMode.END, max_width_chars=26)
        self.val.add_css_class("val")
        self.append(k)
        self.append(self.val)

    def set(self, text, tone=None, mono=False):
        self.val.set_label(text)
        for c in ("good", "bad", "warn"):
            self.val.remove_css_class(c)
        if tone:
            self.val.add_css_class(tone)
        (self.val.add_css_class if mono else self.val.remove_css_class)("mono")


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=common.APP_NAME)
        self.set_default_size(392, 760)
        self.set_size_request(360, 560)
        self.add_css_class("ks")
        self.state = None
        self.ip_revealed = False
        self.last_events_key = None
        self.busy = False

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        hb = Adw.HeaderBar()
        t = Gtk.Label(label="KILL SWITCH")
        t.add_css_class("apptitle")
        hb.set_title_widget(t)
        root.append(hb)

        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14,
                       margin_start=20, margin_end=20, margin_bottom=16, margin_top=6)
        scroller.set_child(body)
        root.append(scroller)

        # service banner
        self.banner = Gtk.Box(spacing=10, visible=False)
        self.banner.add_css_class("banner")
        bl = Gtk.Label(label="Service is not running", xalign=0, hexpand=True)
        bb = Gtk.Button(label="Start")
        bb.add_css_class("flatbtn")
        bb.connect("clicked", lambda *_: self.service("start"))
        self.banner.append(bl)
        self.banner.append(bb)
        body.append(self.banner)

        # power button
        self.power = Gtk.Button(halign=Gtk.Align.CENTER, margin_top=18, margin_bottom=8)
        self.power.add_css_class("power")
        self.power.set_child(Gtk.Image.new_from_icon_name("system-shutdown-symbolic"))
        self.power.connect("clicked", self.on_toggle)
        self.power.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        body.append(self.power)

        self.phase = Gtk.Label(label="CONNECTING")
        self.phase.add_css_class("phase")
        self.sub = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER)
        self.sub.add_css_class("sub")
        pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_bottom=6)
        pbox.append(self.phase)
        pbox.append(self.sub)
        body.append(pbox)

        # connection card
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")
        self.r_vpn = Row("Mullvad")
        self.r_server = Row("Server")
        self.r_loc = Row("Location")
        self.r_ip = Gtk.Box(spacing=10)
        self.r_ip.add_css_class("row")
        k = Gtk.Label(label="Exit IP", xalign=0, hexpand=True)
        k.add_css_class("key")
        self.ip_btn = Gtk.Button(label="hidden")
        self.ip_btn.add_css_class("reveal")
        self.ip_btn.add_css_class("mono")
        self.ip_btn.set_tooltip_text("Click to show or hide")
        self.ip_btn.connect("clicked", self.on_reveal)
        self.r_ip.append(k)
        self.r_ip.append(self.ip_btn)
        self.r_lock = Row("Lockdown mode")
        self.r_stable = Row("Stable window")
        for r in (self.r_vpn, self.r_server, self.r_loc, self.r_ip, self.r_lock, self.r_stable):
            card.append(r)
        body.append(card)

        # tiles
        tiles = Gtk.Box(spacing=10, homogeneous=True)
        self.t_kills = self.tile(tiles, "KILLED")
        self.t_ms = self.tile(tiles, "LAST KILL")
        self.t_run = self.tile(tiles, "CLAUDE")
        body.append(tiles)

        # activity
        sec = Gtk.Label(label="ACTIVITY", xalign=0)
        sec.add_css_class("section")
        body.append(sec)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        body.append(self.list)

        self.footer = Gtk.Label(label="", margin_top=4)
        self.footer.add_css_class("footer")
        body.append(self.footer)

        self.set_content(root)
        self.render()

    @staticmethod
    def tile(parent, label):
        b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        b.add_css_class("tile")
        n = Gtk.Label(label="-")
        n.add_css_class("tilenum")
        l = Gtk.Label(label=label)
        l.add_css_class("tilelbl")
        b.append(n)
        b.append(l)
        parent.append(b)
        return n


    def on_toggle(self, *_):
        if self.busy:
            return
        if not self.state:
            self.service("start")
            return
        want = not self.state.get("enabled")
        self.busy = True

        def work():
            try:
                st = common.request({"cmd": "set_enabled", "value": want})
                GLib.idle_add(self.apply, st)
            except OSError:
                pass
            finally:
                self.busy = False
        threading.Thread(target=work, daemon=True).start()

    def on_reveal(self, *_):
        self.ip_revealed = not self.ip_revealed
        self.render()

    def service(self, action):
        subprocess.Popen(["systemctl", "--user", action, common.SERVICE_NAME],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


    def apply(self, st):
        self.state = st
        self.render()
        return False

    def render(self):
        st = self.state
        phase = st["phase"] if st else "offline"
        for c in ("armed", "blocking", "disabled", "offline"):
            for w in (self, self.power, self.phase):
                w.remove_css_class(c)
        for w in (self, self.power, self.phase):
            w.add_css_class(phase)
        self.banner.set_visible(st is None)

        title, sub = PHASE_TEXT[phase]
        if phase == "blocking" and st and st["mullvad"].get("state") == "connected" and st["stable_remaining"] > 0:
            sub = f"Tunnel connected. Releasing Claude in {st['stable_remaining']:.0f}s."
        if st and st.get("dry_run"):
            sub += "  [dry run]"
        self.phase.set_label(title)
        self.sub.set_label(sub)
        self.power.set_tooltip_text("Turn off" if st and st["enabled"] else "Turn on")

        if not st:
            for r in (self.r_vpn, self.r_server, self.r_loc, self.r_lock, self.r_stable):
                r.set("-")
            self.ip_btn.set_label("-")
            for t in (self.t_kills, self.t_ms, self.t_run):
                t.set_label("-")
            self.footer.set_label("")
            self.render_events([])
            return

        mv = st["mullvad"]
        state = mv.get("state") or "unknown"
        ok = mv.get("reachable") and state == "connected"
        self.r_vpn.set(state.capitalize() if mv.get("reachable") else "Unreachable", "good" if ok else "bad")
        self.r_server.set(mv.get("hostname") or "-", mono=True)
        loc = ", ".join(x for x in (mv.get("city"), mv.get("country")) if x)
        self.r_loc.set(loc or "-")
        ip = mv.get("ipv4") or ""
        self.ip_btn.set_label((ip if self.ip_revealed else "•" * 3 + "." + "•" * 3 + "." + "•" * 3) if ip else "-")
        lk = st.get("lockdown")
        self.r_lock.set("On" if lk else ("Off  -  traffic may leak" if lk is False else "-"),
                        "good" if lk else ("warn" if lk is False else None))
        if ok and st["stable_remaining"] <= 0:
            self.r_stable.set(f"{st['stable_seconds']}s  passed", "good")
        elif ok:
            self.r_stable.set(f"{st['stable_remaining']:.0f}s left", "warn")
        else:
            self.r_stable.set(f"{st['stable_seconds']}s required")

        self.t_kills.set_label(str(st["kills_total"]))
        self.t_ms.set_label(f"{st['last_kill_ms']:.1f}ms" if st.get("last_kill_ms") is not None else "-")
        self.t_run.set_label(str(st["claude_running"]))
        self.footer.set_label(f"SERVICE UP {fmt_dur(st['uptime']).upper()}")
        self.render_events(st.get("events") or [])

    def render_events(self, events):
        key = (len(events), events[-1]["t"] if events else 0)
        if key == self.last_events_key:
            return
        self.last_events_key = key
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        if not events:
            e = Gtk.Label(label="No events yet", margin_top=8, margin_bottom=8)
            e.add_css_class("empty")
            self.list.append(e)
            return
        for ev in reversed(events[-60:]):
            box = Gtk.Box(spacing=10)
            dot = Gtk.Box(valign=Gtk.Align.START)
            dot.add_css_class("dot")
            dot.add_css_class(ev.get("kind", "info"))
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
            txt = Gtk.Label(label=ev.get("text", ""), xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            txt.add_css_class("evtext")
            col.append(txt)
            if ev.get("killed"):
                meta = f"{ev['killed']} processes  signal {ev.get('ms', 0):.1f} ms"
                if ev.get("dead_ms") is not None:
                    meta += f"  all dead {ev['dead_ms']:.1f} ms"
                if ev.get("dry"):
                    meta += "  dry run"
                m = Gtk.Label(label=meta, xalign=0)
                m.add_css_class("evmeta")
                col.append(m)
            tm = Gtk.Label(label=time.strftime("%H:%M:%S", time.localtime(ev.get("t", 0))), valign=Gtk.Align.START)
            tm.add_css_class("evtime")
            box.append(dot)
            box.append(col)
            box.append(tm)
            self.list.append(box)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=common.APP_ID)
        self.win = None
        self.connect("activate", self.on_activate)

    def on_activate(self, *_):
        if self.win:
            self.win.present()
            return
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        prov = Gtk.CssProvider()
        prov.load_from_path(STYLE)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        Gtk.Window.set_default_icon_name(common.APP_ID)
        self.win = Window(self)
        self.win.present()
        threading.Thread(target=self.subscriber, daemon=True).start()

    def subscriber(self):
        """Stay subscribed to the service, reconnecting whenever it goes away."""
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(5)
                s.connect(common.SOCKET_PATH)
                s.sendall(b'{"cmd":"subscribe"}\n')
                f = s.makefile("rb")
                for line in f:
                    GLib.idle_add(self.win.apply, json.loads(line))
            except (OSError, ValueError):
                pass
            GLib.idle_add(self.win.apply, None)
            time.sleep(1)


def main():
    App().run(sys.argv[:1])


if __name__ == "__main__":
    main()
