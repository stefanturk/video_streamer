# Guest (browser) camera vs the Android app

A guest films from a browser on `/film`. The aim is that the iPad treats a guest like any phone. This is what is the same,
and what is different on purpose.

## The same
| | Phone app | Guest page |
|---|---|---|
| iPad lens buttons (0.5 / 1 / 2 / 3) | camera zoom | browser zoom where it has one (Android Chrome), else a digital crop (iPhone). The iPad shows only the steps the guest reports (`zoom_min`, `zoom_max`) |
| iPad hold-to-zoom (`crop`) | GL crop of the stream | canvas crop, same maths (`vendor/filmcam.js` is tested against `CropMathTest`) |
| FEATURED box, LIVE bar, red tally border | yes | yes (LIVE = bytes really leaving the phone) |
| Lost host.local warning | red card | red card |
| Dim screen while filming | real brightness | near-black cover (a browser cannot dim the screen) |
| Battery, charging, "tipped over?" on the iPad tile | yes | where the browser can tell (battery: Android Chrome only; tilt: any phone that gives motion, iPhone asks once) |
| `level` at show start | yes | yes (tilt is measured only while sideways) |
| Tile photo | yes | yes (shows the cropped picture) |

## Different on purpose
- **Always streaming.** A phone streams only when told (Start Show). A browser has no background service, so a guest's
  camera streams while the page is open and is forgotten 10 s after it closes.
- **No 4K file, no collect or delete.** Guests use "Send your video" (`/film/send`) after the show.
- **Taken off when they give up.** Page hidden 20 s, picture dark 20 s (a pocket), or the phone still and never featured or on air for 5 min: the camera is released and the page says it was switched off to save the battery (nothing about recording). Tapping Join again starts a new clip. The Pi records the stream the whole time, so nothing is lost. Each visit is its own file in the show's folder (`guest-ab12.ts`, then `guest-ab12-2.ts`...); a phone that drops and returns keeps one file.
- **"Send your video" is not shown to guests.** `/film/send` still works for a link the crew hands out.
- **Not picked by Auto or Smart.** A guest goes on air by an iPad tap, hold or Feature me only (the owner's ruling).
- **Feature me is time-limited** (one auto change time, then a wait). Phones feature until they let go.
- **Page must stay open and visible.** A hidden tab stops the camera; the screen wake lock is kept.
- **Capture is 1080p ideal, 3 Mbps.** A 2x crop of 720p is soft. A phone's stream follows the show's size setting.
- No torch, wifi strength or temperature: browsers do not offer them.

## Still to check on real phones
- **Pixel on Chrome:** what zoom range and cameras the browser exposes. This decides whether 0.5x really works on a guest:
  `getCapabilities().zoom.min` below 1, or a camera whose label says "ultra"/"0.5".
- **iPhone on Safari:** the digital 1x-3x, the layout, the motion prompt.
- **A 2x/3x hold-to-zoom on a real guest on air:** smoothness and bitrate.
