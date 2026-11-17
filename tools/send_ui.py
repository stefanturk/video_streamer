#!/usr/bin/env python3
"""Playwright: a guest picks a video on /film/send and it lands in <rec>/guest-uploads; the same video again is "already have it".
    python3 tools/send_ui.py"""
import os, subprocess, sys, tempfile, time, json, urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); PORT = 9395


def waitfor(pg, text, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if text in pg.inner_text("#st"): return
        time.sleep(0.2)
    raise SystemExit("FAIL: never saw: " + text + " / " + pg.inner_text("#st"))


def main():
    tmp = tempfile.mkdtemp(prefix="vs_send_"); rec = os.path.join(tmp, "rec"); os.makedirs(rec)
    vid = os.path.join(tmp, "holiday.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-t", "3", "-pix_fmt", "yuv420p", vid], check=True)
    srv = subprocess.Popen([sys.executable, "-m", "vsapp", "--sim", "--sim-phones", "1", "--port", str(PORT), "--sim-dir", f"{tmp}/sim", "--record-dir", rec,
                            "--record-allow-root", "--record-floor-gb", "0"], stdout=open(f"{tmp}/s.out", "w"), stderr=subprocess.STDOUT, cwd=ROOT)
    try:
        end = time.time() + 90
        while time.time() < end:
            try: urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2); break
            except Exception: time.sleep(0.5)
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="chrome", headless=True); pg = b.new_page(viewport={"width": 390, "height": 760})
            pg.goto(f"http://127.0.0.1:{PORT}/film/send"); pg.set_input_files("#file", vid); pg.click("#go")
            waitfor(pg, "Got it")
            print("1st:", pg.inner_text("#st")); pg.screenshot(path=os.path.join(tmp, "send1.png"))
            up = os.path.join(rec, "guest-uploads"); got = [f for f in os.listdir(up) if f.startswith("up-")]
            assert len(got) == 1 and got[0].endswith(".mp4"), os.listdir(up)
            assert open(os.path.join(up, got[0]), "rb").read() == open(vid, "rb").read(), "bytes differ"
            pg.reload(); pg.set_input_files("#file", vid); pg.click("#go")
            waitfor(pg, "already have")
            print("2nd:", pg.inner_text("#st"))
            assert len([f for f in os.listdir(up) if f.startswith("up-")]) == 1
            b.close()
        print("PASS: guest video sent, stored once, repeat recognised;", tmp)
    finally:
        srv.kill()


main()
