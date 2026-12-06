#!/usr/bin/env python3
"""Playwright drive of the iPad's Files sheet against the sim + Mac helper + a fake phone holding two videos.
Screenshots go to the folder given as argv[1] (default: ./out/ui_shots).   python3 tools/storage_ui.py [shots-dir]"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "out", "ui_shots")
P_SRV, P_HELP = 9393, 9392
os.makedirs(SHOTS, exist_ok=True)


def state():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{P_SRV}/state", timeout=10))


def wait(cond, secs, what):
    end = time.time() + secs
    while time.time() < end:
        try:
            if cond():
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit("FAIL: timed out waiting for " + what)


def main():
    tmp = tempfile.mkdtemp(prefix="vs_ui_")
    files = []
    for i, mb in ((1, 24), (2, 16)):
        p = os.path.join(tmp, f"VS_2026111{i}_10150{i}.mp4"); open(p, "wb").write(os.urandom(mb << 20)); files.append(p)
    procs = []
    run = lambda a, o: procs.append(subprocess.Popen(a, stdout=open(o, "w"), stderr=subprocess.STDOUT, cwd=ROOT)) or procs[-1]
    try:
        run([sys.executable, "tools/mac_helper.py", "--dest", f"{tmp}/dest", "--state", f"{tmp}/state", "--port", str(P_HELP), "--floor-gb", "0"], f"{tmp}/h.out")
        wait(lambda: os.path.exists(f"{tmp}/state/key"), 10, "helper key"); key = open(f"{tmp}/state/key").read().strip()
        run([sys.executable, "-m", "vsapp", "--sim", "--sim-phones", "1", "--port", str(P_SRV), "--sim-dir", f"{tmp}/sim"], f"{tmp}/s.out")
        wait(lambda: state(), 90, "server")
        phone = run([sys.executable, "tools/fake_phone.py", "--server", f"http://127.0.0.1:{P_SRV}", "--id", "fake-store", "--upload", files[0], "--upload", files[1],
                     "--chunk-mb", "2", "--slow", "0.15", "--log"], f"{tmp}/p.out")
        wait(lambda: any(a["id"] == "fake-store" and (a["phone"] or {}).get("files_n") == 2 for a in state()["angles"]), 20, "phone files")
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="chrome", headless=True)
            pg = b.new_page(viewport={"width": 1180, "height": 820}); pg.goto(f"http://127.0.0.1:{P_SRV}/"); time.sleep(2)
            # top bar: no "the Video Streamer server / control room" text, no set-length control, and every button on ONE row at iPad widths
            body = pg.inner_text("body")
            assert "control room" not in body and "host.local" not in pg.inner_text(".top") and "Set " not in body and "min left" not in body, "old top-bar text is back"
            for w in (1180, 1024, 820, 768):
                pg.set_viewport_size({"width": w, "height": 820}); time.sleep(0.3)
                ys = pg.eval_on_selector_all(".top > *:not([hidden]):not(.spacer)", "es => es.filter(e => e.offsetParent).map(e => Math.round(e.getBoundingClientRect().top))")
                right = pg.eval_on_selector(".top", "e => Math.max(...[...e.children].filter(c => c.offsetParent).map(c => c.getBoundingClientRect().right))")
                left = pg.eval_on_selector(".top", "e => Math.min(...[...e.children].filter(c => c.offsetParent).map(c => c.getBoundingClientRect().left))")
                assert pg.eval_on_selector_all(".top .seg button", "bs => bs.every(b => b.scrollWidth <= b.clientWidth + 1)"), f"a top-bar button is clipped at {w}px"
                assert not pg.is_visible("#rigpill"), "empty rig pill is showing"
                worst = pg.evaluate("""() => { const b = document.querySelector("#hidebtn"), r = document.querySelector("#rigpill"); b.style.display = ""; b.textContent = "Show offline (3)";
                    r.hidden = false; r.textContent = "⚠ Pi hot (78°C)";
                    const t = document.querySelector(".top"); const out = [Math.max(...[...t.children].filter(c => c.offsetParent).map(c => c.getBoundingClientRect().right)),
                    (() => { const ys = [...t.children].filter(c => c.offsetParent && !c.classList.contains("spacer")).map(c => c.getBoundingClientRect().top); return Math.max(...ys) - Math.min(...ys); })()];
                    b.style.display = "none"; r.hidden = true; return out; }""")
                assert worst[0] <= w + 1 and worst[1] < 12, f"top bar with every extra chip showing breaks at {w}px: {worst}"
                assert max(ys) - min(ys) < 12, f"top bar wraps at {w}px: {ys}"
                assert left >= 0 and right <= w + 1, f"top bar overflows at {w}px: {left}..{right}"
                pg.screenshot(path=f"{SHOTS}/0-top-{w}.png")
            pg.set_viewport_size({"width": 1180, "height": 820}); time.sleep(0.3)
            badge = pg.inner_text("#filesbadge"); print("badge:", badge); assert badge == "2", badge
            pg.click("#filesbtn"); time.sleep(1)
            txt = pg.inner_text("#sheet"); assert "No destination yet" in txt and "Waiting" in txt and "no destination" in txt, txt
            pg.screenshot(path=f"{SHOTS}/1-no-mac.png")
            pg.fill("#macurl", f"http://127.0.0.1:{P_HELP}"); pg.fill("#mackey", key); pg.click("#macgo")
            wait(lambda: "ready" in pg.inner_text("#sheet"), 15, "Mac ready")
            # auto-collect is on and the phone is not recording: it starts by itself
            wait(lambda: "Copying" in pg.inner_text("#sheet"), 20, "copying chip")
            pg.screenshot(path=f"{SHOTS}/2-copying.png")
            assert "Stop copying" in pg.inner_text("#sheet").title() or pg.is_visible("#stopcopy"), "no Stop copying button while copying"
            wait(lambda: "all 2 safe" in pg.inner_text("#sheet"), 60, "all safe")
            pg.screenshot(path=f"{SHOTS}/3-safe.png")
            assert pg.inner_text("#filesbadge") == "" or not pg.is_visible("#filesbadge"), "badge should be gone"
            # Force delete picker: Select all ticks everything, then single boxes can still be changed
            pg.click("button[data-force]"); time.sleep(0.5)
            assert pg.is_visible("#fall") and pg.text_content("#fcount") == "0 ticked", pg.inner_text("#sheet")
            pg.check("#fall"); time.sleep(0.2)
            assert pg.eval_on_selector_all("#fpick input", "bs => bs.every(b => b.checked)") and pg.text_content("#fcount").startswith("2 ticked"), pg.text_content("#fcount")
            pg.uncheck("#fpick input >> nth=0"); time.sleep(0.2)
            assert pg.eval_on_selector("#fall", "e => e.indeterminate && !e.checked") and pg.text_content("#fcount").startswith("1 ticked")
            pg.check("#fpick input >> nth=0"); time.sleep(0.2)
            assert pg.eval_on_selector("#fall", "e => e.checked && !e.indeterminate")
            pg.uncheck("#fall"); time.sleep(0.2)
            assert pg.eval_on_selector_all("#fpick input", "bs => bs.every(b => !b.checked)") and pg.text_content("#fcount") == "0 ticked"
            pg.screenshot(path=f"{SHOTS}/3b-select-all.png"); pg.click("#fno"); time.sleep(0.5)
            # free space: confirm, choose a PIN, delete
            pg.click("button[data-free]"); time.sleep(0.5)
            assert "checked file by file" in pg.inner_text("#sheet"); pg.screenshot(path=f"{SHOTS}/4-confirm.png")
            pg.click("#fyes"); time.sleep(0.8)
            assert "Choose a PIN" in pg.inner_text("#sheet"), pg.inner_text("#sheet"); pg.screenshot(path=f"{SHOTS}/5-pin.png")
            pg.fill("#pinin", "4321"); pg.click("#pok")
            wait(lambda: "delete" in open(f"{tmp}/p.out").read(), 15, "phone told to delete")
            print("deleted ok; cookie set:", [c["name"] for c in pg.context.cookies()])
            wait(lambda: (state()["storage"]["unsafe_files"] == 0), 10, "badge zero")
            # a second show over popup
            pg.click("#filesbtn") if not pg.is_visible("#sheet") else None
            b.close()
        print("PASS: Files sheet flow; screenshots in", SHOTS)
    finally:
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass


main()
