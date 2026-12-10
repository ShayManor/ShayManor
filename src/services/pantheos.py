"""Report every request to Pantheos, which builds shaymanor.com's analytics.

Requests are buffered and posted in batches by one background sender. Cloud Run
gives the container CPU only while it serves requests, so a batch goes out
during the burst of asset requests a page load makes, or at the next request.
What is still buffered when the instance shuts down is sent at exit.
"""
import atexit
import os
import threading
import time

import requests
from flask import request

URL = os.getenv("PANTHEOS_INGEST_URL", "https://pantheos.app/api/analytics/ingest/shaymanor")
TOKEN = os.getenv("PANTHEOS_INGEST_TOKEN", "")
BATCH = 200          # hits per POST
MAX_BUFFER = 5000    # hits kept while Pantheos is unreachable; newer ones are dropped

_buf = []
_lock = threading.Lock()
_sending = False


def _send(hits):
    try:
        r = requests.post(URL, json={"hits": hits}, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=10)
        return r.ok
    except requests.RequestException:
        return False


def _drain():
    """Send the buffer until it is empty. A failed batch goes back to the front
    of the buffer and waits for the next request to retry."""
    global _sending
    while True:
        with _lock:
            hits = _buf[:BATCH]
            del _buf[:BATCH]
            if not hits:
                _sending = False
                return
        if not _send(hits):
            with _lock:
                _buf[:0] = hits
                _sending = False
            return


def record(response):
    """after_request hook: buffer this request and make sure a sender is running."""
    global _sending
    if not TOKEN:
        return response
    hit = {
        "ts": time.time(),
        "host": request.host,
        "path": request.path,
        "query": request.query_string.decode("utf-8", "replace"),
        "ip": request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip(),
        "ua": request.user_agent.string,
        "status": response.status_code,
        "referer": request.referrer or "",
    }
    with _lock:
        if len(_buf) < MAX_BUFFER:
            _buf.append(hit)
        start = not _sending
        _sending = True
    if start:
        threading.Thread(target=_drain, daemon=True).start()
    return response


@atexit.register
def _flush_at_exit():
    with _lock:
        hits = list(_buf)
        _buf.clear()
    for i in range(0, len(hits), BATCH):
        _send(hits[i:i + BATCH])
