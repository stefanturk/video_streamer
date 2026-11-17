"""One browser, three tabs: the control room, a film tab and /watch. None may block the control room; /watch pauses with a
"Watch anyway" button that works. Needs the Mac show running (tools/mac_show.sh). Chrome headless with a fake camera."""
import json, time, urllib.request
from playwright.sync_api import sync_playwright

def get(path): return json.load(urllib.request.urlopen("http://localhost:9200" + path, timeout=5))

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
                                                                 "--autoplay-policy=no-user-gesture-required"])
    ctx = b.new_context(ignore_https_errors=True, permissions=["camera"], viewport={"width": 1200, "height": 800})
    cr = ctx.new_page(); cr.goto("http://localhost:9200/"); time.sleep(2)
    film = ctx.new_page(); film.goto("https://localhost:9443/film"); film.fill("#name", "Coexist"); film.click("#start")
    for _ in range(100):
        if "camera ready" in film.inner_text("#pill").lower() or "on air" in film.inner_text("#pill").lower(): break
        time.sleep(0.2)
    print("film pill:", film.inner_text("#pill"))
    w = ctx.new_page(); w.goto("https://localhost:9443/watch"); time.sleep(4)
    print("watch while filming:", w.inner_text("#msg").replace("\n", " ")[:70], "| anyway button visible:", w.is_visible("#anyway"))
    w.click("#anyway"); time.sleep(5)
    st = w.evaluate("(()=>{const v=document.getElementById('v');return [v.readyState, v.currentTime>0, v.videoWidth]})()")
    print("after Watch anyway [readyState,playing,width]:", st)
    # the control room kept working the whole time
    t0 = cr.evaluate("document.querySelector('#offline').style.display")
    time.sleep(3)
    print("control room offline banner display:", repr(t0), "| /state ok:", bool(get("/state")["angles"] is not None))
    print("control room title:", cr.title(), "| program view element present:", cr.locator("#screen").count() > 0)
    b.close()
