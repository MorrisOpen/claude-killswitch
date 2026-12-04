"""Paths, settings and the control socket client."""
import json
import os
import socket
import time

APP_ID = "org.local.ClaudeKillSwitch"
APP_NAME = "Kill Switch"
SERVICE_NAME = "claude-killswitch.service"


def _xdg(var, fallback):
    return os.environ.get(var) or os.path.expanduser(fallback)


RUNTIME_DIR = _xdg("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
CONFIG_DIR = os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "claude-killswitch")
STATE_DIR = os.path.join(_xdg("XDG_STATE_HOME", "~/.local/state"), "claude-killswitch")

SOCKET_PATH = os.path.join(RUNTIME_DIR, "claude-killswitch.sock")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
EVENTS_PATH = os.path.join(STATE_DIR, "events.jsonl")

DEFAULT_CONFIG = {
    "enabled": True,
    "arm_on_start": True,
    "stable_seconds": 10,
    "watch_netlink": True,
    "notify": True,
    "comm_names": ["claude", "claude-desktop"],
    "exe_basenames": ["claude", "claude-desktop"],
    "exe_substrings": [
        "/claude-desktop/",
        "/.local/share/claude/",
        "/claude-code/",
        "/@anthropic-ai/claude-code",
    ],
    "cmdline_substrings": [
        "@anthropic-ai/claude-code",
        "/claude-code/cli.js",
        "/claude-code/cli.mjs",
        "/claude-desktop/",
    ],
    "ignore_iface_prefixes": [
        "lo", "wg", "tun", "tap", "docker", "br-", "veth", "virbr", "vnet",
        "podman", "cni", "flannel", "zt", "tailscale",
    ],
}


def log(msg):
    print(time.strftime("%F %T"), msg, flush=True)


def _read_user_config():
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config():
    """Defaults, overridden by whatever valid keys the user has set."""
    cfg = dict(DEFAULT_CONFIG)
    for key, value in _read_user_config().items():
        if key in DEFAULT_CONFIG and type(value) is type(DEFAULT_CONFIG[key]):
            cfg[key] = value
    return cfg


def save_option(key, value):
    """Change one key in the user's config file, leaving the rest as written."""
    data = _read_user_config()
    data[key] = value
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def request(msg, timeout=1.5):
    """Send one request to the service and return its reply. Raises OSError if it is not running."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(SOCKET_PATH)
        sock.sendall(json.dumps(msg).encode() + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.split(b"\n", 1)[0])
