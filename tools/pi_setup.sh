#!/bin/bash
# Set up a Raspberry Pi for video_streamer and stage_lighting with one command, run from a Mac.
# The Pi should be freshly imaged with Raspberry Pi OS (Bookworm, 64-bit) using Raspberry Pi Imager, with the
# hostname, user, password and SSH set in the Imager. Everything else is done here, over SSH. Safe to run again:
# each step looks first and only changes what differs. It never reboots the Pi, never formats a drive, and never
# prints a password.
#
#   tools/pi_setup.sh --user USER --address HOST [options]
#
# Needed:
#   --user NAME            the login made in Raspberry Pi Imager (needs passwordless sudo, which the Imager gives it)
#   --address HOST         the Pi's address or name, e.g. 192.168.1.50 or mypi.local
# Which apps (default both):
#   --apps video,lights    or just "video" or just "lights"
# Names and Wi-Fi:
#   --hostname NAME        the Pi's name on the network (NAME.local, announced by avahi). Default: leave as it is
#   --wifi-country CC      two-letter Wi-Fi country (e.g. US, GB, DE). Needed once before the Pi's radio is used
#   --hotspot SSID         the Pi's own Wi-Fi for phones (password from $PI_HOTSPOT_PASSWORD, else asked; 8+ characters)
#   --hotspot-band a|bg    a = 5 GHz (default, less crowded), bg = 2.4 GHz (reaches further, older phones)
#   --join-wifi SSID       join a venue or house Wi-Fi (password from $PI_WIFI_PASSWORD, else asked). Tried before the
#                          hotspot: when that Wi-Fi is in range the Pi joins it, otherwise it runs its own hotspot
#   --wifi-route auto|yes|no  may the joined Wi-Fi carry the Pi's internet? auto (default) = only if the Pi has no wired route
# Journal (the system log):
#   --journal auto|persistent|volatile|leave
#                          auto (default): persistent (kept on the card, 300 MB cap) when the lights are installed, so a
#                          show's logs survive the power-off; volatile (RAM, 30 MB) for video only, to spare the card
# Optional, specific to a rig (all off unless asked):
#   --mixer HOST[:PORT]    forward Wi-Fi port 8200 to a mixer's own web page on the wired side (e.g. 10.0.0.20:80)
#   --drive                set up a recording drive labelled exactly "PI RECORD" (exFAT, plugged in now): fstab by UUID,
#                          /mnt/vs/*, the root-owned drive tool and its sudoers line (tools/pi_drive.sh setup --apply)
#   --multitrack           also record the mixer's channels from the lights' tap (UDP 9411)
#   --firewall             filter the Wi-Fi side only (tools/pi_nftables.conf). SSH is closed on Wi-Fi by it, so it is
#                          refused when this SSH session itself arrives over Wi-Fi
#   --cloudflared          install cloudflared (a public door needs your own Cloudflare account: see the last lines printed)
#   --no-sd-storage        do not record onto the SD card when no drive is there
#   --no-harden            skip noatime on / and /boot and fsck.repair=yes at boot
#   --no-port-80           the control room stays on :9200 only (for a Pi where another web server, e.g. nginx, owns port 80)
# How it runs:
#   --dry-run              look at the Pi and print every change it would make; changes nothing, sends no code
#   --only STEP[,STEP]     run only these steps: packages, system, wifi, journal, code, units, drive, firewall, cloudflared
#                          (e.g. at a new venue: --only wifi --join-wifi "Venue WiFi")
#   --no-code              do not send the program code (same as leaving "code" out of --only)
#   --ssh-via CMD          run the Pi's commands through CMD (a script that takes the remote command as its arguments,
#                          like a jump-host wrapper). Only with --dry-run or --no-code: code is sent with scp
#   --yes                  do not ask before changing the Pi
#
# Examples:
#   tools/pi_setup.sh --user alex --address raspberrypi.local --dry-run
#   tools/pi_setup.sh --user alex --address raspberrypi.local --hostname showpi --wifi-country GB --hotspot ShowCam
#   tools/pi_setup.sh --user alex --address showpi.local --only wifi --join-wifi "Venue WiFi"
#
# Not done here (on purpose): router configuration, a reserved wired address (set that on your router), reboots,
# formatting a drive (the app's Files page does that, with a typed confirmation), the Cloudflare login.
set -euo pipefail

# ---------------------------------------------------------------------------------------------------------------------
# Options (parsed the same way on the Mac and, with --on-pi, on the Pi)
# ---------------------------------------------------------------------------------------------------------------------
PI_USER=""; ADDRESS=""; APPS="video,lights"; NEW_HOSTNAME=""; COUNTRY=""
HOTSPOT=""; HOTSPOT_BAND="a"; JOIN=""; WIFI_ROUTE="auto"; JOURNAL="auto"
MIXER=""; DRIVE=0; MULTITRACK=0; FIREWALL=0; CLOUDFLARED=0; SD_STORAGE=1; HARDEN=1
PORT80=1; DRY=0; ONLY=""; NO_CODE=0; SSH_VIA=""; YES=0; ON_PI=0; SECRETS_ON_STDIN=0
VIDEO_SHA=""; LIGHTS_SHA=""; HEAVY_SHA=""; VIDEO_TGZ_SHA=""; LIGHTS_TGZ_SHA=""

die() { echo "pi_setup: $*" >&2; exit 2; }
need_arg() { [ $# -ge 2 ] && [ -n "$2" ] || die "$1 needs a value"; }
while [ $# -gt 0 ]; do
    case "$1" in
        --user) need_arg "$@"; PI_USER="$2"; shift;;
        --address) need_arg "$@"; ADDRESS="$2"; shift;;
        --apps) need_arg "$@"; APPS="$2"; shift;;
        --hostname) need_arg "$@"; NEW_HOSTNAME="$2"; shift;;
        --wifi-country) need_arg "$@"; COUNTRY="$2"; shift;;
        --hotspot) need_arg "$@"; HOTSPOT="$2"; shift;;
        --hotspot-band) need_arg "$@"; HOTSPOT_BAND="$2"; shift;;
        --join-wifi) need_arg "$@"; JOIN="$2"; shift;;
        --wifi-route) need_arg "$@"; WIFI_ROUTE="$2"; shift;;
        --journal) need_arg "$@"; JOURNAL="$2"; shift;;
        --mixer) need_arg "$@"; MIXER="$2"; shift;;
        --drive) DRIVE=1;;
        --multitrack) MULTITRACK=1;;
        --firewall) FIREWALL=1;;
        --cloudflared) CLOUDFLARED=1;;
        --no-sd-storage) SD_STORAGE=0;;
        --no-harden) HARDEN=0;;
        --no-port-80) PORT80=0;;
        --dry-run) DRY=1;;
        --only) need_arg "$@"; ONLY="$2"; shift;;
        --no-code) NO_CODE=1;;
        --ssh-via) need_arg "$@"; SSH_VIA="$2"; shift;;
        --yes) YES=1;;
        --on-pi) ON_PI=1;;
        --secrets-on-stdin) SECRETS_ON_STDIN=1;;
        --video-sha) need_arg "$@"; VIDEO_SHA="$2"; shift;;
        --lights-sha) need_arg "$@"; LIGHTS_SHA="$2"; shift;;
        --heavy-sha) need_arg "$@"; HEAVY_SHA="$2"; shift;;
        --video-tgz-sha) need_arg "$@"; VIDEO_TGZ_SHA="$2"; shift;;
        --lights-tgz-sha) need_arg "$@"; LIGHTS_TGZ_SHA="$2"; shift;;
        -h|--help) sed -n '2,53p' "$0"; exit 0;;
        *) die "unknown option $1 (see --help)";;
    esac
    shift
done

[ -n "$PI_USER" ] || die "--user is needed (the login you made in Raspberry Pi Imager)"
[[ "$PI_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "--user '$PI_USER' is not a valid Linux user name"
case ",$APPS," in *,video,*|*,lights,*) ;; *) die "--apps must be video, lights or video,lights";; esac
case "$APPS" in *[!a-z,]*) die "--apps must be video, lights or video,lights";; esac
case "$JOURNAL" in auto|persistent|volatile|leave) ;; *) die "--journal must be auto, persistent, volatile or leave";; esac
case "$WIFI_ROUTE" in auto|yes|no) ;; *) die "--wifi-route must be auto, yes or no";; esac
case "$HOTSPOT_BAND" in a|bg) ;; *) die "--hotspot-band must be a or bg";; esac
[ -z "$NEW_HOSTNAME" ] || [[ "$NEW_HOSTNAME" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "--hostname: letters, digits and - only (lower case)"
[ -z "$COUNTRY" ] || [[ "$COUNTRY" =~ ^[A-Z]{2}$ ]] || die "--wifi-country must be two capital letters, e.g. US"
[ -z "$MIXER" ] || [[ "$MIXER" =~ ^[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || die "--mixer must be HOST or HOST:PORT"
[ -z "$MIXER" ] || [[ "$MIXER" == *:* ]] || MIXER="$MIXER:80"
for s in ${ONLY//,/ }; do
    case "$s" in packages|system|wifi|journal|code|units|drive|firewall|cloudflared) ;; *) die "--only: unknown step $s";; esac
done
has_app() { case ",$APPS," in *",$1,"*) return 0;; esac; return 1; }
want() {  # want STEP: is this step part of this run?
    [ "$1" = code ] && [ "$NO_CODE" = 1 ] && return 1
    [ -z "$ONLY" ] && return 0
    case ",$ONLY," in *",$1,"*) return 0;; esac
    return 1
}

# =====================================================================================================================
# ON THE PI (the Mac sends this same file and runs it with --on-pi)
# =====================================================================================================================
if [ "$ON_PI" = 1 ]; then
U="$PI_USER"
H="$(getent passwd "$U" | cut -d: -f6 || true)"
WIFI_PSK=""; HOTSPOT_PSK=""
if [ "$SECRETS_ON_STDIN" = 1 ]; then
    while IFS='=' read -r k v; do
        case "$k" in
            WIFI_PSK) WIFI_PSK="$(printf '%s' "$v" | base64 -d)";;
            HOTSPOT_PSK) HOTSPOT_PSK="$(printf '%s' "$v" | base64 -d)";;
        esac
    done
fi
STAGE="/tmp/steezy_setup"          # where the Mac put the code packages
CHANGES=0; NOTES=()
say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
note() { NOTES+=("$*"); }
run()  {  # run a command, or with --dry-run just say it
    if [ "$DRY" = 1 ]; then printf '  would run:'; printf ' %q' "$@"; printf '\n'; else "$@"; fi
    CHANGES=$((CHANGES+1))
}
# put_file DEST MODE  (content on stdin): writes only when different; backs up an existing file once (DEST.steezy-bak)
PUT_CHANGED=0
put_file() {
    local dest=$1 mode=$2 tmp
    tmp="$(mktemp)"; cat > "$tmp"
    if sudo test -f "$dest" && sudo cmp -s "$tmp" "$dest"; then
        say "  unchanged: $dest"; PUT_CHANGED=0; rm -f "$tmp"; return 0
    fi
    PUT_CHANGED=1; CHANGES=$((CHANGES+1))
    if [ "$DRY" = 1 ]; then
        if sudo test -f "$dest"; then
            say "  would change: $dest"; sudo diff -u "$dest" "$tmp" | sed -n '3,40p' | sed 's/^/    /' || true
        else
            say "  would write: $dest"; sed 's/^/    | /' "$tmp"
        fi
        rm -f "$tmp"; return 0
    fi
    if sudo test -f "$dest" && ! sudo test -e "$dest.steezy-bak"; then sudo cp -p "$dest" "$dest.steezy-bak"; fi
    sudo mkdir -p "$(dirname "$dest")"
    sudo install -m "$mode" "$tmp" "$dest"; rm -f "$tmp"
    say "  wrote: $dest"
}
pkg_ok() { [ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" = 'install ok installed' ]; }
via_wlan() {  # does this SSH session come in over Wi-Fi? (then never take the Wi-Fi down or firewall it)
    local ip=${SSH_CONNECTION:-}; ip=${ip%% *}
    [ -n "$ip" ] || return 1
    case "$(ip -o route get "$ip" 2>/dev/null || true)" in *' dev wlan'*) return 0;; esac
    return 1
}

# ---- 0. look first (read-only) --------------------------------------------------------------------------------------
step "the Pi"
# shellcheck disable=SC1091
say "  $(tr -d '\0' 2>/dev/null < /proc/device-tree/model || uname -m), $(. /etc/os-release; echo "$PRETTY_NAME"), $(python3 --version 2>&1)"
[ "$(id -un)" = "$U" ] || die "logged in as $(id -un), but --user is $U"
[ -n "$H" ] && [ -d "$H" ] || die "no home folder for $U"
sudo -n true 2>/dev/null || die "$U needs passwordless sudo (Raspberry Pi Imager's user has it; or add /etc/sudoers.d/010_$U-nopasswd)"
[ "$(uname -m)" = aarch64 ] || die "this needs 64-bit Raspberry Pi OS (found $(uname -m)): MediaMTX and the tests assume arm64"
# shellcheck disable=SC1091
CODENAME="$(. /etc/os-release; echo "${VERSION_CODENAME:-}")"
[ "$CODENAME" = bookworm ] || note "OS is '$CODENAME', not bookworm: only bookworm has been tried"
# audioop (video + lights) and ossaudiodev (lights) were removed from Python in 3.13 (Trixie). Stop before installing anything.
python3 -c 'import sys; sys.exit(0 if sys.version_info < (3, 13) else 1)' \
    || die "Python $(python3 -c 'import platform; print(platform.python_version())') has no audioop/ossaudiodev: use a Bookworm (Python 3.11) image"
python3 -c 'import audioop' 2>/dev/null || die "python3 has no audioop module"
command -v nmcli >/dev/null || die "NetworkManager (nmcli) is missing: Bookworm images have it; this script needs it for Wi-Fi"
say "  user $U ($H), sudo ok, $(free -m | awk '/^Mem:/{print $2" MB RAM"}'), $(df -h / | awk 'NR==2{print $4" free on /"}')"
via_wlan && say "  (this SSH session comes in over Wi-Fi: the Wi-Fi will be saved, not restarted)"
# A Pi whose port 80 belongs to nginx (a front door by name) must not get --also-port 80: vsapp would crash-loop on it
if [ "$PORT80" = 1 ] && systemctl is-active -q nginx 2>/dev/null; then PORT80=0; say "  nginx is running here: port 80 stays with it"; fi
WIRED_ROUTE=0; case "$(ip route show default 2>/dev/null || true)" in *' dev eth'*) WIRED_ROUTE=1;; esac

# ---- 1. packages ----------------------------------------------------------------------------------------------------
if want packages; then
    step "packages"
    PKGS="avahi-daemon openssl curl rsync alsa-utils uhubctl network-manager dnsmasq-base"
    has_app video && PKGS="$PKGS ffmpeg mpv v4l-utils exfatprogs"
    has_app lights && PKGS="$PKGS python3-serial python3-numpy libportaudio2 python3-pip"
    [ "$FIREWALL" = 1 ] && PKGS="$PKGS nftables"
    MISSING=""
    for p in $PKGS; do pkg_ok "$p" || MISSING="$MISSING $p"; done
    if [ -n "$MISSING" ]; then
        say "  missing:$MISSING"
        run sudo apt-get update -q
        # shellcheck disable=SC2086
        run sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends $MISSING
    else
        say "  all there"
    fi
    # (output read whole first: grep -q in a pipe can cut ffmpeg off, and pipefail would call that a failure)
    if has_app video && command -v ffmpeg >/dev/null && ! grep -qx ' *srt' <<<"$(ffmpeg -hide_banner -protocols 2>/dev/null || true)"; then
        die "this ffmpeg has no SRT (the phones' video needs it): use Raspberry Pi OS's own ffmpeg package"
    fi
    if has_app lights; then
        # The mixer audio tap loads sounddevice when it opens. Bookworm has no python3-sounddevice package, so pip (system-wide,
        # the same as the rig: /usr/local/lib/python3.11/dist-packages).
        if python3 -c 'import sounddevice' 2>/dev/null; then say "  sounddevice: there"
        else run sudo pip3 install --break-system-packages -q 'sounddevice==0.5.6'; fi
    fi
fi

# ---- 2. system: groups, logind, hostname/avahi, hardening -----------------------------------------------------------
if want system; then
    step "user, name, card"
    for g in video render audio dialout; do   # HDMI/DRM, ALSA, and dialout for the USB DMX adapter (/dev/ttyUSB*)
        case " $(id -nG "$U") " in *" $g "*) ;; *) run sudo usermod -aG "$g" "$U";; esac
    done
    # logind would remove the user's shared memory and semaphores whenever the last SSH session closes (2026-11-16: it blanked the
    # iPad's program view). Takes effect at the next boot; nothing is restarted here.
    printf '[Login]\n# Keep the lights and video shared memory when an SSH session ends\nRemoveIPC=no\n' \
        | put_file /etc/systemd/logind.conf.d/10-keep-ipc.conf 644
    [ "$PUT_CHANGED" = 1 ] && note "logind RemoveIPC=no applies after the next reboot"
    if [ -n "$NEW_HOSTNAME" ] && [ "$(hostname)" != "$NEW_HOSTNAME" ]; then
        OLD="$(hostname)"
        run sudo hostnamectl set-hostname "$NEW_HOSTNAME"
        if grep -qE '^127\.0\.1\.1[[:space:]]' /etc/hosts; then
            run sudo sed -i.steezy-bak -E "s/^127\.0\.1\.1[[:space:]].*/127.0.1.1\t$NEW_HOSTNAME/" /etc/hosts
        else
            run sudo sh -c "printf '127.0.1.1\t%s\n' '$NEW_HOSTNAME' >> /etc/hosts"
        fi
        run sudo systemctl restart avahi-daemon
        note "the Pi was $OLD.local, now $NEW_HOSTNAME.local"
    else
        say "  name: $(hostname).local"
    fi
    systemctl is-enabled avahi-daemon >/dev/null 2>&1 || run sudo systemctl enable --now avahi-daemon
    if [ "$HARDEN" = 1 ]; then
        # The same as tools/pi_harden.sh --apply, minus the journal (step "journal" below decides that)
        if grep -qE '^[^#].*[[:space:]]/[[:space:]]+ext4[[:space:]]+[^[:space:]]*noatime' /etc/fstab \
           && grep -qE '^[^#].*[[:space:]]/boot(/firmware)?[[:space:]]+vfat[[:space:]]+[^[:space:]]*noatime' /etc/fstab; then
            say "  noatime: already on / and /boot"
        else
            run sudo sh -c '[ -e /etc/fstab.vs-backup ] || cp /etc/fstab /etc/fstab.vs-backup'
            run sudo sed -i -E '/^[^#].*[[:space:]](\/|\/boot|\/boot\/firmware)[[:space:]]+(ext4|vfat)[[:space:]]/{/noatime/!s/(ext4|vfat)([[:space:]]+)([^[:space:]]+)/\1\2\3,noatime/;}' /etc/fstab
            note "noatime applies after the next reboot"
        fi
        CMD=/boot/firmware/cmdline.txt; [ -f "$CMD" ] || CMD=/boot/cmdline.txt
        if grep -q 'fsck.repair=yes' "$CMD"; then say "  fsck.repair: already on"
        else
            run sudo sh -c "[ -e $CMD.vs-backup ] || cp $CMD $CMD.vs-backup"
            run sudo sed -i '1 s/$/ fsck.repair=yes/' "$CMD"
        fi
    fi
fi

# ---- 3. Wi-Fi: country, the Pi's own hotspot, a venue Wi-Fi -----------------------------------------------------------
if want wifi; then
    step "Wi-Fi"
    CUR_COUNTRY="$(sudo raspi-config nonint get_wifi_country 2>/dev/null || true)"
    if [ -n "$COUNTRY" ] && [ "$COUNTRY" != "$CUR_COUNTRY" ]; then
        run sudo raspi-config nonint do_wifi_country "$COUNTRY"
    elif [ -z "$COUNTRY" ] && [ -z "$CUR_COUNTRY" ] && { [ -n "$HOTSPOT" ] || [ -n "$JOIN" ]; }; then
        die "the Pi has no Wi-Fi country yet: add --wifi-country CC (e.g. US, GB)"
    else
        say "  country: ${CUR_COUNTRY:-not set}"
    fi
    if [ -n "$HOTSPOT" ] || [ -n "$JOIN" ]; then
        case "$(rfkill list wifi 2>/dev/null || true)" in *'Soft blocked: yes'*) run sudo rfkill unblock wifi;; esac
        [ "$(nmcli radio wifi)" = enabled ] || run sudo nmcli radio wifi on
    fi
    # nm_profile NAME ARGS...: add the profile, or modify it in place if it exists (never delete-and-add: that would drop a live link)
    nm_profile() {
        local name=$1; shift
        if grep -qxF -- "$name" <<<"$(nmcli -t -f NAME connection show)"; then
            run sudo nmcli connection modify "$name" "$@"
        else
            run sudo nmcli connection add type wifi ifname wlan0 con-name "$name" "$@"
        fi
    }
    if [ -n "$HOTSPOT" ]; then
        [ "$DRY" = 1 ] && [ -z "$HOTSPOT_PSK" ] && HOTSPOT_PSK="dry-run-placeholder"
        [ "${#HOTSPOT_PSK}" -ge 8 ] || die "the hotspot password must be at least 8 characters"
        CH=36; [ "$HOTSPOT_BAND" = bg ] && CH=6
        # Broadcom (brcmfmac) access points need WPA2-CCMP spelled out, or phones fail to join. "shared" = NetworkManager gives
        # phones addresses (10.42.0.x) through its own dnsmasq. Priority 5: a joined Wi-Fi (priority 20) wins when in range.
        nm_profile steezy-hotspot ssid "$HOTSPOT" 802-11-wireless.mode ap 802-11-wireless.band "$HOTSPOT_BAND" \
            802-11-wireless.channel "$CH" 802-11-wireless.powersave 2 \
            wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.psk "$HOTSPOT_PSK" \
            ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled \
            connection.autoconnect yes connection.autoconnect-priority 5
        [ "$DRY" = 1 ] || say "  hotspot profile: steezy-hotspot (Wi-Fi name '$HOTSPOT', Pi at 10.42.0.1)"
    fi
    if [ -n "$JOIN" ]; then
        [ "$DRY" = 1 ] && [ -z "$WIFI_PSK" ] && WIFI_PSK="dry-run-placeholder"
        [ -n "$WIFI_PSK" ] || die "no password for '$JOIN' (set PI_WIFI_PASSWORD or type it when asked)"
        ROUTE="$WIFI_ROUTE"; [ "$ROUTE" = auto ] && { [ "$WIRED_ROUTE" = 1 ] && ROUTE=no || ROUTE=yes; }
        if [ "$ROUTE" = no ]; then NEVER=yes; V6=disabled; else NEVER=no; V6=auto; fi
        # Power save off: on the Pi's Broadcom radio it bunches packets and live video to Wi-Fi viewers stutters.
        nm_profile "$JOIN" ssid "$JOIN" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$WIFI_PSK" \
            ipv4.never-default "$NEVER" ipv6.method "$V6" 802-11-wireless.powersave 2 \
            connection.autoconnect yes connection.autoconnect-priority 20
        say "  '$JOIN': saved (internet over it: $ROUTE)"
    fi
    if [ -n "$HOTSPOT$JOIN" ]; then
        if via_wlan; then
            note "Wi-Fi profiles saved but not switched (this SSH session is on Wi-Fi); they take over at the next boot"
        else
            UP="steezy-hotspot"; [ -n "$JOIN" ] && UP="$JOIN"
            if [ "$DRY" = 1 ]; then say "  would bring up: $UP"
            elif [ -n "$JOIN" ]; then
                sudo nmcli --wait 30 connection up "$JOIN" ifname wlan0 >/dev/null 2>&1 \
                    || { note "'$JOIN' is not in range now"; [ -z "$HOTSPOT" ] || sudo nmcli --wait 20 connection up steezy-hotspot >/dev/null || true; }
            else
                sudo nmcli --wait 20 connection up steezy-hotspot >/dev/null || note "the hotspot did not start: check the Wi-Fi country and band"
            fi
            sleep 2; ip -br addr show wlan0 2>/dev/null | sed 's/^/  /' || true
        fi
    fi
fi

# ---- 4. journal -----------------------------------------------------------------------------------------------------
if want journal && [ "$JOURNAL" != leave ]; then
    step "journal"
    CHOICE="$JOURNAL"
    if [ "$CHOICE" = auto ]; then
        if has_app lights; then CHOICE=persistent; else CHOICE=volatile; fi
    fi
    OURS=/etc/systemd/journald.conf.d/steezy.conf
    # Older setups each wrote their own file (stage-lighting.conf persistent, vs-volatile.conf volatile). One file decides now;
    # an older file that disagrees is renamed to .off (kept, not deleted); one that agrees is left as it is.
    OTHER=""
    for f in /etc/systemd/journald.conf.d/*.conf; do
        [ -f "$f" ] && [ "$f" != "$OURS" ] && grep -qE '^Storage=' "$f" && OTHER="$OTHER $f"
    done
    AGREE=0
    for f in $OTHER; do
        if grep -qx "Storage=$CHOICE" "$f"; then AGREE=1; say "  $f already says $CHOICE: left alone"
        else run sudo mv "$f" "$f.off"; fi
    done
    if [ "$AGREE" = 0 ]; then
        if [ "$CHOICE" = persistent ]; then
            printf '[Journal]\n# Kept on the card so a show'"'"'s logs survive the power-off at the end of the night\nStorage=persistent\nSystemMaxUse=300M\n'
        else
            printf '[Journal]\n# In RAM: spares the SD card; logs are lost at power-off\nStorage=volatile\nRuntimeMaxUse=30M\n'
        fi | put_file "$OURS" 644
        [ "$PUT_CHANGED" = 1 ] && run sudo systemctl restart systemd-journald
    fi
    say "  journal: $CHOICE"
fi

# ---- 5. code (the Mac sent the packages to $STAGE) ------------------------------------------------------------------
VIDEO_CODE_CHANGED=0; LIGHTS_CODE_CHANGED=0
# install_pkg APP_DIR TGZ SHA ITEMS: unpack beside the app, compile-check, then swap each item in whole
install_pkg() {
    local app=$1 tgz=$2 sha=$3; shift 3
    local new="$app.setup-new"
    [ "$(sha256sum "$tgz" | cut -d' ' -f1)" = "$sha" ] || die "$tgz: checksum mismatch (nothing was changed)"
    rm -rf "$new"; mkdir -p "$new" "$app"
    tar xzf "$tgz" -C "$new"
    find "$new" -name '*.py' -print0 | xargs -0 -r python3 -m py_compile || die "$app: a file does not compile (nothing was changed)"
    find "$new" -name __pycache__ -prune -exec rm -rf {} +
    local d
    for d in "$@"; do
        [ -e "$new/$d" ] || continue
        mkdir -p "$app/$(dirname "$d")"
        rm -rf "$app/$d.old"; [ -e "$app/$d" ] && mv "$app/$d" "$app/$d.old"
        mv "$new/$d" "$app/$d"; rm -rf "$app/$d.old"
    done
    rm -rf "$new"
}
if want code; then
    step "code"
    if has_app lights; then
        if [ "$(cat "$H/stage_lighting/.setup_sha" 2>/dev/null)" = "$LIGHTS_SHA" ]; then say "  lights: unchanged"
        elif [ "$DRY" = 1 ]; then say "  would install the lights into $H/stage_lighting"; CHANGES=$((CHANGES+1)); LIGHTS_CODE_CHANGED=1
        else
            install_pkg "$H/stage_lighting" "$STAGE/lights.tgz" "$LIGHTS_TGZ_SHA" \
                run.py stage_lighting.py strip_worker.py ui24_audio.py audio_map.py parts ui scripts/router_syslog.py systemd
            echo "$LIGHTS_SHA" > "$H/stage_lighting/.setup_sha"; LIGHTS_CODE_CHANGED=1; CHANGES=$((CHANGES+1))
            say "  lights: installed in $H/stage_lighting"
        fi
        # The lights' /deploy endpoint needs a token; each Pi gets its own (never copied from another machine). Printed: the path only.
        SEC="$H/stage_lighting/secrets.local.json"
        if [ -f "$SEC" ] && python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get("deploy_auth_token") else 1)' "$SEC" 2>/dev/null; then
            say "  lights deploy token: there"
        elif [ "$DRY" = 1 ]; then say "  would create a deploy token in $SEC"; CHANGES=$((CHANGES+1))
        else
            mkdir -p "$H/stage_lighting"
            python3 - "$SEC" <<'PY'
import json, os, secrets, sys
p = sys.argv[1]
d = json.load(open(p)) if os.path.exists(p) else {}
d["deploy_auth_token"] = secrets.token_urlsafe(24)
fd = os.open(p + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(d, f, indent=2)
os.replace(p + ".new", p)
PY
            say "  lights deploy token: made ($SEC, only readable by $U)"; CHANGES=$((CHANGES+1))
        fi
    fi
    if has_app video; then
        if [ "$(cat "$H/video_streamer/.setup_sha" 2>/dev/null)" = "$VIDEO_SHA" ]; then say "  video: unchanged"
        elif [ "$DRY" = 1 ]; then say "  would install video_streamer into $H/video_streamer"; CHANGES=$((CHANGES+1)); VIDEO_CODE_CHANGED=1
        else
            mkdir -p "$H/video_streamer"
            # MediaMTX (115 MB) and the loop clips (66 MB) are only sent when they changed: keep the Pi's own copy otherwise
            if ! grep -q '^tools/mediamtx/bin/' <<<"$(tar tzf "$STAGE/video.tgz")" && [ -d "$H/video_streamer/tools/mediamtx/bin" ]; then
                KEEP_MTX="$(mktemp -d)"; cp -a "$H/video_streamer/tools/mediamtx/bin" "$KEEP_MTX/"
            else KEEP_MTX=""; fi
            install_pkg "$H/video_streamer" "$STAGE/video.tgz" "$VIDEO_TGZ_SHA" vsapp vsswitch tools assets
            if [ -n "$KEEP_MTX" ]; then mkdir -p "$H/video_streamer/tools/mediamtx"; rm -rf "$H/video_streamer/tools/mediamtx/bin"; mv "$KEEP_MTX/bin" "$H/video_streamer/tools/mediamtx/bin"; rm -rf "$KEEP_MTX"; fi
            if [ -n "$HEAVY_SHA" ]; then echo "$HEAVY_SHA" > "$H/video_streamer/.heavy_sha"; fi
            echo "$VIDEO_SHA" > "$H/video_streamer/.setup_sha"; VIDEO_CODE_CHANGED=1; CHANGES=$((CHANGES+1))
            say "  video: installed in $H/video_streamer"
        fi
    fi
    [ "$DRY" = 1 ] || rm -rf "$STAGE" 2>/dev/null || true
fi

# ---- 6. systemd units -----------------------------------------------------------------------------------------------
if want units; then
    step "services"
    CHANGED_UNITS=""
    unit() {  # unit NAME (content on stdin)
        put_file "/etc/systemd/system/$1.service" 644
        [ "$PUT_CHANGED" = 1 ] && CHANGED_UNITS="$CHANGED_UNITS $1"
        return 0
    }
    if has_app lights; then
        unit stage_lighting <<EOF
[Unit]
Description=Stage Lighting Controller
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$U
WorkingDirectory=$H/stage_lighting
ExecStart=/usr/bin/python3 -u $H/stage_lighting/run.py --strip-workers auto
Restart=always
RestartSec=5
# The journal, not a file: every line gets a timestamp, it rotates, and with
# journald-persistent.conf it survives a power-off. Read it with
#   journalctl -u stage_lighting --since "yesterday 18:00"
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
    fi
    if has_app video; then
        # Same flags, same order as the rig's unit (so a re-run there finds nothing to change)
        A="-u -m vsapp --port 9200"; [ "$PORT80" = 1 ] && A="$A --also-port 80"
        A="$A --srt-base 9100 --hdmi pi"; AFTER="network-online.target"
        has_app lights && { A="$A --lights http://127.0.0.1:9000/state"; AFTER="$AFTER stage_lighting.service"; }
        A="$A --hls-dir /run/video_lan/hls --webrtc-srt srt://127.0.0.1:8890 --tls-port 443"
        has_app lights && A="$A --show-audio 9410"
        X=""
        if [ "$SD_STORAGE" = 1 ]; then
            X="$X --store sd=http://127.0.0.1:9300,$H/vs_store/state/key --record-dir $H/vs_store/guests --record-allow-root --record-floor-gb 2"
            AFTER="$AFTER video_helper_sd.service"
        fi
        [ "$MULTITRACK" = 1 ] && X="$X --multitrack-port 9411"
        [ "$DRIVE" = 1 ] && X="$X --drives --store pirecord=http://127.0.0.1:9301,$H/vs_store/state_pirecord/key --store guest=http://127.0.0.1:9302,$H/vs_store/state_guest/key"
        unit video_streamer <<EOF
[Unit]
Description=Video Streamer (phones -> TVs switcher)
After=$AFTER
Wants=network-online.target

[Service]
User=$U
WorkingDirectory=$H/video_streamer
ExecStart=/usr/bin/python3 $A$X
Restart=always
RestartSec=3
# glibc gives each thread its own malloc arena; with ~32 threads that crept from 120 to 220+ MB in 12 min on the Pi.
# Two arenas held it flat at 95-130 MB over 15 min (2026-11-16). The cap is a backstop so the lights never starve.
Environment=MALLOC_ARENA_MAX=2
# The USB camera's reader runs a little ahead of the rest of the app (still below the lights): see vsswitch/run.py cam_nice_prefix.
Environment=VS_CAM_NICE=-3
# The program segments live in RAM here. Not /dev/shm: logind (RemoveIPC) wipes $U's /dev/shm files whenever his last ssh
# session closes, which left the iPad program view black (2026-11-16).
RuntimeDirectory=video_lan
MemoryMax=500M
MemorySwapMax=0
# The lights always win: lower CPU and IO priority than stage_lighting.
Nice=5
IOSchedulingClass=best-effort
IOSchedulingPriority=6
SupplementaryGroups=video render audio
$( [ "$PORT80" = 1 ] && echo "# Port 80 so a bare http://<the Pi> opens the control room." || echo "# Port 80 is left to another program on this Pi (--no-port-80); 443 still needs the capability.")
AmbientCapabilities=CAP_NET_BIND_SERVICE CAP_SYS_NICE

[Install]
WantedBy=multi-user.target
EOF
        if [ -x "$H/video_streamer/tools/mediamtx/bin/mediamtx" ] || { [ "$DRY" = 1 ] && [ "$VIDEO_CODE_CHANGED" = 1 ]; }; then
            M="$H/video_streamer/tools/mediamtx"
            unit video_mediamtx <<EOF
[Unit]
Description=Video Streamer WebRTC preview (MediaMTX)
After=network-online.target
Wants=network-online.target

[Service]
User=$U
WorkingDirectory=$M
# the config that runs = the repo's, plus Cloudflare relay servers when this Pi has a key (render_conf.py never fails: worst case it is a plain copy)
RuntimeDirectory=video_mediamtx
RuntimeDirectoryMode=0700
ExecStartPre=/bin/sh -c '/usr/bin/python3 $M/render_conf.py $M/mediamtx.yml /run/video_mediamtx/mediamtx.yml || cp $M/mediamtx.yml /run/video_mediamtx/mediamtx.yml'
ExecStart=$M/bin/mediamtx /run/video_mediamtx/mediamtx.yml
Restart=always
RestartSec=3
MemoryMax=200M
MemorySwapMax=0
# Live preview only: it yields to the app and the USB camera's recording (2026-12-01: it took a whole core while phones reconnected).
Nice=10

[Install]
WantedBy=multi-user.target
EOF
        else
            note "no MediaMTX on the Pi: the iPad preview uses HLS (run tools/fetch_mediamtx.sh on the Mac, then run this again)"
        fi
        helper() {  # helper NAME DEST STATE PORT FLOOR LABEL KIND DESCRIPTION
            unit "video_helper_$1" <<EOF
[Unit]
Description=Video Streamer storage helper ($8)
After=network-online.target

[Service]
User=$U
WorkingDirectory=$H/video_streamer
ExecStart=/usr/bin/python3 -u tools/mac_helper.py --dest $2 --state $3 --port $4 --floor-gb $5 --require-mount$( [ "$1" = sd ] && printf ' --allow-root') --label $(case "$6" in *' '*) printf "'%s'" "$6";; *) printf '%s' "$6";; esac) --kind $7
Restart=always
RestartSec=3
MemoryMax=200M
MemorySwapMax=0
Nice=5
IOSchedulingClass=best-effort
IOSchedulingPriority=6

[Install]
WantedBy=multi-user.target
EOF
        }
        if [ "$SD_STORAGE" = 1 ]; then
            [ "$DRY" = 1 ] || mkdir -p "$H/vs_store/phones" "$H/vs_store/guests" "$H/vs_store/state"
            helper sd "$H/vs_store/phones" "$H/vs_store/state" 9300 2 'Pi SD card' pi-sd 'SD card'
        fi
        if [ "$DRIVE" = 1 ]; then
            [ "$DRY" = 1 ] || mkdir -p "$H/vs_store/state_pirecord" "$H/vs_store/state_guest"
            helper pirecord /mnt/vs/pirecord/video_streamer/phones "$H/vs_store/state_pirecord" 9301 20 'PI RECORD' pi-record 'PI RECORD drive'
            helper guest /mnt/vs/guest/video_streamer/phones "$H/vs_store/state_guest" 9302 20 Guest pi-guest 'lent guest drive'
        fi
        if [ -n "$MIXER" ]; then
            unit video_mixer_relay <<EOF
[Unit]
Description=Mixer relay (Wi-Fi :8200 -> mixer $MIXER)
After=network-online.target
Wants=network-online.target

[Service]
User=$U
ExecStart=/usr/bin/python3 -u $H/video_streamer/tools/mixer_relay.py --listen 0.0.0.0:8200 --to $MIXER
Restart=always
RestartSec=3
MemoryMax=60M
Nice=5

[Install]
WantedBy=multi-user.target
EOF
        fi
        # Phones find the Pi by this announcement (_videostreamer._tcp on 9200), on any network
        if [ -f "$H/video_streamer/tools/pi_avahi_videostreamer.service" ]; then
            put_file /etc/avahi/services/videostreamer.service 644 < "$H/video_streamer/tools/pi_avahi_videostreamer.service"
        else
            say "  would install the avahi announcement once the code is there"
        fi
    fi
    # Units this script did not write this time (e.g. a mixer relay from before) are left as they are.
    [ -n "$CHANGED_UNITS" ] && run sudo systemctl daemon-reload
    # Start order: lights first (video reads the lights' state), then the helpers, MediaMTX, video.
    ORDER=""
    has_app lights && ORDER="stage_lighting"
    has_app video && ORDER="$ORDER video_helper_sd video_helper_pirecord video_helper_guest video_mediamtx video_mixer_relay video_streamer"
    for s in $ORDER; do
        [ -f "/etc/systemd/system/$s.service" ] || case " $CHANGED_UNITS " in *" $s "*) ;; *) continue;; esac
        case "$s" in
            stage_lighting) code=$LIGHTS_CODE_CHANGED;;
            video_helper_pirecord|video_helper_guest) [ "$DRIVE" = 1 ] || continue; code=$VIDEO_CODE_CHANGED;;
            video_helper_sd) [ "$SD_STORAGE" = 1 ] || continue; code=$VIDEO_CODE_CHANGED;;
            video_mixer_relay) [ -n "$MIXER" ] || continue; code=$VIDEO_CODE_CHANGED;;
            *) code=$VIDEO_CODE_CHANGED;;
        esac
        systemctl is-enabled "$s" >/dev/null 2>&1 || run sudo systemctl enable "$s"
        if case " $CHANGED_UNITS " in *" $s "*) true;; *) false;; esac || [ "$code" = 1 ] || ! systemctl is-active -q "$s"; then
            run sudo systemctl restart "$s"
        else
            say "  $s: running, nothing changed"
        fi
    done
fi

# ---- 7. drive -------------------------------------------------------------------------------------------------------
if want drive && [ "$DRIVE" = 1 ]; then
    step "recording drive (PI RECORD)"
    T="$H/video_streamer/tools/pi_drive.sh"
    if [ ! -f "$T" ]; then say "  would run pi_drive.sh setup --apply once the code is there"; CHANGES=$((CHANGES+1))
    elif [ "$DRY" = 1 ]; then bash "$T" setup --user "$U" | sed 's/^/  /' || true
    else sudo bash "$T" setup --apply --user "$U" | sed 's/^/  /'; CHANGES=$((CHANGES+1)); fi
fi

# ---- 8. firewall (Wi-Fi side only) ----------------------------------------------------------------------------------
if want firewall && [ "$FIREWALL" = 1 ]; then
    step "Wi-Fi firewall"
    via_wlan && die "this SSH session comes in over Wi-Fi, and the firewall closes SSH on Wi-Fi: run it over a cable"
    SRC="$H/video_streamer/tools/pi_nftables.conf"
    if [ ! -f "$SRC" ]; then say "  would install the firewall once the code is there"; CHANGES=$((CHANGES+1))
    else
        RULES="$(cat "$SRC")"
        # The hotspot gives phones addresses and names (DHCP 67, DNS 53); the repo's rules only expect a joined Wi-Fi
        if grep -qx steezy-hotspot <<<"$(nmcli -t -f NAME connection show)" || [ -n "$HOTSPOT" ]; then
            RULES="$(printf '%s\n' "$RULES" | sed '/iifname "wlan0" udp dport 68 accept/a\    iifname "wlan0" udp dport { 53, 67 } accept\n    iifname "wlan0" tcp dport 53 accept')"
        fi
        printf '%s\n' "$RULES" | put_file /etc/nftables.d/vs_wifi_guard.nft 644
        if [ "$DRY" = 0 ]; then
            sudo nft -c -f /etc/nftables.d/vs_wifi_guard.nft || die "nft rejected the rules (the file was written but not loaded)"
            sudo grep -q 'nftables.d' /etc/nftables.conf 2>/dev/null || echo 'include "/etc/nftables.d/*.nft"' | sudo tee -a /etc/nftables.conf >/dev/null
            sudo nft -c -f /etc/nftables.conf || die "/etc/nftables.conf rejected"
            [ "$PUT_CHANGED" = 1 ] && sudo nft -f /etc/nftables.d/vs_wifi_guard.nft
            systemctl is-enabled -q nftables || sudo systemctl enable nftables
        else
            sudo grep -q 'nftables.d' /etc/nftables.conf 2>/dev/null || say "  would add the include line to /etc/nftables.conf and enable nftables"
        fi
    fi
fi

# ---- 9. cloudflared -------------------------------------------------------------------------------------------------
if want cloudflared && [ "$CLOUDFLARED" = 1 ]; then
    step "cloudflared"
    if command -v cloudflared >/dev/null; then say "  installed: $(cloudflared --version 2>&1 | head -1)"
    elif [ -f "$H/video_streamer/tools/pi_tunnel.sh" ] && [ "$DRY" = 0 ]; then bash "$H/video_streamer/tools/pi_tunnel.sh" install; CHANGES=$((CHANGES+1))
    else say "  would install cloudflared (tools/pi_tunnel.sh install)"; CHANGES=$((CHANGES+1)); fi
    note "public door: on the Pi, with your own Cloudflare account and domain: STEEZY_HOST=live.example.com STEEZY_TUNNEL=mytunnel tools/pi_tunnel.sh login, then create, config, service"
fi

# ---- 10. check and report -------------------------------------------------------------------------------------------
step "result"
if [ "$DRY" = 0 ] && want units; then
    sleep 3
    for s in stage_lighting video_streamer video_mediamtx video_helper_sd video_helper_pirecord video_helper_guest video_mixer_relay; do
        [ -f "/etc/systemd/system/$s.service" ] && say "  $s: $(systemctl is-active "$s" 2>/dev/null || true)"
    done
    has_app lights && say "  lights page :9000 -> $(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:9000/state || echo none)"
    has_app video && say "  control room :9200 -> $(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:9200/ || echo none)"
fi
say "  the Pi: $(hostname).local  $(hostname -I 2>/dev/null)"
if [ "${#NOTES[@]}" -gt 0 ]; then for n in "${NOTES[@]}"; do say "  note: $n"; done; fi
if [ "$DRY" = 1 ]; then say "  dry run: $CHANGES change(s) would be made; nothing was changed"; else say "  done ($CHANGES change(s))"; fi
exit 0
fi

# =====================================================================================================================
# ON THE MAC
# =====================================================================================================================
[ -n "$ADDRESS" ] || die "--address is needed (the Pi's address or name, e.g. raspberrypi.local)"
[[ "$ADDRESS" =~ ^[A-Za-z0-9._:-]+$ ]] || die "--address '$ADDRESS' looks wrong"
if [ -n "$SSH_VIA" ] && [ "$DRY" = 0 ] && want code; then die "--ssh-via only works with --dry-run or --no-code (code is sent with scp)"; fi
HERE="$(cd "$(dirname "$0")" && pwd)"
VS="$(cd "$HERE/.." && pwd)"
SL="${STAGE_LIGHTING_DIR:-$(cd "$VS/.." && pwd)/stage_lighting}"
has_app lights && want code && { [ -f "$SL/run.py" ] || die "no stage_lighting checkout at $SL (set STAGE_LIGHTING_DIR)"; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/pi_setup.XXXXXX")"
CTL="$(mktemp -d /tmp/pis.XXXXXX)"          # short path: ssh control sockets have a length limit
cleanup() {
    [ -z "$SSH_VIA" ] && ssh -o ControlPath="$CTL/c" -O exit "$PI_USER@$ADDRESS" >/dev/null 2>&1 || true
    rm -rf "$WORK" "$CTL"
}
trap cleanup EXIT
SSH_OPTS=(-o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -o ControlMaster=auto -o ControlPath="$CTL/c" -o ControlPersist=300)
on_pi() {  # on_pi COMMAND  (stdin passes through; the command is meant to expand here, on the Mac)
    # shellcheck disable=SC2029
    if [ -n "$SSH_VIA" ]; then "$SSH_VIA" "$1"; else ssh "${SSH_OPTS[@]}" "$PI_USER@$ADDRESS" "$1"; fi
}

echo "pi_setup: $PI_USER@$ADDRESS  apps=$APPS$( [ "$DRY" = 1 ] && echo '  (dry run: nothing will change)')"
on_pi true || die "cannot reach $PI_USER@$ADDRESS over SSH (is SSH on? the right user? the Mac on the same network?)"

# Passwords: from the environment or asked here; sent to the Pi on stdin, never on a command line or in a log
WIFI_PSK="${PI_WIFI_PASSWORD:-}"; HOTSPOT_PSK="${PI_HOTSPOT_PASSWORD:-}"
if [ "$DRY" = 0 ] && want wifi; then
    if [ -n "$JOIN" ] && [ -z "$WIFI_PSK" ]; then read -r -s -p "Password for Wi-Fi '$JOIN': " WIFI_PSK; echo; fi
    if [ -n "$HOTSPOT" ] && [ -z "$HOTSPOT_PSK" ]; then read -r -s -p "New password for the Pi's hotspot '$HOTSPOT' (8+ characters): " HOTSPOT_PSK; echo; fi
fi
[ -z "$HOTSPOT" ] || [ "$DRY" = 1 ] || ! want wifi || [ "${#HOTSPOT_PSK}" -ge 8 ] || die "the hotspot password must be at least 8 characters"

# ---- the code packages ----------------------------------------------------------------------------------------------
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
tree_sha() { for h in "$@"; do find "$h" -type f ! -name .DS_Store ! -path '*/__pycache__/*' | LC_ALL=C sort | while read -r f; do shasum -a 256 "$f"; done; done | shasum -a 256 | cut -d' ' -f1; }
if want code; then
    if has_app lights; then
        L_ITEMS="run.py stage_lighting.py strip_worker.py ui24_audio.py audio_map.py parts ui scripts/router_syslog.py systemd"
        # The lights' package is described by its content, so an unchanged checkout is not re-sent or restarted
        # shellcheck disable=SC2086  # (item lists split on purpose, here and below)
        LIGHTS_SHA="$(cd "$SL" && tree_sha $L_ITEMS)"
    fi
    if has_app video; then
        V_ITEMS="vsapp vsswitch tools/soak.py tools/pi_preflight.sh tools/mac_helper.py tools/mixer_relay.py tools/pi_drive.sh tools/pi_avahi_videostreamer.service tools/pi_nftables.conf tools/pi_tunnel.sh tools/cloudflared"
        [ -f "$VS/tools/mediamtx/render_conf.py" ] && V_ITEMS="$V_ITEMS tools/mediamtx/render_conf.py tools/mediamtx/mediamtx.yml"
        if [ ! -x "$VS/tools/mediamtx/bin/mediamtx" ] && [ "$DRY" = 0 ]; then
            echo "MediaMTX is not on this Mac yet: fetching it (tools/fetch_mediamtx.sh)"
            "$VS/tools/fetch_mediamtx.sh" || echo "note: no MediaMTX; the iPad preview will use HLS"
        fi
        HEAVY=""
        [ -d "$VS/assets" ] && HEAVY="$HEAVY assets" || echo "note: no assets/ folder in $VS (loop clips and logos): the Pi runs without them"
        [ -x "$VS/tools/mediamtx/bin/mediamtx" ] && HEAVY="$HEAVY tools/mediamtx/bin"
        HEAVY_SHA=""
        # shellcheck disable=SC2086
        if [ -n "$HEAVY" ]; then HEAVY_SHA="$(cd "$VS" && tree_sha $HEAVY)"; fi
        PI_HEAVY="$(on_pi "cat ~/video_streamer/.heavy_sha 2>/dev/null; true" | tr -d '[:space:]')"
        if [ -n "$HEAVY" ] && [ "$HEAVY_SHA" != "$PI_HEAVY" ]; then V_ITEMS="$V_ITEMS $HEAVY"; else HEAVY_SHA="$PI_HEAVY"; fi
        # shellcheck disable=SC2086
        VIDEO_SHA="$( (cd "$VS" && tree_sha $V_ITEMS); echo "$HEAVY_SHA")"
        VIDEO_SHA="$(printf '%s' "$VIDEO_SHA" | shasum -a 256 | cut -d' ' -f1)"
    fi
    if [ "$DRY" = 1 ]; then
        has_app lights && echo "would send the lights: $L_ITEMS"
        has_app video && echo "would send video_streamer: $V_ITEMS"
    else
        # Tarballs + scp, checked by sha256 on the Pi (never piped through ssh's stdin: a file once arrived cut short that way)
        on_pi "rm -rf /tmp/steezy_setup && mkdir -p /tmp/steezy_setup"
        if has_app lights; then
            # shellcheck disable=SC2086
            (cd "$SL" && COPYFILE_DISABLE=1 tar czf "$WORK/lights.tgz" --no-xattrs --exclude __pycache__ $L_ITEMS)
            LIGHTS_TGZ_SHA="$(sha "$WORK/lights.tgz")"
        fi
        if has_app video; then
            # shellcheck disable=SC2086
            (cd "$VS" && COPYFILE_DISABLE=1 tar czf "$WORK/video.tgz" --no-xattrs --exclude __pycache__ --exclude tests --exclude showlog.jsonl $V_ITEMS)
            VIDEO_TGZ_SHA="$(sha "$WORK/video.tgz")"
        fi
        echo "sending: $(cd "$WORK" && du -h ./*.tgz | tr '\n' ' ')"
        scp -q "${SSH_OPTS[@]}" "$WORK"/*.tgz "$PI_USER@$ADDRESS:/tmp/steezy_setup/"
    fi
fi

# ---- confirm, then run this same file on the Pi ---------------------------------------------------------------------
if [ "$DRY" = 0 ] && [ "$YES" = 0 ]; then
    read -r -p "Change $PI_USER@$ADDRESS now? [y/N] " a
    case "$a" in y|Y|yes) ;; *) echo "stopped: nothing on the Pi was changed (the code waits in /tmp/steezy_setup)"; exit 1;; esac
fi
FWD=(--on-pi --secrets-on-stdin --user "$PI_USER" --apps "$APPS" --journal "$JOURNAL" --wifi-route "$WIFI_ROUTE" --hotspot-band "$HOTSPOT_BAND")
[ -n "$NEW_HOSTNAME" ] && FWD+=(--hostname "$NEW_HOSTNAME")
[ -n "$COUNTRY" ] && FWD+=(--wifi-country "$COUNTRY")
[ -n "$HOTSPOT" ] && FWD+=(--hotspot "$HOTSPOT")
[ -n "$JOIN" ] && FWD+=(--join-wifi "$JOIN")
[ -n "$MIXER" ] && FWD+=(--mixer "$MIXER")
[ "$DRIVE" = 1 ] && FWD+=(--drive)
[ "$MULTITRACK" = 1 ] && FWD+=(--multitrack)
[ "$FIREWALL" = 1 ] && FWD+=(--firewall)
[ "$CLOUDFLARED" = 1 ] && FWD+=(--cloudflared)
[ "$SD_STORAGE" = 0 ] && FWD+=(--no-sd-storage)
[ "$HARDEN" = 0 ] && FWD+=(--no-harden)
[ "$PORT80" = 0 ] && FWD+=(--no-port-80)
[ "$DRY" = 1 ] && FWD+=(--dry-run)
[ -n "$ONLY" ] && FWD+=(--only "$ONLY")
[ "$NO_CODE" = 1 ] && FWD+=(--no-code)
[ -n "$VIDEO_SHA" ] && FWD+=(--video-sha "$VIDEO_SHA")
[ -n "$LIGHTS_SHA" ] && FWD+=(--lights-sha "$LIGHTS_SHA")
[ -n "$HEAVY_SHA" ] && FWD+=(--heavy-sha "$HEAVY_SHA")
[ -n "$VIDEO_TGZ_SHA" ] && FWD+=(--video-tgz-sha "$VIDEO_TGZ_SHA")
[ -n "$LIGHTS_TGZ_SHA" ] && FWD+=(--lights-tgz-sha "$LIGHTS_TGZ_SHA")
ARGS_Q="$(printf '%q ' "${FWD[@]}")"
SELF_B64="$(base64 < "$0" | tr -d '\n')"
REMOTE="set -e; f=\$(mktemp); trap 'rm -f \$f' EXIT; echo $SELF_B64 | base64 -d > \$f; bash \$f $ARGS_Q"
printf 'WIFI_PSK=%s\nHOTSPOT_PSK=%s\n' "$(printf '%s' "$WIFI_PSK" | base64)" "$(printf '%s' "$HOTSPOT_PSK" | base64)" | on_pi "$REMOTE"
