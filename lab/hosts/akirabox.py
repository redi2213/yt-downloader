"""AkiraBox adapter: direct file link.

How the site works (from the export of akirabox.to, group=dlpsgame): the file page (akirabox.to/<id>/file) runs a
Cloudflare Turnstile by itself and POSTs the token to /api/files/<id>/download; the JSON answer is
{"ok": true, "url": "https://akirabox.com/download/<signed token>/<file name>"}. The phone only reads that answer
from the page's own request (hooked fetch), so no click is needed.

Adapter contract: see lab/hosts/vikingfile.py. Pure: no Kivy.
"""
import json
import re
from urllib.parse import unquote_plus, urlparse

NAME = "AkiraBox"
DOMAINS = ("akirabox.to", "akirabox.com")
WAIT = 60
CLICK_JS = ""


def matches(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return any(h == d or h.endswith("." + d) for d in DOMAINS)


def _name(direct):
    last = urlparse(direct).path.rstrip("/").rsplit("/", 1)[-1]
    return unquote_plus(last)


def extract(dump):
    for item in reversed(list(dump.get("hooked") or [])):
        if not re.search(r"/api/files/[^/]+/download(?:\?|$)", str(item.get("url") or "")):
            continue
        resp = item.get("resp")
        if not isinstance(resp, str):
            continue
        try:
            j = json.loads(resp)
        except ValueError:
            continue
        u = j.get("url") if isinstance(j, dict) else None
        if isinstance(u, str) and u.lower().startswith("http") and j.get("ok", True):
            return {"direct": u, "name": _name(u), "note": "AkiraBox link (signed; may expire, so use it soon)."}
    html = (dump.get("html") or "").replace("&amp;", "&")
    m = re.search(r"https://akirabox\.com/download/[^\"'\s<>\\]+", html)
    return {"direct": m.group(0), "name": _name(m.group(0)), "note": "AkiraBox link (signed; may expire)."} if m else None
