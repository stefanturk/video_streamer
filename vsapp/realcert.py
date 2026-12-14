"""A real (publicly trusted) certificate for the guests' https page, picked by name (2026-12-13).

The guests' page is https, normally with a self-signed certificate that every phone warns about. When the owner has a real
certificate for a name that points at this machine, browsers that ask for THAT name (TLS "SNI") get the real one; anyone arriving by
IP address, or by any other name, still gets the self-signed one, so nothing changes for them.

Off unless all three settings are filled in (tls_real_cert, tls_real_key, tls_real_name). A missing, unreadable or expired file never
stops the server: the self-signed certificate is used and one line says why. The files are re-read when they change on disk (a renewal
needs no restart). No private key, path content or secret is ever logged."""
import os
import re
import ssl
import subprocess
import threading
import time
from typing import Callable, Optional

WARN_DAYS = 20          # the health line turns amber this many days before the certificate ends
RECHECK_S = 60.0        # the files are looked at again at most this often


def openssl_end_date(certfile: str) -> float:
    """When the certificate ends (epoch seconds), read with openssl (already needed for the self-signed one)."""
    out = subprocess.run(["openssl", "x509", "-noout", "-enddate", "-in", certfile], capture_output=True, text=True, timeout=10, check=True).stdout
    m = re.search(r"notAfter=(.+)", out)
    if not m:
        raise ValueError("no end date")
    return float(ssl.cert_time_to_seconds(m.group(1).strip()))


class RealCert:
    def __init__(self, certfile: str = "", keyfile: str = "", name: str = "", log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, end_date: Callable[[str], float] = openssl_end_date):
        self.certfile = os.path.expanduser(certfile or "")
        self.keyfile = os.path.expanduser(keyfile or "")
        self.name = (name or "").strip().lower().rstrip(".")
        self.log, self.clock, self.end_date = log, clock, end_date
        self._ctx: Optional[ssl.SSLContext] = None
        self._end: Optional[float] = None
        self._sig = None                       # (mtime, size) of both files when last loaded
        self._checked = -1e9
        self._err = ""
        self._last_state = None
        self._lock = threading.Lock()
        if self.enabled:
            self._load(force=True)

    @property
    def enabled(self) -> bool:
        return bool(self.certfile and self.keyfile and self.name)

    # --- loading -----------------------------------------------------------------------------
    def _signature(self):
        try:
            return tuple((os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in (self.certfile, self.keyfile))
        except OSError:
            return None

    def _load(self, force: bool = False):
        """Look at the files again (at most once a minute unless forced). Any failure leaves the self-signed certificate in charge."""
        now = self.clock()
        if not force and now - self._checked < RECHECK_S:
            return
        with self._lock:
            self._checked = now
            sig = self._signature()
            if not force and sig == self._sig and (self._ctx is not None or self._err):
                return
            self._sig = sig
            ctx, end, err = None, None, ""
            if sig is None:
                err = "the certificate or key file cannot be read"
            else:
                try:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ctx.load_cert_chain(self.certfile, self.keyfile)
                    end = self.end_date(self.certfile)
                except (OSError, ssl.SSLError, ValueError, subprocess.SubprocessError) as e:
                    ctx, end, err = None, None, "the certificate or key file is not usable (" + type(e).__name__ + ")"
            self._ctx, self._end, self._err = ctx, end, err
            self._say()

    def _say(self):
        st = self.state()
        if st != self._last_state:                 # one line per change, never one per handshake
            self._last_state = st
            if st == "ok":
                self.log(f"guest certificate for {self.name}: in use, {self.days_left()} days left")
            elif st == "expiring":
                self.log(f"guest certificate for {self.name}: in use but ends in {self.days_left()} days")
            elif st == "expired":
                self.log(f"guest certificate for {self.name}: EXPIRED, the self-signed certificate is used instead")
            elif st == "unreadable":
                self.log(f"guest certificate for {self.name}: {self._err}; the self-signed certificate is used instead")

    # --- what it is now ----------------------------------------------------------------------
    def days_left(self) -> Optional[int]:
        if self._end is None:
            return None
        return int((self._end - self.clock()) // 86400)

    def state(self) -> str:
        """off | ok | expiring | expired | unreadable"""
        if not self.enabled:
            return "off"
        if self._ctx is None or self._end is None:
            return "unreadable"
        if self._end <= self.clock():
            return "expired"
        return "expiring" if self._end - self.clock() < WARN_DAYS * 86400 else "ok"

    def usable(self) -> bool:
        """True when guests asking for the name are really being given the real certificate."""
        if not self.enabled:
            return False
        self._load()
        return self.state() in ("ok", "expiring")

    def view(self) -> Optional[dict]:
        """For the health line: None when the feature is off. level is ok, warn or error."""
        if not self.enabled:
            return None
        self._load()
        st, d = self.state(), self.days_left()
        if st in ("ok", "expiring"):
            text = f"Guest certificate: {self.name}, expires in {d} day{'' if d == 1 else 's'}"
        elif st == "expired":
            text = f"Guest certificate: {self.name}, EXPIRED (guests see the warning page again)"
        else:
            text = f"Guest certificate: {self.name}, cannot be read (guests see the warning page)"
        return {"name": self.name, "state": st, "days": d, "text": text, "level": {"ok": "ok", "expiring": "warn"}.get(st, "error")}

    # --- the handshake -----------------------------------------------------------------------
    def sni_callback(self, sslobj, server_name, _ctx):
        """ssl's SNI hook: hand the real certificate to a browser asking for our name. Never raises (returning None carries on with the default)."""
        try:
            if server_name and server_name.lower().rstrip(".") == self.name and self.usable():
                sslobj.context = self._ctx
        except Exception:
            pass
        return None
