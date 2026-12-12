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
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

PIECE = 8 << 20                 # bytes per PUT, like the phones (the helper takes at most 256 MB)
MANIFEST = "vs-manifest.json"
SKIP_NAMES = {".DS_Store", ".fseventsd", ".Spotlight-V100", ".Trashes", "Thumbs.db"}
SAFE = re.compile(r"[^A-Za-z0-9._-]")


class SenderError(Exception):
    pass


@dataclass
class Result:
    verified: List[str] = field(default_factory=list)       # names the helper holds verified
    failed: List[Tuple[str, str]] = field(default_factory=list)    # (name, why)
    deleted: List[str] = field(default_factory=list)        # names removed from this drive (only ever verified ones)
    cancelled: bool = False
    failed_rels: List[str] = field(default_factory=list)    # the rel of each failed file (so a retry can back off per file)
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
              on_fail: Optional[Callable[[], None]] = None) -> str:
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
            fh.seek(got)
            data = fh.read(min(piece, size - got))
            if not data:
                raise SenderError("the file is shorter than it was")
            last = got + len(data) == size
            hdrs = {"Content-Type": "application/octet-stream"}
            if last:
                hdrs["X-Sha256"] = sha
            st, hd, _ = _try(lambda: link.call("PUT", f"/put/{token}?offset={got}", data, hdrs), retries, wait, "the helper stopped answering", on_fail)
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
              on_fail: Optional[Callable[[], None]] = None, stall_s: Optional[float] = None) -> Result:
    """Send every finished file of a show folder, one file at a time. Files go to the helper under the show's folder name.
    `extras` {rel: path}: files that live elsewhere but belong to this show (its phones' 4K as "Phones/<phone>/<name>").
    `skip` {rel: [size, mtime]}: files already sent as they are now (a Result.sent from before) are not sent again."""
    res = Result()
    show = os.path.basename(os.path.normpath(show_dir))
    link = _Link(base, key, base_fn=base_fn, stall_s=stall_s)
    extras = dict(extras or {})
    rels = files_of(show_dir) + sorted(r for r in extras if r not in ("", MANIFEST))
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
    for idx, (name, rel) in enumerate(order, 1):
        if cancelled() or (between is not None and between()):     # between files only: a file that has started is finished
            res.cancelled = True
            break
        path = extras.get(rel) or os.path.join(show_dir, rel)
        try:
            st0 = os.stat(path)
            if rel != MANIFEST and skip and (skip.get(rel) or [None])[0] == st0.st_size and abs(skip[rel][1] - st0.st_mtime) < 1e-3:
                res.sent[rel] = list(skip[rel]); continue                       # sent before, unchanged
            size = os.path.getsize(path)
            if size <= 0:
                res.failed.append((name, "empty file: nothing to send")); res.failed_rels.append(rel); continue
            sha = _sha(path)
            token = token_for(secret, show, rel, size, sha)
            if progress:
                progress(name, idx, len(order))
            out = send_file(link, token, show, idx, name, path, size, sha, piece=piece, cancelled=cancelled, before_piece=_before_piece,
                            retries=retries, wait=wait, on_fail=on_fail)
        except (SenderError, OSError) as e:
            res.failed.append((name, str(e))); res.failed_rels.append(rel)
            continue
        if out == "cancelled":
            res.cancelled = True
            break
        res.verified.append(name)
        # Is THIS file on the archive (the 2TB) right now? Asked per file, after it is verified: the 2TB can be unplugged mid-send and the
        # Mac-disk helper take the same port within seconds (2026-11-24 review). A changed helper run (X-Boot) clears nothing more.
        on_archive, label = False, ""
        try:
            st, hd, _ = link.call("HEAD", "/put/" + token)
            waited = 0.0
            while st == 200 and hd.get("x-filing") == "1" and waited < filing_wait_s and not cancelled():
                time.sleep(1.0); waited += 1.0                     # 2026-11-25: the Mac is putting it at its final name (a .ts -> .mp4)
                st, hd, _ = link.call("HEAD", "/put/" + token)
            boot = hd.get("x-boot") or ""
            if boot0 is None:
                boot0 = boot
            on_archive = st == 200 and hd.get("x-state") == "verified" and hd.get("x-archive") == "1" and boot == boot0 and bool(boot)
            label = (hd.get("x-label") or "")[:40]
        except (OSError, http.client.HTTPException):
            on_archive = False
        try:
            res.sent[rel] = [size, os.stat(path).st_mtime, on_archive, label]     # label: the drive that holds it ("2TB", "Mac disk")
        except OSError:
            pass
        try:
            link.call("POST", "/ack", json.dumps({"tokens": [token]}).encode(), {"Content-Type": "application/json"})
        except (OSError, http.client.HTTPException):
            pass                                                               # the helper keeps its record a while longer: harmless
        if delete_after and rel not in (MANIFEST, SHOW_JSON) and on_archive:
            try:
                if os.path.getsize(path) == size and _sha(path) == sha:        # unchanged since the verified copy was made
                    os.remove(path); res.deleted.append(name)
            except OSError:
                pass
    return res
