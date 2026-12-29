"""Media library: scans the media folder and probes each file with ffprobe.

Clip IDs are 1-based and follow filename order, so prefix files with numbers
(01_testcard.png, 02_ident.mp4 ...) to control the running order.
"""
import asyncio
import shutil
import json
import logging

import yaml
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".m4v", ".ts"}
STILL_EXT = {".png", ".jpg", ".jpeg"}

# Per-clip behaviour, stored in clips.yaml alongside the media:
#   auto  - play, then move to the next clip (the default)
#   once  - same as auto (kept as an explicit, readable choice)
#   loop  - repeat this clip until told otherwise
#   hold  - play once, then stop on the last frame
BEHAVIOURS = ("auto", "once", "loop", "hold")
ATTR_FILE = "clips.yaml"


@dataclass
class Clip:
    id: int
    name: str          # display name (spaces replaced: controllers split on them)
    path: Path
    kind: str          # "video" or "still"
    duration: float    # seconds
    codec: str
    behaviour: str = "auto"
    dog: bool = True   # draw the DOG over this clip (when one is uploaded)
    trim_in: float = 0.0    # seconds: where the clip starts (an editor's in-point)
    trim_out: float = 0.0   # seconds: where it ends; 0 = its own end
    height: int = 0         # picture lines
    acodec: str = ""        # its sound: codec and channels ("" none)
    ach: int = 0


class Library:
    def __init__(self, cfg):
        self.cfg = cfg
        self.clips: list[Clip] = []
        self._cache: dict = {}   # (path, size, mtime) -> probe result

    # ----- per-clip attributes -------------------------------------------

    def _attr_path(self):
        return Path(self.cfg.media_dir) / ATTR_FILE

    def load_attrs(self):
        try:
            with open(self._attr_path()) as f:
                return yaml.safe_load(f) or {}
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as exc:
            log.warning("Could not read %s: %s", ATTR_FILE, exc)
            return {}

    def save_attrs(self, attrs):
        tmp = self._attr_path().with_suffix(".yaml.tmp")
        with open(tmp, "w") as f:
            yaml.safe_dump(attrs, f, sort_keys=True)
        tmp.replace(self._attr_path())

    def set_behaviour(self, name, behaviour=None, duration=None, dog=None,
                      trim_in=None, trim_out=None):
        """Update one clip's behaviour, still duration, DOG tick and/or trim
        (in and out points in seconds; 0 clears)."""
        attrs = self.load_attrs()
        entry = dict(attrs.get(name) or {})
        if behaviour is not None:
            if behaviour not in BEHAVIOURS:
                raise ValueError(f"behaviour must be one of {BEHAVIOURS}")
            entry["play"] = behaviour
        if duration is not None:
            entry["duration"] = float(duration)
        if dog is not None:
            entry["dog"] = bool(dog)
        for key, value in (("in", trim_in), ("out", trim_out)):
            if value is None:
                continue
            value = float(value)
            if value < 0:
                raise ValueError(f"{key} must be 0 or more seconds")
            if value:
                entry[key] = round(value, 3)
            else:
                entry.pop(key, None)
        if entry.get("out") and entry.get("out") <= entry.get("in", 0):
            raise ValueError("the out point must be after the in point")
        attrs[name] = entry
        self.save_attrs(attrs)

    def get(self, clip_id):
        if clip_id is None or not 1 <= clip_id <= len(self.clips):
            return None
        return self.clips[clip_id - 1]

    async def scan(self):
        media = Path(self.cfg.media_dir)
        if not media.is_dir():
            log.error("Media folder %s does not exist", media)
            self.clips = []
            return
        files = sorted(
            (p for p in media.iterdir()
             if p.is_file() and not p.name.startswith(".")
             and p.suffix.lower() in VIDEO_EXT | STILL_EXT),
            key=lambda p: p.name.casefold(),
        )
        attrs = self.load_attrs()
        clips = []
        for p in files:
            st = p.stat()
            key = (str(p), st.st_size, st.st_mtime)
            probe = self._cache.get(key) or await _probe(p)
            if probe is None:
                log.warning("Skipping unreadable file %s", p.name)
                continue
            self._cache[key] = probe
            kind = "still" if p.suffix.lower() in STILL_EXT else "video"
            entry = attrs.get(p.name) or {}
            duration = probe["duration"]
            if kind == "still":
                duration = float(entry.get("duration", self.cfg.still_duration))
            behaviour = str(entry.get("play", self.cfg.default_behaviour)).lower()
            if behaviour not in BEHAVIOURS:
                log.warning("%s: unknown behaviour %r, using auto", p.name, behaviour)
                behaviour = "auto"
            # Ticked unless set otherwise, so a new clip is never sent out
            # unidentified - except the station clock, whose face carries
            # the call sign itself.
            dog = bool(entry.get("dog", not p.stem.lower().endswith("clock")))
            t_in = t_out = 0.0
            if kind == "video":
                t_in = min(float(entry.get("in", 0) or 0), max(0.0, duration - 0.5))
                t_out = float(entry.get("out", 0) or 0)
                if t_out <= t_in or t_out >= duration:
                    t_out = 0.0
                duration = (t_out or duration) - t_in
            clips.append(Clip(len(clips) + 1, p.name.replace(" ", "_"), p, kind,
                              duration, probe["codec"], behaviour, dog, t_in, t_out,
                              probe.get("height", 0), probe.get("acodec", ""),
                              probe.get("ach", 0)))
        self.clips = clips
        log.info("Library: %d clips", len(clips))
        for c in clips:
            log.info("  %2d  %-36s %-5s %-5s %6.1fs  %s",
                     c.id, c.name, c.kind, c.codec, c.duration, c.behaviour)


# Background work (probing a clip, after an upload or a scan) at idle
# priority for the CPU and the card, so the clip on air is never kept
# waiting by it (glitches on RF during an upload, GB3JT, 13 Dec 2026).
GENTLE = ((["nice", "-n", "19"] if shutil.which("nice") else [])
          + (["ionice", "-c", "3"] if shutil.which("ionice") else []))


async def _probe(path: Path):
    proc = await asyncio.create_subprocess_exec(
        *GENTLE, "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,height,channels:format=duration",
        "-of", "json", str(path),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return None
    try:
        info = json.loads(out)
        streams = info.get("streams") or []
        v = next(x for x in streams if x.get("codec_type") == "video")
        a = next((x for x in streams if x.get("codec_type") == "audio"), {})
        codec = v["codec_name"]
        duration = float(info.get("format", {}).get("duration") or 0)
    except (ValueError, KeyError, StopIteration):
        return None
    return {"codec": codec, "duration": duration, "height": int(v.get("height") or 0),
            "acodec": a.get("codec_name", ""), "ach": int(a.get("channels") or 0)}
