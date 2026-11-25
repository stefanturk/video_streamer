"""Which filed recordings a phone or the Pi may clear (2026-11-25, the owner: "delete after some amount of time or if the storage is
nearly full, and it was captured a long time ago"). The caller passes only files that are filed and verified on the 2TB."""
from typing import List, Optional

KEEP_DAYS = 30
MIN_FREE_PCT = 30.0
PROTECT_S = 86400            # a file this young is never cleared to make room: it may be tonight's


def pick(files: List[dict], now: float, free_gb: Optional[float] = None, total_gb: Optional[float] = None,
         keep_days: float = KEEP_DAYS, min_free_pct: float = MIN_FREE_PCT) -> List[int]:
    """Ids to clear: every file older than keep_days, plus, while free space is under min_free_pct of the total, the oldest files
    (older than a day) until it would be back above it. A file with no time is never picked."""
    dated = sorted((f for f in files if (f.get("t") or 0) > 0), key=lambda f: f["t"])
    out, free = [], free_gb
    for f in dated:
        if now - f["t"] > keep_days * 86400:
            out.append(f["id"])
            if free is not None:
                free += (f.get("size") or 0) / 1e9
    if free is not None and total_gb:
        for f in dated:
            if free * 100.0 / total_gb >= min_free_pct:
                break
            if f["id"] in out or now - f["t"] <= PROTECT_S:
                continue
            out.append(f["id"])
            free += (f.get("size") or 0) / 1e9
    return out
