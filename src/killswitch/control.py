"""Unix socket the window talks to. One JSON object per line in both directions.

Requests:
  {"cmd": "get"}                         -> current state
  {"cmd": "set_enabled", "value": bool}  -> state after the change
  {"cmd": "subscribe"}                   -> state on every change, at least every 0.5 s
"""
import json
import os
import socket
import struct
import threading

from . import common


class ControlServer(threading.Thread):
    def __init__(self, guard):
        super().__init__(daemon=True, name="control")
        self.guard = guard

    def run(self):
        try:
            os.unlink(common.SOCKET_PATH)
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o077)
        try:
            server.bind(common.SOCKET_PATH)
        finally:
            os.umask(old_umask)
        server.listen(8)
        while True:
            conn, _ = server.accept()
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with conn:
            try:
                if self.peer_uid(conn) != os.getuid():
                    return
                stream = conn.makefile("rwb")
                for line in stream:
                    if not self.handle(stream, line):
                        return
            except (OSError, ValueError):
                pass

    @staticmethod
    def peer_uid(conn):
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", creds)[1]

    def handle(self, stream, line):
        try:
            msg = json.loads(line)
        except ValueError:
            return True
        cmd = msg.get("cmd") if isinstance(msg, dict) else None
        if cmd == "get":
            self.send(stream, self.guard.snapshot())
        elif cmd == "set_enabled":
            self.guard.set_enabled(bool(msg.get("value")))
            self.send(stream, self.guard.snapshot())
        elif cmd == "subscribe":
            while True:
                self.send(stream, self.guard.snapshot())
                with self.guard.lock:
                    self.guard.changed.wait(timeout=0.5)
        else:
            self.send(stream, {"error": "unknown command"})
        return True

    @staticmethod
    def send(stream, obj):
        stream.write(json.dumps(obj).encode() + b"\n")
        stream.flush()
