"""The SRT relay, in a process of its own (see srt_player.py).

Every packet of the stream passes through Python here: each clip's PAT and
PMT get a new version and the cue track, and the cues go in once a second.
Run inside the Deck's own process, an upload at full speed (Python too, in
the same process) starved this loop and the stream to the Tx stalled: SRT
only, never HDMI, which has no such loop (GB3JT, 13 Dec 2026). Here it has
an interpreter to itself.

    python3 -m lynxdeck.srt_relay <srt uri>

Commands come in on stdin, one JSON object a line:
    {"op": "play", "gen": n, "args": [ffmpeg ...]}   start a clip (stops the last)
    {"op": "stop"}                                    stop the clip
    {"op": "cue", "cue": {...}}                       the cue now, and once a second
    {"op": "filler", "args": [ffmpeg ...]}            black with silence, looped
Events go out on stdout, likewise:
    {"ev": "started", "gen": n, "pid": p}
    {"ev": "end", "gen": n, "rc": rc, "err": "last line of ffmpeg's errors"}
    {"ev": "link", "up": true|false}
    {"ev": "onair", "what": "clip"|"black"|"nothing"}
stdin closing (the Deck gone) ends the relay, its clip and the connection.

THE FILLER (G8YTZ, 14 Dec 2026): once the Deck stopped, the Tx got only
cues, so its input went quiet and turned orange. Now black with silence runs
when no clip has been sending for half a second (a stop, the end of a
playlist) and goes as the next clip's first packet arrives. Not beside
the clips: a second ffmpeg running all the time made the clips judder
(GB3JT, 14 Dec 2026). Each cut is made at a PAT, which ffmpeg writes
before every keyframe. The stream never goes quiet for long.

THE PACER (G8YTZ, 14 Dec 2026: "make the video 100% smooth"): ffmpeg's -re
sent the stream in lumps, 200 to 550 ms off its own clock and drifting
(measured here), and every receiver had to smooth that out, some better
than others. Now ffmpeg runs free, the relay holds about a second of
stream (HOLD_S), and each packet leaves when its PCR says, against one
steady clock, as a broadcaster's TS regulator does. A clip that ends of
itself runs straight into the next with no gap: the next ffmpeg starts
while the second in hand is still going out. A cut or a stop drops what
is held, so it happens at once. Cues go through the same queue, so they
stay with their pictures.
"""
import collections
import shutil
import socket
import json
import signal
import subprocess
import sys
import threading
import time

from .srt_player import TS, WRAP, Rewriter

HOLD_S = 1.0            # stream held ahead of the clock
LEAD_S = 0.2            # a new stream starts this far ahead of the clock


class Relay:
    def __init__(self, uri):
        self.uri = uri
        self.rw = Rewriter()
        self.cue = {"clip": "", "dog": False, "clock": False}
        self.lock = threading.Lock()          # the connection
        self.out_lock = threading.Lock()      # stdout
        self.slt = None
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self.udp_port = None
        self.ff = None
        self.fill = None                      # the filler's ffmpeg
        self.fill_args = None
        self.on_air = None                    # whose packets go out
        self.cut_at_pat = False               # going to it: wait for its PAT
        self.sw = threading.Lock()            # who is on air
        self.gen = 0
        self.up = None
        self.alive = True
        # the pacer
        self.q = collections.deque()          # (pcr or None, packets)
        self.qc = threading.Condition()
        self.q_pcr = None                     # last PCR queued
        self.anchor = None                    # (pcr, monotonic): the clock
        self.rw.clock = self.now_pcr
        self.rw.lead_90k = int(LEAD_S * 90000)
        self.held = [None, None]              # least and most held over 30 s

    # ----- to the Deck ---------------------------------------------------------
    def event(self, **ev):
        with self.out_lock:
            try:
                sys.stdout.write(json.dumps(ev) + "\n")
                sys.stdout.flush()
            except (BrokenPipeError, OSError):
                self.alive = False

    # ----- the connection, for good ----------------------------------------------
    # srt-live-transmit reads a pipe in buffer-fulls, and sent a thin
    # stream (a still, the black, a quiet clip) in lumps of up to 1.6 s
    # (measured, 14 Dec 2026). Fed UDP datagrams, it sends each as it
    # comes, so the pacing reaches the Tx intact.
    def _start_slt(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        self.udp_port = probe.getsockname()[1]
        probe.close()
        cmd = ["srt-live-transmit", "-a:yes", "-chunk:1316",
               f"udp://127.0.0.1:{self.udp_port}", self.uri]
        if shutil.which("stdbuf"):
            cmd = ["stdbuf", "-oL", "-eL"] + cmd
        self.slt = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._watch_slt, args=(self.slt,), daemon=True).start()
        time.sleep(0.1)                       # its UDP input open before we send

    def _watch_slt(self, slt):
        """The link, from what srt-live-transmit says."""
        for line in slt.stdout:
            low = line.lower()
            if "disconnected" in low or "connection lost" in low:
                self._link(False)
            elif "connected" in low:
                self._link(True)
        self._link(False)

    def _link(self, up):
        if up != self.up:
            self.up = up
            self.event(ev="link", up=up)

    def send(self, data):
        with self.lock:
            if self.slt is None or self.slt.poll() is not None:
                self._start_slt()
            for i in range(0, len(data), 1316):
                try:
                    self.udp.sendto(data[i:i + 1316], ("127.0.0.1", self.udp_port))
                except OSError:
                    pass

    def send_cue(self):
        with self.sw:
            data = self.rw.cue_packets(self.cue)
        self.enqueue([(None, data)])

    def heartbeat(self):
        n = 0
        while self.alive:
            time.sleep(1)
            self.send_cue()
            n += 1
            if n % 30 == 0 and self.held[0] is not None:
                lo, hi = self.held
                self.held = [None, None]
                self.event(ev="held", least_ms=round(lo * 1000), most_ms=round(hi * 1000))

    # ----- the pacer ------------------------------------------------------------
    def now_pcr(self):
        """The PCR going out now, by the pacer's clock (None before any)."""
        if self.anchor is None:
            return None
        pcr0, t0 = self.anchor
        return (pcr0 + int((time.monotonic() - t0) * 90000)) % WRAP

    def ahead(self):
        """Seconds of stream queued beyond the clock."""
        now = self.now_pcr()
        if now is None or self.q_pcr is None:
            return 0.0
        d = (self.q_pcr - now) % WRAP
        return d / 90000 if d < WRAP // 2 else -((WRAP - d) / 90000)

    def enqueue(self, segs):
        with self.qc:
            for pcr, data in segs:
                self.q.append((pcr, data))
                if pcr is not None:
                    self.q_pcr = pcr
            self.qc.notify_all()

    def flush(self):
        """A cut: what is held goes, and the next source starts soon."""
        with self.qc:
            self.q.clear()
            self.q_pcr = None
            self.qc.notify_all()
        now = self.now_pcr()
        if now is not None:
            self.rw.out_pcr = now

    def wait_room(self, ff):
        """Hold the source back while a second is already queued."""
        with self.qc:
            while self.alive and ff is self.on_air and self.ahead() > HOLD_S:
                self.qc.wait(0.05)

    def pacer(self):
        while self.alive:
            with self.qc:
                while self.alive and not self.q:
                    self.qc.wait(0.5)
                if not self.alive:
                    return
                pcr, data = self.q[0]
                if pcr is not None:
                    now = time.monotonic()
                    if self.anchor is None:
                        self.anchor = (pcr, now + LEAD_S)
                    p0, t0 = self.anchor
                    d = (pcr - p0) % WRAP
                    due = t0 + (d / 90000 if d < WRAP // 2 else -((WRAP - d) / 90000))
                    if due - now > HOLD_S + 2 or now - due > 1.0:
                        # a jump (a pause, a restart): the clock starts again here
                        self.anchor, due = (pcr, now), now
                    if due > now:
                        self.qc.wait(min(due - now, 0.05))
                        continue
                    a = self.ahead()
                    lo, hi = self.held
                    self.held = [a if lo is None else min(lo, a), a if hi is None else max(hi, a)]
                self.q.popleft()
                self.qc.notify_all()
            self.send(data)

    # ----- a clip ------------------------------------------------------------------
    IDLE_S = 0.5            # nothing on air this long: the filler starts
    START_S = 3.0           # at the Deck's start, give a resumed clip time

    def to_filler(self):
        """The clip on air has gone. If another follows at once (a change,
        a loop), nothing more happens; if none has started IDLE_S later,
        the filler goes on air until one does."""
        with self.sw:
            self.on_air = None
        self.event(ev="onair", what="nothing")
        t = threading.Timer(self.IDLE_S, self.start_filler)
        t.daemon = True
        t.start()

    def start_filler(self):
        with self.sw:
            if (not self.fill_args or not self.alive or self.on_air is not None
                    or (self.fill is not None and self.fill.poll() is None)):
                return
            fill = subprocess.Popen(self.fill_args, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            self.fill, self.on_air, self.cut_at_pat = fill, fill, True
            self.rw.new_clip()
        self.event(ev="onair", what="black")
        threading.Thread(target=self.pump, args=(fill, None), daemon=True).start()

    def end_filler(self):
        fill, self.fill = self.fill, None
        if fill is not None and fill.poll() is None:
            fill.kill()

    def stop(self):
        ff, self.ff = self.ff, None
        if ff is not None and ff.poll() is None:
            self.flush()                      # a cut: now, not after what is held
        if ff is not None and self.on_air is ff:
            self.to_filler()
        if ff and ff.poll() is None:
            try:
                ff.send_signal(signal.SIGCONT)
                ff.terminate()
                ff.wait(timeout=2)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                ff.kill()

    def play(self, gen, args):
        self.stop()
        ff = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.ff, self.gen = ff, gen
        self.event(ev="started", gen=gen, pid=ff.pid)
        self.send_cue()
        threading.Thread(target=self.pump, args=(ff, gen), daemon=True).start()

    def pump(self, ff, gen):
        """One ffmpeg's packets: sent while it is on air. A clip goes on air
        with its first packet (its PAT); the filler at its next PAT."""
        buf = b""
        while True:
            self.wait_room(ff)
            chunk = ff.stdout.read1(TS * 64)
            if not chunk:
                break
            buf += chunk
            n = len(buf) // TS * TS
            with self.sw:
                if ff is self.ff and self.on_air is not ff:
                    was_black = self.on_air is not None and self.on_air is self.fill
                    self.on_air, self.cut_at_pat = ff, True
                    if was_black:
                        self.flush()          # the clip now, not after the black held
                    self.rw.new_clip()
                    self.end_filler()
                    self.event(ev="onair", what="clip")
                if ff is self.on_air:
                    i = 0
                    if self.cut_at_pat:
                        while i < n and not (buf[i + 1] & 0x1F == 0 and buf[i + 2] == 0):
                            i += TS
                        if i < n:
                            self.cut_at_pat = False
                    # into the pacer, in runs that each start at a PCR
                    segs, run, run_pcr = [], [], None
                    for j in range(i, n, TS):
                        pkt = self.rw.packet(buf[j:j + TS])
                        if self.rw.pkt_pcr is not None and run:
                            segs.append((run_pcr, b"".join(run)))
                            run = []
                        if self.rw.pkt_pcr is not None:
                            run_pcr = self.rw.pkt_pcr
                        elif not run:
                            run_pcr = None
                        run.append(pkt)
                    if run:
                        segs.append((run_pcr, b"".join(run)))
                    self.enqueue(segs)
            buf = buf[n:]
        ff.wait()
        err = ff.stderr.read().decode(errors="replace").strip()
        if gen is None:                       # the filler: again if it died on air
            if ff is self.fill and self.on_air is ff and self.alive:
                with self.sw:
                    self.on_air, self.fill = None, None
                time.sleep(1)
                self.start_filler()
            return
        if ff is self.ff:
            self.to_filler()
        self.event(ev="end", gen=gen, rc=ff.returncode,
                   err=err.splitlines()[-1] if err else "")

    # ----- commands ---------------------------------------------------------------
    def run(self):
        threading.Thread(target=self.heartbeat, daemon=True).start()
        threading.Thread(target=self.pacer, daemon=True).start()
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            op = cmd.get("op")
            if op == "play":
                self.play(cmd["gen"], cmd["args"])
            elif op == "stop":
                self.stop()
            elif op == "filler":
                if cmd["args"] != self.fill_args:
                    self.fill_args = cmd["args"]
                    # At the Deck's start a clip usually resumes (a seek
                    # into a long file takes a moment): black first made
                    # the far end time the clip by the black's
                    # (judder on Lynx Rx, GB3JT, 14 Dec 2026).
                    t = threading.Timer(self.START_S, self.start_filler)
                    t.daemon = True
                    t.start()
            elif op == "cue":
                self.cue = cmd["cue"]
                self.send_cue()
        self.alive = False
        with self.qc:
            self.qc.notify_all()
        self.stop()
        if self.fill and self.fill.poll() is None:
            self.fill.kill()
        if self.slt and self.slt.poll() is None:
            self.slt.terminate()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Relay(sys.argv[1]).run()
