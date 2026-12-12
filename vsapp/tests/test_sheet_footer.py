"""2026-12-12: the bottom buttons of a sheet stay in view however tall its content is (needs Chrome; skipped without it)."""
import os, re, subprocess, tempfile, unittest, json

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
UI = os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")


def _harness(src: str, html: str) -> str:
    css = "\n".join(re.findall(r"<style[^>]*>([\s\S]*?)</style>", src))
    fn = re.search(r"function fillSheet\(html\)\{[\s\S]*?\n\}\n", src).group(0)
    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width"><style>{css}</style></head><body>
<div id="scrim"></div><div id="sheet" class="sheet on"></div><pre id="out"></pre>
<script>
const $ = s => document.querySelector(s); function parkFx(){{}}
{fn}
fillSheet({json.dumps(html)});
const f = document.querySelector(".sfoot"), r = f ? f.getBoundingClientRect() : null;
document.getElementById("out").textContent = JSON.stringify({{foot: !!f, bottom: r ? r.bottom : null, top: r ? r.top : null, h: innerHeight}});
</script></body></html>"""


@unittest.skipUnless(os.path.exists(CHROME), "needs Chrome")
class SheetFooterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = open(UI, encoding="utf-8").read()
        cls.tmp = tempfile.mkdtemp()

    def _measure(self, html, w=900, h=500):
        p = os.path.join(self.tmp, "h.html")
        open(p, "w", encoding="utf-8").write(_harness(self.src, html))
        out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", f"--window-size={w},{h}", f"--user-data-dir={self.tmp}/prof",
                              "--virtual-time-budget=2000", "--dump-dom", "file://" + p], capture_output=True, text=True, timeout=60).stdout
        return json.loads(re.search(r'<pre id="out">(.*?)</pre>', out).group(1))

    def _tall(self, buttons):
        return "<h2>Sheet</h2>" + "<p>line</p>" * 400 + f'<div class="row" style="margin-top:14px">{buttons}</div>'

    def test_every_kind_of_bottom_row_stays_in_the_window_with_very_tall_content(self):
        for name, buttons in {
            "done": '<button class="btn go">Done</button>',
            "cancel + delete": '<button class="btn">Cancel</button><button class="btn go">Delete set</button>',
            "keep them + delete": '<button class="btn">Keep them</button><button class="btn go">Delete from phone</button>',
            "cancel + ok": '<button class="btn">Cancel</button><button class="btn go">OK</button>',
        }.items():
            for w, h in ((900, 500), (1180, 820), (390, 700)):
                with self.subTest(sheet=name, window=f"{w}x{h}"):
                    m = self._measure(self._tall(buttons), w, h)
                    self.assertTrue(m["foot"], "the buttons were not pinned")
                    self.assertLessEqual(m["bottom"], m["h"] + 1)
                    self.assertGreater(m["top"], 0)


if __name__ == "__main__":
    unittest.main()
