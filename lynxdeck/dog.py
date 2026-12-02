"""The DOG: a station ident drawn over the picture, clip by clip.

One transparent PNG, uploaded on the web page - the same 1920x1080 artwork
the ATEM keys now. Each clip has a DOG tick box: test cards and anything
else that carries its own ident have it off, everything else has it on.
With no PNG uploaded there is no DOG at all.

A stop-gap for the ATEM and Companion days. Once the Deck feeds Lynx-Tx
over SRT, the Tx keys the DOG for every source and this one is switched
off; the tick box then tells the Tx which clips want one.

HOW IT REACHES THE SCREEN
-------------------------
mpv's overlay-add, which takes raw premultiplied BGRA. Drawn on mpv's OSD,
which on the Pi 4 sits above the hardware-decoded video as well as stills:
tested on the GB3JT Deck with moving video (2 Dec 2026). It is composited
by the display hardware, so the zero-copy video path and its CPU figure are
untouched.

The raw file is made once per upload and screen size, under a name that
includes the PNG's modification time: mpv maps the file it is given, so an
old one is never overwritten while it may still be on screen.
"""
import asyncio
import logging
from pathlib import Path

log = logging.getLogger(__name__)

SOURCE = "dog.png"
NAME = "name.txt"      # the file name it was uploaded as, for the web page


class DogError(Exception):
    pass


def dog_dir(cfg) -> Path:
    # A dot directory inside the media folder: the library skips it, and
    # the DOG travels with the media if the folder is moved or backed up.
    return Path(cfg.media_dir) / ".dog"


def source(cfg) -> Path:
    return dog_dir(cfg) / SOURCE


def present(cfg) -> bool:
    return source(cfg).is_file()


def status(cfg) -> dict:
    p = source(cfg)
    if not p.is_file():
        return {"present": False}
    try:
        from PIL import Image
        with Image.open(p) as im:
            w, h = im.size
    except Exception:
        w = h = None
    try:
        name = (dog_dir(cfg) / NAME).read_text().strip()
    except OSError:
        name = ""
    return {"present": True, "name": name or SOURCE, "width": w, "height": h,
            "bytes": p.stat().st_size}


def _check(path: Path):
    """A PNG with real transparency, or a reason why not."""
    try:
        from PIL import Image
    except ImportError:
        raise DogError("python3-pil is not installed on this Deck")
    try:
        with Image.open(path) as im:
            im.load()
            if im.format != "PNG":
                raise DogError(f"that is a {im.format or 'unknown'} file, not a PNG")
            rgba = im.convert("RGBA")
    except DogError:
        raise
    except Exception as exc:
        raise DogError(f"not a readable image ({exc})")
    lo, _ = rgba.getchannel("A").getextrema()
    if lo == 255:
        # Fully opaque: it would cover the whole picture.
        raise DogError("the PNG has no transparency, so it would cover the "
                       "whole picture: export it with a transparent background")
    return rgba.size


async def save(cfg, tmp: Path, name: str = "") -> dict:
    """Check an upload and put it in place, replacing any DOG before it."""
    size = await asyncio.to_thread(_check, tmp)
    d = dog_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    tmp.replace(source(cfg))
    (d / NAME).write_text((name or SOURCE)[:120])
    for old in d.glob("dog-*.bgra"):
        old.unlink(missing_ok=True)   # a new picture: every old raw is stale
    log.info("DOG uploaded (%dx%d)", *size)
    return status(cfg)


def delete(cfg) -> bool:
    d = dog_dir(cfg)
    had = source(cfg).is_file()
    source(cfg).unlink(missing_ok=True)
    (d / NAME).unlink(missing_ok=True)
    for old in d.glob("dog-*.bgra"):
        old.unlink(missing_ok=True)
    return had


def _convert(src: Path, dst: Path, w: int, h: int):
    import numpy as np
    from PIL import Image
    with Image.open(src) as im:
        rgba = im.convert("RGBA")
    if rgba.size != (w, h):
        # Artwork for 1920x1080 on a screen of another size: scaled whole,
        # so the DOG keeps its place in the frame.
        rgba = rgba.resize((w, h), Image.LANCZOS)
    a = np.asarray(rgba, dtype=np.uint16)
    alpha = a[..., 3:4]
    rgb = (a[..., :3] * alpha + 127) // 255            # premultiplied, as mpv wants
    bgra = np.concatenate([rgb[..., ::-1], alpha], axis=-1).astype(np.uint8)
    tmp = dst.with_suffix(".part")
    tmp.write_bytes(bgra.tobytes())
    tmp.replace(dst)


async def raw_for(cfg, w: int, h: int) -> Path | None:
    """The premultiplied BGRA for this screen size, made if need be."""
    src = source(cfg)
    if not src.is_file():
        return None
    stamp = src.stat().st_mtime_ns
    dst = dog_dir(cfg) / f"dog-{w}x{h}-{stamp}.bgra"
    if not dst.is_file():
        await asyncio.to_thread(_convert, src, dst, w, h)
        log.info("DOG prepared for %dx%d", w, h)
    return dst
