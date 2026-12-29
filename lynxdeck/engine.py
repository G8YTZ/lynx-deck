"""State engine: the single source of truth for transport state.

Every controller (deck protocol, REST API, web UI and scheduler later) is a
client of this engine, so they can never disagree about what is on air.

The player is VLC, one process per clip, driven over its RC socket. The
control protocol never waits on the player: every player call has a timeout,
the command lock is never held indefinitely, and the watchdog runs outside it.
"""
import asyncio
import urllib.request
import socket
import json
import re
import contextlib
import logging
import time

from . import dog
from .player import Mpv, PlayerError, PlayerTimeout
from . import txfind
from . import sink
from . import station_clock

log = logging.getLogger(__name__)


class ClipNotFound(Exception):
    pass


class PlayerUnavailable(Exception):
    """The player is wedged or restarting - the command cannot be honoured."""


def tx_signal_url(value):
    """The Tx's address as typed (192.168.40.100, lynx-tx.local, or a full
    http://host:port) to the switcher's URL: http:// and port 8090 added."""
    v = (value or "").strip().rstrip("/")
    if not v:
        return ""
    if not re.match(r"https?://", v):
        v = "http://" + v
    if not re.search(r"(:\d{1,5}|\])$", v.split("://", 1)[1]) or v.endswith("]"):
        v += ":8090"
    return v


class Engine:
    def __init__(self, cfg, library, player=None):
        self.cfg = cfg
        self.library = library
        self.player = player or Mpv(cfg)
        self.status = "stopped"          # "stopped" or "play"
        self.clip_id = None
        self.speed = 100
        self.loop = False
        self.single_clip = False
        self.position = 0.0
        self.started_at = time.monotonic()
        self.player_state = "ok"         # ok | stalled | restarting
        self._gen = 0
        self._still_timer = None
        self._listeners = []
        self._tasks = set()
        self._lock = asyncio.Lock()
        self._restart_lock = asyncio.Lock()
        self._closing = False
        self._poller = None
        self._watchdog = None
        self._probe_failures = 0
        self._snd_bad = 0                # watchdog checks with the HDMI sound jammed
        self._clock51 = False            # the clock's 5.1 junction is on, or about to be
        self._sig_fail = False           # last Lynx signal to the Tx failed
        self.sig_state = ""              # badge: "2.0", "5.1", "unreachable", "notfound" or ""
        self.sig_tx = ""                 # the Tx's name (callsign) when found
        self.sig_how = ""                # "typed", "found", "notfound" or ""
        self._found_url = None
        self._find_after = 0.0
        self._finding = False
        self._find_why = ""
        self._typed_url = ""
        self._sink_next = 0.0
        self._cable_next = 0.0           # the next look at the EDID on the cable
        self._replug_next = 0.0          # the next time a Tx may be asked to re-present it
        self._sink_seen = 0              # checks running with the sink changed
        self._ao_null = 0                # checks running with no sound device
        self.tx_silent_s = None          # the Tx's report: seconds of pure silence it has heard
        self._snd_kick_at = -1e9         # when the clip's sound was last re-selected
        self._silence_noted = -1e9       # when long silence was last logged
        self._apts = (None, 0.0)         # (audio-pts, when) to see the sound moving
        self._snd_stereo_since = None    # 5.1 refused: stereo since then
        self._last_pos = 0.0
        self._last_pos_time = time.monotonic()
        self._grace_until = 0.0
        self._restarts = 0               # consecutive failed restarts
        self.restarts_total = 0          # every player restart since start (SNMP)
        self._last_restart = 0.0
        self.scheduler = None            # set by __main__ (scheduler.py)

    # ----- lifecycle -------------------------------------------------------

    async def start(self):
        await self.player.start()
        if self.library.clips:
            try:
                await self.goto_clip(self.default_clip_id() or 1)
                await self.play()        # the default slide goes to air at boot
            except PlayerError as exc:
                # Carry on (web page, schedule, watchdog): the watchdog puts
                # it right. Raising here crash-looped the Deck every 10 s
                # with its page down (G8YTZ, 18 Dec 2026).
                log.error("The first clip did not load (%s): carrying on, the watchdog will retry", exc)
        else:
            log.warning("No clips in %s - showing black", self.cfg.media_dir)
            await self.show_blank()
        self._poller = asyncio.create_task(self._poll())
        self._watchdog = asyncio.create_task(self._watch())

    async def show_blank(self):
        """Put black on the output.

        With nothing playing the compositor-less display shows the Linux
        console, which at a repeater site would go out on air. Black is
        generated by the player itself, so it needs no file on disk.
        """
        try:
            await self._apply_dog(None)
            await self.player.load(self.cfg.blank_source, still=True,
                                   repeat=True, play=True)
            self.clip_id, self.status = None, "play"
            self._notify()
        except PlayerError:
            log.exception("Could not show black")

    async def close(self):
        self._closing = True
        self._cancel_still_timer()
        for task in (self._poller, self._watchdog):
            if task:
                task.cancel()
        await self.player.close()

    # ----- listeners -------------------------------------------------------

    def add_listener(self, callback):
        self._listeners.append(callback)

    def notify_library_changed(self):
        if self.clip_id and self.clip_id > len(self.library.clips):
            self.clip_id = len(self.library.clips) or None
        if not self.library.clips:
            self._spawn(self.show_blank())
        self._notify()

    def _notify(self):
        for cb in self._listeners:
            try:
                cb()
            except Exception:
                log.exception("Listener failed")

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @contextlib.asynccontextmanager
    async def _guard(self, timeout=3.0):
        """Take the command lock, or give up quickly rather than hang a client."""
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout)
        except asyncio.TimeoutError:
            raise PlayerUnavailable("player busy")
        try:
            yield
        finally:
            self._lock.release()

    # ----- transport commands ---------------------------------------------

    async def goto_clip(self, clip_id):
        async with self._guard():
            await self._load(clip_id)
            self._notify()

    async def seek_clip_start(self):
        async with self._guard():
            await self.player.seek(0)
            self.position = 0.0
            self._notify()

    async def seek_clip_end(self):
        async with self._guard():
            clip = self.library.get(self.clip_id)
            if clip and clip.duration > 2:
                await self.player.seek(int(clip.duration) - 1)
                self.position = clip.duration - 1
            self._notify()

    async def play(self, speed=100, loop=None, single_clip=None):
        async with self._guard():
            if self.clip_id is None:
                if not self.library.clips:
                    raise ClipNotFound("no clips")
                await self._load(self.default_clip_id() or 1)
            reload_needed = False
            if loop is not None and loop != self.loop:
                self.loop, reload_needed = loop, True
            if single_clip is not None and single_clip != self.single_clip:
                self.single_clip, reload_needed = single_clip, True
            self.speed = speed
            if reload_needed:
                # VLC decides repeat at launch, so a loop change means a reload
                await self._load(self.clip_id, resume=self.position)
            if speed != 100:
                with contextlib.suppress(PlayerError):
                    await self.player.rc(f"rate {speed / 100:.2f}", expect_reply=False)
            await self.player.play()
            self.status = "play"
            self._arm_still_timer(self.library.get(self.clip_id))
            self._mark_progress()
            self._notify()

    async def scheduled_play(self, clip_id, resume=0.0):
        """The schedule's cut: load and play, part way in after a restart."""
        async with self._guard():
            await self._load(clip_id, resume=resume, play=True)
            self.status = "play"
            self._arm_still_timer(self.library.get(clip_id))
            self._mark_progress()
            self._notify()

    async def stop(self):
        async with self._guard():
            self._cancel_still_timer()
            await self.player.pause()        # holds the frame, HyperDeck style
            self.status = "stopped"
            self._notify()

    async def set_flags(self, loop=None, single_clip=None):
        """Change loop / single clip without disturbing playback."""
        async with self._guard():
            changed = False
            if loop is not None and loop != self.loop:
                self.loop, changed = loop, True
            if single_clip is not None and single_clip != self.single_clip:
                self.single_clip, changed = single_clip, True
            if changed and self.clip_id and self.status == "play":
                await self._load(self.clip_id, resume=self.position)
                await self.player.play()
            self._notify()

    # ----- internals (call with the lock held) -----------------------------

    def _repeat_wanted(self, clip):
        """Should VLC repeat this clip by itself?"""
        if clip is None:
            return False
        if self.single_clip and self.loop:
            return True
        return clip.behaviour == "loop"

    async def _load(self, clip_id, resume=0.0, play=False):
        clip = self.library.get(clip_id)
        if clip is None:
            raise ClipNotFound(clip_id)
        self._cancel_still_timer()
        self._gen += 1
        if not self._dog_wanted(clip):
            await self._apply_dog(None)    # off before the cut, never over it
        await self.player.load(clip.path, still=clip.kind == "still",
                               repeat=self._repeat_wanted(clip), play=play,
                               trim=(clip.trim_in, clip.trim_out))
        await self._apply_dog(clip)
        self._spawn(self._signal_tx(clip, changed=True))   # tell the Tx at once
        # a clip needs a moment to start reporting; don't call that a stall
        self._grace_until = time.monotonic() + self.cfg.start_grace
        if resume > 1 and clip.kind == "video":
            with contextlib.suppress(PlayerError):
                await self.player.seek(int(resume))
        self.clip_id = clip_id
        self.status = "play" if play else "stopped"
        self.position = resume if resume > 1 else 0.0
        self._mark_progress()
        log.info("Cued clip %d: %s (%s %s)", clip.id, clip.name, clip.kind, clip.codec)

    # ----- the DOG ---------------------------------------------------------

    def _dog_wanted(self, clip):
        return clip is not None and clip.dog and dog.present(self.cfg)

    async def _apply_dog(self, clip):
        """Show or hide the DOG for this clip. Never allowed to stop the
        playout: a DOG that fails is logged and the picture goes on."""
        try:
            if not self._dog_wanted(clip):
                await self.player.hide_dog()
                return
            w, h = await self.player.screen_size()
            raw = await dog.raw_for(self.cfg, w, h)
            if raw is None:
                await self.player.hide_dog()
            else:
                await self.player.show_dog(raw, w, h)
        except Exception:
            log.exception("DOG could not be %s", "shown" if clip else "removed")

    async def refresh_dog(self):
        """After an upload, a removal or a tick-box change: put the DOG
        right for whatever is on air now."""
        async with self._guard():
            clip = self.library.get(self.clip_id) if self.clip_id else None
            # A new upload has a new raw file name, and overlay-add with
            # the same id replaces the old one in place: no gap, no flash.
            await self._apply_dog(clip)

    def _arm_still_timer(self, clip):
        self._cancel_still_timer()
        if clip and clip.kind == "still" and not self.single_clip \
                and clip.behaviour != "loop":
            gen = self._gen
            self._still_timer = asyncio.get_running_loop().call_later(
                max(clip.duration, 1.0), lambda: self._spawn(self._advance(gen)))

    def _cancel_still_timer(self):
        if self._still_timer:
            self._still_timer.cancel()
            self._still_timer = None

    def _mark_progress(self):
        self._last_pos = self.position
        self._last_pos_time = time.monotonic()

    async def _advance(self, gen):
        """Current clip finished: move on according to its behaviour."""
        try:
            async with self._guard():
                if gen != self._gen or self.status != "play":
                    return
                clip = self.library.get(self.clip_id)
                if self.single_clip:
                    self.status = "stopped"      # controller asked for one clip
                    self._notify()
                    return
                behaviour = clip.behaviour if clip else "auto"
                if behaviour == "loop":
                    nxt = self.clip_id
                elif behaviour == "hold":
                    self.status = "stopped"      # hold the last frame
                    self._notify()
                    return
                else:
                    nxt = self.clip_id + 1
                    if nxt > len(self.library.clips):
                        fallback = self.default_clip_id()
                        if fallback:
                            nxt = fallback
                        elif self.loop:
                            nxt = 1
                        else:
                            self.status = "stopped"
                            self._notify()
                            return
                await self._load(nxt)
                await self.player.play()
                self.status = "play"
                self._arm_still_timer(self.library.get(nxt))
                self._notify()
        except (PlayerError, ClipNotFound, PlayerUnavailable):
            log.exception("Advance failed")

    # ----- position polling and watchdog -----------------------------------

    async def _poll(self):
        """Track position and notice when a clip ends. Never takes the lock."""
        while not self._closing:
            await asyncio.sleep(self.cfg.poll_interval)
            if self._restart_lock.locked() or self.player.proc is None:
                continue
            due = await self._clock_surround()
            if due != self._clock51:
                self._clock51 = due
                self._spawn(self._signal_tx(changed=True))
            try:
                if self.status == "play":
                    self.position = await self.player.get_time()
                    if await self.player.at_end():
                        self._spawn(self._advance(self._gen))
            except PlayerError:
                pass          # the watchdog deals with a sick player

    # ----- Lynx signalling: tell the Tx each clip's sound --------------------
    # In 5.1 the HDMI sound is a constant six channels (changing the format
    # knocked a Lynx-Tx's receiver over), so the stream cannot say whether a
    # clip is 5.1 or stereo: the Deck tells the Tx, at each clip and every
    # watchdog tick after (the Tx stops believing a source that goes quiet).
    async def _clock_surround(self, clip=None):
        """The station clock is a still, so stereo, except round the top of
        the hour when its music is in 5.1. The Tx is told a few seconds
        ahead, in the silence, and back to stereo after the announcement."""
        clip = clip or self.library.get(self.clip_id)
        # by the player, not our status: that reads "stopped" once a still
        # set to hold has been up for its duration, with the clock still
        # running and its sound still to come
        if getattr(self.player, "paused", True) or not getattr(self.player, "hdmi51", False) \
                or not station_clock.is_face(clip):
            return False
        period = 3600
        with contextlib.suppress(PlayerError, TypeError, ValueError):   # tools/clock-test.py: every minute
            period = int(float(await self.player.get("user-data/lynxclock/period", 3600)))
        return station_clock.surround_due(self.cfg, period=max(60, period))

    async def _tx_url(self):
        """The Tx's switcher URL: typed in Settings, or found (the Tx named
        in the EDID on the HDMI cable, matched to its network announcement).
        A find is kept until telling fails, and retried every 10 s if none
        (at a boot the cable has no EDID for the first moments)."""
        typed = tx_signal_url(self.cfg.tx_signal)
        if typed:
            self.sig_tx, self.sig_how, self._typed_url = "", "typed", typed
            return typed
        self._typed_url = ""
        if self._found_url:
            return self._found_url
        now = time.monotonic()
        if now < self._find_after or self._finding:
            return None
        self._finding = True
        try:
            url, label, why = await asyncio.to_thread(txfind.find_tx)
        finally:
            self._finding = False
        self._find_after = now + 10
        self.sig_tx = label
        if url:
            self._found_url, self.sig_how, self._find_why = url, "found", ""
            log.info("Found the Tx on the HDMI cable: %s at %s", label, url)
        else:
            self.sig_how = "notfound" if label else ""
            if why != self._find_why:
                log.info("Tx not found: %s", why)
            self._find_why = why
        return url

    async def _signal_tx(self, clip=None, changed=False):
        if self.cfg.output == "srt" or not getattr(self.player, "hdmi51", False):
            self.sig_state, self.tx_silent_s = "", None
            return
        url = await self._tx_url()
        if not url:
            self.tx_silent_s = None
            # a Lynx-Tx on the cable that is not answering: say so; a TV: nothing
            self.sig_state = "notfound" if self.sig_how == "notfound" else ""
            return
        clip = clip or self.library.get(self.clip_id)
        ch = 6 if (clip and clip.ach > 2) or await self._clock_surround(clip) else 2
        body = json.dumps({"lynx": 1, "type": "sound", "input": "cam", "channels": ch,
                           "src": socket.gethostname(), "clip": clip.name if clip else "",
                           "ttl": 6}).encode()

        def post():
            req = urllib.request.Request(url + "/sound", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=1.5) as r:
                try:
                    return json.loads(r.read() or b"{}")
                except ValueError:
                    return {}
        try:
            reply = await asyncio.to_thread(post)
            # how long the Tx has heard nothing but digital silence from us
            self.tx_silent_s = reply.get("silent_s") if isinstance(reply, dict) else None
            if changed or self._sig_fail:
                log.info("Told the Tx: %s is %s", clip.name if clip else "-", "5.1" if ch > 2 else "stereo")
            self._sig_fail = False
            self.sig_state = "5.1" if ch > 2 else "2.0"
        except Exception as exc:
            self.sig_state = "unreachable"
            self.tx_silent_s = None
            if self.sig_how == "found":
                self._found_url, self._find_after = None, 0.0   # look again
            if not self._sig_fail:
                log.warning("Could not tell the Tx the clip's sound (%s): %s", url, exc)
            self._sig_fail = True

    async def _check_ao(self):
        """The player's sound device must be open. With
        --audio-fallback-to-null (so the picture never stops for want of
        sound), a failed open leaves it on the null device: playing on,
        sending the sound nowhere, the HDMI sound closed. 18 Dec 2026: after
        a restart while the HDMI sink was changing, every clip silent until
        the clock's pips re-opened the device. Judged by the player's state
        only. Re-open (ao-reload), then re-select the track; every 5 s."""
        if self.cfg.output == "srt" or self.player.proc is None or self._restart_lock.locked():
            self._ao_null = 0
            return
        ao = await self.player.get("current-ao")
        if ao != "null":
            if self._ao_null:
                log.info("HDMI sound: the sound device is open again (%s)", ao)
            self._ao_null = 0
            return
        self._ao_null += 1
        if self._ao_null == 1:
            log.warning("HDMI sound: the player has no sound device (null): re-opening it")
        try:
            if self._ao_null % 2:
                await self.player.command("ao-reload")
            else:
                aid = await self.player.get("aid")
                await self.player.set("aid", "no")
                await asyncio.sleep(0.2)
                await self.player.set("aid", aid if aid not in (None, False, "no") else "auto")
        except PlayerError as exc:
            log.warning("HDMI sound: re-open failed (%s)", exc)
        if self._ao_null == 10:
            await self._restart_player("the HDMI sound device would not open")

    async def _check_sink(self):
        """5.1 set: follow the sink. A stereo-only box plugged in (or a stale
        EDID) and the Deck goes to stereo; the 5.1 sink back, and it returns
        to 5.1. A brief restart of the player, only at a real change; an
        unreadable ELD (mid hot-plug) changes nothing."""
        if self.cfg.output == "srt" or self.cfg.hdmi_channels != "5.1" or self.player.proc is None:
            return
        now = time.monotonic()
        if now < self._sink_next or self._restart_lock.locked():
            return
        self._sink_next = now + 10
        info = await asyncio.to_thread(sink.hdmi_sink)
        if not info["valid"]:
            return
        want = sink.takes_51(info)
        if want == getattr(self.player, "hdmi51", want):
            self._sink_seen = 0
            return
        # A change must hold for three checks (about 30 s; see below): while a Lynx-Tx
        # rewrites its EDID (clear, pause, set) the Pi can read the ROCK's
        # stereo default in between; going to stereo on that and back a
        # minute later changed the HDMI sound twice, and the second restart
        # met a closed sound device (18 Dec 2026).
        # To stereo waits longer (about 60 s): the stale stereo reading lasted
        # a minute that morning, and a running six-channel feed carries on.
        self._sink_seen += 1
        if self._sink_seen >= (3 if want else 6):
            self._sink_seen = 0
            await self._restart_player(
                    f"the HDMI sink ({info['name'] or 'unnamed'}) now takes "
                    + ("5.1: back to 5.1" if want else "stereo only: going to stereo"))

    async def _check_cable(self):
        """Every 30 s: the EDID on the cable. The ROCK's own default
        ('RK-UHD') means a Lynx-Tx whose own EDID this Pi has not read: the
        Pi keeps what it read until a hot-plug, and kept that one, so the
        player could not set 1080p25 and the finder had no name (G8YTZ,
        18 Dec 2026). Ask the Tx to re-present it (every 2 minutes at most).
        And once the wanted HDMI mode is offered again, restart the player
        into it."""
        if self.cfg.output == "srt" or self.player.proc is None:
            return
        now = time.monotonic()
        if now < self._cable_next or self._restart_lock.locked():
            return
        self._cable_next = now + 30
        name, _ = await asyncio.to_thread(txfind.cable_identity)
        if (name or "").upper().startswith("RK-") and now >= self._replug_next:
            self._replug_next = now + 120
            asked, why = await asyncio.to_thread(
                txfind.ask_replug, socket.gethostname(), tx_signal_url(self.cfg.tx_signal))
            log.warning("HDMI: the ROCK's own EDID ('%s') on the cable, not a Lynx-Tx's: %s",
                        name, why if asked else f"cannot ask: {why}")
            return
        if getattr(self.player, "mode_fallback", False):
            m = re.fullmatch(r"(\d+)x(\d+)@([\d.]+)", self.cfg.drm_mode or "")
            if m and (int(m.group(1)), int(m.group(2)), round(float(m.group(3)))) in \
                    await asyncio.to_thread(sink.cable_modes):
                await self._restart_player(f"the screen now offers {self.cfg.drm_mode}")

    async def _watch(self):
        """Prove the player is answering, and that playback is progressing."""
        while not self._closing:
            await asyncio.sleep(self.cfg.watchdog_interval)
            await self._signal_tx()
            await self._check_sink()
            await self._check_cable()
            await self._check_ao()
            if self._closing or self._restart_lock.locked():
                continue
            if time.monotonic() < self._grace_until or self.player.proc is None:
                continue
            try:
                await self.player.is_alive()
                self._probe_failures = 0
            except PlayerError as exc:
                self._probe_failures += 1
                log.warning("Player probe failed (%d): %s", self._probe_failures, exc)
                if self._probe_failures >= 2:
                    self.player_state = "stalled"
                    self._notify()
                    await self._restart_player("player stopped answering")
                continue
            clip = self.library.get(self.clip_id)
            playing_video = self.status == "play" and clip and clip.kind == "video"
            if playing_video:
                if abs(self.position - self._last_pos) > 0.05:
                    self._mark_progress()
                    self._restarts = 0          # healthy again
                elif time.monotonic() - self._last_pos_time > self.cfg.stall_timeout:
                    log.error("Playback stalled at %.1f s", self.position)
                    self.player_state = "stalled"
                    self._notify()
                    await self._restart_player("playback stalled")
            else:
                self._mark_progress()
            await self._check_sound(playing_video)

    # ----- the HDMI sound, watched (G8YTZ, 17 Dec 2026) --------------------
    # When the HDMI link changes under it (the display restarting, or its
    # EDID being changed), the Pi's sound output can jam: ALSA sits in XRUN,
    # mpv carries on "playing" and nothing reaches the display, for good.
    # The kernel's reason is often "Not able to map channels to speakers":
    # its copy of the display's speakers is stale, so it refuses 5.1. First
    # reopen the sound; if 5.1 is still refused, stereo (which always maps),
    # and try 5.1 again every few minutes.
    SND_RETRY_51_S = 300

    def _sound_state(self):
        m = re.search(r"CARD=([\w-]+)", self.cfg.audio_device)
        if not m:
            return None
        try:
            with open(f"/proc/asound/{m.group(1)}/pcm0p/sub0/status") as f:
                line = f.readline()
        except OSError:
            return None
        return line.split(":", 1)[1].strip() if line.startswith("state:") else "closed"

    async def _sound_feed_stuck(self):
        """The player can go on sending its silence while a clip with sound
        plays (18 Dec 2026: silence on every channel of every clip, device
        RUNNING, unmuted, until the station clock's pips re-selected a sound
        track). Judged only by the player's own state: the clip's sound not
        moving (audio-pts). Never by what is heard: a clip may open with a
        minute of silence (the Morse course's still title cards), and
        judging sound by its content is a VOX. Cure, as the pips did:
        re-select the clip's sound track. At most once a minute. The Tx's
        report of long silence is only logged, with the player's state, to
        find the cause."""
        clip = self.library.get(self.clip_id)
        if not clip or clip.ach <= 0 or self.status != "play":
            self._apts = (None, 0.0)
            return
        now = time.monotonic()
        if now < self._grace_until + 3 or now - self._snd_kick_at < 60:
            return
        why = None
        apts = await self.player.get("audio-pts")
        last, since = self._apts
        if apts is None or (last is not None and abs(apts - last) < 0.01):
            if since and now - since > 6:
                why = f"the clip's sound is not moving (audio-pts {apts})"
            if not since:
                self._apts = (apts, now)
        else:
            self._apts = (apts, 0.0)
        if why is None:
            if (self.tx_silent_s or 0) >= 30 and now - self._silence_noted > 300:
                self._silence_noted = now
                log.info("HDMI sound: the Tx has heard only silence for %.0f s (track %s, %s, "
                         "audio-pts %s): fine if the clip is silent here; no action",
                         self.tx_silent_s, await self.player.get("aid"),
                         await self.player.get("audio-params"), apts)
            return
        self._snd_kick_at, self._apts = now, (None, 0.0)
        try:
            aid = await self.player.get("aid")
            params = await self.player.get("audio-params")
            log.warning("HDMI sound: %s (track %s, %s): re-selecting the clip's sound",
                        why, aid, params)
            await self.player.set("aid", "no")
            await asyncio.sleep(0.2)
            await self.player.set("aid", aid if aid not in (None, False, "no") else "auto")
        except PlayerError as exc:
            log.warning("HDMI sound: could not re-select the sound (%s)", exc)

    async def _check_sound(self, playing_video):
        if not playing_video:
            self._snd_bad = 0
            return
        await self._sound_feed_stuck()
        state = self._sound_state()
        if state in (None, "RUNNING", "closed"):
            self._snd_bad = 0
            if (self._snd_stereo_since and
                    time.monotonic() - self._snd_stereo_since > self.SND_RETRY_51_S):
                log.info("HDMI sound: trying the clip's own channels again")
                self._snd_stereo_since = None
                await self._sound_reopen("fl-fr-lfe-fc-bl-br" if getattr(self.player, "hdmi51", False) else "auto")
            return
        self._snd_bad += 1
        if self._snd_bad == 2:
            log.warning("HDMI sound jammed (%s): reopening it", state)
            await self._sound_reopen(None)
        elif self._snd_bad == 4 and self.cfg.hdmi_channels in ("clip", "5.1") and not self._snd_stereo_since:
            log.warning("HDMI sound still jammed: the display will not take the clip's "
                        "channels just now - stereo for %d s", self.SND_RETRY_51_S)
            self._snd_stereo_since = time.monotonic()
            await self._sound_reopen("stereo")
        elif self._snd_bad == 8:
            self._snd_bad = 0
            await self._restart_player("HDMI sound jammed")

    async def _sound_reopen(self, channels):
        try:
            if channels:
                await self.player.set("audio-channels", channels)
            await self.player.command("ao-reload")
        except PlayerError as exc:
            log.warning("HDMI sound reopen failed: %s", exc)

    async def _restart_player(self, reason):
        """Rebuild the player and put the transport back where it was."""
        if self._restart_lock.locked():
            return
        now = time.monotonic()
        if now - self._last_restart < self.cfg.restart_backoff * max(self._restarts, 1):
            return                               # too soon - let it settle
        self._last_restart = now
        async with self._restart_lock:
            self._restarts += 1
            self.restarts_total += 1
            if self._restarts > self.cfg.max_restarts:
                clip = self.library.get(self.clip_id)
                name = clip.name if clip else "?"
                log.error("Player failed %d times on %s - falling back to the "
                          "default slide", self._restarts, name)
                fallback = self.default_clip_id()
                if fallback and fallback != self.clip_id:
                    self._restarts = 0
                    self.clip_id = fallback      # try the known-good slide instead
                else:
                    self.player_state = "stalled"
                    self._notify()
                    return
            log.error("Restarting player: %s", reason)
            self.player_state = "restarting"
            self._notify()
            want_clip, want_pos, want_status = self.clip_id, self.position, self.status
            self._cancel_still_timer()
            try:
                await self.player.kill()
                await asyncio.sleep(1)
                await self.player.start()
            except Exception:
                log.exception("Player restart failed")
                self.player_state = "stalled"
                self._notify()
                return
            try:
                async with self._guard(timeout=10):
                    if want_clip and not self.library.get(want_clip):
                        want_clip = self.default_clip_id()
                        want_pos, want_status = 0.0, "play"
                        log.warning("Previous clip is gone - using the default slide")
                    if want_clip:
                        await self._load(want_clip, resume=want_pos)
                        if want_status == "play":
                            await self.player.play()
                            self.status = "play"
                            self._arm_still_timer(self.library.get(want_clip))
                    self.player_state = "ok"
                    self._probe_failures = 0
                    self._mark_progress()
                    self._grace_until = time.monotonic() + max(
                        5.0, self.cfg.stall_timeout + self.cfg.watchdog_interval)
                    self._notify()
                log.info("Player restarted and resumed")
            except (PlayerError, ClipNotFound, PlayerUnavailable):
                log.exception("Could not restore the transport after restart")
                self.player_state = "stalled"
                self._notify()

    # ----- helpers ---------------------------------------------------------

    def default_clip_id(self):
        """The deck's default slide: booted to, returned to, fallen back to."""
        want = str(self.cfg.default_clip).strip()
        if not want:
            return None
        if want.isdigit():
            return int(want) if self.library.get(int(want)) else None
        for c in self.library.clips:
            if c.name == want or c.path.name == want:
                return c.id
        log.warning("default_clip %r not found in the library", want)
        return None

    def timecode(self, seconds=None):
        fps = self.cfg.timecode_fps
        frames = int(round((self.position if seconds is None else seconds) * fps))
        ff = frames % fps
        s = frames // fps
        return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{ff:02d}"

    def transport_info(self):
        tc = self.timecode()
        info = {
            "status": self.status,
            "speed": str(self.speed if self.status == "play" else 0),
            "slot id": "1",
            "clip id": str(self.clip_id) if self.clip_id else "none",
            "single clip": str(self.single_clip).lower(),
            "display timecode": tc,
            "timecode": tc,
            "video format": self.cfg.video_format,
            "loop": str(self.loop).lower(),
        }
        if self.cfg.report_health:
            info["player"] = self.player_state
        return info

    async def player_health(self):
        """Decoder and presentation counters; both zero means all is well."""
        try:
            return await self.player.health()
        except PlayerError:
            return {"decoderDrops": None, "lateFrames": None}

    def uptime(self):
        return int(time.monotonic() - self.started_at)
