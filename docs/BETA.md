# Lynx Deck beta: what's new, and how to update

> **29 December 2026:** Everything below is now in `main`, and the two branches are the same. For setting it up, see the [HDMI and Surround Guide](HDMI_and_Surround_Guide.md).

The `beta` branch has the latest features, for testing before they go into `main`. These notes cover the beta of 18 December 2026. Please report anything odd, with the log lines around it.

## Moving to beta

    cd ~/lynx-deck && git fetch && git checkout beta && git pull

Then restart the Deck, or press **Update and restart** on the page. Nothing else to install: this beta needs no new packages. After that, the Update button keeps it on beta.

If the Deck feeds a Lynx-Tx, update the Tx too and run its installer once (see the Lynx-Tx beta notes).

## What's new

### HDMI sound: Automatic

1. **Automatic** (the new default): 5.1 when the device on the HDMI cable takes it, otherwise 2.0. An ATEM or a stereo transmitter gets stereo; a Lynx-Tx in 5.1 mode gets 5.1. A Deck already set up keeps its saved setting.
2. **2.0 always:** Every clip as stereo, whatever the device takes.
3. The line under the setting says what the device on the cable takes and what is going out, for example "LYNX GB3JT HD takes up to 8 channels: sending 5.1".
4. In Automatic the sound on the cable is a constant six channels: changing format per clip made a Lynx-Tx's HDMI receiver re-lock. The Deck follows a change of device on the cable after it has held for about 30 s (to 5.1) or 60 s (to stereo), so a passing change does nothing.

### The station clock in 5.1

1. Upload clock music with six channels and a Deck sending 5.1 plays it in 5.1, with the pips and announcement in the centre. Decks sending stereo are unchanged.
2. The Tx is told "5.1" from 59:26 until the announcement is over, then "2.0".
3. Music uploaded before this version needs uploading once more: the 5.1 sounds are built when it arrives.

### Finding the Tx

1. **Tx address:** Leave it empty and the Deck finds the Lynx-Tx its HDMI cable goes into: it reads the Tx's name off the cable and finds the Tx on the network. Or type the Tx's IP address (no `http://` or port needed).
2. Under the box: "Found GB3JT on the HDMI cable, at 192.168.40.100", or why not.
3. In Automatic, the Deck tells the Tx each clip's sound (5.1 or stereo) as it starts, and every few seconds after, so a stereo clip goes out as AC-3 2.0 with more bits for the picture.

### Badges

**IN** is the clip's own sound, **OUT** what goes down the HDMI cable, and **TOLD GB3JT 5.1 (found)** what the Deck last told the Tx. A red **NOT TOLD** badge means it cannot reach the Tx.

### Sound that always comes through

1. **The player starts only once the device on the HDMI cable has said what it takes** (up to 20 s, then it starts anyway). This was the root of silent starts.
2. **Sound device watchdog:** If the player ever falls back to no sound device, the Deck reopens it within seconds.
3. Nothing is ever judged from the sound itself: a clip that opens with a minute of silence (the Morse course's title cards) plays untouched.

### Boot screen

**LYNX DECK, waiting for the valves to warm up,** in the station clock's Deco gold, instead of kernel text, from early in the boot until the player takes over, and again for a moment whenever the player restarts.

A new install sets it up. On an existing Deck, run once, then restart:

    cd ~/lynx-deck && ./scripts/setup_splash.sh

It moves the kernel's text off the screen, turns off the Pi's rainbow square and the login prompt on the screen (log in at the console with Ctrl+Alt+F2), keeping backups of `cmdline.txt` and `config.txt` as `.lynx-bak`. The script's header says how to undo it.

### Logging

**Syslog server (Settings):** An address, or `address:port` if not 514; empty is off (the default). The Deck's log goes there as it happens, over UDP, shown on the server as the Deck's name: nothing kept on the SD card, nothing to install, and a server that is unreachable has no effect on the Deck. A Synology's Log Center takes it (Log Receiving, BSD format, UDP 514).

Without a syslog server, the log is lost at a restart. To keep it across restarts while chasing a problem:

    sudo mkdir -p /var/log/journal /etc/systemd/journald.conf.d
    echo -e "[Journal]\nStorage=persistent\nSystemMaxUse=50M" | sudo tee /etc/systemd/journald.conf.d/lynx.conf
    sudo systemctl restart systemd-journald

## On the roadmap: the Lynx Mixer

The Lynx Mixer is planned as a box of its own, a ROCK 5C (4 GB), in front of Lynx-Tx. Its inputs are SRT streams: from receivers at the repeater site, from remote receivers at other sites, and from a Lynx Deck. Its diversity combiner groups the inputs that carry the same transmission (by their service information), so a station heard at more than one receive site reaches air from whichever is receiving it well, with the local receiver taking precedence. The Mixer feeds Lynx-Tx over HDMI, so a misbehaving SRT stream can never upset the transmitter itself; Lynx-Tx keeps no SRT inputs of its own. The Lynx signalling in this beta (a source telling the Tx its sound, 5.1 or stereo) is the same signalling the Mixer will use for its SRT inputs.

## What to look for in the log

Each automatic recovery logs a warning of its own, so a soak test shows which are needed:

| Line | Meaning |
|---|---|
| `Waiting for the HDMI sink` / `HDMI sink ready after` | The player waited for the device on the cable |
| `the player has no sound device (null): re-opening it` | The sound device watchdog acted |
| `re-selecting the clip's sound` | The clip's sound had stalled in the player |
| `HDMI sound jammed` | The sound device stopped running |
| `Restarting player: the HDMI sink ... now takes` | The device on the cable changed |
| `Tx not found:` | The Tx on the cable did not answer on the network |
