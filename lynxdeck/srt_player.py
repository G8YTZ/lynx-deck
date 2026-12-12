"""SRT output: the Deck as a source for Lynx-Tx, over the network.

Chosen with output: srt in the config. Instead of mpv drawing on HDMI, the
Deck plays each clip through GStreamer and sends one continuous transport
stream over SRT to a Lynx-Tx SRT input (switcher.py, s1 to s4):

  per clip:   uridecodebin ! scale and rate to the output size
              ! intervideosink / interaudiosink
  for good:   intervideosrc ! H.264 encoder ! mpegtsmux ! srtsink
              interaudiosrc ! AAC ! mpegtsmux
              appsrc (KLV)  ! mpegtsmux

The encoder and the SRT connection stay up from clip to clip, so the Tx
sees one caller that never hangs up; between clips the frame store holds
the last picture. Pictures are clean: no DOG and no station clock.
(G8YTZ, 12 Dec 2026: both move to the Tx, which keys them over every
source at the programme's own size, 4K included.) Instead the stream
carries, in timed KLV metadata on its own PID, what the Tx needs to do
that on the right frame:

  {"clip": "<name>", "dog": true|false, "clock": true|false}

sent at every change, at the moment the new clip's first frame goes out,
and once a second besides. The key is a private-use SMPTE UL (below); the
value is UTF-8 JSON.

Encoder: v4l2h264enc on a Pi 4 (the hardware encoder, 1080p at most),
x264enc elsewhere. Sound: AAC, stereo, 48 kHz.

Same interface as player.Mpv, so the engine, the scheduler, the HyperDeck
and REST controls all work unchanged.
"""
import asyncio
import json
import logging
import threading
import time
from pathlib import Path

from .player import PlayerError

log = logging.getLogger(__name__)

KLV_KEY = bytes.fromhex("060E2B34020B01010E01030101000000")   # private use: Lynx cues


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
        self._loop = None              # the asyncio loop, for events
        self._glib = None
        self._thread = None
        self.out = None                # the encoder and SRT pipeline
        self.src = None                # this clip's pipeline
        self.meta = None
        self.cue = {"clip": "", "dog": False, "clock": False}
        self._cue_dirty = False
        self.connected = False
        self.started_at = 0.0
        self.Gst = self.GLib = None

    # ----- set-up -----------------------------------------------------------

    def _size(self):
        w, h = (int(x) for x in self.cfg.srt_size.lower().split("x"))
        return w, h

    def _encoder(self):
        Gst = self.Gst
        kbps = int(self.cfg.srt_bitrate_k)
        if Gst.ElementFactory.find("v4l2h264enc"):
            return (f"v4l2h264enc extra-controls=\"controls,video_bitrate={kbps * 1000},"
                    f"video_bitrate_mode=1,h264_i_frame_period={int(self.cfg.srt_fps)},"
                    f"repeat_sequence_header=1\" ! video/x-h264,level=(string)4.1 ")
        return (f"x264enc tune=zerolatency speed-preset=veryfast bitrate={kbps} "
                f"key-int-max={int(self.cfg.srt_fps)} ")

    def _uri(self):
        u = self.cfg.srt_uri
        sep = "&" if "?" in u else "?"
        u += f"{sep}mode=caller&latency={int(self.cfg.srt_latency)}"
        if self.cfg.srt_passphrase:
            u += f"&passphrase={self.cfg.srt_passphrase}&pbkeylen=16"
        return u

    async def start(self):
        if not self.cfg.srt_uri:
            raise PlayerError("output is srt but srt_uri is empty")
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst, GLib
        Gst.init(None)
        self.Gst, self.GLib = Gst, GLib
        self._loop = asyncio.get_running_loop()
        if self._thread is None or not self._thread.is_alive():
            self._glib = GLib.MainLoop()
            self._thread = threading.Thread(target=self._glib.run, daemon=True)
            self._thread.start()
        w, h = self._size()
        fps = int(self.cfg.srt_fps)
        vcaps = f"video/x-raw,format=I420,width={w},height={h},framerate={fps}/1,pixel-aspect-ratio=1/1"
        acaps = "audio/x-raw,format=S16LE,rate=48000,channels=2,layout=interleaved"
        desc = (
            f"intervideosrc channel=deckv timeout=3600000000000 ! {vcaps} ! queue max-size-buffers=4 ! "
            f"{self._encoder()} ! h264parse config-interval=-1 ! queue ! mux. "
            f"interaudiosrc channel=decka ! {acaps} ! audioconvert ! audioresample ! "
            f"avenc_aac bitrate=192000 ! aacparse ! queue ! mux. "
            f"appsrc name=meta is-live=true do-timestamp=true format=time "
            f"caps=meta/x-klv,parsed=true ! queue ! mux. "
            f"mpegtsmux name=mux alignment=7 ! "
            f"srtsink uri=\"{self._uri()}\" wait-for-connection=false sync=false")
        self.out = Gst.parse_launch(desc)
        self.meta = self.out.get_by_name("meta")
        bus = self.out.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_out_msg)
        self.out.set_state(Gst.State.PLAYING)
        # A cue at once, so the muxer's first programme already has the cue
        # track: added later, it changes the programme under the Tx.
        self._push_cue()
        self.started_at = time.monotonic()
        GLib.timeout_add(1000, self._tick)
        log.info("SRT output to %s, %dx%d at %d fps, %d kb/s",
                 self.cfg.srt_uri, w, h, fps, self.cfg.srt_bitrate_k)

    def _on_out_msg(self, bus, msg):
        Gst = self.Gst
        if msg.type == Gst.MessageType.ERROR:
            err, _ = msg.parse_error()
            log.warning("SRT output: %s", err.message)
            self.connected = False
            # srtsink keeps trying by itself; if the pipeline itself died,
            # rebuild it after a pause
            self.GLib.timeout_add(3000, self._rebuild_out)

    def _rebuild_out(self):
        if self.out is not None:
            self.out.set_state(self.Gst.State.NULL)
            self.out = None
        asyncio.run_coroutine_threadsafe(self.start(), self._loop)
        return False

    def _tick(self):
        """Once a second: the cue again, so a Tx that joins late knows."""
        self._push_cue()
        try:
            sink = self.out.get_by_name("srtsink0") if self.out else None
            stats = sink.get_property("stats") if sink else None
            self.connected = bool(stats and stats.get_value("bytes-sent-total"))
        except Exception:
            pass
        return self.out is not None

    def _push_cue(self):
        if self.meta is None:
            return
        buf = self.Gst.Buffer.new_wrapped(klv(self.cue))
        self.meta.emit("push-buffer", buf)

    # ----- clips ---------------------------------------------------------------

    def _build_src(self, path, still):
        Gst = self.Gst
        w, h = self._size()
        fps = int(self.cfg.srt_fps)
        vcaps = f"video/x-raw,format=I420,width={w},height={h},framerate={fps}/1,pixel-aspect-ratio=1/1"
        uri = Path(path).resolve().as_uri()
        if still:
            desc = (f"uridecodebin uri=\"{uri}\" ! videoconvert ! imagefreeze is-live=true ! "
                    f"videoscale add-borders=true ! videoconvert ! videorate ! {vcaps} ! "
                    f"intervideosink channel=deckv "
                    f"audiotestsrc wave=silence is-live=true ! audio/x-raw,rate=48000,channels=2 ! "
                    f"audioconvert ! interaudiosink channel=decka")
        else:
            desc = (f"uridecodebin name=d uri=\"{uri}\" "
                    f"d. ! queue ! videoconvert ! videoscale add-borders=true ! videorate ! "
                    f"videoconvert ! {vcaps} ! intervideosink channel=deckv "
                    f"d. ! queue ! audioconvert ! audioresample ! "
                    f"audio/x-raw,format=S16LE,rate=48000,channels=2 ! interaudiosink channel=decka")
        p = Gst.parse_launch(desc)
        bus = p.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_src_msg)
        return p

    def _on_src_msg(self, bus, msg):
        Gst = self.Gst
        if msg.src is not self.src and not (self.src and msg.src.has_ancestor(self.src)):
            return
        if msg.type == Gst.MessageType.EOS:
            if self.repeat and not self.is_still:
                self.src.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH, 0)
            else:
                self.eof = True
                if self.on_event:
                    self._loop.call_soon_threadsafe(self.on_event, {"event": "end-file"})
        elif msg.type == Gst.MessageType.ERROR:
            err, _ = msg.parse_error()
            log.warning("Clip %s: %s", self.current, err.message)
            self.eof = True

    async def load(self, path, still=False, repeat=False, play=False, timeout=None):
        if self.out is None:
            await self.start()
        Gst = self.Gst
        timeout = timeout if timeout is not None else self.cfg.load_timeout
        old = self.src
        try:
            new = self._build_src(path, still)
        except Exception as exc:
            raise PlayerError(f"cannot play {path}: {exc}")
        new.set_state(Gst.State.PAUSED)
        ok = await asyncio.get_running_loop().run_in_executor(
            None, lambda: new.get_state(int(timeout * Gst.SECOND))[0])
        if ok == Gst.StateChangeReturn.FAILURE:
            new.set_state(Gst.State.NULL)
            raise PlayerError(f"clip did not load within {timeout} s: {path}")
        if old is not None:
            old.set_state(Gst.State.NULL)
        self.src = new
        self.current, self.is_still, self.repeat, self.eof = Path(path), still, repeat, False
        self.paused = True
        name = Path(path).stem
        self.cue.update(clip=name, clock=name.lower().endswith("clock"))
        if play:
            await self.play()
        else:
            self._push_cue()

    @property
    def proc(self):
        """The engine's "is the player there" test (mpv's process)."""
        return self.out

    async def rc(self, *a, **k):
        return None                      # VLC-era speed control: not on this path

    async def command(self, *args, timeout=None):
        """mpv commands the scheduler sends the station clock, turned into cues
        for the Tx, which draws the clock now."""
        if len(args) >= 2 and args[0] == "script-message":
            if args[1] == "lynxclock-fadeout" and len(args) > 2:
                self.cue["clock_fade"] = float(args[2])
                self._push_cue()
                self.cue.pop("clock_fade", None)
        return None

    async def get(self, prop, default=None):
        return default

    async def set(self, prop, value):
        return None

    # ----- the DOG and the clock: cues for the Tx --------------------------------

    async def screen_size(self):
        return self._size()

    async def show_dog(self, raw, w, h):
        self.dog_file = raw
        if not self.cue["dog"]:
            self.cue["dog"] = True
            self._push_cue()

    async def hide_dog(self):
        self.dog_file = None
        if self.cue["dog"]:
            self.cue["dog"] = False
            self._push_cue()

    async def audio_delay(self):
        return None                      # no HDMI path to wait for

    async def clock_settings(self):
        return None                      # the clock is drawn by the Tx

    # ----- transport ---------------------------------------------------------------

    async def play(self):
        if self.src is not None:
            self.src.set_state(self.Gst.State.PLAYING)
        self.paused = False
        self._push_cue()

    async def pause(self):
        if self.src is not None:
            self.src.set_state(self.Gst.State.PAUSED)
        self.paused = True

    async def seek(self, seconds):
        if self.src is not None:
            self.src.seek_simple(self.Gst.Format.TIME,
                                 self.Gst.SeekFlags.FLUSH | self.Gst.SeekFlags.KEY_UNIT,
                                 int(float(seconds) * self.Gst.SECOND))

    async def get_time(self):
        if self.src is None:
            return 0.0
        ok, pos = self.src.query_position(self.Gst.Format.TIME)
        return pos / self.Gst.SECOND if ok and pos >= 0 else 0.0

    async def at_end(self):
        return False if self.is_still else self.eof

    async def is_alive(self):
        return self.out is not None and self._thread is not None and self._thread.is_alive()

    async def health(self):
        return {"decoderDrops": 0, "lateFrames": 0, "srtConnected": self.connected}

    async def wait(self):
        while await self.is_alive():
            await asyncio.sleep(1)

    async def kill(self):
        for p in (self.src, self.out):
            if p is not None:
                p.set_state(self.Gst.State.NULL)
        self.src = self.out = self.meta = None

    async def close(self):
        await self.kill()
        if self._glib is not None:
            self._glib.quit()
