# Phone control room (app 0.27)

One phone runs the show for the others. No Pi, no router: the main phone's hotspot is the network.

## How it works

- **Role** (Setup, or long-press "Control room" on the camera screen; remembered): Camera (default, as before), Control room (runs the show, does not film), Both (runs the show and films, reporting to itself at `http://127.0.0.1:9200`).
- **Control room phone** runs `hub/HubService` (foreground service, wake + Wi-Fi locks) with `hub/HubServer` on port 9200. It speaks the Pi's phone protocol (`/api/phone/report`, `/api/phone/poll?wait=`, `/api/phone/snapshot?id=`, `/snapshot/<id>.jpg`, `/state`, `/api/mode`), so camera phones need no new protocol. Replies always say `stream: false`; `record` is the show.
- **Start / Stop**: one state. Stop takes two taps (within 4 s). Stop also queues `rec_stop` for old apps. The show state is saved, so a control room that restarts mid-show never tells the phones to stop.
- **Finding it** (camera phones): last address that worked, the typed address (`http://host.local`), control rooms found by NSD (`_videostreamer._tcp`, registered by the control room), the Wi-Fi gateway on port 9200 (on a hotspot that is the hotspot phone), then the addresses the Pi taught it.
- **Screen**: a tile per phone (picture, REC, battery, free GB, connected, alerts with the same wording as the iPad), how many are connected, Needs attention (plug in, low storage; no Copy button), phones heard before but not here yet, and a warning if a second control room is seen.
- **Pictures**: every 30 s, every 1 s while the control-room screen (or `/state`) is being looked at.

## Checks that need real phones (not covered by unit tests)

1. Hotspot on the control phone; camera phones that joined it once rejoin by themselves after a reboot / when the hotspot comes back.
2. Gateway: on a camera phone joined to the hotspot, `WifiManager.dhcpInfo.gateway` is the hotspot phone's address and it answers on 9200 (logcat `VSUplink`).
3. NSD: the control phone's `_videostreamer._tcp` record is seen by camera phones on the hotspot (logcat `VSNsd`: "control room ... at ..."). Some phones do not pass multicast on their own hotspot; the gateway covers that case.
4. Both mode: the control phone's own camera reaches `127.0.0.1:9200` while the process is bound to Wi-Fi (or not on Wi-Fi at all, as the hotspot host).
5. Two control rooms on one network: the warning shows on both.
6. Screen off on the control phone for 30+ minutes: phones still report (wake lock, Doze exemption).

The protocol itself can be checked against a phone from a laptop on the same hotspot: `python3 tools/hub_contract.py --server http://<phone>:9200` (presses Start and Stop: before a show only).
