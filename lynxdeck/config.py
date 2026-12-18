"""Configuration loading. Unknown keys are ignored with a warning."""
import logging
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

from . import __version__

log = logging.getLogger(__name__)


@dataclass
class Config:
    media_dir: Path = Path("/srv/lynxdeck/media")
    video_format: str = "1080p50"        # reported to controllers
    drm_connector: str = "HDMI-A-1"      # HDMI0 on the Pi 4 (port nearest USB-C)
    drm_mode: str = "1920x1080@50"       # HDMI output mode
    timecode_fps: int = 25
    still_duration: float = 10.0         # seconds a still holds when playing through the list
    # station clock (clock.lua): any still named ...clock.png gets live hands
    clock_offset: float = 0.0            # seconds ahead, to allow for coding and decoding delay
    clock_second: str = "sweep"          # sweep | tick
    clock_dir: str = "/srv/lynxdeck/clock"   # this Deck's own clock sounds (station_clock.py)
    clock_call: str = ""                 # on the face: call sign, town, web address
    clock_town: str = ""
    clock_web: str = ""
    clock_clip: int = 99                 # the face's clip number in the media list
    default_clip: str = ""         # clip name or number: booted to, returned to, fallen back to
    default_behaviour: str = "auto"   # auto | once | loop | hold, for clips with no entry
    # player: mpv, hardware decode straight to a DRM overlay plane (zero copy)
    hwdec: str = "drm"
    drm_draw_plane: str = "primary"
    drm_video_plane: str = "overlay"
    mpv_socket: str = "/tmp/lynxdeck-mpv.sock"
    # shown when there are no clips, so the console never reaches the output
    blank_source: str = "av://lavfi:color=c=black:s=1920x1080:r=25"
    poll_interval: float = 0.5      # how often to read the player's position
    # HDMI0 on the Pi 4. The 3.5mm jack is the ALSA default, so this must be set.
    # The hdmi: device, not sysdefault: sysdefault (plug + softvol) did not
    # always pass on HDMI's channel map, and then mpv guessed ALSA's generic
    # 5.1 order, which is not HDMI's: 5.1 went round the room the wrong way
    # (17 Dec 2026). hdmi: always gives fl-fr-lfe-fc-bl-br. The volume is
    # mpv's own, so nothing is lost.
    audio_device: str = "alsa/hdmi:CARD=vc4hdmi0,DEV=0"
    volume: int = 100
    # HDMI sound: "stereo" (mpv's safe choice: every clip as two channels, as
    # always), "5.1" (always six channels, 48 kHz, never stopping: a 5.1
    # clip fills all six, a stereo one front left and right with the rest
    # at exact silence, and silence between clips and on stills), or
    # "clip" (each clip at its own channel count). For a Lynx-Tx use "5.1":
    # each change of format or stop made its HDMI receiver re-frame its
    # output, and the channels could come back shuffled (centre from the
    # sub, 17 Dec 2026); one unbroken format gives it nothing to re-frame.
    # "5.1" is shown as Automatic and is the default (18 Dec 2026): it is
    # only used when the box on the cable takes six channels (sink.py), so
    # an ATEM or a stereo Tx gets stereo, and it follows the box when that
    # changes. A setting already saved (state.json) is kept.
    hdmi_channels: str = "5.1"
    # Lynx signalling: in 5.1 the HDMI sound stays a constant six channels,
    # so the Deck tells the Tx each clip's own sound (5.1 or stereo) over the
    # network: just the Tx's address, such as 192.168.40.100 (the Deck adds
    # http:// and the switcher's port, 8090; "" = do not tell). 17 Dec 2026.
    tx_signal: str = ""
    # A syslog server for the Deck's log: "192.168.40.10" or "host:port"
    # ("" = off, the default). 18 Dec 2026.
    syslog_server: str = ""
    # The boot screen's captions: "plain", or "retro" (a 1950s public
    # information film, in jest). 18 Dec 2026.
    boot_captions: str = "plain"
    audio_delay: float = 0.0             # seconds to hold the sound back (the Pi's
                                         # picture path runs behind its audio)
    # watchdog
    load_timeout: float = 5.0       # max wait for a clip to finish loading
    player_timeout: float = 5.0        # max wait for any player reply
    watchdog_interval: float = 2.0  # how often to check the player is alive
    stall_timeout: float = 8.0      # playing but timecode frozen this long = stalled
    start_grace: float = 6.0        # a clip gets this long to start before judging it
    restart_backoff: float = 5.0    # wait between restart attempts, multiplied each time
    max_restarts: int = 3           # then fall back to the default slide
    report_health: bool = True      # add a "player" field to transport info

    # output: hdmi (mpv on the Pi's HDMI, the DOG and clock drawn here) or
    # srt (srt_player.py: a clean picture to a Lynx-Tx SRT input, with the
    # DOG and clock sent as cues for the Tx to draw)
    output: str = "hdmi"
    srt_uri: str = ""                    # the Tx's input, such as srt://lynx-tx.local:9101
    srt_latency: int = 500               # ms
    srt_passphrase: str = ""
    srt_bitrate_k: int = 6000            # H.264, kb/s
    srt_size: str = "3840x2160"          # stills and the black, as the clips
    srt_codec: str = "hevc"              # stills and the black: hevc or h264, as the clips
    srt_audio: str = "auto"              # house sound: auto (follow the Tx), stereo, 5.1, copy
    srt_tx_api: str = ""                 # the Tx's web interface; default http://<srt host>:8080
    srt_fps: int = 25
    srt_maxbw_mbps: int = 100            # SRT send ceiling; stops keyframes being paced out

    hyperdeck_port: int = 9993
    http_port: int = 8080
    max_upload_mb: int = 8192      # refuse anything larger
    upload_rate_mb: float = 3      # MB/s ceiling while a video is on air (none for a still or stopped); 0: never
    state_file: str = "config/state.json"
    repo_dir: str = ""             # blank = the directory this package lives in
    api_token: str = ""            # blank = no auth (keep it on a trusted VLAN)
    model: str = "Lynx Deck"
    protocol_version: str = "1.11"
    unique_id: str = "LYNXDECK0001"
    volume_name: str = "LynxDeck"
    version: str = __version__


def load(path) -> Config:
    cfg = Config()
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    known = {f.name for f in fields(Config)}
    for key, value in data.items():
        if key not in known:
            log.warning("Unknown config key ignored: %s", key)
            continue
        default = getattr(cfg, key)
        setattr(cfg, key, type(default)(value))
    # mpv wants the "alsa/device" form; accept a bare device name too
    if not cfg.audio_device.startswith(("alsa/", "pipewire", "pulse")):
        cfg.audio_device = "alsa/" + cfg.audio_device
    return cfg
