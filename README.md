# Lynx Deck

A media player for amateur television repeaters, running on a Raspberry Pi 4.

It plays video and stills to an HDMI output and is controlled by Bitfocus
Companion or an ATEM switcher over the standard text-based deck control
protocol on TCP 9993, so existing workflows need no changes at the controller
end. Clip changes are instant and the HDMI output never drops, which matters
when a switcher or an HDMI extender is downstream.

Built by Justin Cockett, G8YTZ, for the GB3OO and GB3JT amateur television
repeaters, and released under the GPL for anyone running an ATV repeater who
wants a deck they can maintain themselves.

## What it does
- **Plays** H.264 and H.265 video, and PNG and JPG stills, at 1080p
- **Decodes in hardware** on the Pi 4's HEVC block, using about 20% of one CPU
- **Cuts between clips instantly**, with no HDMI renegotiation or black gap
- **Takes control** from Companion or an ATEM: play, stop, goto, loop, single
  clip, clip list and notifications
- **Uploads over the network**, with drag-and-drop in the browser and every
  file checked before it can reach air
- **Runs a web interface** for transport, media, settings, status, reboot and
  software update
- **Looks after itself**: a watchdog restarts a wedged player, the transport is
  restored where it left off, and the deck falls back to a default slide if a
  clip goes missing
- **Reboots and updates remotely**, because a repeater site is rarely next door

## Per-clip behaviour
Each clip decides what happens when it ends - move on, repeat, or hold the last
frame - so a test card can sit on air indefinitely while idents play through.

## Hardware
A Raspberry Pi 4, an SD card, and a micro-HDMI cable to your switcher. The Pi 4
is a 1080p deck: it decodes 1080p HEVC with four to six times the headroom it
needs, but 4K is beyond it.

## Documentation
- [`Lynx_Deck_Installation_Guide.docx`](docs/Lynx_Deck_Installation_Guide.docx): Blank SD card to working deck
- [`Lynx_Deck_Web_Interface_Guide.docx`](docs/Lynx_Deck_Web_Interface_Guide.docx): Day-to-day operation
- [Station Clock Guide](docs/Station_Clock_Guide.md): The station clock, your own face and the top-of-the-hour sound
- [HDMI and Surround Guide](docs/HDMI_and_Surround_Guide.md): Smooth pictures, 5.1 sound and lip-sync, into a Lynx-Tx or an ATEM
- [Schedule Guide](docs/Schedule_Guide.md): The schedule, the programme guide and moving over from Companion
- [Monitoring Guide](docs/Monitoring_Guide.md): SNMP for Home Assistant and the like
- [Beta notes](docs/BETA.md): What's new in the beta branch, and how to move to it

## Quick start
    sudo apt install -y git mpv ffmpeg python3-yaml python3-fastapi \
                        python3-uvicorn python3-numpy python3-pil libdrm-tests
    git clone https://github.com/G8YTZ/lynx-deck.git ~/lynx-deck
    cd ~/lynx-deck && ./scripts/install.sh

The install script writes the service for whatever account you are logged in
as, creates the config and media folder, grants the few permissions the
maintenance buttons need, and tells you if the HDMI output standard has not
been set. It is safe to run again after an update.

Set the output standard once, in `/boot/firmware/cmdline.txt` on the single
line, then reboot:

    video=HDMI-A-1:1920x1080@25e

Without it the monitor's own preference wins, which is usually 60 Hz, and the
status panel will flag the mismatch. Use the same rate as `drm_mode` in
`config/lynx_deck.yaml`; `@50e` (and 50 there) if your equipment will not take
1080p25.

The installation guide covers the rest: the HDMI output standard, audio
routing, the media folder and the maintenance permissions.

## Watchdog
The control protocol never depends on the player. Every mpv call has a timeout,
the command lock is never held indefinitely, and a separate watchdog task:

- probes mpv every `watchdog_interval` seconds and restarts it after two failures
- restarts it if playback claims to be running but the timecode stops advancing
  for `stall_timeout` seconds
- restarts it if the process dies
- puts the transport back where it was afterwards (clip, position, play state)

`transport info` gains a `player: ok | stalled | restarting` field so Companion
can see trouble instead of a cheerful "connected". Set `report_health: false`
to suppress it.

## Requirements
Raspberry Pi 4, Raspberry Pi OS Lite (64-bit), no desktop.

    sudo apt install -y git mpv ffmpeg python3-yaml python3-fastapi python3-uvicorn \
                        python3-numpy python3-pil

Allow the reboot and update endpoints to work without a password:

    echo "$USER ALL=(root) NOPASSWD: /sbin/shutdown, /usr/bin/systemctl restart lynx-deck, /usr/sbin/rfkill" | sudo tee /etc/sudoers.d/lynxdeck
    sudo chmod 440 /etc/sudoers.d/lynxdeck

## Web UI and REST API
Browse to `http://<deck>:8080`. Endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | `/system` | model, version, uptime, player health |
| POST | `/system/reboot` | reboot the deck |
| POST | `/system/shutdown` | shut down cleanly before removing power |
| POST | `/system/restartPlayer` | rebuild mpv without rebooting |
| GET | `/system/update` | installed version, and whether the remote has anything newer |
| POST | `/system/update` | pull and restart (fast-forward only) |
| GET | `/player/health` | decoder drops and late frames |
| GET | `/system/output` | real HDMI mode and refresh rate, and what is playing |
| GET | `/system/network` | interfaces, addresses, whether Wi-Fi is blocked |
| POST | `/system/wifi` | body: `{"enabled":false}`; refuses if Ethernet is down |
| GET | `/system/controllers` | who is connected and what they last sent |
| GET/PUT | `/settings` | default clip, behaviour, still duration, volume |
| GET | `/media/workingset` | clip list |
| POST | `/media/rescan` | rescan the media folder |
| GET | `/transports/0` | transport state |
| PUT | `/transports/0/play` | body: `{"loop":true,"singleClip":false}` |
| PUT | `/transports/0/stop` | stop |
| PUT | `/transports/0/clipIndex` | body: `{"clipIndex":2}` |
| PUT | `/media/upload/<name>` | raw file as the request body |
| DELETE | `/media/<name>` | remove a file |
| PUT | `/media/<name>/behaviour` | body: `{"behaviour":"loop","duration":15}` |
| PUT | `/media/<name>/behaviour` | body: `{"dog": false}` to take the DOG off a clip |
| GET/PUT/DELETE | `/dog` | the DOG: status, upload (raw PNG body), remove |
| PUT | `/transports/0/settings` | body: `{"loop":true,"singleClip":false}` (does not start playback) |

Uploads are streamed to a temporary name and only moved into place once
probed, so a half-uploaded file can never reach air. Anything the Pi 4 cannot
hardware-decode is rejected with a reason. From the command line:

    curl -X PUT --data-binary @ident.mp4 http://<deck>:8080/media/upload/03_ident.mp4

Set `api_token` in the config to require an `X-Lynx-Token` header on reboot
and rescan. Companion drives all of these with its generic HTTP module.

## Per-clip behaviour
Each clip decides what happens when it ends, set from the web UI or stored in
`clips.yaml` in the media folder:

    01_testcard.png: { play: loop, duration: 15 }
    02_ident.mp4:    { play: once }
    03_course.mp4:   { play: hold }

- `auto` / `once` - move on to the next clip (the default)
- `loop` - repeat this clip; for video mpv loops it seamlessly, with no reload gap
- `hold` - play once, then stop on the last frame
- `duration` - how long a still is held before moving on

`default_behaviour` in the config sets what an unmarked clip does. With
Companion triggers driving the running order, set it to `hold` so nothing
advances on its own.

## The DOG
Upload the station's DOG on the web page: a transparent PNG, the same
1920×1080 artwork the ATEM keys. It goes on air over every clip ticked in the
DOG column. Untick clips that carry their own ident, such as test cards; the
station clock (a still named `...clock`) starts unticked, as its face carries
the call sign. With no DOG uploaded, nothing is drawn.

Stored in `clips.yaml` as `dog: false` on a clip, and the artwork in `.dog/`
in the media folder. Drawn by mpv over the picture, video and stills alike,
by the display hardware, so playback costs no more CPU. A stop-gap while
the ATEM and Companion run the repeater: once the Deck feeds Lynx-Tx over
SRT, the Tx keys the DOG and the tick box tells it which clips want one.

## One long-lived player
mpv starts with the service and keeps running; clips are swapped with
`loadfile`, so the DRM planes are never released. No HDMI renegotiation
between clips, no console flash in the gap, and transitions are instant - a
controller needs no artificial wait between goto and play.

    --vo=gpu --gpu-context=drm --hwdec=drm
    --drm-draw-plane=primary --drm-drmprime-video-plane=overlay

That is the zero-copy path: mpv reports `drm_prime[rpi4_10]` and uses about
20% CPU on a Pi 4 at 1080p HEVC. `--hwdec=drm-copy` also decodes in hardware
but copies every frame back through system memory, costing nearly 200%.
`--hwdec=auto` falls back to software entirely, at about four frames a second.
Note that `--hwdec=drm` requires `--vo=gpu`; it will not work with `--vo=drm`.

## Frame counters
`/player/health` gives mpv's `frame-drop-count` (`droppedFrames`),
`decoder-frame-drop-count` (`decoderDrops`) and `vo-delayed-frame-count`
(`lateFrames`). None should climb while a clip plays. Until 29 Dec 2026 this
said to ignore the first; it was right, and a Pi 4 was dropping one picture in
three until `--gpu-dumb-mode=yes`.

## Status and settings panels
The web UI shows what the deck is actually doing rather than what the config
claims: the real HDMI mode and refresh rate read from the kernel, the playing
clip's codec and behaviour, which controllers are connected and how long since
each last spoke, the network interfaces, and the player health counters.

Day-to-day settings - default clip, default behaviour, still duration and
volume - are edited there too. They are saved to `config/state.json` and
applied over the config at startup, so the config file stays as install-time
defaults and is never rewritten.

The output, HDMI or SRT to a Lynx-Tx, is chosen there as well (Settings,
Output). Changing it restarts the Deck, as the player is picked at start-up,
so the picture goes for a few seconds. SRT needs the Tx's address first; the
address is kept while the Deck is on HDMI. Once saved from the web page, this
choice wins over `output:` in the config file.

Still duration only applies to clips set to `auto`; `loop` and `hold` hold a
still indefinitely.

## With no media
If the media folder is empty - at boot, or because the last clip was deleted -
the deck puts black on the output rather than letting the Linux console reach
whatever is downstream. Everything else keeps running, so you can still upload
a clip through the web interface to recover.

## Networking at a repeater site
Use a DHCP reservation rather than a static address on the deck: addressing
stays in one place and survives a reimage.

Wi-Fi is best disabled so there is no second route. The UI has a button, which
refuses if Ethernet is not up. To disable the radio permanently, add
`dtoverlay=disable-wifi` to `/boot/firmware/config.txt`.

## Software update
The web UI has a Check for updates button, and an Update and restart button
that appears when the remote is ahead. It is a fast-forward pull of the
checked-out branch followed by a service restart, so it refuses rather than
guessing if tracked files have been edited locally. Untracked files - media,
logs, your config - never block it. Set `repo_dir` in the config if the
checkout is somewhere other than the package's parent directory.

Because the pull needs credentials, make sure git can authenticate without a
prompt: either a deploy key, or `git config --global credential.helper store`
with the token already saved.

## Output standard
The kernel sets the HDMI mode at boot, and the player then sets `drm_mode` from
the config, so give both the same rate. See the
[HDMI and Surround Guide](docs/HDMI_and_Surround_Guide.md). Add to `/boot/firmware/cmdline.txt`, on the one line:

    video=HDMI-A-1:1920x1080@25e

The trailing `e` marks the mode as preferred; `D` alone loses to the monitor's
own EDID preference.

## Performance on a Pi 4
Measured, hardware decode: 1080p 8-bit 5.9x real time, 1080p 10-bit 4.0x,
4K 10-bit 0.8x. The Pi 4 is a 1080p deck; 4K desynchronises within seconds.

## Player control
State is established, never assumed:

- A cue loads the clip paused on its first frame; play is explicit.
- `play` is explicit. `pause` is a toggle, so it is only sent after checking.
- Every transport change is confirmed with `status`, which reports
  `( state playing )` or `( state paused )`. Do not use `is_playing`: it
  returns 1 whenever a stream is loaded, paused or not.
- Any mpv process we did not start is killed before launching one, since a
  stray holds the DRM planes and the new one gets nothing.

## Audio
The Pi's ALSA default is the 3.5mm headphone jack, so HDMI audio must be named
explicitly. `audio_device` defaults to HDMI0 (`vc4hdmi0`, the port nearest the
USB-C socket). Use `aplay -l` to confirm the card names on your board. The
startup log also reports whether each video is being decoded in hardware.

## The default slide
`default_clip` names the clip the deck falls back to - by filename or number.
It is played at boot, returned to when the running order finishes, and used if
a clip disappears while the player is restarting. Point it at your test card
and the deck always ends up showing something sensible, whatever goes wrong.

The controller's own `single clip` flag always takes precedence over per-clip
behaviour, so Companion and an ATEM behave exactly as they expect to.

## The schedule
The **Schedule** page (link at the top of the Deck's page, or `/schedule`)
replaces Companion's time-of-day triggers. Each entry cuts to a clip at a time
of day on chosen days, or **every hour** at mm:ss (the clock at 58:56, say);
after the cut, the clip does what its behaviour says, as before.

- **Times are on-air times:** the Deck cuts early by the clock's *ahead by*
  setting, so a 19:00 programme reaches viewers at 19:00.
- **The guide:** tick *In the guide* on an entry and it is a programme, with its
  guide title (the clip's name if left empty) and length (the clip's
  own, to the second, if left empty), as Companion's `EPG:` triggers were. Unticked entries (the clock,
  idents) are scheduled but stay out of the guide. Lynx-Tx reads the guide
  from the Deck.
  `/schedule/guide` lists the programmes for the next eight days.
- **After a restart** the Deck rejoins what the schedule says should be on air,
  part way through; if that clip would have finished, it stays on the default
  slide.
- **The clock fades to black** a second before a scheduled cut away from it.
- **Import from Companion:** the page reads Companion's `EPG:` triggers (from
  its address, or an export file) and adds them, with the clip where the
  trigger's actions name one. Check them afterwards.

Kept in `schedule.json` beside the state file. Full instructions: [Schedule Guide](docs/Schedule_Guide.md).

## Monitoring (SNMP)
The Deck reports its health over SNMP (v2c, read-only, community `lynx`), as
Lynx-Tx does: playing or not, the player's state, the clip on air, NTP sync,
the schedule's cuts and misses, the HDMI output, temperature, load and free
space. The MIB is the Lynx family's shared `mibs/LYNX-MIB.txt`, branch
`lynxDeck` (`.1.3.6.1.4.1.8072.9999.1.3`); the values come from `/api/health`.
`install.sh` sets it up; on an older Deck run `scripts/setup_snmp.sh` once.
See the [Monitoring Guide](docs/Monitoring_Guide.md).

## The station clock
Any still whose name ends in `clock` (`05_GB3OO_Clock.png`, say) is a clock
face: while it is on screen, `lynxdeck/clock.lua` draws the hour, minute and
second hands over it from the Pi's own clock, so keep the Pi on NTP
(`timedatectl` should say "System clock synchronized: yes"). Call it up like any
other clip, from the ATEM, Companion or the web page, and give it the `hold`
behaviour so it stays up.

Two settings on the web page: **Clock ahead by** runs the clock that many
seconds early, to make up for the coding and transmission delay, so the hands
are right on air; **Second hand** sweeps or ticks once a second. Both take
effect at once. The clock fades up from black over half a second when it is
called up, so the face and hands always arrive together.

At the top of the hour, while the clock is playing (not just cued), it adds
the sound: music from 59:33 (20 s), the six pips (short ones on :55 to :59, the
long one starting exactly on the hour) and the time announcement after it. It
runs on the clock's own time, offset included, so the long pip goes out with
the minute hand on 12. Called up part way through, it joins at the right point.

**Each repeater's own clock** is set up on the web page, under *Station clock*,
and kept in `/srv/lynxdeck/clock`, outside the code, so updates never touch it:

- **Call sign, town, web address, clip number**, then *Make clock face*: the
  Deck draws the Deco face with them and saves it as a numbered still
  (`20_GB3OO_Clock.png`, say). Give it a number after your other clips.
- **Announcements and music:** drop the twelve announcements (names ending 1
  to 12) and the music (a name containing "music") on the panel. The Deck builds
  its twelve top-of-the-hour sounds from them (`clock/make_junction.py`). Music in
  5.1 is played in 5.1 by a Deck sending 5.1 (pips and announcement in the centre).

A Deck with none of that uses the generic files in `clock/`: `Generic_Clock.png`
and the pips alone, with no music or announcement. The face and sound builders
need `python3-numpy` and `python3-pil` on the Pi. The fonts (Italiana, Julius
Sans One, SIL Open Font Licence) are in `clock/fonts`.

## Media
Put files in `/srv/lynxdeck/media`. Clip IDs follow filename order, so
number them: `01_testcard.png`, `02_ident.mp4` ...

## Config
The package ships `config/lynx_deck.yaml.example`; your own settings live in
`config/lynx_deck.yaml`, which upgrades never touch:

    cp config/lynx_deck.yaml.example config/lynx_deck.yaml

## Run by hand

    cd ~/lynx-deck
    python3 -m lynxdeck --config config/lynx_deck.yaml --debug

## Run as a service

    sudo cp systemd/lynx-deck.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now lynx-deck
    journalctl -u lynx-deck -f

## Force HDMI output at boot
So the Pi outputs 1080p50 even if the ATEM is powered after it:

    sudo sed -i '1 s/$/ video=HDMI-A-1:1920x1080@50D/' /boot/firmware/cmdline.txt
