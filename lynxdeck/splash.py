"""The boot screen: "LYNX DECK, loading" in the station clock's Deco gold,
shown from early in the boot until the player takes over (18 Dec 2026).

Drawn straight onto the console framebuffer (/dev/fb0), so it needs no
desktop and no Plymouth. Also shown each time the player restarts, so a
restart is a moment of the boot screen, never kernel text.

    python3 -m lynxdeck.splash            draw it (the boot service)
    python3 -m lynxdeck.splash --png F    also save it as a picture
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path

FB = Path("/dev/fb0")
SYS = Path("/sys/class/graphics/fb0")
CACHE = Path("/var/tmp/lynx-deck-splash")
DESIGN = 3            # change with any change to the picture: a new one is drawn
FONTS = Path(__file__).resolve().parent.parent / "clock" / "fonts"
F_FIG = FONTS / "italiana-latin-400-normal.woff"
F_CAP = FONTS / "julius-sans-one-latin-400-normal.woff"

# the station clock's palette (clock/make_clock.py)
GOLD = (214, 178, 96)
GOLD_MID = (132, 110, 60)
FRAME = (96, 80, 46)
BRIGHT = (196, 164, 96)
TEXT = (226, 196, 128)
TEXT_SOFT = (150, 128, 84)


def render(w=1920, h=1080, name=None):
    """The boot screen: the Lynx slate (as Lynx-Tx's fallback picture),
    titled LYNX DECK, valves warming up (18 Dec 2026)."""
    from . import slate
    return slate.render("LYNX DECK", w, h)


def with_caption(base, caption):
    """The boot screen with a line saying what is happening, under LOADING."""
    from PIL import ImageDraw, ImageFont
    img = base.copy()
    if not caption:
        return img
    w, h = img.size
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype(str(F_FIG), int(40 * h / 1080))
    except OSError:
        f = ImageFont.load_default()
    tw = d.textlength(caption, font=f)
    d.text(((w - tw) / 2, h / 2 + 196 * h / 1080), caption, font=f, fill=TEXT)
    return img


# In place of LOADING, whatever the Deck is doing (Justin, 18 Dec 2026).
CAPTION = "Waiting for the valves to warm up"
BOOT_CAPTION = CACHE / "boot-caption.txt"      # no longer used; kept harmless


def caption(stage: str = "", style: str = "") -> str:
    return CAPTION


def show_stage(stage: str = "", style: str = "") -> bool:
    return show()


def _fb_geometry():
    w, h = (int(v) for v in (SYS / "virtual_size").read_text().strip().split(","))
    bpp = int((SYS / "bits_per_pixel").read_text().strip())
    try:
        stride = int((SYS / "stride").read_text().strip())
    except (OSError, ValueError):
        stride = w * bpp // 8
    return w, h, bpp, stride


def _fb_bytes(img, bpp, stride):
    import numpy as np
    a = np.asarray(img.convert("RGB"), dtype=np.uint8)
    h, w, _ = a.shape
    if bpp == 32:
        px = np.zeros((h, w, 4), np.uint8)
        px[..., 0], px[..., 1], px[..., 2], px[..., 3] = a[..., 2], a[..., 1], a[..., 0], 255   # BGRA
    elif bpp == 16:
        r, g, b = (a[..., i].astype(np.uint16) for i in range(3))
        px = (((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)).astype("<u2").view(np.uint8).reshape(h, w, 2)
    else:
        raise ValueError(f"{bpp}-bit framebuffer")
    row = px.reshape(h, -1)
    if row.shape[1] < stride:
        row = np.pad(row, ((0, 0), (0, stride - row.shape[1])))
    return row.tobytes()


def show(caption: str = "") -> bool:
    """Draw the boot screen, with a caption saying what is happening, on the
    console framebuffer; False if there is none (or no permission). The
    screen itself is kept ready made in /var/tmp; a caption is drawn on it."""
    try:
        w, h, bpp, stride = _fb_geometry()
    except (OSError, ValueError):
        return False
    base = CACHE / f"{w}x{h}-{socket.gethostname()}-{DESIGN}.png"
    try:
        from PIL import Image
        try:
            img = Image.open(base)
            img.load()
        except OSError:
            img = render(w, h)
            try:
                CACHE.mkdir(parents=True, exist_ok=True)
                CACHE.chmod(0o777)
                img.save(base)
            except OSError:
                pass
        data = _fb_bytes(with_caption(img, caption), bpp, stride)
    except Exception:
        return False
    try:
        with open(FB, "wb") as f:
            f.write(data)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--png" in sys.argv:
        out = sys.argv[sys.argv.index("--png") + 1]
        with_caption(render(), " ".join(a for a in args if a != out)).save(out)
        print("saved", out)
    else:
        text = " ".join(args)
        sys.exit(0 if show(text) else 1)
