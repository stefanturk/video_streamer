"""A guest page that loses its network for a while comes back as the same guest with its camera sending again.
Needs the Mac show (tools/mac_show.sh). Headless Chrome with a fake camera; uses the page's own pill text (CSP blocks eval)."""
import json, time, urllib.request
from playwright.sync_api import sync_playwright

def guests():
    d = json.load(urllib.request.urlopen("http://localhost:9200/state", timeout=5))
    return [(a["id"], a["name"], a["phone"] and a["phone"].get("streaming")) for a in d["angles"] if a["guest"]]

def pill(pg): return pg.inner_text("#pill").lower()

def wait(pg, words, secs=30):
    for _ in range(secs * 5):
        if any(w in pill(pg) for w in words): return True
        time.sleep(0.2)
    return False

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(ignore_https_errors=True, permissions=["camera"])
    pg = ctx.new_page(); pg.goto("https://localhost:9443/film"); pg.fill("#name", "Flaky"); pg.click("#start")
    print("start ready:", wait(pg, ("camera ready", "on air")), guests())   # other guests may linger up to 10 s from earlier runs
    gid = [g for g in guests() if g[1] == "Flaky"][0][0]
    ctx.set_offline(True); print("offline for 20 s ...")
    time.sleep(20)
    print("while offline the show has forgotten them:", guests())
    ctx.set_offline(False); t0 = time.time()
    ok = wait(pg, ("camera ready", "on air"), 40)
    print("back after %.1fs, pill: %s" % (time.time() - t0, pill(pg)), "| ready:", ok)
    g = guests(); mine = [x for x in g if x[1] == "Flaky"]; print("guests:", g, "| same id:", bool(mine) and mine[0][0] == gid)
    b.close()
