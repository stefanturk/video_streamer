#!/bin/bash
# Make a backup image of the Pi's SD card, from the Mac, with the card in a card reader (power the Pi OFF first, take the card out).
# READS the card only. Restore later onto a spare card with Raspberry Pi Imager ("Use custom") or balenaEtcher.
#   tools/pi_sd_image.sh                 lists the disks so you can see which one is the card
#   tools/pi_sd_image.sh /dev/diskN      writes ~/Desktop/pi-sd-backup-YYYYMMDD.img.gz
set -eu
if [ -z "${1:-}" ]; then diskutil list external physical; echo; echo "Pick the card (about 32 GB) and run: $0 /dev/diskN"; exit 0; fi
D="$1"; case "$D" in /dev/disk[0-9]*) ;; *) echo "not a disk: $D"; exit 2;; esac
diskutil info "$D" | grep -qE 'Removable Media:\s+Removable|Device Location:\s+External' || { echo "$D is not an external disk: refusing"; exit 2; }
diskutil unmountDisk "$D"
OUT="$HOME/Desktop/pi-sd-backup-$(date +%Y%m%d).img.gz"
R="${D/disk/rdisk}"
echo "imaging $R -> $OUT (about 5-10 minutes)"
sudo dd if="$R" bs=4m status=progress | gzip -1 > "$OUT"
gzip -t "$OUT" && echo "OK: $OUT ($(du -h "$OUT" | cut -f1)). Keep it, and label the spare card with the date."
