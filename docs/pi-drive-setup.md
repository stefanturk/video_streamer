# PI RECORD: setting up the Pi's recording drive

the owner runs every step here himself, on the Pi, when he is ready. Nothing in this file has been run. Steps 6 to 8 are tests to run only after you agree to them.

## How it works

- **PI RECORD** is a new portable SSD, formatted **exFAT** and named `PI RECORD`. The Pi records guests to it, and phones send their 4K files to it.
- **The 2TB stays Mac format.** The Pi never writes to it. Linux cannot safely write journaled HFS+, and the 2TB holds your only copy. Every partition on it is left alone, including its FAT32 audio partition. The iPad lists it as "Mac format: the Pi only reads it and never writes to it".
- **Where the Pi records, in this order:** PI RECORD, then a guest drive you approved, then the SD card (last resort, short shows only). The iPad always shows which drive is in use. It shows a pill at the top ("Recording to PI RECORD", or "PI RECORD missing: recording to the SD card (short shows only)") and the same line in Files. The Pi never switches drives without saying so, and every switch goes in the show log.
- **A guest's drive.** Nothing is written to a drive someone lends you until you choose **Use as is**, **Reformat to exFAT** or **Ignore** in Files. Reformat shows what will be erased (the top-level names only). It then asks you to type `ERASE <name>`, tick "I have the owner's permission", and give your PIN. Nothing is ever formatted by itself.
- **The mixer's 500GB USB stick stays in the mixer.** The Pi does not handle it.
- **A pulled cable mid-show** is an alarm on the iPad, not silence. Recording moves to the next drive, and comes back when the drive is back. Each part is its own numbered file (`guest-ab12.ts`, `guest-ab12-2.ts`, ...), so nothing is overwritten. A clip is written as `.ts.part` and renamed `.ts` when it ends. A `.part` left by a crash is renamed at the next start.

## 1. Format the new SSD (on the Mac)

Disk Utility > View > Show All Devices > select the **new SSD itself** (check its size and make: not the 2TB) > Erase:
- Name: `PI RECORD`
- Format: **ExFAT**
- Scheme: **GUID Partition Map**

## 2. Plug it into the Pi

Use a blue USB 3 port, directly (not through the camera hub). Then check that the Pi sees it:

    lsblk -f

You should see a partition with `exfat` and `PI RECORD`.

## 3. Copy the new code to the Pi (from the Mac)

    tools/pi_install.sh --no-start

This copies the code, including `tools/pi_drive.sh`. It leaves the service stopped.

## 4. The fstab line, the folders and the sudoers line (on the Pi)

First look. This changes nothing:

    ~/video_streamer/tools/pi_drive.sh setup

It prints:
- the fstab line, by UUID: `UUID=<uuid> /mnt/vs/pirecord exfat nofail,noatime,uid=1000,gid=1000,umask=0022,x-systemd.device-timeout=10s 0 0`. `nofail` and the 10 s timeout mean the Pi still boots normally without the drive.
- the folders: `/mnt/vs/pirecord` (PI RECORD), `/mnt/vs/guest` (a lent drive you approved), `/mnt/vs/preview` (a read-only look inside before you decide).
- the sudoers line. It lets host.local run only this one tool as root, and only its `mount`, `umount`, `check` and `format` commands: `stefan ALL=(root) NOPASSWD: /usr/local/sbin/vs-pi-drive mount *, ... umount *, ... check *, ... format *`.

If it looks right, write it:

    sudo ~/video_streamer/tools/pi_drive.sh setup --apply

This does five things:
1. Backs up fstab to `/etc/fstab.vs-drive-backup`, then adds the line (only if there is no PI RECORD line yet).
2. Makes the folders.
3. Installs a root-owned copy of the tool as `/usr/local/sbin/vs-pi-drive`. sudo runs that copy, not the one in your home folder, so editing `~/video_streamer` can never gain root.
4. Writes `/etc/sudoers.d/vs-pi-drive`, checked by `visudo -c` before it goes in.
5. Mounts PI RECORD.

Check:

    findmnt /mnt/vs/pirecord
    sudo -n /usr/local/sbin/vs-pi-drive check

`check` prints JSON: the file system type, whether it is read-only, and free GB. It runs a read-only `fsck.exfat -n` when the drive is unmounted. If `fsck.exfat` is missing, run `sudo apt install exfatprogs`.

## 5. Start host.local with the drive manager (from the Mac)

    tools/pi_install.sh --sd-storage --drives

This adds two storage helpers: port 9301 for PI RECORD and port 9302 for a lent drive. It keeps the SD-card helper as the last resort, and starts vsapp with `--drives`. Open host.local on the iPad. The pill at the top should say **Recording to PI RECORD** in green.

## 6. Sustained-write test, 30 GB (only after you agree)

This shows whether the SSD keeps its speed once its fast cache is full, and whether the USB port stays up. No show running. It takes a few minutes:

    dd if=/dev/zero of=/mnt/vs/pirecord/vs-writetest.bin bs=8M count=3840 oflag=direct status=progress
    sync; rm /mnt/vs/pirecord/vs-writetest.bin
    dmesg | grep -iE 'usb .*reset|I/O error|under-voltage' | tail; vcgencmd get_throttled

What good looks like: 100 MB/s or more all the way to the end, and no resets or under-voltage. A show needs about 1 MB/s per guest camera.

## 7. Pull-plug test (only after you agree)

1. Start a show in **Record** with one guest filming (the /film page on a phone).
2. Pull PI RECORD out. Within about 10 s the pill turns amber: "PI RECORD missing: recording to the SD card (short shows only)".
3. Wait a minute, then plug it back in. Within about 15 s the pill is green again.
4. Stop the show, then check:

       ls /mnt/vs/pirecord/video_streamer/guests/<show>/  ~/vs_store/guests/<show>/

   You should see `guest-xxxx.ts` and `guest-xxxx-3.ts` on PI RECORD, `guest-xxxx-2.ts` on the SD card, and no `.part` files once the show has stopped.

5. A pulled drive can leave exFAT marked dirty. Check it read-only:

       sudo -n /usr/local/sbin/vs-pi-drive umount
       sudo fsck.exfat -n /dev/sdX1        # the device lsblk -f shows for PI RECORD
       sudo -n /usr/local/sbin/vs-pi-drive mount <UUID>

   Only if it reports errors, and you agree: `sudo fsck.exfat -y /dev/sdX1` while it is unmounted.

## 8. Boot without the drive (only after you agree)

Do the safe power-down first. Take PI RECORD out and power up. Expected:
- The Pi boots without a long wait (at most about 10 s extra, from `x-systemd.device-timeout=10s`). Check with `systemd-analyze blame | head` and `systemctl --failed`.
- host.local runs, and the pill says "PI RECORD missing: recording to the SD card (short shows only)".
- Plug PI RECORD in. host.local mounts it by itself within a minute, and the pill turns green.

## A guest's drive

Plug it in and open Files. A card shows its name, format, free space and what is on it, with **Use as is / Reformat to exFAT… / Ignore**:
- **Use as is:** it is mounted at `/mnt/vs/guest`, and the Pi records there when PI RECORD is missing. The approval is kept by the drive's UUID, so it is remembered next time.
- **Reformat to exFAT…** lists what will be erased, asks for the new name, `ERASE <name>` typed exactly (good for 5 minutes), the owner's-permission tick and your PIN. The SD card, the system disk, Mac drives, write-protected drives and PI RECORD while in use are always refused. The tool checks this again itself, against the drive's own UUID.
- **Ignore:** the Pi leaves it alone, and stops using it if it was.

## Undo

    sudo cp /etc/fstab.vs-drive-backup /etc/fstab
    sudo rm /etc/sudoers.d/vs-pi-drive /usr/local/sbin/vs-pi-drive
    tools/pi_install.sh --sd-storage        # from the Mac: vsapp without --drives
