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
"""
import json
import signal
import subprocess
import sys
import threading
import time

from .srt_player import TS, WRAP, Rewriter


class Relay:
    def __init__(self, uri):
        self.uri = uri
        self.rw = Rewriter()
        self.cue = {"clip": "", "dog": False, "clock": False}
        self.lock = threading.Lock()          # the connection
        self.out_lock = threading.Lock()      # stdout
        self.slt = None
        self.ff = None
        self.fill = None                      # the filler's ffmpeg
        self.fill_args = None
        self.on_air = None                    # whose packets go out
        self.cut_at_pat = False               # going to it: wait for its PAT
        self.sw = threading.Lock()            # who is on air
        self.late = [0, 0.0]                  # runs sent over a frame late, worst
        self.jumps = 0                        # timestamp jumps the gate stepped over
        self.gen = 0
        self.up = None
        self.alive = True

    # ----- to the Deck ---------------------------------------------------------
    def event(self, **ev):
        with self.out_lock:
            try:
                sys.stdout.write(json.dumps(ev) + "\n")
                sys.stdout.flush()
            except (BrokenPipeError, OSError):
                self.alive = False

    # ----- the connection, for good ----------------------------------------------
    def _start_slt(self):
        self.slt = subprocess.Popen(
            ["srt-live-transmit", "-q", "-a:yes", "-chunk:1316", "file://con", self.uri],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def send(self, data, src=None):
        """src: the ffmpeg it came from; dropped if no longer on air (a cut
        landed while its pump was between checking and sending)."""
        with self.lock:
            if src is not None and src is not self.on_air:
                return
            try:
                if self.slt is None or self.slt.poll() is not None:
                    self._start_slt()
                self.slt.stdin.write(self.rw.number(data))
                self.slt.stdin.flush()
                up = True
            except (BrokenPipeError, OSError):
                self.slt, up = None, False
        if up != self.up:
            self.up = up
            self.event(ev="link", up=up)

    def send_cue(self):
        self.send(self.rw.cue_packets(self.cue))

    def heartbeat(self):
        n = 0
        while self.alive:
            time.sleep(1)
            self.send_cue()
            n += 1
            if n % 30 == 0 and (self.late[0] or self.jumps):
                count, worst = self.late
                self.late, jumps, self.jumps = [0, 0.0], self.jumps, 0
                self.event(ev="late", count=count, worst_ms=round(worst * 1000), jumps=jumps)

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

    # ----- black at a cut, from memory -----------------------------------------
    # At a cut the old clip's last pictures are already at the receiver and
    # the next clip's ffmpeg takes a moment to start: the receiver's decoder
    # ran dry and stopped, then showed a few more frames when the next data
    # pushed them out (GB3JT, 14 Dec 2026). Now black in the clips' own
    # format (the filler, remuxed once into memory) follows the old clip's
    # end-of-stream at once, with no ffmpeg to start: the old clip ends,
    # black, then the next clip from its first keyframe. Nothing re-encoded.
    BLACK = object()                          # on_air while the black plays

    def load_black(self, args):
        """The filler's file, remuxed as the clips are, into memory."""
        try:
            src = args[args.index("-i") + 1]
            # The filler's file is pictures only (the sound is made live:
            # srt_player._loop_inputs), so its silence is made here too, in
            # the same format as the filler's own.
            k = args.index("-c:a")
            sound = args[k:k + 4]                 # -c:a <codec> -b:a <rate>
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", src,
                                "-f", "lavfi", "-t", "2", "-i", "anullsrc=r=48000:cl=stereo",
                                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"] + sound
                               + ["-shortest", "-f", "mpegts", "-mpegts_flags", "+resend_headers",
                                "-muxdelay", "0.3", "-pcr_period", "20", "-pat_period", "0.2",
                                "pipe:1"], capture_output=True, timeout=30)
            data = r.stdout[: len(r.stdout) // TS * TS]
            self.black_ts = data if data else None
        except (ValueError, IndexError, OSError, subprocess.TimeoutExpired):
            self.black_ts = None

    def cut_to_black(self):
        with self.sw:
            if not getattr(self, "black_ts", None):
                return False
            self.on_air, self.cut_at_pat = self.BLACK, False
        self.event(ev="onair", what="black")
        threading.Thread(target=self._black, daemon=True).start()
        return True

    def _black(self):
        """Loop the black, rewriting each few packets just before they go:
        rewritten a whole pass ahead, its timestamps ran 2 s past what had
        been sent, and the next clip was placed after them, 2 s ahead
        (receivers raced to catch up; GB3JT, 14 Dec 2026)."""
        data, step = self.black_ts, TS * 8
        while self.alive and self.on_air is self.BLACK:
            gate = None                       # each pass: its own clock from its start
            with self.sw:
                if self.on_air is not self.BLACK:
                    return
                self.rw.new_clip()            # placed after what went before
            for j0 in range(0, len(data), step):
                with self.sw:
                    if self.on_air is not self.BLACK:
                        return
                    runs, run, mark = [], [], None
                    for j in range(j0, min(j0 + step, len(data)), TS):
                        pkt = self.rw.packet(data[j:j + TS])
                        if self.rw.mark is not None and run:
                            runs.append((mark, b"".join(run)))
                            run = []
                        if self.rw.mark is not None:
                            mark = self.rw.mark
                        elif not run:
                            mark = None
                        run.append(pkt)
                    if run:
                        runs.append((mark, b"".join(run)))
                for mark, chunk in runs:
                    if mark is not None:
                        self.wait_due(mark)
                    if self.on_air is not self.BLACK:
                        return
                    self.send(chunk, self.BLACK)
                    if mark is not None:
                        self.rw.last_sent = mark

    def end_filler(self):
        fill, self.fill = self.fill, None
        if fill is not None and fill.poll() is None:
            fill.kill()

    def wait_due(self, mark):
        """Hold a run until its time on the station clock: every source is
        sent by one clock, so a source placed a little ahead (clear of the
        last) is sent that much later and nothing builds up from cut to cut
        (it crept 0.1 s a cut, GB3JT, 14 Dec 2026)."""
        due = self.rw.due(mark)
        if due is None:
            return
        now = time.monotonic()
        if due - now > 0.6:
            # never hold the stream: a longer wait is a jump in the clip's
            # own timestamps (or a resume); the clock takes it as now
            self.jumps += 1
            self.rw.rebase(mark)
        elif due > now:
            time.sleep(due - now)
        elif now - due > 1.0:
            self.rw.rebase(mark)              # a pause, or a source that fell well behind
        elif now - due > 0.04:                # over a frame late
            self.late[0] += 1
            self.late[1] = max(self.late[1], now - due)

    def end_clip(self):
        """The clip on air ends (a cut, a stop, its own end): its decoder
        told to show what it holds, after its last packet."""
        with self.sw:
            eos = self.rw.end_of_stream()
        if eos:
            self.send(eos)

    def stop(self):
        ff, self.ff = self.ff, None
        if ff is not None and self.on_air is ff:
            cut = ff.poll() is None           # still sending: a cut, not its end
            self.to_filler()
            self.end_clip()
            if cut:
                self.cut_to_black()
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
        gate = None                           # (mark, monotonic): this source's clock
        while True:
            chunk = ff.stdout.read1(TS * 64)
            if not chunk:
                break
            buf += chunk
            n = len(buf) // TS * TS
            with self.sw:
                if ff is self.ff and self.on_air is not ff:
                    self.on_air, self.cut_at_pat = ff, True
                    self.rw.new_clip()
                    self.end_filler()
                    self.event(ev="onair", what="clip")
                runs = []
                if ff is self.on_air:
                    i = 0
                    if self.cut_at_pat:
                        while i < n and not (buf[i + 1] & 0x1F == 0 and buf[i + 2] == 0):
                            i += TS
                        if i < n:
                            self.cut_at_pat = False
                    run, mark = [], None
                    for j in range(i, n, TS):
                        pkt = self.rw.packet(buf[j:j + TS])
                        if self.rw.mark is not None and run:
                            runs.append((mark, b"".join(run)))
                            run = []
                        if self.rw.mark is not None:
                            mark = self.rw.mark
                        elif not run:
                            mark = None
                        run.append(pkt)
                    if run:
                        runs.append((mark, b"".join(run)))
            # Never early: each run waits for its time on this source's own
            # clock, set by its first packet. ffmpeg -re sends a new
            # source's first moments about 0.3 s ahead of real time; that
            # lead built up clip after clip, receivers fell behind and raced
            # to catch up (GB3JT, 14 Dec 2026). After the start ffmpeg runs
            # true and this does not wait. Sent outside the switch lock, so
            # a cut is never held up by it.
            for mark, data in runs:
                if mark is not None:
                    self.wait_due(mark)
                if ff is not self.on_air:
                    break                                  # cut away while waiting
                self.send(data, ff)
                if mark is not None:
                    self.rw.last_sent = mark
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
        if ff is self.ff and self.on_air is ff:
            self.to_filler()
            self.end_clip()
        self.event(ev="end", gen=gen, rc=ff.returncode,
                   err=err.splitlines()[-1] if err else "")

    # ----- commands ---------------------------------------------------------------
    def run(self):
        threading.Thread(target=self.heartbeat, daemon=True).start()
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
                    threading.Thread(target=self.load_black, args=(cmd["args"],),
                                     daemon=True).start()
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
        self.stop()
        if self.fill and self.fill.poll() is None:
            self.fill.kill()
        if self.slt and self.slt.poll() is None:
            self.slt.terminate()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Relay(sys.argv[1]).run()
