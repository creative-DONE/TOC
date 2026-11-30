"""Server-side clock for production tracking, kept in step with Google's time.

utc_now() returns the server's UTC time corrected by an offset measured against the
`Date` header of https://www.google.com (second resolution; we use the request's
midpoint, so accuracy is about +/-0.5 s). Resyncs in the background every 30 minutes.
If Google can't be reached, it falls back to the server's own clock, which Windows
keeps synchronised with internet time anyway.

Set TIME_SYNC_DISABLED=1 to skip the network check (used by the tests).
"""
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Optional

GOOGLE_URL = "https://www.google.com"
RESYNC_SECONDS = 30 * 60

_lock = threading.Lock()
_offset_sec = 0.0
_source = "server"
_last_sync_mono: Optional[float] = None
_last_sync_utc: Optional[datetime] = None
_syncing = False


def _measure_google_offset() -> Optional[float]:
    req = urllib.request.Request(GOOGLE_URL, method="HEAD", headers={"User-Agent": "production-clock"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=4) as resp:
        date_header = resp.headers.get("Date")
    t1 = time.time()
    if not date_header:
        return None
    google = parsedate_to_datetime(date_header).timestamp() + 0.5  # header is truncated to whole seconds
    offset = google - (t0 + t1) / 2
    if abs(offset) > 86400:  # nonsense answer; don't trust it
        return None
    return offset


def _sync() -> None:
    global _offset_sec, _source, _last_sync_mono, _last_sync_utc, _syncing
    try:
        offset = _measure_google_offset()
    except Exception:
        offset = None
    with _lock:
        if offset is not None:
            _offset_sec, _source = offset, "google"
        else:
            _source = "server" if _source != "google" else _source  # keep last good offset
        _last_sync_mono = time.monotonic()
        _last_sync_utc = datetime.now(timezone.utc)
        _syncing = False


def _maybe_resync() -> None:
    global _syncing
    if os.environ.get("TIME_SYNC_DISABLED") == "1":
        return
    with _lock:
        due = _last_sync_mono is None or time.monotonic() - _last_sync_mono > RESYNC_SECONDS
        if not due or _syncing:
            return
        _syncing = True
    threading.Thread(target=_sync, name="google-time-sync", daemon=True).start()


def utc_now() -> datetime:
    """Current UTC time as a naive datetime (how timestamps are stored in the DB)."""
    _maybe_resync()
    with _lock:
        offset = _offset_sec
    return (datetime.now(timezone.utc) + timedelta(seconds=offset)).replace(tzinfo=None)


def status() -> dict:
    with _lock:
        return {
            "source": _source,
            "offset_ms": round(_offset_sec * 1000),
            "last_sync_utc": _last_sync_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if _last_sync_utc else None,
        }
