#!/bin/bash
# Make the Pi survive a sudden power cut as well as an SD card can.
#   tools/pi_harden.sh           CHECK only (read-only): SD errors, mount options, journal, fsck setting, filesystem of the drives.
#   tools/pi_harden.sh --apply   CHANGES THE PI (the owner approved 2026-11-18): backs up fstab/cmdline.txt/journald.conf, then
#                                1. mounts / and /boot with noatime (reads no longer write),
#                                2. keeps the system log in RAM (volatile), unless another setup already chose (stage_lighting keeps it persistent: left alone),
#                                3. repairs the filesystem automatically at boot after an unclean shutdown (fsck.repair=yes).
#                                Takes effect after the next reboot. It never touches stage_lighting or video_streamer files.
set -eu
SL="$HOME/Desktop/Python/stage_lighting"
PISSH="$SL/scripts/pissh.sh"
MODE=check; [ "${1:-}" = "--apply" ] && MODE=apply

"$PISSH" "set -u
echo '== card health =='
dmesg 2>/dev/null | grep -iE 'mmc.*(error|timeout|crc)|ext4-fs.*error|I/O error|under-voltage|Under-voltage' | tail -8 || true
vcgencmd get_throttled 2>/dev/null || true
echo '== mounts =='; findmnt -no TARGET,FSTYPE,OPTIONS / /boot /boot/firmware 2>/dev/null
echo '== journal =='; grep -E '^Storage' /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf 2>/dev/null || echo 'Storage: default (auto: written to the card if /var/log/journal exists)'
echo '== fsck at boot =='; cat /boot/firmware/cmdline.txt /boot/cmdline.txt 2>/dev/null | tr ' ' '\n' | grep -E 'fsck' || echo 'no fsck.* option'
echo '== drives =='; lsblk -f 2>/dev/null"

[ "$MODE" = check ] && { echo; echo "check only. Add --apply to make the changes."; exit 0; }

"$PISSH" "set -eu
CMD=/boot/firmware/cmdline.txt; [ -f \$CMD ] || CMD=/boot/cmdline.txt
sudo cp -n /etc/fstab /etc/fstab.vs-backup; sudo cp -n \$CMD \$CMD.vs-backup
# 1. noatime on the root and boot lines (only if not there already)
sudo sed -i -E '/^[^#].*[[:space:]](\/|\/boot|\/boot\/firmware)[[:space:]]+(ext4|vfat)[[:space:]]/{/noatime/!s/(ext4|vfat)([[:space:]]+)([^[:space:]]+)/\1\2\3,noatime/;}' /etc/fstab
# 2. log in RAM
if grep -rqE '^Storage=' /etc/systemd/journald.conf /etc/systemd/journald.conf.d/ 2>/dev/null; then echo 'journal: already configured by another setup (stage_lighting keeps it persistent): left alone'; else
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=30M\n' | sudo tee /etc/systemd/journald.conf.d/vs-volatile.conf >/dev/null; fi
# 3. repair at boot
grep -q 'fsck.repair=yes' \$CMD || sudo sed -i '1 s/\$/ fsck.repair=yes/' \$CMD
echo '--- fstab now'; grep -vE '^#|^\$' /etc/fstab; echo '--- cmdline now'; cat \$CMD
sudo mount -o remount / 2>&1 | tail -1 || true
echo done"
echo "Applied. The changes take full effect at the next reboot (tell the owner before rebooting)."
