"""Player: mpv driven over its JSON IPC socket.

One mpv process runs for the life of the service and clips are swapped with
loadfile, so the DRM planes are never torn down: no HDMI renegotiation
between clips, no console flash in the gap, and transitions are instant.

Decoding is hardware, zero copy:

    --vo=gpu --gpu-context=drm --hwdec=drm
    --drm-draw-plane=primary --drm-drmprime-video-plane=overlay

mpv reports the output as drm_prime[rpi4_10] - the decoder's own frames going
straight to an overlay plane. Roughly 20% CPU on a Pi 4 at 1080p HEVC; the
copy variants cost nearly 200%.

A note on frame counters: on this path mpv's frame-drop-count rises steadily
even on a still image, because the video never passes through mpv's renderer
and it cannot verify presentations. The meaningful counters are
decoder-frame-drop-count and vo-delayed-frame-count, both of which stay at
zero when all is well. Health reporting uses those.
"""
import asyncio
import re
import json
import logging
import time

from . import sink
from . import splash
from pathlib import Path

log = logging.getLogger(__name__)

CLOCK_SCRIPT = Path(__file__).with_name("clock.lua")


class PlayerError(Exception):
    pass


class PlayerTimeout(PlayerError):
    """mpv accepted the command but never answered - it is wedged."""


class Mpv:
    def __init__(self, cfg, on_event=None):
        self.cfg = cfg
        self.on_event = on_event
        self.proc = None
        self.current = None
        self.is_still = False
        self.paused = True
        self._writer = None
        self._read_task = None
        self._pending = {}
        self._rid = 0
        self.file_loaded = asyncio.Event()
        self.eof = False
        self.dog_file = None        # the raw DOG on screen now, or None
        self.sink = {"valid": False, "name": "", "max_ch": 0}   # the HDMI sink, at start
        self.hdmi51 = False         # sending 5.1 (set, and the sink takes it)
        self.mode_fallback = False  # drm_mode not offered by the screen: another in use

    # ----- process lifecycle ----------------------------------------------

    def _drm_mode(self):
        """drm_mode, if the screen on the cable offers it. If not (the ROCK's
        own default EDID, 'RK-UHD', has no 1080p25), the same size at 50,
        else the screen's own choice, rather than a player that cannot load
        a picture: that crash-looped the Deck (G8YTZ, 18 Dec 2026). Changed
        back by the engine once the wanted mode is offered."""
        want = self.cfg.drm_mode
        self.mode_fallback = False
        m = re.fullmatch(r"(\d+)x(\d+)@([\d.]+)", want or "")
        if not m:
            return want
        w, h, r = int(m.group(1)), int(m.group(2)), round(float(m.group(3)))
        modes = sink.cable_modes()
        if not modes or (w, h, r) in modes:
            return want
        self.mode_fallback = True
        alt = f"{w}x{h}@50" if (w, h, 50) in modes else ""
        log.warning("HDMI mode: %s is not offered by the screen on the cable: %s for now",
                    want, alt or "the screen's own choice")
        return alt

    def build_args(self):
        # 5.1 only if the sink on the cable takes it (an ATEM, or a Lynx-Tx
        # in stereo mode, does not: asked for six channels, the Pi hung).
        self.sink = sink.hdmi_sink()
        self.hdmi51 = self.cfg.hdmi_channels == "5.1" and sink.takes_51(self.sink)
        if self.cfg.hdmi_channels == "5.1" and not self.hdmi51:
            log.warning("HDMI sound: 5.1 set, but %s takes stereo only: sending stereo",
                        self.sink["name"] or "the sink")
        return [
            "mpv", "--idle=yes", "--keep-open=always",
            f"--input-ipc-server={self.cfg.mpv_socket}",
            "--vo=gpu", "--gpu-context=drm",
            f"--hwdec={self.cfg.hwdec}",
            f"--drm-draw-plane={self.cfg.drm_draw_plane}",
            f"--drm-drmprime-video-plane={self.cfg.drm_video_plane}",
            f"--drm-connector={self.cfg.drm_connector}",
            # The HDMI mode itself: without it mpv takes the screen's
            # preferred mode, and a Lynx-Tx's EDID prefers 1080p60, which its
            # 25 frame input rejects as unstable (17 Dec 2026); the kernel's
            # video= setting only sets the console.
            *([f"--drm-mode={mode}"] if (mode := self._drm_mode()) else []),
            # mpv's simplest drawing: the video is on a plane of its own, so
            # its renderer has only the DOG and clock to draw. With its full
            # renderer a Pi 4 dropped one picture in three (82 in 10 s, at
            # 1080p25 and at 1080p50 alike; 0 with this), seen as jerky
            # scrolling (G8YTZ, 29 Dec 2026).
            "--gpu-dumb-mode=yes",
            "--fullscreen", "--no-osc", "--osd-level=0",
            "--no-input-default-bindings", "--input-vo-keyboard=no",
            "--input-terminal=no", "--really-quiet",
            "--image-display-duration=inf",     # stills hold until told otherwise
            f"--audio-device={self.cfg.audio_device}",
            # "clip": each clip's own channels (5.1 as six), as far as the
            # screen's EDID allows; otherwise mpv's safe stereo.
            *(["--audio-channels=auto"] if self.cfg.hdmi_channels == "clip" else []),
            # "5.1": one constant HDMI sound format, never stopped (see config).
            # 16-bit: 24-bit 5.1 into a Lynx-Tx came back with a channel
            # missing after the receiver reset its audio; 16-bit held, and
            # the AC-3 it becomes carries no more (17 Dec 2026).
            *(["--audio-channels=fl-fr-lfe-fc-bl-br", "--audio-samplerate=48000", "--audio-format=s16",
               "--audio-stream-silence=yes", "--gapless-audio=yes"]
              if self.hdmi51 else []),
            f"--volume={self.cfg.volume}",
            f"--audio-delay={self.cfg.audio_delay}",   # the Pi's picture runs behind
            "--audio-fallback-to-null=yes",     # silence must never stop the picture
            "--pause=yes",
            f"--script={CLOCK_SCRIPT}",          # hands over any ...clock still
        ]

    async def start(self):
        sock = Path(self.cfg.mpv_socket)
        sock.parent.mkdir(parents=True, exist_ok=True)
        if sock.exists():
            sock.unlink()
        await self._sweep_strays()
        await asyncio.to_thread(splash.show)   # the boot screen, not kernel text
        await self._wait_for_sink()
        log.info("Starting mpv (%s, hwdec=%s)", self.cfg.drm_connector, self.cfg.hwdec)
        self.proc = await asyncio.create_subprocess_exec(
            *self.build_args(), stdin=asyncio.subprocess.DEVNULL)
        reader = None
        deadline = time.monotonic() + self.cfg.load_timeout
        while time.monotonic() < deadline:
            if self.proc.returncode is not None:
                raise PlayerError(f"mpv exited at start-up (code {self.proc.returncode})")
            if sock.exists():
                try:
                    reader, self._writer = await asyncio.open_unix_connection(str(sock))
                    break
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
            await asyncio.sleep(0.1)
        if reader is None:
            self.proc.kill()
            raise PlayerError("mpv IPC socket never appeared")
        self._read_task = asyncio.create_task(self._read_loop(reader))
        await self.command("observe_property", 1, "eof-reached")
        await self._wait_for_clock_script()
        await self.clock_settings()
        self.paused, self.current, self.is_still, self.eof = True, None, False, False
        self.dog_file = None         # a new mpv starts with no overlays
        log.info("Player ready (mpv -> %s)", self.cfg.audio_device)

    SINK_WAIT_S = 20

    async def _wait_for_sink(self):
        """Start the player only once the box on the HDMI cable has said what
        it takes (a valid ELD). Started before that (at boot, or while a
        Lynx-Tx rewrote its EDID), the Pi's HDMI sound would not open, the
        player fell back to no sound device and played on in silence, and
        the 5.1-or-stereo choice was made blind (18 Dec 2026). The picture
        never waits long: after 20 s it starts anyway, and the sound-device
        watchdog re-opens the sound when the sink comes."""
        t0 = time.monotonic()
        said = False
        while True:
            info = await asyncio.to_thread(sink.hdmi_sink)
            if info["valid"]:
                if said:
                    log.info("HDMI sink ready after %.1f s: %s, up to %d channels",
                             time.monotonic() - t0, info["name"] or "unnamed", info["max_ch"])
                return
            if time.monotonic() - t0 >= self.SINK_WAIT_S:
                log.warning("HDMI sink still not saying what it takes after %d s: "
                            "starting the player anyway", self.SINK_WAIT_S)
                return
            if not said:
                log.info("Waiting for the HDMI sink (the box on the cable) before starting the player")
                said = True
            await asyncio.sleep(0.5)

    async def _sweep_strays(self):
        """Kill any mpv we did not start - a stray holds the DRM planes."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "pgrep", "-x", "mpv",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await proc.communicate()
        except FileNotFoundError:
            return
        mine = self.proc.pid if self.proc else None
        for pid in (int(p) for p in out.split() if p.isdigit()):
            if pid == mine:
                continue
            log.warning("Clearing a stray mpv (pid %d)", pid)
            try:
                await (await asyncio.create_subprocess_exec("kill", "-9", str(pid))).wait()
            except Exception:
                pass
        if out.strip():
            await asyncio.sleep(0.5)

    async def _read_loop(self, reader):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "event" in msg:
                    if msg["event"] == "file-loaded":
                        self.file_loaded.set()
                        self.eof = False
                    elif msg.get("name") == "eof-reached":
                        self.eof = bool(msg.get("data"))
                    if self.on_event:
                        try:
                            self.on_event(msg)
                        except Exception:
                            log.exception("Error handling an mpv event")
                elif "request_id" in msg:
                    fut = self._pending.pop(msg["request_id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(PlayerError("mpv connection lost"))
            self._pending.clear()
            self._writer = None

    # ----- commands --------------------------------------------------------

    async def command(self, *args, timeout=None):
        timeout = timeout if timeout is not None else self.cfg.player_timeout
        if self._writer is None:
            raise PlayerError("player not connected")
        self._rid += 1
        rid = self._rid
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._writer.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
        await self._writer.drain()
        try:
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise PlayerTimeout(f"{args[0]} timed out after {timeout} s")
        finally:
            self._pending.pop(rid, None)
        if msg.get("error") != "success":
            raise PlayerError(f"{args[0]} failed: {msg.get('error')}")
        return msg.get("data")

    async def get(self, prop, default=None):
        try:
            return await self.command("get_property", prop)
        except PlayerError:
            return default

    async def set(self, prop, value):
        return await self.command("set_property", prop, value)

    async def _wait_for_clock_script(self, timeout=3.0):
        """mpv opens its socket before it loads its scripts, so settings sent
        the moment we connect can land before clock.lua is listening and be
        lost: the clock then has no idea where this Deck's own sounds are and
        falls back to the generic pips (no music, no announcement; GB3OO,
        25 Nov 2026). The script says when it is up."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if await self.get("user-data/lynxclock/ready", None):
                    return True
            except PlayerError:
                pass
            await asyncio.sleep(0.05)
        log.warning("The clock script did not report in: its settings may not stick")
        return False

    async def audio_delay(self):
        """Hold the sound back to meet the picture. The Pi's video path (DRM
        overlay plane) runs about a second behind its audio, which puts every
        clip out of lip-sync and the pips ahead of the clock's hands (both
        Decks, 25 Nov 2026). One figure fixes both."""
        await self.set("audio-delay", self.cfg.audio_delay)
        await self.clock_settings()      # the junction carries it itself

    async def clock_settings(self):
        """Tell clock.lua the offset and second-hand style; harmless if it is absent."""
        try:
            await self.command("script-message", "lynxclock", str(self.cfg.clock_offset),
                               "yes" if self.cfg.clock_second == "tick" else "no",
                               str(Path(self.cfg.clock_dir) / "junction") + "/",
                               str(self.cfg.audio_delay), "yes" if self.hdmi51 else "no")
        except PlayerError as exc:
            log.warning("Could not set the clock: %s", exc)

    async def load(self, path, still=False, repeat=False, play=False, timeout=None,
                   trim=None):
        """Swap to this clip. The planes are never released, so no HDMI reset.
        trim: (in, out) seconds; positions are then reported from the in."""
        timeout = timeout if timeout is not None else self.cfg.load_timeout
        if self.proc is None or self.proc.returncode is not None:
            await self.start()
        self.file_loaded.clear()
        if Path(path).stem.lower().endswith("clock"):
            # Black first: the face's first frame can otherwise appear before
            # clock.lua covers it, which looks like a flash then a fade in.
            await self.command("script-message", "lynxclock-black")
        await self.set("pause", True)
        await self.set("loop-file", "inf" if repeat else "no")
        t_in, t_out = trim if (trim and not still) else (0.0, 0.0)
        self.trim_in = t_in
        await self.set("start", f"{t_in:.3f}" if t_in else "none")
        await self.set("end", f"{t_out:.3f}" if t_out else "none")
        await self.command("loadfile", str(path), "replace")
        try:
            await asyncio.wait_for(self.file_loaded.wait(), timeout)
        except asyncio.TimeoutError:
            raise PlayerError(f"clip did not load within {timeout} s: {path}")
        self.current, self.is_still, self.eof = Path(path), still, False
        self.paused = True
        if play:
            await self.play()

    # ----- the DOG (see dog.py) -------------------------------------------

    DOG_OVERLAY_ID = 0

    async def screen_size(self):
        """The OSD's size in pixels: the output, on this DRM path."""
        try:
            w = int(await self.get("osd-width", 0) or 0)
            h = int(await self.get("osd-height", 0) or 0)
        except (PlayerError, TypeError, ValueError):
            w = h = 0
        return (w, h) if w > 0 and h > 0 else (1920, 1080)

    async def show_dog(self, raw, w, h):
        if self.dog_file == raw:
            return
        await self.command("overlay-add", self.DOG_OVERLAY_ID, 0, 0, str(raw), 0,
                           "bgra", w, h, w * 4)
        self.dog_file = raw

    async def hide_dog(self):
        if self.dog_file is None:
            return
        await self.command("overlay-remove", self.DOG_OVERLAY_ID)
        self.dog_file = None

    async def play(self):
        await self.set("pause", False)
        self.paused = False

    async def pause(self):
        """Hold the current frame."""
        await self.set("pause", True)
        self.paused = True

    async def seek(self, seconds):
        await self.command("seek", float(seconds) + getattr(self, "trim_in", 0.0), "absolute")

    async def get_time(self):
        pos = await self.get("time-pos")
        pos = float(pos) if isinstance(pos, (int, float)) else 0.0
        return max(0.0, pos - getattr(self, "trim_in", 0.0))

    async def at_end(self):
        if self.is_still:
            return False
        return bool(await self.get("eof-reached", False))

    async def is_alive(self):
        if self.proc is None or self.proc.returncode is not None:
            return False
        await self.command("get_property", "mpv-version",
                           timeout=self.cfg.watchdog_interval)
        return True

    async def health(self):
        """The player's own counters. All stay put when all is well.

        frame-drop-count was left out until 29 Dec 2026, thought meaningless
        on the overlay path. It was right: 8 pictures a second were being
        dropped, and the Lynx-Tx on the cable measured the same.
        """
        return {
            "droppedFrames": await self.get("frame-drop-count", 0),
            "decoderDrops": await self.get("decoder-frame-drop-count", 0),
            "lateFrames": await self.get("vo-delayed-frame-count", 0),
        }

    async def wait(self):
        if self.proc:
            await self.proc.wait()
        else:
            await asyncio.Event().wait()

    async def kill(self):
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), 3)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self.proc.kill()
                    await self.proc.wait()
                except ProcessLookupError:
                    pass
        self.proc = None

    async def close(self):
        await self.kill()
