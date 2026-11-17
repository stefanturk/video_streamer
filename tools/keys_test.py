import json, time, urllib.request
from playwright.sync_api import sync_playwright
def st(): return json.load(urllib.request.urlopen("http://localhost:9301/state"))
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True); pg = b.new_page(); pg.goto("http://localhost:9301/"); time.sleep(3)
    names = [a["name"] for a in st()["angles"]]; print("angles:", names)
    for key, want in (("2", names[1]), ("1", names[0]), ("3", names[2])):
        pg.keyboard.press(key); time.sleep(1.5); print("key", key, "-> on air:", st()["on_air_name"], "(want %s)" % want)
    pg.keyboard.press("l"); time.sleep(1.5); print("key l -> on air:", st()["on_air"])
    pg.keyboard.press("a"); time.sleep(1); print("key a -> control:", st()["control"])
    pg.keyboard.press("m"); time.sleep(1); print("key m -> control:", st()["control"])
    pg.click("#watchbtn"); time.sleep(1); pg.keyboard.press("1"); time.sleep(1); print("with a sheet open, key 1 ignored:", st()["on_air"])
    b.close()
