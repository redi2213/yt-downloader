"""Rootz adapter: direct file link (needs a tap on Download).

How the site works (from the export of www.rootz.so, group=dlpsgame): the page www.rootz.so/d/<short> asks
GET /api/files/download-by-short?shortId=<short>; before the tap the answer has data.url = null (plus fileName, size,
waitSeconds, rateLimitSeconds, freeSpeedKbps). The Download button makes the site give the real link. The answer of
the tap is NOT in the export yet, so extract() looks for any http link in the page's own JSON answers (keys url /
downloadUrl / link ...). If the live test finds nothing, the failed dump is saved in config/diag-results.

Adapter contract: see lab/hosts/vikingfile.py. Pure: no Kivy.
"""
import json
import re
from urllib.parse import unquote_plus, urlparse

NAME = "Rootz"
DOMAINS = ("rootz.so",)
WAIT = 200   # the page makes you wait ~2 min (rateLimitSeconds=120) before the Download button turns on
NEEDS_HTML = True    # a failed run saves the page html (buttons/timer) in config/diag-results
CLICK_EACH = True    # the button appears after the page's own request; the click is repeated every few seconds
CLICK_JS = r"""(function(){if(window.__ytb&&!window.__ytbN){window.__ytbN=1;var po=window.open;
window.open=function(u){try{window.__ytb.push({type:'open',method:'GET',url:String(u),status:0,resp:JSON.stringify({url:String(u)})});}catch(e){}return null;};
document.addEventListener('click',function(ev){try{var a=ev.target&&ev.target.closest&&ev.target.closest('a[href]');if(a){window.__ytb.push({type:'a',method:'GET',url:a.href,status:0,resp:JSON.stringify({url:a.href})});}}catch(e){}},true);}
var all=[].slice.call(document.querySelectorAll('button,a,[role=button]'));
var ok=all.filter(function(e){var t=(e.innerText||'').trim();
return t.length>0&&t.length<=40&&/download/i.test(t)&&!/premium|upgrade|app|plan|buy|login|sign/i.test(t)&&!e.disabled&&e.getAttribute('aria-disabled')!=='true';});
var b=ok.filter(function(e){return /^\s*download\s*$/i.test(e.innerText||'');})[0]||ok[0];
if(b){b.click();return 'clicked '+(b.innerText||'').trim().slice(0,20);}return 'none';})()"""

_SKIP = re.compile(r"plausible\.io|getclicky|google|doubleclick|vercel|cloudinay|analytics|255md\.com", re.I)
_KEYS = ("url", "downloadUrl", "download_url", "directUrl", "direct_url", "link", "downloadLink")


def matches(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return any(h == d or h.endswith("." + d) for d in DOMAINS)


def _links(o, depth=0):
    if depth > 5:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if k in _KEYS and isinstance(v, str) and v.lower().startswith("http"):
                yield v
            elif isinstance(v, (dict, list)):
                for x in _links(v, depth + 1):
                    yield x
    elif isinstance(o, list):
        for v in o:
            for x in _links(v, depth + 1):
                yield x


def _file_name(j):
    d = j.get("data") if isinstance(j, dict) else None
    return str(d.get("fileName") or "") if isinstance(d, dict) else ""


def extract(dump):
    for item in reversed(list(dump.get("hooked") or [])):
        if _SKIP.search(str(item.get("url") or "")):
            continue
        resp = item.get("resp")
        if not isinstance(resp, str) or "http" not in resp:
            continue
        try:
            j = json.loads(resp)
        except ValueError:
            continue
        for u in _links(j):
            if _SKIP.search(u):
                continue
            if not re.match(r"https?://(www\.)?rootz\.so/", u):
                name = _file_name(j) or unquote_plus(urlparse(u).path.rstrip("/").rsplit("/", 1)[-1])
                return {"direct": u, "name": name, "note": "Rootz link; the free speed is capped by the site."}
    u = str(dump.get("url") or "")
    h = (urlparse(u).hostname or "").lower()
    if re.match(r"https?://", u, re.I) and h and not h.endswith("rootz.so") and not _SKIP.search(u) and len(urlparse(u).path) > 1:
        return {"direct": u, "name": unquote_plus(urlparse(u).path.rstrip("/").rsplit("/", 1)[-1]), "note": "Rootz moved the page to this link."}
    return None
