"""What the HDMI sink (the box on the end of the cable) says it takes, from
the ELD the Pi's sound driver keeps (18 Dec 2026).

A Pi asked for six channels by a stereo-only sink (an ATEM, a Lynx-Tx in
stereo/AAC mode, a stale EDID after an upset) hangs the player: the Deck
then crash-looped. So 5.1 is only used when the sink offers it.
"""
from __future__ import annotations

import glob
import re
import subprocess


def _sads_max(sads):
    """Most LPCM channels in a run of 3-byte short audio descriptors."""
    best = 0
    for k in range(0, len(sads) - 2, 3):
        if (sads[k] >> 3) & 0x0F == 1:
            best = max(best, (sads[k] & 0x07) + 1)
    return best


def _from_eld_bytes(e):
    if len(e) < 20 or not any(e):
        return None
    mnl, count = e[4] & 0x1F, e[5] >> 4
    name = bytes(e[20:20 + mnl]).decode("ascii", "replace").strip("\x00 ")
    sads = e[20 + mnl:20 + mnl + 3 * count]
    return {"valid": True, "name": name, "max_ch": _sads_max(sads) or 2}


def _from_amixer(card):
    """The ELD as the Pi's sound driver holds it (the 'ELD' control)."""
    try:
        r = subprocess.run(["amixer", "-c", card, "cget", "iface=PCM,name=ELD"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r": values=([0-9a-fx,]+)", r.stdout)
    if not m:
        return None
    try:
        return _from_eld_bytes(bytes(int(v, 16) for v in m.group(1).split(",") if v))
    except ValueError:
        return None


def _from_edid():
    """Last resort: the EDID on the cable (its CEA audio block)."""
    for p in sorted(glob.glob("/sys/class/drm/card*-HDMI-A-1/edid")):
        try:
            if open(p.rsplit("/", 1)[0] + "/status").read().strip() != "connected":
                continue
            e = open(p, "rb").read()
        except OSError:
            continue
        if len(e) < 256:
            continue
        name = ""
        for o in (54, 72, 90, 108):
            if e[o] == 0 and e[o + 1] == 0 and e[o + 3] == 0xFC:
                name = e[o + 5:o + 18].split(b"\x0a")[0].decode("ascii", "replace").strip()
        best = 0
        for x in range(128, len(e), 128):
            blk = e[x:x + 128]
            if blk[0] != 0x02:
                continue
            i, d = 4, blk[2]
            while i < d:
                tag, n = blk[i] >> 5, blk[i] & 0x1F
                if tag == 1:
                    best = max(best, _sads_max(blk[i + 1:i + 1 + n]))
                i += 1 + n
        return {"valid": True, "name": name, "max_ch": best or 2}
    return None


def hdmi_sink(card="vc4hdmi0"):
    """{"valid": bool, "name": str, "max_ch": int}. valid False (unknown)
    when no ELD is to be had: nothing plugged in, or mid hot-plug. The
    sound driver's own copy first (that is what the player is held to)."""
    got = _from_proc(card) or _from_amixer(card) or _from_edid()
    return got or {"valid": False, "name": "", "max_ch": 0}


def _from_proc(card):
    paths = sorted(glob.glob(f"/proc/asound/{card}/eld#*"))
    for p in paths:
        try:
            txt = open(p).read()
        except OSError:
            continue
        kv = {}
        for line in txt.splitlines():
            k, _, v = line.partition("\t")
            kv[k.strip()] = v.strip()
        if kv.get("monitor_present") != "1" or kv.get("eld_valid") != "1":
            continue
        max_ch = 0
        for k, v in kv.items():
            m = re.fullmatch(r"sad(\d+)_coding_type", k)
            if m and "LPCM" in v:
                try:
                    max_ch = max(max_ch, int(kv.get(f"sad{m.group(1)}_channels", "0")))
                except ValueError:
                    pass
        return {"valid": True, "name": kv.get("monitor_name", ""), "max_ch": max_ch or 2}
    return None


def takes_51(info=None):
    """True unless the sink is known to take stereo only."""
    info = info or hdmi_sink()
    return not info["valid"] or info["max_ch"] >= 6


# CTA video mode numbers (VIC) -> (width, height, frames a second), the ones
# a Lynx Deck or Tx meets. 4K25 and its kin are offered only this way.
VIC = {1: (640, 480, 60), 4: (1280, 720, 60), 16: (1920, 1080, 60), 19: (1280, 720, 50),
       31: (1920, 1080, 50), 32: (1920, 1080, 24), 33: (1920, 1080, 25), 34: (1920, 1080, 30),
       60: (1280, 720, 24), 61: (1280, 720, 25), 62: (1280, 720, 30), 93: (3840, 2160, 24),
       94: (3840, 2160, 25), 95: (3840, 2160, 30), 96: (3840, 2160, 50), 97: (3840, 2160, 60)}


def cable_modes():
    """{(w, h, fps)} the EDID on the cable offers (its CTA mode list and its
    timing descriptors, progressive), or an empty set if none can be read."""
    for p in sorted(glob.glob("/sys/class/drm/card*-HDMI-A-1/edid")):
        try:
            if open(p.rsplit("/", 1)[0] + "/status").read().strip() != "connected":
                continue
            e = open(p, "rb").read()
        except OSError:
            continue
        if len(e) < 128:
            continue
        modes = set()
        for x in range(0, len(e), 128):
            blk = e[x:x + 128]
            dtds = range(54, 126, 18) if x == 0 else ()
            if x and blk[0] == 0x02:
                i, d = 4, blk[2]
                while i < d:
                    tag, n = blk[i] >> 5, blk[i] & 0x1F
                    if tag == 2:
                        for v in blk[i + 1:i + 1 + n]:
                            v = v & 0x7F if (v & 0x7F) <= 64 else v
                            if v in VIC:
                                modes.add(VIC[v])
                    i += 1 + n
                dtds = range(d, 110, 18) if 4 <= d < 110 else ()
            for o in dtds:
                clk = (blk[o] | blk[o + 1] << 8) * 10_000
                if not clk or blk[o + 17] & 0x80:            # not a timing, or interlaced
                    continue
                ha = blk[o + 2] | (blk[o + 4] >> 4) << 8
                hb = blk[o + 3] | (blk[o + 4] & 0xF) << 8
                va = blk[o + 5] | (blk[o + 7] >> 4) << 8
                vb = blk[o + 6] | (blk[o + 7] & 0xF) << 8
                if ha and va:
                    modes.add((ha, va, round(clk / ((ha + hb) * (va + vb)))))
        return modes
    return set()

