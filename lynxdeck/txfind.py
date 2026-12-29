"""Find the Lynx-Tx this Deck's HDMI cable goes into (18 Dec 2026).

A Lynx-Tx writes its name ("LYNX GB3JT") and a number of its own into the
EDID of its HDMI input, which this Pi reads off the cable, and announces
itself on the local network (mDNS, _lynx-tx._tcp, TXT id=<that number>).
Matching the two finds the right Tx even with several on the network.

Plain Python: one mDNS question (RFC 6762 6.7, answered straight back to
the asking port), so nothing to install.
"""
from __future__ import annotations

import glob
import os
import socket
import struct
import time

SERVICE = "_lynx-tx._tcp.local"
MDNS = ("224.0.0.251", 5353)


def cable_identity():
    """(name, id) of the sink on the HDMI cable, from its EDID: name from the
    monitor-name descriptor, id the 32-bit serial. (None, None) if unread."""
    paths = sorted(glob.glob("/sys/class/drm/card*-HDMI-A-1/edid")) + \
        sorted(glob.glob("/sys/class/drm/card*-HDMI-A-2/edid"))
    for p in paths:
        try:
            st = open(os.path.join(os.path.dirname(p), "status")).read().strip()
            if st != "connected":
                continue
            e = open(p, "rb").read()
        except OSError:
            continue
        ident = parse_edid(e)
        if ident[1] is not None:
            return ident
    return None, None


def parse_edid(e):
    if len(e) < 128 or e[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None, None
    serial = struct.unpack("<I", e[12:16])[0]
    name = None
    for o in (54, 72, 90, 108):
        if e[o] == 0 and e[o + 1] == 0 and e[o + 3] == 0xFC:
            name = e[o + 5:o + 18].split(b"\x0a")[0].decode("ascii", "replace").strip()
    return name, serial


# ---- a minimal mDNS browse -------------------------------------------------
def _qname(name):
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"


def _read_name(buf, i, depth=0):
    parts = []
    while True:
        n = buf[i]
        if n == 0:
            return ".".join(parts), i + 1
        if n & 0xC0 == 0xC0:
            ptr = ((n & 0x3F) << 8) | buf[i + 1]
            if depth > 10:
                raise ValueError("loop")
            rest, _ = _read_name(buf, ptr, depth + 1)
            if rest:
                parts.append(rest)
            return ".".join(parts), i + 2
        parts.append(buf[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n


def _records(buf):
    qd, an, ns, ar = struct.unpack(">4H", buf[4:12])
    i = 12
    for _ in range(qd):
        _, i = _read_name(buf, i)
        i += 4
    for _ in range(an + ns + ar):
        name, i = _read_name(buf, i)
        rtype, _, _, rdlen = struct.unpack(">HHIH", buf[i:i + 10])
        i += 10
        yield name.lower(), rtype, buf, i, rdlen
        i += rdlen


def _ask(questions, timeout, into):
    """Ask once (legacy unicast: answers come straight back to this port)
    and file what comes back into the dicts of into."""
    ptrs, srv, txt, a = into
    q = struct.pack(">6H", 0, 0, len(questions), 0, 0, 0) + b"".join(
        _qname(n) + struct.pack(">HH", t, 1) for n, t in questions)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    s.settimeout(0.2)
    try:
        s.sendto(q, MDNS)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                buf, peer = s.recvfrom(9000)
            except socket.timeout:
                continue
            try:
                for name, rtype, b, i, n in _records(buf):
                    if rtype == 12 and name == SERVICE.lower():
                        ptrs[_read_name(b, i)[0].lower()] = peer[0]
                    elif rtype == 33:
                        port = struct.unpack(">H", b[i + 4:i + 6])[0]
                        srv[name] = (_read_name(b, i + 6)[0].lower(), port, peer[0])
                    elif rtype == 16:
                        kv, j = {}, i
                        while j < i + n:
                            ln = b[j]
                            item = b[j + 1:j + 1 + ln].decode("utf-8", "replace")
                            k, _, v = item.partition("=")
                            kv[k] = v
                            j += 1 + ln
                        txt[name] = kv
                    elif rtype == 1 and n == 4:
                        a[name] = socket.inet_ntoa(b[i:i + 4])
            except (IndexError, ValueError, struct.error):
                continue
    except OSError:
        pass
    finally:
        s.close()


def browse(timeout=1.5):
    """Lynx-Txs answering on the local network: [{name, addr, port, txt}].
    Asks for the service, then for any port or id not sent with it."""
    into = ptrs, srv, txt, a = {}, {}, {}, {}
    _ask([(SERVICE, 12)], timeout, into)
    missing = [(i, t) for i in ptrs for t, d in ((33, srv), (16, txt)) if i not in d]
    if missing:
        _ask(missing, 1.0, into)
    found = []
    for inst, peer in ptrs.items():
        host, port, peer2 = srv.get(inst, ("", 8090, peer))
        found.append({"name": inst.split("._")[0], "addr": a.get(host) or peer2 or peer,
                      "port": port, "txt": txt.get(inst, {})})
    return found


def find_tx():
    """(url, label, why): the switcher URL of the Tx on this Deck's cable.
    url None with why if not found; label e.g. "GB3JT"."""
    name, ident = cable_identity()
    if ident is None:
        return None, "", "no EDID on the HDMI cable"
    if not (name or "").upper().startswith("LYNX"):
        return None, "", f"the HDMI cable goes into '{name or 'an unnamed sink'}', not a Lynx-Tx"
    want = f"{ident:08x}"
    txs = browse()
    for t in txs:
        if t["txt"].get("id", "").lower() == want:
            return (f"http://{t['addr']}:{t['port']}", t["txt"].get("call") or name[5:].strip(),
                    "found")
    return None, name[5:].strip(), (f"'{name}' is on the cable but did not answer on the network"
                                    f" ({len(txs)} other Lynx-Tx found)")


def ask_replug(src="", typed=""):
    """The ROCK's own default EDID ('RK-UHD') on the cable: a Lynx-Tx whose
    own EDID this Pi has not read (the Pi keeps what it read until a
    hot-plug). Ask the Tx to re-present its EDID, as pulling the cable would:
    the one whose address is typed in Settings, else the one Lynx-Tx on the
    network. The typed one first, because a Tx on another subnet or VLAN
    never answers the network question (GB3JT, 29 Dec 2026: the Deck on
    192.168.40.x knew the Tx's address, 192.168.0.65, yet could not ask, and
    stayed on stereo). (asked, why)."""
    import urllib.parse
    import urllib.request
    txs = [] if typed else browse()
    if not typed and len(txs) != 1:
        return False, (f"{len(txs)} Lynx-Tx on the network: not asking"
                       if txs else "no Lynx-Tx answered on the network")
    if typed:
        base = where = typed
    else:
        t = txs[0]
        base = f"http://{t['addr']}:{t['port']}"
        where = f"{t['txt'].get('call') or t['name']} at {t['addr']}"
    url = f"{base}/replug?src={urllib.parse.quote(src)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=b"", method="POST"),
                                    timeout=3) as r:
            r.read()
        return True, f"asked {where}"
    except Exception as exc:
        return False, f"{where} did not do it ({exc})"

