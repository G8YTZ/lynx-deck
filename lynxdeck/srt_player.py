"""SRT output: the Deck as a source for Lynx-Tx, over the network.

Chosen with output: srt in the config. Instead of mpv drawing on HDMI, the
Deck sends one continuous transport stream over SRT to a Lynx-Tx SRT input
(switcher.py, s1 to s4), clip after clip, on one connection:

  ffmpeg -re (each clip, copied as it is)  ->  relay (this file)
      ->  srt-live-transmit  ->  the Tx

PASS-THROUGH (G8YTZ, 12 Dec 2026): a video clip is not decoded or encoded
here. ffmpeg copies its streams into a transport stream at real-time pace,
so 4K HEVC with AC-3 5.1 reaches the Tx exactly as stored, with no loss and
next to no work for a Pi 4. Stills (and the default slide) have no stream
to copy: they are encoded once here, 1080p H.264 with silence, and the Tx
scales them to the programme.

THE RELAY keeps the SRT connection up from clip to clip and does two jobs
on the way through:
  - each clip's PAT and PMT get a new version number, so the Tx's demuxer
    sees the new programme (another codec, size or sound) and rebuilds
    that input's decoders, instead of ignoring a "version 0" it has had;
  - the PMT gains a cue track (PID 0x1FF0, private data registered "KLVA",
    as GStreamer's own muxer declares KLV), carrying timed KLV cues:

        {"clip": "<name>", "dog": true|false, "clock": true|false}

    at each change and once a second. The DOG and the station clock are not
    drawn on this path: the Tx keys both over every source (G8YTZ, 12 Dec
    2026), and these cues tell it which clips want them.

Same interface as player.Mpv, so the engine, the scheduler, the HyperDeck
and REST controls all work unchanged.
"""
import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

from .player import PlayerError

log = logging.getLogger(__name__)


def _end_relay(relay):
    """End a relay and everything it started. Asked politely (stdin closed:
    it stops its clip and the link), then its whole process group. A relay
    that had to be killed used to leave its srt-live-transmit, its filler
    and its clip's ffmpeg running: after a few changes of address a Deck
    was sending four streams at once, two to one Tx input, one to a
    receiver tested earlier (GB3JT, 15 Dec 2026)."""
    if relay is None:
        return
    if relay.poll() is None:
        try:
            relay.stdin.close()
            relay.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
    for sig, wait in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(relay.pid, sig)          # its group: still there if any child is
        except ProcessLookupError:
            return
        except OSError:
            return
        end = time.time() + wait
        while time.time() < end:
            relay.poll()                       # reap it, or it lingers as a zombie
            try:
                os.killpg(relay.pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)

KLV_KEY = bytes.fromhex("060E2B34020B01010E01030101000000")   # private use: Lynx cues
CUE_PID = 0x1FF0
TS = 188


def klv(value: dict) -> bytes:
    body = json.dumps(value, separators=(",", ":")).encode()
    n = len(body)
    length = bytes([n]) if n < 128 else bytes([0x82, n >> 8, n & 0xFF])
    return KLV_KEY + length + body


def parse_klv(data: bytes):
    """The cue in one KLV packet, or None (used by tests and by Lynx-Tx)."""
    if len(data) < 17 or data[:16] != KLV_KEY:
        return None
    n, i = data[16], 17
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[17:17 + k], "big")
        i = 17 + k
    try:
        return json.loads(data[i:i + n].decode())
    except ValueError:
        return None


def crc32_mpeg(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if crc & 0x80000000 else (crc << 1) & 0xFFFFFFFF
    return crc


WRAP = 1 << 33                    # PTS, DTS and PCR base: 90 kHz, 33 bits
# ffmpeg -muxdelay: how long before its time each picture is sent, so how
# much of the old clip a receiver still shows after a cut (0.7 s played on
# visibly, GB3JT, 14 Dec 2026). Receivers keep their own buffers.
MUXDELAY_90K = 27000              # 0.3 s


class Rewriter:
    """Packet by packet, a splicer: one continuous transport stream out of
    clip after clip (G8YTZ, 14 Dec 2026: "a constant stream with no
    glitching").

    Each clip is a fresh ffmpeg: its clock starts near zero again and its
    continuity counters at 0. Here every source's PCR, PTS and DTS are
    shifted so they carry on from the last source's at real time, and the
    counters run on per PID, so a receiver (Lynx-Tx, Lynx Rx, a Zgemma)
    sees one stream that never restarts. The PMT version changes only when
    the streams themselves do (another codec, another sound): a decoder
    then rebuilds, as it must; clip to clip in the same format it never
    notices the join. The PMT also gains the cue track (CUE_PID).
    Sections are assumed to fit one packet, which ffmpeg's always do."""

    def __init__(self):
        self.version = 0
        self.pmt_pids = set()
        self.cue_cc = 0
        self.streams = None           # the PMT's (type, pid) list, to spot a change
        self.cc = {}                  # pid -> last counter sent
        self.offset = 0               # added to this source's PCR, PTS and DTS
        self.pending = False          # a new source: set offset at its first stamp
        self.out_pcr = None           # last PCR base sent, and when (monotonic)
        self.out_wall = 0.0
        self.clock0 = None            # (PCR, monotonic): the stream's clock from the start
        self.mark = None              # this packet's due time (90 kHz), if it has one
        self.last_sent = None         # the last mark actually sent (the relay sets it)
        self.max_vdts = None          # the latest picture decode time written

    def new_clip(self):
        """The next packets come from another source (a clip, the filler)."""
        self.pmt_pids = set()
        self.pending = self.out_pcr is not None

    # ----- time ----------------------------------------------------------------
    def _expected(self):
        """Where the next source's first PCR goes: the stream's own clock,
        which runs at real time from the first source on, but never before
        one frame after the last PCR sent (so no picture is shown twice).

        Not the last PCR run on: each new ffmpeg (-re) sends its first
        moments about 0.3 s ahead of real time, and carrying that on put
        every following clip 0.3 s further ahead, the black too. Receivers
        fell a second or more behind and raced to catch up after each
        clip change (GB3JT, 14 Dec 2026)."""
        now = time.monotonic()
        if self.clock0 is None:
            self.clock0 = (self.out_pcr, self.out_wall)
        c0, w0 = self.clock0
        clock = (c0 + int((now - w0) * 90000)) % WRAP
        last = self.last_sent if self.last_sent is not None else self.out_pcr
        # clear of the last source's pictures: the last mark sent is a PCR,
        # and pictures sent with it can be due a frame or two after it
        after = (last + 9000) % WRAP                          # 0.1 s
        if self.max_vdts is not None:
            # and after the last picture's own decode time: a thin source
            # (the black) carries PCRs sparsely, so pictures can be due well
            # after the last PCR sent
            clear = (self.max_vdts - MUXDELAY_90K + 5400) % WRAP   # 60 ms: a picture can lead its PCR by a little under the mux delay
            if (clear - after) % WRAP < WRAP // 2:
                after = clear
        return after if (after - clock) % WRAP < WRAP // 2 else clock

    def _shift(self, t, is_pcr):
        if self.pending:
            want = self._expected() if is_pcr else (self._expected() + MUXDELAY_90K) % WRAP
            self.offset = (want - t) % WRAP
            self.pending = False
        return (t + self.offset) % WRAP

    def _pcr(self, pkt):
        """Shift the PCR in this packet's adaptation field, if any."""
        if not (pkt[3] & 0x20) or pkt[4] < 7 or not (pkt[5] & 0x10):
            return
        b = pkt[6:12]
        base = (b[0] << 25) | (b[1] << 17) | (b[2] << 9) | (b[3] << 1) | (b[4] >> 7)
        base = self._shift(base, True)
        self.out_pcr, self.out_wall = base, time.monotonic()
        if self.clock0 is None:
            self.clock0 = (base, self.out_wall)
        self.mark = base
        pkt[6] = (base >> 25) & 0xFF
        pkt[7] = (base >> 17) & 0xFF
        pkt[8] = (base >> 9) & 0xFF
        pkt[9] = (base >> 1) & 0xFF
        pkt[10] = ((base & 1) << 7) | (pkt[10] & 0x7F)

    def due(self, mark):
        """When a packet with this mark should leave, by the station clock
        (the first PCR ever, run on at real time), or None before it."""
        if self.clock0 is None:
            return None
        c0, w0 = self.clock0
        d = (mark - c0) % WRAP
        return w0 + (d / 90000 if d < WRAP // 2 else -((WRAP - d) / 90000))

    def rebase(self, mark):
        """A jump in a source's own timestamps: the station clock takes this
        mark as now."""
        self.clock0 = (mark, time.monotonic())

    @staticmethod
    def _read_ts(b, i):
        return (((b[i] >> 1) & 7) << 30) | (b[i + 1] << 22) | ((b[i + 2] >> 1) << 15) \
            | (b[i + 3] << 7) | (b[i + 4] >> 1)

    @staticmethod
    def _write_ts(b, i, t):
        b[i] = (b[i] & 0xF0) | (((t >> 30) & 7) << 1) | 1
        b[i + 1] = (t >> 22) & 0xFF
        b[i + 2] = (((t >> 15) & 0x7F) << 1) | 1
        b[i + 3] = (t >> 7) & 0xFF
        b[i + 4] = ((t & 0x7F) << 1) | 1

    def _pes(self, pkt):
        """Shift PTS and DTS in a PES header starting in this packet."""
        off = 4 + (1 + pkt[4] if pkt[3] & 0x20 else 0)
        if off + 19 > TS or pkt[off:off + 3] != b"\x00\x00\x01":
            return
        if pkt[off + 3] in (0xBC, 0xBE, 0xBF, 0xF0, 0xF1, 0xF2, 0xF8, 0xFF):
            return
        flags = pkt[off + 7] >> 6
        if flags & 2:                                  # PTS (and DTS)
            pts = self._read_ts(pkt, off + 9)
            dts = self._read_ts(pkt, off + 14) if flags == 3 else None
            first = self._shift(dts if dts is not None else pts, False)
            if 0xE0 <= pkt[off + 3] <= 0xEF:               # a picture
                if self.max_vdts is None or (first - self.max_vdts) % WRAP < WRAP // 2:
                    self.max_vdts = first
            if dts is not None:
                self._write_ts(pkt, off + 14, first)
                self._write_ts(pkt, off + 9, (pts + self.offset) % WRAP)
            else:
                self._write_ts(pkt, off + 9, first)
            # (The gate times by the PCR alone. A picture's decode time less
            # the mux delay was used as well, but in the Sony camera's clips
            # the two sit 280 ms apart: packets were held by one clock and
            # found late by the other, 19 times a second, and the stream went
            # out in lumps (GB3JT, 14 Dec 2026).)

    # ----- packets -------------------------------------------------------------
    def _section(self, pkt):
        if not pkt[1] & 0x40:
            return None, None
        off = 4
        if pkt[3] & 0x20:
            off += 1 + pkt[4]
        off += 1 + pkt[off]                       # pointer field
        return off, ((pkt[off + 1] & 0x0F) << 8) | pkt[off + 2]

    def packet(self, data: bytes) -> bytes:
        self.mark = None
        pkt = bytearray(data)
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == 0:
            off, length = self._section(pkt)
            if off is None:
                return bytes(pkt)
            sec = bytearray(pkt[off:off + 3 + length])
            for i in range(8, len(sec) - 4, 4):
                prog = (sec[i] << 8) | sec[i + 1]
                if prog:
                    self.pmt_pids.add(((sec[i + 2] & 0x1F) << 8) | sec[i + 3])
            return self._restamp(pkt, off, sec)
        if pid in self.pmt_pids:
            off, length = self._section(pkt)
            if off is None:
                return bytes(pkt)
            sec = bytearray(pkt[off:off + 3 + length])
            # the streams: (type, pid) after the program info; a change of
            # codec or sound is a new version, nothing else is
            pil = ((sec[10] & 0x0F) << 8) | sec[11]
            i, streams = 12 + pil, []
            while i + 5 <= len(sec) - 4:
                streams.append((sec[i], ((sec[i + 1] & 0x1F) << 8) | sec[i + 2]))
                i += 5 + (((sec[i + 3] & 0x0F) << 8) | sec[i + 4])
            if streams != self.streams:
                if self.streams is not None:
                    self.version = (self.version + 1) % 32
                self.streams = streams
            # add the cue track before the CRC: type 0x06, registration "KLVA"
            es = bytes([0x06, 0xE0 | (CUE_PID >> 8), CUE_PID & 0xFF, 0xF0, 6,
                        0x05, 4]) + b"KLVA"
            if es not in sec:
                sec = sec[:-4] + es + sec[-4:]
                n = len(sec) - 3
                sec[1] = (sec[1] & 0xF0) | (n >> 8)
                sec[2] = n & 0xFF
            return self._restamp(pkt, off, sec)
        if self.pending and not ((pkt[3] & 0x20) and pkt[4] >= 7 and (pkt[5] & 0x10)):
            # A new source is placed by its own clock, its first PCR, never by
            # a sound packet ahead of it: a 5.1 clip's AC-3 (passed through as
            # stored) came first with times apart from its pictures, the clip
            # was placed ahead, and receivers raced to catch up at its start
            # (GB3JT, 14 Dec 2026). Anything before that PCR is dropped.
            return b""
        self._pcr(pkt)
        if pkt[1] & 0x40:
            self._pes(pkt)
        return bytes(pkt)

    # End of stream for the decoder: show every picture held for reordering,
    # now. Sent at a cut, a receiver otherwise held the old clip's last few
    # pictures until the next clip's data pushed them out: a pause, a few
    # more frames of the old clip, then the switch (GB3JT, 14 Dec 2026).
    END_NAL = {0x24: b"\x00\x00\x01\x4a\x01",     # HEVC end of bitstream
               0x1B: b"\x00\x00\x01\x0b",         # H.264 end of stream
               0x02: b"\x00\x00\x01\xb7"}         # MPEG-2 sequence end

    def end_of_stream(self) -> bytes:
        for kind, pid in self.streams or []:
            nal = self.END_NAL.get(kind)
            if nal is None:
                continue
            pes = b"\x00\x00\x01\xe0" + (3 + len(nal)).to_bytes(2, "big") + b"\x80\x00\x00" + nal
            stuff = TS - 4 - len(pes)
            af = bytes([stuff - 1, 0x00]) + b"\xff" * (stuff - 2)
            return bytes([0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x30]) + af + pes
        return b""

    def number(self, data: bytes) -> bytes:
        """Continuity counters that run on across sources, set as packets
        are sent (a cut drops packets already rewritten)."""
        out = bytearray(data)
        for i in range(0, len(out), TS):
            pid = ((out[i + 1] & 0x1F) << 8) | out[i + 2]
            if out[i + 3] & 0x10:
                n = (self.cc.get(pid, -1) + 1) & 0x0F
                self.cc[pid] = n
            else:
                n = self.cc.get(pid, 0)
            out[i + 3] = (out[i + 3] & 0xF0) | n
        return bytes(out)

    def _restamp(self, pkt, off, sec):
        sec[5] = (sec[5] & 0xC1) | (self.version << 1)
        body = bytes(sec[:-4])
        sec = body + crc32_mpeg(body).to_bytes(4, "big")
        out = bytes(pkt[:off]) + sec
        if len(out) > TS:
            return bytes(pkt)                      # would not fit: leave it be
        return out + b"\xFF" * (TS - len(out))

    def cue_packets(self, cue: dict) -> bytes:
        """One PES (private_stream_1, data-aligned, no PTS) holding the KLV,
        as GStreamer's muxer writes it; split into packets."""
        data = klv(cue)
        pes = b"\x00\x00\x01\xBD" + (len(data) + 3).to_bytes(2, "big") + b"\x84\x00\x00" + data
        out = b""
        first = True
        while pes:
            room = TS - 4
            chunk = pes[:room]
            pes = pes[len(chunk):]
            head = bytes([0x47, (0x40 if first else 0) | (CUE_PID >> 8), CUE_PID & 0xFF])
            if len(chunk) < room:                  # stuff with an adaptation field
                stuff = room - len(chunk)
                af = bytes([stuff - 1]) + (b"\x00" + b"\xFF" * (stuff - 2) if stuff > 1 else b"")
                out += head + bytes([0x30 | self.cue_cc]) + af + chunk
            else:
                out += head + bytes([0x10 | self.cue_cc]) + chunk
            self.cue_cc = (self.cue_cc + 1) & 0x0F
            first = False
        return out


class SrtPlayer:
    def __init__(self, cfg, on_event=None):
        self.cfg = cfg
        self.on_event = on_event
        self.current = None
        self.is_still = False
        self.paused = True
        self.eof = False
        self.repeat = False
        self.dog_file = None
        self.cue = {"clip": "", "dog": False, "clock": False}
        self.relay = None              # srt_relay.py: the connection and every packet
        self._out = threading.Lock()   # commands to the relay
        self._relinking = False
        self.gen = 0                   # this clip's number, to match its events
        self.ff_pid = None             # this clip's ffmpeg, while it runs
        self._loop = None
        self._t_start = 0.0            # monotonic when this clip started playing
        self._t_from = 0.0             # clip position it started from
        self._t_paused = None
        self._still_encoder = None
        self._no_burst = []            # see start()
        self._stills_lock = threading.Lock()
        self._filler_args = None       # black between clips, once encoded
        self.connected = False
        self.link_since = None         # when the link last came up or went down
        self.on_air = "nothing"        # clip, black or nothing, as the relay says

    # ----- the connection, for good -------------------------------------------

    def _uri(self):
        u = self.cfg.srt_uri
        sep = "&" if "?" in u else "?"
        # maxbw: SRT otherwise paces to the rate it has measured, so a big
        # keyframe went out over a few hundred ms and the Tx got its
        # pictures in bursts (GB3JT, 13 Dec 2026). 100 Mb/s: a LAN or a
        # good link; the average is the clip's own.
        u += (f"{sep}mode=caller&latency={int(self.cfg.srt_latency)}"
              f"&maxbw={int(getattr(self.cfg, 'srt_maxbw_mbps', 100)) * 125000}")
        if self.cfg.srt_passphrase:
            u += f"&passphrase={self.cfg.srt_passphrase}&pbkeylen=16"
        return u

    def _start_relay(self):
        if not shutil.which("srt-live-transmit"):
            raise PlayerError("srt-live-transmit is missing: sudo apt install srt-tools")
        # Its own process, so nothing the Deck does (an upload at full speed)
        # can hold up a packet (see srt_relay.py).
        self.relay = subprocess.Popen(
            [sys.executable, "-m", "lynxdeck.srt_relay", self._uri()],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
            # Its own process group, so ending it ends its children too
            # (srt-live-transmit, the filler, the clip's ffmpeg): see _end_relay.
            start_new_session=True)
        threading.Thread(target=self._events, args=(self.relay,), daemon=True).start()
        self._tell(op="cue", cue=self.cue)
        if self._filler_args:
            self._tell(op="filler", args=self._filler_args)

    def _tell(self, **cmd):
        with self._out:
            try:
                if self.relay is None or self.relay.poll() is not None:
                    if self._relinking:
                        return                 # relink starts the one new relay
                    _end_relay(self.relay)     # a dead relay's children, if any
                    self._start_relay_locked()
                self.relay.stdin.write(json.dumps(cmd) + "\n")
                self.relay.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                log.warning("SRT relay: %s", exc)
                self.relay = None

    def status(self):
        """For the web page: where it sends, the link, what is on air."""
        setting = str(getattr(self.cfg, "srt_audio", "auto")).lower()
        t = getattr(self, "tx_sound", None)
        return {"uri": self.cfg.srt_uri, "connected": self.connected,
                "since": self.link_since, "onAir": self.on_air,
                "codec": self._fmt(), "size": self.cfg.srt_size,
                "sound": {"setting": setting, "house": self._house_mode(),
                          "txReached": t is not None, "txLive": t["live"] if t else None}}

    async def relink(self):
        """A new address: a fresh relay to it, the clip on air carrying on."""
        pos = await self.get_time()
        playing = bool(self._t_start) and not self.paused and self.current is not None
        with self._out:
            old, self.relay = self.relay, None
            self._relinking = True
        try:
            # Off the event loop: a stuck relay takes a few seconds to end,
            # and the web page and the deck protocol must not wait on it.
            await asyncio.get_running_loop().run_in_executor(None, _end_relay, old)
            self.connected, self.link_since, self.on_air = False, None, "nothing"
            self._start_relay()
        finally:
            self._relinking = False
        if playing:
            self._run(self.current, self.is_still, 0.0 if self.is_still else pos)
        log.info("SRT output now to %s", self.cfg.srt_uri)

    async def apply_audio(self):
        """A new house sound, from the web page: the black and the stills
        are redone in it in the background (the relay takes the new black
        when ready), and the clip on air carries on in it from where it was."""
        threading.Thread(target=self._encode_stills, daemon=True).start()
        if self.current is not None and not self.is_still and self._t_start and not self.paused:
            self._run(self.current, False, await self.get_time())
        log.info("SRT house sound now %s", self._house_mode())

    def _start_relay_locked(self):
        self._out.release()
        try:
            self._start_relay()
        finally:
            self._out.acquire()

    def _events(self, relay):
        for line in relay.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("ev")
            if kind == "late":
                log.warning("SRT output in 30 s: %d runs of packets late, worst %d ms "
                            "(the clip reaching the Deck late: storage or CPU); "
                            "%d jumps in the clip's timestamps stepped over",
                            ev["count"], ev["worst_ms"], ev.get("jumps", 0))
            elif kind == "onair":
                self.on_air = ev.get("what", "nothing")
            elif kind == "link":
                self.connected = ev["up"]
                self.link_since = time.time()
                log.info("SRT link %s", "up" if ev["up"] else "down: redialling")
            elif kind == "started" and ev["gen"] == self.gen:
                self.ff_pid = ev["pid"]
            elif kind == "end" and ev["gen"] == self.gen:
                self.ff_pid = None
                rc = ev.get("rc")
                if rc not in (0, None, -signal.SIGTERM) and ev.get("err"):
                    log.warning("Clip %s: %s", self.current, ev["err"])
                if rc == -signal.SIGTERM:
                    continue                   # stopped by us
                if self.repeat and not self.is_still:
                    self._run(self.current, False, 0.0)
                    continue
                self.eof = True
                if self.on_event and self._loop:
                    self._loop.call_soon_threadsafe(self.on_event, {"event": "end-file"})
        log.warning("SRT relay ended")

    async def start(self):
        if not self.cfg.srt_uri:
            raise PlayerError("output is srt but srt_uri is empty")
        self._loop = asyncio.get_running_loop()
        if self.relay is None or self.relay.poll() is not None:
            self._start_relay()
        if self._still_encoder is None:
            # The Pi 4's hardware encoder if it actually works (being listed
            # is not enough: ffmpeg lists it on machines with no such device)
            ok = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                                 "-i", "color=c=black:s=320x240:r=25", "-frames:v", "2",
                                 "-c:v", "h264_v4l2m2m", "-f", "null", "-"],
                                capture_output=True).returncode == 0
            self._still_encoder = "h264_v4l2m2m" if ok else "libx264"
            # ffmpeg 6.1 on sends the first half second of each clip at
            # once (-re's initial burst); the Tx sets its timing by the first
            # frame, so every frame after ran half a second short of time
            # and the picture stuttered after each clip change.
            h = subprocess.run(["ffmpeg", "-hide_banner", "-h", "full"],
                               capture_output=True, text=True).stdout
            self._no_burst = (["-readrate_initial_burst", "0"]
                              if "readrate_initial_burst" in h else [])
        if str(getattr(self.cfg, "srt_audio", "auto")).lower() == "auto":
            self.tx_sound, self.tx_sound_when = self._ask_tx(), time.time()
            threading.Thread(target=self._follow_tx, daemon=True).start()
        log.info("SRT output to %s (pass-through; stills %s; sound %s%s)", self.cfg.srt_uri,
                 self._still_encoder, self._house_mode(),
                 " following the Tx" if str(getattr(self.cfg, "srt_audio", "auto")).lower() == "auto" else "")
        threading.Thread(target=self._encode_stills, daemon=True).start()

    def _send_cue(self):
        self._tell(op="cue", cue=dict(self.cue))

    # ----- a clip ---------------------------------------------------------------

    def _ffmpeg_args(self, path, still, start):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        fps = int(self.cfg.srt_fps)
        common = ["-f", "mpegts", "-mpegts_flags", "+resend_headers", "-muxdelay", "0.3", "-pcr_period", "20", "-flush_packets", "1",
                  "-pat_period", "0.2", "pipe:1"]
        if still:
            cached = self._still_cache(path)
            if cached.is_file():
                # Encoded once, ahead: copied on cue like any clip, looped.
                return (["ffmpeg", "-hide_banner", "-loglevel", "error"]
                        + self._loop_inputs(cached) + common)
            threading.Thread(target=self._encode_still, args=(Path(path),), daemon=True).start()
            black = self._filler_cache()
            if self._fmt() != "h264" and black.is_file():
                # HEVC cannot be encoded live on a Pi 4: the black (the
                # clips' format) until this still is ready.
                log.info("Still %s not encoded yet: black until it is", Path(path).name)
                return (["ffmpeg", "-hide_banner", "-loglevel", "error"]
                        + self._loop_inputs(black) + common)
            return (["ffmpeg", "-hide_banner", "-loglevel", "error", "-re"] + self._no_burst
                    + self._still_encode_args(path, None) + common)
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re"] + self._no_burst
        # the clip's trim, an editor's in and out points, as input options:
        # copied from the keyframe at or before the in, to the out
        t_in, t_out = getattr(self, "trim", (0.0, 0.0))
        start += t_in
        if start > 0.04:
            args += ["-ss", f"{start:.3f}"]
        if t_out and t_out > start:
            args += ["-to", f"{t_out:.3f}"]
        extra_in, audio = self._audio_args(path)
        return (args + ["-i", str(path)] + extra_in + ["-map", "0:v:0", "-c:v", "copy"]
                + audio + ["-dn", "-sn"] + common)

    # ----- stills, encoded ahead ------------------------------------------------
    # A still has no stream to copy, so it was encoded at the cut: most of a
    # second before its first picture, and a messy cut to every still on
    # GB3JT (13 Dec 2026: 4 frames in the first second). Each still is now
    # encoded once into two seconds of video with silence, kept beside the
    # media (.stills/, which the library ignores), and looped by copy on
    # cue. Encoded when the Deck starts and on first use; the name carries
    # the size, rate and the picture's own time, so a changed one is redone.

    def _still_cache(self, path):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        p = Path(path)
        try:
            stamp = p.stat().st_mtime_ns
        except OSError:
            stamp = 0
        return (Path(self.cfg.media_dir) / ".stills"
                / f"{p.stem}.{w}x{h}.{int(self.cfg.srt_fps)}.{self._fmt()}.{stamp}.v2.ts")

    def _video_enc(self, rate, gop):
        """Stills and the black in the clips' format (srt_codec), so a cut to
        one changes nothing in the stream (G8YTZ, 14 Dec 2026). HEVC by
        software (the Pi 4 has no HEVC encoder): slow, but done once."""
        if getattr(self.cfg, "srt_codec", "h264").lower() in ("hevc", "h265"):
            # bframes=0: with B-frames the pictures' order at the end of the
            # file and the start of the next pass do not meet, and a looped
            # still lost a frame or two at every pass (2882 of 3000 in 2 min).
            return ["-c:v", "libx265", "-preset", "ultrafast", "-b:v", rate, "-x265-params", f"log-level=error:keyint={gop}:min-keyint={gop}:bframes=0"]
        if self._still_encoder == "h264_v4l2m2m":
            return ["-c:v", "h264_v4l2m2m", "-b:v", rate, "-g", str(gop)]
        return ["-c:v", "libx264", "-preset", "veryfast", "-b:v", rate, "-g", str(gop), "-bf", "0"]

    def _fmt(self):
        return f"{getattr(self.cfg, 'srt_codec', 'h264').lower()}.{self._house_audio()}"

    # ----- house sound: one audio format on the stream ---------------------------
    # Stereo clips carry AAC and 5.1 clips AC-3: every change between them
    # changed the stream's sound format, receivers rebuilt their sound
    # decoders and the stream dropped; the black (AAC) between two 5.1
    # clips made it two changes at once, and the receiver raced to catch up
    # (GB3JT, 14 Dec 2026). Broadcasters send everything as AC-3: stereo as
    # 2.0, surround as 5.1, and a decoder follows a change between them
    # within AC-3 without a break. Only the sound is converted, and only
    # when it is not AC-3 already; the pictures are never touched.

    # ----- following the Tx's own sound setting --------------------------------
    # One setting, on the Tx (G8YTZ, 14 Dec 2026): with srt_audio auto the
    # Deck reads the Lynx-Tx's encoder.audio_format from its status page
    # (no login) at start and every 30 s, and sends its house sound to match:
    # a stereo Tx gets AAC stereo, a 5.1 Tx AC-3. Unreachable: stereo.

    def _tx_api(self):
        u = str(getattr(self.cfg, "srt_tx_api", "") or "")
        if u:
            return u.rstrip("/")
        from urllib.parse import urlparse
        host = urlparse(self.cfg.srt_uri).hostname or ""
        return f"http://{host}:8080" if host else ""

    def _ask_tx(self):
        """The Tx's sound setting and what it sends now, or None."""
        import urllib.request
        url = self._tx_api()
        if not url:
            return None
        try:
            with urllib.request.urlopen(url + "/api/status", timeout=3) as r:
                st = json.loads(r.read().decode())
            enc = (st.get("config") or {}).get("encoder") or {}
            fmt = "5.1" if enc.get("audio_format") == "5.1" else "stereo"
            live = ((st.get("switcher") or {}).get("sound")
                    or ("AC-3 5.1" if fmt == "5.1" else "AAC stereo"))
            return {"format": fmt, "live": live, "sound_on": enc.get("audio", True)}
        except Exception:
            return None

    def _follow_tx(self):
        while True:
            got = self._ask_tx()
            before = self._house_mode()
            self.tx_sound = got
            self.tx_sound_when = time.time()
            if str(getattr(self.cfg, "srt_audio", "auto")).lower() == "auto" \
                    and self._house_mode() != before and self._loop:
                log.info("The Tx's sound is now %s: following it",
                         got["format"] if got else "unknown (stereo)")
                asyncio.run_coroutine_threadsafe(self.apply_audio(), self._loop)
            time.sleep(30)

    def _house_mode(self):
        """stereo (AAC), surround (AC-3) or copy; auto follows the Tx."""
        a = str(getattr(self.cfg, "srt_audio", "auto")).lower().replace(" ", "")
        if a == "auto":
            t = getattr(self, "tx_sound", None)
            a = t["format"] if t else "stereo"
        if a in ("5.1", "51", "surround", "ac3", "ac-3"):
            return "surround"
        return "copy" if a == "copy" else "stereo"

    def _house_audio(self):
        return "ac3" if self._house_mode() == "surround" else "aac"

    def _audio_info(self, path):
        """(codec, channels) of a clip's first sound, or None; cached."""
        try:
            key = (str(path), Path(path).stat().st_mtime_ns)
        except OSError:
            return None
        cache = self.__dict__.setdefault("_audio_cache", {})
        if key not in cache:
            gentle = (["nice", "-n", "19"] if shutil.which("nice") else [])
            r = subprocess.run(gentle + ["ffprobe", "-v", "error", "-select_streams", "a:0",
                                         "-show_entries", "stream=codec_name,channels",
                                         "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True)
            # (a .ts lists each stream twice, under its programme too)
            lines = [l for l in r.stdout.splitlines() if l.strip()] if r.returncode == 0 else []
            parts = lines[0].strip().strip(",").split(",") if lines else []
            cache[key] = (parts[0], int(parts[1])) if len(parts) >= 2 and parts[1].isdigit() else None
        return cache[key]

    def _audio_args(self, path):
        """Input additions and output options for a clip's sound. In the
        house format it is copied untouched; otherwise converted once.
        Stereo (the default, G8YTZ 14 Dec 2026): AAC stereo, a 5.1 clip
        folded down. 5.1: AC-3, stereo as 2.0. (AC-3 for everyone made a Pi 5
        Lynx Rx jump once a second, GB3JT, 14 Dec 2026; most clips are AAC
        stereo anyway.)"""
        mode = self._house_mode()
        if mode == "copy":
            return [], ["-map", "0:a:0?", "-c:a", "copy"]
        info = self._audio_info(path)
        if info is None:                     # no sound: silence, so the stream keeps its sound
            enc = (["-c:a", "ac3", "-b:a", "192k"] if mode == "surround"
                   else ["-c:a", "aac", "-b:a", "192k"])
            return (["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"],
                    ["-map", "1:a:0"] + enc + ["-shortest"])
        codec, ch = info
        if mode == "surround":
            if codec == "ac3":
                return [], ["-map", "0:a:0", "-c:a", "copy"]
            if ch > 2:
                return [], ["-map", "0:a:0", "-c:a", "ac3", "-ac", "6", "-b:a", "448k"]
            return [], ["-map", "0:a:0", "-c:a", "ac3", "-ac", "2", "-b:a", "256k"]
        if codec == "aac" and ch == 2:
            return [], ["-map", "0:a:0", "-c:a", "copy"]
        # 5.1 folded down (centre and surrounds at -3 dB), mono to both sides
        return [], ["-map", "0:a:0", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k"]

    def _loop_inputs(self, cached):
        """A still or the black, looped: the pictures from the encoded file
        round and round, the sound made live alongside, never looped.
        Looped together, each pass added the gap between the file's picture
        and sound lengths (2 s of pictures, 2.016 s of AC-3): the sound
        drifted later and later from the start, and the stream's timing
        jumped at every pass, which receivers showed as flashes of green
        (GB3JT, 15 Dec 2026). Each input keeps its own real-time reading."""
        silence = (["-c:a", "ac3", "-b:a", "192k"] if self._house_audio() == "ac3"
                   else ["-c:a", "aac", "-b:a", "96k"])
        return (["-re"] + self._no_burst + ["-stream_loop", "-1", "-i", str(cached)]
                + ["-re"] + self._no_burst + ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                + ["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"] + silence)

    def _still_encode_args(self, path, seconds, sound=True):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        fps = int(self.cfg.srt_fps)
        enc = self._video_enc("4M", fps)
        dur = ["-t", str(seconds)] if seconds else []
        pics = (["-loop", "1", "-framerate", str(fps)] + dur + ["-i", str(path)]
                + (["-f", "lavfi"] + dur + ["-i", "anullsrc=r=48000:cl=stereo"] if sound else [])
                + ["-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                   "-pix_fmt", "yuv420p"] + enc)
        if not sound:
            return pics + ["-an"]               # looped: the sound is made live
        return pics + (["-c:a", "ac3", "-b:a", "192k"] if self._house_audio() == "ac3"
                       else ["-c:a", "aac", "-b:a", "96k"])

    def _encode_still(self, path):
        out = self._still_cache(path)
        with self._stills_lock:
            if out.is_file():
                return
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".part")
            gentle = (["nice", "-n", "19"] if shutil.which("nice") else [])
            r = subprocess.run(gentle + ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
                               + self._still_encode_args(path, 2, sound=False)
                               + ["-f", "mpegts", str(tmp)],
                               capture_output=True)
            if r.returncode == 0 and tmp.is_file():
                for old in out.parent.glob(f"{Path(path).stem}.*.ts"):
                    if old != out:
                        old.unlink(missing_ok=True)
                tmp.rename(out)
                log.info("Still ready for SRT: %s", Path(path).name)
            else:
                tmp.unlink(missing_ok=True)
                log.warning("Still %s: %s", Path(path).name,
                            r.stderr.decode(errors="replace").strip().splitlines()[-1:] or "failed")

    # ----- the filler: black with silence between clips (see srt_relay.py) -----

    def _filler_cache(self):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        return (Path(self.cfg.media_dir) / ".stills"
                / f"_black.{w}x{h}.{int(self.cfg.srt_fps)}.{self._fmt()}.v2.ts")

    def _filler(self):
        """Encoded once (a keyframe every 5 frames, so the relay can cut to
        it within a fifth of a second), then handed to the relay to loop."""
        out = self._filler_cache()
        if not out.is_file():
            w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
            fps = int(self.cfg.srt_fps)
            enc = self._video_enc("1M", 5)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".part")
            gentle = (["nice", "-n", "19"] if shutil.which("nice") else [])
            r = subprocess.run(gentle + ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                                "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}", "-t", "2",
                                "-pix_fmt", "yuv420p"] + enc
                               + ["-an", "-f", "mpegts", str(tmp)],   # sound made live: _loop_inputs
                               capture_output=True)
            if r.returncode != 0 or not tmp.is_file():
                tmp.unlink(missing_ok=True)
                log.warning("SRT filler: %s", r.stderr.decode(errors="replace").strip()
                            .splitlines()[-1:] or "failed")
                return
            tmp.rename(out)
        self._filler_args = (["ffmpeg", "-hide_banner", "-loglevel", "error"]
                             + self._loop_inputs(out) + ["-f", "mpegts", "-mpegts_flags", "+resend_headers",
                                "-muxdelay", "0.3", "-pcr_period", "20", "-flush_packets", "1", "-pat_period", "0.2", "pipe:1"])
        self._tell(op="filler", args=self._filler_args)
        log.info("SRT filler ready: black between clips")

    def _encode_stills(self):
        self._filler()
        try:
            for p in sorted(Path(self.cfg.media_dir).iterdir()):
                if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".mkv", ".m4v", ".ts"):
                    self._audio_info(p)
        except OSError:
            pass
        try:
            pics = [p for p in Path(self.cfg.media_dir).iterdir()
                    if p.is_file() and not p.name.startswith(".")
                    and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")]
        except OSError:
            return
        for p in sorted(pics):
            self._encode_still(p)

    def _run(self, path, still, start):
        """This clip, from start, through the relay."""
        self.gen += 1
        self.ff_pid = None
        self.eof = False
        self._t_start, self._t_from, self._t_paused = time.monotonic(), start, None
        self._send_cue()
        self._tell(op="play", gen=self.gen,
                   args=self._ffmpeg_args(Path(path).resolve(), still, start))

    def _stop_ff(self):
        self.gen += 1                    # its end is not news
        self.ff_pid = None
        self._t_start, self._t_paused = 0.0, None
        self._tell(op="stop")

    def _signal_ff(self, sig):
        if self.ff_pid:
            try:
                os.kill(self.ff_pid, sig)
                return True
            except ProcessLookupError:
                self.ff_pid = None
        return False

    async def load(self, path, still=False, repeat=False, play=False, timeout=None,
                   trim=None):
        self.trim = trim if (trim and not still) else (0.0, 0.0)
        if self.relay is None:
            await self.start()
        if not Path(path).is_file():
            raise PlayerError(f"no such clip: {path}")
        self._stop_ff()
        self.current, self.is_still, self.repeat = Path(path), still, repeat
        name = Path(path).stem
        self.cue.update(clip=name, clock=name.lower().endswith("clock"))
        self.paused = True
        self._pending = (path, still)
        if play:
            await self.play()
        else:
            self._send_cue()

    # ----- the DOG and the clock: cues for the Tx ---------------------------------

    @property
    def proc(self):
        return self.relay

    async def rc(self, *a, **k):
        return None

    async def command(self, *args, timeout=None):
        """The scheduler's station-clock messages, turned into cues."""
        if len(args) >= 3 and args[0] == "script-message" and args[1] == "lynxclock-fadeout":
            self.cue["clock_fade"] = float(args[2])
            self._send_cue()
            self.cue.pop("clock_fade", None)
            self._send_cue()
        return None

    async def get(self, prop, default=None):
        return default

    async def set(self, prop, value):
        return None

    async def screen_size(self):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        return w, h

    async def show_dog(self, raw, w, h):
        self.dog_file = raw
        if not self.cue["dog"]:
            self.cue["dog"] = True
            self._send_cue()

    async def hide_dog(self):
        self.dog_file = None
        if self.cue["dog"]:
            self.cue["dog"] = False
            self._send_cue()

    async def audio_delay(self):
        return None

    async def clock_settings(self):
        return None

    # ----- transport ---------------------------------------------------------------

    async def play(self):
        if self._t_paused is not None and self._signal_ff(signal.SIGCONT):
            self._t_start += time.monotonic() - self._t_paused      # resume where it held
            self._t_paused = None
        elif self.current is not None and self.ff_pid is None:
            self._run(self.current, self.is_still, 0.0)
        self.paused = False

    async def pause(self):
        """Hold: the clip's ffmpeg is stopped where it is (the Tx holds the
        last frame meanwhile)."""
        if self._t_paused is None and self._signal_ff(signal.SIGSTOP):
            self._t_paused = time.monotonic()
        self.paused = True

    async def seek(self, seconds):
        if self.current is not None and not self.is_still:
            was_paused = self.paused
            self._run(self.current, False, float(seconds))
            if was_paused:
                for _ in range(20):          # its pid arrives from the relay
                    if self.ff_pid:
                        break
                    await asyncio.sleep(0.05)
                await self.pause()

    async def get_time(self):
        if not self._t_start:
            return 0.0
        now = self._t_paused or time.monotonic()
        return self._t_from + max(0.0, now - self._t_start)

    async def at_end(self):
        return False if self.is_still else self.eof

    async def is_alive(self):
        return self.relay is not None and self.relay.poll() is None

    async def health(self):
        return {"decoderDrops": 0, "lateFrames": 0, "srtConnected": self.connected}

    async def wait(self):
        while await self.is_alive():
            await asyncio.sleep(1)

    async def kill(self):
        relay, self.relay = self.relay, None
        await asyncio.get_running_loop().run_in_executor(None, _end_relay, relay)

    async def close(self):
        await self.kill()
