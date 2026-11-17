# Deploying 0.19c + 0.20 to the Pi (checklist; nothing here has been run)

Do this when you are awake and no show is on. It restarts **only** `video_streamer` and `video_mediamtx` (ours). It never
touches stage_lighting, the router or the mixer, and never reboots the Pi.

1. **Read-only check first:** `tools/pi_preflight.sh` (changes nothing). Look at the "0.20 deploy needs" block at the end:
   - port 443 must be **free** (or already ours): the guests' https link needs it. If something else holds it, tell me and
     we use another port (`--tls-port 8443`) instead;
   - ports 9997 (MediaMTX control API, localhost only), 8889, 8189, 8890, 8554 free or ours;
   - `openssl` present; the MediaMTX binary present (`tools/fetch_mediamtx.sh` if not).
   - (Overnight the preflight could not reach the Pi: "router not found on 192.168.68.x". Run it from the travel router
     Wi-Fi, or check the bridge, before deploying.)
2. **Deploy:** `tools/pi_install.sh` (one run). It copies the code, rewrites the two unit files and restarts our two services.
   The unit already passes `--tls-port 443` and has `CAP_NET_BIND_SERVICE`.
3. **Check:** `curl -sk https://host.local/film` returns the page; `http://host.local/join` redirects to it; the iPad Stream sheet
   shows the "Film with us" QR; a phone scans it, taps through the certificate warning and appears as a guest tile.
4. **Watch the Pi** for a few minutes with one guest: CPU and temperature (the lights are on this Pi; the unit has
   `Nice=5` and `MemoryMax=500M`).
5. **Roll back** if anything is odd: `tools/pi_install.sh` from the previous commit (`git checkout 3e44ca4 -- vsapp vsswitch tools`)
   or just `sudo systemctl stop video_streamer video_mediamtx` (the lights are unaffected).

Also: the phone APK 0.20 (`dist/videostreamer-debug.apk`) is already on the 7a and 8a; other phones: `adb install -r --user 0`.
