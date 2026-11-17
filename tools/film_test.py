"""Headless Chrome with a fake camera: two film tabs (newest wins), then close a tab (guest leaves fast)."""
import json, time, urllib.request
from playwright.sync_api import sync_playwright

def state():
    return json.load(urllib.request.urlopen("http://localhost:9200/state", timeout=5))

def guests():
    return [(a["id"], a["name"]) for a in state()["angles"] if a["guest"]]

def addrs():
    return json.load(urllib.request.urlopen("http://localhost:9200/api/addresses", timeout=5))

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(ignore_https_errors=True, permissions=["camera"], viewport={"width": 900, "height": 400})
    a = ctx.new_page(); a.goto("https://localhost:9443/film")
    a.fill("#name", "TabA"); a.click("#start")
    a.wait_for_function("document.querySelector('#pill').textContent.includes('camera ready') || document.querySelector('#pill').textContent.includes('on air')", timeout=20000)
    print("A pill:", a.inner_text("#pill"), "| guests:", guests())

    t0 = time.time()
    bpage = ctx.new_page(); bpage.goto("https://localhost:9443/film")
    bpage.fill("#name", "TabB"); bpage.click("#start")
    bpage.wait_for_function("document.querySelector('#pill').textContent.includes('camera ready') || document.querySelector('#pill').textContent.includes('on air')", timeout=20000)
    print("B pill:", bpage.inner_text("#pill"), "after %.1fs" % (time.time() - t0))
    print("A message:", a.inner_text("#msg")[:80].replace("\n", " "))
    print("A start button text:", a.inner_text("#start"), "| A start visible:", a.is_visible("#start"))
    print("guests after takeover:", guests())

    # watch pauses while a film tab of this browser beats
    w = ctx.new_page(); w.goto("https://localhost:9443/watch"); time.sleep(4)
    print("watch message:", w.inner_text("#msg").replace("\n", " ")[:90])
    w.close()

    bpage.close()                        # pagehide -> sendBeacon /join/leave
    for i in range(14):
        time.sleep(1)
        if not guests():
            print("guest gone after %ds" % (i + 1)); break
    else:
        print("guest STILL THERE:", guests())
    b.close()
print("filming flag for loopback:", addrs()["filming"])
