#!/bin/bash
# Drive the phone over wireless adb. Usage: tools/phone.sh connect|shot [file]|tap "<text>"|key <KEYCODE>|ui|logs
set -u
find_serial() {
  [ -n "${ANDROID_SERIAL:-}" ] && { echo "$ANDROID_SERIAL"; return; }
  S=$(adb devices | awk '/device$/ && $1 ~ /:/ {print $1; exit}')
  [ -n "$S" ] && { echo "$S"; return; }
  C=$(adb mdns services 2>/dev/null | awk '/_adb-tls-connect/ {print $NF; exit}')
  [ -n "$C" ] && adb connect "$C" >/dev/null 2>&1 && echo "$C"
}
SER=$(find_serial); [ -z "$SER" ] && { echo "phone not found: toggle Wireless debugging on" >&2; exit 1; }
A="adb -s $SER"
case "${1:-}" in
  connect) echo "$SER";;
  shot) $A exec-out screencap -p > "${2:-/tmp/phone.png}"; echo "${2:-/tmp/phone.png}";;
  ui) $A shell uiautomator dump /sdcard/ui.xml >/dev/null && $A exec-out cat /sdcard/ui.xml;;
  tap) for try in 1 2 3; do XY=$($A shell uiautomator dump /sdcard/ui.xml >/dev/null; $A exec-out cat /sdcard/ui.xml | python3 -I -c '
import sys,re
t=sys.argv[1]; x=sys.stdin.read()
for m in re.finditer(r"<node[^>]*>",x):
    n=m.group(0)
    if f"text=\"{t}\"".lower() in n.lower() or f"content-desc=\"{t}\"".lower() in n.lower():
        b=re.search(r"bounds=\"\[(\d+),(\d+)\]\[(\d+),(\d+)\]\"",n)
        a=list(map(int,b.groups())); print((a[0]+a[2])//2,(a[1]+a[3])//2); break
' "$2"); [ -n "$XY" ] && break; sleep 1; done; [ -z "$XY" ] && { echo "no element '$2'" >&2; exit 1; }; $A shell input tap $XY; echo "tapped $2 at $XY";;
  key) $A shell input keyevent "$2";;
  logs) $A logcat -d -s VSStats VS:V AndroidRuntime:E | tail -${2:-40};;
  *) echo "usage: $0 connect|shot|ui|tap|key|logs" >&2; exit 2;;
esac
