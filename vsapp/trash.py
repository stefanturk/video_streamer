"""A 24 hour trash on the recording drive (2026-11-30).

Two things throw files away here: Delete set (the Pi's copy of a show) and the 50 dB check (desk channels nothing was plugged into). Both move
the files into `<drive>/video_streamer/.trash/<id>/` by a rename (same drive: instant, no extra space until it is purged) with a small
manifest, so a mistaken tap can be undone for TRASH_HOURS. The trash lives beside `guests/` and `phones/`, so no list of shows, no send to the
Mac and no free-space check ever sees it as a show.

Nothing here decides WHAT to throw away; callers hand over paths. Restore never overwrites: if something took the place of a file, nothing is
put back and the entry stays until the clash is cleared or the day is up."""
import json
import os
import shutil
import time
from typing import Callable, Dict, List

TRASH_HOURS = 24.0               # one setting: how long a thrown-away file stays recoverable
MANIFEST = "manifest.json"


class Trash:
    def __init__(self, dir_fn: Callable[[], str], hours: float = TRASH_HOURS, now: Callable[[], float] = time.time, log: Callable = lambda *a: None):
        self.dir_fn, self.hours, self.now, self.log = dir_fn, hours, now, log

    # --- put -------------------------------------------------------------------------------------------------------------
    def put(self, paths: List[str], reason: str, show: str = "") -> str:
        """Move these files into a new trash entry. Returns its id, or "" when there is no trash folder or nothing could be moved."""
        base = self.dir_fn()
        if not base:
            return ""
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            return ""
        t = self.now()
        tid, n = time.strftime("%Y%m%d-%H%M%S", time.localtime(t)), 1
        while os.path.exists(os.path.join(base, tid if n == 1 else f"{tid}-{n}")):
            n += 1
        tid = tid if n == 1 else f"{tid}-{n}"
        entry = os.path.join(base, tid)
        items: List[Dict] = []
        try:
            os.makedirs(entry)
            for i, p in enumerate(paths):
                stored = f"{i:03d}-{os.path.basename(p)}"
                size = os.path.getsize(p)
                shutil.move(p, os.path.join(entry, stored))
                items.append({"from": os.path.abspath(p), "file": stored, "size": size})
        except OSError as e:
            self.log("trash: could not move, putting back what was moved:", e)
            for i in items:                                  # all or nothing: a half-trashed show is worse than none
                try:
                    shutil.move(os.path.join(entry, i["file"]), i["from"])
                except OSError:
                    pass
            shutil.rmtree(entry, ignore_errors=True)
            return ""
        self._write(entry, {"id": tid, "t": t, "reason": reason, "show": show, "items": items})
        self.log(f"trash: {len(items)} files ({reason}) wait {self.hours:g} h:", tid)
        return tid

    @staticmethod
    def _write(entry: str, manifest: dict):
        tmp = os.path.join(entry, MANIFEST + ".tmp")
        with open(tmp, "w") as fh:
            json.dump(manifest, fh); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, os.path.join(entry, MANIFEST))

    # --- look / restore / purge -------------------------------------------------------------------------------------------
    def _manifest(self, entry: str):
        try:
            with open(os.path.join(entry, MANIFEST)) as fh:
                m = json.load(fh)
            return m if isinstance(m, dict) and isinstance(m.get("items"), list) else None
        except (OSError, ValueError):
            return None

    def entries(self, show: str = "") -> List[dict]:
        """What is in the trash now, oldest first: id, reason, show, count, bytes, t, expires. `show` narrows it to one show."""
        base = self.dir_fn()
        out = []
        try:
            names = sorted(os.listdir(base)) if base else []
        except OSError:
            names = []
        for name in names:
            m = self._manifest(os.path.join(base, name))
            if m is None or (show and m.get("show") != show):
                continue
            out.append({"id": m.get("id", name), "reason": m.get("reason", ""), "show": m.get("show", ""), "count": len(m["items"]),
                        "bytes": sum(int(i.get("size") or 0) for i in m["items"]), "t": m.get("t") or 0.0,
                        "expires": (m.get("t") or 0.0) + self.hours * 3600})
        return sorted(out, key=lambda e: e["t"])

    def restore(self, tid: str) -> str:
        """Put every file of an entry back where it was. "" = done, else why not (nothing is moved then)."""
        base = self.dir_fn()
        entry = os.path.join(base, os.path.basename(tid)) if base and tid else ""
        m = self._manifest(entry) if entry else None
        if m is None:
            return "that is no longer in the trash"
        left = [i for i in m["items"] if os.path.exists(os.path.join(entry, i["file"]))]       # ones a failed try already put back are done
        for i in left:
            if os.path.exists(i["from"]):
                return f"{os.path.basename(i['from'])} is already there: nothing was put back"
        for i in list(left):
            try:
                os.makedirs(os.path.dirname(i["from"]), exist_ok=True)
                shutil.move(os.path.join(entry, i["file"]), i["from"])
            except OSError as e:
                m["items"] = left
                self._write(entry, m)                         # what is still here stays listed, so asking again finishes the job
                return f"could not put the files back: {e}"
            left.remove(i)
        shutil.rmtree(entry, ignore_errors=True)
        self.log("trash: restored", tid)
        return ""

    def purge(self) -> int:
        """Remove entries older than `hours` (and unlisted folders older than that by their own age). Returns how many went."""
        base = self.dir_fn()
        try:
            names = os.listdir(base) if base else []
        except OSError:
            return 0
        gone, limit = 0, self.hours * 3600
        for name in names:
            entry = os.path.join(base, name)
            if not os.path.isdir(entry):
                continue
            m = self._manifest(entry)
            try:
                t = (m or {}).get("t") or os.path.getmtime(entry)
            except OSError:
                continue
            if self.now() - t >= limit:
                shutil.rmtree(entry, ignore_errors=True)
                gone += 1
        if gone:
            self.log(f"trash: {gone} entries older than {self.hours:g} h removed")
        return gone
