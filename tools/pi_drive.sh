#!/bin/bash
# The Pi's recording drives: PI RECORD (a dedicated exFAT SSD, mounted by UUID with nofail) and drives lent by a guest.
# RUNS ON THE PI. the Video Streamer server calls it through sudo (one sudoers line, installed by `setup --apply`); the owner can run it by hand.
# It never touches the SD card, the drive the Pi boots from, a Mac-format drive (the 2TB) or anything that is not on USB.
#
#   pi_drive.sh setup [--apply] [--user stefan]   print the fstab line for PI RECORD, the mkdir/mount commands and the sudoers line;
#                                                 --apply (the owner, as root) writes them: fstab backed up first, sudoers checked by visudo
#   pi_drive.sh check [UUID|MOUNTPOINT]           JSON: fs type, read-only or not, free GB, a read-only fsck.exfat -n (unmounted only)
#   pi_drive.sh mount UUID [--ro]                 PI RECORD -> /mnt/vs/pirecord, a lent drive -> /mnt/vs/guest, --ro -> /mnt/vs/preview
#   pi_drive.sh umount [UUID|MOUNTPOINT]          safe eject: sync, unmount (only under /mnt/vs), then "safe to unplug"
#   pi_drive.sh format DEVICE --label NAME --confirm ERASE:<UUID>
#                                                 mkfs.exfat, only for a USB drive that is not the system disk, not the SD card,
#                                                 not a Mac drive, not mounted anywhere but /mnt/vs, with a label given outright and
#                                                 the confirmation the app makes from the drive's own UUID (checked again here)
#   --dry-run (anywhere)                          print what it would do, change nothing
#
# The last line of every run is one line of JSON for the Video Streamer server: {"ok": true, ...} or {"ok": false, "error": "..."}.
# Tests: VS_FIXTURE_DIR=<dir> answers every question about the Pi from files in <dir> and always means --dry-run
# (sudo drops the environment, so this cannot be used to fool a real run).
set -euo pipefail
export PATH="/usr/local/sbin:/usr/sbin:/sbin:$PATH"   # blkid, mkfs.exfat, fsck.exfat live in sbin: a plain `setup` look as stefan must find them too

MNT_ROOT=/mnt/vs
PI_MNT=$MNT_ROOT/pirecord
GUEST_MNT=$MNT_ROOT/guest
PREVIEW_MNT=$MNT_ROOT/preview
TOOL_DEST=/usr/local/sbin/vs-pi-drive
SUDOERS=/etc/sudoers.d/vs-pi-drive

DRY=0; APPLY=0; RO=0; LABEL=""; CONFIRM=""; VS_USER="${SUDO_USER:-stefan}"
ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1;;
        --apply) APPLY=1;;
        --ro) RO=1;;
        --label) LABEL="${2-}"; [ $# -ge 2 ] && shift;;
        --confirm) CONFIRM="${2-}"; [ $# -ge 2 ] && shift;;
        --user) VS_USER="${2-}"; [ $# -ge 2 ] && shift;;
        *) ARGS+=("$1");;
    esac
    shift
done
[ -n "${VS_FIXTURE_DIR:-}" ] && DRY=1
CMD="${ARGS[0]:-}"
ARG1="${ARGS[1]:-}"

jstr() { local s=${1//\\/\\\\}; s=${s//\"/\\\"}; s=${s//$'\n'/ }; printf '"%s"' "$s"; }
fail() { echo "refused: $1" >&2; printf '{"ok": false, "error": %s}\n' "$(jstr "$1")"; exit 3; }
WOULD=()
run() {   # run a command, or with --dry-run just say it
    if [ "$DRY" = 1 ]; then WOULD+=("$*"); echo "would run: $*"; else "$@"; fi
}
would_json() { local out="" w; for w in "${WOULD[@]+"${WOULD[@]}"}"; do out="$out${out:+, }$(jstr "$w")"; done; printf '[%s]' "$out"; }
need_root() { [ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || fail "run it with sudo (or add --dry-run to see what it would do)"; }

# --- every question about the Pi goes through q, so the tests can answer them --------------------------------------------------------
q() {
    local name=$1; shift
    if [ -n "${VS_FIXTURE_DIR:-}" ]; then
        local f="$VS_FIXTURE_DIR/$name"
        [ $# -gt 0 ] && f="$f.$(printf '%s' "$*" | tr -c 'A-Za-z0-9_-' '_')"
        [ -f "$f" ] && cat "$f"
        return 0
    fi
    case "$name" in
        devinfo) lsblk -Pdno NAME,PKNAME,TYPE,TRAN,RM,RO,FSTYPE,LABEL,UUID "$1" 2>/dev/null || true;;
        diskinfo) lsblk -Pdno NAME,TRAN,RM "/dev/$1" 2>/dev/null || true;;
        diskfs) lsblk -rno FSTYPE "/dev/$1" 2>/dev/null || true;;
        src) findmnt -no SOURCE "$1" 2>/dev/null || true;;
        mounted) findmnt -rno TARGET -S "$1" 2>/dev/null || true;;
        byuuid) blkid -U "$1" 2>/dev/null || true;;
        bylabel) blkid -t "LABEL=$1" -o device 2>/dev/null || true;;
        uuidof) blkid -s UUID -o value "$1" 2>/dev/null || true;;
        opts) findmnt -no OPTIONS "$1" 2>/dev/null || true;;
        fstypeat) findmnt -no FSTYPE "$1" 2>/dev/null || true;;
        srcat) findmnt -no SOURCE "$1" 2>/dev/null || true;;
        avail) df -B1 --output=avail "$1" 2>/dev/null | tail -1 || true;;
        fsck) fsck.exfat -n "$1" 2>&1 || true;;
        isblock) [ -b "$1" ] && echo yes || true;;
        uid) id -u "$1" 2>/dev/null || true;;
        gid) id -g "$1" 2>/dev/null || true;;
    esac
}
field() {   # field KEY 'NAME="sda1" PKNAME="sda" ...'
    local re="(^| )$1=\"([^\"]*)\""
    if [[ $2 =~ $re ]]; then printf '%s' "${BASH_REMATCH[2]}"; fi
}
disk_of() { local i; i="$(q devinfo "$1")"; local pk; pk="$(field PKNAME "$i")"; [ -n "$pk" ] && echo "$pk" || field NAME "$i"; }

# Why this device must never be written ('' = none of the hard refusals apply)
never_reason() {
    local dev=$1 info disk m
    info="$(q devinfo "$dev")"
    [ -n "$info" ] || { echo "no such drive: $dev"; return; }
    disk="$(disk_of "$dev")"
    case "$disk" in mmcblk*) echo "that is the SD card"; return;; esac
    for m in / /boot /boot/firmware; do
        local s; s="$(q src "$m")"
        [ -n "$s" ] || continue
        if [ "$s" = "$dev" ] || [ "$(disk_of "$s")" = "$disk" ]; then echo "that is the system disk (it holds $m)"; return; fi
    done
    local di; di="$(q diskinfo "$disk")"
    if [ "$(field TRAN "$di")" != usb ] && [ "$(field RM "$di")" != 1 ]; then echo "not a USB or removable drive"; return; fi
    if q diskfs "$disk" | grep -qiE '^(hfsplus|hfs|apfs)$'; then echo "that drive is Mac format: the Pi never writes to it"; return; fi
    echo ""
}

owner_opts() {
    local fs=$1 u g; u="$(q uid "$VS_USER")"; g="$(q gid "$VS_USER")"; u=${u:-1000}; g=${g:-1000}
    case "$fs" in
        exfat|vfat) echo "nofail,noatime,uid=$u,gid=$g,umask=0022";;
        ntfs|ntfs3) echo "nofail,noatime,uid=$u,gid=$g,umask=0022";;
        *) echo "nofail,noatime";;
    esac
}

# --- subcommands ----------------------------------------------------------------------------------------------------------------------
cmd_setup() {
    local dev uuid fs line
    dev="$(q bylabel "PI RECORD" | head -1)"; [ -n "$dev" ] || dev="$(q bylabel "PI_RECORD" | head -1)"
    [ -n "$dev" ] || fail "no drive labelled PI RECORD is plugged in (format the new SSD as exFAT named PI RECORD first)"
    local why; why="$(never_reason "$dev")"; [ -z "$why" ] || fail "$dev: $why"
    uuid="$(q uuidof "$dev")"; fs="$(field FSTYPE "$(q devinfo "$dev")")"
    [ "$fs" = exfat ] || fail "PI RECORD is $fs, not exFAT"
    line="UUID=$uuid $PI_MNT exfat $(owner_opts exfat),x-systemd.device-timeout=10s 0 0"
    local sudo_line="$VS_USER ALL=(root) NOPASSWD: $TOOL_DEST mount *, $TOOL_DEST umount *, $TOOL_DEST check *, $TOOL_DEST format *"
    echo "PI RECORD is $dev (UUID $uuid)."
    echo "fstab line:     $line"
    echo "folders:        mkdir -p $PI_MNT $GUEST_MNT $PREVIEW_MNT"
    echo "mount:          mount $PI_MNT"
    echo "tool for sudo:  install -o root -g root -m 0755 $(cd "$(dirname "$0")" && pwd)/pi_drive.sh $TOOL_DEST"
    echo "sudoers ($SUDOERS, 0440): $sudo_line"
    if [ "$APPLY" = 1 ]; then
        need_root
        run sh -c "[ -e /etc/fstab.vs-drive-backup ] || cp /etc/fstab /etc/fstab.vs-drive-backup"
        if [ "$DRY" = 1 ] || ! grep -qE "UUID=$uuid|[[:space:]]$PI_MNT[[:space:]]" /etc/fstab; then
            run sh -c "printf '%s\n' '$line' >> /etc/fstab"
        else
            echo "fstab already has a line for PI RECORD: left alone"
        fi
        run mkdir -p "$PI_MNT" "$GUEST_MNT" "$PREVIEW_MNT"
        run install -o root -g root -m 0755 "$(cd "$(dirname "$0")" && pwd)/pi_drive.sh" "$TOOL_DEST"
        run sh -c "printf '%s\n' '$sudo_line' > $SUDOERS.new && chmod 0440 $SUDOERS.new && visudo -cf $SUDOERS.new && mv $SUDOERS.new $SUDOERS"
        run systemctl daemon-reload
        run mount "$PI_MNT"
    else
        echo "Nothing changed. Run it again with --apply (as root) to write these."
    fi
    printf '{"ok": true, "uuid": %s, "fstab": %s, "sudoers": %s, "applied": %s, "would": %s}\n' \
        "$(jstr "$uuid")" "$(jstr "$line")" "$(jstr "$sudo_line")" "$([ "$APPLY" = 1 ] && [ "$DRY" = 0 ] && echo true || echo false)" "$(would_json)"
}

resolve_mp() {   # UUID or mount point -> mount point (default PI RECORD's)
    local a=${1:-$PI_MNT}
    case "$a" in
        /*) echo "$a";;
        *) local d; d="$(q byuuid "$a")"; [ -n "$d" ] && q mounted "$d" | head -1;;
    esac
}

cmd_check() {
    local mp dev fs opts ro=false avail free fsck="skipped (mounted: unmount it for a full check)"
    mp="$(resolve_mp "$ARG1")"
    if [ -z "$mp" ] || [ -z "$(q srcat "$mp")" ]; then
        dev=""; case "$ARG1" in /*|"") ;; *) dev="$(q byuuid "$ARG1")";; esac
        [ -n "$dev" ] || fail "nothing mounted at ${mp:-$ARG1}"
        fs="$(field FSTYPE "$(q devinfo "$dev")")"
        fsck="$(q fsck "$dev" | tail -3 | tr '\n' ' ')"
        printf '{"ok": true, "mounted": false, "device": %s, "fstype": %s, "fsck": %s}\n' "$(jstr "$dev")" "$(jstr "$fs")" "$(jstr "$fsck")"
        return
    fi
    dev="$(q srcat "$mp")"; fs="$(q fstypeat "$mp")"; opts="$(q opts "$mp")"
    case ",$opts," in *,ro,*) ro=true;; esac
    avail="$(q avail "$mp" | tr -dc 0-9)"; avail=${avail:-0}
    free="$(awk -v b="$avail" 'BEGIN{printf "%.1f", b/1e9}')"
    printf '{"ok": true, "mounted": true, "mountpoint": %s, "device": %s, "fstype": %s, "read_only": %s, "free_gb": %s, "fsck": %s}\n' \
        "$(jstr "$mp")" "$(jstr "$dev")" "$(jstr "$fs")" "$ro" "$free" "$(jstr "$fsck")"
}

cmd_mount() {
    [ -n "$ARG1" ] || fail "which drive? give its UUID"
    local dev info fs label target opts cur
    dev="$(q byuuid "$ARG1")"; [ -n "$dev" ] || fail "no drive with UUID $ARG1 is plugged in"
    local why; why="$(never_reason "$dev")"; [ -z "$why" ] || fail "$dev: $why"
    info="$(q devinfo "$dev")"; fs="$(field FSTYPE "$info")"; label="$(field LABEL "$info")"
    [ -n "$fs" ] || fail "$dev has no filesystem"
    if [ "$RO" = 1 ]; then target=$PREVIEW_MNT
    elif { [ "$label" = "PI RECORD" ] || [ "$label" = "PI_RECORD" ]; } && [ "$fs" = exfat ]; then target=$PI_MNT
    else target=$GUEST_MNT; fi
    cur="$(q mounted "$dev" | head -1)"
    if [ -n "$cur" ]; then
        printf '{"ok": true, "mountpoint": %s, "already": true}\n' "$(jstr "$cur")"; return
    fi
    local occ stale=0; occ="$(q srcat "$target")"
    if [ -n "$occ" ]; then
        [ -z "$(q isblock "$occ")" ] || fail "another drive is already mounted at $target"
        stale=1                                            # a pulled drive's mount, still there although its device is gone
    fi
    opts="$(owner_opts "$fs")"
    [ "$RO" = 1 ] && opts="ro,$opts" && case "$fs" in ext3|ext4) opts="$opts,noload";; esac
    need_root
    [ "$stale" = 0 ] || run umount -l "$target"
    run mkdir -p "$target"
    if [ "$target" = "$PI_MNT" ] && [ "$DRY" = 0 ] && grep -qE "[[:space:]]$PI_MNT[[:space:]]" /etc/fstab; then
        run mount "$PI_MNT"                                # its fstab line
    else
        run mount -o "$opts" "$dev" "$target"
    fi
    printf '{"ok": true, "mountpoint": %s, "device": %s, "read_only": %s, "would": %s}\n' "$(jstr "$target")" "$(jstr "$dev")" \
        "$([ "$RO" = 1 ] && echo true || echo false)" "$(would_json)"
}

cmd_umount() {
    local mp; mp="$(resolve_mp "$ARG1")"
    [ -n "$mp" ] || fail "that drive is not mounted"
    case "$mp" in "$MNT_ROOT"/*) ;; *) fail "only drives under $MNT_ROOT are ejected here (not $mp)";; esac
    [ -n "$(q srcat "$mp")" ] || { printf '{"ok": true, "mountpoint": %s, "safe_to_unplug": true, "already": true}\n' "$(jstr "$mp")"; return; }
    need_root
    run sync
    run umount "$mp"
    printf '{"ok": true, "mountpoint": %s, "safe_to_unplug": %s, "would": %s}\n' "$(jstr "$mp")" "$([ "$DRY" = 0 ] && echo true || echo false)" "$(would_json)"
}

cmd_format() {
    local dev=$ARG1
    [ -n "$dev" ] || fail "which device? e.g. /dev/sdb1"
    [ -n "$LABEL" ] || fail "give the new name with --label (it is never chosen for you)"
    [[ $LABEL =~ ^[A-Za-z0-9\ _-]{1,11}$ ]] || fail "the name must be 1 to 11 letters, digits, spaces, - or _"
    [ -n "$(q isblock "$dev")" ] || fail "$dev is not a block device"
    local why; why="$(never_reason "$dev")"; [ -z "$why" ] || fail "$dev: $why"
    [ "$(field RO "$(q devinfo "$dev")")" != 1 ] || fail "$dev is read-only (write-protected)"
    local uuid want; uuid="$(q uuidof "$dev")"
    want="ERASE:${uuid:-$(basename "$dev")}"
    [ "$CONFIRM" = "$want" ] || fail "the confirmation does not match this drive (it must come from the app, for this drive's UUID)"
    local m mounted_here=()
    while IFS= read -r m; do
        [ -n "$m" ] || continue
        case "$m" in "$MNT_ROOT"/*) mounted_here+=("$m");; *) fail "$dev is mounted at $m: not ours to erase";; esac
    done < <(q mounted "$dev")
    need_root
    for m in "${mounted_here[@]+"${mounted_here[@]}"}"; do run sync; run umount "$m"; done
    run mkfs.exfat -L "$LABEL" "$dev"
    local new=""
    if [ "$DRY" = 0 ]; then
        udevadm settle 2>/dev/null || true
        new="$(q uuidof "$dev")"
    fi
    printf '{"ok": true, "device": %s, "label": %s, "uuid": %s, "dry_run": %s, "would": %s}\n' "$(jstr "$dev")" "$(jstr "$LABEL")" "$(jstr "$new")" \
        "$([ "$DRY" = 1 ] && echo true || echo false)" "$(would_json)"
}

case "$CMD" in
    setup) cmd_setup;;
    check) cmd_check;;
    mount) cmd_mount;;
    umount) cmd_umount;;
    format) cmd_format;;
    *) echo "usage: $0 setup [--apply] | check [UUID|MOUNTPOINT] | mount UUID [--ro] | umount [UUID|MOUNTPOINT] | format DEVICE --label NAME --confirm TOKEN  [--dry-run]" >&2
       printf '{"ok": false, "error": "unknown command"}\n'; exit 2;;
esac
