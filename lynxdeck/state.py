"""Runtime settings, changed from the web UI and kept across restarts.

The config file holds install-time decisions (ports, paths, output standard).
These are the things an operator changes day to day, so they live in their own
small file and the config is never rewritten.
"""
import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

# setting -> (config attribute, type)
EDITABLE = {
    "defaultClip": ("default_clip", str),
    "defaultBehaviour": ("default_behaviour", str),
    "stillDuration": ("still_duration", float),
    "volume": ("volume", int),
    "audioDelay": ("audio_delay", float),
    "clockOffset": ("clock_offset", float),
    "clockSecond": ("clock_second", str),
    "clockCall": ("clock_call", str),
    "clockTown": ("clock_town", str),
    "clockWeb": ("clock_web", str),
    "clockClip": ("clock_clip", int),
    "output": ("output", str),
    "srtUri": ("srt_uri", str),
    "srtAudio": ("srt_audio", str),
    "hdmiSound": ("hdmi_channels", str),
    "txSignal": ("tx_signal", str),
    "syslogServer": ("syslog_server", str),
    "bootCaptions": ("boot_captions", str),
}


class State:
    def __init__(self, cfg):
        self.cfg = cfg
        self.path = Path(cfg.state_file)

    def load_into_config(self):
        """Apply saved settings over the config at startup."""
        try:
            with open(self.path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Could not read %s: %s", self.path, exc)
            return {}
        for key, value in data.items():
            if key in EDITABLE:
                attr, kind = EDITABLE[key]
                try:
                    setattr(self.cfg, attr, kind(value))
                except (TypeError, ValueError):
                    log.warning("Ignoring bad saved value for %s: %r", key, value)
        log.info("Applied %d saved settings", len(data))
        return data

    def current(self):
        return {key: getattr(self.cfg, attr)
                for key, (attr, _) in EDITABLE.items()}

    def save(self, changes):
        """Validate, apply to the live config, and write to disk."""
        applied = {}
        if "output" in changes:
            out = str(changes["output"]).strip().lower()
            if out not in ("hdmi", "srt"):
                raise ValueError("output must be hdmi or srt")
            if out == "srt" and not str(changes.get("srtUri", self.cfg.srt_uri)).strip():
                raise ValueError("set the SRT address to the Tx before choosing SRT output")
        for key, value in changes.items():
            if key not in EDITABLE:
                raise ValueError(f"unknown setting: {key}")
            attr, kind = EDITABLE[key]
            try:
                typed = kind(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be {kind.__name__}")
            if key == "defaultBehaviour" and typed not in ("auto", "once", "loop", "hold"):
                raise ValueError("defaultBehaviour must be auto, once, loop or hold")
            if key == "stillDuration" and not 1 <= typed <= 3600:
                raise ValueError("stillDuration must be between 1 and 3600 seconds")
            if key == "volume" and not 0 <= typed <= 130:
                raise ValueError("volume must be between 0 and 130")
            if key == "audioDelay" and not -5 <= typed <= 5:
                raise ValueError("audioDelay must be between -5 and 5 seconds")
            if key == "clockOffset" and not -10 <= typed <= 10:
                raise ValueError("clockOffset must be between -10 and 10 seconds")
            if key == "clockSecond" and typed not in ("sweep", "tick"):
                raise ValueError("clockSecond must be sweep or tick")
            if key in ("clockCall", "clockTown", "clockWeb") and len(typed) > 40:
                raise ValueError(key + " is too long (40 characters at most)")
            if key == "clockClip" and not 1 <= typed <= 99:
                raise ValueError("clockClip must be between 1 and 99")
            if key == "output":
                typed = typed.strip().lower()
            if key == "srtAudio":
                typed = typed.strip().lower()
                if typed not in ("auto", "stereo", "5.1", "copy"):
                    raise ValueError("srtAudio must be auto, stereo, 5.1 or copy")
            if key == "hdmiSound":
                typed = typed.strip().lower()
                if typed not in ("stereo", "5.1", "clip"):
                    raise ValueError("hdmiSound must be stereo or 5.1")
            if key == "bootCaptions":
                typed = typed.strip().lower()
                if typed not in ("plain", "retro"):
                    raise ValueError("bootCaptions must be plain or retro")
            if key == "syslogServer":
                from . import syslogger
                typed = typed.strip()
                syslogger.parse(typed)          # ValueError if not an address
            if key == "txSignal":
                # Just the Tx's address (192.168.40.100 or lynx-tx.local);
                # the Deck adds http:// and the switcher's port, 8090. A
                # full http://host:port still works, and is kept short if
                # it is the usual one.
                import re as _re
                typed = typed.strip().rstrip("/")
                typed = _re.sub(r"^http://", "", typed)
                typed = _re.sub(r":8090$", "", typed)
                if typed and not _re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?|\[[0-9A-Fa-f:]+\](:\d{1,5})?", typed):
                    raise ValueError("txSignal must be the Tx's IP address or name, such as 192.168.40.100 (or empty)")
            if key == "srtUri":
                typed = typed.strip()
                import re
                if not re.fullmatch(r"srt://[A-Za-z0-9.\-\[\]:]+:\d{1,5}", typed):
                    raise ValueError("srtUri must be srt://host:port (the Tx and its input's port)")
            setattr(self.cfg, attr, typed)
            applied[key] = typed
        merged = self.current()
        tmp = self.path.with_suffix(".json.tmp")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(merged, f, indent=2)
        tmp.replace(self.path)
        return applied
