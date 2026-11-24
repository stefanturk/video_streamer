"""Cloudflare TURN for the steezysound door: guests on mobile data reach the Pi through Cloudflare's relay.

The key id and API token live only in a 0600 file on the Pi (see `load_credentials`), never in the repo, a log, an error text or a page.
Each admitted internet guest gets credentials of their own (`mint`), which are thrown away when they leave (`revoke`).
HTTP is injected so every test runs against a fake endpoint. Cloudflare's API refuses Python's default User-Agent (error 1010)."""
import json
import os
import urllib.error
import urllib.request
from typing import Callable, List, Optional, Tuple

API = "https://rtc.live.cloudflare.com/v1/turn/keys"
USER_AGENT = "Mozilla/5.0 (compatible; video-streamer)"
DEFAULT_PI_FILE = os.path.expanduser("~/.config/video_streamer/cloudflare_turn.json")
MAC_FALLBACK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "stage_lighting", "secrets.local.json")


class TurnError(Exception):
    """A TURN call failed. The text never contains the token or the key id."""


def _urllib_http(method: str, url: str, headers: dict, body: Optional[bytes], timeout: float) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise TurnError("could not reach Cloudflare") from None


def load_credentials(path: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """(key_id, api_token) from the Pi's own file, else (on the Mac) from stage_lighting's gitignored secrets. None when neither has them."""
    for p in ([path] if path else [DEFAULT_PI_FILE, MAC_FALLBACK]):
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        k = d.get("cloudflare_turn_key_id") or d.get("key_id")
        t = d.get("cloudflare_turn_api_token") or d.get("api_token")
        if k and t:
            return str(k), str(t)
    return None


def file_private(path: str) -> bool:
    """True when the credentials file is readable by its owner only (0600): the preflight insists on it."""
    try:
        return (os.stat(path).st_mode & 0o077) == 0
    except OSError:
        return False


class TurnClient:
    def __init__(self, key_id: str, token: str, http: Callable = _urllib_http, timeout: float = 8.0):
        self._key, self._token, self._http, self._timeout = key_id, token, http, timeout

    def _call(self, path: str, body: Optional[dict]) -> Tuple[int, bytes]:
        headers = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json", "User-Agent": USER_AGENT}
        try:
            return self._http("POST", f"{API}/{self._key}/{path}", headers, json.dumps(body).encode() if body is not None else b"", self._timeout)
        except TurnError:
            raise
        except Exception:
            raise TurnError("TURN request failed") from None

    def mint(self, ttl_s: int = 6 * 3600) -> dict:
        """Fresh credentials in the browser's own shape: {"iceServers": [{"urls": [...], "username", "credential"}, ...]}."""
        code, raw = self._call("credentials/generate-ice-servers", {"ttl": int(ttl_s)})
        if code not in (200, 201):
            raise TurnError(f"Cloudflare answered {code}")
        try:
            d = json.loads(raw)
            servers = d["iceServers"]
            servers = servers if isinstance(servers, list) else [servers]
            if not any(s.get("username") for s in servers):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise TurnError("Cloudflare's answer had no TURN servers") from None
        return {"iceServers": servers}

    def revoke(self, username: str) -> bool:
        """Cancel one guest's credentials early. False if Cloudflare would not (they still run out by themselves at their ttl)."""
        if not username or "/" in username or "?" in username:
            return False
        try:
            code, _ = self._call(f"credentials/{username}/revoke", None)
        except TurnError:
            return False
        return code in (200, 204)


def username_of(ice: dict) -> str:
    for s in ice.get("iceServers", []):
        if s.get("username"):
            return str(s["username"])
    return ""


def for_mediamtx(ice: dict) -> List[dict]:
    """MediaMTX's `webrtcICEServers2` entries ({url, username, password}) from the browser-shaped servers: TURN only, UDP and TLS-443 first."""
    out = []
    for s in ice.get("iceServers", []):
        if not s.get("username"):
            continue
        for u in (s["urls"] if isinstance(s["urls"], list) else [s["urls"]]):
            if u.startswith(("turn:", "turns:")):
                out.append({"url": u, "username": s["username"], "password": s["credential"]})
    return out
