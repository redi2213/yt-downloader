"""DataNodes adapter: direct file link (several pages; written from the FIRST page only).

How the site works (export of datanodes.to, group=dlpsgame): datanodes.to/<id>/<name> opens /download with a "Free
Download" form (POST op=download1, button #method_free = "Continue"). The page says the next page has a 5 second wait
and a quick check (Cloudflare Turnstile), then the download at standard speed. That next page is not in the export,
so this adapter clicks the free/continue buttons again and again (CLICK_EACH) and reads the finished page's HTML
(NEEDS_HTML) for a file link on another host (or a sub-domain) that is not the page itself. If the live test finds
nothing, the last page is saved in config/diag-results/dlpsgame-host-datanodes.json for the next fix.

Adapter contract: see lab/hosts/vikingfile.py (+ optional CLICK_EACH, NEEDS_HTML). Pure: no Kivy.
"""
import html as _html
import json
import re
from urllib.parse import unquote, unquote_plus, urlparse

NAME = "DataNodes"
DOMAINS = ("datanodes.to",)
WAIT = 90
CLICK_EACH = True
NEEDS_HTML = True
CLICK_JS = r"""(function(){var q=document.querySelectorAll('#method_free,button[type=submit],input[type=submit],#downloadbtn,a.btn,button.btn');
for(var i=0;i<q.length;i++){var e=q[i];var t=(e.innerText||e.value||'').toLowerCase();
if(e.disabled||/premium|plan|upgrade|drive|app|buy|login|sign/.test(t)){continue;}
if(e.id==='method_free'||/continue|download|free/.test(t)){e.click();return 'clicked '+t.slice(0,30);}}
return 'none';})()"""

_EXT = r"(?:rar|zip|7z|pkg|iso|bin|tar|gz|part\d+\.rar|z\d\d)"
_FILE_RE = re.compile(r"https?://[^\"'\s<>\\]+?\." + _EXT + r"(?:\?[^\"'\s<>\\]*)?(?=[\"'\s<>\\])", re.I)
_KEYS = ("url", "downloadUrl", "download_url", "directUrl", "direct_url", "link", "downloadLink")


def matches(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return any(h == d or h.endswith("." + d) for d in DOMAINS)


def _is_page(u):
    h = (urlparse(u).hostname or "").lower()
    return h in ("datanodes.to", "www.datanodes.to")


def _dec(u):
    # the site answers with a percent-encoded link (https%3A%2F%2F...)
    return unquote(u) if re.match(r"https?%3a", u, re.I) else u


def _ok(u):
    p = urlparse(u)
    if not p.hostname or _is_page(u):
        return False
    return bool(_FILE_RE.match(u + '"')) or "/download/" in p.path


def _title(dump):
    h = dump.get("html") or ""
    m = re.search(r'og:title"\s+content="([^"]+)"', h)
    t = _html.unescape(_html.unescape(m.group(1))) if m else ""
    t = re.sub(r"\s*\([\d.,]+\s*[KMGT]?B\)\s*$", "", t).strip()
    return t or str(dump.get("title") or "")


def _found(u, name=""):
    name = name or unquote_plus(urlparse(u).path.rstrip("/").rsplit("/", 1)[-1])
    return {"direct": u, "name": name, "note": "DataNodes link (standard speed; may be tied to this network)."}


def _walk(o, depth=0):
    if depth > 5:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if k in _KEYS and isinstance(v, str) and v.lower().startswith("http"):
                yield v
            elif isinstance(v, (dict, list)):
                for x in _walk(v, depth + 1):
                    yield x
    elif isinstance(o, list):
        for v in o:
            for x in _walk(v, depth + 1):
                yield x


def extract(dump):
    for item in reversed(list(dump.get("hooked") or [])):
        resp = item.get("resp")
        if not isinstance(resp, str) or "http" not in resp:
            continue
        try:
            j = json.loads(resp)
        except ValueError:
            continue
        for u in _walk(j):
            u = _dec(u)
            if _ok(u):
                return _found(u, _title(dump))
    html = (dump.get("html") or "").replace("&amp;", "&").replace("\\u0026", "&").replace("\\/", "/")
    for m in _FILE_RE.finditer(html):
        if not _is_page(m.group(0)):
            return _found(m.group(0), _title(dump))
    return None
