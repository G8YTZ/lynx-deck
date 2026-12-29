# Lynx Deck: HDMI and surround sound guide

How to set up a Lynx Deck for smooth pictures, true 5.1 sound and good
lip-sync, into a Lynx-Tx or an ATEM. It covers version 1.11.1 (29 December
2026) and later.

## Updating from an earlier version

1. **Update:** Press **Check for updates**, then **Update and restart**.
2. **Check the lip-sync at once.** The player now draws pictures more quickly,
   so an old lip-sync setting will probably be too long. In Settings, set
   **Sound held back by** to **0.2** seconds and check it with a clip of
   someone talking. GB3OO and GB3JT both use 0.2; earlier versions suggested
   1.0.
3. **If the Deck feeds a Lynx-Tx,** update that too, and run its installer once
   (see the Lynx-Tx Surround Sound Guide).

## Settings at a glance

All on the Deck's web page, under **Settings**.

| Setting | Deck into a Lynx-Tx | Deck into an ATEM |
|---|---|---|
| **Output** | HDMI | HDMI |
| **HDMI sound** | Automatic | Automatic (an ATEM gets 2.0) |
| **Tx address** | Empty on the same network; the Tx's IP address if it's on another subnet or VLAN | Leave empty |
| **Sound held back by** | 0.2 seconds, then check | 0.2 seconds, then check |
| **Clock ahead by** | The delay to air, measured | The delay to air, measured |

## Picture: 1080p25

Use 25 pictures a second everywhere: the clips, the Deck and the Tx. Then no
picture has to be repeated or thrown away.

The mode is set in two places, and they should agree:

1. **`config/lynx_deck.yaml`:** `drm_mode: 1920x1080@25`. This is what the
   player sends.
2. **`/boot/firmware/cmdline.txt`** (all on its one line):
   `video=HDMI-A-1:1920x1080@25e`. This covers the time from power-on until the
   player starts.

Restart the Deck afterwards. Before version 1.11 the player could ignore
`drm_mode` and send the screen's preferred rate, often 60 Hz.

If the equipment on the cable won't take 1080p25, use 50 in both places.

### If motion is jerky

Open `http://<deck>:8080/player/health` while a moving clip plays, and look at
it again ten seconds later:

| Figure | What it means if it climbs |
|---|---|
| `droppedFrames` | The player is dropping pictures. Before version 1.11 a Pi 4 dropped about one in three |
| `decoderDrops` | The clip is too much for the decoder: use H.265 or H.264 at 1080p |
| `lateFrames` | Pictures are being shown late |

All three should stay still. If they do, the Deck is sending every picture, and
the fault is further along.

## Surround sound

### Preparing clips

- **Sound:** AC-3 5.1 at 448 kb/s, 48 kHz.
- **Picture:** H.265 Main (8-bit), 1080p25.
- **Lead-in:** Two seconds of silence at the start of a 5.1 clip, which gives the
  Tx time to change to 5.1 before the first note.

### How it works

With **HDMI sound** on Automatic, the Deck asks the device on the cable what it
takes:

- **It takes 5.1:** The Deck sends six channels all the time. A 5.1 clip fills
  them; a stereo clip uses the front left and right, with silence in the rest.
  The format on the cable never changes, because changes upset a Lynx-Tx's HDMI
  receiver.
- **It takes stereo only:** The Deck sends stereo, with 5.1 folded down.

As the cable always carries six channels, the Tx can't tell from the sound what
a clip is. So the Deck tells it over the network, at every clip change and every
few seconds after. The Tx then sends AC-3 5.1 or AC-3 2.0 to match. Nothing is
ever judged by listening to the sound.

### Finding the Tx

- **On the same network:** Leave **Tx address** empty. The Deck reads the Tx's
  name off the HDMI cable, then finds it on the network.
- **On another subnet or VLAN:** Type the Tx's IP address, with no `http://` or
  port. The automatic search doesn't cross between networks. The Deck needs to
  reach the Tx on **TCP port 8090**.

### Checking it: the badges

Beside the transport buttons, while a 5.1 clip plays:

| Badge | Meaning |
|---|---|
| **IN AC3 5.1** | The clip's own sound |
| **OUT HDMI 5.1** | What's going down the cable |
| **TOLD TX 5.1** | What the Deck last told the Tx (with the Tx's name, if it was found automatically) |
| **NOT TOLD** (red) | The Deck can't reach the Tx: check **Tx address** and the network |

A still, such as a test card, shows **TOLD ... 2.0**. That's normal: stills have
no sound. The station clock changes to 5.1 for its music if you upload a
six-channel file (see the [Station Clock Guide](Station_Clock_Guide.md)).

### If it's stuck on 2.0

**OUT HDMI 2.0** on a 5.1 clip means the Deck thinks the device takes stereo
only. The line under **HDMI sound** says what it found on the cable:

- **LYNX and a callsign:** The Tx is recognised. Check that **HDMI sound** is on
  Automatic.
- **RK-UHD:** The Deck has read the Tx board's factory name instead of the Tx's
  own. This can happen when the Tx restarts. From version 1.11.1 the Deck asks
  the Tx to present itself again, and should be back on 5.1 within about three
  minutes. If the Tx is on another network, **Tx address** must be filled in for
  this to work.

To do it by hand, from any computer that can reach the Tx (a short blip on air):

    curl -X POST "http://<tx-address>:8090/replug?src=me"

It does the same as pulling the HDMI cable and putting it back. The Tx allows it
once a minute.

## Lip-sync

**Sound held back by** delays the sound to meet the picture:

- **Sound comes before the lips move:** Increase it.
- **Sound comes after:** Reduce it.

Change it by 0.05 at a time, and judge it at a receiver, not at the Deck. The Tx
allows for its own delay, so this only covers the Deck's.

## The programme guide

From version 1.11 the guide is exact to the second, so a receiver's now and next
changes as the clip starts. Leave **Guide length** empty and it's the clip's own
length. See the [Schedule Guide](Schedule_Guide.md).
