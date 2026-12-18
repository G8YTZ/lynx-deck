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
