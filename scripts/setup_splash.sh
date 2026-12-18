#!/bin/bash
# The boot screen: "LYNX DECK, loading" instead of kernel text (18 Dec 2026).
# Safe to run again; each change is made once, with a backup first.
#
#  - lynx-deck-splash.service draws the screen early in the boot
#  - the kernel's text goes to tty3, quietly, with no logo and no cursor
#  - the Pi's rainbow square is turned off
#  - the kernel starts the HDMI output in the player's own mode (drm_mode in
#    config/lynx_deck.yaml), so the player starting changes nothing on the
#    cable: a mode change then let a Lynx-Tx put the boot screen on air and
#    then lose it, and once locked up its ROCK (18 Dec 2026)
#  - no login prompt on the screen (log in at the console with Ctrl+Alt+F2)
#
# Takes effect at the next restart. To undo: restore the .lynx-bak copies of
# /boot/firmware/cmdline.txt and config.txt, sudo systemctl enable getty@tty1,
# and sudo systemctl disable lynx-deck-splash.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
CMD=/boot/firmware/cmdline.txt
CFG=/boot/firmware/config.txt

sudo tee /etc/systemd/system/lynx-deck-splash.service >/dev/null <<UNIT
[Unit]
Description=Lynx Deck boot screen
DefaultDependencies=no
After=local-fs.target systemd-udev-trigger.service
Before=sysinit.target

[Service]
Type=oneshot
WorkingDirectory=$REPO
ExecStartPre=/bin/sh -c 'for i in \$(seq 100); do [ -e /dev/fb0 ] && exit 0; sleep 0.1; done; exit 0'
ExecStart=/usr/bin/python3 -m lynxdeck.splash
SuccessExitStatus=1

[Install]
WantedBy=sysinit.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable lynx-deck-splash >/dev/null 2>&1
echo "  boot screen service installed"

if [ -f "$CMD" ]; then
  line=$(head -1 "$CMD")
  new="$line"
  new=$(echo "$new" | sed -E 's/(^| )console=tty1( |$)/\1console=tty3\2/')
  # one HDMI mode from the kernel's start to play-out: the player's own
  mode=$(grep -E '^drm_mode:' "$REPO/config/lynx_deck.yaml" 2>/dev/null | head -1 \
         | sed -E 's/^drm_mode:[[:space:]]*//; s/[[:space:]]*(#.*)?$//; s/["'"'"']//g')
  [ -n "$mode" ] || mode=1920x1080@50
  new=$(echo "$new" | sed -E 's/(^| )video=HDMI-A-1:[^ ]*//g')
  new="$new video=HDMI-A-1:${mode}e"
  for p in quiet loglevel=0 logo.nologo vt.global_cursor_default=0 consoleblank=0; do
    key=${p%%=*}
    echo " $new " | grep -qE " ${key}(=| )" || new="$new $p"
  done
  if [ "$new" != "$line" ]; then
    sudo cp -n "$CMD" "$CMD.lynx-bak"
    echo "$new" | sudo tee "$CMD" >/dev/null
    echo "  kernel text moved off the screen, HDMI mode $mode from the start ($CMD; backup $CMD.lynx-bak)"
  fi
fi

if [ -f "$CFG" ] && ! grep -qE '^disable_splash=1' "$CFG"; then
  sudo cp -n "$CFG" "$CFG.lynx-bak"
  printf '\n[all]\n# Lynx Deck: no rainbow square at power-on\ndisable_splash=1\n' | sudo tee -a "$CFG" >/dev/null
  echo "  rainbow square off ($CFG)"
fi

if systemctl is-enabled getty@tty1 >/dev/null 2>&1; then
  sudo systemctl disable getty@tty1 >/dev/null 2>&1 || true
  echo "  no login prompt on the screen (console login: Ctrl+Alt+F2)"
fi
echo "  the boot screen shows from the next restart"
