"""The Pi sends a recorded show to a helper (on a Mac) when the operator asks: the same protocol the phones use (announce, resumable PUT
pieces, whole-file SHA-256 on the last piece, 'verified'). Nothing here runs by itself, and the Pi's own copy of a file is removed only
when `delete_after` is on AND the helper has said it holds a verified copy.

The helper files each file as <show>/<name> (it flattens folders and turns odd characters into '_'), so every file goes under a
name that carries its folder (`The Band Video/Front.ts` -> `The_Band_Video__Front.ts`) and a `vs-manifest.json` says where each belongs;
Show Mover reads it to put the files back where they were."""
import hashlib
import hmac
import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

PARALLEL = 4                    # small files sent at the same time (2026-12-13); big files are always one at a time
SMALL_BYTES = 64 << 20          # a file up to this size is "small": its time is round trips, not bytes
PIECE = 8 << 20                 # bytes per PUT, like the phones (the helper takes at most 256 MB)
MANIFEST = "vs-manifest.json"
SKIP_NAMES = {".DS_Store", ".fseventsd", ".Spotlight-V100", ".Trashes", "Thumbs.db"}
SAFE = re.compile(r"[^A-Za-z0-9._-]")


def lower_priority() -> None:
    """The thread that sends a show to the Mac works at the lowest ordinary CPU and disk priority (Linux, the Pi): a live show is never
    slowed by a copy (2026-12-12). A system that will not (or is not Linux) simply carries on."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import threading
        tid = threading.get_native_id()
        os.setpriority(os.PRIO_PROCESS, tid, 19)
        subprocess.run(["ionice", "-c2", "-n7", "-p", str(tid)], capture_output=True, timeout=5)
    except Exception:
        pass


FILING_POLL_S = (0.1, 0.1, 0.2, 0.3, 0.5)      # then 1 s: a file is usually at its final name within a fraction of a second


def wait_filed(link, token: str, filing_wait_s: float, cancelled: Callable[[], bool] = lambda: False, sleep: Callable[[float], None] = time.sleep):
    """HEAD the file's receipt until the Mac has put it at its final name (a .ts to .mp4, 2026-11-25). Polled from 0.1 s (it was a flat 1 s
    after EVERY file: with 29 files that was about 30 s of a 76 s copy, 2026-12-12). Returns the last (status, headers)."""
    st, hd, _ = link.call("HEAD", "/put/" + token)
    waited, i = 0.0, 0
    while st == 200 and hd.get("x-filing") == "1" and waited < filing_wait_s and not cancelled():
        step = FILING_POLL_S[i] if i < len(FILING_POLL_S) else 1.0
        i += 1
        sleep(step); waited += step
        st, hd, _ = link.call("HEAD", "/put/" + token)
    return st, hd


def speed_test(base_fn: Callable[[], str], key: str, mb: int = 32, piece: int = 4 << 20, pings: int = 6, stall_s: float = 20.0) -> dict:
    """How fast is the link to the Mac right now? A few tiny status calls (round trip, and how many are lost), then `mb` MB of a throwaway
    body the helper swallows (nothing is written). {ok, mbit_s, rtt_ms, loss_pct, bytes, seconds, error}. Never raises (2026-12-12)."""
    link = _Link(base_fn(), key, base_fn=base_fn, stall_s=stall_s)
    rtts, lost = [], 0
    for _ in range(max(1, pings)):
        t0 = time.monotonic()
        try:
            link.call("GET", "/status"); rtts.append(time.monotonic() - t0)
        except (OSError, http.client.HTTPException):
            lost += 1
        time.sleep(0.05)
    out = {"ok": False, "mbit_s": 0.0, "rtt_ms": round(sorted(rtts)[len(rtts) // 2] * 1000) if rtts else None,
           "loss_pct": round(100 * lost / max(1, pings)), "bytes": 0, "seconds": 0.0, "error": ""}
    if not rtts:
        out["error"] = "the Mac is not answering"
        return out
    body, sent, t_all = b"\0" * piece, 0, time.monotonic()
    try:
        while sent < mb * (1 << 20):
            st, _, _ = link.call("POST", "/speedtest", body, {"Content-Type": "application/octet-stream"})
            if st != 200:
                out["error"] = f"the helper refused the test ({st})"
                break
            sent += len(body)
    except (OSError, http.client.HTTPException) as e:
        out["error"] = f"the link stopped during the test: {e}"
    secs = time.monotonic() - t_all
    out.update(bytes=sent, seconds=round(secs, 2), mbit_s=round(sent * 8 / 1e6 / max(secs, 1e-6), 1), ok=bool(sent) and not out["error"])
    return out


class SenderError(Exception):
    pass


@dataclass
class Result:
    verified: List[str] = field(default_factory=list)       # names the helper holds verified
    failed: List[Tuple[str, str]] = field(default_factory=list)    # (name, why)
    deleted: List[str] = field(default_factory=list)        # names removed from this drive (only ever verified ones)
    cancelled: bool = False
    failed_rels: List[str] = field(default_factory=list)    # the rel of each failed file (so a retry can back off per file)
    stats: Dict[str, dict] = field(default_factory=dict)    # file name -> where its time went (see send_file); only files that were really sent
    sent: Dict[str, list] = field(default_factory=dict)     # rel -> [size, mtime] of each verified file as it was sent (to skip it next time)


FILING_WAIT_S = 300.0     # how long to wait for the Mac to file a verified file before moving on (it is then cleared on a later pass)
SHOW_JSON = "show.json"           # 2026-11-25: what every file of the set is called on the 2TB (vsapp/showfile.py); never cleared


def token_for(secret: str, show: str, rel: str, size: int, sha: str) -> str:
    """The same file always gets the same token, so a restart (or a second run) finds the helper's part and verified record."""
    mac = hmac.new(secret.encode(), f"{show}|{rel}|{size}|{sha}".encode(), hashlib.sha256).hexdigest()
    return "vs" + mac[:30]


def sent_name(rel: str) -> str:
    return SAFE.sub("_", rel.replace("/", "__"))[:96].lstrip(".") or "file"


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


class HashAhead:
    """The next file's SHA-256 is worked out on another thread while the current file is on the wire (2026-12-12: 5 s of silence before each
    big file, which is the time the Pi spent reading it to hash it). An entry is used only if the file is unchanged when it is asked for."""

    def __init__(self):
        self.jobs: Dict[str, tuple] = {}

    def start(self, path: str) -> None:
        if path in self.jobs:
            return
        try:
            st = os.stat(path)
        except OSError:
            return
        box: dict = {}
        def run():
            try:
                box["sha"] = _sha(path)
            except OSError:
                pass
        th = threading.Thread(target=run, daemon=True, name="hash-ahead"); th.start()
        self.jobs[path] = (th, box, (st.st_size, st.st_mtime))

    def get(self, path: str) -> str:
        job = self.jobs.pop(path, None)
        if job is not None:
            th, box, sig = job
            th.join()
            try:
                st = os.stat(path)
            except OSError:
                raise
            if box.get("sha") and sig == (st.st_size, st.st_mtime):
                return box["sha"]
        return _sha(path)


def files_of(show_dir: str) -> List[str]:
    """Relative paths of everything worth sending: finished files only (no .part, no Mac junk), the manifest left out."""
    out = []
    for root, dirs, names in os.walk(show_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_NAMES)
        for n in sorted(names):
            if n in SKIP_NAMES or n.startswith("._") or n.endswith(".part") or n == MANIFEST:
                continue
            out.append(os.path.relpath(os.path.join(root, n), show_dir).replace(os.sep, "/"))
    return out


class _Link:
    """One helper, asked by address on EVERY call: `base_fn` gives the address now, so a Mac that moved to another network (or whose name
    points at the old one) is followed mid-send. `stall_s` is how long a socket may sit with nothing moving before the call fails (the
    system's own wait is minutes); a connect gets at most CONNECT_S."""
    CONNECT_S = 6.0

    def __init__(self, base: str, key: str, timeout: float = 30.0, base_fn: Optional[Callable[[], str]] = None, stall_s: Optional[float] = None):
        self.key, self.timeout, self.base_fn = key, (stall_s if stall_s else min(timeout, 20.0)), base_fn
        self.stall_s = stall_s
        self.base = base

    def call(self, method: str, path: str, body: Optional[bytes] = None, headers: Optional[dict] = None):
        u = urllib.parse.urlparse(self.base_fn() if self.base_fn else self.base)
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=min(self.CONNECT_S, self.timeout))
        try:
            c.connect()
            c.sock.settimeout(self.timeout)                  # after the connect: a socket with nothing moving for this long fails
            h = {"X-Helper-Key": self.key}
            h.update(headers or {})
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            data = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, data
        finally:
            c.close()


def _try(fn, retries: int, wait: float, what: str, on_fail: Optional[Callable[[], None]] = None):
    for i in range(retries + 1):
        try:
            return fn()
        except (OSError, http.client.HTTPException) as e:
            if on_fail is not None:
                try:
                    on_fail()                                  # look for the helper at another address before trying again
                except Exception:
                    pass
            if i >= retries:
                raise SenderError(f"{what}: {e}")
            time.sleep(wait * (i + 1))


def send_file(link: _Link, token: str, pid: str, fid: int, name: str, path: str, size: int, sha: str, piece: int = PIECE,
              cancelled: Callable[[], bool] = lambda: False, before_piece: Optional[Callable] = None, retries: int = 5, wait: float = 2.0,
              on_fail: Optional[Callable[[], None]] = None, stats: Optional[dict] = None) -> str:
    """One file to the helper. Returns 'verified', or 'cancelled'. Raises SenderError with a plain reason."""
    def announce():
        body = json.dumps({"token": token, "pid": pid, "id": fid, "name": name, "size": size, "sha": sha}).encode()
        return link.call("POST", "/announce", body, {"Content-Type": "application/json"})[0]
    code = _try(announce, retries, wait, "the helper is not answering", on_fail)
    if code == 503:
        raise SenderError("the helper's drive is not there: plug it in")
    if code == 507:
        raise SenderError("no room on the helper's drive")
    if code != 200:
        raise SenderError(f"the helper refused the file ({code})")
    restarted = False
    got = None
    while True:
        st, hd, _ = _try(lambda: link.call("HEAD", "/put/" + token), retries, wait, "the helper is not answering", on_fail)
        if st == 503:
            time.sleep(min(wait, 1.0)); retries -= 1
            if retries < 0:
                raise SenderError("the helper's drive is away")
            continue
        if st != 200:
            raise SenderError(f"the helper does not know this file ({st})")
        if hd.get("x-state") == "verified":
            return "verified"
        got = int(hd.get("x-received", "0") or 0)
        break
    with open(path, "rb") as fh:
        while got < size:
            if cancelled():
                return "cancelled"
            if os.path.getsize(path) != size:
                raise SenderError("the file changed while it was being sent")
            if before_piece:
                before_piece(path, got)
            t_read = time.monotonic()
            fh.seek(got)
            data = fh.read(min(piece, size - got))
            if stats is not None:
                stats["read_s"] = stats.get("read_s", 0.0) + (time.monotonic() - t_read)
            if not data:
                raise SenderError("the file is shorter than it was")
            last = got + len(data) == size
            hdrs = {"Content-Type": "application/octet-stream"}
            if last:
                hdrs["X-Sha256"] = sha
            t_put = time.monotonic()
            st, hd, _ = _try(lambda: link.call("PUT", f"/put/{token}?offset={got}", data, hdrs), retries, wait, "the helper stopped answering", on_fail)
            if stats is not None:
                stats["send_s"] = stats.get("send_s", 0.0) + (time.monotonic() - t_put)      # includes the helper's own write and check
                stats["pieces"] = stats.get("pieces", 0) + 1
                for k, h in (("body_s", "x-body-s"), ("verify_s", "x-verify-s")):
                    try:
                        stats[k] = stats.get(k, 0.0) + float(hd.get(h) or 0.0)
                    except ValueError:
                        pass
            if st == 200:
                got = int(hd.get("x-received", got + len(data)) or got + len(data))
                if last and got >= size:
                    break
            elif st == 410:
                return "verified"
            elif st == 409:
                got = int(hd.get("x-received", "0") or 0)                       # the helper holds a different amount: carry on from there
            elif st == 422:
                if restarted:
                    raise SenderError("the helper's copy did not match twice (the file changed, or the link corrupts it)")
                restarted, got = True, 0                                       # the helper dropped its copy: start this file again
            elif st == 503:
                time.sleep(min(wait, 1.0))
            else:
                raise SenderError(f"the helper refused a piece ({st})")
    st, hd, _ = _try(lambda: link.call("HEAD", "/put/" + token), retries, wait, "the helper is not answering", on_fail)
    if st == 200 and hd.get("x-state") == "verified":
        return "verified"
    raise SenderError("the helper did not confirm a verified copy")


def send_show(show_dir: str, base: str, key: str, secret: str, delete_after: bool = False, piece: int = PIECE,
              progress: Optional[Callable[[str, int, int], None]] = None, cancelled: Callable[[], bool] = lambda: False,
              retries: int = 5, wait: float = 2.0, _before_piece: Optional[Callable] = None,
              extras: Optional[Dict[str, str]] = None, skip: Optional[Dict[str, list]] = None, filing_wait_s: float = FILING_WAIT_S,
              between: Optional[Callable[[], bool]] = None, base_fn: Optional[Callable[[], str]] = None,
              on_fail: Optional[Callable[[], None]] = None, stall_s: Optional[float] = None,
              on_file: Optional[Callable[[dict], None]] = None, hold: Optional[set] = None,
              small_bytes: int = SMALL_BYTES, parallel: int = PARALLEL) -> Result:
    """Send every finished file of a show folder: small files `parallel` at a time, big ones one at a time. Files go to the helper under the show's folder name.
    `extras` {rel: path}: files that live elsewhere but belong to this show (its phones' 4K as "Phones/<phone>/<name>").
    `skip` {rel: [size, mtime]}: files already sent as they are now (a Result.sent from before) are not sent again.
    `hold` {rel}: files left out of THIS send (still being finished); a later send takes them."""
    lower_priority()                                                            # the sending thread only: nothing else of the app is touched
    res = Result()
    show = os.path.basename(os.path.normpath(show_dir))
    link = _Link(base, key, base_fn=base_fn, stall_s=stall_s)
    extras = dict(extras or {})
    rels = files_of(show_dir) + sorted(r for r in extras if r not in ("", MANIFEST))
    if hold:
        rels = [r for r in rels if r not in hold]                              # 2026-12-12: files still being finished (a camera file getting its sound) wait for the next send
    rels = sorted(rels, key=lambda r: r != SHOW_JSON)          # show.json first: the Mac files nothing of a set without it
    boot0 = None                                                               # the helper run this send started with
    used, files = set(), {}
    for rel in rels:
        n = sent_name(rel)
        i = 2
        while n in used:                                                       # two names that flatten the same way: keep both
            stem, ext = os.path.splitext(sent_name(rel)); n = f"{stem}_{i}{ext}"; i += 1
        used.add(n); files[n] = rel
    manifest = os.path.join(show_dir, MANIFEST)
    with open(manifest + ".tmp", "w") as fh:
        json.dump({"show": show, "files": files}, fh, indent=1)
    os.replace(manifest + ".tmp", manifest)
    order = [(n, rel) for n, rel in files.items()] + [(MANIFEST, MANIFEST)]
    ahead = HashAhead()
    mu = threading.Lock()                                                      # guards `res`, `boot0` and the stop flag when workers run together
    state = {"boot0": None, "stop": False}
    pos = {name: i for i, (name, _) in enumerate(order)}

    def one(idx: int, name: str, rel: str, start_next_hash: bool) -> None:
        """One file, start to finish: hash, send, wait for the Mac to file it, ack, clear the Pi's copy if asked. Safe to run on several
        threads at once (each file has its own token and the helper keeps a lock per token)."""
        if state["stop"] or cancelled() or (between is not None and between()):     # between files only: a file that has started is finished
            state["stop"] = True
            with mu:
                res.cancelled = True
            return
        path = extras.get(rel) or os.path.join(show_dir, rel)
        try:
            st0 = os.stat(path)
            if rel != MANIFEST and skip and (skip.get(rel) or [None])[0] == st0.st_size and abs(skip[rel][1] - st0.st_mtime) < 1e-3:
                with mu:
                    res.sent[rel] = list(skip[rel])                             # sent before, unchanged
                return
            size = os.path.getsize(path)
            if size <= 0:
                with mu:
                    res.failed.append((name, "empty file: nothing to send")); res.failed_rels.append(rel)
                return
            t_all = time.monotonic()
            sha = ahead.get(path)
            hash_s = time.monotonic() - t_all
            if start_next_hash and idx < len(order):                   # the next big file is hashed while this one is on the wire
                nrel = order[idx][1]
                ahead.start(extras.get(nrel) or os.path.join(show_dir, nrel))
            token = token_for(secret, show, rel, size, sha)
            if progress:
                progress(name, idx, len(order))
            fstats: dict = {}
            out = send_file(link, token, show, idx, name, path, size, sha, piece=piece, cancelled=cancelled, before_piece=_before_piece,
                            retries=retries, wait=wait, on_fail=on_fail, stats=fstats)
        except (SenderError, OSError) as e:
            with mu:
                res.failed.append((name, str(e))); res.failed_rels.append(rel)
            return
        if out == "cancelled":
            state["stop"] = True
            with mu:
                res.cancelled = True
            return
        total_s = time.monotonic() - t_all
        entry = None
        if fstats.get("pieces"):                                    # 2026-12-12: where the time went, so one cabled run says what the limit is
            entry = {"file": name, "size": size, "pieces": fstats["pieces"], "hash_s": round(hash_s, 3), "read_s": round(fstats.get("read_s", 0.0), 3),
                     "send_s": round(fstats.get("send_s", 0.0), 3), "body_s": round(fstats.get("body_s", 0.0), 3),
                     "verify_s": round(fstats.get("verify_s", 0.0), 3), "total_s": round(total_s, 3), "filed_s": 0.0, "mbps": round(size / max(total_s, 1e-6) / 1e6, 2)}
        with mu:
            res.verified.append(name)
            if entry:
                res.stats[name] = entry
        # Is THIS file on the archive (the 2TB) right now? Asked per file, after it is verified: the 2TB can be unplugged mid-send and the
        # Mac-disk helper take the same port within seconds (2026-11-24 review). A changed helper run (X-Boot) clears nothing more.
        on_archive, label = False, ""
        try:
            t_file = time.monotonic()
            st, hd = wait_filed(link, token, filing_wait_s, cancelled)
            if entry:
                entry["filed_s"] = round(time.monotonic() - t_file, 3)
            boot = hd.get("x-boot") or ""
            with mu:
                if state["boot0"] is None:
                    state["boot0"] = boot
                boot0 = state["boot0"]
            on_archive = st == 200 and hd.get("x-state") == "verified" and hd.get("x-archive") == "1" and boot == boot0 and bool(boot)
            label = (hd.get("x-label") or "")[:40]
        except (OSError, http.client.HTTPException):
            on_archive = False
        try:
            with mu:
                res.sent[rel] = [size, os.stat(path).st_mtime, on_archive, label]     # label: the drive that holds it ("2TB", "Mac disk")
        except OSError:
            pass
        if on_file is not None and entry:
            try:
                on_file(entry)                                        # after the filing wait, so "filed_s" is in it
            except Exception:
                pass
        try:
            link.call("POST", "/ack", json.dumps({"tokens": [token]}).encode(), {"Content-Type": "application/json"})
        except (OSError, http.client.HTTPException):
            pass                                                               # the helper keeps its record a while longer: harmless
        if delete_after and rel not in (MANIFEST, SHOW_JSON) and on_archive:
            try:
                if os.path.getsize(path) == size and _sha(path) == sha:        # unchanged since the verified copy was made
                    os.remove(path)
                    with mu:
                        res.deleted.append(name)
            except OSError:
                pass

    def size_of(rel: str) -> int:
        try:
            return os.path.getsize(extras.get(rel) or os.path.join(show_dir, rel))
        except OSError:
            return 0                                                           # a missing file is "small": its worker says why it failed
    # 2026-12-13: show.json first (the Mac files nothing of a set without it), then every small file `parallel` at a time (what costs there
    # is the round trips, not the bytes), then the big files one at a time in big pieces, then the manifest.
    numbered = [(i, n, r) for i, (n, r) in enumerate(order, 1)]
    first = [x for x in numbered if x[2] == SHOW_JSON]
    last = [x for x in numbered if x[2] == MANIFEST]
    rest = [x for x in numbered if x[2] not in (SHOW_JSON, MANIFEST)]
    smalls = [x for x in rest if size_of(x[2]) <= small_bytes]
    bigs = [x for x in rest if size_of(x[2]) > small_bytes]
    if bigs:
        ahead.start(extras.get(bigs[0][2]) or os.path.join(show_dir, bigs[0][2]))     # the first big file is read for its check while the small ones go
    failure: list = []
    try:
        for x in first:
            one(*x, False)
        if smalls and not state["stop"]:
            if parallel > 1 and len(smalls) > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=parallel, thread_name_prefix="send-small", initializer=lower_priority) as pool:
                    futs = [pool.submit(one, i, n, r, False) for i, n, r in smalls]
                    for f in futs:
                        try:
                            f.result()
                        except BaseException as e:                              # a worker's surprise: stop the rest, then say it
                            state["stop"] = True
                            failure.append(e)
            else:
                for x in smalls:
                    one(*x, False)
        for k, x in enumerate(bigs):
            if state["stop"] or failure:
                break
            one(x[0], x[1], x[2], k + 1 < len(bigs))
        if not state["stop"] and not failure:
            for x in last:
                one(*x, False)
    finally:
        with mu:                                                               # the lists read in the order planned, not the order files finished
            res.verified.sort(key=lambda n: pos.get(n, 0))
            res.deleted.sort(key=lambda n: pos.get(n, 0))
            pairs = sorted(zip(res.failed, res.failed_rels), key=lambda p: pos.get(p[0][0], 0))
            res.failed, res.failed_rels = [p[0] for p in pairs], [p[1] for p in pairs]
    if failure:
        raise failure[0]
    return res
