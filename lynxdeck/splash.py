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
    """The boot screen as a PIL image, w x h."""
    from PIL import Image, ImageDraw, ImageFont
    S = 2                                           # drawn at twice the size, then reduced
    W, H = w * S, h * S
    sx, sy = W / 1920, H / 1080                     # the design is laid out at 1920 x 1080
    img = Image.new("RGB", (W, H), (6, 5, 4))
    d = ImageDraw.Draw(img)
    # a soft lift in the middle, as behind the clock
    for i in range(24, 0, -1):
        k = i / 24
        c = int(4 + 22 * (1 - k) ** 1.6)
        d.ellipse([W / 2 - W * 0.55 * k, H / 2 - H * 0.7 * k, W / 2 + W * 0.55 * k, H / 2 + H * 0.7 * k],
                  fill=(c, int(c * 0.95), int(c * 0.85)))
    # the surround: fine rule, nested corner brackets, a diamond in each corner
    fx0, fy0, fx1, fy1 = 55 * sx, 35 * sy, W - 55 * sx, H - 35 * sy
    lw = max(1, int(S))
    d.rectangle([fx0, fy0, fx1, fy1], outline=FRAME, width=lw)
    for cx, cy, kx, ky in ((fx0, fy0, 1, 1), (fx1, fy0, -1, 1), (fx1, fy1, -1, -1), (fx0, fy1, 1, -1)):
        for off, ln in ((0, 140), (12, 100), (25, 60)):
            x, y = cx + kx * off * sx, cy + ky * off * sy
            d.line([(x, y + ky * ln * sy), (x, y), (x + kx * ln * sx, y)], fill=BRIGHT, width=lw)
        dx, dy, r = cx + kx * 41 * sx, cy + ky * 41 * sy, 5 * sx
        d.polygon([(dx, dy - r), (dx + r, dy), (dx, dy + r), (dx - r, dy)], fill=BRIGHT)

    def font(path, size):
        try:
            return ImageFont.truetype(str(path), int(size))
        except OSError:
            return ImageFont.load_default()

    def tracked(cy, text, fnt, fill, track):
        widths = [d.textlength(c, font=fnt) for c in text]
        x = W / 2 - (sum(widths) + track * (len(text) - 1)) / 2
        b = fnt.getbbox("A")
        y = cy - (b[1] + b[3]) / 2
        for c, cw in zip(text, widths):
            d.text((x, y), c, font=fnt, fill=fill)
            x += cw + track

    cy = H / 2
    tracked(cy - 40 * sy, "LYNX DECK", font(F_CAP, 118 * sy), TEXT, 40 * sx)
    # a gold rule with a diamond at its centre and at each end
    rw = 520 * sx
    d.line([(W / 2 - rw / 2, cy + 62 * sy), (W / 2 + rw / 2, cy + 62 * sy)], fill=GOLD_MID, width=lw)
    for x, r in ((W / 2, 9 * sx), (W / 2 - rw / 2, 5 * sx), (W / 2 + rw / 2, 5 * sx)):
        y = cy + 62 * sy
        d.polygon([(x, y - r), (x + r, y), (x, y + r), (x - r, y)], fill=GOLD)
    tracked(cy + 128 * sy, "LOADING", font(F_CAP, 34 * sy), TEXT_SOFT, 22 * sx)
    name = (name if name is not None else socket.gethostname()).upper()
    for pre in ("LYNX-DECK-", "LYNXDECK-", "LYNX-DECK"):     # Lynx-Deck-GB3JT: just GB3JT
        if name.startswith(pre) and len(name) > len(pre):
            name = name[len(pre):]
            break
    if name:
        tracked(H - 35 * sy - 72 * sy, name, font(F_CAP, 24 * sy), TEXT_SOFT, 6 * sx)
    return img.resize((w, h), Image.LANCZOS)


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


# What is happening, in two styles: plain, or a 1950s public information
# film, in jest (Settings, boot captions).
CAPTIONS = {
    "plain": {
        "boot": "Starting up",
        "sink": "Waiting for the screen or transmitter to say what it takes",
        "start": "Starting the player",
        "restart": "Restarting the player",
    },
    "retro": {
        "boot": "Warming the valves. Please do not adjust your set.",
        "sink": "Making polite enquiries of the transmitter.",
        "start": "Threading the film. Kindly remain seated.",
        "restart": "A short intermission. Normal service will be resumed.",
    },
}
BOOT_CAPTION = CACHE / "boot-caption.txt"


def caption(stage: str, style: str = "plain") -> str:
    return CAPTIONS.get(style, CAPTIONS["plain"]).get(stage, "")


def show_stage(stage: str, style: str = "plain") -> bool:
    """The boot screen with the caption for a stage; also leaves the boot
    caption in the chosen style for the next boot (the boot service runs
    before the Deck's settings can be read)."""
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        BOOT_CAPTION.write_text(caption("boot", style))
    except OSError:
        pass
    return show(caption(stage, style))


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
    base = CACHE / f"{w}x{h}-{socket.gethostname()}.png"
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
        if not text:
            try:
                text = BOOT_CAPTION.read_text().strip()
            except OSError:
                text = caption("boot")
        sys.exit(0 if show(text) else 1)
