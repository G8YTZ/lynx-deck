"""What the box on the HDMI cable offers, read from its EDID (from the beta branch)."""
import glob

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
