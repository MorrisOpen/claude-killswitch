"""Build the hicolor icon set in data/icons/<size>/ from assets/icon.png (512x512)."""
import os

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_ID = "org.local.ClaudeKillSwitch"
SIZES = (16, 24, 32, 48, 64, 128, 256, 512)

source = Image.open(os.path.join(ROOT, "assets", "icon.png")).convert("RGBA")

for size in SIZES:
    out_dir = os.path.join(ROOT, "data", "icons", str(size))
    os.makedirs(out_dir, exist_ok=True)
    icon = source if source.size == (size, size) else source.resize((size, size), Image.LANCZOS)
    icon.save(os.path.join(out_dir, f"{APP_ID}.png"), optimize=True)
    print(f"{size}x{size}")
