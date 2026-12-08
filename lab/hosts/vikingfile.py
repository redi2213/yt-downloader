"""VikingFile adapter: direct (signed) file link.

How the site works (from the export of vikingfile.com, group=dlpsgame): vikingfile.com/f/<id> opens
vik1ngf1le.online/f/<id>. The page runs a Cloudflare Turnstile and POSTs the token to the same address; the JSON
answer has "link" (page of the file) and "direct-link" (signed S3 link, valid about 48 hours, host-only signature).
The Turnstile needs a real browser view, so the phone opens the page in its WebView and this adapter only reads the
answer that the page itself asked for.

Adapter contract (every lab/hosts/<host>.py): NAME, DOMAINS, WAIT (max seconds), CLICK_JS (JS run once after the
page is loaded, or ""), matches(url), extract(dump) -> {"direct", "name", "note"} or None.
dump = {"hooked": [{"type","method","url","status","body","resp"}...], "url", "title", "html"?}. Pure: no Kivy.
"""
import json
import re
from urllib.parse import parse_qs, urlparse

NAME = "VikingFile"
DOMAINS = ("vikingfile.com", "vik1ngf1le.online")
WAIT = 40
CLICK_JS = ""


def matches(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return any(h == d or h.endswith("." + d) for d in DOMAINS)


def _name(direct):
    cd = (parse_qs(urlparse(direct).query).get("response-content-disposition") or [""])[0]
    m = re.search(r'filename="?([^";]+)', cd)
    return m.group(1).strip() if m else ""


def _found(direct):
    return {"direct": direct, "name": _name(direct), "note": "Signed link, valid about 48 hours."}


def extract(dump):
    for item in reversed(list(dump.get("hooked") or [])):
        resp = item.get("resp")
        if not isinstance(resp, str) or "direct" not in resp:
            continue
        try:
            j = json.loads(resp)
        except ValueError:
            continue
        if isinstance(j, dict):
            d = j.get("direct-link") or j.get("direct_link") or j.get("directLink")
            if isinstance(d, str) and d.lower().startswith("http"):
                return _found(d)
    html = (dump.get("html") or "").replace("\\u0026", "&").replace("&amp;", "&")
    m = re.search(r"https://[^\"'\s<>\\]+X-Amz-Signature=[0-9a-f]{16,}", html)
    return _found(m.group(0)) if m else None
