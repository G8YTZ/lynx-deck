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
Events go out on stdout, likewise:
    {"ev": "started", "gen": n, "pid": p}
    {"ev": "end", "gen": n, "rc": rc, "err": "last line of ffmpeg's errors"}
    {"ev": "link", "up": true|false}
stdin closing (the Deck gone) ends the relay, its clip and the connection.
"""
import json
import signal
import subprocess
import sys
import threading
import time

from .srt_player import TS, Rewriter


class Relay:
    def __init__(self, uri):
        self.uri = uri
        self.rw = Rewriter()
        self.cue = {"clip": "", "dog": False, "clock": False}
        self.lock = threading.Lock()          # the connection
        self.out_lock = threading.Lock()      # stdout
        self.slt = None
        self.ff = None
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

    def send(self, data):
        with self.lock:
            try:
                if self.slt is None or self.slt.poll() is not None:
                    self._start_slt()
                self.slt.stdin.write(data)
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
        while self.alive:
            time.sleep(1)
            self.send_cue()

    # ----- a clip ------------------------------------------------------------------
    def stop(self):
        ff, self.ff = self.ff, None
        if ff and ff.poll() is None:
            try:
                ff.send_signal(signal.SIGCONT)
                ff.terminate()
                ff.wait(timeout=2)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                ff.kill()

    def play(self, gen, args):
        self.stop()
        self.rw.new_clip()
        ff = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.ff, self.gen = ff, gen
        self.event(ev="started", gen=gen, pid=ff.pid)
        self.send_cue()
        threading.Thread(target=self.pump, args=(ff, gen), daemon=True).start()

    def pump(self, ff, gen):
        buf = b""
        while True:
            chunk = ff.stdout.read1(TS * 64)
            if not chunk:
                break
            buf += chunk
            n = len(buf) // TS * TS
            if ff is self.ff:
                self.send(b"".join(self.rw.packet(buf[i:i + TS]) for i in range(0, n, TS)))
            buf = buf[n:]
        ff.wait()
        err = ff.stderr.read().decode(errors="replace").strip()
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
            elif op == "cue":
                self.cue = cmd["cue"]
                self.send_cue()
        self.alive = False
        self.stop()
        if self.slt and self.slt.poll() is None:
            self.slt.terminate()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Relay(sys.argv[1]).run()
